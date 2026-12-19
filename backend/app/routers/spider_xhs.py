"""Spider_XHS 外部采集桥接路由（方案 A）。

接口：
- ``GET /api/spider-xhs/status``：检查外部仓库/独立 Python/桥接脚本是否就绪；
- ``POST /api/spider-xhs/fetch``：创建 ``spider_xhs_fetch`` 异步任务。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.database import async_session
from app.schemas.spider_xhs import SpiderXhsFetchRequest, SpiderXhsTaskActionRequest
from app.services.spider_xhs import bridge
from app.services.spider_xhs.task_results import (
    get_spider_xhs_task_results as get_spider_xhs_task_results_service,
)
from app.services.spider_xhs.task_results import (
    submit_spider_xhs_analysis as submit_spider_xhs_analysis_service,
)
from app.services.spider_xhs.task_results import (
    submit_spider_xhs_quality_check as submit_spider_xhs_quality_check_service,
)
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


@router.get("/tasks/{task_id}/results")
async def spider_xhs_task_results(
    task_id: int,
    page: int = Query(1, ge=1),
    size: int = Query(60, ge=1, le=200),
    state: str = Query("all", description="筛选：all/pending/approved/rejected/trash/gone"),
    author: str = Query("", description="只保留该作者（source_author 精确匹配）"),
) -> dict:
    """浏览某次 Spider_XHS 采集任务导入的素材与质量审核状态。"""
    async with async_session() as db:
        return await get_spider_xhs_task_results_service(
            db, task_id, page=page, size=size, state=state, author=author
        )


@router.post("/tasks/{task_id}/quality-check")
async def spider_xhs_task_quality_check(
    task_id: int,
    payload: SpiderXhsTaskActionRequest | None = None,
) -> dict:
    """为本次采集任务中仍未通过质量审核的素材创建质量审核任务。"""
    async with async_session() as db:
        return await submit_spider_xhs_quality_check_service(db, task_id, payload.ids if payload else None)


@router.post("/tasks/{task_id}/analyze")
async def spider_xhs_task_analyze(
    task_id: int,
    payload: SpiderXhsTaskActionRequest | None = None,
) -> dict:
    """只把本批已通过质量审查的素材提交 AI 标签分析。"""
    async with async_session() as db:
        return await submit_spider_xhs_analysis_service(db, task_id, payload.ids if payload else None)
