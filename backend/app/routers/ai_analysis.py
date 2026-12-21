"""AI 子路由。"""

import asyncio
import csv
import functools
import io
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models.inspiration import Inspiration
from app.models.tag import InspirationTag, Tag
from app.services import ai_analysis_service as ai_svc
from app.services import ai_analysis_review as review_svc
from app.services import model_prompt as prompt_lib
from app.services.model_prompt import prompt_version as _prompt_version
from app.services.model_prompt import get_model_prompt
from app.services.ollama_utils import is_ollama_running, start_ollama
from app.services.spider_xhs.identity import (
    SPIDER_XHS_QUALITY_GATE_DETAIL,
    is_spider_xhs_source,
)
from app.services.task_runner import (
    MAX_MULTI_COMBINATIONS,
    create_batch_analyze_task,
    create_multi_analyze_task,
)
from app.services.task_runners.batch_analyze import MAX_MULTI_ANALYSIS_ITEMS
from app.services.task_runners.common import _chunked
from app.utils.csv_safety import sanitize_csv_cell
from app.schemas.ai_analysis import (
    ApplyPreviewOut,
    ApplyTaskCreatedOut,
    BatchAnalyzeRequest,
    MAX_BATCH_ANALYZE_IDS,
    RollbackTaskCreatedOut,
    TaskCompareApplyIn,
    TaskComparisonOut,
)

logger = logging.getLogger(__name__)
router = APIRouter()

# 分析提交串行锁：API 是单进程 uvicorn，多个提交入口都做「查 inflight → 建任务」，
# 两步之间若不串行，两个并发请求可能同时通过检查、各自建任务（暂停/重试/组合场景
# 会重复分析甚至重复落标签）。锁覆盖整个提交 handler；DB 读写/启动 Ollama 也在锁内，
# 提交频率远低于任务执行，串行成本可接受。
_SUBMIT_LOCK = asyncio.Lock()


def _serialize_submission(fn):
    """串行化分析提交入口（保留 FastAPI 依赖签名与测试直接调用能力）。"""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        async with _SUBMIT_LOCK:
            return await fn(*args, **kwargs)

    return wrapper


async def _check_ollama_before_analysis() -> tuple[bool, str | None]:
    """在提交分析任务前检查 Ollama 运行状态，未运行则尝试自动启动。

    返回:
        (is_running, message):
        - is_running=True  表示 Ollama 已在运行，message 为 None
        - is_running=False 表示 Ollama 未运行且尝试启动，message 为提示信息
    """
    if await is_ollama_running():
        return True, None

    start_msg = await start_ollama()
    # 无论成功与否都返回 is_running=False，让前端提示用户
    return False, start_msg or "Ollama 未运行，请确认后重试"


async def _exclude_inflight_ids(db: AsyncSession, inspiration_ids: list[str]) -> tuple[list[str], set[str]]:
    """过滤出「尚未在进行中」的素材 ID。

    进行中 = 已进入任一未完成 batch_analyze / multi_analyze 任务的素材（数据库
    任务队列真值，见 ``ai_svc.get_inflight_analysis_ids``）。2026-11-16（task-9）
    起单图分析也走该队列，API 进程内存队列已删除，只需查数据库。
    调度前必须排除，否则同一素材可能被多个任务各分析一次、白烧 GPU。

    返回:
        (未在进行中的素材 ID 列表, 被剔除的进行中素材 ID 集合)
    """
    inflight = await ai_svc.get_inflight_analysis_ids(db)
    kept = [iid for iid in inspiration_ids if iid not in inflight]
    return kept, set(inspiration_ids) - set(kept)


async def _spider_xhs_quality_blocked_ids(db: AsyncSession, inspiration_ids: list[str]) -> set[str]:
    """找出「Spider_XHS 来源且尚未通过质量审查」的素材 ID（禁止提交 AI 分析）。"""
    blocked: set[str] = set()
    for chunk in _chunked(inspiration_ids):
        rows = await db.execute(
            select(
                Inspiration.id,
                Inspiration.quality_status,
                Inspiration.source_platform_id,
            ).where(Inspiration.id.in_(chunk))
        )
        for iid, quality, source_platform_id in rows.all():
            if is_spider_xhs_source(source_platform_id) and (quality or "pending") != "approved":
                blocked.add(iid)
    return blocked


# ============ AI 分析 ============


@router.post("/analyze/{inspiration_id}")
@_serialize_submission
async def analyze_inspiration(
    inspiration_id: str,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str | int | bool | None]:
    """触发单个素材的 AI 分析（走 worker 任务队列 + GPU 互斥）。

    2026-11-16（task-9 / R2）：不再在 API 进程内 ``asyncio.create_task`` 直接分析
    ——那会绕过 task_queue 的审计/重试/看门狗，也不受 worker 的
    ``GPU_EXCLUSIVE_TASK_TYPES`` 互斥约束，会与向量回填/质量审核并发抢 GPU。
    现在改为创建「1 个素材」的 ``batch_analyze`` 任务：``priority=10``（用户即时
    操作插队）、``force_retry=True``（显式重跑，不因已有成功日志被跳过），响应返回
    ``task_id`` 供前端轮询任务终态。
    """
    # 先校验素材是否存在（无论 Ollama 状态），不存在的素材直接 404；
    # 垃圾桶素材（deleted_at 非空）不参与分析（与批量入口口径一致）
    result = await db.execute(
        select(Inspiration).where(
            Inspiration.id == inspiration_id,
            Inspiration.deleted_at.is_(None),
        )
    )
    inspiration = result.scalar_one_or_none()
    if not inspiration:
        raise HTTPException(status_code=404, detail="灵感素材未找到")
    if inspiration.media_type not in ("image", "video"):
        raise HTTPException(status_code=400, detail="仅支持分析图片/视频素材")
    if await _spider_xhs_quality_blocked_ids(db, [inspiration_id]):
        raise HTTPException(status_code=400, detail=SPIDER_XHS_QUALITY_GATE_DETAIL)

    # 进行中幂等：已进入未完成 batch/multi 任务（含刚创建的单图任务）则不重复调度，
    # 避免连点/与批量任务并发重复分析堆显存。
    inflight = await ai_svc.get_inflight_analysis_ids(db)
    if inspiration_id in inflight:
        return {
            "message": "该素材已在分析队列中",
            "inspiration_id": inspiration_id,
            "status": "analyzing",
            "task_id": None,
            "ollama_will_start": False,
        }

    # 视频素材由执行器懒解析首帧（ffmpeg 提取耗时不阻塞 HTTP 请求），这里只建任务
    task = await create_batch_analyze_task(
        db,
        [inspiration_id],
        priority=10,
        force_retry=True,
        auto_delete_no_content=False,
    )

    # Ollama 检查仅作提示：任务已入队，离线属可恢复错误，worker 会退避重试
    ollama_running, ollama_msg = await _check_ollama_before_analysis()
    resp: dict[str, str | int | bool | None] = {
        "task_id": task.id,
        "inspiration_id": inspiration_id,
        "message": (
            (f"{ollama_msg}，" if not ollama_running else "")
            + f"已加入分析队列（任务 #{task.id}）"
            + ("，worker 将自动重试直至 Ollama 恢复" if not ollama_running else "")
        ),
        "status": "pending",
        # 与旧响应保持字段兼容（上传后 fire-and-forget 的调用方可能读它）
        "ollama_will_start": not ollama_running,
    }
    return resp


