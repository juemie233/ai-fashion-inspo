"""职业模特管理 REST API（含写真照片组）。

与博主（bloggers）已物理拆分：模特拥有独立写真照片组
（model_photo_sets，不进入素材库）。
路由声明顺序注意：``/top``、``/suggestions`` 必须位于 ``/{model_id}`` 之前，
否则会被单段动态路由吞掉。
"""

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.schemas.person import (
    ModelCreate,
    ModelDetailOut,
    ModelListOut,
    ModelOut,
    ModelPhotoOut,
    ModelPhotoSetCreate,
    ModelPhotoSetDetailOut,
    ModelPhotoSetListOut,
    ModelPhotoSetOut,
    ModelPhotoSetUpdate,
    ModelUpdate,
)
from app.services.model_face import (
    DEFAULT_TOP_K,
    MAX_TOP_K,
    get_model_face_status,
    register_model_face,
)
from app.services.person_service import (
    model_service,
)

router = APIRouter(prefix="/api/models", tags=["models"])


def _parse_ids(body: dict | None, *, required: bool = True) -> list[int]:
    """从请求体解析整数 id 列表（与博主批量接口同一校验口径）。"""
    ids = (body or {}).get("ids")
    if ids is None:
        if required:
            raise HTTPException(status_code=422, detail="ids 必须是整数数组")
        return []
    if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
        raise HTTPException(status_code=422, detail="ids 必须是整数数组")
    return ids


