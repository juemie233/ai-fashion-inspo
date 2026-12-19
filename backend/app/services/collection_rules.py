"""合集领域规则与读取辅助：智能合集求值、手动合集查询、父级/容器校验。

从 ``collection_service.py`` 抽出的只读/校验逻辑；不包含写操作事务与成员变更。
"""

from __future__ import annotations

import json
import logging

from fastapi import HTTPException
from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.collection import (
    MANUAL_ROOT_COLLECTION_NAME,
    Collection,
    CollectionItem,
)
from app.models.inspiration import Inspiration, NOT_DELETED
from app.services.inspiration_query import (
    build_filters_from_query_json,
    inspiration_load_options,
)

logger = logging.getLogger(__name__)


def _load_query_json(collection: Collection) -> dict:
    """解析智能合集的 query_json，损坏的 JSON 按空条件处理（向前兼容）。"""
    try:
        data = json.loads(collection.query_json or "")
    except (TypeError, ValueError) as exc:
        logger.debug("_load_query_json: 忽略异常（预期降级）：%s", exc)
        return {}
    return data if isinstance(data, dict) else {}


def _is_manual_root(collection: Collection) -> bool:
    """是否「系统入库手动收藏」一级节点（只能自动同步，不能编辑/固化/删除）。"""
    return collection.parent_id is None and collection.name == MANUAL_ROOT_COLLECTION_NAME


def _guard_manual_root(collection: Collection, action: str) -> None:
    """系统收藏根为结构性不变量：任何改动入口都返回 400，前端另隐藏按钮。"""
    if _is_manual_root(collection):
        raise HTTPException(
            status_code=400,
            detail=(f"「{MANUAL_ROOT_COLLECTION_NAME}」是系统收藏根，会随收藏按钮自动同步，不允许{action}"),
        )


def _smart_content_conditions(collection: Collection) -> list[ColumnElement[bool]]:
    """智能合集内容条件（半智能为「规则匹配 ∪ 实体成员」）。

    **不要依赖 build_filters_from_query_json 的返回顺序**：外层显式 and NOT_DELETED，
    规则条件整体作为 OR 的一侧，成员子查询作为另一侧——未来给规则函数加前置条件
    也不会把垃圾桶排除弄丢。
    """
    filters = build_filters_from_query_json(_load_query_json(collection))
    if not collection.semi_manual:
        return filters
    member_ids = select(CollectionItem.inspiration_id).where(CollectionItem.collection_id == collection.id)
    return [NOT_DELETED, or_(and_(*filters), Inspiration.id.in_(member_ids))]


def _smart_base_query(collection: Collection):
    """构建智能合集的动态求值查询（含标签/博主/模特预加载与垃圾桶排除）。"""
    return (
        select(Inspiration)
        .options(
            *inspiration_load_options(),
        )
        .where(*_smart_content_conditions(collection))
    )


def content_id_query(collection: Collection) -> Select:
    """合集内容 ID 查询（只需要 ID 时用：避免加载 ORM 与标签/人物预加载）。

    - 手动合集：成员按 position 顺序；
    - 智能/半智能：规则（半智能为并集）按默认的「最新在前」排序。
    """
    if collection.query_json is None:
        return (
            select(CollectionItem.inspiration_id)
            .join(Inspiration, Inspiration.id == CollectionItem.inspiration_id)
            .where(
                CollectionItem.collection_id == collection.id,
                NOT_DELETED,
            )
            .order_by(CollectionItem.position.asc(), CollectionItem.added_at.asc())
        )
    return (
        select(Inspiration.id)
        .where(*_smart_content_conditions(collection))
        .order_by(Inspiration.created_at.desc(), Inspiration.id.desc())
    )


async def evaluate_smart_collection(
    db: AsyncSession, collection: Collection, page: int = 1, size: int | None = None
) -> tuple[list[Inspiration], int]:
    """对智能合集动态求值，返回（素材列表, 总数）。

    排序与素材库默认一致（上传时间倒序）；size 为 None 时返回全量
    （固化用），否则分页。

    手动合集调用本函数返回 400：它的内容来自 collection_items，不存在「按条件求值」；
    若静默按空条件求值，会把**全库素材**当成该合集内容返回（固化时尤其危险）。
    """
    if collection.query_json is None:
        raise HTTPException(status_code=400, detail="该合集是手动合集，不支持按条件求值")
    query = _smart_base_query(collection).order_by(Inspiration.created_at.desc(), Inspiration.id.desc())
    total = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar() or 0
    if size is not None:
        query = query.offset((page - 1) * size).limit(size)
    result = await db.execute(query)
    return result.unique().scalars().all(), total


def _manual_content_query(collection_id: int):
    """构建手动合集内容查询：成员按 position 升序，排除垃圾桶素材。"""
    return (
        select(Inspiration)
        .options(
            *inspiration_load_options(),
        )
        .join(CollectionItem, CollectionItem.inspiration_id == Inspiration.id)
        .where(
            CollectionItem.collection_id == collection_id,
            NOT_DELETED,
        )
        .order_by(CollectionItem.position.asc(), CollectionItem.added_at.asc())
    )