def _resolve_prompt_combinations(models: list[str] | None, prompt_ids: list[int] | None) -> list[dict]:
    """解析「模型 × 提示词」组合列表（创建任务时把提示词文本与名称快照固化到载荷）。

    参数:
        models: 模型名列表；空/None 回退到全局默认视觉模型
        prompt_ids: 提示词模板 id 列表；0 = 当前模型提示词（执行时按模型当前
            绑定解析），>0 = 全局提示词库的稳定模板 id（文本与名称立即固化）。
            空/None 视为仅「当前模型提示词」。

    返回:
        组合列表，每项 {"model", "prompt", "prompt_label", "prompt_id", "prompt_name"}

    提示词模板为全局共享：同一个模板 id 可被多个模型选用；模板不存在时明确 400。
    """
    # 模型去重（保持选择顺序）
    combo_models: list[str] = []
    for m in models or []:
        name = (m or "").strip()
        if name and name not in combo_models:
            combo_models.append(name)
    if not combo_models:
        combo_models = [settings.ollama_vision_model]

    # 解析请求的提示词选择（去重保序）；空/None 视为仅「当前模型提示词」
    requested_pids: list[int] = []
    for pid in prompt_ids or [0]:
        if pid not in requested_pids:
            requested_pids.append(pid)

    combinations: list[dict] = []
    for model in combo_models:
        for pid in requested_pids:
            if pid == 0:
                # prompt 存 None：执行时按模型当前绑定解析
                combinations.append(
                    {
                        "model": model,
                        "prompt": None,
                        "prompt_label": "当前模型提示词",
                        "prompt_id": 0,
                        "prompt_name": None,
                    }
                )
                continue
            record = prompt_lib.get_prompt(pid)
            if record is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"无效的提示词 ID: {pid}（提示词模板不存在或已删除）",
                )
            combinations.append(
                {
                    "model": model,
                    "prompt": record["content"],
                    "prompt_label": record["name"],
                    "prompt_id": pid,
                    "prompt_name": record["name"],
                }
            )
    return combinations


def _is_combination_target(target: ai_svc.AnalysisRetryTarget) -> bool:
    """判断一条失败日志是否属于「组合分析」上下文（重试须保持原模型/Prompt）。"""
    if target.apply_tags is False:
        return True
    default_model = settings.ollama_vision_model
    if target.model_name != default_model:
        return True
    default_version = _prompt_version(get_model_prompt(default_model))
    return bool(target.prompt_version and target.prompt_version != default_version)


def _restore_prompt_for_target(model_name: str, prompt_version: str | None) -> tuple[str, str, str | None]:
    """按原日志的 Prompt 版本哈希从提示词库/隐藏快照恢复提示词文本。

    返回 ``(Prompt 文本, 展示标签, 回退说明)``；回退说明为 None 表示完整恢复。
    找不到对应快照时**明确回退**到该模型当前 Prompt（并通过回退说明在响应/任务
    里注明），绝不静默改口径或套用其它模型的提示词。
    """
    model = model_name or settings.ollama_vision_model
    if prompt_version:
        text = prompt_lib.resolve_prompt_text_by_hash(prompt_version)
        if text is not None:
            meta = prompt_lib.resolve_prompt_metadata(model, text)
            label = meta.get("prompt_name") or f"历史提示词 {prompt_version}"
            return text, label, None
    current = get_model_prompt(model)
    if prompt_version:
        note = f"模型 {model} 未找到提示词版本 {prompt_version}，已回退该模型当前提示词"
    else:
        note = f"原失败记录未记录提示词版本，模型 {model} 已回退当前提示词"
    meta = prompt_lib.resolve_prompt_metadata(model, current)
    label = (meta.get("prompt_name") or "当前提示词") + "（回退）"
    return current, label, note


