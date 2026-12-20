"""灵感素材查询：列表分页筛选、详情、主色调统计。"""

import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import date, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, case, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, selectinload

from app.config import settings
from app.models.inspiration import (
    AIAnalysisLog,
    Inspiration,
    NOT_DELETED,
    analysis_log_filter,
    latest_analysis_log_subquery,
)
from app.models.person import Blogger, InspirationBlogger, InspirationModel, Model
from app.models.tag import InspirationTag, Tag

logger = logging.getLogger(__name__)

# 主色调统计缓存：key 为 (数据库, 未删除素材数, max(updated_at))。
# 颜色只在分析/裁剪写回时变化，且会更新 updated_at；key 变了才重新解析全表。
_DOMINANT_COLOR_CACHE: dict[tuple[str, int, str], tuple[float, list[dict]]] = {}
_DOMINANT_COLOR_CACHE_TTL = 300.0
_DOMINANT_COLOR_CACHE_TOP = 200


def invalidate_dominant_color_cache() -> None:
    """清空主色调统计缓存（测试/批量改色后调用）。"""
    _DOMINANT_COLOR_CACHE.clear()


_ISO_DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")


def inclusive_date_upper_bound(value: str) -> str:
    """把「截止日期（含当天）」换算成「次日零点」的字符串上界，配合 ``<`` 使用。

    日期选择器给的是 ``YYYY-MM-DD``，而 ``created_at`` 存的是
    ``YYYY-MM-DD HH:MM:SS.ffffff``；直接写 ``created_at <= 'YYYY-MM-DD'``
    按字典序比较会把结束日期当天整天排除（``'2026-11-18 10:00' > '2026-11-18'``）。

    非纯日期入参（已带时间的精确上界）原样返回。所有「截止日期」筛选都必须
    走这里，别各页面自己加一天——加在前端会漏掉其它客户端，也让已保存的
    智能合集条件继续少一天。
    """
    if not _ISO_DATE_ONLY.fullmatch(value):
        return value
    try:
        return (date.fromisoformat(value) + timedelta(days=1)).isoformat()
    except ValueError as exc:
        # 形如 "2026-13-40" 的非法日期：原样返回，让上层按字符串比较（空结果好过 500）
        logger.debug("inclusive_date_upper_bound: 非法日期入参 %r（%s）", value, exc)
        return value


