"""Worker 任务认领原子操作。

从 ``app/worker.py`` 抽出；会话工厂由调用方注入，保留 worker 层测试可替换性。
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import and_, case, or_, select, update
from sqlalchemy.exc import OperationalError

from app.models.task import TaskQueue
from app.services.task_runner import GPU_EXCLUSIVE_TASK_TYPES
from app.utils.time import utcnow

_STALE_HEARTBEAT_THRESHOLD = 90.0


async def claim_next_task(
    worker_id: str,
    *,
    session_factory=None,
) -> int | None:
    """原子认领下一个待处理任务，返回任务 ID；无任务可认领时返回 None。

    认领规则：
    - 仅认领 status = pending 的任务
    - 若设置了 next_retry_at（重试退避），需等到该时间之后
    - 按 priority DESC, id ASC 排序：高优先级任务先执行，同优先级保持 FIFO
    - **重负载互斥**（GPU_EXCLUSIVE_TASK_TYPES）：组内已有任务在 running，或
      有 paused/cancelled 且仍被认领（claimed_by 非空、心跳未过期，说明旧执行
      协程还在当前 chunk 里跑推理）的任务时，不认领组内任务（改去认领不吃 GPU
      的任务，或本轮什么都不认领），避免两个重负载任务同时抢 GPU / 整批打满 CPU
    - 通过「先查询 + 条件更新」保证多 worker 实例下不会重复执行同一任务
    - 认领时记录 worker_id 与心跳时间，供心跳租约判定（替代无条件重置）
    - 多 worker 竞争写锁时 SQLite 可能报 database is locked，静默跳过本轮（下一轮再试）
    """
    now = utcnow()
    # paused/cancelled 的旧协程仍在跑时靠心跳证明存活；超过阈值视为执行者已死，
    # 由 _reset_stale_tasks 清认领信息后释放互斥（与 running 的租约口径一致）。
    stale_before = now - timedelta(seconds=_STALE_HEARTBEAT_THRESHOLD)
    if session_factory is None:
        from app.database import async_session as session_factory
    async with session_factory() as db:
        # 互斥组是否有任务正在占用 GPU（同一条件既用于选任务，也用于原子认领）：
        # - running：正常执行中的重负载任务必占互斥；
        # - paused/cancelled + claimed_by 非空 + 心跳未过期：暂停/取消接口只改状态，
        #   旧执行协程可能仍卡在 asyncio.to_thread 的 Ollama 推理里（Python 线程
        #   无法被 task.cancel() 中断），此时也必须占互斥，否则新 GPU 任务会被
        #   认领、两块推理同时抢显存。
        exclusive_running = (
            select(TaskQueue.id)
            .where(
                TaskQueue.type.in_(GPU_EXCLUSIVE_TASK_TYPES),
                or_(
                    TaskQueue.status == "running",
                    and_(
                        TaskQueue.status.in_(("paused", "cancelled")),
                        TaskQueue.claimed_by.is_not(None),
                        TaskQueue.heartbeat_at.is_not(None),
                        TaskQueue.heartbeat_at >= stale_before,
                    ),
                ),
            )
            .exists()
        )
        claimable = or_(
            TaskQueue.type.not_in(GPU_EXCLUSIVE_TASK_TYPES),
            ~exclusive_running,
        )
        result = await db.execute(
            select(TaskQueue.id, claimable.label("claimable"))
            .where(
                TaskQueue.status == "pending",
                or_(
                    TaskQueue.next_retry_at.is_(None),
                    TaskQueue.next_retry_at <= now,
                ),
            )
            # 可认领的排前面：互斥组忙时把不吃 GPU 的任务挑出来执行，不让它们
            # 陪着一起等；同为可认领/不可认领时仍按 priority DESC, id ASC
            .order_by(
                case((claimable, 1), else_=0).desc(),
                TaskQueue.priority.desc(),
                TaskQueue.id.asc(),
            )
            .limit(1)
        )
        row = result.first()
        # 兼容只返回 id 的旧测试替身；真实查询返回 (id, claimable)
        claimable_ok = bool(row[1]) if row and len(row) > 1 else bool(row)
        if not row or not claimable_ok:
            # 队首任务被互斥组挡住时直接返回，避免带条件的 UPDATE
            # 白白获取 SQLite 写锁；下一轮再看互斥组是否释放。
            return None

        task_id = row[0]
        # 原子认领：仅当仍为 pending **且互斥条件仍成立**时才置为 running。
        # 后一个条件防的是「查询到这里之间，另一个进程抢走了互斥组名额」。
        try:
            result = await db.execute(
                update(TaskQueue)
                .where(
                    TaskQueue.id == task_id,
                    TaskQueue.status == "pending",
                    claimable,
                )
                .values(
                    status="running",
                    claimed_by=worker_id,
                    heartbeat_at=now,
                    updated_at=now,
                )
            )
            await db.commit()
        except OperationalError as e:
            # SQLite 写锁：多 worker/API 同时写入导致认领失败，属正常竞争。
            # 静默跳过本轮认领（不记 error 噪音），下一轮轮询再试。
            if "database is locked" in str(e).lower():
                return None
            raise
        if result.rowcount == 0:
            return None
        return task_id
