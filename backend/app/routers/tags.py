"""标签管理的 REST API 路由。"""

import asyncio
import math

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.tag import TagAlias
from app.schemas.tag import (
    AliasCreate,
    AliasOut,
    ClusterApplyRequest,
    TagBatchDelete,
    TagCategoryGroup,
    TagCreate,
    TagImportRequest,
    TagMergeRequest,
    TagOut,
    TagReorderRequest,
    TagUpdate,
)
from app.services import tag_service
from datetime import UTC

router = APIRouter(prefix="/api/tags", tags=["tags"])

"""别名扫描的并发锁。

扫描是同步 CPU 计算（本库 22k 标签约 30 秒），结果按「标签修改时间 + 下限」缓存。
没有锁时两个并发请求会各算一遍（等于白烧 30 秒 CPU）；这把锁让后来者等第一位算完，
然后命中缓存直接返回。
"""
_alias_scan_lock = asyncio.Lock()


def _int_payload(
    payload: dict,
    key: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
    label: str | None = None,
) -> int:
    """从 JSON 载荷读取并校验整数字段，非法值返回 400 而不是 500。"""
    name = label or key
    raw = payload.get(key, default)
    if raw is None:
        raw = default
    if isinstance(raw, bool):
        raise HTTPException(status_code=400, detail=f"{name} 必须是整数")
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(status_code=400, detail=f"{name} 必须是整数") from None
    if isinstance(raw, float) and not math.isfinite(raw):
        raise HTTPException(status_code=400, detail=f"{name} 必须是整数")
    if isinstance(raw, float) and not raw.is_integer():
        raise HTTPException(status_code=400, detail=f"{name} 必须是整数")
    if minimum is not None and value < minimum:
        raise HTTPException(status_code=400, detail=f"{name} 至少为 {minimum}")
    if maximum is not None and value > maximum:
        raise HTTPException(status_code=400, detail=f"{name} 不能大于 {maximum}")
    return value


def _float_payload(
    payload: dict,
    key: str,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
    label: str | None = None,
) -> float:
    """从 JSON 载荷读取并校验浮点字段，非法值返回 400 而不是 500。"""
    name = label or key
    raw = payload.get(key, default)
    if raw is None:
        raw = default
    if isinstance(raw, bool):
        raise HTTPException(status_code=400, detail=f"{name} 必须是数字")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{name} 必须是数字") from None
    if not math.isfinite(value):
        raise HTTPException(status_code=400, detail=f"{name} 必须是有限数字")
    if minimum is not None and value < minimum:
        raise HTTPException(status_code=400, detail=f"{name} 需在 {minimum} ~ {maximum} 之间")
    if maximum is not None and value > maximum:
        raise HTTPException(status_code=400, detail=f"{name} 需在 {minimum} ~ {maximum} 之间")
    return value


@router.get("")
async def list_tags(db: AsyncSession = Depends(get_db)) -> list[TagCategoryGroup]:
    """获取所有标签，按类别分组。"""
    grouped = await tag_service.get_all_tags_grouped(db)
    return [TagCategoryGroup(category=cat, tags=tags) for cat, tags in grouped.items()]


@router.post("", response_model=TagOut, status_code=status.HTTP_201_CREATED)
async def create_tag(data: TagCreate, db: AsyncSession = Depends(get_db)) -> TagOut:
    """手动创建自定义标签。"""
    try:
        tag = await tag_service.create_tag(db, data.name, data.category)
    except tag_service.TagConflictError as e:
        raise HTTPException(status_code=409, detail=e.message) from None
    return TagOut(
        id=tag.id,
        name=tag.name,
        category=tag.category,
        created_at=tag.created_at,
        usage_count=0,
    )


# ============ 批量编辑 ============
# 注意：PATCH /batch-category、/batch-rename 必须声明在 PATCH /{tag_id} 之前，
# 否则会被动态路由吞掉（tag_id 解析为字符串导致 422）