def inspiration_load_options(*, full_analysis_logs: bool = False) -> tuple:
    """素材响应序列化所需的**链式**预加载选项（唯一出处，别再复制）。

    ``analysis_logs`` 默认只取 ``inspiration_to_out`` 推断分析状态所需的列
    （id / log_type / error / apply_tags），避免列表/搜索为每个素材加载全部日志字段；
    详情需要完整日志时传 ``full_analysis_logs=True``。

    为什么必须链式：`inspiration_to_out` 会读关联的**内层实体**——
    `t.tag` / `t.blogger` / `t.model`。模型里 `tags`/`bloggers`/`models` 是
    ``lazy="selectin"``（外层集合自动加载），但内层实体是 ``lazy="raise_on_sql"``：
    只加载外层集合、忘了链式，就会在序列化时当场抛 InvalidRequestError（接口 500）。

    为什么收敛到一处（2026-09-27 事故）：这段链式原先复制了 8 份，其中
    ``vector/similarity.py`` 那份漏了 bloggers/models——候选素材只要带人物关联就崩，
    而前端把 500 静默吞成「暂无相似素材」，排查代价极大。复制粘贴是那次事故的
    结构性原因，所以凡「读素材 → 序列化」的查询一律用它。

    **两处刻意例外**（只喂 ``build_inspiration_text``、从不序列化，故只取标签）：
    ``vector/similarity.py::backfill_all_vectors`` 与
    ``task_runners/vector_backfill.py::_load_window_inspirations``。它们改叫本函数也安全，
    但那会为「整库回填」的每个窗口多两次无关查询——保持现状即可，别再新增第三处手写链。
    """
    analysis_loader = selectinload(Inspiration.analysis_logs)
    if not full_analysis_logs:
        analysis_loader = analysis_loader.load_only(
            AIAnalysisLog.id,
            AIAnalysisLog.inspiration_id,
            AIAnalysisLog.log_type,
            AIAnalysisLog.error,
            AIAnalysisLog.apply_tags,
        )
    # 只取序列化真正用到的列：列表/详情都不需要标签关联的额外字段，
    # 也不要把人物表的完整资料（简介/粉丝数等）拉进来。
    tag_loader = (
        selectinload(Inspiration.tags)
        .options(
            load_only(
                InspirationTag.inspiration_id,
                InspirationTag.tag_id,
                InspirationTag.confidence,
                InspirationTag.source,
            )
        )
        .selectinload(InspirationTag.tag)
        .options(
            load_only(
                Tag.id,
                Tag.name,
                Tag.category,
                Tag.is_legacy,
                Tag.created_at,
            )
        )
    )
    blogger_loader = (
        selectinload(Inspiration.bloggers)
        .options(
            load_only(
                InspirationBlogger.inspiration_id,
                InspirationBlogger.blogger_id,
                InspirationBlogger.confidence,
            )
        )
        .selectinload(InspirationBlogger.blogger)
        .options(
            load_only(Blogger.id, Blogger.name, Blogger.platform, Blogger.avatar_path)
        )
    )
    model_loader = (
        selectinload(Inspiration.models)
        .options(
            load_only(
                InspirationModel.inspiration_id,
                InspirationModel.model_id,
                InspirationModel.confidence,
            )
        )
        .selectinload(InspirationModel.model)
        .options(load_only(Model.id, Model.name, Model.platform, Model.avatar_path))
    )
    return (
        tag_loader,
        blogger_loader,
        model_loader,
        analysis_loader,
    )


async def load_inspiration_full(
    db: AsyncSession, inspiration_id: str
) -> Inspiration | None:
    """按 ID 加载素材（预加载标签/博主/模特关系），不存在返回 None。

    供详情 / 垃圾桶移入恢复 / 列表复用，收敛散落的
    「select + selectinload(tags/bloggers/models)」重复块。
    """
    result = await db.execute(
        select(Inspiration)
        .options(*inspiration_load_options())
        .where(Inspiration.id == inspiration_id)
    )
    return result.unique().scalar_one_or_none()


async def load_live_inspirations(
    db: AsyncSession, inspiration_ids: list[str]
) -> dict[str, Inspiration]:
    """批量加载未删除素材（链式预加载），返回 {id: Inspiration}。

    向量搜索命中后一次 IN 查询取回，避免逐条 load_live_inspiration 的 N+1。
    """
    ids = list(dict.fromkeys(i for i in inspiration_ids if i))
    if not ids:
        return {}
    result = await db.execute(
        select(Inspiration)
        .options(*inspiration_load_options())
        .where(Inspiration.id.in_(ids), Inspiration.deleted_at.is_(None))
    )
    return {item.id: item for item in result.unique().scalars().all()}


async def load_live_inspiration(
    db: AsyncSession, inspiration_id: str
) -> Inspiration | None:
    """加载**未删除**的素材（含链式关联预加载）；不存在或在垃圾桶时返回 None。

    与 :func:`load_inspiration_full` 的差别只有 ``deleted_at IS NULL`` 这一条：相似推荐与
    以图搜图都不该把垃圾桶素材当候选，也不该给垃圾桶里的素材出推荐。

    此前这段在两个模块里各写了一份同名同义的 ``_load_inspiration``
    （``routers/search.py`` 与 ``services/vector/similarity.py``）——其中一份漏了 bloggers/models
    的链式预加载，正是 2026-09-27「某素材没有相似推荐」那起 500 的结构性原因。
    """
    result = await db.execute(
        select(Inspiration)
        .options(*inspiration_load_options())
        .where(
            Inspiration.id == inspiration_id,
            Inspiration.deleted_at.is_(None),
        )
    )
    return result.unique().scalar_one_or_none()


