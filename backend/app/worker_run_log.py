"""Worker 任务运行台账写入（独立会话 + SQLite 锁重试）。

从 ``app/worker.py`` 抽出；调用方传入会话工厂、GPU 探测与 run_log id 缓存，
以保持 worker 层的测试可替换性和单进程内台账关联。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.logging_config import run_id_var
from app.models.task import TaskQueue
from app.models.task_run_log import TaskRunLog
from app.utils.time import utcnow

logger = logging.getLogger(__name__)


async def commit_with_retry(
    db: AsyncSession,
    *,
    attempts: int = 3,
    base_delay: float = 0.1,
) -> None:
    """提交终态/台账，遇到 SQLite database is locked 短暂退避重试。"""
    last_exc: OperationalError | None = None
    for attempt in range(attempts):
        try:
            await db.commit()
            return
        except OperationalError as exc:
            if "database is locked" not in str(exc).lower() or attempt == attempts - 1:
                raise
            last_exc = exc
            await asyncio.sleep(base_delay * (2**attempt))
    if last_exc is not None:  # pragma: no cover - 循环逻辑保证到达时已抛出
        raise last_exc


async def start_run_log(
    db: AsyncSession | None,
    task: TaskQueue,
    *,
    session_factory: Callable[[], object],
    gpu_model: Callable[[], str | None],
    run_log_ids: dict[int, int],
    log: logging.Logger = logger,
) -> int | None:
    """任务开始：写一条运行台账（started_at + GPU + attempt）。"""
    try:
        async with session_factory() as log_db:
            row = TaskRunLog(
                task_id=task.id,
                task_type=task.type,
                attempt=int(task.retry_count or 0),
                started_at=utcnow(),
                item_count=0,
                total_count=int(task.total or 0),
                status="running",
                gpu_model=await asyncio.to_thread(gpu_model),
            )
            log_db.add(row)
            await commit_with_retry(log_db)
            await log_db.refresh(row)
            run_id_var.set(str(row.id))
            run_log_ids[task.id] = row.id
            log.info(
                "任务开始: #%s (%s) total=%s attempt=%s gpu=%s",
                task.id,
                task.type,
                task.total,
                task.retry_count,
                row.gpu_model or "unknown",
            )
            return row.id
    except Exception as exc:  # noqa: BLE001 —— 台账失败不能阻断任务执行
        log.warning("写任务运行台账失败（忽略）: %s", exc)
        return None


async def finish_run_log(
    db: AsyncSession | None,
    run_log_id: int | None,
    *,
    status: str,
    item_count: int,
    error: str | None = None,
    session_factory: Callable[[], object],
    log: logging.Logger = logger,
) -> bool:
    """任务结束：补 finished_at / 状态 / 实际张数；返回是否成功落库。"""
    if run_log_id is None:
        return False
    try:
        async with session_factory() as log_db:
            row = await log_db.get(TaskRunLog, run_log_id)
            if row is None:
                return True
            row.finished_at = utcnow()
            row.status = status
            row.item_count = int(item_count or 0)
            row.error = (error or "")[:2000] or None
            await commit_with_retry(log_db)
            seconds = (
                (row.finished_at - row.started_at).total_seconds()
                if row.started_at and row.finished_at
                else 0
            )
            log.info(
                "任务结束: #%s (%s) status=%s done=%s/%s elapsed=%.1fs gpu=%s",
                row.task_id,
                row.task_type,
                status,
                row.item_count,
                row.total_count,
                seconds,
                row.gpu_model or "unknown",
            )
            return True
    except Exception as exc:  # noqa: BLE001
        log.warning("写任务运行台账收尾失败（忽略）: %s", exc)
        return False