@router.patch("/batch-category", status_code=status.HTTP_200_OK)
async def batch_change_category(
    payload: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """批量修改标签类别。请求体: {"tag_ids": [1,2,3], "category": "style"}"""
    tag_ids = payload.get("tag_ids", [])
    category = payload.get("category", "").strip()
    if not tag_ids or not category:
        raise HTTPException(status_code=400, detail="请提供 tag_ids 和 category")
    updated = await tag_service.batch_change_category(db, tag_ids, category)
    return {"updated": updated, "category": category}


@router.patch("/batch-rename", status_code=status.HTTP_200_OK)
async def batch_rename_tags(
    payload: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """批量重命名标签（查找替换）。请求体: {"tag_ids": [1,2], "find": "白色", "replace": "纯白"}"""
    tag_ids = payload.get("tag_ids", [])
    find_str = payload.get("find", "")
    replace_str = payload.get("replace", "")
    if not tag_ids or not find_str:
        raise HTTPException(status_code=400, detail="请提供 tag_ids 和 find 参数")

    try:
        updated = await tag_service.batch_rename_tags(db, tag_ids, find_str, replace_str)
    except tag_service.TagConflictError as e:
        raise HTTPException(status_code=409, detail=e.message) from None
    return {"updated": updated, "find": find_str, "replace": replace_str}


@router.patch("/{tag_id}", response_model=TagOut)
async def update_tag(tag_id: int, data: TagUpdate, db: AsyncSession = Depends(get_db)) -> TagOut:
    """更新标签的名称、类别、置顶、排序或备注。"""
    try:
        tag = await tag_service.update_tag(
            db,
            tag_id,
            name=data.name,
            category=data.category,
            pinned=data.pinned,
            sort_order=data.sort_order,
            description=data.description,
        )
    except tag_service.TagNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from None
    except tag_service.TagConflictError as e:
        raise HTTPException(status_code=409, detail=e.message) from None
    return TagOut(
        id=tag.id,
        name=tag.name,
        category=tag.category,
        pinned=tag.pinned,
        sort_order=tag.sort_order,
        description=tag.description,
        created_at=tag.created_at,
        usage_count=0,
    )


@router.delete("/unused", status_code=status.HTTP_200_OK)
async def delete_unused_tags(db: AsyncSession = Depends(get_db)) -> dict:
    """删除所有使用次数为 0 的标签。"""
    import logging

    _logger = logging.getLogger(__name__)

    unused = await tag_service.delete_unused_tags(db)
    if not unused:
        return {"message": "没有未使用的标签", "count": 0}

    _logger.info(f"已删除 {len(unused)} 个未使用标签: {[t.name for t in unused[:10]]}...")
    return {"message": f"已删除 {len(unused)} 个未使用标签", "count": len(unused)}


@router.post("/batch-delete", status_code=status.HTTP_200_OK)
async def batch_delete_tags(data: TagBatchDelete, db: AsyncSession = Depends(get_db)) -> dict:
    """批量删除标签及其所有关联。"""
    if not data.tag_ids:
        raise HTTPException(status_code=400, detail="请提供要删除的标签 ID 列表")

    tags = await tag_service.batch_delete_tags(db, data.tag_ids)
    if not tags:
        raise HTTPException(status_code=404, detail="未找到任何标签")

    return {"message": f"已删除 {len(tags)} 个标签", "count": len(tags)}


@router.post("/merge", status_code=status.HTTP_200_OK)
async def merge_tags_endpoint(data: TagMergeRequest, db: AsyncSession = Depends(get_db)) -> dict:
    """将源标签合并到目标标签，删除源标签。"""
    if data.source_tag_id == data.target_tag_id:
        raise HTTPException(status_code=400, detail="不能将标签合并到自身")

    try:
        source_name, target_name = await tag_service.merge_tag_pair(
            db, data.source_tag_id, data.target_tag_id
        )
    except tag_service.TagNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from None
    return {"message": f"已将 '{source_name}' 合并到 '{target_name}'"}


@router.post("/merge-batch", status_code=status.HTTP_200_OK)
async def merge_tags_batch(payload: dict, db: AsyncSession = Depends(get_db)) -> dict:
    """把多个标签合并到同一个目标标签（长尾治理用）。

    请求体: ``{"source_ids": [1, 2], "target_id": 9}``。返回
    ``{"merged": 成功数, "failed": [{"id", "reason"}]}``。

    为什么单独一个接口：``/merge`` 只能一对一并，前端批量合并 200 个标签就是 200 次
    串行 HTTP（每次 20~30ms + 网络往返，要好几秒）。这里一次请求内顺序合并、逐个给
    结果——单个失败（源标签已不存在等）不影响其余。
    """
    sources = payload.get("source_ids") or []
    target_id = payload.get("target_id")
    if not isinstance(sources, list) or not sources:
        raise HTTPException(status_code=400, detail="请提供 source_ids")
    if isinstance(target_id, bool) or not isinstance(target_id, int):
        raise HTTPException(status_code=400, detail="请提供 target_id")
    if target_id in sources:
        raise HTTPException(status_code=400, detail="target_id 不能同时作为 source_ids")
    # 上限 500：单条 SQL 的 IN 参数过多会撞 SQLite 占位符上限，且前端一页最多也就 200 条
    if len(sources) > 500:
        raise HTTPException(status_code=400, detail="一次最多合并 500 个标签")

    from sqlalchemy import select as sa_select

    from app.models.tag import Tag as TagModel

    target_exists = (
        await db.execute(sa_select(TagModel.id).where(TagModel.id == target_id))
    ).scalar_one_or_none()
    if target_exists is None:
        raise HTTPException(status_code=404, detail="目标标签不存在")

    # 预查存在性：merge_tags 对「源标签不存在」是静默跳过的（它只处理关联与别名），
    # 不预查会把不存在的 id 也算成「合并成功」，结果数字不可信
    failed: list[dict] = []
    valid_sources: list[int] = []
    for raw_id in sources:
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0:
            failed.append({"id": str(raw_id), "reason": "id 非法"})
            continue
        valid_sources.append(raw_id)
    existing = set()
    if valid_sources:
        existing = set(
            (
                await db.execute(
                    sa_select(TagModel.id).where(TagModel.id.in_(valid_sources))
                )
            )
            .scalars()
            .all()
        )

    merged = 0
    for source_id in valid_sources:
        if source_id not in existing:
            failed.append({"id": source_id, "reason": "标签不存在（可能已被删除或合并）"})
            continue
        try:
            await tag_service.merge_tags(db, source_id, target_id)
            merged += 1
        except HTTPException as exc:
            await db.rollback()
            failed.append({"id": source_id, "reason": str(exc.detail)})
        except Exception as exc:  # noqa: BLE001 —— 单条失败不阻塞其余
            await db.rollback()
            failed.append({"id": source_id, "reason": f"{type(exc).__name__}: {exc}"})
    from sqlalchemy import func as sa_func

    from app.models.inspiration import Inspiration
    from app.models.tag import InspirationTag

    target_usage = (
        await db.execute(
            sa_select(sa_func.count(Inspiration.id))
            .select_from(InspirationTag)
            .join(Inspiration, InspirationTag.inspiration_id == Inspiration.id)
            .where(
                InspirationTag.tag_id == target_id,
                Inspiration.deleted_at.is_(None),
            )
        )
    ).scalar() or 0
    return {"merged": merged, "failed": failed, "target_usage_count": target_usage}


@router.get("/suggestions/{name}")
async def tag_suggestions(name: str, db: AsyncSession = Depends(get_db)) -> list[dict]:
    """查找与给定名称相似的已有标签（用于去重建议）。"""
    similar = await tag_service.find_similar_tags(db, name)
    return [{"id": t.id, "name": t.name, "category": t.category} for t in similar]


# ============ 统计与扫描 ============


@router.get("/stats")
async def tag_stats(db: AsyncSession = Depends(get_db)) -> dict:
    """获取标签统计数据。"""
    return await tag_service.get_tag_stats(db)


@router.get("/duplicates")
async def find_duplicate_tags(
    threshold: float = Query(0.75, ge=0.6, le=0.95),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """扫描所有标签，找出名称相似度 >= threshold 的标签对。

    结果缓存：基于标签最后修改时间 + threshold 生成 key，
    标签数据不变时直接读缓存，瞬时返回。
    """
    from app.models.tag import Tag as TagModel
    from sqlalchemy import func as sa_func

    from app.services.tag_dedupe_cache import compute_cache_key, get_cached, set_cached

    # 1. 查缓存
    # 缓存 key 基于「最后修改时间」：标签的创建/改名/改类别/合并都会刷新
    # updated_at（created_at 只记录创建，改名/改类别不刷新它，会漏失效）。
    last_mod_result = await db.execute(sa_func.max(TagModel.updated_at))
    last_mod = str(last_mod_result.scalar() or "")
    cache_key = compute_cache_key(last_mod, threshold)
    cached = get_cached(cache_key)
    if cached:
        return {"duplicates": cached["pairs"][:50], "total": cached["total"], "cached": True}

    # 2. 未命中 → 计算
    pairs, total = await tag_service.find_duplicate_tag_pairs(db, threshold)
    set_cached(cache_key, pairs, total)
    return {"duplicates": pairs[:50], "total": total, "cached": False}


# ============ 标签详情 ============


@router.post("/{tag_id}/inspirations/batch-remove", status_code=status.HTTP_200_OK)
async def batch_remove_tag_inspirations(
    tag_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """批量解除标签与多个素材的关联。

    请求体: {"inspiration_ids": ["uuid1", "uuid2", ...]}
    """
    inspiration_ids = payload.get("inspiration_ids", [])
    if not isinstance(inspiration_ids, list) or not inspiration_ids:
        raise HTTPException(status_code=400, detail="请提供素材 ID 列表")

    removed = await tag_service.batch_remove_tag_inspirations(db, tag_id, inspiration_ids)
    return {"removed": removed}


@router.get("/{tag_id}/inspirations")
async def tag_inspirations(
    tag_id: int,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    sort: str = "newest",  # newest | oldest | confidence
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取使用指定标签的素材列表。"""
    result = await tag_service.list_tag_inspirations(db, tag_id, page, size, sort)
    if not result:
        raise HTTPException(status_code=404, detail="标签未找到")
    return result


# ============ 导入/导出 ============


@router.get("/export")
async def export_tags(db: AsyncSession = Depends(get_db)) -> dict:
    """导出所有标签为 JSON（含类别、来源、使用次数）。"""
    from datetime import datetime

    export_data = await tag_service.export_tags(db)
    return {"tags": export_data, "exported_at": datetime.now(UTC).isoformat()}


@router.post("/import", status_code=status.HTTP_200_OK)
async def import_tags(data: TagImportRequest, db: AsyncSession = Depends(get_db)) -> dict:
    """批量导入标签（跳过已存在的标签）。"""
    imported, skipped = await tag_service.import_tags(db, [(item.name, item.category) for item in data.tags])
    return {
        "message": f"已导入 {imported} 个标签，跳过 {skipped} 个已存在",
        "imported": imported,
        "skipped": skipped,
    }


# ============ 自定义排序 ============


@router.post("/reorder", status_code=status.HTTP_200_OK)
async def reorder_tags(data: TagReorderRequest, db: AsyncSession = Depends(get_db)) -> dict:
    """批量更新标签自定义排序权重（sort_order 越小越靠前）。"""
    if not data.items:
        raise HTTPException(status_code=400, detail="请提供排序项")

    order_map = {item.id: item.sort_order for item in data.items}
    updated, missing_ids = await tag_service.reorder_tags(db, order_map)
    if missing_ids:
        raise HTTPException(
            status_code=404,
            detail=f"以下标签不存在，无法排序: {missing_ids}",
        )
    return {"updated": updated}


# ============ 别名管理 ============


@router.get("/aliases", status_code=status.HTTP_200_OK)
async def list_aliases(db: AsyncSession = Depends(get_db)) -> list[dict]:
    """获取所有标签别名（含所属标签名）。"""
    return await tag_service.list_aliases(db)


@router.post("/{tag_id}/aliases", response_model=AliasOut, status_code=status.HTTP_201_CREATED)
async def create_alias(tag_id: int, data: AliasCreate, db: AsyncSession = Depends(get_db)) -> TagAlias:
    """为标签添加别名（将别名归一化到该标签）。"""
    alias = data.alias.strip()
    if not alias:
        raise HTTPException(status_code=400, detail="别名为空")

    try:
        obj = await tag_service.create_alias(db, tag_id, alias)
    except tag_service.TagNotFoundError as e:
        raise HTTPException(status_code=404, detail=e.message) from None
    except tag_service.TagConflictError as e:
        raise HTTPException(status_code=409, detail=e.message) from None
    return obj


@router.delete("/aliases/{alias_id}", status_code=status.HTTP_200_OK)
async def delete_alias(alias_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """删除标签别名。"""
    if not await tag_service.delete_alias(db, alias_id):
        raise HTTPException(status_code=404, detail="别名未找到")
    return {"message": "已删除别名"}


# ============ 操作历史 ============


@router.get("/history", status_code=status.HTTP_200_OK)
async def tag_history_list(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    operation: str | None = Query(
        None,
        pattern="^(create|rename|category_change|update|move|merge|alias_add|alias_remove|batch_edit|delete|color_strip)$",
    ),
    tag_id: int | None = Query(None, ge=1),
    batch_id: str | None = Query(None),
    compact: bool = Query(True),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """分页查询标签操作历史（按时间倒序），支持按操作类型 / 标签 / 批次过滤。

    compact=true（默认）时，受影响标签超过 200 个的历史不内联完整 before/after/meta，
    返回 truncated=true，由 GET /api/tags/history/{history_id} 按需加载。
    """
    from app.services.tag_history_service import list_history

    return await list_history(
        db,
        page=page,
        size=size,
        operation=operation,
        tag_id=tag_id,
        batch_id=batch_id,
        compact=compact,
    )


@router.get("/history/{history_id}", status_code=status.HTTP_200_OK)
async def tag_history_detail(history_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """获取单条操作历史完整明细（含 before/after/meta）。"""
    from app.services.tag_history_service import get_history_detail

    detail = await get_history_detail(db, history_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="历史记录未找到")
    return detail


@router.post("/history/{history_id}/rollback", status_code=status.HTTP_200_OK)
async def rollback_tag_history(history_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """回滚一条标签操作（单条操作级；标签已被后续修改时返回 409 冲突）。"""
    from app.services.tag_history_service import (
        TagHistoryNotFoundError,
        TagHistoryRollbackError,
        rollback_history,
    )

    try:
        return await rollback_history(db, history_id)
    except TagHistoryNotFoundError:
        raise HTTPException(status_code=404, detail="历史记录未找到") from None
    except TagHistoryRollbackError as e:
        raise HTTPException(status_code=409, detail=e.message) from None


# ============ 健康度扫描 ============


@router.post("/health/scan", status_code=status.HTTP_200_OK)
async def tag_health_scan(
    payload: dict | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """提交标签健康度扫描任务（异步执行，返回 task_id 供轮询进度）。

    请求体可选: {"duplicate_threshold": 0.75}（疑似重复相似度阈值）
    """
    from app.services.task_runner import create_tag_health_scan_task

    threshold = _float_payload(
        payload or {},
        "duplicate_threshold",
        0.75,
        minimum=0.6,
        maximum=0.95,
        label="duplicate_threshold",
    )
    task = await create_tag_health_scan_task(db, duplicate_threshold=threshold)
    return {"message": f"已提交健康度扫描任务 #{task.id}", "task_id": task.id}


@router.get("/health/{issue_type}", status_code=status.HTTP_200_OK)
async def tag_health_issues(
    issue_type: str,
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取最近一次健康度扫描的问题明细（分页）。

    issue_type: orphan | low_frequency | low_quality_name | duplicate | noncompliant
    （noncompliant = 不符合存量打标命名口径：缺长度丝袜/无长度袜类泛称；
    袜类/鞋靴最终 item_type 可带颜色完整名，其它品类颜色拆成独立 color 关联，
    裸鞋/裸裙不再按无颜色误报）
    """
    from sqlalchemy import select

    from app.models.task import TaskQueue
    from app.services.tag_health import get_health_issue_detail

    latest = await db.execute(
        select(TaskQueue)
        .where(TaskQueue.type == "tag_health_scan", TaskQueue.status == "success")
        .order_by(TaskQueue.id.desc())
        .limit(1)
    )
    task = latest.scalar_one_or_none()
    if task is None or not task.result:
        raise HTTPException(status_code=404, detail="尚未完成健康度扫描，请先提交扫描任务")

    try:
        return await get_health_issue_detail(db, task.result, issue_type, page, size)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


# ============ 自动聚类 ============


@router.post("/clusters/scan", status_code=status.HTTP_200_OK)
async def tag_clusters_scan(
    payload: dict | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """提交自动聚类扫描任务（异步执行，返回 task_id 供轮询进度）。

    请求体可选: {"threshold": 0.75, "use_cooccurrence_boost": true, "min_group_size": 2}
    """
    from app.services.task_runner import create_tag_cluster_scan_task

    payload = payload or {}
    threshold = _float_payload(
        payload, "threshold", 0.75, minimum=0.6, maximum=0.95, label="threshold"
    )
    min_group_size = _int_payload(
        payload, "min_group_size", 2, minimum=2, maximum=50, label="min_group_size"
    )
    task = await create_tag_cluster_scan_task(
        db,
        threshold=threshold,
        use_cooccurrence_boost=bool(payload.get("use_cooccurrence_boost", True)),
        min_group_size=min_group_size,
    )
    return {"message": f"已提交聚类任务 #{task.id}", "task_id": task.id}


@router.post("/clusters/apply", status_code=status.HTTP_200_OK)
async def tag_clusters_apply(data: ClusterApplyRequest, db: AsyncSession = Depends(get_db)) -> dict:
    """应用选中的候选组：组内合并（可选保留源名为别名），全部写操作历史。

    每个组可传 group_id（从最近一次聚类扫描结果解析成员），
    或直接传 target_tag_id + source_tag_ids（不依赖扫描结果）。
    """
    from sqlalchemy import select

    from app.models.task import TaskQueue
    from app.services.tag_cluster import apply_tag_clusters

    groups = [g.model_dump() for g in data.groups]

    # 仅传 group_id 的组：从最近一次成功的聚类扫描结果解析成员
    unresolved = [g for g in groups if g.get("target_tag_id") is None]
    if unresolved:
        latest = await db.execute(
            select(TaskQueue)
            .where(TaskQueue.type == "tag_cluster_scan", TaskQueue.status == "success")
            .order_by(TaskQueue.id.desc())
            .limit(1)
        )
        task = latest.scalar_one_or_none()
        if task is None or not task.result:
            raise HTTPException(
                status_code=400,
                detail="请先完成聚类扫描，或直接指定 target_tag_id 与 source_tag_ids",
            )
        group_map = {g["id"]: g for g in task.result.get("groups", [])}
        for g in unresolved:
            src = group_map.get(g.get("group_id"))
            if not src:
                raise HTTPException(status_code=400, detail=f"候选组 {g.get('group_id')} 不存在")
            target = src["suggested_target"]
            g["target_tag_id"] = target["id"]
            g["source_tag_ids"] = [m["id"] for m in src["members"] if m["id"] != target["id"]]

    return await apply_tag_clusters(db, groups, batch_id=data.batch_id)


# ============ 网络图分析 ============


@router.post("/network/analyze", status_code=status.HTTP_200_OK)
async def tag_network_analyze(
    payload: dict | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """提交网络图分析任务（异步执行，返回 task_id 供轮询进度）。

    请求体可选: {"limit": 100, "min_count": 2, "category": null,
                "with_communities": true, "with_centrality": true,
                "max_edges_per_node": 10}（每节点保留权重最高的 N 条边，
                缓解全连接稠密图的「网格状」显示；0 表示不剪枝）
    """
    from app.services.task_runner import create_tag_network_analyze_task

    payload = payload or {}
    task = await create_tag_network_analyze_task(
        db,
        limit=_int_payload(
            payload, "limit", 100, minimum=2, maximum=500, label="limit"
        ),
        min_count=_int_payload(
            payload, "min_count", 2, minimum=1, maximum=100, label="min_count"
        ),
        category=payload.get("category"),
        with_communities=bool(payload.get("with_communities", True)),
        with_centrality=bool(payload.get("with_centrality", True)),
        max_edges_per_node=_int_payload(
            payload,
            "max_edges_per_node",
            0,
            minimum=0,
            maximum=1000,
            label="max_edges_per_node",
        ),
    )
    return {"message": f"已提交图分析任务 #{task.id}", "task_id": task.id}


# ============ 批量高级编辑 ============


@router.post("/batch-edit", status_code=status.HTTP_200_OK)
async def tag_batch_edit(payload: dict, db: AsyncSession = Depends(get_db)) -> dict:
    """批量高级编辑：正则查找替换 / 前后缀增删 / 格式归一化 / 正则批量合并。

    请求体::
        {
            "dry_run": true,
            "rules": [
                {"type": "regex_replace", "pattern": "...", "replacement": "...",
                 "scope": {"tag_ids": [1, 2]}},
                {"type": "affix", "mode": "add_suffix", "text": "风",
                 "scope": {"category": "style"}},
                {"type": "normalize", "ops": ["fullwidth_to_halfwidth", "trim"],
                 "scope": {"source": "ai_generated"}},
                {"type": "regex_merge", "pattern": "^(.+)毛衣$", "target_template": "$1",
                 "scope": {"search": "毛衣"}},
            ],
        }

    dry_run=true 返回逐条预览（不落库）；dry_run=false 执行并写操作历史
    （同批次共享 batch_id）。冲突策略：新名已存在时自动合并到该目标标签。
    """
    from app.services.tag_batch_edit import batch_edit_tags

    rules = payload.get("rules") or []
    if not isinstance(rules, list) or not rules:
        raise HTTPException(status_code=400, detail="请至少提供一条规则")
    raw_dry_run = payload.get("dry_run", True)
    if not isinstance(raw_dry_run, bool):
        raise HTTPException(status_code=400, detail="dry_run 必须是布尔值")
    dry_run = raw_dry_run
    try:
        return await batch_edit_tags(db, rules, dry_run=dry_run)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


# ============ 颜色剥离治理 ============


@router.post("/color-strip/dry-run", status_code=status.HTTP_200_OK)
async def tag_color_strip_dry_run(
    payload: dict | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """单品标签颜色剥离 dry-run：返回统计与样例，不写库（袜类/丝袜与鞋靴保留颜色完整名，跳过）。

    请求体可选: {"category": "item_type", "limit": 0}
    （category 参与治理的标签类别；limit 只处理前 N 个，0 表示全部）
    """
    from app.services.tag_color_strip import dry_run_color_strip

    payload = payload or {}
    raw_category = payload.get("category", "item_type")
    if raw_category is None:
        raw_category = "item_type"
    if not isinstance(raw_category, str) or not raw_category.strip():
        raise HTTPException(status_code=400, detail="category 不能为空")
    category = raw_category.strip()
    limit = _int_payload(
        payload, "limit", 0, minimum=0, maximum=100000, label="limit"
    )
    return await dry_run_color_strip(db, category=category, limit=limit)


@router.post("/color-strip/apply", status_code=status.HTTP_200_OK)
async def tag_color_strip_apply(
    payload: dict | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """单品标签颜色剥离执行：剥离颜色前缀重命名/合并并补建颜色关联（单事务）。

    袜类/丝袜与鞋靴保留「颜色+单品」完整名，自动跳过不参与剥离。
    请求体可选: {"category": "item_type", "limit": 0}
    建议先调用 dry-run 预览统计与样例后再执行。
    """
    from app.services.tag_color_strip import apply_color_strip

    payload = payload or {}
    raw_category = payload.get("category", "item_type")
    if raw_category is None:
        raw_category = "item_type"
    if not isinstance(raw_category, str) or not raw_category.strip():
        raise HTTPException(status_code=400, detail="category 不能为空")
    category = raw_category.strip()
    limit = _int_payload(
        payload, "limit", 0, minimum=0, maximum=100000, label="limit"
    )
    return await apply_color_strip(db, category=category, limit=limit)


# ============ 层级树 ============


@router.get("/tree", status_code=status.HTTP_200_OK)
async def tag_tree(
    parent_id: int | None = Query(None, ge=1),
    page: int = Query(1, ge=1),
    size: int = Query(200, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取层级树某一层的节点（懒加载）；parent_id 缺省/null 表示根节点。"""
    from app.services.tag_query import get_tag_tree_children

    return await get_tag_tree_children(db, parent_id, page, size)


@router.post("/move", status_code=status.HTTP_200_OK)
async def tag_move(payload: dict, db: AsyncSession = Depends(get_db)) -> dict:
    """批量移动标签层级。请求体: {"moves": [{"tag_id": 5, "parent_id": 12},
    {"tag_id": 7, "parent_id": null}]}（parent_id=null 表示移到根）。"""
    from app.services.tag_crud import move_tags

    moves = payload.get("moves") or []
    if not isinstance(moves, list):
        raise HTTPException(status_code=400, detail="moves 必须是数组")
    moved, errors = await move_tags(db, moves)
    return {"moved": moved, "errors": errors}


# ============ 使用效果分析 ============


@router.get("/effect/trending", status_code=status.HTTP_200_OK)
async def tag_effect_trending(
    days: int = Query(30, ge=1, le=365),
    top: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """热度升降榜：对比最近 days 天与前一 days 天的素材关联数。"""
    from app.services.tag_effect import get_trending_tags

    return await get_trending_tags(db, days=days, top=top)


@router.get("/effect/combinations", status_code=status.HTTP_200_OK)
async def tag_effect_combinations(
    limit: int = Query(20, ge=1, le=100),
    min_count: int = Query(2, ge=1),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """标签组合排行：活跃标签子集内两两共现计数（按次数降序）。"""
    from app.services.tag_effect import get_tag_combinations

    return await get_tag_combinations(db, limit=limit, min_count=min_count)


@router.get("/effect/coverage", status_code=status.HTTP_200_OK)
async def tag_effect_coverage(db: AsyncSession = Depends(get_db)) -> dict:
    """覆盖度统计：素材带标签比例、单素材平均标签数、按类别覆盖率。"""
    from app.services.tag_effect import get_tag_coverage

    return await get_tag_coverage(db)


@router.get("/effect/source_dist", status_code=status.HTTP_200_OK)
async def tag_effect_source_dist(db: AsyncSession = Depends(get_db)) -> dict:
    """标签来源分布：每来源标签数/总使用/平均使用 + Top 低效 AI 标签。"""
    from app.services.tag_effect import get_tag_source_dist

    return await get_tag_source_dist(db)


# ============ 共现网络与使用趋势 ============


@router.get("/cooccurrence-network", status_code=status.HTTP_200_OK)
async def cooccurrence_network(
    limit: int = Query(30, ge=2, le=100),
    min_count: int = Query(1, ge=1),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """返回使用次数 top-N 标签之间的共现网络（节点 + 加权边）。"""
    return await tag_service.get_cooccurrence_network(db, limit, min_count)


@router.get("/alias-suggestions", status_code=status.HTTP_200_OK)
async def alias_suggestions(
    min_similarity: float = Query(0.6, ge=0.5, le=0.9),
    max_similarity: float = Query(0.75, ge=0.55, le=0.95),
    limit: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """别名建议：名称相似度落在 ``[min, max)`` 的标签对（「像但不够像重复」的那一段）。

    与 ``/duplicates`` 的区别：那个只给 ≥0.75 的重复对，且**先按相似度倒序截断 50 条**；
    这个把区间过滤放在截断之前，所以不会出现「返回的全是 ≥0.75、前端过滤完就空」。

    首次计算慢（本库 22k 标签约 30 秒，O(类别内两两比对)），结果按「标签最后修改时间 +
    下限」缓存：换上限不用重算，标签有变更自动失效。
    """
    from sqlalchemy import func as sa_func

    from app.models.tag import Tag as TagModel
    from app.services.tag_dedupe_cache import compute_cache_key, get_cached, set_cached

    if min_similarity >= max_similarity:
        raise HTTPException(status_code=422, detail="min_similarity 必须小于 max_similarity")

    last_mod = str((await db.execute(sa_func.max(TagModel.updated_at))).scalar() or "")
    cache_key = compute_cache_key(last_mod, min_similarity)
    cached = get_cached(cache_key)
    if cached:
        pairs = cached["pairs"]
    else:
        async with _alias_scan_lock:
            # 等锁期间可能已被别人算完：进锁后必须再查一次缓存
            cached = get_cached(cache_key)
            if cached:
                pairs = cached["pairs"]
            else:
                pairs, _total = await tag_service.find_duplicate_tag_pairs(db, min_similarity)
                set_cached(cache_key, pairs, len(pairs))

    band = [p for p in pairs if p["similarity"] < max_similarity]
    return {
        "min_similarity": min_similarity,
        "max_similarity": max_similarity,
        "total": len(band),
        "cached": cached is not None,
        "pairs": band[:limit],
    }


@router.get("/watchlist", status_code=status.HTTP_200_OK)
async def tag_watchlist(
    days: int = Query(7, ge=1, le=90),
    max_usage: int = Query(1, ge=0, le=20),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """AI 新建且还没用起来的标签（新标签观察名单）。

    标签库 22,813 个里 99.9% 是 AI 自动建的、70% 只被用过 1~2 次——新标签的第一道
    闸门在这里：看「最近 N 天新建、用量仍 ≤ max_usage」的 AI 标签，人工决定留下还是删掉。
    """
    from app.services.tag_query import list_watch_tags

    return await list_watch_tags(
        db, days=days, max_usage=max_usage, limit=limit, offset=offset
    )


@router.post("/watchlist/keep", status_code=status.HTTP_200_OK)
async def tag_watchlist_keep(payload: dict, db: AsyncSession = Depends(get_db)) -> dict:
    """把观察名单里的标签「确认保留」：source 改为 manual（不会再出现在观察名单）。

    请求体: ``{"tag_ids": [1, 2]}``。返回 ``{"kept": 实际改动的数量}``。
    """
    from app.services.tag_query import keep_watch_tags

    tag_ids = payload.get("tag_ids") or []
    if not isinstance(tag_ids, list) or not tag_ids:
        raise HTTPException(status_code=400, detail="请提供 tag_ids")
    if len(tag_ids) > 500:
        raise HTTPException(status_code=400, detail="一次最多操作 500 个标签")
    parsed_ids: list[int] = []
    for raw_id in tag_ids:
        if isinstance(raw_id, bool):
            raise HTTPException(status_code=400, detail="tag_ids 只能包含正整数")
        try:
            parsed = int(raw_id)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=400, detail="tag_ids 只能包含正整数"
            ) from None
        if parsed <= 0:
            raise HTTPException(status_code=400, detail="tag_ids 只能包含正整数")
        parsed_ids.append(parsed)
    kept = await keep_watch_tags(db, parsed_ids)
    return {"kept": kept}


@router.get("/top", status_code=status.HTTP_200_OK)
async def top_tags(
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """返回使用次数最多的标签排行。"""
    return await tag_service.get_top_tags(db, limit)


@router.get("/{tag_id}/cooccurrence", status_code=status.HTTP_200_OK)
async def tag_cooccurrence(
    tag_id: int,
    limit: int = Query(8, ge=1, le=30),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """某标签「常一起出现的标签」（详情小卡用；只统计未删除素材）。"""
    from app.services.tag_query import get_tag_cooccurrence

    return await get_tag_cooccurrence(db, tag_id, limit=limit)


@router.get("/{tag_id}/trend", status_code=status.HTTP_200_OK)
async def tag_trend(
    tag_id: int,
    granularity: str = Query("month", pattern="^(month|week|day)$"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取标签的使用趋势（按素材创建时间分桶统计）。"""
    result = await tag_service.get_tag_trend(db, tag_id, granularity)
    if not result:
        raise HTTPException(status_code=404, detail="标签未找到")
    return result