RATING_SORTS = ("rating", "rating_asc", "unrated_first")


def rating_sort_clauses(sort: str) -> list[ColumnElement]:
    """评分排序的稳定排序子句（2026-11-12 评分方案 §4.4）。

    - ``rating``：评分高→低；
    - ``rating_asc``：仅已评分，评分低→高；
    - ``unrated_first``：未评分优先，再按创建时间倒序。

    所有分支都追加 ``created_at DESC, id DESC`` 作为 tie-breaker，避免同分素材
    在翻页时出现重复/漏图；index 见 ``ix_inspirations_active_rating_created``。
    """
    tie_breakers = [Inspiration.created_at.desc(), Inspiration.id.desc()]
    if sort == "rating":
        return [Inspiration.rating.desc(), *tie_breakers]
    if sort == "rating_asc":
        return [Inspiration.rating.asc(), *tie_breakers]
    if sort == "unrated_first":
        # 历史数据 rating 可能为 NULL，不能只把 0 当未评分
        return [
            case(
                (
                    or_(
                        Inspiration.rating.is_(None),
                        Inspiration.rating == 0,
                    ),
                    0,
                ),
                else_=1,
            ).asc(),
            *tie_breakers,
        ]
    return []


def rating_sort_filter(sort: str) -> ColumnElement[bool] | None:
    """评分排序附带的筛选条件：``rating_asc`` 只排已评分（§4.3 方案 C）。"""
    return Inspiration.rating > 0 if sort == "rating_asc" else None