async def _create_retry_tasks(db: AsyncSession, targets: list[ai_svc.AnalysisRetryTarget]) -> dict:
    """按原失败日志的模型 / Prompt / apply_tags 分组创建重试任务。

    - 默认单模型标签分析 → batch_analyze（force_retry=True, auto_delete=False）；
    - 组合分析（模型或 Prompt 非当前默认，或 apply_tags=False）→ 按组合
      （模型 × Prompt 文本 × apply_tags）分组创建 multi_analyze，**apply_tags
      保持原值**、从不自动删图、日志模型/Prompt 与原失败一致；
    - 无法恢复旧 Prompt 时回退当前 Prompt，并在返回结果与任务 result 中注明
      （prompt_fallbacks），不静默改口径。
    """
    batch_ids: list[str] = []
    batch_seen: set[str] = set()
    combo_groups: dict[tuple[str, str, bool], dict] = {}
    prompt_fallbacks: list[dict] = []
    unique_inspiration_ids: list[str] = []
    seen_insp: set[str] = set()

    for target in targets:
        iid = target.inspiration_id
        if iid not in seen_insp:
            seen_insp.add(iid)
            unique_inspiration_ids.append(iid)

        if not _is_combination_target(target):
            if iid not in batch_seen:
                batch_seen.add(iid)
                batch_ids.append(iid)
            continue

        model = target.model_name or settings.ollama_vision_model
        apply_tags = bool(target.apply_tags)
        effective_prompt, prompt_label, note = _restore_prompt_for_target(model, target.prompt_version)
        key = (model, effective_prompt, apply_tags)
        group = combo_groups.get(key)
        if group is None:
            group = {
                "model": model,
                "prompt": effective_prompt,
                "prompt_label": prompt_label,
                "apply_tags": apply_tags,
                "ids": [],
                "fallbacks": [],
                "requested_versions": [],
            }
            combo_groups[key] = group
        if iid not in group["ids"]:
            group["ids"].append(iid)
        if target.prompt_version and target.prompt_version not in group["requested_versions"]:
            group["requested_versions"].append(target.prompt_version)
        if note:
            fallback = {
                "inspiration_id": iid,
                "model_name": model,
                "prompt_version": target.prompt_version,
                "message": note,
            }
            if fallback not in group["fallbacks"]:
                group["fallbacks"].append(fallback)
                prompt_fallbacks.append(fallback)

    tasks_meta: list[dict] = []
    if batch_ids:
        task = await create_batch_analyze_task(db, batch_ids, force_retry=True, auto_delete_no_content=False)
        tasks_meta.append(
            {
                "task_id": task.id,
                "task_type": "batch_analyze",
                "count": len(batch_ids),
                "model_name": settings.ollama_vision_model,
                "apply_tags": True,
            }
        )

    for group in combo_groups.values():
        prompt_meta = prompt_lib.resolve_prompt_metadata(group["model"], group["prompt"])
        combo: dict = {
            "model": group["model"],
            "prompt": group["prompt"],
            "prompt_label": group["prompt_label"],
            "prompt_id": prompt_meta.get("prompt_id"),
            "prompt_name": prompt_meta.get("prompt_name"),
            "prompt_restored": not group["fallbacks"],
        }
        if group["requested_versions"]:
            combo["requested_prompt_version"] = group["requested_versions"][0]
        try:
            task = await create_multi_analyze_task(
                db,
                group["ids"],
                [combo],
                apply_tags=group["apply_tags"],
                prompt_fallbacks=group["fallbacks"] or None,
            )
        except ValueError as exc:
            # 组合总分析数超过上限等参数问题 → 400，而不是 500
            raise HTTPException(status_code=400, detail=str(exc)) from None
        tasks_meta.append(
            {
                "task_id": task.id,
                "task_type": "multi_analyze",
                "count": len(group["ids"]),
                "combinations": 1,
                "model_name": group["model"],
                "prompt_label": group["prompt_label"],
                "apply_tags": group["apply_tags"],
                "prompt_restored": not group["fallbacks"],
                "prompt_fallbacks": group["fallbacks"],
            }
        )

    return {
        "tasks": tasks_meta,
        "task_ids": [t["task_id"] for t in tasks_meta],
        "count": len(unique_inspiration_ids),
        "prompt_fallbacks": prompt_fallbacks,
        "combo_count": len(combo_groups),
        "batch_count": 1 if batch_ids else 0,
    }


