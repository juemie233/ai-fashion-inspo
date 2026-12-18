"""服饰鞋履单品提取与独立素材库接口（2026-12-18）。

口径见 ``docs/features/服饰鞋履单品提取.md``：
- 仅博主穿搭素材（图片）可发起提取；
- 提取为异步任务（``garment_extract``，GPU 独占），先出候选，用户确认后入库；
- 独立素材库 ``garment_items`` 与素材库 ``inspirations`` 分开。

注意：本 router 不 import SQLAlchemy / ``AsyncSession`` / ``app.models``
（架构棘轮 ``test_router_db_coupling_ratchet`` 基线 23 不可涨），DB 逻辑全部在
``app.services.garment_service``；``db`` 参数以 ``Any`` 标注（注入的会话对象）。
"""

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from app.database import get_db
from app.schemas.garment import (
    GarmentConfirmRequest,
    GarmentConfirmResponse,
    GarmentExtractRequest,
    GarmentExtractResponse,
    GarmentItemOut,
    GarmentItemUpdateRequest,
    GarmentJobOut,
    GarmentListOut,
)
from app.services import garment_service, generation_service

router = APIRouter(prefix="/api/garments", tags=["garments"])


def _http_error(exc: garment_service.GarmentError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


@router.post("/extract", response_model=GarmentExtractResponse)
async def create_extract_job(
    body: GarmentExtractRequest, db: Any = Depends(get_db)
) -> GarmentExtractResponse:
    """为某张博主素材创建服饰单品提取任务（异步）。"""
    try:
        result = await garment_service.create_extraction_job(db, body.inspiration_id, body.items)
    except garment_service.GarmentError as exc:
        raise _http_error(exc) from None
    return GarmentExtractResponse(**result)


@router.get("/extraction-jobs/latest", response_model=GarmentJobOut)
async def get_latest_extract_job(
    inspiration_id: str = Query(..., min_length=1, max_length=36, description="素材 ID"),
    db: Any = Depends(get_db),
) -> GarmentJobOut:
    """恢复轮询：查询该素材进行中的提取任务（没有返回 404）。"""
    try:
        payload = await garment_service.get_latest_active_job_payload(db, inspiration_id)
    except garment_service.GarmentError as exc:
        raise _http_error(exc) from None
    return GarmentJobOut(**payload)


@router.get("/extraction-jobs/{job_id}", response_model=GarmentJobOut)
async def get_extract_job(job_id: int, db: Any = Depends(get_db)) -> GarmentJobOut:
    """查询提取任务状态与候选列表。"""
    try:
        payload = await garment_service.get_extraction_job_payload(db, job_id)
    except garment_service.GarmentError as exc:
        raise _http_error(exc) from None
    return GarmentJobOut(**payload)


@router.post("/extraction-jobs/{job_id}/confirm", response_model=GarmentConfirmResponse)
async def confirm_extract_job(
    job_id: int, body: GarmentConfirmRequest, db: Any = Depends(get_db)
) -> GarmentConfirmResponse:
    """把选中的候选单品确认入库（复制到独立素材库）。"""
    try:
        result = await garment_service.confirm_candidates(db, job_id, body.candidates)
    except garment_service.GarmentError as exc:
        raise _http_error(exc) from None
    return GarmentConfirmResponse(**result)


@router.delete("/extraction-jobs/{job_id}")
async def discard_extract_job(job_id: int, db: Any = Depends(get_db)) -> dict:
    """丢弃提取任务（删除候选目录与任务记录，已入库单品不受影响）。"""
    try:
        return await garment_service.discard_job(db, job_id)
    except garment_service.GarmentError as exc:
        raise _http_error(exc) from None


@router.get("/extraction-jobs/{job_id}/candidates/{filename}")
async def get_extract_candidate(
    job_id: int,
    filename: str,
    w: int = Query(0, ge=0, le=1024, description="缩略图宽度；0 = 原图"),
    db: Any = Depends(get_db),  # noqa: ARG001 —— 保持依赖签名一致，路径校验在 service
) -> FileResponse:
    """读取候选单品图（``w>0`` 返回 JPEG 缩略图）。"""
    try:
        path = garment_service.candidate_file_path(job_id, filename)
    except garment_service.GarmentError as exc:
        raise _http_error(exc) from None
    if w <= 0:
        return FileResponse(path, media_type="image/png")
    thumb = await asyncio.to_thread(generation_service.ensure_thumbnail, path, w)
    if thumb is None:
        return FileResponse(path, media_type="image/png")
    return FileResponse(thumb, media_type="image/jpeg")


@router.get("", response_model=GarmentListOut)
async def list_garments(
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
    category: str | None = Query(None, description="按类目筛选"),
    blogger_id: int | None = Query(None, description="按来源博主筛选"),
    source_inspiration_id: str | None = Query(None, description="按来源素材筛选"),
    q: str | None = Query(None, description="按名称关键词搜索"),
    db: Any = Depends(get_db),
) -> GarmentListOut:
    """分页列出独立单品素材库。"""
    try:
        payload = await garment_service.list_garments(
            db,
            page=page,
            size=size,
            category=category,
            blogger_id=blogger_id,
            source_inspiration_id=source_inspiration_id,
            q=q,
        )
    except garment_service.GarmentError as exc:
        raise _http_error(exc) from None
    return GarmentListOut(**payload)


@router.get("/{garment_id}", response_model=GarmentItemOut)
async def get_garment(garment_id: int, db: Any = Depends(get_db)) -> GarmentItemOut:
    """单个单品素材详情。"""
    try:
        payload = await garment_service.get_garment_payload(db, garment_id)
    except garment_service.GarmentError as exc:
        raise _http_error(exc) from None
    return GarmentItemOut(**payload)


@router.patch("/{garment_id}", response_model=GarmentItemOut)
async def update_garment(
    garment_id: int, body: GarmentItemUpdateRequest, db: Any = Depends(get_db)
) -> GarmentItemOut:
    """修改单品的名称/类目/颜色。"""
    try:
        payload = await garment_service.update_garment(db, garment_id, body.provided_updates())
    except garment_service.GarmentError as exc:
        raise _http_error(exc) from None
    return GarmentItemOut(**payload)


@router.delete("/{garment_id}")
async def delete_garment(garment_id: int, db: Any = Depends(get_db)) -> dict:
    """删除单品素材（物理删除记录与文件）。"""
    try:
        return await garment_service.delete_garment(db, garment_id)
    except garment_service.GarmentError as exc:
        raise _http_error(exc) from None
