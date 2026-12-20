"""灵感素材 CRUD 的 REST API 路由。"""

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models.inspiration import FavoriteEvent, Inspiration
from app.schemas.inspiration import (
    AnalysisStatus,
    BatchAddTagsRequest,
    BatchFavoriteRequest,
    BatchTrashRequest,
    BatchUpdateRequest,
    CropRequest,
    InspirationDetailOut,
    InspirationListSort,
    InspirationListOut,
    InspirationOut,
    InspirationUpdate,
    InspirationTagOut,
    MediaType,
    MoveToTrashRequest,
    QualityStatus,
    TagCorrectionOut,
    TagCorrectionRequest,
    TagOut,
    TagStatus,
    analysis_status_from_logs,
    inspiration_to_out,
)
from app.schemas.person import (
    BatchPersonLinkRequest,
    BloggerBriefOut,
    ModelBriefOut,
    PersonLinkRequest,
)
from app.services import inspiration_service
from app.services import tag_correction_service
from app.utils.auth import require_api_key
from app.utils.time import format_utc
from app.services.person_service import blogger_service, model_service
from app.services.blogger_face import (
    delete_detection,
    detect_inspiration_faces,
    list_inspiration_detections,
    set_detection_person,
)

router = APIRouter(prefix="/api/inspirations", tags=["inspirations"])


# ── 辅助函数 ──


def _parse_csv_list(value: str | None) -> list[str] | None:
    """解析逗号分隔的字符串列表。"""
    if not value:
        return None
    return [item.strip() for item in value.split(",") if item.strip()]


# ── 平台 ID 查重（只读，供浏览器插件上传前去重）──
# 注意：静态路径必须声明在 GET /{inspiration_id} 动态路由之前，避免被吞掉


