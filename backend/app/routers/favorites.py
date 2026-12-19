"""收藏中心数据接口：仅保留参数校验与 service 调用。"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.services.favorites_service import (
    CLEANUP_GROUP_LIMIT,
    CLEANUP_ITEM_LIMIT,
    FAVORITE_VIEWS,
    RECENT_WINDOW_DAYS,
    STALE_WINDOW_DAYS,
    _count_favorites,
    _favorite_conditions,
    _load_out_items,
    _manual_membership_subquery,
    _safe_storage_path,
    _storage_file_exists,
    _view_extra_conditions,
    get_favorites_cleanup,
    get_favorites_history,
    get_favorites_overview,
    get_favorites_view_items,
    get_favorites_views,
)

logger = logging.getLogger(__name__)

__all__ = [
    "CLEANUP_GROUP_LIMIT",
    "CLEANUP_ITEM_LIMIT",
    "FAVORITE_VIEWS",
    "RECENT_WINDOW_DAYS",
    "STALE_WINDOW_DAYS",
    "_count_favorites",
    "_favorite_conditions",
    "_load_out_items",
    "_manual_membership_subquery",
    "_safe_storage_path",
    "_storage_file_exists",
    "_view_extra_conditions",
]

router = APIRouter(prefix="/api/favorites", tags=["favorites"])


@router.get("/views")
async def favorites_views(db: AsyncSession = Depends(get_db)) -> dict:
    """收藏智能视图列表（四个固定视图 + 实时计数）。"""
    return await get_favorites_views(db)


@router.get("/views/{key}")
async def favorites_view_items(
    key: str,
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """分页获取某个收藏智能视图的素材。"""
    return await get_favorites_view_items(key, page, size, db)


@router.get("/cleanup")
async def favorites_cleanup(db: AsyncSession = Depends(get_db)) -> dict:
    """收藏整理工作台数据。"""
    return await get_favorites_cleanup(db)


@router.get("/overview")
async def favorites_overview(
    recent_limit: int = Query(12, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """收藏中心概览。"""
    return await get_favorites_overview(recent_limit, db)


@router.get("/history")
async def favorites_history(
    limit: int = Query(30, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """最近收藏/取消事件流水。"""
    return await get_favorites_history(limit, db)
