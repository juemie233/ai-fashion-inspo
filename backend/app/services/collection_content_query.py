"""合集内容筛选/排序的查询构造辅助（手动与智能两条路径共用）。"""

from __future__ import annotations

from sqlalchemy import ColumnElement, Select, func, or_, select

from app.models.inspiration import Inspiration
from app.models.tag import InspirationTag, Tag
from app.services.inspiration_query import rating_sort_clauses, rating_sort_filter

# rating / rating_asc
COLLECTION_CONTENT_SORTS = ("manual", "newest", "oldest", "rating", "rating_asc")


def _content_keyword_clause(keyword: str) -> ColumnElement[bool]:
    """合集内容关键词模糊：作者名 / 正文 caption / 标签名（与素材库搜索同风格）。"""
    kw = keyword.strip()
    matching_tag_ids = (
        select(InspirationTag.inspiration_id)
        .join(Tag, InspirationTag.tag_id == Tag.id)
        .where(Tag.name.contains(kw))
    )
    return or_(
        Inspiration.source_author.contains(kw),
        Inspiration.caption.contains(kw),
        Inspiration.id.in_(matching_tag_ids),
    )


def _content_filter_clauses(
    *,
    q: str | None,
    media_type: str | None,
    quality_status: str | None,
    rating_min: int | None,
    is_favorite: bool | None,
) -> list[ColumnElement[bool]]:
    """合集内容的附加筛选条件（手动/智能两条路径共用，口径与素材库列表一致）。"""
    clauses = []
    if q and q.strip():
        clauses.append(_content_keyword_clause(q))
    if media_type:
        clauses.append(Inspiration.media_type == media_type)
    if quality_status:
        clauses.append(func.coalesce(Inspiration.quality_status, "pending") == quality_status)
    if rating_min is not None:
        clauses.append(Inspiration.rating >= rating_min)
    if is_favorite is not None:
        clauses.append(Inspiration.is_favorite == is_favorite)
    return clauses


def _apply_content_sort(query: Select, sort: str) -> Select:
    """应用合集内容排序（只在非 manual 时调用；manual 由 base 查询自带 position 顺序）。"""
    if sort == "newest":
        return query.order_by(Inspiration.created_at.desc(), Inspiration.id.desc())
    if sort == "oldest":
        return query.order_by(Inspiration.created_at.asc(), Inspiration.id.asc())
    if sort in ("rating", "rating_asc"):
        rated_filter = rating_sort_filter(sort)  # rating_asc 只排已评分（同素材库口径）
        if rated_filter is not None:
            query = query.where(rated_filter)
        return query.order_by(*rating_sort_clauses(sort))
    return query