def build_inspiration_filters(
    *,
    source_type: str | None = None,
    is_favorite: bool | None = None,
    media_type: str | None = None,
    analysis_status: str | None = None,
    tag_status: str | None = None,
    quality_status: str | None = None,
    quality_reason_code: str | None = None,
    is_ai_generated: bool | None = None,
    ai_suspected: bool | None = None,
    include_tags: list[str] | None = None,
    exclude_tags: list[str] | None = None,
    tag_mode: str = "AND",
    keyword: str | None = None,
    dominant_color: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    ids: list[str] | None = None,
    generation_run_id: int | None = None,
    rating_min: int | None = None,
    unrated: bool = False,
) -> list[ColumnElement[bool]]:
    """素材列表/搜索共用的筛选条件（唯一出处）。

    只返回 WHERE 条件，不负责排序、分页、预加载。``list_inspirations`` 与
    ``/api/search`` 必须都走这里，避免复制后只修一边（2026-11 已发生多次）。
    """
    conditions: list[ColumnElement[bool]] = [NOT_DELETED]

    if ids:
        conditions.append(Inspiration.id.in_(ids))
    if generation_run_id is not None:
        conditions.append(Inspiration.generation_run_id == generation_run_id)
    if source_type:
        conditions.append(Inspiration.source_type == source_type)
    if is_favorite is not None:
        conditions.append(Inspiration.is_favorite == is_favorite)
    if media_type:
        conditions.append(Inspiration.media_type == media_type)
    if quality_reason_code:
        conditions.append(Inspiration.quality_reason_code == quality_reason_code)
    if quality_status:
        conditions.append(
            func.coalesce(Inspiration.quality_status, "pending") == quality_status
        )
    if is_ai_generated is not None:
        conditions.append(Inspiration.is_ai_generated == is_ai_generated)
    if ai_suspected is not None:
        cond = and_(
            Inspiration.is_ai_generated.is_(True),
            Inspiration.source_type != "generated",
        )
        conditions.append(cond if ai_suspected else not_(cond))
    if rating_min is not None and rating_min > 0:
        conditions.append(Inspiration.rating >= rating_min)
    if unrated:
        conditions.append(
            or_(Inspiration.rating.is_(None), Inspiration.rating == 0)
        )
    if dominant_color:
        color_needle = f'"{dominant_color.lower()}"'
        conditions.append(
            func.lower(Inspiration.dominant_colors).contains(
                color_needle, autoescape=True
            )
        )
    if date_from:
        conditions.append(Inspiration.created_at >= date_from)
    if date_to:
        conditions.append(
            Inspiration.created_at < inclusive_date_upper_bound(date_to)
        )

    if keyword:
        matching_tag_ids = (
            select(InspirationTag.inspiration_id)
            .join(Tag, InspirationTag.tag_id == Tag.id)
            .where(Tag.name.contains(keyword, autoescape=True))
        )
        conditions.append(
            or_(
                Inspiration.source_author.contains(keyword, autoescape=True),
                Inspiration.file_path.contains(keyword, autoescape=True),
                Inspiration.id.in_(matching_tag_ids),
            )
        )

    clean_include = list(
        dict.fromkeys(tag.strip() for tag in (include_tags or []) if tag and tag.strip())
    )
    if clean_include:
        if tag_mode.upper() == "OR":
            conditions.append(
                Inspiration.id.in_(
                    select(InspirationTag.inspiration_id)
                    .join(Tag, InspirationTag.tag_id == Tag.id)
                    .where(Tag.name.in_(clean_include))
                )
            )
        else:
            # AND：不存在的标签自然得到空集合；不能先过滤掉未知标签后放宽
            for name in clean_include:
                conditions.append(
                    Inspiration.id.in_(
                        select(InspirationTag.inspiration_id)
                        .join(Tag, InspirationTag.tag_id == Tag.id)
                        .where(Tag.name == name)
                    )
                )

    clean_exclude = list(
        dict.fromkeys(tag.strip() for tag in (exclude_tags or []) if tag and tag.strip())
    )
    if clean_exclude:
        conditions.append(
            ~Inspiration.id.in_(
                select(InspirationTag.inspiration_id)
                .join(Tag, InspirationTag.tag_id == Tag.id)
                .where(Tag.name.in_(clean_exclude))
            )
        )

    if analysis_status in ("done", "error", "pending"):
        # 与「未分析」队列/批量跳过口径对齐：只有真正把标签应用到素材的成功日志
        # （apply_tags=True 或旧数据 NULL）才算 done；组合分析（apply_tags=False）
        # 只写日志不改素材，不能把素材标成已分析。
        applied_success_ids = (
            select(AIAnalysisLog.inspiration_id)
            .where(
                analysis_log_filter(),
                or_(AIAnalysisLog.error.is_(None), AIAnalysisLog.error == ""),
                or_(
                    AIAnalysisLog.apply_tags.is_(None),
                    AIAnalysisLog.apply_tags.is_(True),
                ),
            )
            .distinct()
        )
        # 失败判定同样只看已应用日志：组合分析（apply_tags=False）的失败不应把
        # 素材标成分析失败；最新一条已应用日志成功/失败决定 error，但任意一次
        # 已应用成功仍优先（与 inspiration_to_out.analysis_status 同口径）。
        latest = latest_analysis_log_subquery(applied_only=True)
        failed_ids = (
            select(AIAnalysisLog.inspiration_id)
            .join(
                latest,
                (AIAnalysisLog.inspiration_id == latest.c.inspiration_id)
                & (AIAnalysisLog.id == latest.c.max_id),
            )
            .where(
                analysis_log_filter(),
                AIAnalysisLog.error.isnot(None),
                AIAnalysisLog.error != "",
                AIAnalysisLog.inspiration_id.notin_(applied_success_ids),
            )
            .distinct()
        )
        if analysis_status == "done":
            conditions.append(Inspiration.id.in_(applied_success_ids))
        elif analysis_status == "error":
            conditions.append(Inspiration.id.notin_(applied_success_ids))
            conditions.append(Inspiration.id.in_(failed_ids))
        else:
            conditions.append(Inspiration.id.notin_(applied_success_ids))
            conditions.append(Inspiration.id.notin_(failed_ids))

    if tag_status == "tagged":
        conditions.append(
            Inspiration.id.in_(select(InspirationTag.inspiration_id).distinct())
        )
    elif tag_status == "untagged":
        conditions.append(
            Inspiration.id.notin_(select(InspirationTag.inspiration_id).distinct())
        )

    return conditions