@router.get("/check-platform-id", status_code=status.HTTP_200_OK)
async def check_platform_id(
    platform_id: str = Query(..., min_length=1, max_length=128, description="平台素材/笔记 ID"),
    platform: str | None = Query(None, max_length=32, description="平台标识（预留参数）"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """查询平台 ID 是否已有未删除素材（浏览器插件上传前查重）。

    与入库查重 check_platform_id_duplicate 语义一致：仅统计未删除素材，
    垃圾桶素材释放平台 ID，允许「删除后重新采集」。
    platform 参数预留：source_platform_id 的部分唯一索引为全局唯一，
    当前查重不按平台细分。
    """
    result = await db.execute(
        select(Inspiration.id).where(
            Inspiration.source_platform_id == platform_id,
            Inspiration.deleted_at.is_(None),
        )
    )
    existing_id = result.scalars().first()
    return {"exists": existing_id is not None, "inspiration_id": existing_id}


# ── 人脸检测与博主匹配 ──


@router.post("/{inspiration_id}/face-detect")
async def face_detect_api(
    inspiration_id: str,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """检测素材中的人脸并与博主特征库匹配（重新检测覆盖旧结果）。"""
    return await detect_inspiration_faces(db, inspiration_id)


@router.get("/{inspiration_id}/face-detections")
async def face_detections_api(
    inspiration_id: str,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """素材人脸检测结果列表（含匹配博主）。"""
    items = await list_inspiration_detections(db, inspiration_id)
    return {"inspiration_id": inspiration_id, "face_count": len(items), "detections": items}


@router.put("/{inspiration_id}/face-detections/{detection_id}")
async def face_detection_update_api(
    inspiration_id: str,
    detection_id: int,
    body: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """手动指定/解除人脸检测的人物关联（兼容两种 body 格式）。

    - 旧格式：{"blogger_id": 5} 或 {"blogger_id": null}（仅博主）
    - 新格式：{"person_type": "blogger"|"model", "person_id": 5}；
      person_id 传 null 即解除
    """
    if "blogger_id" in body:
        blogger_id = body.get("blogger_id")
        if blogger_id is not None and not isinstance(blogger_id, int):
            raise HTTPException(status_code=422, detail="blogger_id 必须为整数或 null")
        return await set_detection_person(
            db,
            detection_id,
            "blogger" if blogger_id is not None else None,
            blogger_id,
            inspiration_id=inspiration_id,
        )
    person_type = body.get("person_type")
    person_id = body.get("person_id")
    if person_id is not None and not isinstance(person_id, int):
        raise HTTPException(status_code=422, detail="person_id 必须为整数或 null")
    return await set_detection_person(
        db, detection_id, person_type, person_id, inspiration_id=inspiration_id
    )


@router.delete("/{inspiration_id}/face-detections/{detection_id}")
async def face_detection_delete_api(
    inspiration_id: str,
    detection_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """删除单条人脸检测记录。"""
    await delete_detection(db, detection_id, inspiration_id=inspiration_id)
    return {"deleted": True, "detection_id": detection_id}


@router.post("", response_model=InspirationOut, status_code=status.HTTP_201_CREATED)
async def create_inspiration(
    file: UploadFile = File(...),
    source_type: str = Form(default="manual_upload"),
    source_url: str | None = Form(default=None),
    source_author: str | None = Form(default=None),
    source_platform_id: str | None = Form(default=None),
    scraper_task_id: int | None = Form(default=None),
    db: AsyncSession = Depends(get_db),
) -> InspirationOut:
    """上传图片并创建灵感素材。AI 分析在后台异步执行。

    scraper_task_id 用于浏览器插件采集：将素材关联到采集任务记录，
    便于在采集管理页按任务查看结果与统计。
    """
    # 校验文件类型
    allowed_types = ("image/jpeg", "image/png", "image/webp", "image/gif", "video/mp4")
    if file.content_type and file.content_type not in allowed_types:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件类型: {file.content_type}。允许: {allowed_types}",
        )

    inspiration = await inspiration_service.create_inspiration(
        db,
        file,
        source_type=source_type,
        source_url=source_url,
        source_author=source_author,
        source_platform_id=source_platform_id,
        scraper_task_id=scraper_task_id,
    )
    return inspiration_to_out(inspiration)


@router.post("/from-url", response_model=InspirationOut, status_code=status.HTTP_201_CREATED)
async def create_from_url(
    payload: dict,
    db: AsyncSession = Depends(get_db),
) -> InspirationOut:
    """从 URL 下载图片并创建素材。

    请求体: {"url": "...", "source_author": "...", "tags": ["..."]}

    浏览器插件采集链路也走本接口：服务端直接下载平台图片，
    规避浏览器扩展跨域下载图片的 CORS/授权限制。
    """
    url = (payload.get("url") or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="请提供图片 URL")

    # 可选字段统一做 null 防御：插件可能发送 JSON null（None），
    # 直接 .strip() 会抛 AttributeError 导致 500
    source_author = (payload.get("source_author") or "").strip() or None
    tag_names = payload.get("tags") or []
    # 通用「从 URL 导入」默认标记为 url_import；插件采集链路可显式传 browser_extension
    source_type = payload.get("source_type") or "url_import"
    if not isinstance(source_type, str) or len(source_type) > 32:
        raise HTTPException(status_code=400, detail="source_type 非法")

    # 插件采集链路可选字段：来源页面地址 / 平台笔记 ID / 关联采集任务
    source_url = (payload.get("source_url") or "").strip() or None
    source_platform_id = (payload.get("source_platform_id") or "").strip() or None
    scraper_task_id = payload.get("scraper_task_id")
    if scraper_task_id is not None:
        try:
            scraper_task_id = int(scraper_task_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="scraper_task_id 非法") from None

    inspiration = await inspiration_service.create_inspiration_from_url(
        db,
        url,
        source_author=source_author,
        tag_names=tag_names,
        source_type=source_type,
        source_url=source_url,
        source_platform_id=source_platform_id,
        scraper_task_id=scraper_task_id,
    )
    return inspiration_to_out(inspiration)


@router.get("", response_model=InspirationListOut)
async def list_inspirations(
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
    source_type: str | None = None,
    is_favorite: bool | None = None,
    media_type: MediaType | None = None,
    analysis_status: AnalysisStatus | None = None,
    tag_status: TagStatus | None = None,
    quality_status: QualityStatus | None = None,
    # 按结构化拒绝原因筛选（仅 quality_status=rejected 时有意义）
    quality_reason_code: str | None = None,
    is_ai_generated: bool | None = None,  # 标记了 AI 生成（含本地出图）
    ai_suspected: bool | None = None,     # 仅「疑似 AI」：不含本地出图的生成图
    include_tags: str | None = Query(None, description="逗号分隔的标签名（需同时包含）"),
    dominant_color: str | None = Query(None, description="主色调 hex 值（子串匹配）"),
    date_from: str | None = Query(None, description="上传日期下限，ISO 日期"),
    date_to: str | None = Query(None, description="上传日期上限，ISO 日期"),
    ids: str | None = Query(None, description="逗号分隔的素材 ID（精确定位，仅返回这些素材）"),
    generation_run_id: int | None = Query(
        None, description="只看某个出图批次入库的素材（生成历史「已入库」反查）"
    ),
    rating_min: int | None = Query(None, ge=1, le=5, description="评分下限（评分 >= 该值）"),
    unrated: bool = Query(False, description="仅未评分素材（rating 为空或 0）"),
    sort: InspirationListSort = "newest",
    random_seed: str | None = Query(
        None,
        min_length=1,
        max_length=64,
        description="随机排序种子：同一 seed 下分页顺序稳定（避免随机翻页重复/漏项）",
    ),
    db: AsyncSession = Depends(get_db),
) -> InspirationListOut:
    """分页获取灵感列表，支持多维筛选和排序。"""
    # 解析CSV格式参数
    include_list = _parse_csv_list(include_tags)
    id_list = _parse_csv_list(ids)

    # 调用服务层查询
    inspirations, total = await inspiration_service.list_inspirations(
        db,
        page=page,
        size=size,
        source_type=source_type,
        is_favorite=is_favorite,
        media_type=media_type,
        analysis_status=analysis_status,
        tag_status=tag_status,
        quality_status=quality_status,
        quality_reason_code=quality_reason_code,
        is_ai_generated=is_ai_generated,
        ai_suspected=ai_suspected,
        include_tags=include_list,
        dominant_color=dominant_color,
        date_from=date_from,
        date_to=date_to,
        ids=id_list,
        generation_run_id=generation_run_id,
        rating_min=rating_min,
        unrated=unrated,
        sort=sort,
        random_seed=random_seed,
    )
    return InspirationListOut(
        items=[inspiration_to_out(i) for i in inspirations],
        total=total,
        page=page,
        size=size,
    )


@router.get("/dominant-colors", status_code=status.HTTP_200_OK)
async def dominant_colors(
    limit: int = Query(30, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """返回库内实际出现的主色调（hex）及出现次数，供颜色筛选下拉展示。"""
    return await inspiration_service.list_dominant_colors(db, limit=limit)


@router.delete("/quality-rejected", status_code=status.HTTP_200_OK)
async def delete_rejected_inspirations(db: AsyncSession = Depends(get_db)) -> dict:
    """将全部质量审核被拒绝（rejected）的素材批量移入垃圾桶（软删除，可恢复）。

    文件移入 storage/trash/、向量保留（负样本学习依赖），清空垃圾桶时才真正释放空间。
    """
    return await inspiration_service.delete_rejected_inspirations(db)


# ── 垃圾桶（软删除）──
# 注意：GET /trash、DELETE /trash 必须声明在 /{inspiration_id} 之前，避免被动态路由吞掉


@router.get("/trash", response_model=InspirationListOut)
async def list_trash(
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
    reason: str | None = Query(None, description="按删除原因筛选（质量差/重复/不喜欢/隐私/其他）"),
    db: AsyncSession = Depends(get_db),
) -> InspirationListOut:
    """分页获取垃圾桶中的素材（软删除，可恢复）。"""
    items, total = await inspiration_service.list_trash(db, page=page, size=size, reason=reason)
    return InspirationListOut(
        items=[inspiration_to_out(i) for i in items],
        total=total,
        page=page,
        size=size,
        trash_retention_days=settings.trash_retention_days,
    )


@router.delete("/trash", status_code=status.HTTP_200_OK)
async def empty_trash(
    only_expired: bool = Query(False, description="为 true 时仅清理超过保留期的过期素材"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """彻底清空垃圾桶（物理删除文件与数据库记录）。"""
    return await inspiration_service.purge_trash(db, only_expired=only_expired)


@router.post("/{inspiration_id}/trash", response_model=InspirationOut)
async def move_to_trash(
    inspiration_id: str,
    payload: MoveToTrashRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> InspirationOut:
    """将素材移入垃圾桶（软删除），文件移入 storage/trash/，可恢复。

    source 标记移入来源：manual（手动移入，默认）/ auto（质量审核自动移动）。
    """
    inspiration = await inspiration_service.trash_inspiration(
        db,
        inspiration_id,
        payload.reason if payload else None,
        source=(payload.source if payload and payload.source else "manual"),
    )
    return inspiration_to_out(inspiration)


@router.post("/{inspiration_id}/restore", response_model=InspirationOut)
async def restore_inspiration(inspiration_id: str, db: AsyncSession = Depends(get_db)) -> InspirationOut:
    """从垃圾桶恢复素材（移回媒体目录，清除软删除标记）。"""
    inspiration = await inspiration_service.restore_inspiration(db, inspiration_id)
    return inspiration_to_out(inspiration)


@router.get("/{inspiration_id}/favorite-history")
async def favorite_history(
    inspiration_id: str,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取素材的收藏/取消收藏历史（按时间倒序，最多 limit 条）。

    只返回真实状态变化的事件流水（幂等的重复收藏/取消不产生事件）；
    素材不存在或从未收藏/取消过都返回空列表（不 404），前端统一按「无历史」展示。
    垃圾桶素材与收藏中心同口径：事件行仍在库里，但查询按未删除过滤（与
    ``FavoriteEvent`` 模型说明一致）。
    """
    inspiration = await db.get(Inspiration, inspiration_id)
    if inspiration is None or inspiration.deleted_at is not None:
        return {"items": [], "total": 0}
    rows = (
        await db.execute(
            select(FavoriteEvent)
            .where(FavoriteEvent.inspiration_id == inspiration_id)
            .order_by(FavoriteEvent.created_at.desc(), FavoriteEvent.id.desc())
            .limit(limit)
        )
    ).scalars().all()
    return {
        "items": [
            {
                "id": event.id,
                "inspiration_id": event.inspiration_id,
                "action": event.action,
                "source": event.source,
                "created_at": format_utc(event.created_at),
            }
            for event in rows
        ],
        "total": len(rows),
    }


@router.get("/{inspiration_id}", response_model=InspirationDetailOut)
async def get_inspiration(inspiration_id: str, db: AsyncSession = Depends(get_db)) -> InspirationDetailOut:
    """获取单个灵感详情（包含完整标签和分析日志）。"""
    inspiration = await inspiration_service.get_inspiration(db, inspiration_id)

    from app.schemas.inspiration import AnalysisLogOut

    detail = InspirationDetailOut(
        id=inspiration.id,
        source_type=inspiration.source_type,
        source_url=inspiration.source_url,
        source_author=inspiration.source_author,
        source_platform_id=inspiration.source_platform_id,
        file_path=inspiration.file_path,
        thumbnail_path=inspiration.thumbnail_path,
        media_type=inspiration.media_type,
        dominant_colors=inspiration.dominant_colors,
        is_favorite=inspiration.is_favorite,
        rating=inspiration.rating,
        quality_status=inspiration.quality_status,
        quality_reason=inspiration.quality_reason,
        is_ai_generated=inspiration.is_ai_generated,
        is_pornographic=inspiration.is_pornographic,
        deleted_at=inspiration.deleted_at,
        trash_reason=inspiration.trash_reason,
        trash_source=inspiration.trash_source,
        created_at=inspiration.created_at,
        updated_at=inspiration.updated_at,
        favorited_at=inspiration.favorited_at,
        tags=[
            InspirationTagOut(
                tag=TagOut.model_validate(t.tag),
                confidence=t.confidence,
                source=t.source,
            )
            for t in inspiration.tags
        ],
        bloggers=[
            BloggerBriefOut.model_validate(t.blogger) for t in inspiration.bloggers
        ],
        models=[ModelBriefOut.model_validate(t.model) for t in inspiration.models],
        analysis_logs=[
            AnalysisLogOut.model_validate(log) for log in inspiration.analysis_logs
        ],
    )

    # 推断分析状态：仅看最新一次标签分析日志（旧失败日志不覆盖后续成功）
    detail.analysis_status = analysis_status_from_logs(inspiration.analysis_logs)

    return detail


@router.patch("/{inspiration_id}", response_model=InspirationOut)
async def update_inspiration(
    inspiration_id: str,
    data: InspirationUpdate,
    db: AsyncSession = Depends(get_db),
) -> InspirationOut:
    """更新灵感（收藏状态、作者等部分字段）。"""
    inspiration = await inspiration_service.update_inspiration(db, inspiration_id, data)
    return inspiration_to_out(inspiration)


@router.post("/{inspiration_id}/crop", response_model=InspirationOut)
async def crop_inspiration(
    inspiration_id: str,
    payload: CropRequest,
    db: AsyncSession = Depends(get_db),
    _api_key: str | None = Depends(require_api_key),
) -> InspirationOut:
    """手动裁剪素材图片（保留中间区域，裁掉上下部分），就地替换原图。

    裁剪边界为相对「EXIF 校正后图片高度」的比例：y1_ratio 上边界、y2_ratio
    下边界（0 ≤ y1 < y2 ≤ 1）。裁剪成功自动重建缩略图、重算内容哈希与
    感知哈希、刷新主色调并登记向量回填；原图先备份，成功后清理备份、
    失败自动从备份恢复，原素材不受影响。
    """
    from app.services.crop_service import crop_inspiration_region

    inspiration = await crop_inspiration_region(
        db, inspiration_id, payload.y1_ratio, payload.y2_ratio
    )
    return inspiration_to_out(inspiration)


@router.post("/batch-tags", status_code=status.HTTP_200_OK)
async def batch_add_tags(
    data: BatchAddTagsRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """批量给多个素材关联标签（按名称查找或创建，已关联的自动跳过）。

    请求体: {"inspiration_ids": [...], "names": [...], "category": "outfit", "source": "manual"}

    用于「相似素材批量添加穿搭大标签」场景：把当前素材的大标签一次性复制到
    多个相似素材上。仅对实际新增了标签的素材重建文本向量，避免无谓调用 Ollama。
    """
    return await inspiration_service.batch_add_tags(
        db,
        data.inspiration_ids,
        data.names,
        category=data.category,
        source=data.source,
    )


@router.post("/batch-favorite", status_code=status.HTTP_200_OK)
async def batch_favorite(
    data: BatchFavoriteRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """批量收藏/取消收藏素材（仅作用于未删除素材）。"""
    updated = await inspiration_service.batch_favorite_inspirations(
        db, data.ids, data.is_favorite
    )
    return {"updated": updated}


@router.post("/batch-trash", status_code=status.HTTP_200_OK)
async def batch_trash(
    data: BatchTrashRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """批量将素材移入垃圾桶（软删除，可恢复）。

    reason 为空时按各素材状态自动推断；不存在/已在垃圾桶中的 ID 计入 skipped。
    source 标记移入来源：manual（手动移入，默认）/ auto（质量审核自动移动）。
    """
    return await inspiration_service.batch_trash_inspirations(
        db, data.ids, data.reason, source=data.source or "manual"
    )


@router.post("/batch-update", status_code=status.HTTP_200_OK)
async def batch_update(
    data: BatchUpdateRequest,
    db: AsyncSession = Depends(get_db),
    _api_key: str | None = Depends(require_api_key),
) -> dict:
    """批量编辑素材元数据（来源/收藏/审核状态/疑似 AI 标记/评分），仅更新显式字段。

    返回 ``{"updated": n, "favorite_changed": m}``：只带收藏时 updated 是真实翻转
    条数；带其它字段时 updated 是命中行数，收藏变化数看 favorite_changed。
    """
    return await inspiration_service.batch_update_inspirations(
        db,
        data.ids,
        source_type=data.source_type,
        is_favorite=data.is_favorite,
        rating=data.rating,
        quality_status=data.quality_status,
        is_ai_generated=data.is_ai_generated,
        is_pornographic=data.is_pornographic,
    )


@router.post("/{inspiration_id}/tags", status_code=status.HTTP_200_OK)
async def add_inspiration_tags(
    inspiration_id: str,
    payload: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """手动给素材关联标签（按名称查找或创建，已关联的自动跳过）。

    请求体: {"names": ["御姐长腿高跟鞋穿搭"], "category": "outfit", "source": "manual"}
    """
    names = payload.get("names", [])
    category = payload.get("category", "free")
    source = payload.get("source", "manual")
    # 严格类别模式：穿搭大标签等入口传 true —— 类别不符时不建链（只回报 mismatch）
    strict_category = bool(payload.get("strict_category", False))
    return await inspiration_service.add_inspiration_tags(
        db,
        inspiration_id,
        names,
        category=category,
        source=source,
        strict_category=strict_category,
    )


@router.delete("/{inspiration_id}/tags/{tag_id}", status_code=status.HTTP_200_OK)
async def remove_inspiration_tag(
    inspiration_id: str,
    tag_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """解除素材与某个标签的关联（不删除标签本身）。"""
    return await inspiration_service.remove_inspiration_tag(db, inspiration_id, tag_id)


@router.post("/{inspiration_id}/tag-corrections", response_model=TagCorrectionOut)
async def record_tag_correction(
    inspiration_id: str,
    payload: TagCorrectionRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """记录 AI 打标纠错反馈（素材详情页「标错了」）。

    反馈即动作：multi（AI 多标）删除该关联、missing（AI 漏标）补建关联、
    wrong_category / bad_name 仅记录；同时冗余当次分析的 prompt 版本供看板聚合。
    """
    return await tag_correction_service.record_tag_correction(
        db,
        inspiration_id,
        payload.tag_name,
        payload.reason,
        note=payload.note,
        category=payload.category,
    )


# ── 人物关联（对标 tag 关联写法；关联用 person_id 规避同名歧义）──


@router.post("/batch-bloggers", status_code=status.HTTP_200_OK)
async def batch_link_bloggers(
    payload: BatchPersonLinkRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """批量给多个素材关联穿搭博主（素材库批量选择场景）。

    幂等：已存在的关联自动跳过；不存在的素材/博主静默跳过并计数。
    请求体: {"inspiration_ids": ["id1", ...], "person_ids": [1, 2, ...]}
    """
    result = await blogger_service.batch_link_inspirations(
        db, payload.inspiration_ids, payload.person_ids
    )
    return {
        "message": f"已关联 {result['linked']} 条博主关联"
        + (f"，跳过已关联 {result['skipped']} 条" if result["skipped"] else "")
        + (f"，{result['not_found_count']} 个素材不存在" if result["not_found_count"] else ""),
        **result,
    }


@router.post("/{inspiration_id}/bloggers", status_code=status.HTTP_200_OK)
async def link_inspiration_bloggers(
    inspiration_id: str,
    data: PersonLinkRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """给素材批量关联穿搭博主（幂等，已关联自动跳过）。

    请求体: {"person_ids": [1, 2]}——博主不存在时静默跳过该 ID；素材不存在返回 404。
    """
    result = await blogger_service.link_batch(db, inspiration_id, data.person_ids)
    if not result["inspiration_exists"]:
        raise HTTPException(status_code=404, detail="素材未找到")
    added = []
    for link in result["links"]:
        added.append(
            BloggerBriefOut(
                id=link.blogger_id,
                name=link.blogger.name,
                platform=link.blogger.platform,
                avatar_path=link.blogger.avatar_path,
            )
        )
    # 关联对象已在批量函数内逐条 flush（SAVEPOINT），此处无需再 flush
    return {"added": [a.model_dump() for a in added], "count": len(added)}


@router.delete("/{inspiration_id}/bloggers/{blogger_id}", status_code=status.HTTP_200_OK)
async def unlink_inspiration_blogger(
    inspiration_id: str,
    blogger_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """解除素材与某位博主的关联（不删除博主本身）。"""
    if not await blogger_service.unlink(db, inspiration_id, blogger_id):
        raise HTTPException(status_code=404, detail="未找到该博主关联")
    return {"removed": 1}


@router.post("/{inspiration_id}/models", status_code=status.HTTP_200_OK)
async def link_inspiration_models(
    inspiration_id: str,
    data: PersonLinkRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """给素材批量关联职业模特（幂等，已关联自动跳过）。

    请求体: {"person_ids": [1, 2]}——模特不存在时静默跳过该 ID；素材不存在返回 404。
    """
    result = await model_service.link_batch(db, inspiration_id, data.person_ids)
    if not result["inspiration_exists"]:
        raise HTTPException(status_code=404, detail="素材未找到")
    added = []
    for link in result["links"]:
        added.append(
            ModelBriefOut(
                id=link.model_id,
                name=link.model.name,
                platform=link.model.platform,
                avatar_path=link.model.avatar_path,
            )
        )
    # 关联对象已在批量函数内逐条 flush（SAVEPOINT），此处无需再 flush
    return {"added": [a.model_dump() for a in added], "count": len(added)}


@router.delete("/{inspiration_id}/models/{model_id}", status_code=status.HTTP_200_OK)
async def unlink_inspiration_model(
    inspiration_id: str,
    model_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """解除素材与某位模特的关联（不删除模特本身）。"""
    if not await model_service.unlink(db, inspiration_id, model_id):
        raise HTTPException(status_code=404, detail="未找到该模特关联")
    return {"removed": 1}


@router.delete("/{inspiration_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_inspiration(inspiration_id: str, db: AsyncSession = Depends(get_db)) -> None:
    """彻底删除灵感素材（物理删除文件与数据库记录，不可恢复）。

    普通「删除」请使用 ``POST /{id}/trash``（移入垃圾桶，可恢复）；
    本端点用于垃圾桶中的「彻底删除」或内部物理清理场景。
    """
    await inspiration_service.delete_inspiration(db, inspiration_id)

