"""组合分析结果批量应用 / 回滚任务（apply_analysis）。

应用与回滚共用同一任务类型，由 payload.mode 区分：
- ``apply``：按 ``log_ids`` 逐条把分析结果写入素材（覆盖 AI 标签、保留手动标签、
  恢复主色、登记向量回填）。应用前先把素材原有 AI 标签/主色写入批次快照并落库，
  因此取消/部分失败/崩溃后已应用（或已落快照）的素材仍可回滚；
- ``rollback``：按批次快照逐条恢复应用前的 AI 标签与主色调（手动标签保留）。

任务由 worker 通过 ``TASK_HANDLERS`` 调度：``priority=0``、``max_retries=0``
（应用/回滚不自动重试，避免重复应用破坏快照语义）、可取消不可暂停；
取消检查发生在每个条目边界，已应用条目留在快照中。

任务 result（字段名固定，前端任务中心按此消费）：
- apply: ``{"mode","batch_id","source_task_id","combo_key","model_name","prompt_label",
  "total_requested","applied_count","failed_count","skipped_count","failed":[...],
  "failed_truncated"}``；
- rollback: ``{"mode","batch_id","source_apply_task_id","total_requested","restored_count",
  "failed_count","skipped_count","failed":[...],"failed_truncated"}``。
``failed`` 明细最多保留前 ``_MAX_FAILED_DETAILS``（100）条（单条错误文案上限
``_ERROR_TEXT_LIMIT`` 字符），超出时 ``failed_truncated=true``，完整失败数见
``failed_count``；避免大批量失败时 result 无界膨胀。
快照只存 ``analysis_apply_batches.snapshot``，不放进 task.result。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from typing import Any

from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inspiration import AIAnalysisLog, AnalysisApplyBatch, Inspiration
from app.models.task import TaskQueue
from app.services.ai_analysis_service import (
    apply_analysis_to_material,
    restore_previous_ai_state,
    snapshot_previous_ai_state,
)
from app.services.task_runners.common import (
    PermanentTaskError,
    _broadcast_task_event,
    is_cancelled,
    utcnow,
)

logger = logging.getLogger(__name__)

APPLY_MODE_APPLY = "apply"
APPLY_MODE_ROLLBACK = "rollback"
"""失败明细里的错误文案上限（避免单条异常把 result 撑得过大）。"""
_ERROR_TEXT_LIMIT = 500
"""task.result.failed 最多保留的明细条数（超出部分只体现在 failed_count 与 failed_truncated）。"""
_MAX_FAILED_DETAILS = 100


# ============ 快照与基础工具 ============


def _normalize_log_ids(log_ids: Sequence[int | str] | None) -> list[int | str]:
    """归一 log_ids：数字字符串转 int、去重保序；无效值原样保留（执行时计入 skipped）。"""
    normalized: list[int | str] = []
    seen: set[str] = set()
    for raw in log_ids or []:
        if raw is None or isinstance(raw, bool):
            continue
        if isinstance(raw, int):
            key = f"i:{raw}"
            if key not in seen:
                seen.add(key)
                normalized.append(raw)
            continue
        text_value = str(raw).strip()
        if not text_value:
            continue
        try:
            parsed = int(text_value)
        except ValueError:
            key = f"s:{text_value}"
            if key not in seen:
                seen.add(key)
                normalized.append(text_value)
            continue
        key = f"i:{parsed}"
        if key not in seen:
            seen.add(key)
            normalized.append(parsed)
    return normalized


def _parse_log_id(raw: int | str | None) -> int | None:
    """把 payload 里的日志 id 解析为 int；无法解析返回 None（执行器计入 skipped）。"""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if raw is None:
        return None
    text_value = str(raw).strip()
    if not text_value:
        return None
    try:
        return int(text_value)
    except ValueError as exc:
        logger.debug("apply_analysis: 日志 id 非数字，按 skipped 处理: %s", exc)
        return None


def _read_snapshot(batch: AnalysisApplyBatch) -> list[dict[str, Any]]:
    """宽松读取快照条目：空/损坏/非列表返回 []（工厂算 total 与异常清理用）。"""
    raw = batch.snapshot
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        logger.debug("apply_analysis: 快照 JSON 解析失败（按空快照处理）: %s", exc)
        return []
    if not isinstance(data, list):
        return []
    return [entry for entry in data if isinstance(entry, dict)]


def _require_snapshot(batch: AnalysisApplyBatch) -> list[dict[str, Any]]:
    """严格读取快照条目：损坏时抛永久错误，避免回滚悄悄漏掉条目。"""
    raw = batch.snapshot
    if raw is None or raw == "":
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise PermanentTaskError(f"批次 #{batch.id} 的快照数据损坏，无法继续") from exc
    if not isinstance(data, list):
        raise PermanentTaskError(f"批次 #{batch.id} 的快照格式无效（应为列表）")
    if any(not isinstance(entry, dict) for entry in data):
        raise PermanentTaskError(f"批次 #{batch.id} 的快照包含无效条目")
    return data


def _dump_snapshot(entries: list[dict[str, Any]]) -> str:
    """序列化快照条目（中文不转义，便于排查）。

    已知边界：每处理一条素材都会把整份快照重新序列化并整列写回（O(N²) 写入量）。
    当前按组合分析单次应用的常见规模（单任务素材量，通常 ≤ 数百条）设计，未做增量
    存储；若未来单批上千条，应改为独立快照表/追加式存储，而不是继续整列重写。
    """
    return json.dumps(entries, ensure_ascii=False)


def _log_succeeded(error: str | None) -> bool:
    """日志是否成功：与 ai_analysis_service 的成功口径一致（error 为 NULL 或空串）。"""
    return error is None or error == ""


def _short_error(exc: BaseException) -> str:
    """异常转失败明细文案（截断过长文本）。"""
    text_value = str(exc).strip() or exc.__class__.__name__
    if len(text_value) <= _ERROR_TEXT_LIMIT:
        return text_value
    return text_value[:_ERROR_TEXT_LIMIT] + "…"


async def _safe_rollback(db: AsyncSession) -> None:
    """安全回滚会话（清理失败条目留下的半成品事务，避免脏会话影响后续条目）。"""
    try:
        await db.rollback()
    except Exception as exc:  # noqa: BLE001 —— 回滚失败只记日志，不掩盖原始错误
        logger.debug("apply_analysis 回滚会话异常（预期降级）：%s", exc)


async def _refresh_task(db: AsyncSession, task: TaskQueue) -> TaskQueue:
    """重载任务行：apply/restore 内部可能 commit/rollback，ORM 对象可能已过期。

    主键从 identity 取而不是读属性：rollback 后连 ``task.id`` 都会触发同步惰性
    加载（异步会话下抛 MissingGreenlet），必须避开属性访问。
    """
    fresh = await db.get(TaskQueue, _pk(task), populate_existing=True)
    return fresh if fresh is not None else task


def _pk(obj: Any) -> int:
    """读取 ORM 对象主键（rollback 后对象过期也能安全取到 identity 主键）。"""
    state = sa_inspect(obj)
    if state.identity:
        return int(state.identity[0])
    return int(obj.id)


async def _require_batch(db: AsyncSession, batch_id: int) -> AnalysisApplyBatch:
    """重载批次行；执行期间批次被删除时抛永久错误（不能继续写计数/快照）。"""
    fresh = await db.get(AnalysisApplyBatch, batch_id, populate_existing=True)
    if fresh is None:
        raise PermanentTaskError(f"应用批次 #{batch_id} 在任务执行期间被删除")
    return fresh


# ============ result 构造 ============


def _failed_details(
    failed: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """把失败明细限制在前 ``_MAX_FAILED_DETAILS`` 条，并返回是否发生截断。"""
    return failed[:_MAX_FAILED_DETAILS], len(failed) > _MAX_FAILED_DETAILS


def _build_apply_result(
    *,
    batch: AnalysisApplyBatch | None,
    batch_id: int,
    total_requested: int,
    applied_count: int,
    failed_count: int,
    skipped_count: int,
    failed: list[dict[str, Any]],
) -> dict[str, Any]:
    """构造 apply 任务 result（字段名固定按规格 §6）。"""
    failed_details, failed_truncated = _failed_details(failed)
    return {
        "mode": APPLY_MODE_APPLY,
        "batch_id": batch.id if batch is not None else batch_id,
        "source_task_id": batch.source_task_id if batch is not None else None,
        "combo_key": batch.combo_key if batch is not None else "",
        "model_name": batch.model_name if batch is not None else "",
        "prompt_label": batch.prompt_label if batch is not None else "",
        "total_requested": total_requested,
        "applied_count": applied_count,
        "failed_count": failed_count,
        "skipped_count": skipped_count,
        "failed": failed_details,
        "failed_truncated": failed_truncated,
    }


def _build_rollback_result(
    *,
    batch: AnalysisApplyBatch | None,
    batch_id: int,
    total_requested: int,
    restored_count: int,
    failed_count: int,
    skipped_count: int,
    failed: list[dict[str, Any]],
) -> dict[str, Any]:
    """构造 rollback 任务 result（字段名固定按规格 §6）。"""
    failed_details, failed_truncated = _failed_details(failed)
    return {
        "mode": APPLY_MODE_ROLLBACK,
        "batch_id": batch.id if batch is not None else batch_id,
        "source_apply_task_id": batch.apply_task_id if batch is not None else None,
        "total_requested": total_requested,
        "restored_count": restored_count,
        "failed_count": failed_count,
        "skipped_count": skipped_count,
        "failed": failed_details,
        "failed_truncated": failed_truncated,
    }


# ============ 任务创建 ============


async def create_apply_analysis_task(
    db: AsyncSession,
    batch_id: int,
    log_ids: Sequence[int | str] | None = None,
    mode: str = APPLY_MODE_APPLY,
    total: int | None = None,
) -> TaskQueue:
    """创建 apply_analysis 任务并绑定到应用批次，返回任务对象。

    参数:
        db: 数据库会话
        batch_id: 应用批次 id（``analysis_apply_batches.id``）
        log_ids: 待应用日志 id 列表（apply 模式使用；可传 int 或数字字符串）
        mode: ``apply``（应用）或 ``rollback``（回滚）
        total: 任务总数；缺省时 apply 取 ``len(log_ids)``、rollback 取快照条目数

    返回:
        新建的任务记录（``type='apply_analysis'``、``priority=0``、``max_retries=0``）

    副作用:
        - 内部 ``commit``（任务、批次绑定一次落库）；
        - apply 写 ``batch.apply_task_id``，rollback 写 ``batch.rollback_task_id``。

    抛出:
        ValueError: 不支持的 mode / 批次不存在。
    """
    if mode not in (APPLY_MODE_APPLY, APPLY_MODE_ROLLBACK):
        raise ValueError(f"不支持的应用模式: {mode}")
    batch = await db.get(AnalysisApplyBatch, batch_id)
    if batch is None:
        raise ValueError(f"应用批次 #{batch_id} 不存在")

    normalized_ids = _normalize_log_ids(log_ids)
    payload: dict[str, Any] = {"batch_id": batch_id, "mode": mode}
    if mode == APPLY_MODE_APPLY:
        payload["log_ids"] = normalized_ids
    if total is None:
        if mode == APPLY_MODE_ROLLBACK:
            total = len(_read_snapshot(batch))
        else:
            total = len(normalized_ids)

    task = TaskQueue(
        type="apply_analysis",
        status="pending",
        priority=0,
        progress=0,
        total=total,
        done=0,
        result=payload,
        max_retries=0,
    )
    db.add(task)
    await db.flush()
    if mode == APPLY_MODE_ROLLBACK:
        batch.rollback_task_id = task.id
    else:
        batch.apply_task_id = task.id
    await db.commit()
    await db.refresh(task)
    return task


# ============ 任务取消/删除时的批次同步 ============


async def sync_apply_batch_on_task_cancel_or_delete(
    db: AsyncSession, *, task_type: str, task_id: int
) -> None:
    """任务被取消/删除时同步收尾应用批次（不经过 runner 的入口）。

    为什么需要：任务中心对 pending 队列任务「取消」= 物理删除
    （见 ``routers/tasks.py`` 的 cancel/delete），``apply_analysis`` 执行器永远不会
    被调用；若不同步，``AnalysisApplyBatch`` 会永久停在 pending/running（对比接口
    的 ``latest_apply`` 卡 pending、已落快照也无法回滚）。运行中取消与「僵尸
    running」删除同样走这里兜底。

    规则（调用方负责 commit）：
    - apply 任务绑定（``batch.apply_task_id == task_id``）且批次仍在 ``pending``/
      ``running``：批次置 ``cancelled``、``error='用户手动取消'``、
      ``finished_at=utcnow()``；保留已有 applied/failed/skipped 计数与已落快照
      （已落快照仍可回滚）。批次已终态（success/failed/cancelled/rolled_back）时
      不动——删除历史终态任务只是清理记录，不能把成功批次改写成 cancelled。
    - 回滚任务绑定（``batch.rollback_task_id == task_id``）：不写 ``rolled_back_at``
      / ``finished_at``，不改批次状态，保留快照可重试；清空 ``rollback_task_id``
      （任务删除后不再引用，避免 SQLite 主键复用造成错配；``latest_apply`` 的
      ``rollback_task_status`` 归 null，下一次回滚可正常创建）。
    """
    if task_type != "apply_analysis":
        return
    now = utcnow()
    apply_batches = (
        await db.execute(
            select(AnalysisApplyBatch).where(AnalysisApplyBatch.apply_task_id == task_id)
        )
    ).scalars().all()
    for batch in apply_batches:
        if batch.status in ("pending", "running"):
            batch.status = "cancelled"
            batch.error = "用户手动取消"
            batch.finished_at = now

    rollback_batches = (
        await db.execute(
            select(AnalysisApplyBatch).where(
                AnalysisApplyBatch.rollback_task_id == task_id
            )
        )
    ).scalars().all()
    for batch in rollback_batches:
        batch.rollback_task_id = None


# ============ 应用模式 ============


async def _commit_apply_progress(
    db: AsyncSession,
    task: TaskQueue,
    batch: AnalysisApplyBatch,
    *,
    total_requested: int,
    processed: int,
    applied_count: int,
    failed_count: int,
    skipped_count: int,
    failed_items: list[dict[str, Any]],
) -> None:
    """落库应用进度：批次计数/快照 + 任务 done/progress/result，并广播进度事件。"""
    batch.applied_count = applied_count
    batch.failed_count = failed_count
    batch.skipped_count = skipped_count
    task = await _refresh_task(db, task)
    task.done = min(processed, total_requested)
    task.progress = round(task.done / total_requested * 100) if total_requested else 100
    task.updated_at = utcnow()
    task.result = _build_apply_result(
        batch=batch,
        batch_id=batch.id,
        total_requested=total_requested,
        applied_count=applied_count,
        failed_count=failed_count,
        skipped_count=skipped_count,
        failed=failed_items,
    )
    await db.commit()
    await _broadcast_task_event(task, "progress")


async def _finish_apply_cancelled(
    db: AsyncSession,
    task: TaskQueue,
    batch: AnalysisApplyBatch,
    *,
    total_requested: int,
    processed: int,
    applied_count: int,
    failed_count: int,
    skipped_count: int,
    failed_items: list[dict[str, Any]],
) -> None:
    """应用任务取消收尾：批次置 cancelled、保留已应用快照，任务保持外部置的 cancelled。"""
    batch = await _require_batch(db, _pk(batch))
    batch.status = "cancelled"
    batch.error = "用户手动取消"
    # 取消接口可能已同步收尾并写入 finished_at：保留更早的结束时间，不重复覆盖
    if batch.finished_at is None:
        batch.finished_at = utcnow()
    batch.applied_count = applied_count
    batch.failed_count = failed_count
    batch.skipped_count = skipped_count
    task = await _refresh_task(db, task)
    task.done = min(processed, total_requested)
    task.progress = round(task.done / total_requested * 100) if total_requested else 0
    task.updated_at = utcnow()
    task.result = _build_apply_result(
        batch=batch,
        batch_id=batch.id,
        total_requested=total_requested,
        applied_count=applied_count,
        failed_count=failed_count,
        skipped_count=skipped_count,
        failed=failed_items,
    )
    await db.commit()
    await _broadcast_task_event(task, "progress")
    logger.info(
        f"应用分析结果任务被取消: #{task.id} 已应用 {applied_count} 个素材，"
        f"失败 {failed_count}，跳过 {skipped_count}（已应用快照保留）"
    )


async def _fail_apply(
    db: AsyncSession,
    task: TaskQueue,
    batch: AnalysisApplyBatch,
    *,
    total_requested: int,
    applied_count: int,
    failed_count: int,
    skipped_count: int,
    failed_items: list[dict[str, Any]],
    message: str,
) -> None:
    """应用任务失败收尾：批次置 failed、落计数/result 后抛永久错误（worker 标记 task failed）。"""
    batch = await _require_batch(db, _pk(batch))
    batch.status = "failed"
    batch.error = message
    batch.finished_at = utcnow()
    batch.applied_count = applied_count
    batch.failed_count = failed_count
    batch.skipped_count = skipped_count
    task = await _refresh_task(db, task)
    task.done = min(applied_count + failed_count + skipped_count, total_requested)
    task.progress = round(task.done / total_requested * 100) if total_requested else 0
    task.updated_at = utcnow()
    task.result = _build_apply_result(
        batch=batch,
        batch_id=batch.id,
        total_requested=total_requested,
        applied_count=applied_count,
        failed_count=failed_count,
        skipped_count=skipped_count,
        failed=failed_items,
    )
    await db.commit()
    raise PermanentTaskError(message)


async def _run_apply(
    db: AsyncSession,
    task: TaskQueue,
    batch: AnalysisApplyBatch,
    raw_log_ids: Sequence[int | str],
) -> None:
    """执行应用模式：逐条校验 → 存快照 → 应用 → 更新进度/计数。"""
    batch_id = batch.id
    log_ids: list[int | None] = [_parse_log_id(raw) for raw in raw_log_ids]
    total_requested = len(log_ids)
    base_applied = batch.applied_count or 0
    base_failed = batch.failed_count or 0
    # 批次 skipped_count 可能由创建方预置为「源任务中未纳入本次应用的素材数」，
    # 执行器在初值上累加运行期跳过，而不是覆盖（否则 latest_apply 对不上规格）。
    base_skipped = batch.skipped_count or 0

    if batch.status == "rolled_back":
        # 已回滚批次拒绝再次应用：任务永久失败，但绝不能改写批次的 rolled_back 状态
        task = await _refresh_task(db, task)
        task.updated_at = utcnow()
        task.result = _build_apply_result(
            batch=batch,
            batch_id=batch_id,
            total_requested=total_requested,
            applied_count=base_applied,
            failed_count=base_failed,
            skipped_count=base_skipped,
            failed=[],
        )
        await db.commit()
        raise PermanentTaskError("该应用批次已回滚，不能再次应用")

    if await is_cancelled(db, task):
        await _finish_apply_cancelled(
            db,
            task,
            batch,
            total_requested=total_requested,
            processed=0,
            applied_count=base_applied,
            failed_count=base_failed,
            skipped_count=base_skipped,
            failed_items=[],
        )
        return

    if total_requested == 0:
        await _fail_apply(
            db,
            task,
            batch,
            total_requested=0,
            applied_count=base_applied,
            failed_count=base_failed,
            skipped_count=base_skipped,
            failed_items=[],
            message="没有可应用的日志（log_ids 为空）",
        )
        return

    # 已有快照（理论上新批次为空；崩溃后重跑时保留已有条目，损坏直接失败）
    try:
        entries = _require_snapshot(batch)
    except PermanentTaskError as exc:
        await _fail_apply(
            db,
            task,
            batch,
            total_requested=total_requested,
            applied_count=base_applied,
            failed_count=base_failed,
            skipped_count=base_skipped,
            failed_items=[],
            message=str(exc),
        )
        return

    # 进入运行态：任务进度/结果先落一份零值，便于前端立刻看到 total
    batch.status = "running"
    batch.error = None
    batch.apply_task_id = task.id
    task = await _refresh_task(db, task)
    task.total = total_requested
    task.done = 0
    task.progress = 0
    task.error = None
    task.updated_at = utcnow()
    task.result = _build_apply_result(
        batch=batch,
        batch_id=batch_id,
        total_requested=total_requested,
        applied_count=base_applied,
        failed_count=base_failed,
        skipped_count=base_skipped,
        failed=[],
    )
    await db.commit()
    await _broadcast_task_event(task, "progress")

    applied = 0
    failed = 0
    skipped = 0
    processed = 0
    failed_items: list[dict[str, Any]] = []

    def _counts() -> dict[str, int]:
        """当前累计计数（批次预置初值 + 本次运行期计数）。"""
        return {
            "applied_count": base_applied + applied,
            "failed_count": base_failed + failed,
            "skipped_count": base_skipped + skipped,
        }

    for log_id in log_ids:
        # 取消检查：停止后续条目；已应用条目仍留在快照中，可发起回滚
        if await is_cancelled(db, task):
            await _finish_apply_cancelled(
                db,
                task,
                batch,
                total_requested=total_requested,
                processed=processed,
                applied_count=base_applied + applied,
                failed_count=base_failed + failed,
                skipped_count=base_skipped + skipped,
                failed_items=failed_items,
            )
            return
        processed += 1

        if log_id is None:
            skipped += 1
            await _commit_apply_progress(
                db,
                task,
                batch,
                total_requested=total_requested,
                processed=processed,
                failed_items=failed_items,
                **_counts(),
            )
            continue

        # 1) 校验日志：存在、标签分析日志、成功（error 为空）
        log_row = (
            await db.execute(
                select(
                    AIAnalysisLog.id,
                    AIAnalysisLog.inspiration_id,
                    AIAnalysisLog.error,
                    AIAnalysisLog.log_type,
                    AIAnalysisLog.apply_tags,
                ).where(AIAnalysisLog.id == log_id)
            )
        ).first()
        if (
            log_row is None
            or (log_row.log_type or "analysis") != "analysis"
            or not _log_succeeded(log_row.error)
        ):
            skipped += 1
            await _commit_apply_progress(
                db,
                task,
                batch,
                total_requested=total_requested,
                processed=processed,
                failed_items=failed_items,
                **_counts(),
            )
            continue
        inspiration_id = log_row.inspiration_id

        # 2) 应用前快照：素材不存在/已删除返回 None → skipped，不写入快照
        try:
            previous = await snapshot_previous_ai_state(db, inspiration_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 —— 单条失败记录并继续
            await _safe_rollback(db)
            batch = await _require_batch(db, batch_id)
            failed += 1
            failed_items.append(
                {
                    "log_id": log_id,
                    "inspiration_id": inspiration_id,
                    "error": _short_error(exc),
                }
            )
            await _commit_apply_progress(
                db,
                task,
                batch,
                total_requested=total_requested,
                processed=processed,
                failed_items=failed_items,
                **_counts(),
            )
            continue
        if previous is None:
            skipped += 1
            await _commit_apply_progress(
                db,
                task,
                batch,
                total_requested=total_requested,
                processed=processed,
                failed_items=failed_items,
                **_counts(),
            )
            continue

        # 3) 先追加并落库快照，再调用应用逻辑：保证取消/崩溃后已应用项可回滚
        entries.append(
            {
                "inspiration_id": inspiration_id,
                "log_id": log_id,
                # 应用会把原日志 apply_tags 置 True；保存旧值供回滚恢复
                "log_apply_tags": log_row.apply_tags,
                "tags": previous.get("tags", []),
                "dominant_colors": previous.get("dominant_colors"),
            }
        )
        batch.snapshot = _dump_snapshot(entries)
        await db.commit()

        # 4) 复用现有应用逻辑（覆盖 AI 标签 / 保留手动标签 / 主色 / 登记向量）
        try:
            await apply_analysis_to_material(db, log_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 —— 单条失败记录并继续
            await _safe_rollback(db)
            batch = await _require_batch(db, batch_id)
            # 应用未成功：移除本条快照，避免回滚把未应用项当成已应用
            entries = _read_snapshot(batch)
            entries = [
                entry
                for entry in entries
                if not (
                    entry.get("log_id") == log_id
                    and entry.get("inspiration_id") == inspiration_id
                )
            ]
            batch.snapshot = _dump_snapshot(entries)
            failed += 1
            failed_items.append(
                {
                    "log_id": log_id,
                    "inspiration_id": inspiration_id,
                    "error": _short_error(exc),
                }
            )
            await _commit_apply_progress(
                db,
                task,
                batch,
                total_requested=total_requested,
                processed=processed,
                failed_items=failed_items,
                **_counts(),
            )
            continue

        # 5) 应用成功：apply 内部 commit/rollback 过同一会话，重载批次后再更新计数
        batch = await _require_batch(db, batch_id)
        entries = _read_snapshot(batch)
        applied += 1
        await _commit_apply_progress(
            db,
            task,
            batch,
            total_requested=total_requested,
            processed=processed,
            failed_items=failed_items,
            **_counts(),
        )

    # 最后一条处理完后被取消：按取消收尾（已处理条目保留在快照中）
    if await is_cancelled(db, task):
        await _finish_apply_cancelled(
            db,
            task,
            batch,
            total_requested=total_requested,
            processed=processed,
            applied_count=base_applied + applied,
            failed_count=base_failed + failed,
            skipped_count=base_skipped + skipped,
            failed_items=failed_items,
        )
        return

    batch = await _require_batch(db, batch_id)
    applied_total = base_applied + applied
    failed_total = base_failed + failed
    skipped_total = base_skipped + skipped

    if applied_total <= 0:
        # 没有任何素材成功应用：任务失败（批次置 failed），避免前端显示「应用完成 0 个」
        if failed > 0:
            sample = failed_items[0]["error"] if failed_items else ""
            message = f"应用分析结果失败：{failed} 个素材应用失败"
            if skipped > 0:
                message += f"，{skipped} 个跳过"
            if sample:
                message += f"：{sample}"
        else:
            message = f"没有可应用的素材：{skipped} 个日志/素材校验未通过（已跳过）"
        await _fail_apply(
            db,
            task,
            batch,
            total_requested=total_requested,
            applied_count=applied_total,
            failed_count=failed_total,
            skipped_count=skipped_total,
            failed_items=failed_items,
            message=message,
        )
        return

    # 至少应用成功一个素材：任务成功；部分失败/跳过只体现在计数与 failed 明细
    batch.status = "success"
    batch.error = None
    batch.finished_at = utcnow()
    batch.applied_count = applied_total
    batch.failed_count = failed_total
    batch.skipped_count = skipped_total
    task = await _refresh_task(db, task)
    task.done = total_requested
    task.progress = 100
    task.updated_at = utcnow()
    task.result = _build_apply_result(
        batch=batch,
        batch_id=batch_id,
        total_requested=total_requested,
        applied_count=applied_total,
        failed_count=failed_total,
        skipped_count=skipped_total,
        failed=failed_items,
    )
    await db.commit()
    await _broadcast_task_event(task, "progress")
    logger.info(
        f"应用分析结果任务完成: #{task.id} 批次 #{batch_id}，"
        f"应用 {applied_total} 个素材，失败 {failed_total}，跳过 {skipped_total}"
    )


# ============ 回滚模式 ============


async def _commit_rollback_progress(
    db: AsyncSession,
    task: TaskQueue,
    batch: AnalysisApplyBatch,
    *,
    total_requested: int,
    processed: int,
    restored_count: int,
    failed_count: int,
    skipped_count: int,
    failed_items: list[dict[str, Any]],
) -> None:
    """落库回滚进度：任务 done/progress/result 并广播；不改批次的应用计数。"""
    task = await _refresh_task(db, task)
    task.done = min(processed, total_requested)
    task.progress = round(task.done / total_requested * 100) if total_requested else 100
    task.updated_at = utcnow()
    task.result = _build_rollback_result(
        batch=batch,
        batch_id=batch.id,
        total_requested=total_requested,
        restored_count=restored_count,
        failed_count=failed_count,
        skipped_count=skipped_count,
        failed=failed_items,
    )
    await db.commit()
    await _broadcast_task_event(task, "progress")


async def _finish_rollback_cancelled(
    db: AsyncSession,
    task: TaskQueue,
    batch: AnalysisApplyBatch,
    *,
    total_requested: int,
    processed: int,
    restored_count: int,
    failed_count: int,
    skipped_count: int,
    failed_items: list[dict[str, Any]],
) -> None:
    """回滚取消收尾：不写 rolled_back_at / finished_at、不改批次状态（允许重试回滚）。"""
    batch = await _require_batch(db, _pk(batch))
    batch.error = "用户手动取消"
    # 取消/删除的回滚任务不再绑定到批次：latest_apply.rollback_task_status 归 null，
    # 快照与 rolled_back_at 保留，用户可重新发起回滚。
    batch.rollback_task_id = None
    task = await _refresh_task(db, task)
    task.done = min(processed, total_requested)
    task.progress = round(task.done / total_requested * 100) if total_requested else 0
    task.updated_at = utcnow()
    task.result = _build_rollback_result(
        batch=batch,
        batch_id=batch.id,
        total_requested=total_requested,
        restored_count=restored_count,
        failed_count=failed_count,
        skipped_count=skipped_count,
        failed=failed_items,
    )
    await db.commit()
    await _broadcast_task_event(task, "progress")
    logger.info(
        f"回滚分析结果任务被取消: #{task.id} 批次 #{batch.id}，"
        f"已恢复 {restored_count} 个素材（rolled_back_at 保持为空，可重试）"
    )


async def _fail_rollback(
    db: AsyncSession,
    task: TaskQueue,
    batch: AnalysisApplyBatch,
    *,
    total_requested: int,
    restored_count: int,
    failed_count: int,
    skipped_count: int,
    failed_items: list[dict[str, Any]],
    message: str,
) -> None:
    """回滚失败收尾：不改批次 status / rolled_back_at / finished_at，允许重试。"""
    batch = await _require_batch(db, _pk(batch))
    if batch.status != "rolled_back":
        batch.error = message
    processed = restored_count + failed_count + skipped_count
    task = await _refresh_task(db, task)
    task.done = min(processed, total_requested)
    task.progress = round(task.done / total_requested * 100) if total_requested else 0
    task.updated_at = utcnow()
    task.result = _build_rollback_result(
        batch=batch,
        batch_id=batch.id,
        total_requested=total_requested,
        restored_count=restored_count,
        failed_count=failed_count,
        skipped_count=skipped_count,
        failed=failed_items,
    )
    await db.commit()
    raise PermanentTaskError(message)


async def _run_rollback(
    db: AsyncSession, task: TaskQueue, batch: AnalysisApplyBatch
) -> None:
    """执行回滚模式：按批次快照逐条恢复 AI 标签与主色调。"""
    batch_id = batch.id
    if batch.rolled_back_at is not None:
        # 重复回滚：永久失败但不改动已回滚批次的状态/时间
        entries = _read_snapshot(batch)
        task = await _refresh_task(db, task)
        task.result = _build_rollback_result(
            batch=batch,
            batch_id=batch_id,
            total_requested=len(entries),
            restored_count=0,
            failed_count=0,
            skipped_count=0,
            failed=[],
        )
        task.updated_at = utcnow()
        await db.commit()
        raise PermanentTaskError("该批次已回滚，不能重复回滚")

    try:
        entries = _require_snapshot(batch)
    except PermanentTaskError as exc:
        await _fail_rollback(
            db,
            task,
            batch,
            total_requested=0,
            restored_count=0,
            failed_count=0,
            skipped_count=0,
            failed_items=[],
            message=str(exc),
        )
        return

    if not entries:
        await _fail_rollback(
            db,
            task,
            batch,
            total_requested=0,
            restored_count=0,
            failed_count=0,
            skipped_count=0,
            failed_items=[],
            message="批次缺少可回滚的快照（快照为空）",
        )
        return

    total_requested = len(entries)
    if await is_cancelled(db, task):
        await _finish_rollback_cancelled(
            db,
            task,
            batch,
            total_requested=total_requested,
            processed=0,
            restored_count=0,
            failed_count=0,
            skipped_count=0,
            failed_items=[],
        )
        return

    # 进入运行态：仅更新回滚任务绑定与任务进度；批次 status 保持 apply 的结果，
    # 回滚状态由 rollback_task_id 对应任务状态表达（失败/取消可重试）。
    batch.rollback_task_id = task.id
    batch.error = None
    task = await _refresh_task(db, task)
    task.total = total_requested
    task.done = 0
    task.progress = 0
    task.error = None
    task.updated_at = utcnow()
    task.result = _build_rollback_result(
        batch=batch,
        batch_id=batch_id,
        total_requested=total_requested,
        restored_count=0,
        failed_count=0,
        skipped_count=0,
        failed=[],
    )
    await db.commit()
    await _broadcast_task_event(task, "progress")

    restored = 0
    failed = 0
    skipped = 0
    processed = 0
    failed_items: list[dict[str, Any]] = []

    for entry in entries:
        if await is_cancelled(db, task):
            await _finish_rollback_cancelled(
                db,
                task,
                batch,
                total_requested=total_requested,
                processed=processed,
                restored_count=restored,
                failed_count=failed,
                skipped_count=skipped,
                failed_items=failed_items,
            )
            return
        processed += 1

        raw_inspiration_id = entry.get("inspiration_id")
        raw_log_id = entry.get("log_id")
        inspiration_id = raw_inspiration_id if isinstance(raw_inspiration_id, str) else ""
        log_id = raw_log_id if isinstance(raw_log_id, (int, str)) else None

        if not inspiration_id:
            failed += 1
            failed_items.append(
                {
                    "log_id": log_id,
                    "inspiration_id": raw_inspiration_id,
                    "error": "快照条目缺少有效的素材 ID",
                }
            )
            await _commit_rollback_progress(
                db,
                task,
                batch,
                total_requested=total_requested,
                processed=processed,
                restored_count=restored,
                failed_count=failed,
                skipped_count=skipped,
                failed_items=failed_items,
            )
            continue

        # 素材不存在/已移入垃圾桶：跳过（不调用 restore，避免把失败误计为错误）
        insp_row = (
            await db.execute(
                select(Inspiration.id, Inspiration.deleted_at).where(
                    Inspiration.id == inspiration_id
                )
            )
        ).first()
        if insp_row is None or insp_row.deleted_at is not None:
            skipped += 1
            await _commit_rollback_progress(
                db,
                task,
                batch,
                total_requested=total_requested,
                processed=processed,
                restored_count=restored,
                failed_count=failed,
                skipped_count=skipped,
                failed_items=failed_items,
            )
            continue

        try:
            ok, missing_tags = await restore_previous_ai_state(
                db, inspiration_id, entry
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 —— 单条失败记录并继续
            await _safe_rollback(db)
            batch = await _require_batch(db, batch_id)
            failed += 1
            failed_items.append(
                {
                    "log_id": log_id,
                    "inspiration_id": inspiration_id,
                    "error": _short_error(exc),
                }
            )
            await _commit_rollback_progress(
                db,
                task,
                batch,
                total_requested=total_requested,
                processed=processed,
                restored_count=restored,
                failed_count=failed,
                skipped_count=skipped,
                failed_items=failed_items,
            )
            continue

        # restore 内部 commit/rollback 过同一会话：先重载批次再继续
        batch = await _require_batch(db, batch_id)
        if not ok:
            # 校验与恢复之间素材被删除/移入垃圾桶：按跳过处理
            skipped += 1
        else:
            restored += 1
            if missing_tags:
                logger.warning(
                    f"回滚批次 #{batch_id} 素材 {inspiration_id} 有 {missing_tags} 个"
                    "快照标签已不存在，已跳过这些标签"
                )
        await _commit_rollback_progress(
            db,
            task,
            batch,
            total_requested=total_requested,
            processed=processed,
            restored_count=restored,
            failed_count=failed,
            skipped_count=skipped,
            failed_items=failed_items,
        )

    # 最后一条处理完后被取消：按取消收尾（不写 rolled_back_at）
    if await is_cancelled(db, task):
        await _finish_rollback_cancelled(
            db,
            task,
            batch,
            total_requested=total_requested,
            processed=processed,
            restored_count=restored,
            failed_count=failed,
            skipped_count=skipped,
            failed_items=failed_items,
        )
        return

    batch = await _require_batch(db, batch_id)
    if failed > 0:
        sample = failed_items[0]["error"] if failed_items else ""
        message = f"回滚分析结果失败：{failed} 个素材恢复失败"
        if skipped > 0:
            message += f"，{skipped} 个跳过"
        if sample:
            message += f"：{sample}"
        await _fail_rollback(
            db,
            task,
            batch,
            total_requested=total_requested,
            restored_count=restored,
            failed_count=failed,
            skipped_count=skipped,
            failed_items=failed_items,
            message=message,
        )
        return

    # 全部可恢复条目已恢复（删除/垃圾桶素材按 skipped 跳过）：只写 rolled_back_at 与
    # status；finished_at 是「应用任务结束时间」，回滚不得覆盖它（保留应用完成时间）。
    now = utcnow()
    batch.status = "rolled_back"
    batch.rolled_back_at = now
    batch.error = None
    task = await _refresh_task(db, task)
    task.done = total_requested
    task.progress = 100
    task.updated_at = now
    task.result = _build_rollback_result(
        batch=batch,
        batch_id=batch_id,
        total_requested=total_requested,
        restored_count=restored,
        failed_count=0,
        skipped_count=skipped,
        failed=[],
    )
    await db.commit()
    await _broadcast_task_event(task, "progress")
    logger.info(
        f"回滚分析结果任务完成: #{task.id} 批次 #{batch_id}，"
        f"恢复 {restored} 个素材，跳过 {skipped} 个"
    )


# ============ 任务入口 ============


async def execute_apply_analysis(db: AsyncSession, task: TaskQueue) -> None:
    """执行 apply_analysis 任务（由 worker 调用；apply/rollback 由 payload.mode 区分）。

    异常语义：
    - 批次不存在 / 快照缺失或损坏 / 全部失败 / 重复回滚：抛 ``PermanentTaskError``
      （``max_retries=0``，worker 直接标记 failed，不自动重试）；
    - 单个素材失败不中断任务：记入 failed 明细，继续处理后续条目；
    - 取消：执行器检测到任务被外部置为 cancelled 后收尾返回，由 worker 广播 cancelled。
    """
    payload = task.result or {}
    mode = str(payload.get("mode") or APPLY_MODE_APPLY)
    raw_batch_id = payload.get("batch_id")
    if raw_batch_id is None:
        raise PermanentTaskError("apply_analysis 任务缺少有效的 batch_id")
    try:
        batch_id = int(raw_batch_id)
    except (TypeError, ValueError):
        raise PermanentTaskError("apply_analysis 任务缺少有效的 batch_id") from None

    batch = await db.get(AnalysisApplyBatch, batch_id)
    if batch is None:
        message = f"应用批次 #{batch_id} 不存在"
        if mode == APPLY_MODE_ROLLBACK:
            task.result = _build_rollback_result(
                batch=None,
                batch_id=batch_id,
                total_requested=0,
                restored_count=0,
                failed_count=0,
                skipped_count=0,
                failed=[],
            )
        else:
            task.result = _build_apply_result(
                batch=None,
                batch_id=batch_id,
                total_requested=0,
                applied_count=0,
                failed_count=0,
                skipped_count=0,
                failed=[],
            )
        task.updated_at = utcnow()
        await db.commit()
        raise PermanentTaskError(message)

    if mode == APPLY_MODE_ROLLBACK:
        await _run_rollback(db, task, batch)
        return
    if mode == APPLY_MODE_APPLY:
        await _run_apply(db, task, batch, payload.get("log_ids") or [])
        return
    raise PermanentTaskError(f"不支持的 apply_analysis 模式: {mode}")
