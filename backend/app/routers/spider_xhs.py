"""Spider_XHS 外部采集桥接路由（方案 A）。

接口：
- ``GET /api/spider-xhs/status``：检查外部仓库/独立 Python/桥接脚本是否就绪；
- ``POST /api/spider-xhs/fetch``：创建 ``spider_xhs_fetch`` 异步任务。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.database import async_session
from app.schemas.spider_xhs import SpiderXhsFetchRequest
from app.services.spider_xhs import bridge
from app.services.task_runners.spider_xhs_fetch import (
    SpiderXhsTaskConflict,
    create_spider_xhs_fetch_task,
)

router = APIRouter(prefix="/api/spider-xhs", tags=["spider-xhs"])


@router.get("/status")
async def spider_xhs_status() -> dict:
    """返回 Spider_XHS 外部环境就绪状态与不可用原因。"""
    return bridge.spider_xhs_status()


@router.post("/fetch")
async def create_spider_xhs_fetch(
    payload: SpiderXhsFetchRequest,
) -> dict:
    """创建 Spider_XHS 采集任务（异步入队，由 worker 执行）。

    载荷按 mode 区分：search 用 query，其余模式用 url；任务结果与错误可在
    ``GET /api/tasks/{task_id}`` 查看。
    """
    # 路由层不直接耦合 SQLAlchemy 类型（架构棘轮）；会话由服务内部创建
    try:
        async with async_session() as db:
            task = await create_spider_xhs_fetch_task(db, payload.model_dump())
    except SpiderXhsTaskConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "task_id": task.id,
        "status": task.status,
        "message": f"已创建 Spider_XHS 采集任务 #{task.id}（{payload.mode}）",
    }