@router.post("/batch-analyze")
@_serialize_submission
async def batch_analyze(
    payload: list[str] | BatchAnalyzeRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str | int | bool]:
    """批量触发多个素材的 AI 分析。

    两种请求格式：
    - 旧版兼容：纯 JSON 数组 `["id1", "id2"]`，行为与历史版本完全一致
      （单模型单提示词，自动合并标签）；
    - 多模型组合：对象 `{"inspiration_ids": [...], "models": [...],
      "prompt_ids": [...], "apply_tags": false}`，按「模型 × 提示词」全部
      组合逐个分析，每个组合独立写入分析日志与标签快照；
      apply_tags=false 时不修改素材的正式标签。

    语义约定（P2）：
    - 组合分析不支持自动合并标签：``is_multi and apply_tags`` 直接 400；
      单模型批量分析才允许 apply_tags=True；
    - 自动删图（``auto_delete_no_content``）：仅本显式批量入口默认 True
      （请求体可显式传 false 关闭）；单图分析 / 重试 / 按标签重打等入口不传，
      均不删图；
    - 输入上限：素材 ID 去重后最多 MAX_BATCH_ANALYZE_IDS 个；组合分析总分析数
      （素材数 × 组合数）最多 MAX_MULTI_ANALYSIS_ITEMS 项。

    已改造为「数据库驱动的任务队列」：创建任务记录后立即返回 task_id，
    由独立 worker 进程（app/worker.py）异步执行，前端通过轮询
    GET /api/tasks/{task_id} 获取进度。
    """
    # 解析请求体（兼容两种格式）
    if isinstance(payload, list):
        raw_ids = payload
        models: list[str] | None = None
        prompt_ids: list[int] | None = None
        apply_tags = True
        # 旧版纯数组格式即显式批量分析：保持历史「无穿搭内容图片自动删除」行为
        auto_delete_no_content = True
    else:
        raw_ids = payload.inspiration_ids
        models = payload.models
        prompt_ids = payload.prompt_ids
        apply_tags = payload.apply_tags
        auto_delete_no_content = bool(payload.auto_delete_no_content)

    # 去重（保持顺序）+ 数组长度上限（Pydantic 已校验对象格式，这里兜底旧版数组）
    inspiration_ids = list(dict.fromkeys(raw_ids))
    if len(inspiration_ids) > MAX_BATCH_ANALYZE_IDS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"素材数量过多（去重后 {len(inspiration_ids)} 个），单次最多支持 {MAX_BATCH_ANALYZE_IDS} 个"
            ),
        )

    # 是否为多模型 × 多提示词组合模式（任一多选参数出现，或显式关闭自动应用标签）
    is_multi = bool(models or prompt_ids or not apply_tags)
    if is_multi and apply_tags:
        raise HTTPException(
            status_code=400,
            detail=(
                "组合分析不支持自动合并标签（apply_tags 必须为 false）；仅单模型批量分析支持 apply_tags=true"
            ),
        )

    # 先校验可分析的素材（无论 Ollama 状态）；视频素材由执行器解析关键帧后分析
    found_ids: set[str] = set()
    # 分片 IN：长 IN 子句（数千变量）在 SQLite 上可能超变量上限/异常返回
    for chunk in _chunked(inspiration_ids):
        result = await db.execute(
            select(Inspiration.id).where(
                Inspiration.id.in_(chunk),
                Inspiration.media_type.in_(("image", "video")),
                Inspiration.deleted_at.is_(None),
            )
        )
        found_ids.update(r[0] for r in result.all())
    quality_blocked_ids = await _spider_xhs_quality_blocked_ids(db, inspiration_ids)
    valid_ids = [iid for iid in inspiration_ids if iid in found_ids and iid not in quality_blocked_ids]
    # 排除已在「进行中/排队中」的素材（内存队列 + 数据库任务队列），避免重复分析
    valid_ids, inflight = await _exclude_inflight_ids(db, valid_ids)
    skipped = len(inspiration_ids) - len(valid_ids)
    quality_blocked = len(quality_blocked_ids)
    skipped_by_inflight = len(inflight)
    # skipped 同时包含「不存在/类型不支持」和「已在队列中」两类，消息必须分开说明，
    # 不能把已在队列中的素材误报成不存在。
    skipped_invalid = max(0, skipped - skipped_by_inflight - quality_blocked)
    skip_parts: list[str] = []
    if skipped_invalid > 0:
        skip_parts.append(f"跳过 {skipped_invalid} 个素材（不存在或类型不支持）")
    if quality_blocked > 0:
        skip_parts.append(f"跳过 {quality_blocked} 个 Spider_XHS 未通过质量审查的素材")
    if skipped_by_inflight > 0:
        skip_parts.append(f"跳过 {skipped_by_inflight} 个素材（已在分析队列中）")
    skip_suffix = ("，" + "；".join(skip_parts)) if skip_parts else ""

    if not valid_ids:
        if quality_blocked > 0:
            raise HTTPException(status_code=400, detail=SPIDER_XHS_QUALITY_GATE_DETAIL)
        if inflight and len(inspiration_ids) == len(inflight):
            raise HTTPException(
                status_code=400,
                detail="所选素材均已在分析队列中，无需重复分析",
            )
        raise HTTPException(status_code=404, detail="未找到任何可分析的图片素材")

    if is_multi:
        combinations = _resolve_prompt_combinations(models, prompt_ids)
        if len(combinations) > MAX_MULTI_COMBINATIONS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"组合数过多（{len(combinations)} 个），"
                    f"最多支持 {MAX_MULTI_COMBINATIONS} 个「模型 × 提示词」组合"
                ),
            )
        total_analysis = len(valid_ids) * len(combinations)
        if total_analysis > MAX_MULTI_ANALYSIS_ITEMS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"组合分析总分析数过多（{total_analysis} 项 = "
                    f"{len(valid_ids)} 素材 × {len(combinations)} 组合），"
                    f"最多支持 {MAX_MULTI_ANALYSIS_ITEMS} 项"
                ),
            )
        task = await create_multi_analyze_task(
            db, valid_ids, combinations, apply_tags=apply_tags, skipped=skipped
        )
    else:
        # 单模型 × 单提示词，保持旧任务类型与旧行为（自动合并标签）
        task = await create_batch_analyze_task(
            db,
            valid_ids,
            skipped,
            auto_delete_no_content=auto_delete_no_content,
        )

    # Ollama 检查：仅用于消息提示，不影响已创建的任务
    ollama_running, ollama_msg = await _check_ollama_before_analysis()
    prefix = f"{ollama_msg}，" if not ollama_running else ""
    # 与旧版兼容：Ollama 未运行时前端提示用户，由用户稍后手动重试
    ollama_will_start = None if ollama_running else True

    resp: dict[str, str | int | bool]
    if is_multi:
        resp = {
            "task_id": task.id,
            "message": (
                f"{prefix}已创建组合分析任务 #{task.id}：{len(valid_ids)} 个素材 × "
                f"{len(combinations)} 个组合，共 {len(valid_ids) * len(combinations)} 次分析" + skip_suffix
            ),
            "count": len(valid_ids),
            "skipped": skipped,
            "skipped_by_inflight": skipped_by_inflight,
            "combinations": len(combinations),
            "apply_tags": apply_tags,
            "auto_delete_no_content": False,
            "status": "pending",
        }
    else:
        resp = {
            "task_id": task.id,
            "message": f"{prefix}已创建批量分析任务 #{task.id}，共 {len(valid_ids)} 个素材" + skip_suffix,
            "count": len(valid_ids),
            "skipped": skipped,
            "skipped_by_inflight": skipped_by_inflight,
            "auto_delete_no_content": auto_delete_no_content,
            "status": "pending",
        }
    if ollama_will_start:
        resp["ollama_will_start"] = True
    return resp


# ============ 分析队列与历史 ============


@router.get("/queue")
async def analysis_queue(db: AsyncSession = Depends(get_db)) -> dict:
    """获取分析队列状态：待分析/分析中/已完成/失败统计。"""
    return await ai_svc.get_analysis_queue_stats(db)


@router.get("/unanalyzed-ids")
async def unanalyzed_ids(
    limit: int | None = Query(
        None,
        ge=1,
        le=5000,
        description=(
            "最多返回多少个未分析素材 ID（缺省=全部）；下推到 SQL LIMIT，批量分析「取前 N 个」时不用先拉全量"
        ),
    ),
    db: AsyncSession = Depends(get_db),
) -> dict[str, list[str] | int]:
    """获取未分析过的图片/视频素材 ID 列表（可选 limit 截断）。

    排除已进入未完成 batch/multi 分析任务的素材（数据库任务队列真值），避免重复分析。
    ``limit`` 在 SQL 层下推（1~5000，缺省=全部），不传时兼容旧行为；响应
    ``{ids, count}`` 不变，``count`` 为本次实际返回的条数。
    """
    ids = await ai_svc.get_unanalyzed_ids(db, limit=limit if isinstance(limit, int) else None)
    return {"ids": ids, "count": len(ids)}