async def list_inspirations(
    db: AsyncSession,
    page: int = 1,
    size: int = 50,
    source_type: str | None = None,
    is_favorite: bool | None = None,
    media_type: str | None = None,
    analysis_status: str | None = None,  # done | pending | error
    tag_status: str | None = None,        # tagged | untagged
    quality_status: str | None = None,    # pending | approved | rejected
    quality_reason_code: str | None = None,  # 结构化拒绝原因（not_outfit/single_item/...）
    is_ai_generated: bool | None = None,  # 标记了 AI 生成（含本地出图）
    ai_suspected: bool | None = None,     # 仅「疑似 AI」：标记为真但不是本地出图
    include_tags: list[str] | None = None,  # 需同时包含的标签名（AND 语义）
    dominant_color: str | None = None,      # 主色调（hex 子串匹配）
    date_from: str | None = None,           # 上传日期下限（ISO 日期）
    date_to: str | None = None,             # 上传日期上限（ISO 日期）
    ids: list[str] | None = None,           # 精确 ID 过滤（定位跳转用，与其他筛选条件叠加）
    generation_run_id: int | None = None,   # 只看某出图批次入库的素材
    rating_min: int | None = None,          # 评分下限（评分 >= 该值，0 表示未评分也通过）
    unrated: bool = False,                  # 仅未评分（rating 为空或 0）
    sort: str = "newest",
    random_seed: str | None = None,         # 随机排序种子：同一 seed 下分页顺序稳定
) -> tuple[list[Inspiration], int]:
    """分页查询灵感列表，支持多维筛选和排序。

    参数:
        ids: 非空时仅返回这些 ID 的素材（用于「定位跳转」精确展示）
            ；与其余筛选条件为叠加（AND）关系，已删除素材始终排除。
        random_seed: ``sort=random`` 时提供则按 ``sha256(seed:id)`` 排序，
            同一 seed 翻页/详情上下文看到相同顺序；未提供保留每次随机行为。

    返回:
        (素材列表, 总数)
    """
    conditions = build_inspiration_filters(
        source_type=source_type,
        is_favorite=is_favorite,
        media_type=media_type,
        analysis_status=analysis_status,
        tag_status=tag_status,
        quality_status=quality_status,
        quality_reason_code=quality_reason_code,
        is_ai_generated=is_ai_generated,
        ai_suspected=ai_suspected,
        include_tags=include_tags,
        dominant_color=dominant_color,
        date_from=date_from,
        date_to=date_to,
        ids=ids,
        generation_run_id=generation_run_id,
        rating_min=rating_min,
        unrated=unrated,
    )
    query = (
        select(Inspiration)
        .options(*inspiration_load_options())
        .where(*conditions)
    )

    # 评分排序口径：rating_asc 只排已评分；其余评分排序包含未评分。
    if sort == "rating_asc":
        rated_filter = rating_sort_filter(sort)
        if rated_filter is not None:
            query = query.where(rated_filter)

    # 先统计总数，再做 ORDER BY/JOIN：count 子查询里不应白算排序、tag_count
    # 聚合或 random()。
    if sort != "largest":
        total = (
            await db.execute(select(func.count()).select_from(query.subquery()))
        ).scalar() or 0

    # 带上种子的随机排序：按稳定哈希排序后再分页，避免每次请求重新 random()
    # 导致翻页/详情上下文的重复与漏项（个人库取全量 ID 做哈希排序可接受）。
    if sort == "random" and random_seed:
        seeded_rows = (
            await db.execute(select(Inspiration.id).where(*conditions))
        ).scalars().all()
        ranks = {
            insp_id: hashlib.sha256(f"{random_seed}:{insp_id}".encode()).digest()
            for insp_id in seeded_rows
        }
        ordered_ids = sorted(seeded_rows, key=ranks.__getitem__)
        page_ids = ordered_ids[(page - 1) * size : page * size]
        if not page_ids:
            return [], total
        result = await db.execute(query.where(Inspiration.id.in_(page_ids)))
        by_id = {item.id: item for item in result.unique().scalars().all()}
        return [by_id[insp_id] for insp_id in page_ids if insp_id in by_id], total

    # 排序
    sort_map = {
        "newest": (Inspiration.created_at.desc(), Inspiration.id.desc()),
        "oldest": (Inspiration.created_at.asc(), Inspiration.id.asc()),
        "updated": (Inspiration.updated_at.desc(), Inspiration.id.desc()),
        # 未提供种子时每次请求重新随机；前端随机模式会传 random_seed 保持翻页稳定
        "random": (func.random(),),
    }

    # largest 排序：SQLite 无法按磁盘文件大小排序，改为取全量 (id, file_path)
    # 在 Python 中按文件实际大小降序取本页（个人库规模可接受）。
    # 注意：须先统计总数，再按大小排序取页内 ID，最后回查对象并恢复页内顺序。
    if sort == "largest":
        total = (
            await db.execute(select(func.count()).select_from(query.subquery()))
        ).scalar() or 0

        # 复用与主查询完全一致的筛选条件（含 NOT_DELETED 与用户筛选），
        # 否则取出的 size_rows 与筛选结果错位，导致翻页错乱/空页
        where_clause = query.whereclause
        size_query = select(
            Inspiration.id, Inspiration.file_path, Inspiration.file_size
        ).order_by(Inspiration.id)
        if where_clause is not None:
            size_query = size_query.where(where_clause)
        size_rows = (await db.execute(size_query)).all()

        def _file_size(row: Any) -> int:
            """返回素材文件字节数：优先入库时记录的大小，历史 NULL 行再 stat。"""
            if row[2] is not None:
                return int(row[2])
            if not row[1]:
                return 0
            try:
                return (settings.storage_root / row[1]).stat().st_size
            except OSError as exc:
                # 文件缺失/无权限按 0；stat 本身已包含存在性判断，不再 exists()
                logger.debug("_file_size: 忽略异常（预期降级）：%s", exc)
                return 0

        def _sort_by_size() -> list[str]:
            """按文件实际大小降序取页内 ID（同步 stat 为阻塞 I/O，线程池执行）。"""
            ordered = sorted(
                size_rows,
                # 同大小（尤缺失文件都为 0）按 id 倒序，保证翻页稳定
                key=lambda r: (_file_size(r), r[0]),
                reverse=True,
            )
            return [r[0] for r in ordered[(page - 1) * size : page * size]]

        page_ids = await asyncio.to_thread(_sort_by_size)

        if not page_ids:
            return [], total

        result = await db.execute(query.where(Inspiration.id.in_(page_ids)))
        inspirations = result.unique().scalars().all()
        # 恢复按文件大小的页内顺序（in_ 查询不保证顺序）
        id_order = {insp_id: idx for idx, insp_id in enumerate(page_ids)}
        inspirations = sorted(inspirations, key=lambda i: id_order.get(i.id, 0))
        return inspirations, total

    # 按标签数量降序：标签丰富的素材排前（并列时按创建时间倒序保持稳定）
    if sort == "tag_count":
        tag_count_sub = (
            select(
                InspirationTag.inspiration_id,
                func.count(InspirationTag.tag_id).label("cnt"),
            )
            .group_by(InspirationTag.inspiration_id)
            .subquery()
        )
        query = query.outerjoin(
            tag_count_sub, Inspiration.id == tag_count_sub.c.inspiration_id
        ).order_by(
            func.coalesce(tag_count_sub.c.cnt, 0).desc(),
            Inspiration.created_at.desc(),
            Inspiration.id.desc(),
        )
    elif sort == "favorite_time":
        # 收藏时间倒序（最近收藏在前；未收藏 / 历史无收藏时间的排最后）。
        # 供收藏中心与「按收藏时间」列表使用，索引见 ix_inspirations_favorite_time。
        query = query.order_by(
            case((Inspiration.favorited_at.is_(None), 1), else_=0).asc(),
            Inspiration.favorited_at.desc(),
            Inspiration.id.desc(),
        )
    elif sort in RATING_SORTS:
        query = query.order_by(*rating_sort_clauses(sort))
    else:
        query = query.order_by(
            *sort_map.get(sort, sort_map["newest"])
        )

    # 分页
    query = query.offset((page - 1) * size).limit(size)
    result = await db.execute(query)
    inspirations = result.unique().scalars().all()
    return inspirations, total