async def get_collection(db: AsyncSession, collection_id: int) -> Collection:
    """按 ID 获取合集，不存在抛出 404。"""
    collection = await db.get(Collection, collection_id)
    if not collection:
        raise HTTPException(status_code=404, detail="合集未找到")
    return collection


async def _require_manual(collection: Collection) -> None:
    """**仅手动合集**可用的操作（排序、移动/复制/合并）守卫。

    半智能虽然可装成员，但这些操作依赖纯手动语义，同样拒绝；提示只让用户
    固化为手动合集（说「转半智能」是错的）。
    """
    if collection.query_json is not None:
        raise HTTPException(
            status_code=400,
            detail="该操作仅支持手动合集；智能/半智能合集请先固化为手动合集",
        )


async def _require_materializable(collection: Collection, action: str = "该操作") -> None:
    """允许手动合集与半智能合集：两者都有实体成员（半智能是「规则 ∪ 成员」）。

    纯智能合集没有实体成员，仍返回 400，提示先转半智能或固化。
    """
    if collection.query_json is not None and not collection.semi_manual:
        raise HTTPException(
            status_code=400,
            detail=f"智能合集不支持{action}，请先转为半智能或固化（solidify）为手动合集",
        )


async def _require_transferable(db: AsyncSession, collection: Collection, *, role: str) -> None:
    """校验「可参与移动/复制/合并的普通手动合集」。

    P1 口径（2026-11-19）：只允许**用户自建手动合集**参与：
    - 手动（``query_json IS NULL``，智能合集先固化）；
    - 非系统收藏根（「系统入库手动收藏」是自动同步节点）；
    - 非自动维护（``auto_source IS NULL``，抖音收藏夹由 f2 维护，不能手工搬入/搬出）；
    - 非分类节点（没有子收藏夹，见 :func:`_require_container`）。
    """
    await _require_manual(collection)
    _guard_manual_root(collection, f"作为{role}")
    if collection.auto_source is not None:
        raise HTTPException(
            status_code=400,
            detail=f"「{collection.name}」是自动维护的收藏夹，不能作为{role}",
        )
    await _require_container(db, collection)


async def _child_count(db: AsyncSession, collection_id: int) -> int:
    """直接子收藏夹数。"""
    return int(
        (
            await db.execute(
                select(func.count()).select_from(Collection).where(Collection.parent_id == collection_id)
            )
        ).scalar()
        or 0
    )


async def _require_container(db: AsyncSession, collection: Collection) -> None:
    """校验「这个合集能直接装素材」——分类节点不能，返回 400。

    分类节点的定义（两条取或）：

    - **同步维护的一级节点**（``auto_source`` 非空且没有父）：例如「抖音入库自动
      收藏」，它是纯分类节点，素材由同步归位到它的子收藏夹。注意**只拦一级**：
      ``auto_source`` 的二级（各抖音收藏夹、未分类收藏）正是装素材的地方；
    - **已经有子收藏夹的节点**：一旦下面挂了子夹，它就是分类节点（前端也只给它渲染
      收藏夹卡片、不渲染素材网格）——往里加素材等于加到一个看不见的地方。

    用户口径：「一级收藏夹应该是不允许有素材收藏添加进来的」。这条规则必须落在
    服务层：前端隐藏按钮只是体验，规则由后端守住。
    """
    if collection.parent_id is None and collection.auto_source is not None:
        raise HTTPException(
            status_code=400,
            detail=(
                f"「{collection.name}」是同步自动维护的一级分类节点，"
                "素材由同步归位到它下面的子收藏夹，不能直接加入"
            ),
        )
    if await _child_count(db, collection.id) > 0:
        raise HTTPException(
            status_code=400,
            detail=(f"「{collection.name}」下面已经有子收藏夹，它是分类节点，素材请放进子收藏夹"),
        )


async def _name_taken(
    db: AsyncSession,
    name: str,
    exclude_id: int | None = None,
    parent_id: int | None = None,
) -> bool:
    """检查**同层**是否已有同名合集（重名 409）。

    为什么按层判定：抖音收藏夹名（二级）与用户自建合集（一级）本来就可能同名
    （例如都叫「穿搭」），全局唯一会让二级夹建不出来。
    """
    query = select(Collection.id).where(Collection.name == name)
    query = (
        query.where(Collection.parent_id.is_(None))
        if parent_id is None
        else query.where(Collection.parent_id == parent_id)
    )
    if exclude_id is not None:
        query = query.where(Collection.id != exclude_id)
    return (await db.execute(query)).scalar() is not None


async def _validate_parent(db: AsyncSession, parent_id: int | None) -> Collection | None:
    """校验父合集合法：存在、且本身是一级（最多两级）。返回父对象或 None。"""
    if parent_id is None:
        return None
    parent = await db.get(Collection, parent_id)
    if not parent:
        raise HTTPException(status_code=404, detail="父收藏夹未找到")
    if parent.parent_id is not None:
        raise HTTPException(status_code=400, detail="收藏夹最多两级，不能挂在二级之下")
    return parent