@router.get("", response_model=ModelListOut)
async def list_models(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    search: str | None = Query(None, description="名称模糊搜索"),
    platform: str | None = Query(None, description="平台筛选"),
    sort: str = Query("newest", pattern="^(newest|name|count|rating|rating_asc)$"),
    # 素材数排序方向（sort=count 时生效；asc 便于找「素材最少」的人物）
    order: str = Query("desc", pattern="^(asc|desc)$"),
    # 两级排序（2026-11-19）：sort/order 为主排序，sort2/order2 为次排序；
    # 主/次同键时忽略次键；主/次任一为 rating* 时会隐藏「已评 < 5」的模特。
    sort2: str | None = Query(
        None,
        pattern="^(name|count|rating|rating_asc)$",
        description="次排序键（最多两级；与主排序同键时忽略）",
    ),
    order2: str = Query(
        "desc", pattern="^(asc|desc)$", description="次排序为 count 时的方向"
    ),
    # 人脸检测约束：仅保留已注册人脸库的模特（确保只匹配候选人脸库内的人）
    face_registered_only: bool = Query(False, description="仅返回已注册人脸库的人物"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """
    分页获取模特列表，支持名称搜索、平台筛选。

    约束说明：
    - face_registered_only=true：仅返回已注册人脸库的模特，确保人脸检测
      只匹配候选人脸库内的人；防止将库外人物误匹配

    排序（2026-11-19）：支持最多两级（``sort``/``order`` 主 + ``sort2``/``order2`` 次，
    主/次同键去重）；主/次任一为 ``rating*`` 时先过滤「已评数 < 5」的模特
    （样本不足暂时隐藏，清空评分排序即恢复全量）。
    """
    items, total = await model_service.list_items(
        db,
        page=page,
        size=size,
        search=search,
        platform=platform,
        sort=sort,
        order=order,
        sort2=sort2,
        order2=order2,
        face_registered_only=face_registered_only,
    )
    return {"items": items, "total": total, "page": page, "size": size}


@router.post("", response_model=ModelOut, status_code=status.HTTP_201_CREATED)
async def create_model(data: ModelCreate, db: AsyncSession = Depends(get_db)) -> dict:
    """创建职业模特。"""
    return await model_service.create(
        db,
        name=data.name,
        platform=data.platform,
        platform_user_id=data.platform_user_id,
        xhs_id=data.xhs_id,
        ip_location=data.ip_location,
        profile_url=data.profile_url,
        bio=data.bio,
        face_match_threshold=data.face_match_threshold,
    )


@router.get("/ip-stats")
async def model_ip_stats(
    limit: int = Query(30, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """按 IP 属地分组统计模特数量（空属地归入「未知」），与博主统计对称。"""
    return await model_service.ip_location_stats(db, limit=limit)


@router.get("/stats")
async def model_stats(db: AsyncSession = Depends(get_db)) -> dict:
    """模特数量统计：总数 + 各平台分布（与博主统计同口径）。"""
    return await model_service.platform_stats(db)


@router.get("/top", response_model=list[ModelOut])
async def top_models(
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """按素材数倒序返回热门模特排行。"""
    return await model_service.top(db, limit)


@router.get("/suggestions", response_model=list[ModelOut])
async def suggest_models(
    name: str = Query(..., min_length=1, description="名称模糊关键字"),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """按名称模糊匹配模特（用于前端选择去重）。"""
    return await model_service.suggest(db, name)


@router.post("/batch/delete", status_code=status.HTTP_200_OK)
async def batch_delete_models_api(body: dict, db: AsyncSession = Depends(get_db)) -> dict:
    """批量删除职业模特（逐条校验关联素材，有关联的进入 blocked 并给出原因）。"""
    ids = _parse_ids(body)
    from app.services.person.batch import batch_delete_models

    return await batch_delete_models(db, ids)


@router.get("/{model_id}", response_model=ModelDetailOut)
async def get_model(model_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """获取模特详情（含素材数与风格画像）。"""
    model = await model_service.get(db, model_id)

    count, last_at, rating_sum, rated_count = await model_service.inspiration_stats(
        db, model_id
    )
    profile = await model_service.style_profile(db, model_id)
    base = model_service._to_dict(
        model, count, last_at, rating_sum, rated_count
    )
    return {**base, "style_profile": profile}


@router.patch("/{model_id}", response_model=ModelOut)
async def update_model(
    model_id: int, data: ModelUpdate, db: AsyncSession = Depends(get_db)
) -> dict:
    """更新模特信息（部分更新；显式传 null 的字段会被清空）。"""
    payload = data.model_dump(exclude_unset=True)
    # 模特头像写入能力未开放：旧客户端即使带该字段也不写入 avatar_path。
    payload.pop("avatar_path", None)
    return await model_service.update(db, model_id, payload)


@router.delete("/{model_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_model(model_id: int, db: AsyncSession = Depends(get_db)) -> None:
    """删除模特：仅当该模特无关联素材时允许删除，否则返回 400。"""
    await model_service.delete(db, model_id)


@router.get("/{model_id}/inspirations")
async def model_inspirations(
    model_id: int,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    sort: str = Query("newest", pattern="^(newest|oldest|confidence)$"),
    media_type: str | None = Query(None, pattern="^(image|video)$"),
    quality_status: str | None = Query(None, pattern="^(approved|pending|rejected)$"),
    tag_name: str | None = Query(None, description="只看带该标签的素材"),
    rating_min: int | None = Query(None, ge=1, le=5),
    favorite: bool = Query(False, description="只看已收藏"),
    face_matched: bool = Query(False, description="只看人脸已匹配到该人物的素材"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取该模特的素材列表（分页 + 排序 + 筛选，排除软删除素材）。"""
    result = await model_service.list_inspirations(
        db,
        model_id,
        page,
        size,
        sort,
        media_type=media_type,
        quality_status=quality_status,
        tag_name=tag_name,
        rating_min=rating_min,
        favorite=favorite,
        face_matched=face_matched,
    )
    if not result:
        raise HTTPException(status_code=404, detail="模特未找到")
    return result


@router.get("/{model_id}/random")
async def model_random_inspirations(
    model_id: int,
    size: int = Query(1, ge=1, le=30),
    media_type: str | None = Query(None, pattern="^(image|video)$"),
    quality_status: str | None = Query(None, pattern="^(approved|pending|rejected)$"),
    tag_name: str | None = None,
    rating_min: int | None = Query(None, ge=1, le=5),
    unrated: bool = Query(False, description="仅未评分素材（rating 为空或 0）"),
    favorite: bool = Query(False),
    face_matched: bool = Query(False),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """随机取该模特的若干素材（筛选口径与 /inspirations 完全一致）。"""
    result = await model_service.random_inspirations(
        db,
        model_id,
        size=size,
        media_type=media_type,
        quality_status=quality_status,
        tag_name=tag_name,
        rating_min=rating_min,
        unrated=unrated,
        favorite=favorite,
        face_matched=face_matched,
    )
    if not result:
        raise HTTPException(status_code=404, detail="模特未找到")
    return result


@router.get("/{model_id}/works")
async def model_works(
    model_id: int,
    page: int = Query(1, ge=1),
    size: int = Query(12, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """按「作品」分组分页（与博主作品视图同口径，无作品 ID 的素材自成一组）。"""
    result = await model_service.list_works(db, model_id, page, size)
    if not result:
        raise HTTPException(status_code=404, detail="模特未找到")
    return result


@router.get("/{model_id}/insights")
async def model_insights(model_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """人物洞察：近 12 个月新增、质量构成、媒体构成、首末素材时间。"""
    from app.services.person.insights import person_insights

    model = await model_service.get(db, model_id)
    return await person_insights(
        db, model_service.link_model, model_service._link_id_col(), model.id
    )


@router.get("/{model_id}/similar")
async def model_similar(
    model_id: int,
    limit: int = Query(6, ge=1, le=20),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """风格相近的模特（同类型人物标签余弦相似度）。"""
    from app.services.person.insights import similar_persons

    model = await model_service.get(db, model_id)
    similar = await similar_persons(
        db,
        model_service.model,
        model_service.link_model,
        model_service._link_id_col(),
        model.id,
        limit=limit,
    )
    return {"similar": similar, "duplicates": []}


@router.get("/{model_id}/face-candidates")
async def model_face_candidates(
    model_id: int, db: AsyncSession = Depends(get_db)
) -> dict:
    """模特的注册候选（已匹配素材 + 未匹配候选脸簇）。"""
    from app.services.person.face_candidates import list_face_candidates

    await model_service.get(db, model_id)
    return await list_face_candidates(db, model_id, person_type="model")


@router.post("/{model_id}/generate-bio")
async def generate_model_bio(
    model_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """根据该模特的标签画像调用本地大模型生成一段简介（不自动入库，由前端确认后保存）。"""
    from app.routers._person_bio import generate_person_bio_endpoint

    return await generate_person_bio_endpoint(db, model_service, model_id)


# ── 模特照片组（写真：与穿搭素材分离，仅按文件夹整组导入）──
# 注意：照片组路由统一挂在 /{model_id}/photo-sets 之下（三段路径），
# 不会与单段动态路由 /{model_id} 冲突。


@router.get("/{model_id}/photo-sets", response_model=ModelPhotoSetListOut)
async def list_photo_sets(
    model_id: int,
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """分页获取模特照片组（含照片数与封面）。"""
    items, total = await model_service.list_photo_sets(db, model_id, page, size)
    return {"items": items, "total": total, "page": page, "size": size}


@router.post(
    "/{model_id}/photo-sets",
    response_model=ModelPhotoSetOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_photo_set(
    model_id: int,
    data: ModelPhotoSetCreate,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """创建模特照片组（组名缺省回退「未命名照片组」）。"""
    return await model_service.create_photo_set(db, model_id, data.name)


@router.get("/{model_id}/photo-sets/{set_id}", response_model=ModelPhotoSetDetailOut)
async def get_photo_set(
    model_id: int,
    set_id: int,
    page: int = Query(1, ge=1),
    size: int = Query(100, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取照片组详情（含分页照片列表）。"""
    photo_set = await model_service.get_photo_set(db, set_id)
    if photo_set.model_id != model_id:
        raise HTTPException(status_code=404, detail="照片组未找到")

    photos, total = await model_service.list_set_photos(db, set_id, page, size)
    cover = await model_service.get_photo_set_cover(db, set_id)
    base = model_service._to_photo_set_dict(photo_set, total, cover)
    return {**base, "photos": photos, "total": total, "page": page, "size": size}


@router.patch("/{model_id}/photo-sets/{set_id}", response_model=ModelPhotoSetOut)
async def update_photo_set(
    model_id: int,
    set_id: int,
    data: ModelPhotoSetUpdate,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """更新照片组名称。"""
    photo_set = await model_service.get_photo_set(db, set_id)
    if photo_set.model_id != model_id:
        raise HTTPException(status_code=404, detail="照片组未找到")
    return await model_service.update_photo_set(db, set_id, data.name)


@router.delete("/{model_id}/photo-sets/{set_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_photo_set(
    model_id: int,
    set_id: int,
    db: AsyncSession = Depends(get_db),
) -> None:
    """删除照片组（级联删除照片与物理文件）。"""
    photo_set = await model_service.get_photo_set(db, set_id)
    if photo_set.model_id != model_id:
        raise HTTPException(status_code=404, detail="照片组未找到")
    await model_service.delete_photo_set(db, set_id)


@router.post(
    "/{model_id}/photo-sets/{set_id}/photos",
    response_model=ModelPhotoOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_photo_to_set(
    model_id: int,
    set_id: int,
    file: UploadFile = File(...),
    sort_order: int = Form(default=0),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """上传一张照片到照片组（组内内容去重）。"""
    photo_set = await model_service.get_photo_set(db, set_id)
    if photo_set.model_id != model_id:
        raise HTTPException(status_code=404, detail="照片组未找到")
    return await model_service.add_photo_to_set(db, set_id, file, sort_order)


@router.delete(
    "/{model_id}/photo-sets/{set_id}/photos/{photo_id}",
    status_code=status.HTTP_200_OK,
)
async def delete_photo(
    model_id: int,
    set_id: int,
    photo_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """删除照片组内的单张照片（校验照片归属 set_id，防跨组误删）。"""
    photo_set = await model_service.get_photo_set(db, set_id)
    if photo_set.model_id != model_id:
        raise HTTPException(status_code=404, detail="照片组未找到")
    await model_service.delete_photo(db, photo_id, set_id=set_id)
    return {"removed": 1}


# ── 人脸特征注册（从写真照片组，Top-K 高质量人脸平均池化）──


@router.post("/{model_id}/face")
async def register_face(
    model_id: int,
    top_k: int = Form(DEFAULT_TOP_K, ge=1, le=MAX_TOP_K),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """从模特写真照片组注册/重新注册人脸特征（默认 Top-5 平均池化）。"""
    return await register_model_face(db, model_id, top_k=top_k)


@router.get("/{model_id}/face")
async def face_status(
    model_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """查询模特人脸特征注册状态。"""
    return await get_model_face_status(db, model_id)