@router.get("/history")
async def analysis_history(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    status: str | None = None,  # success | error
    model_name: str | None = None,  # 按模型筛选
    prompt_version: str | None = None,  # 按提示词版本（内容哈希）筛选
    inspiration_id: str | None = None,  # 按素材 ID 搜索
    start_date: str | None = None,  # 起始时间（ISO，含）
    end_date: str | None = None,  # 结束时间（ISO，含）
    sort_by: str | None = None,  # time_asc | time_desc（默认按时间倒序）
    prompt_name: str | None = None,  # 按提示词名称（当时名称快照）筛选
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取分析历史记录列表（仅标签分析，排除质量审核日志）。"""
    try:
        return await ai_svc.get_analysis_history(
            db,
            page,
            size,
            status,
            model_name,
            inspiration_id,
            start_date,
            end_date,
            sort_by,
            prompt_version,
            prompt_name,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"时间参数格式错误: {e}") from None


@router.get("/history/export")
async def export_analysis_history_csv(
    status: str | None = None,
    model_name: str | None = None,
    prompt_version: str | None = None,
    inspiration_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    sort_by: str | None = None,
    prompt_name: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> Response:
    """导出分析历史为 CSV（当前筛选条件，上限 10000 条）。"""
    try:
        items = await ai_svc.export_analysis_history(
            db,
            status,
            model_name,
            inspiration_id,
            start_date,
            end_date,
            sort_by,
            prompt_version,
            prompt_name,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"时间参数格式错误: {e}") from None

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        ["ID", "素材ID", "模型", "提示词名称", "提示词版本", "状态", "耗时(ms)", "失败原因", "时间", "标签"]
    )
    for it in items:
        row = [
            it["id"],
            it["inspiration_id"],
            it["model_name"],
            it.get("prompt_name") or "",
            it.get("prompt_version") or "",
            it["status"],
            it["processing_time_ms"] if it["processing_time_ms"] is not None else "",
            it["error"] or "",
            it["created_at"] or "",
            "、".join(t["name"] for t in it["tags"]),
        ]
        # 防 CSV 公式注入：模型名/失败原因/标签为模型或用户可控，前缀 = + - @ 时加 ' 转义
        writer.writerow([sanitize_csv_cell(x) for x in row])
    csv_bytes = output.getvalue().encode("utf-8-sig")  # BOM 让 Excel 正确识别中文
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="analysis_history.csv"'},
    )


@router.post("/retry/{inspiration_id}")
@_serialize_submission
async def retry_analysis(
    inspiration_id: str,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str | int | bool | list | None]:
    """重试失败的分析（走 worker 队列：Ollama 未连接不阻断入队，视为可恢复错误自动重试）。

    上下文保持（P1-3）：读取该素材最新一条标签分析日志的模型 / Prompt 版本 /
    apply_tags，原样重跑——
    - 默认单模型分析 → batch_analyze（force_retry=True, auto_delete=False）；
    - 组合分析失败记录 → 用原模型 + 恢复出的 Prompt + 原 apply_tags 创建
      multi_analyze，不落正式标签、不自动删图；
    - 原 Prompt 版本无法恢复时明确回退当前 Prompt，并在 prompt_fallbacks 注明。
    """
    # 先校验素材是否存在（垃圾桶素材不可重试，与批量/分析入口口径一致）
    result = await db.execute(
        select(Inspiration).where(
            Inspiration.id == inspiration_id,
            Inspiration.deleted_at.is_(None),
        )
    )
    inspiration = result.scalar_one_or_none()
    if not inspiration:
        raise HTTPException(status_code=404, detail="灵感素材未找到")
    if inspiration.media_type not in ("image", "video"):
        raise HTTPException(status_code=400, detail="暂不支持分析该素材类型")
    if await _spider_xhs_quality_blocked_ids(db, [inspiration_id]):
        raise HTTPException(status_code=400, detail=SPIDER_XHS_QUALITY_GATE_DETAIL)

    # 已在「进行中/排队中」则不重复调度（避免与批量任务并发重复分析）
    kept, _inflight = await _exclude_inflight_ids(db, [inspiration_id])
    if not kept:
        return {
            "message": "该素材已在分析队列中",
            "inspiration_id": inspiration_id,
            "status": "analyzing",
            "ollama_will_start": False,
            "task_id": None,
        }

    # 读取最新分析日志上下文；无历史日志时按默认单模型 + 当前 Prompt 重跑
    target = await ai_svc.get_latest_analysis_retry_target(db, inspiration_id)
    if target is None:
        target = ai_svc.AnalysisRetryTarget(
            inspiration_id=inspiration_id,
            file_path=inspiration.file_path if inspiration.media_type == "image" else None,
            model_name=settings.ollama_vision_model,
            prompt_version=None,
            apply_tags=True,
        )
    plan = await _create_retry_tasks(db, [target])
    task_meta = plan["tasks"][0]
    task_id = task_meta["task_id"]
    is_combo = task_meta["task_type"] == "multi_analyze"

    # Ollama 检查仅作提示：任务已入队，Ollama 离线时 worker 按可恢复错误自动退避重试
    ollama_running, ollama_msg = await _check_ollama_before_analysis()
    if is_combo:
        combo_text = (
            f"已按原失败记录重新加入组合分析队列（任务 #{task_id}，"
            f"模型 {task_meta.get('model_name')} × {task_meta.get('prompt_label')}）"
        )
        if plan["prompt_fallbacks"]:
            combo_text += "；原提示词版本未找到，已回退当前提示词"
    else:
        combo_text = f"已重新加入分析队列（任务 #{task_id}）"
    resp: dict[str, str | int | bool | list | None] = {
        "task_id": task_id,
        "task_ids": plan["task_ids"],
        "inspiration_id": inspiration_id,
        "message": (
            (f"{ollama_msg}，" if not ollama_running else "")
            + combo_text
            + ("，worker 将自动重试直至 Ollama 恢复" if not ollama_running else "")
        ),
        "status": "pending",
        "task_type": task_meta["task_type"],
        "prompt_fallbacks": plan["prompt_fallbacks"],
    }
    if is_combo:
        resp["mode"] = "multi"
        resp["apply_tags"] = task_meta.get("apply_tags")
    if not ollama_running:
        resp["ollama_will_start"] = True
    return resp


@router.post("/retry-all-failed")
@_serialize_submission
async def retry_all_failed(
    db: AsyncSession = Depends(get_db),
) -> dict[str, str | int | bool | list]:
    """一键重试所有失败的分析（仅取每个素材最新记录为失败的）。

    修复点：Ollama 未连接不再直接拒绝入队——「无法连接 Ollama」属可恢复错误，
    任务经 worker 队列执行并按指数退避自动重试，Ollama 恢复后自动成功。
    此前 Ollama 离线时返回「请稍后重试」且不入队，用户点「一键重试失败」形同虚设。

    上下文保持（P1-3）：按原失败日志的模型 / Prompt / apply_tags 分组重试。
    默认单模型失败走 batch_analyze（force_retry=True, 不自动删图）；组合分析失败
    按组合创建 multi_analyze（apply_tags 保持原值、Prompt 按版本恢复，恢复失败
    明确回退并在 prompt_fallbacks 注明），不会静默用默认模型/默认 Prompt 重跑。
    """
    failed = await ai_svc.get_failed_analysis_targets(db)

    if not failed:
        return {"message": "没有失败的记录", "count": 0}

    blocked_ids = await _spider_xhs_quality_blocked_ids(db, [target.inspiration_id for target in failed])
    quality_blocked = len(blocked_ids)
    failed = [target for target in failed if target.inspiration_id not in blocked_ids]
    if not failed:
        return {
            "message": f"{quality_blocked} 个 Spider_XHS 素材未通过质量审查，未加入分析队列",
            "count": 0,
        }

    # 排除已在「进行中/排队中」的素材，避免与其它任务重复分析
    kept_ids, _inflight = await _exclude_inflight_ids(db, [t.inspiration_id for t in failed])
    kept_set = set(kept_ids)
    targets = [t for t in failed if t.inspiration_id in kept_set]
    if not targets:
        return {"message": "失败的记录均已在分析队列中", "count": 0}

    plan = await _create_retry_tasks(db, targets)
    task_id = plan["task_ids"][0]
    multi_task_note = ""
    if len(plan["tasks"]) > 1:
        multi_task_note = f"，共创建 {len(plan['tasks'])} 个任务"
    if plan["combo_count"]:
        multi_task_note += f"，其中 {plan['combo_count']} 个组合任务按原失败记录的模型/Prompt 重跑"

    ollama_running, ollama_msg = await _check_ollama_before_analysis()
    resp: dict[str, str | int | bool | list] = {
        "task_id": task_id,
        "task_ids": plan["task_ids"],
        "tasks": plan["tasks"],
        "task_type": plan["tasks"][0]["task_type"],
        "combo_count": plan["combo_count"],
        "prompt_fallbacks": plan["prompt_fallbacks"],
        "message": (
            (f"{ollama_msg}，" if not ollama_running else "")
            + f"已将 {plan['count']} 个素材加入分析队列（任务 #{task_id}）"
            + multi_task_note
            + ("，worker 将自动重试直至 Ollama 恢复" if not ollama_running else "")
        ),
        "count": plan["count"],
        "status": "pending",
    }
    if not ollama_running:
        resp["ollama_will_start"] = True
    return resp


@router.post("/history/batch-delete")
async def batch_delete_logs(
    payload: dict,
    db: AsyncSession = Depends(get_db),
) -> dict[str, int]:
    """批量删除分析历史记录。

    请求体: {"ids": [1, 2, 3]}
    """
    ids = payload.get("ids", [])
    if not isinstance(ids, list) or not ids:
        raise HTTPException(status_code=400, detail="请提供要删除的记录 ID 列表")
    deleted = await ai_svc.delete_analysis_logs_batch(db, ids)
    return {"deleted": deleted}


@router.post("/history/batch-retry")
@_serialize_submission
async def batch_retry_logs(
    payload: dict,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str | int | bool | list]:
    """批量重试分析记录：根据日志 ID 找到对应素材并重新分析（走队列，Ollama 离线不阻断）。

    上下文保持（P1-3）：只接受标签分析日志（质量审核日志被 _analysis_log_filter
    排除）、先做 inflight 过滤、过滤垃圾桶素材；按原日志的模型 / Prompt / apply_tags
    分组重跑（组合日志 → multi_analyze 且 apply_tags 保持原值；默认单模型日志 →
    batch_analyze force_retry，且不自动删图）。原 Prompt 无法恢复时明确回退并在
    prompt_fallbacks 注明。
    """
    ids = payload.get("ids", [])
    if not isinstance(ids, list) or not ids:
        raise HTTPException(status_code=400, detail="请提供要重试的记录 ID 列表")
    if not all(isinstance(x, int) and not isinstance(x, bool) for x in ids):
        raise HTTPException(status_code=400, detail="记录 ID 必须为整数")

    rows = await ai_svc.get_batch_retry_targets(db, ids)

    if not rows:
        return {"message": "没有可重试的素材", "count": 0}

    # 先做 inflight 过滤：进行中的素材不重复调度
    kept_ids, _inflight = await _exclude_inflight_ids(db, [t.inspiration_id for t in rows])
    kept_set = set(kept_ids)
    targets = [t for t in rows if t.inspiration_id in kept_set]
    if not targets:
        return {"message": "可重试的素材均已在分析队列中", "count": 0}

    plan = await _create_retry_tasks(db, targets)
    task_id = plan["task_ids"][0]
    multi_task_note = ""
    if len(plan["tasks"]) > 1:
        multi_task_note = f"，共创建 {len(plan['tasks'])} 个任务"
    if plan["combo_count"]:
        multi_task_note += f"，其中 {plan['combo_count']} 个组合任务按原失败记录的模型/Prompt 重跑"

    ollama_running, ollama_msg = await _check_ollama_before_analysis()
    resp: dict[str, str | int | bool | list] = {
        "task_id": task_id,
        "task_ids": plan["task_ids"],
        "tasks": plan["tasks"],
        "task_type": plan["tasks"][0]["task_type"],
        "combo_count": plan["combo_count"],
        "prompt_fallbacks": plan["prompt_fallbacks"],
        "message": (
            (f"{ollama_msg}，" if not ollama_running else "")
            + f"已将 {plan['count']} 个素材加入分析队列（任务 #{task_id}）"
            + multi_task_note
            + ("，worker 将自动重试直至 Ollama 恢复" if not ollama_running else "")
        ),
        "count": plan["count"],
        "status": "pending",
    }
    if not ollama_running:
        resp["ollama_will_start"] = True
    return resp


@router.post("/retag/{tag_id}")
@_serialize_submission
async def retag_analysis_by_tag(
    tag_id: int,
    exclude_tag_id: int | None = Query(default=None, description="排除标签：同时带有该标签的素材不纳入重打"),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str | int | bool | None]:
    """按标签重新 AI 分析：对该标签下「由 AI 打标」的全部素材按当前提示词强制重跑。

    场景（标签高级管理入口）：
    - 提示词/词表更新后，希望该标签的素材按新口径重新提取；
    - 想「洗掉」AI 打错的该标签——重跑会先清 AI 标签再写新结果，
      若新模型仍打该标签则保留（如实）；
    - 组合条件（如「带学院风、却无 JK 制服」）：用 exclude_tag_id 排除
      同时带有另一标签的素材，只重打「含 tag 但不含 exclude」的子集。
    口径：
    - 仅处理 source=ai_generated 的关联素材（手动/种子打标不受影响——重跑只清 AI 标签）；
    - 走 worker 队列并带 force_retry：不跳过已有成功日志的素材（强制重跑），
      Ollama 未连接视为可恢复错误自动退避重试，离线不阻断入队。

    返回:
        {"task_id", "count", "message", "status"}
    """
    tag = await db.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="标签未找到")

    # 排除标签存在性校验（404 更直观）
    exclude_tag = None
    if exclude_tag_id is not None:
        exclude_tag = await db.get(Tag, exclude_tag_id)
        if exclude_tag is None:
            raise HTTPException(status_code=404, detail="排除的标签未找到")

    rows = await db.execute(
        select(InspirationTag.inspiration_id)
        .join(Inspiration, Inspiration.id == InspirationTag.inspiration_id)
        .where(
            InspirationTag.tag_id == tag_id,
            InspirationTag.source == "ai_generated",
            Inspiration.deleted_at.is_(None),
            Inspiration.media_type.in_(("image", "video")),
            or_(
                Inspiration.source_platform_id.is_(None),
                ~Inspiration.source_platform_id.like("spider_xhs:%"),
                Inspiration.quality_status == "approved",
            ),
        )
    )
    inspiration_ids = sorted({r[0] for r in rows.all()})

    # 排除同时带有 exclude 标签的素材（学院风 + 已有 JK 制服 → 不重跑）。
    # 子查询取「该素材是否关联 exclude 标签」，命中则剔除。
    if exclude_tag_id is not None:
        if inspiration_ids:
            exclude_rows = await db.execute(
                select(InspirationTag.inspiration_id).where(
                    InspirationTag.inspiration_id.in_(inspiration_ids),
                    InspirationTag.tag_id == exclude_tag_id,
                )
            )
            has_exclude = {r[0] for r in exclude_rows.all()}
            inspiration_ids = [iid for iid in inspiration_ids if iid not in has_exclude]

    if not inspiration_ids:
        message = (
            f"「{tag.name}」标签下没有由 AI 打标的素材，无需重新分析"
            if exclude_tag is None
            else (
                f"「{tag.name}」标签下没有满足条件的素材"
                f"（已排除带「{exclude_tag.name}」的素材），无需重新分析"
            )
        )
        return {
            "message": message,
            "task_id": None,
            "count": 0,
            "status": "none",
        }

    # 排除已在「进行中/排队中」的素材，避免与其它任务重复分析
    inspiration_ids, _inflight = await _exclude_inflight_ids(db, inspiration_ids)
    if not inspiration_ids:
        return {
            "message": "满足条件的素材均已在分析队列中，无需重复分析",
            "task_id": None,
            "count": 0,
            "status": "none",
        }

    task = await create_batch_analyze_task(
        db,
        inspiration_ids,
        force_retry=True,
        auto_delete_no_content=False,
    )

    ollama_running, ollama_msg = await _check_ollama_before_analysis()
    exclude_note = f"、不含「{exclude_tag.name}」" if exclude_tag else ""
    resp: dict[str, str | int | bool | None] = {
        "task_id": task.id,
        "message": (
            (f"{ollama_msg}，" if not ollama_running else "")
            + f"已为「{tag.name}」{exclude_note} 标签下 {len(inspiration_ids)} 个素材"
            + f"创建重新分析任务（#{task.id}）"
            + ("，worker 将自动重试直至 Ollama 恢复" if not ollama_running else "")
        ),
        "count": len(inspiration_ids),
        "status": "pending",
    }
    if not ollama_running:
        resp["ollama_will_start"] = True
    return resp


@router.get("/history/model-names")
async def get_history_model_names(db: AsyncSession = Depends(get_db)) -> dict[str, list[str]]:
    """获取分析历史中出现过的所有模型名称，供前端筛选（排除质量审核日志）。"""
    names = await ai_svc.get_history_model_names(db)
    return {"models": names}


@router.get("/history/prompt-versions")
async def get_history_prompt_versions(db: AsyncSession = Depends(get_db)) -> dict:
    """获取分析历史中出现过的所有提示词版本（内容哈希）及记录数，供前端筛选。"""
    versions = await ai_svc.get_history_prompt_versions(db)
    return {"versions": versions}


@router.get("/history/prompt-names")
async def get_history_prompt_names(db: AsyncSession = Depends(get_db)) -> dict:
    """获取分析历史中出现过的提示词名称及记录数，供前端按名称筛选。"""
    names = await ai_svc.get_history_prompt_names(db)
    return {"names": names}


@router.get("/prompt-options")
async def get_prompt_options() -> dict:
    """获取组合分析可选的提示词列表（当前模型提示词 + 全局命名提示词库）。

    返回的 ``id`` 供 POST /ai/batch-analyze 的 ``prompt_ids`` 使用：
    0 = 当前模型提示词（执行时按各模型自己的当前绑定解析），
    >0 = 全局提示词库的稳定模板 id；名称/备注/内容 hash 一并返回供前端展示。
    """
    model = settings.ollama_vision_model
    options = [
        {
            "id": 0,
            "label": "当前模型提示词",
            "name": "当前模型提示词",
            "source": "current",
        }
    ]
    options.extend(prompt_lib.list_prompt_options())
    return {"model": model, "options": options}


@router.delete("/history/failed/all")
async def delete_all_failed_logs(db: AsyncSession = Depends(get_db)) -> dict[str, str | int]:
    """批量删除所有失败的分析日志。"""
    count = await ai_svc.delete_failed_logs(db)

    if count == 0:
        return {"message": "没有失败的记录", "count": 0}

    logger.info(f"已批量删除 {count} 条失败的 AI 分析记录")
    return {"message": f"已删除 {count} 条失败记录", "count": count}


@router.get("/history/{log_id}")
async def get_analysis_detail(
    log_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取单条分析日志的详细信息，包含原始 AI 响应和关联标签。"""
    result = await ai_svc.get_analysis_detail(db, log_id)
    if not result:
        raise HTTPException(status_code=404, detail="分析记录未找到")
    return result


@router.delete("/history/{log_id}")
async def delete_analysis_log(
    log_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """删除指定分析日志。"""
    if not await ai_svc.delete_analysis_log(db, log_id):
        raise HTTPException(status_code=404, detail="分析记录未找到")
    return {"message": f"分析记录 #{log_id} 已删除"}


# ============ 分析结果对比 ============


# ── 任务级对比 / 推荐 / 批量应用（2026-12-15 组合分析结果推荐与批量应用） ──
# 必须定义在 `/compare/{inspiration_id}` 之前：任务路由虽为多段路径、不会与单段
# `{inspiration_id}` 冲突，但前置定义可避免未来改成动态前缀时被抢路由。


@router.get("/compare/task/{task_id}", response_model=TaskComparisonOut)
async def compare_task_analyses(
    task_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取组合分析任务（multi_analyze）的任务级对比、综合分与推荐。

    仅支持已终态（success/failed/cancelled）且日志带 task_id 的新组合分析任务：
    - 任务不存在 → 404；非 multi_analyze / 旧任务无 task_id 日志 → 400；
    - 任务 pending/running/paused → 409 中文提示。
    """
    try:
        return await review_svc.get_task_comparison(db, task_id)
    except review_svc.AnalysisReviewError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message) from None


@router.get("/compare/task/{task_id}/apply-preview", response_model=ApplyPreviewOut)
async def preview_task_apply(
    task_id: int,
    combo_key: str | None = Query(
        None, description="组合标识：模型名|提示词版本（对比接口返回的 combo_key）"
    ),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """预览某组合批量应用到素材的影响（可应用数/跳过数/已有 AI 标签/样例）。"""
    if not combo_key:
        raise HTTPException(status_code=400, detail="请提供组合标识 combo_key")
    try:
        return await review_svc.get_apply_preview(db, task_id, combo_key)
    except review_svc.AnalysisReviewError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message) from None


@router.post("/compare/task/{task_id}/apply", response_model=ApplyTaskCreatedOut)
async def apply_task_combination(
    task_id: int,
    payload: TaskCompareApplyIn,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """为选中的组合创建应用批次与 ``apply_analysis`` 任务（批量覆盖 AI 标签）。

    需破坏性接口鉴权（DESTRUCTIVE_ROUTES，X-API-Key）。重复提交同任务同组合的
    进行中应用 → 409「已有应用任务进行中」；无可用成功日志 → 400。
    """
    try:
        return await review_svc.create_apply_for_task(db, task_id, payload.combo_key)
    except review_svc.AnalysisReviewError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message) from None


@router.post(
    "/compare/apply-batches/{batch_id}/rollback",
    response_model=RollbackTaskCreatedOut,
)
async def rollback_apply_batch(
    batch_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """为某应用批次创建回滚任务（按快照恢复应用前 AI 标签与主色调）。

    需破坏性接口鉴权（DESTRUCTIVE_ROUTES，X-API-Key）。无快照/未应用/已回滚 → 400；
    已有回滚任务进行中 / 应用任务未结束 → 409。
    """
    try:
        return await review_svc.create_rollback_for_batch(db, batch_id)
    except review_svc.AnalysisReviewError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message) from None


@router.get("/compare/{inspiration_id}")
async def compare_analyses(
    inspiration_id: str,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取同一素材的所有历史分析结果，用于并排对比。

    返回：
    - analyses: 每次分析的详情列表（按时间排序）
    - tag_diff: 各次分析间的标签差异（新增/消失/共同）
    - time_comparison: 耗时对比数据
    """
    try:
        return await ai_svc.get_analysis_comparison(db, inspiration_id)
    except ai_svc.AIAnalysisNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from None


@router.post("/compare-batch")
async def compare_analyses_batch(
    payload: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """按日志 ID 批量对比多条分析记录（需为同一素材，至少 2 条）。

    请求体: {"log_ids": [1, 2, 3]}

    返回：
    - analyses: 每条记录的详情（模型、提示词版本、状态、耗时、标签快照含置信度）
    - tag_diff: common（全部成功记录共有的标签）+ differing（差异标签及出现的记录）
    - time_comparison: 耗时对比数据
    """
    log_ids = payload.get("log_ids", [])
    if not isinstance(log_ids, list) or not log_ids:
        raise HTTPException(status_code=400, detail="请提供要对比的记录 ID 列表")
    # bool 是 int 子类：True/False 会被误当成 1/0，必须显式拒绝
    if not all(isinstance(x, int) and not isinstance(x, bool) for x in log_ids):
        raise HTTPException(status_code=400, detail="记录 ID 必须为整数")
    if len(set(log_ids)) != len(log_ids):
        raise HTTPException(status_code=400, detail="记录 ID 不能重复")
    try:
        return await ai_svc.compare_logs_batch(db, log_ids)
    except ai_svc.AIAnalysisNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.post("/history/{log_id}/apply")
async def apply_analysis_log_to_material(
    log_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """把某条分析记录提取的标签应用到素材（覆盖 AI 标签，保留手动标签）。

    应用后素材的 AI 标签（source=ai_generated）被替换为该次分析的结果，
    手动标签不受影响；素材标签保持唯一。
    """
    try:
        result = await ai_svc.apply_analysis_to_material(db, log_id)
    except ai_svc.AIAnalysisNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    return {
        "message": f"已把 {result['applied']} 个标签应用到素材",
        **result,
    }
