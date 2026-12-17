"""出图批次的业务层：建批次、列候选、确认入库、丢弃。

与任务执行器的分工：

- 本模块管**用户可见的动作**（提交/查看/入库/丢弃），全部在请求内完成，快；
- 真正跑图在 ``task_runners/image_gen.py``，通过任务队列异步执行。

「候选区」是这里的核心概念：图先生成到 ``storage/generated/<run_id>/``，
用户在界面上勾选后才复制进素材库。这样废图不会占库容、不会被统计、也不进打标队列。
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re
import logging
import random
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

import httpx

from app.config import settings
from app.models.generation import GenerationRun
from app.models.inspiration import Inspiration
from app.models.person import InspirationBlogger
from app.models.pose_prompt import PosePrompt
from app.models.tag import Tag
from app.models.task import TaskQueue
from app.services.comfyui import workflow as wf
from app.services.comfyui.models import (
    MAX_COUNT,
    MAX_PIXELS,
    MAX_STEPS,
    MIN_STEPS,
    estimate_ark_cost,
)
from app.services.comfyui.probe import MODEL_SPECS
from app.services.seedream_client import (
    SeedreamError,
    validate_size as validate_seedream_size,
)
from app.services import pose_gallery
from app.services.file_service import delete_files
from app.services.inspiration_create import create_inspiration_from_file
from app.utils.file_hash import file_sha256
from app.utils.time import format_utc, utcnow

logger = logging.getLogger(__name__)

"""参数硬上限（服务端校验，不信任前端）见 ``app.services.comfyui.models``：
那里是纯数据模块，命令行独立出图（``scripts/generate_image.py``）也读同一份，
避免「网页能设到 X、命令行只能到 Y」的漂移。
"""

"""候选图文件名形态（与执行器保持一致）。"""
CANDIDATE_SUFFIX = ".png"


def _int_or(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        logger.debug("_int_or: 忽略异常（预期降级）：%s", exc)
        return default


def _float_or(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        logger.debug("_float_or: 忽略异常（预期降级）：%s", exc)
        return default


def _params_of(run: GenerationRun) -> dict:
    """安全解析 params_json 快照。

    脏数据（非法 JSON / ``null`` / 数组）返回空 dict：生成历史是列表页，不能让
    单条坏记录把整个接口变成 500（任务执行器 image_gen 的 ``_params_of`` 同样兜底）。
    """
    try:
        value = json.loads(run.params_json or "{}")
    except (TypeError, ValueError) as exc:
        logger.debug("_params_of: 忽略异常（预期降级）：%s", exc)
        return {}
    return value if isinstance(value, dict) else {}


async def pose_usage_counts(db: AsyncSession) -> dict[str, int]:
    """统计每个姿势被用于出图的批次数（选择器显示「已用 N 次」）。

    数据源是 ``generation_runs.params_json`` 里的 ``pose_id`` 快照（建批次时写入，
    云端多姿态是「每个姿态各建一个批次」，因此同样只出现 ``pose_id``）：

    - 每一次提交都算一次使用——包括失败/取消的批次，用户问的是「这个姿势我用过几次」；
    - 参数快照里没有 ``pose_id`` 的批次（未选姿势）不参与统计；
    - 用 SQLite JSON1 的 ``json_extract`` 在库里分组，不把整段提示词读进 Python；
    - 不做缓存：查询只是一次 ``GROUP BY``（当前全库 91 批），缓存反而要处理
      「批次被删/新批次 +1 后旧缓存」的失效问题。

    Args:
        db: 数据库会话。

    Returns:
        ``{pose_id: 使用批次数}``；未使用过的姿势不在字典里（调用方按 0 兜底）。
    """
    pose_expr = func.json_extract(GenerationRun.params_json, "$.pose_id")
    rows = (
        await db.execute(
            select(pose_expr, func.count())
            # 历史脏数据（非法 JSON）会让 json_extract 直接报 malformed JSON，
            # 整个选择器接口 500；用 json_valid 先过滤，坏行不参与统计
            .where(func.json_valid(GenerationRun.params_json) == 1)
            .where(pose_expr.is_not(None))
            .group_by(pose_expr)
        )
    ).all()
    return {str(pose_id): int(count) for pose_id, count in rows if pose_id}


def _validate_params(payload: dict, spec: dict) -> dict:
    """校验并归一化出图参数。

    Raises:
        HTTPException(400): 任一参数越界（消息直接给用户看，必须具体）。
    """
    width = _int_or(payload.get("width"), spec["defaults"]["width"])
    height = _int_or(payload.get("height"), spec["defaults"]["height"])
    if width < 256 or height < 256:
        raise HTTPException(status_code=400, detail="尺寸过小：宽高最小 256")
    # 上限按档位算：Z-Image 可到 1328²，Qwen-Image 2.1 只有 1024²（权重更大）
    limit = min(MAX_PIXELS, int(spec.get("max_pixels") or MAX_PIXELS))
    if width * height > limit:
        side = int(limit**0.5)
        raise HTTPException(
            status_code=400,
            detail=f"尺寸过大：当前模型宽×高不能超过 {limit}（约 {side}×{side}），否则会显存不足",
        )

    count = _int_or(payload.get("count"), 1)
    if not 1 <= count <= MAX_COUNT:
        raise HTTPException(status_code=400, detail=f"单次生成张数需在 1~{MAX_COUNT} 之间")

    steps = _int_or(payload.get("steps"), spec["defaults"]["steps"])
    if not MIN_STEPS <= steps <= MAX_STEPS:
        raise HTTPException(status_code=400, detail=f"步数需在 {MIN_STEPS}~{MAX_STEPS} 之间")

    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt 不能为空")
    if len(prompt) > 2000:
        raise HTTPException(status_code=400, detail="prompt 过长（上限 2000 字）")

    seed_in = _int_or(payload.get("seed"), 0)
    seed_base = seed_in if seed_in > 0 else random.randint(1, 2**31 - 1)

    return {
        "width": width,
        "height": height,
        "steps": steps,
        "cfg": _float_or(payload.get("cfg"), spec["defaults"]["cfg"]),
        "sampler": str(payload.get("sampler") or spec["defaults"]["sampler"]),
        "scheduler": str(payload.get("scheduler") or spec["defaults"]["scheduler"]),
        "shift": _float_or(payload.get("shift"), spec["defaults"]["shift"]),
        "count": count,
        "seed_base": seed_base,
        "seeds": [seed_base + i for i in range(count)],
        "prompt": prompt,
        "negative": str(payload.get("negative") or "").strip() or None,
        "reference_ids": list(payload.get("reference_ids") or []),
    }


async def _rollback_created(db: AsyncSession, created: list[tuple[str, str | None]]) -> None:
    """回滚本次已创建的入库：先删磁盘文件，再回滚事务。

    顺序很关键——DB 行还在事务里（未提交），先回滚就不知道要删哪些文件了；
    而文件先删掉不会造成「有行没文件」的悬空素材（行随回滚一起消失）。
    """
    if not created:
        await db.rollback()
        return
    for file_path, thumb_path in created:
        try:
            delete_files(file_path, thumb_path)
        except Exception as exc:  # noqa: BLE001 —— 清理失败不能掩盖原始异常
            logger.warning(f"回滚入库时删除文件失败（忽略）{file_path}: {exc}")
    await db.rollback()


async def _db_pose_prompt(db: AsyncSession, pose_id: str) -> str:
    """取图库姿势的已反推提示词（`pose_prompts` 表；没有记录返回空串）。

    数据由 ``scripts/data/backfill_pose_prompts.py`` 批量回填；图生图 + 姿势时优先用它，
    保证「换姿势」使用的是 thinking 反推后的描述，而不是前端拼的固定模板。
    """
    row = await db.execute(select(PosePrompt.prompt).where(PosePrompt.pose_id == pose_id))
    value = row.scalar_one_or_none()
    return str(value or "").strip()


def _pose_text_prompt(pose: dict[str, Any]) -> str:
    """把一条姿势转成可写进 prompt 的中文描述（文生图模式用）。

    Args:
        pose: ``pose_gallery.get_pose`` 返回的归一化记录（name/angle/system）。

    Returns:
        形如「人物姿势：站立单手抚后脑（正面），全身照。」的片段；缺名称时返回空串。
    """
    name = str(pose.get("name") or "").strip()
    if not name:
        return ""
    angle = str(pose.get("angle") or "").strip()
    system = str(pose.get("system") or "")
    if "上半身" in system:
        framing = "上半身构图（半身照）"
    elif "双人" in system:
        framing = "双人合照"
    else:
        framing = "全身照"
    angle_part = f"（{angle}）" if angle else ""
    return f"人物姿势：{name}{angle_part}，{framing}。"


async def _assert_references_exist(db: AsyncSession, ids: list[str]) -> None:
    """校验参考素材存在、未删除、是图片、且文件还在。

    任何一条不满足都在**提交前**报错：跑到一半才发现缺图，用户已经等了几十秒。
    """
    rows = await db.execute(
        select(Inspiration.id, Inspiration.file_path, Inspiration.media_type, Inspiration.deleted_at).where(
            Inspiration.id.in_(ids)
        )
    )
    found = {r[0]: r for r in rows.all()}
    for insp_id in ids:
        row = found.get(insp_id)
        if row is None or row[3] is not None:
            raise HTTPException(status_code=400, detail=f"参考素材不存在或已删除：{insp_id}")
        if row[2] != "image":
            raise HTTPException(status_code=400, detail=f"参考素材必须是图片：{insp_id}")
        if not (settings.storage_root / row[1]).exists():
            raise HTTPException(status_code=400, detail=f"参考素材文件缺失：{insp_id}")


"""云端出图固定包装模板（见接入方案 §3.2）：先声明保持什么，再声明要改什么。"""
_ARK_PROMPT_TEMPLATE = (
    "保持图1中人物的长相、发型、肤色和服装完全不变，让人物按图2的姿势重新拍摄。"
    "图2只作为姿势参考：只参考身体朝向、重心、四肢位置、手部动作和镜头视角；"
    "不要复制图2的线稿风格、灰色背景、关节球和人体模型外观。"
    "写实摄影，{framing}构图，自然光，皮肤与服装细节清晰，画面干净。"
)

"""云端提示词总长上限（2026-11-03 评审 P2-10：官方中文建议 ≤300 字）。"""
_ARK_PROMPT_LIMIT = 300

"""日预算检查 + 建批次的互斥锁（P2-2）。