def build_filters_from_query_json(query_json: dict) -> list[ColumnElement[bool]]:
    """把智能合集的 query_json 翻译为 SQLAlchemy 筛选条件（供合集动态求值复用）。

    复用素材库列表/搜索的同一套筛选口径（关键词：标签名/作者名/文件名；
    标签：AND/OR；评分、日期、来源、媒体类型、收藏），保证「素材库怎么筛、
    合集就怎么算」。字段契约见 docs/features/收藏合集两级结构.md：
    keyword / tag_ids / tag_mode / source_types / media_type /
    is_favorite / min_rating / start_date / end_date；未知键忽略（向前兼容），
    值类型非法的键同样忽略。无条件命中时仅返回「排除垃圾桶」这一条
    （所有合集内容查询一律排除 deleted_at IS NOT NULL 的素材）。
    """
    # 垃圾桶素材一律不在合集内容中出现（手动/智能均排除，恢复后自动重现）
    conditions: list[ColumnElement[bool]] = [NOT_DELETED]
    if not isinstance(query_json, dict):
        return conditions

    # 关键词：标签名 / 作者名 / 文件名（与搜索接口同一口径）
    keyword = query_json.get("keyword")
    if isinstance(keyword, str) and keyword.strip():
        keyword = keyword.strip()
        matching_tag_ids = select(InspirationTag.inspiration_id).join(
            Tag, InspirationTag.tag_id == Tag.id
        ).where(Tag.name.contains(keyword, autoescape=True))
        conditions.append(
            or_(
                Inspiration.source_author.contains(keyword, autoescape=True),
                Inspiration.file_path.contains(keyword, autoescape=True),
                Inspiration.id.in_(matching_tag_ids),
            )
        )

    # 标签：tag_id 存储，AND/OR 两种组合语义（AND：须同时包含所有标签）
    raw_tag_ids = query_json.get("tag_ids")
    tag_ids = (
        [t for t in raw_tag_ids if isinstance(t, int) and not isinstance(t, bool)]
        if isinstance(raw_tag_ids, list)
        else []
    )
    if tag_ids:
        tag_mode = query_json.get("tag_mode")
        if tag_mode not in ("and", "or"):
            tag_mode = "and"
        if tag_mode == "or":
            conditions.append(
                Inspiration.id.in_(
                    select(InspirationTag.inspiration_id).where(
                        InspirationTag.tag_id.in_(tag_ids)
                    )
                )
            )
        else:
            for tag_id in tag_ids:
                conditions.append(
                    Inspiration.id.in_(
                        select(InspirationTag.inspiration_id).where(
                            InspirationTag.tag_id == tag_id
                        )
                    )
                )

    # 来源类型（列表，任一命中）
    source_types = query_json.get("source_types")
    if isinstance(source_types, list) and source_types:
        source_types = [s for s in source_types if isinstance(s, str) and s]
        if source_types:
            conditions.append(Inspiration.source_type.in_(source_types))

    # 媒体类型（image | video）
    media_type = query_json.get("media_type")
    if isinstance(media_type, str) and media_type:
        conditions.append(Inspiration.media_type == media_type)

    # 收藏筛选（true/false，null 忽略）
    is_favorite = query_json.get("is_favorite")
    if isinstance(is_favorite, bool):
        conditions.append(Inspiration.is_favorite == is_favorite)

    # 评分下限（0~5；与素材库 rating >= min_rating 同口径）
    min_rating = query_json.get("min_rating")
    if isinstance(min_rating, int) and not isinstance(min_rating, bool) and 0 < min_rating <= 5:
        conditions.append(Inspiration.rating >= min_rating)

    # 上传日期范围（与素材库 date_from/date_to 同口径）
    start_date = query_json.get("start_date")
    if isinstance(start_date, str) and start_date:
        conditions.append(Inspiration.created_at >= start_date)
    end_date = query_json.get("end_date")
    if isinstance(end_date, str) and end_date:
        # 与素材库 date_to 同口径：截止日含当天（已保存的旧合集条件也随之修正）
        conditions.append(
            Inspiration.created_at < inclusive_date_upper_bound(end_date)
        )

    return conditions


