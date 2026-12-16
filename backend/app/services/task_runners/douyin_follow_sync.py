"""抖音「我的关注」同步任务（task type: ``douyin_follow_sync``）。"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.task import TaskQueue
from app.services.person.douyin_follow import sync_douyin_follows
from app.services.task_runners.common import PermanentTaskError


async def create_douyin_follow_sync_task(db: AsyncSession) -> TaskQueue:
    """创建关注同步任务（由 worker 执行）。"""
    task = TaskQueue(
        type="douyin_follow_sync",
        status="pending",
        progress=0,
        total=0,
        done=0,
        result={},
        max_retries=1,
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    return task


async def execute_douyin_follow_sync(db: AsyncSession, task: TaskQueue) -> None:
    """拉取我的抖音关注列表并更新 bloggers 状态。"""
    try:
        stats = await sync_douyin_follows(db)
    except Exception as exc:  # noqa: BLE001 —— Cookie/接口错误给用户可读原因
        if "未配置" in str(exc) or "Cookie" in str(exc) or "关注列表" in str(exc):
            raise PermanentTaskError(str(exc)) from exc
        raise
    task.total = int(stats.get("following_total") or 0)
    task.done = task.total
    task.progress = 100
    task.result = {**(task.result or {}), **stats}
    await db.commit()