单 uvicorn 进程内有效：并发请求不会同时读到同一个「已用数量」再一起通过检查。
跨进程（worker 执行前）另有 ``ark_budget_exceeded`` 二次检查兜底。
"""
_ARK_BUDGET_LOCK = asyncio.Lock()


def _model_provider(spec: dict) -> str:
    """档位所属执行通道：comfyui（本地） / ark（云端 Seedream）。"""
    return str(spec.get("provider") or "comfyui")


def _generated_quality_status() -> str:
    """出图入库的默认质量状态：本地 ComfyUI 与云端 Seedream 都直接通过。"""
    return "approved"


async def _copy_reference_bloggers(db: AsyncSession, inspiration_id: str, reference_ids: list[str]) -> None:
    """把参考素材的穿搭博主归属复制到新生成素材上。

    多张参考图来自不同博主时，生成图会同时归属这些博主（每个博主取最高置信度）；
    产品语义是「多图融合时保留全部贡献博主」，不是只取第一张。
    """
    if not reference_ids:
        return
    rows = (
        await db.execute(
            select(InspirationBlogger.blogger_id, InspirationBlogger.confidence).where(
                InspirationBlogger.inspiration_id.in_(reference_ids)
            )
        )
    ).all()
    confidence_by_blogger: dict[int, float | None] = {}
    for blogger_id, confidence in rows:
        old = confidence_by_blogger.get(blogger_id)
        if old is None or (confidence is not None and confidence > old):
            confidence_by_blogger[blogger_id] = confidence
    for blogger_id, confidence in confidence_by_blogger.items():
        db.add(
            InspirationBlogger(
                inspiration_id=inspiration_id,
                blogger_id=blogger_id,
                confidence=confidence,
            )
        )


def _ark_framing(pose: dict[str, Any]) -> str:
    """按姿态体系给包装模板选构图词（与姿势描述保持同一口径）。"""
    system = str(pose.get("system") or "")
    if "上半身" in system:
        return "上半身"
    if "双人" in system:
        return "双人合照"
    return "全身"


def _ark_prompt_text(
    pose: dict[str, Any],
    pose_prompt: str,
    negative: str | None,
    user_prompt: str | None = None,
    reference_count: int = 1,
) -> str:
    """云端提示词 = 固定包装 → 用户补充要求 → 姿势细节 → 负向改写（按优先级排队）。

    2026-11-03 评审 P0-1：历史实现只拼姿势提示词，用户在描述框写的
    「换成红色背景 / 不要笑」等要求被**整段丢弃**。现在用户原文必须进入云端请求；
    长度不够时先截姿势细节与负向词，不截用户要求。

    上限 300 字（P2-10，官方对中文提示词的建议长度）：包装模板已占大半，
    再叠姿势细节+用户长文会分散模型注意力；用户要求优先级高于姿势细节。
    """
    if reference_count > 1:
        template = (
            f"图1至图{reference_count}是同一人物的多张参考图，保持人物长相、发型、肤色和服装一致；"
            f"图{reference_count + 1}是姿势参考图。"
            "姿势图只参考身体朝向、重心、四肢位置、手部动作和镜头视角；"
            "不要复制姿势图的线稿风格、灰色背景、关节球和人体模型外观。"
            f"写实摄影，{_ark_framing(pose)}构图，自然光，皮肤与服装细节清晰。"
        )
    else:
        template = _ARK_PROMPT_TEMPLATE.format(framing=_ark_framing(pose))
    detail = (pose_prompt or "").strip() or _pose_text_prompt(pose)
    user = (user_prompt or "").strip()
    budget = max(0, _ARK_PROMPT_LIMIT - len(template))
    text = template
    if user:
        user_section = f"\n用户补充要求：{user}"[:budget]
        text += user_section
        budget -= len(user_section)
    tail_parts: list[str] = []
    if detail:
        tail_parts.append(f"姿势细节：{detail}")
    if (negative or "").strip():
        tail_parts.append(f"避免出现：{str(negative).strip()}")
    if tail_parts and budget > 0:
        text += ("\n" + "\n".join(tail_parts))[:budget]
    return text.rstrip()


def _ark_budget_day_start() -> datetime:
    """日预算的「今天 00:00」——按**本地时区**算，再换算成库里的 naive UTC。

    2026-11-03 评审 P2-1：原实现用 UTC 零点，中国用户要到 08:00 才重置预算。
    预算统计的是 ``GenerationRun.created_at``（naive UTC），所以这里返回 naive UTC。
    """
    local_now = datetime.now().astimezone()
    local_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    return local_midnight.astimezone(UTC).replace(tzinfo=None)


async def ark_budget_used(db: AsyncSession, model_key: str | None = None) -> int:
    """当天（本地日）已创建的所有 Seedream 云端批次数（含排队/失败）。

    预算必须跨模型合计：五款 Seedream 共用同一份 ``SEEDREAM_DAILY_BUDGET_CNY``，
    不能每个档位各算一份（否则五款模型会把日预算放大 5 倍）。
    ``model_key`` 仅为兼容旧调用保留，不参与过滤。
    """
    day_start = _ark_budget_day_start()
    used = (
        await db.execute(
            select(func.count())
            .select_from(GenerationRun)
            .where(
                GenerationRun.model_key.like("seedream%"),
                GenerationRun.created_at >= day_start,
            )
        )
    ).scalar()
    return int(used or 0)


def _ark_run_estimated_cost(run: GenerationRun) -> float:
    """取一条云端批次提交时落库的估算费用；旧数据按已存单价/档位单价兜底。"""
    params = _params_of(run)
    for key in ("estimated_cost_cny", "cost_per_image_cny"):
        value = params.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            return float(value)
    spec = MODEL_SPECS.get(run.model_key or "") or {}
    return float(spec.get("cost_per_image_cny") or 0.12)


async def ark_budget_spent(
    db: AsyncSession,
    *,
    exclude_run_id: int | None = None,
) -> float:
    """当天（本地日）已提交云端批次的**估算费用合计**。

    不能再用「批次数 × 当前档位单价」：五款模型单价不同，且 Seedream 5.5 / 5.0 Pro
    多张输入图也会收费、5.5 输出还有像素档位；按批次估算费用求和才与最终计算价格一致。
    旧批次没有 ``estimated_cost_cny`` 时退回其保存的 ``cost_per_image_cny`` 或档位单价。
    含排队/失败/取消批次，保持原预算的保守口径（审核未通过未输出是否计费以方舟为准）。
    """
    day_start = _ark_budget_day_start()
    stmt = select(GenerationRun).where(
        GenerationRun.model_key.like("seedream%"),
        GenerationRun.created_at >= day_start,
    )
    if exclude_run_id is not None:
        stmt = stmt.where(GenerationRun.id != exclude_run_id)
    rows = (await db.execute(stmt)).scalars().all()
    return round(sum(_ark_run_estimated_cost(run) for run in rows), 4)


async def ark_budget_exceeded(
    db: AsyncSession,
    model_key: str,
    cost: float,
    *,
    exclude_run_id: int | None = None,
) -> str | None:
    """执行前二次预算检查（P2-2）：返回超预算提示，未超则 None。

    创建时已拦一次，这里挡住「排队期间预算被别的批次用满」的情况；云端调用前
    再查一次成本很低，比事后发现超支只能向用户解释要好。``cost`` 是当前批次
    一次请求的估算费用（输入图 + 输出图）；``exclude_run_id`` 用于执行前排除当前
    批次自身，避免把已经计入当天合计的它重复计算。
    """
    budget = float(settings.seedream_daily_budget_cny or 0)
    if budget <= 0:
        return None
    spent = await ark_budget_spent(db, exclude_run_id=exclude_run_id)
    if spent + float(cost) > budget:
        return (
            f"今日云端预算已用尽：已估算 ¥{spent:.2f}，本次预计 ¥{float(cost):.2f}，"
            f"日上限 ¥{budget:.2f}（SEEDREAM_DAILY_BUDGET_CNY）；"
            "如需调整，请修改 backend/.env 的 SEEDREAM_DAILY_BUDGET_CNY 后重启后端与 worker"
        )
    return None


async def _create_ark_run(
    db: AsyncSession,
    payload: dict,
    spec: dict,
    model_key: str,
    ref_ids: list[str],
    *,
    task_factory=None,
) -> dict:
    """云端 Seedream 批次：严格按云端能力校验，不走 ComfyUI 模板/显存守门。"""
    if not settings.ark_enabled or not settings.ark_api_key:
        raise HTTPException(
            status_code=400,
            detail="云端出图未启用或未配置 ARK_API_KEY：请在 backend/.env 设置后重启后端",
        )
    max_refs = max(1, int(spec.get("max_refs") or 1))
    if not 1 <= len(ref_ids) <= max_refs:
        raise HTTPException(
            status_code=400,
            detail=f"云端出图需要 1~{max_refs} 张素材图作参考",
        )
    pose_id = str(payload.get("pose_id") or "").strip()
    if not pose_id:
        raise HTTPException(status_code=400, detail="云端出图必须选择 1 个姿态（pose_id）")
    count = int(payload.get("count") or 1)
    if count != 1:
        raise HTTPException(status_code=400, detail="云端出图每次只生成 1 张（多姿态请逐个提交）")

    # 姿势必须存在；先做网络校验再查库，避免拿着 SQLite 连接等第三方源站
    pose = await pose_gallery.get_pose(pose_id)
    if "双人" in str(pose.get("system") or ""):
        # P1-5：一期是「单人物模板 + 多张同人物素材」，双人姿态会被合成/截断
        raise HTTPException(
            status_code=400,
            detail="云端出图一期不支持双人姿态：请改用本地出图链路，或换一个单人姿态",
        )
    await _assert_references_exist(db, ref_ids)
    pose_prompt = await _db_pose_prompt(db, pose_id)
    # P0-1：用户在描述框写的要求必须进入云端请求（历史实现只拼姿势提示词，整段丢弃）
    # 保存原始用户描述：云端会把它包进固定模板，重跑/历史回填时必须用原文，
    # 否则会把已包装的成品 prompt 再包装一次（模板重复、用户要求被挤掉）。
    user_prompt = str(payload.get("prompt") or "").strip()
    prompt = _ark_prompt_text(
        pose,
        pose_prompt,
        payload.get("negative"),
        user_prompt,
        reference_count=len(ref_ids),
    )

    size_raw = payload.get("size") or (f"{spec['defaults']['width']}x{spec['defaults']['height']}")
    try:
        size, width, height = validate_seedream_size(str(size_raw))
    except SeedreamError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 费用 = 输入图（素材图 N 张 + 姿态图 1 张）× 输入单价 + 输出图 1 张 × 输出档位单价。
    # 多张素材图/姿态图都会作为输入图计费；多姿态提交会为每个姿态各建一次请求。
    input_images = len(ref_ids) + 1
    cost_breakdown = estimate_ark_cost(
        spec,
        input_images=input_images,
        width=width,
        height=height,
    )
    cost = float(cost_breakdown["total_cost_cny"])
    # P2-1/P2-2：按本地日统计预算；检查 + 建行放在同一把锁里，避免并发请求一起超卖
    async with _ARK_BUDGET_LOCK:
        budget = float(settings.seedream_daily_budget_cny or 0)
        if budget > 0:
            spent = await ark_budget_spent(db)
            if spent + cost > budget:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"今日云端预算不足：已估算 ¥{spent:.2f}，本次预计 ¥{cost:.2f}"
                        f"（输入图 {input_images} 张 ¥{cost_breakdown['input_cost_cny']:.2f}"
                        f" + 输出图 1 张 ¥{cost_breakdown['output_cost_cny']:.2f}），"
                        f"日上限 ¥{budget:.2f}（SEEDREAM_DAILY_BUDGET_CNY）；"
                        "如需调整，请修改 backend/.env 的 SEEDREAM_DAILY_BUDGET_CNY 后重启后端与 worker"
                    ),
                )

        # P1-3：云端没有 seed（每次随机），不写假的 seed_base/seeds；响应 seed=None。
        model_id = str(spec.get("model_id") or settings.seedream_model)
        params = {
            "width": width,
            "height": height,
            "steps": 1,
            "cfg": 1.0,
            "sampler": "ark",
            "scheduler": "ark",
            "shift": 0.0,
            "count": 1,
            "prompt": prompt,
            "user_prompt": user_prompt,
            "negative": None,
            "reference_ids": ref_ids,
            "max_refs": max_refs,
            "pose_id": pose_id,
            "provider": "ark",
            "size": size,
            "watermark": bool(payload.get("watermark") or False),
            "model_id": model_id,
            # 兼容旧字段：输出图单价；真实一次请求估算见 estimated_cost_cny
            "cost_per_image_cny": cost_breakdown["output_unit_price_cny"],
            "cost_per_input_image_cny": cost_breakdown["input_unit_price_cny"],
            "free_input_images": cost_breakdown["free_input_images"],
            "input_image_count": input_images,
            "input_cost_cny": cost_breakdown["input_cost_cny"],
            "output_cost_cny": cost_breakdown["output_cost_cny"],
            "estimated_cost_cny": cost,
        }
        run = GenerationRun(
            kind="i2i",
            status="queued",
            prompt=prompt,
            negative=None,
            params_json=json.dumps(params, ensure_ascii=False),
            model_key=model_key,
            workflow_name="ark_seedream",
            workflow_hash=f"ark:{model_id}",
            reference_ids=json.dumps(ref_ids),
            group_id=str(payload.get("group_id") or "").strip() or None,
            batch_dir="",
            total=1,
            done=0,
            failed=0,
        )
        db.add(run)
        await db.flush()
        run.batch_dir = f"generated/{run.id}"
        await db.flush()
        factory = task_factory or _default_task_factory
        task = await factory(db, run, params)
        run.task_id = task.id
        await db.commit()
    return {
        "run_id": run.id,
        "task_id": task.id,
        "seed": None,
        "batch_dir": run.batch_dir,
        "total": 1,
        # 提交前预估的一次请求费用（最终以方舟账单为准）
        "estimated_cost_cny": cost,
    }


async def create_run(db: AsyncSession, payload: dict, *, task_factory=None) -> dict:
    """创建出图批次并提交任务，返回 ``{run_id, task_id, seed, batch_dir}``。

    Args:
        payload: 前端提交的表单（见 API 契约）。
        task_factory: 建任务的可调用对象（测试注入用，缺省用任务队列的服务函数）。
    """
    kind_hint = str(payload.get("kind") or "t2i")
    default_model = "qwen_2_1_i2i" if kind_hint == "i2i" else "z_image_int8"
    model_key = str(payload.get("model_key") or default_model)
    spec = MODEL_SPECS.get(model_key)
    if spec is None:
        raise HTTPException(status_code=400, detail=f"未知模型档位: {model_key}")

    kind = str(payload.get("kind") or "t2i")
    if kind not in ("t2i", "i2i"):
        raise HTTPException(status_code=400, detail="kind 只能是 t2i 或 i2i")

    # 档位与生成方式必须匹配：否则会拿编辑模板去跑「文生图」（缺参考图 → 500）
    spec_kind = str(spec.get("kind") or "t2i")
    if spec_kind != kind:
        raise HTTPException(
            status_code=400,
            detail=(
                f"档位 {model_key} 是「{'参考图改款' if spec_kind == 'i2i' else '文生图'}」模型，"
                f"与当前生成方式不符：请把 kind 改为 {spec_kind}，或换用对应档位"
            ),
        )

    ref_ids = [str(x) for x in (payload.get("reference_ids") or []) if str(x).strip()]
    if kind == "i2i":
        max_refs = int(spec.get("max_refs") or 10)
        if not 1 <= len(ref_ids) <= max_refs:
            raise HTTPException(
                status_code=400, detail=f"图生图需要 1~{max_refs} 张参考素材，当前 {len(ref_ids)} 张"
            )
    elif ref_ids:
        # 显式报错而不是静默丢弃：静默丢弃会让用户以为「按这张图生成了」，
        # 结果却是纯文字从零画出来的图 —— 这类"看起来成功了"的错最坑
        raise HTTPException(
            status_code=400,
            detail=("文生图不接受参考素材：如需按参考图生成，请把生成方式切换为「参考图改款」（kind=i2i）"),
        )

    if _model_provider(spec) == "ark":
        return await _create_ark_run(db, payload, spec, model_key, ref_ids, task_factory=task_factory)

    # 姿势参考（换姿势）支持两种方式：
    # - 默认 **文生图**：把姿势名/角度拼进描述（不传参考图），适合一键批量出图；
    # - 可选 **线稿参考**：姿势线稿作为最后一张参考图参与图生图，占 1 张参考额度。
    # 先做这项**网络校验**再查库：load_catalog 在缓存过期时要回源（最长 20s），
    # 不能拿着 SQLite 连接/事务去等第三方源站，否则会拖住其它写入。
    pose_id = str(payload.get("pose_id") or "").strip() or None
    pose: dict[str, Any] | None = None
    if pose_id:
        pose = await pose_gallery.get_pose(pose_id)
        if kind == "i2i":
            max_refs = int(spec.get("max_refs") or 10)
            # 图生图 + 姿势：优先使用 `pose_prompts` 里已反推的提示词（全量回填过），
            # 客户端没带/带的是旧模板时自动补在最前面；库里没有该 pose_id 时回退旧逻辑。
            db_pose_prompt = await _db_pose_prompt(db, pose_id)
            if db_pose_prompt:
                payload = dict(payload)
                current = str(payload.get("prompt") or "").strip()
                if db_pose_prompt not in current:
                    joined = f"{db_pose_prompt}\n{current}" if current else db_pose_prompt
                    payload["prompt"] = joined
            if len(ref_ids) + 1 > max_refs:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"选姿势后参考素材最多 {max_refs - 1} 张（姿势图占 1 张额度），当前 {len(ref_ids)} 张"
                    ),
                )
        elif pose:
            # 文生图：把姿势描述拼进 prompt（服务端兜底，避免前端忘记拼或历史回放丢姿势）
            payload = dict(payload)
            suffix = _pose_text_prompt(pose)
            current = str(payload.get("prompt") or "").strip()
            if suffix and pose.get("name") not in current:
                payload["prompt"] = f"{current}，{suffix}" if current else suffix

    if kind == "i2i":
        await _assert_references_exist(db, ref_ids)

    params = _validate_params(payload, spec)
    if pose_id:
        # 存进参数快照：生成历史/回放入口据此复现「这批用了哪张姿势」，
        # 执行器也从这里读（不额外加数据库列）。
        params["pose_id"] = pose_id
    template, digest = wf.load_template(spec["workflow"])

    run = GenerationRun(
        kind=kind,
        status="queued",
        prompt=params["prompt"],
        negative=params["negative"],
        params_json=json.dumps(params, ensure_ascii=False),
        model_key=model_key,
        workflow_name=spec["workflow"],
        workflow_hash=digest,
        reference_ids=json.dumps(ref_ids) if kind == "i2i" else None,
        group_id=str(payload.get("group_id") or "").strip() or None,
        batch_dir="",
        total=params["count"],
        done=0,
        failed=0,
    )
    db.add(run)
    await db.flush()  # 拿到自增 id，batch_dir 才能定
    run.batch_dir = f"generated/{run.id}"
    await db.flush()

    factory = task_factory or _default_task_factory
    task = await factory(db, run, params)
    run.task_id = task.id
    await db.commit()

    return {
        "run_id": run.id,
        "task_id": task.id,
        "seed": params["seed_base"],
        "batch_dir": run.batch_dir,
        "total": params["count"],
    }


async def _default_task_factory(db: AsyncSession, run: GenerationRun, params: dict) -> TaskQueue:
    """建 ``image_gen`` 任务（总张数、run_id、seeds 进 task.result）。

    云端（ark）没有 seed 列表：``params["seeds"]`` 不存在，result 里给空列表即可；
    任务执行器按 provider 分流，不会读它。
    """
    task = TaskQueue(
        type="image_gen",
        status="pending",
        progress=0,
        total=params["count"],
        done=0,
        result={"run_id": run.id, "seeds": params.get("seeds") or []},
        max_retries=1,  # 出图幂等（重复生成只是多花时间），允许重试一次
    )
    db.add(task)
    await db.flush()
    return task


def _run_dir(run: GenerationRun) -> Path:
    return settings.storage_root / run.batch_dir


async def _imported_hashes(db: AsyncSession, run_id: int) -> set[str]:
    """该批次里已入库素材的内容哈希集合（判断候选图是否已入库）。"""
    rows = await db.execute(
        select(Inspiration.content_hash).where(
            Inspiration.generation_run_id == run_id,
            Inspiration.content_hash.is_not(None),
        )
    )
    return {h for h in rows.scalars().all() if h}


async def list_candidates(db: AsyncSession, run_id: int) -> dict:
    """列出批次里的候选图（含是否已入库）。

    已入库判定用**内容哈希**而不是文件名：入库时文件会被复制并改成随机名，
    文件名信息会丢；哈希是唯一可靠的对应关系（也与入库去重同一口径）。
    """
    run = await db.get(GenerationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="出图批次不存在")

    folder = _run_dir(run)
    imported = await _imported_hashes(db, run_id)
    items: list[dict] = []
    if folder.exists():
        for path in sorted(folder.glob(f"*{CANDIDATE_SUFFIX}")):
            digest = await asyncio.to_thread(file_sha256, path)
            # 文件名形如 01_seed-123456.png：解析出序号与 seed 供「单张重生成」
            stem = path.stem
            idx_str, _, seed_str = stem.partition("_seed-")
            items.append(
                {
                    "filename": path.name,
                    "index": _int_or(idx_str, 0),
                    "seed": _int_or(seed_str, 0),
                    "size_bytes": path.stat().st_size,
                    "imported": bool(digest and digest in imported),
                    "url": f"/api/generate/runs/{run_id}/candidates/{path.name}",
                    # 多姿态合并展示时，候选图需要知道自己属于哪个批次（入库按批调用）
                    "run_id": run_id,
                }
            )

    # 任务侧信息：进度百分比与 result 里的 stage / waited_seconds。
    # 「等待显存」的秒数只存在于 task.result（run.params 是提交时的参数快照，不会有它），
    # 不返回这里前端就只能显示 0 秒（曾出现的问题）。
    task_info: dict | None = None
    if run.task_id:
        task = await db.get(TaskQueue, run.task_id)
        if task is not None:
            task_info = {
                "id": task.id,
                "status": task.status,
                "progress": task.progress,
                "result": task.result if isinstance(task.result, dict) else {},
            }

    return {
        "task": task_info,
        "run": {
            "id": run.id,
            "kind": run.kind,
            "status": run.status,
            "prompt": run.prompt,
            "negative": run.negative,
            "params": _params_of(run),
            "model_key": run.model_key,
            "workflow_name": run.workflow_name,
            "workflow_hash": run.workflow_hash,
            "total": run.total,
            "done": run.done,
            "failed": run.failed,
            "error": run.error,
            "task_id": run.task_id,
            "batch_dir": run.batch_dir,
            # 必须带时区（Z）：DB 存的是 naive UTC，裸 isoformat() 前端会当成本地时间，
            # UTC+8 下整批时间早 8 小时
            "created_at": format_utc(run.created_at),
        },
        "items": items,
    }


async def confirm_import(
    db: AsyncSession,
    run_id: int,
    filenames: list[str],
    *,
    tag_ids: list[int] | None = None,
    caption_from_prompt: bool = True,
    pornographic_filenames: list[str] | None = None,
) -> dict:
    """把选中的候选图入库（幂等：已入库的按「跳过」返回，不报错）。"""
    run = await db.get(GenerationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="出图批次不存在")
    if not filenames:
        raise HTTPException(status_code=400, detail="请至少选择一张图")
    pornographic = set(pornographic_filenames or [])
    if pornographic:
        if str(run.workflow_hash or "").startswith("ark:"):
            raise HTTPException(
                status_code=400,
                detail="云端出图不支持色情图片标记",
            )
        unknown = sorted(pornographic - set(filenames))
        if unknown:
            raise HTTPException(
                status_code=400,
                detail=f"色情标记的文件不在本次入库列表：{', '.join(unknown)}",
            )
    # 已丢弃的批次：候选目录已被删，逐张都会走「文件不存在」skipped 却不报错 ——
    # 用户以为入库成功。这里提前拦成 400（running/queued 的半批入库是既有用法，不在此改变）。
    if run.status == "cancelled":
        raise HTTPException(status_code=400, detail="本批已丢弃，候选图已清理，无法入库")

    if tag_ids:
        # 无效标签 id 会在 flush 时撞外键抛 IntegrityError（500），提前拦成 400
        rows = await db.execute(select(Tag.id).where(Tag.id.in_(tag_ids)))
        known = {r[0] for r in rows.all()}
        missing = [t for t in tag_ids if t not in known]
        if missing:
            raise HTTPException(
                status_code=400,
                detail=f"标签不存在：{', '.join(str(t) for t in missing)}",
            )

    folder = _run_dir(run)
    imported_ids: list[str] = []
    quality_status = _generated_quality_status()
    try:
        raw_reference_ids = json.loads(run.reference_ids or "[]")
    except (TypeError, ValueError):
        raw_reference_ids = []
    if not isinstance(raw_reference_ids, list):
        raw_reference_ids = []
    reference_ids = [str(x) for x in raw_reference_ids]
    # 本次已入库素材的 (file_path, thumbnail_path)：任一后续条目失败时要把它们的文件删掉，
    # 否则「文件已复制、DB 行随事务回滚」→ 磁盘上留孤儿图（找不到、也占空间）
    created_files: list[tuple[str, str | None]] = []
    skipped: list[dict] = []
    for name in filenames:
        # 只允许批次目录内的文件名，防路径穿越（../ 之类）
        path = folder / Path(name).name
        if not path.exists():
            skipped.append({"filename": name, "reason": "文件不存在"})
            continue
        try:
            insp = await create_inspiration_from_file(
                db,
                src_path=path,
                source_type="generated",
                generation_run_id=run.id,
                is_ai_generated=True,
                tag_ids=tag_ids,
                caption=run.prompt if caption_from_prompt else None,
                quality_status=quality_status,
                quality_reviewed_by="auto",
                is_pornographic=name in pornographic,
            )
            imported_ids.append(insp.id)
            created_files.append((insp.file_path, insp.thumbnail_path))
            await _copy_reference_bloggers(db, insp.id, reference_ids)
        except HTTPException as exc:
            if exc.status_code == 409:
                skipped.append({"filename": name, "reason": "已存在（内容重复）"})
                continue
            await _rollback_created(db, created_files)
            raise
        except Exception:
            await _rollback_created(db, created_files)
            raise

    # commit 自身也可能失败（约束冲突/磁盘/锁超时）：此时文件已复制、DB 行随回滚消失，
    # 必须同样走 _rollback_created，否则磁盘上留下找不到的孤儿图（循环内异常已单独处理）。
    try:
        await db.commit()
    except Exception:
        await _rollback_created(db, created_files)
        raise
    return {
        "imported": len(imported_ids),
        "skipped": len(skipped),
        "ids": imported_ids,
        "skipped_items": skipped,
    }


async def discard_run(db: AsyncSession, run_id: int) -> dict:
    """删除批次：清掉候选目录并**删除记录**（不删已入库素材）。

    为什么删行而不是标记 cancelled：用户点「删除」的预期就是它从生成历史里消失。
    已入库的素材不受影响 —— ``inspirations.generation_run_id`` 是 ``ON DELETE SET NULL``，
    删行后它们变成独立素材（与 ``models/generation.py`` 模块注释描述一致）。
    """
    run = await db.get(GenerationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="出图批次不存在")

    # 执行中的批次不能丢目录：runner 还在往这个目录写，删了会撞 FileNotFoundError
    # 把任务搞成「未知异常」，而批次状态已经是 cancelled，两边对不上。
    if run.status in ("queued", "running", "waiting_vram"):
        raise HTTPException(
            status_code=400,
            detail="本批仍在生成中：请先取消，等任务停止后再丢弃",
        )
    if run.task_id:
        task = await db.get(TaskQueue, run.task_id)
        if task is not None and task.status in ("pending", "running"):
            raise HTTPException(status_code=400, detail="任务尚未停止（排队中/执行中），请先取消再丢弃")

    folder = _run_dir(run)
    removed = 0
    if folder.exists():
        removed = len(list(folder.glob(f"*{CANDIDATE_SUFFIX}")))
        # 目录是我们自己按 run_id 建的，删前再确认一次前缀（防御性：batch_dir 可被写坏）
        if str(folder.resolve()).startswith(str(settings.storage_root.resolve())):
            await asyncio.to_thread(shutil.rmtree, folder, True)

    # 删行而不是置 cancelled：置状态的话历史里仍留着一条记录，用户会认为「没删掉」。
    # 先把引用本批次的素材显式解绑（generation_run_id -> NULL），**不依赖** FK 的
    # ON DELETE SET NULL：本库 inspirations 上曾出现重复外键，SQLite 按最后一条生效，
    # 靠反射赌行为不可靠；显式解绑在哪种建表结果下都正确，且素材照样保活。
    from sqlalchemy import update

    await db.execute(
        update(Inspiration).where(Inspiration.generation_run_id == run.id).values(generation_run_id=None)
    )
    await db.delete(run)
    await db.commit()
    return {"removed_files": removed, "status": "deleted"}


"""列表里每批最多带几张候选图（缩略图条）：再多也只是复制候选区"""
LIST_CANDIDATES_LIMIT = 4

"""多姿态合并行最多带几张缩略图（展开行仍给全部候选）"""
GROUP_CANDIDATES_LIMIT = 8


def _merged_run_status(runs: list[GenerationRun]) -> str:
    """多姿态组的聚合状态：有在跑的就显示在跑，全失败/全取消才显示对应终态。"""
    statuses = [run.status for run in runs]
    for active in ("running", "waiting_vram", "queued"):
        if active in statuses:
            return active
    if statuses and all(status == "failed" for status in statuses):
        return "failed"
    if statuses and all(status == "cancelled" for status in statuses):
        return "cancelled"
    return "done"


"""缩略图宽度（基准）：历史列表用 256px，约 20 KB/张"""
THUMB_WIDTH = 256


def ensure_thumbnail(source: Path, width: int = THUMB_WIDTH) -> Path | None:
    """返回候选图的缩略图路径（存在则直接复用；不存在则生成）。

    同步函数（Pillow 解码 + 编码），调用方用 ``asyncio.to_thread`` 包起来。

    缓存失效判据是 **mtime 比较**：候选图文件被重生成时（同文件名换内容）mtime 会变，
    缩略图自动重建，不需要额外的版本号。

    Args:
        source: 原图路径（PNG）。
        width: 目标宽度（等比缩放，最长边不超过它）。

    Returns:
        缩略图路径；Pillow 解不开（文件损坏/不是图片）时返回 None，由调用方退回原图。
    """
    from PIL import Image  # 延迟导入：列表/创建批次等热路径不需要 Pillow

    thumb_dir = source.parent / ".thumbs"
    target = thumb_dir / f"{source.stem}_w{width}.jpg"
    try:
        if target.exists() and target.stat().st_mtime >= source.stat().st_mtime:
            return target
        thumb_dir.mkdir(parents=True, exist_ok=True)
        with Image.open(source) as image:
            rgb = image.convert("RGB")
            rgb.thumbnail((width, width))
            # quality=82：256px 缩略图约 20 KB，肉眼与 UI 用途足够
            rgb.save(target, "JPEG", quality=82, optimize=True)
        return target
    except Exception as exc:  # noqa: BLE001 —— 缩略图失败不能影响看图，退回原图
        logger.warning(f"生成缩略图失败（退回原图）：{source} → {exc}")
        return None


def _list_candidates(folder: Path) -> tuple[bool, list[str]]:
    """列出批次目录里的候选图文件名，并回报目录是否存在。

    为什么要回报「存在」：只凭「没文件」判断「图已清理」会冤枉排队中/生成中的批次
    （目录还没建或还没出图）。纯同步 IO，调用方放线程池。

    Returns:
        (目录是否存在, 候选图文件名列表（按名排序，不含 .thumbs 子目录）)。
    """
    if not folder.is_dir():
        return False, []
    return True, sorted(p.name for p in folder.glob(f"*{CANDIDATE_SUFFIX}"))


def thumb_url(run_id: int, filename: str) -> str:
    """候选图的缩略图地址（走同一个文件接口，加 w 参数触发缩略图）。"""
    return f"/api/generate/runs/{run_id}/candidates/{filename}?w={THUMB_WIDTH}"


"""批次终态：只有终态才谈得上「候选图被清理」"""
TERMINAL_STATUSES = ("done", "failed", "cancelled")


def _serialize_run(
    run: GenerationRun,
    *,
    candidates: list[str],
    imported_count: int,
    folder_exists: bool,
    candidate_total: int | None = None,
) -> dict:
    """把一行批次序列化成列表项（保留原有字段，另加 P0 三件套）。"""
    params = _params_of(run)
    # prompt / negative 已单独返回，params 里的副本不再重复（列表最多 100 条）
    params.pop("prompt", None)
    params.pop("negative", None)
    return {
        "id": run.id,
        "kind": run.kind,
        "status": run.status,
        "prompt": run.prompt,
        "negative": run.negative,
        "params": params,
        "model_key": run.model_key,
        "workflow_name": run.workflow_name,
        "total": run.total,
        "done": run.done,
        "failed": run.failed,
        "error": run.error,
        "created_at": format_utc(run.created_at),
        "updated_at": format_utc(run.updated_at),
        # ── 列表增强（P0 A1）：缩略图条 + 已入库张数 + 目录是否还在 ──
        "candidates": [{"filename": name, "thumb_url": thumb_url(run.id, name)} for name in candidates],
        # 候选图总数（candidates 最多带 LIST_CANDIDATES_LIMIT 张缩略图）
        "candidate_total": (candidate_total if candidate_total is not None else len(candidates)),
        "imported_count": imported_count,
        # ── 多姿态分组（2026-11-03）：group_id 为空即单批次 ──
        # 组内每个条目仍保留自己的 id（代表批次 = 组内最新批次，操作以它为准）；
        # run_ids 供前端展开时逐批拉详情、入库/删除时逐批调用接口。
        "group_id": run.group_id,
        "run_ids": [run.id],
        # 终态 + 目录不在 = 真被清理过；排队/生成中目录还没建，不能显示「图已清理」
        "files_missing": (not folder_exists) and run.status in TERMINAL_STATUSES,
        # ── 用户标注与保留期（P1）──
        "favorite": bool(run.favorite),
        "title": run.title,
        "note": run.note,
        # 保留期截止时间：收藏批次不清理，给 None（前端显示「已收藏，不自动清理」）
        "expires_at": None
        if run.favorite
        else format_utc(run.created_at + timedelta(days=settings.image_gen_keep_candidates_days)),
    }


async def _imported_counts(db: AsyncSession, run_ids: list[int]) -> dict[int, int]:
    """按批次统计已入库素材数（一条聚合 SQL；列表**不**逐文件算哈希）。"""
    if not run_ids:
        return {}
    rows = await db.execute(
        select(Inspiration.generation_run_id, func.count())
        .where(
            Inspiration.generation_run_id.in_(run_ids),
            Inspiration.deleted_at.is_(None),
        )
        .group_by(Inspiration.generation_run_id)
    )
    return {int(run_id): int(count) for run_id, count in rows.all()}


def _apply_run_filters(stmt, filters: dict):
    """把筛选条件翻译成 where 子句（列表与计数共用，避免两边口径漂移）。"""
    if filters.get("kind"):
        stmt = stmt.where(GenerationRun.kind == filters["kind"])
    if filters.get("model_key"):
        stmt = stmt.where(GenerationRun.model_key == filters["model_key"])
    if filters.get("status"):
        stmt = stmt.where(GenerationRun.status == filters["status"])
    if filters.get("q"):
        # 关键字同时匹配描述与负面词：用户记不清写在哪一边
        like = f"%{filters['q']}%"
        stmt = stmt.where(or_(GenerationRun.prompt.like(like), GenerationRun.negative.like(like)))
    if filters.get("reference_id"):
        # reference_ids 是 JSON 数组字符串；用带引号的 LIKE 命中完整 id，避免前缀误伤
        stmt = stmt.where(GenerationRun.reference_ids.like(f'%"{filters["reference_id"]}"%'))
    if filters.get("since"):
        stmt = stmt.where(GenerationRun.created_at >= filters["since"])
    if filters.get("until"):
        stmt = stmt.where(GenerationRun.created_at < filters["until"])
    if filters.get("favorite") is not None:
        stmt = stmt.where(GenerationRun.favorite == filters["favorite"])
    if filters.get("has_imported") is not None:
        imported_subq = select(Inspiration.generation_run_id).where(
            Inspiration.generation_run_id.is_not(None),
            Inspiration.deleted_at.is_(None),
        )
        if filters["has_imported"]:
            stmt = stmt.where(GenerationRun.id.in_(imported_subq))
        else:
            stmt = stmt.where(GenerationRun.id.not_in(imported_subq))
    return stmt


async def list_runs(
    db: AsyncSession,
    *,
    page: int = 1,
    size: int = 20,
    kind: str | None = None,
    model_key: str | None = None,
    status: str | None = None,
    has_imported: bool | None = None,
    q: str | None = None,
    reference_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    favorite: bool | None = None,
) -> dict:
    """生成历史（分页 + 筛选），供出图页历史区使用。

    为什么不用旧的 ``recent_runs`` 直接改成带参：它是「最近 N 条」的语义，仍有调用方；
    这里返回 ``{items, total, page, size}``，前端据此做服务端分页。

    Args:
        page: 页码（从 1 开始）。
        size: 每页条数。
        kind: t2i / i2i。
        model_key: 档位 key。
        status: 批次状态。
        has_imported: True 只看有入库的批次；False 只看没入库的。
        q: 关键字（匹配描述或负面词）。
        reference_id: 参考素材 id（精确命中 JSON 数组里的那一项）。
        since / until: 创建时间区间（左闭右开）。

    Returns:
        ``{"items": [...], "total": n, "page": p, "size": s}``；items 每项含
        ``candidates``（最多 4 张 + 缩略图地址）、``imported_count``、``files_missing``。
    """
    filters = {
        "kind": kind,
        "model_key": model_key,
        "status": status,
        "has_imported": has_imported,
        "q": (q or "").strip() or None,
        "reference_id": (reference_id or "").strip() or None,
        "since": since,
        "until": until,
        "favorite": favorite,
    }

    base = _apply_run_filters(select(GenerationRun), filters)
    page = max(1, page)
    size = max(1, size)

    # ── 多姿态分组分页（2026-11-03）──
    # group_id 非空的批次属于同一次「多姿态提交」，历史里合并成一行；
    # group_id 为空的是单批次，各自独立成行。两类分别查询/计数后在内存里
    # 按创建时间合并排序再切页（组数不会大到需要 SQL 窗口函数）。
    group_query = (
        base.with_only_columns(
            GenerationRun.group_id.label("gid"),
            func.max(GenerationRun.created_at).label("sort_at"),
            func.max(GenerationRun.id).label("sort_id"),
        )
        .where(GenerationRun.group_id.is_not(None))
        .group_by(GenerationRun.group_id)
        .order_by(
            func.max(GenerationRun.created_at).desc(),
            func.max(GenerationRun.id).desc(),
        )
    )
    single_query = (
        base.with_only_columns(
            GenerationRun.id.label("rid"),
            GenerationRun.created_at.label("sort_at"),
        )
        .where(GenerationRun.group_id.is_(None))
        .order_by(GenerationRun.created_at.desc(), GenerationRun.id.desc())
    )
    group_total = int(
        (await db.execute(select(func.count()).select_from(group_query.subquery()))).scalar() or 0
    )
    single_total = int(
        (await db.execute(select(func.count()).select_from(single_query.subquery()))).scalar() or 0
    )
    total = group_total + single_total

    # 分别多取到当前页末尾，再统一排序/切页：组与单批次的排序键都是
    # (created_at, id)，放在一起排才能保证「最新在前」。
    need = (page - 1) * size + size
    entries: list[tuple[str, int | str, datetime, int]] = []
    if group_total:
        for gid, sort_at, sort_id in (await db.execute(group_query.limit(need))).all():
            entries.append(("group", gid, sort_at, sort_id))
    if single_total:
        for rid, sort_at in (await db.execute(single_query.limit(need))).all():
            entries.append(("single", rid, sort_at, rid))
    entries.sort(key=lambda item: (item[2], item[3]), reverse=True)
    page_entries = entries[(page - 1) * size : page * size]

    group_ids = [str(key) for kind, key, *_ in page_entries if kind == "group"]
    single_ids = [int(key) for kind, key, *_ in page_entries if kind == "single"]

    # 组内批次一次取回（**不加筛选**）：组里只要有一批命中筛选，整组都该完整展示，
    # 否则用户会看到「10 个姿态只显示 2 张」这种被筛选条件截断的假象。
    runs: list[GenerationRun] = []
    if group_ids:
        runs.extend(
            (await db.execute(select(GenerationRun).where(GenerationRun.group_id.in_(group_ids))))
            .scalars()
            .all()
        )
    if single_ids:
        runs.extend(
            (await db.execute(select(GenerationRun).where(GenerationRun.id.in_(single_ids)))).scalars().all()
        )
    groups: dict[tuple[str, int | str], list[GenerationRun]] = {}
    for run in runs:
        key: tuple[str, int | str] = ("group", run.group_id) if run.group_id else ("single", run.id)
        groups.setdefault(key, []).append(run)

    imported_counts = await _imported_counts(db, [run.id for run in runs])
    exists_by_run: dict[int, tuple[bool, list[str]]] = {}
    listed = await asyncio.gather(*[asyncio.to_thread(_list_candidates, _run_dir(run)) for run in runs])
    for run, item in zip(runs, listed, strict=True):
        exists_by_run[run.id] = item

    items: list[dict] = []
    for kind, key, *_ in page_entries:
        run_list = sorted(groups.get((kind, key), []), key=lambda r: r.id)
        if not run_list:
            continue
        rep = run_list[-1]
        if kind == "single":
            exists, filenames = exists_by_run[rep.id]
            items.append(
                _serialize_run(
                    rep,
                    candidates=filenames[:LIST_CANDIDATES_LIMIT],
                    imported_count=imported_counts.get(rep.id, 0),
                    folder_exists=exists,
                    candidate_total=len(filenames),
                )
            )
            continue

        # 合并组：候选图带 run_id，前端据此按批入库；状态/总数取组内聚合。
        candidates: list[dict] = []
        for run in run_list:
            _exists, filenames = exists_by_run[run.id]
            for name in filenames:
                candidates.append(
                    {
                        "filename": name,
                        "thumb_url": thumb_url(run.id, name),
                        "run_id": run.id,
                    }
                )
        favorite = any(run.favorite for run in run_list)
        merged = _serialize_run(
            rep,
            candidates=[],
            imported_count=sum(imported_counts.get(run.id, 0) for run in run_list),
            folder_exists=any(exists_by_run[run.id][0] for run in run_list),
            candidate_total=len(candidates),
        )
        merged.update(
            {
                "candidates": candidates[:GROUP_CANDIDATES_LIMIT],
                "candidate_total": len(candidates),
                "id": rep.id,
                "group_id": rep.group_id,
                "run_ids": [run.id for run in run_list],
                "total": sum(run.total for run in run_list),
                "done": sum(run.done for run in run_list),
                "failed": sum(run.failed for run in run_list),
                "status": _merged_run_status(run_list),
                "error": next((run.error for run in run_list if run.error), rep.error),
                "favorite": favorite,
                "files_missing": (not any(exists_by_run[run.id][0] for run in run_list))
                and all(run.status in TERMINAL_STATUSES for run in run_list),
                "expires_at": None
                if favorite
                else format_utc(rep.created_at + timedelta(days=settings.image_gen_keep_candidates_days)),
            }
        )
        items.append(merged)

    return {
        "items": items,
        "total": total,
        "page": page,
        "size": size,
        # 保留期天数：前端用它显示「图还剩 N 天」（收藏批次不清理）
        "keep_days": settings.image_gen_keep_candidates_days,
    }


async def update_run_meta(
    db: AsyncSession,
    run_id: int,
    *,
    favorite: bool | None = None,
    title: str | None = None,
    note: str | None = None,
    clear_title: bool = False,
    clear_note: bool = False,
) -> dict:
    """更新批次的用户标注（收藏 / 命名 / 备注）。

    为什么用「显式 clear_*」而不是 `None` 表示清空：PATCH 语义里 `None` 通常表示
    「本次不改」，要清空得给一个明确信号（否则前端没法把已填的备注删掉）。

    注意：本函数**不推进 `updated_at`**（显式保留原值）。它代表生成状态的最后变更，
    统计卡的「均耗时」依赖它——收藏/改名若刷新它，几十天前的旧批次会把均值拉到几天。

    Args:
        favorite: 是否收藏（收藏批次不参与过期清理）。
        title: 新命名（≤64 字，空白按清空处理）。
        note: 新备注（≤2000 字，空白按清空处理）。
        clear_title / clear_note: 显式清空对应字段。

    Returns:
        更新后的批次摘要（与列表项同形，便于前端原地替换）。

    Raises:
        HTTPException: 404 批次不存在 / 400 字段超长。
    """
    run = await db.get(GenerationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="出图批次不存在")

    # 显式带上「updated_at = 原值」：本函数只改用户标注，不能让统计卡的均耗时
    # 把收藏/改名当成一次生成（updated_at 只应随生成状态推进）。
    values: dict = {"updated_at": GenerationRun.updated_at}
    if favorite is not None:
        values["favorite"] = bool(favorite)
    if clear_title:
        values["title"] = None
    elif title is not None:
        text = title.strip()
        if len(text) > 64:
            raise HTTPException(status_code=400, detail="命名最多 64 个字")
        values["title"] = text or None
    if clear_note:
        values["note"] = None
    elif note is not None:
        text = note.strip()
        if len(text) > 2000:
            raise HTTPException(status_code=400, detail="备注最多 2000 个字")
        values["note"] = text or None

    result = await db.execute(update(GenerationRun).where(GenerationRun.id == run_id).values(**values))
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="出图批次不存在")
    await db.commit()
    await db.refresh(run)

    imported = await _imported_counts(db, [run.id])
    exists, filenames = await asyncio.to_thread(_list_candidates, _run_dir(run))
    return _serialize_run(
        run,
        candidates=filenames[:LIST_CANDIDATES_LIMIT],
        imported_count=imported.get(run.id, 0),
        folder_exists=exists,
        candidate_total=len(filenames),
    )


"""导出最多行数：足够覆盖当前历史规模，又不会让浏览器卡死"""
EXPORT_MAX_ROWS = 5000

"""CSV 列顺序（与前端表格列对齐，便于人读；不含大字段 params_json）"""
EXPORT_COLUMNS = (
    "id",
    "created_at",
    "status",
    "kind",
    "model_key",
    "total",
    "done",
    "failed",
    "imported_count",
    "favorite",
    "title",
    "prompt",
    "negative",
    "error",
    # 换姿势批次：导出里带上姿势 id，方便事后按姿势筛选/复现（一键出图几百批时尤其需要）
    "pose_id",
)


async def export_runs(
    db: AsyncSession,
    *,
    fmt: str = "csv",
    kind: str | None = None,
    model_key: str | None = None,
    status: str | None = None,
    has_imported: bool | None = None,
    favorite: bool | None = None,
    q: str | None = None,
    reference_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> tuple[str, str]:
    """导出生成历史（CSV / JSON 文本 + 建议文件名）。

    与 ``list_runs`` **共用同一套筛选**（`_apply_run_filters`），保证「导出的是你筛出来的」。
    不返回候选文件，只导出参数台账与统计；候选图本身是 1.6 MB/张的 PNG，不适合塞进导出。

    Args:
        fmt: ``csv`` 或 ``json``。
        ds..until: 与列表接口同名同义。

    Returns:
        ``(filename, text)``；CSV 文本**不含 BOM**（由路由统一加，避免二次编码）。

    Raises:
        HTTPException: fmt 非法。
    """
    if fmt not in ("csv", "json"):
        raise HTTPException(status_code=400, detail="导出格式只支持 csv / json")

    filters = {
        "kind": kind,
        "model_key": model_key,
        "status": status,
        "has_imported": has_imported,
        "favorite": favorite,
        "q": (q or "").strip() or None,
        "reference_id": (reference_id or "").strip() or None,
        "since": since,
        "until": until,
    }
    rows = (
        (
            await db.execute(
                _apply_run_filters(select(GenerationRun), filters)
                .order_by(GenerationRun.created_at.desc(), GenerationRun.id.desc())
                .limit(EXPORT_MAX_ROWS)
            )
        )
        .scalars()
        .all()
    )

    imported = await _imported_counts(db, [run.id for run in rows])
    records = [
        {
            "id": run.id,
            "created_at": format_utc(run.created_at),
            "status": run.status,
            "kind": run.kind,
            "model_key": run.model_key,
            "total": run.total,
            "done": run.done,
            "failed": run.failed,
            "imported_count": imported.get(run.id, 0),
            "favorite": bool(run.favorite),
            "title": run.title or "",
            "prompt": run.prompt or "",
            "negative": run.negative or "",
            "error": run.error or "",
            "pose_id": str(_params_of(run).get("pose_id") or ""),
        }
        for run in rows
    ]

    stamp = utcnow().strftime("%Y%m%d-%H%M")
    if fmt == "json":
        import json as _json

        return (
            f"generate-history-{stamp}.json",
            _json.dumps(records, ensure_ascii=False, indent=2),
        )

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=EXPORT_COLUMNS, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(records)
    return (f"generate-history-{stamp}.csv", buffer.getvalue())


"""自动命名的字数上限（前端命名框 64，但标题要短到能一眼看完）"""
AUTO_TITLE_MAX_CHARS = 20


def _clean_title(raw: str) -> str:
    """清洗模型输出：去引号/换行/列表符号，压缩空白，截到 20 字。"""
    text = (raw or "").strip()
    text = text.strip("\"'“”‘’")
    text = re.sub(r"^[-*#\s]+", "", text)
    text = re.sub(r"\s+", "", text)
    return text[:AUTO_TITLE_MAX_CHARS]


def fallback_title(prompt: str) -> str:
    """模型不可用时的兜底标题：描述前 20 字（去空白）。"""
    compact = re.sub(r"\s+", "", (prompt or "").strip())
    return compact[:AUTO_TITLE_MAX_CHARS] or "未命名批次"


async def auto_title_for_run(db: AsyncSession, run_id: int) -> dict:
    """用本地模型给批次起一个短标题（不写库，返回建议值）。

    不直接写 `title` 的原因：标题是用户可改的元数据，让模型直接落库会覆盖手填内容；
    走「返回建议 → 前端填入 → 用户确认保存」的路径，写入仍然只有 PATCH 一个入口。

    Args:
        run_id: 批次 ID。

    Returns:
        ``{"title": 建议标题, "source": "ai"|"fallback"}``；批次不存在抛 404。

    Raises:
        HTTPException: 404（批次不存在）。
    """
    run = await db.get(GenerationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="出图批次不存在")

    prompt = (run.prompt or "").strip()
    if not prompt:
        return {"title": fallback_title(prompt), "source": "fallback"}

    instruction = (
        "请把下面这段出图描述概括成不超过 20 个汉字的中文短标题，"
        "用于在生成历史里一眼认出这一批。只输出标题本身：不要引号、不要标点收尾、"
        "不要解释、不要分行。\n\n描述："
    )
    payload = {
        "model": settings.ollama_vision_model,
        "messages": [{"role": "user", "content": instruction + prompt[:1000]}],
        "stream": False,
        "options": {"temperature": 0.2, "num_predict": 64},
    }
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(f"{settings.ollama_base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
        content = (data.get("message") or {}).get("content") or ""
        title = _clean_title(content)
        if title:
            return {"title": title, "source": "ai"}
        # 模型回了空内容：同样走兜底，不让前端拿到空标题
        return {"title": fallback_title(prompt), "source": "fallback"}
    except Exception as exc:  # noqa: BLE001 —— 命名失败绝不能让接口 500
        # 用 repr：连接类异常（如 ConnectError）的 str 可能是空串，日志里要能看出类型
        logger.warning(f"自动命名失败（回退为描述前 {AUTO_TITLE_MAX_CHARS} 字）：{exc!r}")
        return {"title": fallback_title(prompt), "source": "fallback"}


async def run_stats(db: AsyncSession, days: int = 30) -> dict:
    """近 N 天的出图统计（历史区顶部数字卡）。

    - ``import_rate`` = 已入库张数 / 出图张数（按 **入库素材数** 而非批次数，
      因为一批可能只入库其中一张）；
    - ``avg_duration_s`` 用 `updated_at - created_at`（含排队等待，文案要写「含排队」）；
    - 一个批次都没有时返回全 0，不报错（新库/清空历史后前端正常显示空卡）。

    Args:
        days: 统计窗口（天），`<=0` 时按全部历史统计。

    Returns:
        ``{runs, images, imported_images, import_rate, avg_duration_s, failure_rate,
        by_model: [{model_key, runs, images}], days}``。
    """
    cutoff = utcnow() - timedelta(days=days) if days > 0 else None
    conditions = [GenerationRun.created_at >= cutoff] if cutoff else []

    rows = (await db.execute(select(GenerationRun).where(*conditions))).scalars().all()
    run_ids = [r.id for r in rows]

    images = sum(int(r.total or 0) for r in rows)
    imported_images = 0
    if run_ids:
        imported_images = (
            await db.execute(
                select(func.count())
                .select_from(Inspiration)
                .where(
                    Inspiration.generation_run_id.in_(run_ids),
                    Inspiration.deleted_at.is_(None),
                )
            )
        ).scalar() or 0

    durations = [(r.updated_at - r.created_at).total_seconds() for r in rows if r.updated_at and r.created_at]
    failed = sum(1 for r in rows if r.status == "failed")
    by_model: dict[str, dict] = {}
    for run in rows:
        item = by_model.setdefault(run.model_key or "unknown", {"runs": 0, "images": 0})
        item["runs"] += 1
        item["images"] += int(run.total or 0)

    return {
        "days": days,
        "runs": len(rows),
        "images": images,
        "imported_images": imported_images,
        "import_rate": round(imported_images / images, 4) if images else 0,
        "avg_duration_s": round(sum(durations) / len(durations), 1) if durations else 0,
        "failure_rate": round(failed / len(rows), 4) if rows else 0,
        "by_model": [
            {"model_key": key, **value}
            for key, value in sorted(by_model.items(), key=lambda kv: -kv[1]["runs"])
        ],
    }


async def recent_runs(db: AsyncSession, limit: int = 20) -> list[dict]:
    """最近的出图批次（兼容旧调用：等价于 ``list_runs(size=limit)["items"]``）。

    返回**完整** prompt 与参数快照：前端历史表可展开看全文，此前截到 120 字会让
    展开行也看不到后半段。时间统一走 ``format_utc``（带 Z），否则前端
    ``new Date()`` 会把 naive UTC 当本地时间，UTC+8 下整体早 8 小时。
    """
    return (await list_runs(db, page=1, size=limit))["items"]


async def retry_run(db: AsyncSession, run_id: int, seed: int = 0) -> dict:
    """同参数再生成一次（可指定 seed 复现/变体）。

    刻意**新建一个批次**而不是复用原批次：生成历史保留「哪次参数产出了哪张图」，
    复用会让原批次的 done/total 与候选文件互相覆盖，等于丢掉可复现性。

    Args:
        seed: 0 = 随机新 seed；>0 则用它（复现某张图）。
    """
    run = await db.get(GenerationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="出图批次不存在")

    params = _params_of(run)
    payload = {
        "kind": run.kind,
        # 云端批次保存了原始用户描述；直接用 run.prompt 会把已包装模板再包一次。
        "prompt": (str(params.get("user_prompt") or "") if "user_prompt" in params else run.prompt),
        "negative": run.negative,
        "width": params.get("width"),
        "height": params.get("height"),
        "steps": params.get("steps"),
        "cfg": params.get("cfg"),
        "count": params.get("count") or run.total or 1,
        "model_key": run.model_key,
        "reference_ids": json.loads(run.reference_ids or "[]"),
        "pose_id": params.get("pose_id"),
        # P1-4：云端档位的 size/watermark 不在宽高/steps 里，重跑与单张重出必须原样带上，
        # 否则「同参重跑」会悄悄退回默认 1536x2048 + 水印关
        "size": params.get("size"),
        "watermark": params.get("watermark"),
        "seed": seed,
    }
    return await create_run(db, payload)


async def regenerate_candidate(
    db: AsyncSession,
    run_id: int,
    filename: str,
    seed: int = 0,
    group_id: str | None = None,
) -> dict:
    """对**单张**候选图换 seed 重出（新建一个只含 1 张的批次）。

    为什么单独一个入口而不是复用 ``retry_run``：整批重跑会重出全部 4 张，而用户通常
    只对其中一张不满意（构图差/手崩了）。单张重出把成本压到 6.8 s（Z-Image），
    也避免旧批次里已入库的那几张被重新生成一遍。

    Args:
        run_id: 原批次 id。
        filename: 候选图文件名（形如 ``02_seed-123456.png``）；用于取出原 seed。
        seed: 新 seed；0 = 随机（不能沿用原 seed，否则出同一张）。
        group_id: 可选多姿态组 id；非空时写入新批次，历史按原组归并展示。
            不传时保持旧行为（新批次 group_id=NULL、单独一行）。

    Returns:
        与 :func:`create_run` 同结构（新批次）。
    """
    run = await db.get(GenerationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="出图批次不存在")

    # 原 seed 只用于提示，不参与生成（沿用就等于重出同一张图）
    original_seed = 0
    stem = Path(filename).stem
    _, _, seed_str = stem.partition("_seed-")
    original_seed = int(seed_str) if seed_str.isdigit() else 0

    params = _params_of(run)
    payload = {
        "kind": run.kind,
        "prompt": (str(params.get("user_prompt") or "") if "user_prompt" in params else run.prompt),
        "negative": run.negative,
        "width": params.get("width"),
        "height": params.get("height"),
        "steps": params.get("steps"),
        "cfg": params.get("cfg"),
        "count": 1,
        "model_key": run.model_key,
        "reference_ids": json.loads(run.reference_ids or "[]"),
        "pose_id": params.get("pose_id"),
        # P1-4：云端档位的 size/watermark 不在宽高/steps 里，重跑与单张重出必须原样带上，
        # 否则「同参重跑」会悄悄退回默认 1536x2048 + 水印关
        "size": params.get("size"),
        "watermark": params.get("watermark"),
        "seed": seed,
        # 多姿态重出一张：带上原组 id，历史才能并回同一行（不传则 NULL=单行）
        "group_id": group_id,
    }
    out = await create_run(db, payload)
    out["original_seed"] = original_seed
    out["source_run_id"] = run_id
    return out


async def reconcile_stale_generation_runs(db: AsyncSession) -> dict:
    """收尾停滞的 running 出图批次（2026-11-06 数据库审查 P1-3）。

    判据：批次仍 running，且满足任一：
    - task_id 为空 / 对应任务已不存在 / 任务已终态；
    - 批次 updated_at 超过 ``settings.image_gen_stale_run_hours``（例如 worker 崩溃后
      task_queue 行被清掉，批次没有执行器再推进）。

    收尾为 failed 并写 error，后续候选目录由正常过期清理处理；收藏批次不在这里删除。
    """
    cutoff = utcnow() - timedelta(hours=settings.image_gen_stale_run_hours)
    terminal = ("success", "failed", "cancelled")
    rows = (await db.execute(select(GenerationRun).where(GenerationRun.status == "running"))).scalars().all()
    reconciled = 0
    for run in rows:
        task = await db.get(TaskQueue, run.task_id) if run.task_id else None
        reason: str | None = None
        if task is None:
            reason = "关联任务不存在，启动对账标记失败"
        elif task.status in terminal:
            reason = f"关联任务已是终态 {task.status}，启动对账标记失败"
        elif run.updated_at and run.updated_at < cutoff:
            reason = f"批次 running 超过 {settings.image_gen_stale_run_hours} 小时无更新，按停滞对账标记失败"
        if reason is None:
            continue
        run.status = "failed"
        run.error = reason
        reconciled += 1
    if reconciled:
        await db.commit()
        logger.warning("[出图对账] 收尾 %s 个停滞 running 批次", reconciled)
    return {"reconciled": reconciled}


async def cleanup_expired_runs(db: AsyncSession, days: int | None = None) -> dict:
    """清理过期候选目录（不动已入库素材、不删历史记录）。

    规则：终态批次（done/failed/cancelled）且创建时间早于 ``days`` 天的，删掉它的
    候选目录；数据库行保留——生成历史仍可查，只是图不在地上了（反正用户没确认入库）。

    Args:
        days: 保留天数（缺省取 ``settings.image_gen_keep_candidates_days``）。

    Returns:
        ``{"scanned": 批次数, "removed": 删掉的目录数, "freed_dirs": [...],
        "skipped_favorites": 因收藏被跳过的批次数}``
    """
    keep_days = days if days is not None else settings.image_gen_keep_candidates_days
    if keep_days <= 0:
        return {"scanned": 0, "removed": 0, "skipped_favorites": 0}

    # 先对账停滞 running（任务被清掉/终态/超时），否则 running 永远不会进入过期清理
    await reconcile_stale_generation_runs(db)

    cutoff = utcnow() - timedelta(days=keep_days)
    # 收藏批次不清理：用户点星标就是「这批我要留着」；清理返回里单独回报跳过数，
    # 避免「为什么我的图还在/没了」无从解释
    expired = await db.execute(
        select(GenerationRun).where(
            GenerationRun.status.in_(("done", "failed", "cancelled")),
            GenerationRun.created_at < cutoff,
        )
    )
    expired_runs = expired.scalars().all()
    # 收藏批次不清理：用户点星标就是「这批我要留着」；返回里单独回报跳过数，
    # 避免「为什么我的图还在/没了」无从解释
    runs = [run for run in expired_runs if not run.favorite]
    skipped_favorites = len(expired_runs) - len(runs)
    removed: list[str] = []
    for run in runs:
        folder = _run_dir(run)
        if not folder.exists():
            continue
        # 删除前再确认目录落在 storage_root 内（batch_dir 是从 DB 读出来的，防写坏）
        try:
            if str(folder.resolve()).startswith(str(settings.storage_root.resolve())):
                await asyncio.to_thread(shutil.rmtree, folder, True)
                removed.append(run.batch_dir)
        except OSError as exc:
            logger.warning(f"清理候选目录失败（忽略）{folder}: {exc}")
    if removed:
        logger.info(f"[出图清理] 删除 {len(removed)} 个过期候选目录（保留 {keep_days} 天）")
    return {
        "scanned": len(runs),
        "removed": len(removed),
        "skipped_favorites": skipped_favorites,
    }
