"""组合分析应用/回滚任务的快照、任务重载与 result 构造辅助。

从 ``task_runners/apply_analysis.py`` 抽出，供应用/回滚执行器与测试共用。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inspiration import AnalysisApplyBatch
from app.models.task import TaskQueue
from app.services.task_runners.common import PermanentTaskError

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
