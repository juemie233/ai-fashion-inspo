"""任务队列路由：查询任务状态、任务列表、取消任务与删除任务。

路由层只做参数校验与依赖注入；业务逻辑在 services/task_center_service.py。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BeforeValidator
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.task import TaskStatus
from app.schemas.task import (
    TaskCancelOut,
    TaskListOut,
    TaskOut,
    TaskResultOut,
    TaskRunOut,
    TaskTypesOut,
    UnifiedTaskListOut,
)
from app.services.task_center_service import (
    _CANCELABLE_RUNNING_TYPES as _CANCELABLE_RUNNING_TYPES,
    _LIGHT_COLUMNS as _LIGHT_COLUMNS,
    _PAUSABLE_RUNNING_TYPES as _PAUSABLE_RUNNING_TYPES,
    _parse_result_preview as _parse_result_preview,
    cancel_task as cancel_task_service,
    delete_task as delete_task_service,
    get_task as get_task_service,
    get_task_result as get_task_result_service,
    get_task_types as get_task_types_service,
    list_task_runs as list_task_runs_service,
    list_tasks as list_tasks_service,
    list_unified_tasks as list_unified_tasks_service,
    pause_task as pause_task_service,
    resume_task as resume_task_service,
)

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


def _empty_query_to_none(value: Any) -> Any:
    """空字符串查询参数视为未传：``?status=`` 等价于不筛选（前端拼接空参数不报 422）。"""
    if value is None or value == "":
        return None
    return value


# status 查询参数：空串→None；其余交给 TaskStatus 枚举校验（非法值仍 422）。
TaskStatusQuery = Annotated[TaskStatus | None, BeforeValidator(_empty_query_to_none)]


@router.get("", response_model=TaskListOut)
async def list_tasks(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    status: TaskStatusQuery = None,
    type: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """分页查询任务列表，可按状态 / 类型筛选。"""
    return await list_tasks_service(page, size, status, type, db)


@router.get("/unified", response_model=UnifiedTaskListOut)
async def list_unified_tasks(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    status: TaskStatusQuery = None,
    type: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """任务中心统一列表：服务端聚合任务队列与采集任务。"""
    return await list_unified_tasks_service(page, size, status, type, db)


@router.get("/types", response_model=TaskTypesOut)
async def get_task_types() -> dict:
    """返回任务类型与可暂停/可取消/GPU 互斥契约。"""
    return await get_task_types_service()


@router.get("/{task_id}/result", response_model=TaskResultOut)
async def get_task_result(
    task_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """返回任务完整 result。"""
    return await get_task_result_service(task_id, db)


@router.get("/{task_id}", response_model=TaskOut)
async def get_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
) -> TaskOut:
    """查询单个任务状态。"""
    return await get_task_service(task_id, db)


@router.get("/{task_id}/runs", response_model=list[TaskRunOut])
async def list_task_runs(
    task_id: int,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    """查询任务的运行台账。"""
    return await list_task_runs_service(task_id, limit, db)


@router.post("/{task_id}/cancel", response_model=TaskCancelOut)
async def cancel_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """取消任务。"""
    return await cancel_task_service(task_id, db)


@router.post("/{task_id}/pause", response_model=TaskCancelOut)
async def pause_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """暂停任务。"""
    return await pause_task_service(task_id, db)


@router.post("/{task_id}/resume", response_model=TaskCancelOut)
async def resume_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """恢复任务。"""
    return await resume_task_service(task_id, db)


@router.delete("/{task_id}", response_model=TaskCancelOut)
async def delete_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """删除任务记录。"""
    return await delete_task_service(task_id, db)
