"""出图批次的业务层：建批次、列候选、确认入库、丢弃。

与任务执行器的分工：

- 本模块管**用户可见的动作**（提交/查看/入库/丢弃），全部在请求内完成，快；
- 真正跑图在 ``task_runners/image_gen.py``，通过任务队列异步执行。

「候选区」是这里的核心概念：图先生成到 ``storage/generated/<run_id>/``，
用户在界面上勾选后才复制进素材库。这样废图不会占库容、不会被统计、也不进打标队列。
"""

from __future__ import annotations

import asyncio
import json
import re
import logging
import random
import shutil
from datetime import UTC as UTC, datetime as datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select, update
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
from app.services.generation_history_service import (
    CANDIDATE_SUFFIX as CANDIDATE_SUFFIX,
    EXPORT_COLUMNS as EXPORT_COLUMNS,
    EXPORT_MAX_ROWS as EXPORT_MAX_ROWS,
    GROUP_CANDIDATES_LIMIT as GROUP_CANDIDATES_LIMIT,
    LIST_CANDIDATES_LIMIT as LIST_CANDIDATES_LIMIT,
    TERMINAL_STATUSES as TERMINAL_STATUSES,
    THUMB_WIDTH as THUMB_WIDTH,
    _apply_run_filters as _apply_run_filters,
    _imported_counts as _imported_counts,
    _list_candidates as _list_candidates,
    _merged_run_status as _merged_run_status,
    _run_dir as _run_dir,
    _serialize_run as _serialize_run,
    ensure_thumbnail as ensure_thumbnail,
    export_runs as export_runs,
    list_runs as list_runs,
    reconcile_stale_generation_runs as reconcile_stale_generation_runs,
    run_stats as run_stats,
    thumb_url as thumb_url,
    update_run_meta as update_run_meta,
)
from app.services.generation_budget import (
    _ark_budget_day_start as _ark_budget_day_start,
    _ark_run_estimated_cost as _ark_run_estimated_cost,
    _params_of as _params_of,
    ark_budget_exceeded as ark_budget_exceeded,
    ark_budget_spent as ark_budget_spent,
    ark_budget_used as ark_budget_used,
)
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

    await db.execute(
        update(Inspiration).where(Inspiration.generation_run_id == run.id).values(generation_run_id=None)
    )
    await db.delete(run)
    await db.commit()
    return {"removed_files": removed, "status": "deleted"}


"""列表里每批最多带几张候选图（缩略图条）：再多也只是复制候选区"""

"""多姿态合并行最多带几张缩略图（展开行仍给全部候选）"""


"""缩略图宽度（基准）：历史列表用 256px，约 20 KB/张"""


"""批次终态：只有终态才谈得上「候选图被清理」"""


"""导出最多行数：足够覆盖当前历史规模，又不会让浏览器卡死"""

"""CSV 列顺序（与前端表格列对齐，便于人读；不含大字段 params_json）"""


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
