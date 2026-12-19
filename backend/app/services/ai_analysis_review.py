"""组合分析结果对比、推荐、应用预览与批量应用/回滚的业务逻辑。

对应功能规格：``docs/features/组合分析结果推荐与批量应用.md``。

本模块只负责「数据访问 + 指标/推荐计算 + 批次/任务创建」，不包含 HTTP 层逻辑：

- 任务级对比指标、综合分与推荐（§4 / §5.1）；
- 某组合的应用预览（§5.2）；
- 创建应用批次 + ``apply_analysis`` 任务（§5.3）；
- 创建回滚任务（§5.4）。

路由层（``routers/ai_analysis.py``）负责解析参数、捕获本模块异常并转为 HTTPException。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inspiration import (
    AIAnalysisLog,
    AIAnalysisTag,
    AnalysisApplyBatch,
    Inspiration,
    analysis_log_filter,
)
from app.models.tag import InspirationTag, Tag
from app.models.task import TaskQueue
from app.services.ai_analysis_review_metrics import (
    SCORE_WEIGHTS as SCORE_WEIGHTS,
    MAX_COMBO_KEY_LENGTH as MAX_COMBO_KEY_LENGTH,
    AnalysisReviewConflictError,
    AnalysisReviewError,
    AnalysisTaskNotFinishedError,
    AnalysisTaskNotFoundError,
    ReviewLog,
    _jaccard as _jaccard,
    _log_success,
    _ranking_key as _ranking_key,
    _score_components as _score_components,
    compute_combo_metrics,
    compute_consistency,
    parse_combo_key,
    rank_combinations,
    resolve_combo_label,
)
from app.services.analysis_common import chunk_sequence
from app.services.task_constants import (
    ACTIVE_TASK_STATUSES,
    TERMINAL_TASK_STATUSES,
)
from app.services.task_runners.apply_analysis import create_apply_analysis_task
from app.utils.time import format_utc, utcnow

logger = logging.getLogger(__name__)

# 应用预览样例上限（规格 §5.2：sample 最多 20 条）
PREVIEW_SAMPLE_LIMIT = 20
# 应用批次历史列表上限（§5.1 扩展：apply_batches 返回最近 20 个批次，id 倒序）
APPLY_BATCH_HISTORY_LIMIT = 20
# SQLite IN 查询分片大小（与 ai_analysis_service 同口径，避免长 IN 超变量上限）
_IN_CHUNK_SIZE = 500
# 旧任务（日志无 task_id）或无实际分析日志的任务：明确提示，不静默返回空数据
_OLD_TASK_MESSAGE = (
    "该任务没有任务级分析日志（旧任务或未实际执行分析的任务不支持按任务对比、推荐与批量应用），"
    "请重新运行组合分析后再试"
)

# 单进程内串行「查进行中批次 → 建批次/任务」两步：并发点击（或 apply 与 rollback
# 同时提交）时避免同时通过检查各建一个任务。多进程场景仍以任务表状态为准（§9）。
_CREATE_LOCK = asyncio.Lock()


# ── 异常（路由层按 status_code 映射 400/404/409/500） ──


# ── 纯指标 / 推荐逻辑（便于单测） ──


def _chunked[T](items: Sequence[T], size: int = _IN_CHUNK_SIZE) -> list[list[T]]:
    """兼容入口：分片实现收敛到 analysis_common。"""
    return chunk_sequence(items, size)


# ── 数据访问辅助 ──


async def _get_task_or_raise(db: AsyncSession, task_id: int) -> TaskQueue:
    """按 id 取任务；不存在抛 ``AnalysisTaskNotFoundError``（404）。"""
    task = await db.get(TaskQueue, task_id)
    if task is None:
        raise AnalysisTaskNotFoundError(f"组合分析任务 #{task_id} 不存在")
    return task


def _ensure_task_ready(task: TaskQueue) -> None:
    """校验任务类型与终态：仅 ``multi_analyze`` 且已终态支持对比/预览/应用。"""
    if task.type != "multi_analyze":
        raise AnalysisReviewError(
            f"任务 #{task.id} 不是多模型组合分析任务（当前类型：{task.type}），不支持结果对比与批量应用"
        )
    if task.status not in TERMINAL_TASK_STATUSES:
        raise AnalysisTaskNotFinishedError(
            f"任务 #{task.id} 尚未结束（当前状态：{task.status}），请等待组合分析完成后再查看对比"
        )


def _task_is_active(task: TaskQueue | None) -> bool:
    """任务是否存在且未终态（pending/running；paused 等异常态按活跃保守处理）。

    统一「活跃任务」判定，供批次状态归一、``_apply_batch_active`` 与跨批次并发扫描
    共用：任务行被物理删除（pending 取消 / 终态任务被清理）或未创建 → 非活跃。
    """
    return task is not None and task.status not in TERMINAL_TASK_STATUSES


def _task_belongs_to_batch(task: TaskQueue | None, batch: AnalysisApplyBatch, mode: str) -> bool:
    """任务行是否确实属于该批次的指定模式（防任务被删后 id 被 SQLite 复用误关联）。

    任务被 pending 取消 / 历史清理物理删除后，其自增 id 可能被后续任务复用；仅凭
    ``batch.apply_task_id`` / ``rollback_task_id`` 的数字 id 会把旧批次误绑到新任务上。
    这里用任务类型 + payload 里的 ``batch_id`` / ``mode`` 校验归属，不匹配视为缺失：
    - 真实任务由 ``create_apply_analysis_task`` 写入非零 ``batch_id``，id 被复用后会因
      ``batch_id`` 不等于本批次而被拒绝；
    - payload 缺 ``batch_id``（历史数据 / 测试造数）视为未知归属、不据此拒绝；
    - ``mode`` 必须与 apply/rollback 位置一致（避免 apply 任务被误挂到 rollback 字段）。
    """
    if task is None or task.type != "apply_analysis":
        return False
    payload = task.result if isinstance(task.result, dict) else {}
    raw_batch_id = payload.get("batch_id")
    try:
        task_batch_id = int(raw_batch_id) if raw_batch_id is not None else 0
    except (TypeError, ValueError) as exc:
        logger.debug(
            "ai_analysis_review: 应用任务 payload.batch_id 非数字，按未知归属拒绝: %s",
            exc,
        )
        return False
    if task_batch_id not in (0, batch.id):
        return False
    task_mode = str(payload.get("mode") or "apply")
    return task_mode == mode


def _task_combinations(task: TaskQueue) -> list[dict[str, Any]]:
    """读取任务 result 中固化的组合列表（缺失/异常时返回空列表）。"""
    result = task.result if isinstance(task.result, dict) else {}
    raw = result.get("combinations")
    if not isinstance(raw, list):
        return []
    return [combo for combo in raw if isinstance(combo, dict)]


async def _load_task_logs(db: AsyncSession, task_id: int) -> list[ReviewLog]:
    """读取某任务的全部标签分析日志（按 id 升序；``task_id`` 为 NULL 的旧日志不命中）。"""
    result = await db.execute(
        select(
            AIAnalysisLog.id,
            AIAnalysisLog.inspiration_id,
            AIAnalysisLog.model_name,
            AIAnalysisLog.prompt_version,
            AIAnalysisLog.error,
            AIAnalysisLog.processing_time_ms,
        )
        .where(
            analysis_log_filter(),
            AIAnalysisLog.task_id == task_id,
        )
        .order_by(AIAnalysisLog.id.asc())
    )
    return [
        ReviewLog(
            id=int(row[0]),
            inspiration_id=str(row[1]),
            model_name=str(row[2] or ""),
            prompt_version=str(row[3] or ""),
            error=row[4],
            processing_time_ms=row[5],
        )
        for row in result.all()
    ]


async def _load_tags_map(db: AsyncSession, log_ids: Sequence[int]) -> dict[int, list[tuple[int, float]]]:
    """批量读取日志的标签快照：``{log_id: [(tag_id, confidence), ...]}``。"""
    tags_map: dict[int, list[tuple[int, float]]] = {}
    for chunk in _chunked(log_ids):
        result = await db.execute(
            select(
                AIAnalysisTag.log_id,
                AIAnalysisTag.tag_id,
                AIAnalysisTag.confidence,
            )
            .where(AIAnalysisTag.log_id.in_(chunk))
            .order_by(AIAnalysisTag.id.asc())
        )
        for log_id, tag_id, confidence in result.all():
            tags_map.setdefault(int(log_id), []).append(
                (int(tag_id), float(confidence) if confidence is not None else 0.0)
            )
    return tags_map


def _resolve_material_count(task: TaskQueue, logs: Sequence[ReviewLog]) -> int:
    """计算本任务实际分析的素材数（规格 §4 ``material_count``）。

    优先 ``task.total // 组合数``（组合数取 result.combinations 数量；缺失时取日志
    分组数），并取 ``max(该值, 日志不同素材数)``：暂停恢复期间素材被删除会让
    ``task.total`` 缩小，而首轮成功日志仍在，若只用 ``total // 组合数`` 会出现
    成功率 > 1（如 10 素材首轮 9 成功、删 2 个后 total=8 → 9/8=1.125）；取 max
    保证分母不小于成功日志覆盖的素材数。``total`` 不可用时（<=0 或小于组合数）
    该分支为 0，等价回退为日志不同素材数。
    """
    result = task.result if isinstance(task.result, dict) else {}
    raw_combos = result.get("combinations")
    if isinstance(raw_combos, list) and raw_combos:
        combo_count = len(raw_combos)
    else:
        combo_count = len({(log.model_name, log.prompt_version) for log in logs})
    total = int(task.total or 0)
    total_based = total // combo_count if combo_count > 0 and total >= combo_count else 0
    distinct_logs = len({log.inspiration_id for log in logs})
    return max(total_based, distinct_logs)


def _latest_success_logs(logs: Sequence[ReviewLog]) -> dict[str, ReviewLog]:
    """每个素材取该组合最新一条成功日志（按日志 id 最大者；与预览/应用同口径）。"""
    latest: dict[str, ReviewLog] = {}
    for log in logs:
        if not _log_success(log.error):
            continue
        previous = latest.get(log.inspiration_id)
        if previous is None or log.id > previous.id:
            latest[log.inspiration_id] = log
    return latest


def _latest_success_tag_sets(
    logs: Sequence[ReviewLog],
    tags_map: Mapping[int, Sequence[tuple[int, float]]],
) -> dict[str, frozenset[int]]:
    """每个素材取最新成功日志的标签 id 集合：``{素材 ID: frozenset[tag_id]}``。"""
    return {
        inspiration_id: frozenset(tag_id for tag_id, _confidence in tags_map.get(log.id, ()))
        for inspiration_id, log in _latest_success_logs(logs).items()
    }


async def _load_inspiration_meta(
    db: AsyncSession, inspiration_ids: Sequence[str]
) -> dict[str, dict[str, Any]]:
    """批量读取素材的预览/校验所需字段：缩略图、作者、删除状态。"""
    meta: dict[str, dict[str, Any]] = {}
    for chunk in _chunked(inspiration_ids):
        result = await db.execute(
            select(
                Inspiration.id,
                Inspiration.thumbnail_path,
                Inspiration.source_author,
                Inspiration.deleted_at,
            ).where(Inspiration.id.in_(chunk))
        )
        for inspiration_id, thumbnail_path, source_author, deleted_at in result.all():
            meta[str(inspiration_id)] = {
                "thumbnail_path": thumbnail_path,
                "source_author": source_author,
                "deleted_at": deleted_at,
            }
    return meta


def _split_applicable_logs(
    latest_success: Mapping[str, ReviewLog],
    inspiration_meta: Mapping[str, Mapping[str, Any]],
    tags_map: Mapping[int, Sequence[tuple[int, float]]],
) -> tuple[list[ReviewLog], int, int]:
    """筛选可应用日志：素材仍存在未进垃圾桶，且该日志至少有 1 个标签快照。

    返回:
        ``(可应用日志列表（按 log id 升序）, 跳过已删除素材数, 跳过无标签成功日志数)``。

    说明：``apply_analysis_to_material`` 对 0 标签日志会报「没有提取到任何标签，
    无法应用」，因此无标签的成功日志（如全空 JSON）不能算可应用——否则预览显示
    可应用、提交后在执行器里失败。预览的 ``applicable_count`` 与提交应用时选中的
    log 集合共用本函数，保证同口径。
    """
    applicable: list[ReviewLog] = []
    skipped_deleted = 0
    skipped_no_tags = 0
    for inspiration_id, log in latest_success.items():
        info = inspiration_meta.get(inspiration_id)
        if info is None or info.get("deleted_at") is not None:
            skipped_deleted += 1
            continue
        if not tags_map.get(log.id):
            skipped_no_tags += 1
            continue
        applicable.append(log)
    applicable.sort(key=lambda log: log.id)
    return applicable, skipped_deleted, skipped_no_tags


@dataclass(frozen=True)
class ComboSelection:
    """某任务某组合的解析结果（预览与创建应用共用同一口径）。"""

    model_name: str
    prompt_version: str
    combo_key: str
    prompt_label: str
    material_count: int
    attempted_count: int
    latest_success: Mapping[str, ReviewLog]


async def _resolve_combo_selection(db: AsyncSession, task: TaskQueue, combo_key: str) -> ComboSelection:
    """解析并校验任务内的某组合（参数错误/组合不存在/旧任务抛 400）。

    可应用日志口径（预览与提交应用共用）：
    - 只取该组合的**成功**日志；
    - 同一素材有多条成功日志时取最新一条（按 log id）；
    - 素材是否已删除由调用方用 ``_split_applicable_logs`` 排除。
    """
    model_name, prompt_version = parse_combo_key(combo_key)
    normalized_key = f"{model_name}|{prompt_version}"
    logs = await _load_task_logs(db, task.id)
    if not logs:
        raise AnalysisReviewError(_OLD_TASK_MESSAGE)
    combo_logs = [
        log for log in logs if log.model_name == model_name and log.prompt_version == prompt_version
    ]
    if not combo_logs:
        raise AnalysisReviewError(f"任务 #{task.id} 中不存在组合 {normalized_key}（或该组合没有分析日志）")
    task_combos = _task_combinations(task)
    return ComboSelection(
        model_name=model_name,
        prompt_version=prompt_version,
        combo_key=normalized_key,
        prompt_label=resolve_combo_label(model_name, prompt_version, task_combos),
        material_count=_resolve_material_count(task, logs),
        attempted_count=len({log.inspiration_id for log in combo_logs}),
        latest_success=_latest_success_logs(combo_logs),
    )


# ── 任务对比（§5.1） ──


def _serialize_task(task: TaskQueue) -> dict[str, Any]:
    """任务基本信息（§5.1 ``task`` 字段）。"""
    return {
        "id": task.id,
        "type": task.type,
        "status": task.status,
        "total": task.total,
        "done": task.done,
        "error": task.error,
        "created_at": format_utc(task.created_at),
        "updated_at": format_utc(task.updated_at),
    }


def _parse_snapshot(snapshot: str | None) -> list[dict[str, Any]]:
    """解析批次快照 JSON 文本；为空/非法/非列表时返回空列表（不抛异常）。"""
    if not snapshot:
        return []
    try:
        data = json.loads(snapshot)
    except (TypeError, ValueError):
        logger.warning("应用批次快照不是合法 JSON，按空快照处理")
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


async def _load_batch_tasks(
    db: AsyncSession, batch: AnalysisApplyBatch
) -> tuple[TaskQueue | None, TaskQueue | None]:
    """读取批次关联的 apply / rollback 任务（按归属校验，缺失/被复用 id 返回 None）。"""
    apply_task = await db.get(TaskQueue, batch.apply_task_id) if batch.apply_task_id is not None else None
    if not _task_belongs_to_batch(apply_task, batch, "apply"):
        apply_task = None
    rollback_task = (
        await db.get(TaskQueue, batch.rollback_task_id) if batch.rollback_task_id is not None else None
    )
    if not _task_belongs_to_batch(rollback_task, batch, "rollback"):
        rollback_task = None
    return apply_task, rollback_task


@dataclass(frozen=True)
class SourceActiveTask:
    """源任务下仍在进行中的 apply / rollback 任务（跨批次并发保护用）。"""

    batch_id: int
    task_id: int
    mode: str  # "apply" | "rollback"


async def _find_active_source_tasks(db: AsyncSession, source_task_id: int) -> list[SourceActiveTask]:
    """扫描某源任务下**所有批次**的活跃 apply / rollback 任务（按批次 id 倒序）。

    口径：任务行存在且未终态（``_task_is_active``）；任务行缺失（未创建 / pending
    取消被物理删除 / 终态任务被清理）视为非活跃，与批次状态归一、``_apply_batch_active``
    保持一致；任务 id 被复用导致归属不符时同样视为缺失（``_task_belongs_to_batch``）。
    跨批次校验时任一活跃任务都算（含其它组合的批次），避免不同批次的应用与回滚并发
    互相覆盖标签。
    """
    result = await db.execute(
        select(AnalysisApplyBatch)
        .where(AnalysisApplyBatch.source_task_id == source_task_id)
        .order_by(AnalysisApplyBatch.id.desc())
    )
    active: list[SourceActiveTask] = []
    for batch in result.scalars().all():
        apply_task, rollback_task = await _load_batch_tasks(db, batch)
        for task_id, mode in (
            (batch.apply_task_id, "apply"),
            (batch.rollback_task_id, "rollback"),
        ):
            if task_id is None:
                continue
            task = apply_task if mode == "apply" else rollback_task
            if _task_is_active(task):
                active.append(SourceActiveTask(batch_id=batch.id, task_id=int(task_id), mode=mode))
    return active


def _normalize_batch_status(batch: AnalysisApplyBatch, apply_task: TaskQueue | None) -> str:
    """归一应用批次的展示状态，避免前端永久显示「应用中」。

    批次 ``status`` 为 pending/running 时：
    - 应用任务缺失（未创建 / pending 取消被物理删除 / 终态任务被清理）→ ``cancelled``
      （不再原样返回 pending/running；快照非空时仍可回滚，见 ``can_rollback``）；
    - 应用任务已终态（success/failed/cancelled）→ 用任务实际终态；
    - 应用任务仍 pending/running → 用任务实际状态（比批次状态更新）；
    - 其它异常非终态（如 paused）→ 保持批次状态。
    批次已是终态（success/failed/cancelled/rolled_back）时原样返回。
    """
    status = batch.status
    if status not in ACTIVE_TASK_STATUSES:
        return status
    if apply_task is None:
        return "cancelled"
    if apply_task.status in TERMINAL_TASK_STATUSES:
        return apply_task.status
    if apply_task.status in ACTIVE_TASK_STATUSES:
        return apply_task.status
    return status


async def _build_apply_batch_item(
    db: AsyncSession,
    batch: AnalysisApplyBatch,
    active_source_tasks: Sequence[SourceActiveTask],
) -> dict[str, Any]:
    """构造单个应用批次项（``latest_apply`` 与 ``apply_batches[]`` 共用字段与口径）。"""
    apply_task, rollback_task = await _load_batch_tasks(db, batch)
    status = _normalize_batch_status(batch, apply_task)
    # 可回滚条件（2026-12-15 对齐 + 独立复审 P1-2）：
    # - 快照非空且尚未回滚；
    # - **源任务下没有任何活跃 apply/rollback 任务**（含其它批次）：跨批次串行，
    #   避免回滚与另一批次的应用/回滚并发互相覆盖；
    # - 不要求 applied_count > 0：worker 可能在「快照已落库、计数尚未落库」时崩溃；
    # - 回滚任务缺失（被物理删除）→ 不阻塞回滚，``rollback_task_status`` 返回 null。
    can_rollback = (
        len(_parse_snapshot(batch.snapshot)) > 0 and batch.rolled_back_at is None and not active_source_tasks
    )
    return {
        "id": batch.id,
        "apply_task_id": batch.apply_task_id,
        "rollback_task_id": batch.rollback_task_id,
        "combo_key": batch.combo_key,
        "model_name": batch.model_name,
        "prompt_label": batch.prompt_label,
        "status": status,
        "applied_count": batch.applied_count or 0,
        "failed_count": batch.failed_count or 0,
        "skipped_count": batch.skipped_count or 0,
        "created_at": format_utc(batch.created_at),
        "finished_at": format_utc(batch.finished_at),
        "rolled_back_at": format_utc(batch.rolled_back_at),
        "can_rollback": can_rollback,
        "rollback_task_status": (rollback_task.status if rollback_task is not None else None),
    }


async def _load_apply_batch_items(db: AsyncSession, task_id: int) -> list[dict[str, Any]]:
    """读取源任务最近的应用批次（id 倒序、最多 20 条），供 latest_apply / apply_batches 使用。"""
    result = await db.execute(
        select(AnalysisApplyBatch)
        .where(AnalysisApplyBatch.source_task_id == task_id)
        .order_by(AnalysisApplyBatch.id.desc())
        .limit(APPLY_BATCH_HISTORY_LIMIT)
    )
    batches = list(result.scalars().all())
    if not batches:
        return []
    active_source_tasks = await _find_active_source_tasks(db, task_id)
    return [await _build_apply_batch_item(db, batch, active_source_tasks) for batch in batches]


async def get_task_comparison(db: AsyncSession, task_id: int) -> dict[str, Any]:
    """获取组合分析任务的对比指标、综合分、推荐与应用批次（§5.1）。

    ``latest_apply`` 为最新批次（兼容旧前端）；``apply_batches`` 为最近 20 个批次
    （id 倒序），每个批次各自归一状态并计算 ``can_rollback``（源任务级活跃检查）。

    抛出:
        AnalysisTaskNotFoundError: 任务不存在（404）
        AnalysisTaskNotFinishedError: 任务尚未终态（409）
        AnalysisReviewError: 非组合任务 / 旧任务无 task_id 日志（400）
    """
    task = await _get_task_or_raise(db, task_id)
    _ensure_task_ready(task)
    logs = await _load_task_logs(db, task.id)
    if not logs:
        raise AnalysisReviewError(_OLD_TASK_MESSAGE)

    material_count = _resolve_material_count(task, logs)
    task_combos = _task_combinations(task)

    # 按 (model_name, prompt_version) 分组：同一组合可能同时有成功/失败日志
    groups: dict[tuple[str, str], list[ReviewLog]] = {}
    for log in logs:
        groups.setdefault((log.model_name, log.prompt_version), []).append(log)

    tags_map = await _load_tags_map(db, [log.id for log in logs])

    # 一致性按「每个素材取最新成功日志的标签 id 集合」计算（与预览/应用同口径）
    combo_tag_sets: dict[str, dict[str, frozenset[int]]] = {}
    for (model_name, prompt_version), group_logs in groups.items():
        combo_key = f"{model_name}|{prompt_version}"
        combo_tag_sets[combo_key] = _latest_success_tag_sets(group_logs, tags_map)
    consistency_map = compute_consistency(combo_tag_sets)

    combinations: list[dict[str, Any]] = []
    for (model_name, prompt_version), group_logs in groups.items():
        combo_key = f"{model_name}|{prompt_version}"
        metrics = compute_combo_metrics(
            group_logs,
            tags_map,
            material_count,
            consistency=consistency_map.get(combo_key),
        )
        combinations.append(
            {
                "combo_key": combo_key,
                "model_name": model_name,
                "prompt_label": resolve_combo_label(model_name, prompt_version, task_combos),
                "prompt_version": prompt_version,
                **metrics,
            }
        )

    ranked, formula, recommendation = rank_combinations(combinations)
    # 应用批次历史：id 倒序最多 20 条；latest_apply 保持为最新批次（兼容现有前端），
    # 失败/无快照的新批次不会遮蔽旧批次回滚（旧批次仍在 apply_batches 中且各自
    # 计算 can_rollback）。
    apply_batches = await _load_apply_batch_items(db, task.id)
    latest_apply = apply_batches[0] if apply_batches else None

    return {
        "task": _serialize_task(task),
        "comparable": len(ranked) >= 2,
        "material_count": material_count,
        "combination_count": len(ranked),
        "combinations": ranked,
        "recommendation": recommendation,
        "formula": formula,
        "latest_apply": latest_apply,
        "apply_batches": apply_batches,
        "generated_at": format_utc(utcnow()),
    }


# ── 应用预览（§5.2） ──


async def _count_existing_ai_tags(db: AsyncSession, inspiration_ids: Sequence[str]) -> tuple[int, int]:
    """统计可应用素材中已有 AI 标签的素材数 / 标签关联总数（将被覆盖）。"""
    if not inspiration_ids:
        return 0, 0
    tagged: set[str] = set()
    tag_count = 0
    for chunk in _chunked(inspiration_ids):
        result = await db.execute(
            select(InspirationTag.inspiration_id).where(
                InspirationTag.inspiration_id.in_(chunk),
                InspirationTag.source == "ai_generated",
            )
        )
        for (inspiration_id,) in result.all():
            tagged.add(str(inspiration_id))
            tag_count += 1
    return len(tagged), tag_count


async def _build_preview_sample(
    db: AsyncSession,
    sample_logs: Sequence[ReviewLog],
    inspiration_meta: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """构造预览样例（最多 20 条：素材缩略图/作者 + 本次将写入的标签名/类别）。"""
    if not sample_logs:
        return []
    tags_map = await _load_tags_map(db, [log.id for log in sample_logs])
    tag_ids = sorted({tag_id for tags in tags_map.values() for tag_id, _confidence in tags})
    tag_meta: dict[int, dict[str, str]] = {}
    for chunk in _chunked(tag_ids):
        result = await db.execute(select(Tag.id, Tag.name, Tag.category).where(Tag.id.in_(chunk)))
        for tag_id, name, category in result.all():
            tag_meta[int(tag_id)] = {"name": str(name), "category": str(category)}

    sample: list[dict[str, Any]] = []
    for log in sample_logs:
        meta = inspiration_meta.get(log.inspiration_id) or {}
        tags: list[dict[str, str]] = []
        for tag_id, _confidence in tags_map.get(log.id, ()):
            info = tag_meta.get(tag_id)
            if info is None:
                # 标签已被删除：应用时同样会跳过，预览不展示
                continue
            tags.append({"name": info["name"], "category": info["category"]})
        sample.append(
            {
                "inspiration_id": log.inspiration_id,
                "thumbnail_path": meta.get("thumbnail_path"),
                "source_author": meta.get("source_author"),
                "tags": tags,
            }
        )
    return sample


async def get_apply_preview(db: AsyncSession, task_id: int, combo_key: str) -> dict[str, Any]:
    """获取某组合的应用预览（§5.2）。

    计数口径（满足 ``applicable + skipped_no_log + skipped_failed + skipped_deleted
    + skipped_no_tags = material_count``，当 ``material_count >= 有记录素材数``）：
    - ``applicable_count``：该组合有成功日志、素材未删除且日志至少有 1 个标签的
      素材数（与提交应用时选中的 log 集合同一口径）；
    - ``skipped_no_log_count``：``material_count - 该组合有成功/失败记录的素材数``
      （未跑到该组合）；
    - ``skipped_failed_count``：有失败日志但没有成功日志的素材数
      （``有记录素材数 - 有成功日志素材数``）；
    - ``skipped_deleted_count``：有成功日志但素材已删除/垃圾桶；
    - ``skipped_no_tags_count``：有成功日志、素材未删除但该日志 0 个标签快照
      （应用会因「没有提取到任何标签」失败，故不选中）；
    - ``existing_ai_tagged_count`` / ``existing_ai_tag_count``：可应用素材中当前已有
      ``source=ai_generated`` 关联的素材数 / 标签关联总数（提示将被覆盖）。
    """
    task = await _get_task_or_raise(db, task_id)
    _ensure_task_ready(task)
    selection = await _resolve_combo_selection(db, task, combo_key)

    inspiration_meta = await _load_inspiration_meta(db, list(selection.latest_success))
    tags_map = await _load_tags_map(db, [log.id for log in selection.latest_success.values()])
    applicable_logs, skipped_deleted, skipped_no_tags = _split_applicable_logs(
        selection.latest_success, inspiration_meta, tags_map
    )
    applicable_ids = [log.inspiration_id for log in applicable_logs]
    existing_tagged_count, existing_tag_count = await _count_existing_ai_tags(db, applicable_ids)
    sample = await _build_preview_sample(
        db,
        applicable_logs[:PREVIEW_SAMPLE_LIMIT],
        inspiration_meta,
    )
    skipped_no_log = max(0, selection.material_count - selection.attempted_count)
    skipped_failed = max(0, selection.attempted_count - len(selection.latest_success))

    return {
        "task_id": task.id,
        "combo_key": selection.combo_key,
        "model_name": selection.model_name,
        "prompt_label": selection.prompt_label,
        "material_count": selection.material_count,
        "applicable_count": len(applicable_logs),
        "skipped_no_log_count": skipped_no_log,
        "skipped_failed_count": skipped_failed,
        "skipped_deleted_count": skipped_deleted,
        "skipped_no_tags_count": skipped_no_tags,
        "existing_ai_tagged_count": existing_tagged_count,
        "existing_ai_tag_count": existing_tag_count,
        "sample": sample,
    }


# ── 创建应用批次 / 任务（§5.3） ──


async def _apply_batch_active(db: AsyncSession, batch: AnalysisApplyBatch) -> bool:
    """批次是否仍在进行中（与 ``_normalize_batch_status`` / ``_find_active_source_tasks`` 同口径）。

    口径：批次 ``status`` 为 pending/running 且关联的 apply 任务存在且未终态；
    任务缺失（未创建 / pending 取消被物理删除 / 终态任务被清理）或已终态 → 非进行中，
    允许重新提交（否则会永久卡死无法再次应用），展示状态同时归一为 cancelled/终态。
    """
    if batch.status not in ACTIVE_TASK_STATUSES:
        return False
    if batch.apply_task_id is None:
        return False
    task = await db.get(TaskQueue, batch.apply_task_id)
    if not _task_belongs_to_batch(task, batch, "apply"):
        return False
    return _task_is_active(task)


async def _ensure_no_inflight_apply(db: AsyncSession, source_task_id: int, combo_key: str) -> None:
    """同任务同组合已有进行中的应用批次 → 409（中文「已有应用任务进行中」）。"""
    result = await db.execute(
        select(AnalysisApplyBatch)
        .where(
            AnalysisApplyBatch.source_task_id == source_task_id,
            AnalysisApplyBatch.combo_key == combo_key,
            AnalysisApplyBatch.status.in_(tuple(ACTIVE_TASK_STATUSES)),
        )
        .order_by(AnalysisApplyBatch.id.desc())
    )
    for batch in result.scalars().all():
        if await _apply_batch_active(db, batch):
            hint = f"任务 #{batch.apply_task_id}（批次 #{batch.id}）"
            raise AnalysisReviewConflictError(f"该组合已有应用任务进行中：{hint}，请等待其完成后再提交")


async def create_apply_for_task(db: AsyncSession, task_id: int, combo_key: str) -> dict[str, Any]:
    """为某组合创建应用批次与 ``apply_analysis`` 任务（§5.3）。

    流程：解析该组合可应用的成功日志（每素材取最新、排除已删除素材与无标签日志）→
    校验无进行中的应用/回滚任务 → 写 ``AnalysisApplyBatch``（预置 ``skipped_count`` =
    未纳入应用的素材数）→ 调 ``create_apply_analysis_task``（内部 commit 并回写任务
    id）→ 设置 ``batch.apply_task_id`` 后 commit。

    返回:
        ``{batch_id, task_id, count, skipped_count, message}``。

    抛出:
        AnalysisTaskNotFoundError: 任务不存在（404）
        AnalysisTaskNotFinishedError: 任务未终态（409）
        AnalysisReviewConflictError: 已有应用/回滚任务进行中（409）
        AnalysisReviewError: 组合非法 / 无可用成功日志（400）
    """
    async with _CREATE_LOCK:
        task = await _get_task_or_raise(db, task_id)
        _ensure_task_ready(task)
        selection = await _resolve_combo_selection(db, task, combo_key)

        inspiration_meta = await _load_inspiration_meta(db, list(selection.latest_success))
        tags_map = await _load_tags_map(db, [log.id for log in selection.latest_success.values()])
        applicable_logs, _skipped_deleted, _skipped_no_tags = _split_applicable_logs(
            selection.latest_success, inspiration_meta, tags_map
        )
        if not applicable_logs:
            raise AnalysisReviewError(
                f"组合 {selection.combo_key} 没有可应用的成功日志"
                "（素材已删除、分析失败或未提取到标签），无法应用"
            )

        await _ensure_no_inflight_apply(db, task.id, selection.combo_key)
        # 源任务级回滚保护：任一批次（含其它组合）的回滚任务仍活跃时不允许提交应用，
        # 避免跨批次的应用与回滚并发互相覆盖标签。
        active_source_tasks = await _find_active_source_tasks(db, task.id)
        active_rollback = next((hint for hint in active_source_tasks if hint.mode == "rollback"), None)
        if active_rollback is not None:
            raise AnalysisReviewConflictError(
                f"该任务有回滚任务 #{active_rollback.task_id} 进行中"
                f"（批次 #{active_rollback.batch_id}），"
                "请等待回滚完成后再应用"
            )
        active_apply = next((hint for hint in active_source_tasks if hint.mode == "apply"), None)
        if active_apply is not None:
            raise AnalysisReviewConflictError(
                f"该任务已有应用任务 #{active_apply.task_id} 进行中"
                f"（批次 #{active_apply.batch_id}），"
                "请等待应用完成后再提交"
            )

        log_ids = [log.id for log in applicable_logs]
        count = len(log_ids)
        pre_skipped = max(0, selection.material_count - count)

        batch = AnalysisApplyBatch(
            source_task_id=task.id,
            combo_key=selection.combo_key,
            model_name=selection.model_name,
            prompt_label=selection.prompt_label,
            status="pending",
            applied_count=0,
            failed_count=0,
            # 未纳入本次应用的素材（无日志/失败/已删除/无标签）预置进跳过数；执行器
            # 运行期跳过/失败/应用均在此初值上累加（与 apply_analysis 执行器约定一致）。
            skipped_count=pre_skipped,
        )
        db.add(batch)
        await db.flush()
        batch_id = batch.id
        source_task_id = task.id
        try:
            apply_task = await create_apply_analysis_task(db, batch_id, log_ids, mode="apply")
        except Exception:
            try:
                await db.rollback()
            except Exception:
                logger.warning("创建应用任务失败后回滚事务异常（batch=%s）", batch_id, exc_info=True)
            # 注意：rollback 后 ORM 对象属性已过期，日志只能使用提前捕获的普通值
            logger.exception("创建应用任务失败（batch=%s, task=%s）", batch_id, source_task_id)
            raise AnalysisReviewError("创建应用任务失败，请稍后重试", status_code=500) from None

        # create_apply_analysis_task 内部已写 apply_task_id；这里再显式设置一次（幂等），
        # 随后 commit 保证批次与任务 id 的关联落库。
        batch.apply_task_id = apply_task.id
        await db.commit()
        return {
            "batch_id": batch_id,
            "task_id": apply_task.id,
            "count": count,
            "skipped_count": pre_skipped,
            "message": f"已创建应用任务 #{apply_task.id}（{count} 个素材）",
        }


# ── 创建回滚任务（§5.4） ──


async def create_rollback_for_batch(db: AsyncSession, batch_id: int) -> dict[str, Any]:
    """为某应用批次创建回滚任务（§5.4）。

    校验顺序：批次存在（404）→ 快照非空 / 未回滚（400）→ 源任务下**任一批次**
    的 apply/rollback 任务仍活跃（409，含任务号与批次号提示）→ 建任务。

    说明：不要求 ``applied_count>0``——worker 崩溃在「快照已落库、计数尚未落库」
    时，快照内素材仍可回滚（与 ``latest_apply.can_rollback`` 同口径）。
    跨批次串行：同一源任务下若有其它批次正在应用或回滚（含不同组合），同样拒绝，
    避免两个 apply_analysis 任务并发写同一批素材的 AI 标签与快照。

    返回:
        ``{batch_id, task_id, count, message}``。

    抛出:
        AnalysisTaskNotFoundError: 批次不存在（404）
        AnalysisReviewConflictError: 源任务下已有回滚任务进行中 / 应用任务未结束（409）
        AnalysisReviewError: 无快照 / 已回滚（400）
    """
    async with _CREATE_LOCK:
        batch = await db.get(AnalysisApplyBatch, batch_id)
        if batch is None:
            raise AnalysisTaskNotFoundError(f"应用批次 #{batch_id} 不存在")

        snapshot = _parse_snapshot(batch.snapshot)
        if not snapshot:
            raise AnalysisReviewError("该批次没有可回滚的快照（未应用任何素材或快照为空），无法回滚")
        if batch.rolled_back_at is not None:
            raise AnalysisReviewError("该批次已回滚，无需重复回滚")

        # 源任务级扫描：同一源任务下任一批次（含其它组合）的 apply/rollback 任务仍
        # 活跃时不允许再建回滚任务，避免跨批次并发互相覆盖；任务行缺失视为非活跃。
        active_source_tasks = await _find_active_source_tasks(db, batch.source_task_id)
        active_rollback = next((hint for hint in active_source_tasks if hint.mode == "rollback"), None)
        if active_rollback is not None:
            raise AnalysisReviewConflictError(
                f"已有回滚任务 #{active_rollback.task_id} 进行中"
                f"（批次 #{active_rollback.batch_id}），"
                "请等待其完成后再重试"
            )

        active_apply = next((hint for hint in active_source_tasks if hint.mode == "apply"), None)
        if active_apply is not None:
            raise AnalysisReviewConflictError(
                f"应用任务 #{active_apply.task_id} 尚未结束"
                f"（批次 #{active_apply.batch_id}），请等待应用完成后再回滚"
            )

        total = len(snapshot)
        batch_id_value = batch.id
        try:
            rb_task = await create_apply_analysis_task(db, batch_id_value, [], mode="rollback", total=total)
        except Exception:
            try:
                await db.rollback()
            except Exception:
                logger.warning(
                    "创建回滚任务失败后回滚事务异常（batch=%s）",
                    batch_id_value,
                    exc_info=True,
                )
            # 注意：rollback 后 ORM 对象属性已过期，日志只能使用提前捕获的普通值
            logger.exception("创建回滚任务失败（batch=%s）", batch_id_value)
            raise AnalysisReviewError("创建回滚任务失败，请稍后重试", status_code=500) from None

        # create_apply_analysis_task 内部已写 rollback_task_id；这里显式设置并 commit
        batch.rollback_task_id = rb_task.id
        await db.commit()
        return {
            "batch_id": batch_id_value,
            "task_id": rb_task.id,
            "count": total,
            "message": f"已创建回滚任务 #{rb_task.id}（{total} 个素材）",
        }