async def list_dominant_colors(db: AsyncSession, limit: int = 30) -> list[dict]:
    """统计库内实际出现的主色调（hex）及其出现次数，供颜色筛选使用。

    从 dominant_colors 的 JSON 数组字符串解析去重计数，仅统计未删除素材。
    全表 JSON 解析代价高：先取 (count, max(updated_at)) 做缓存键，未变化时直接
    复用上次结果；新增/改色会改变 count 或 updated_at，自然失效。
    """
    bind = db.get_bind()
    bind_url = getattr(bind, "url", None)
    db_key = (
        bind_url.render_as_string(hide_password=False)
        if bind_url is not None
        else str(bind)
    )
    meta = (
        await db.execute(
            select(
                func.count(Inspiration.id),
                func.max(Inspiration.updated_at),
            ).where(NOT_DELETED, Inspiration.dominant_colors.isnot(None))
        )
    ).one()
    count, max_updated = int(meta[0] or 0), (
        meta[1].isoformat() if meta[1] is not None else ""
    )
    cache_key = (db_key, count, max_updated)
    now = time.monotonic()
    cached = _DOMINANT_COLOR_CACHE.get(cache_key)
    if cached and now - cached[0] < _DOMINANT_COLOR_CACHE_TTL:
        return cached[1][:limit]

    result = await db.execute(
        select(Inspiration.dominant_colors).where(
            NOT_DELETED, Inspiration.dominant_colors.isnot(None)
        )
    )
    counter: dict[str, int] = {}
    for (raw,) in result.all():
        try:
            colors = json.loads(raw)
        except (TypeError, ValueError) as exc:
            logger.debug("list_dominant_colors: 忽略异常（预期降级）：%s", exc)
            continue
        if isinstance(colors, list):
            for c in colors:
                if isinstance(c, str) and c:
                    normalized = c.lower()
                    counter[normalized] = counter.get(normalized, 0) + 1

    top = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[
        :_DOMINANT_COLOR_CACHE_TOP
    ]
    data = [{"color": c, "count": n} for c, n in top]
    _DOMINANT_COLOR_CACHE[cache_key] = (now, data)
    # 清理过期项，避免频繁变色的库把缓存字典撑大
    if len(_DOMINANT_COLOR_CACHE) > 32:
        _DOMINANT_COLOR_CACHE.clear()
        _DOMINANT_COLOR_CACHE[cache_key] = (now, data)
    return data[:limit]


async def get_inspiration(db: AsyncSession, inspiration_id: str) -> Inspiration:
    """获取单个灵感详情（包含完整标签和分析日志），不存在则抛出 404。"""
    result = await db.execute(
        select(Inspiration)
        .options(*inspiration_load_options(full_analysis_logs=True))
        .where(Inspiration.id == inspiration_id)
    )
    inspiration = result.unique().scalar_one_or_none()
    if not inspiration:
        raise HTTPException(status_code=404, detail="灵感素材未找到")
    return inspiration
