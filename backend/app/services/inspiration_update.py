"""灵感素材更新：单条字段更新、批量元数据更新、批量收藏。"""

from fastapi import HTTPException
from sqlalchemy import case, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inspiration import (
    FavoriteEvent,
    Inspiration,
    NOT_DELETED,
    utcnow,
)
from app.schemas.inspiration import SOURCE_TYPES, InspirationUpdate
from app.services.inspiration_query import inspiration_load_options

# 收藏事件来源（favorite_events.source）：
# web = 单条 PATCH；batch = 批量收藏/批量编辑；api = 其它程序入口；legacy = 迁移回填
FAVORITE_SOURCE_WEB = "web"
FAVORITE_SOURCE_BATCH = "batch"


def _record_favorite_change(
    db: AsyncSession,
    inspiration: Inspiration,
    is_favorite: bool,
    *,
    source: str,
) -> bool:
    """按**真实状态变化**维护 is_favorite / favorited_at 并写一条收藏事件。

    幂等：已收藏再收藏、未收藏再取消都不写事件、不动时间，返回 False。
    只加对象、不 commit（由调用方统一提交，保证「状态 + 事件」同事务）。

    Args:
        db: 数据库会话。
        inspiration: 素材 ORM 对象（须已有 id）。
        is_favorite: 目标收藏状态。
        source: 事件来源（web/batch/api）。

    Returns:
        是否发生了真实状态变化。
    """
    current = bool(inspiration.is_favorite)
    if current == is_favorite:
        return False
    if is_favorite:
        inspiration.is_favorite = True
        inspiration.favorited_at = utcnow()
        action = "favorite"
    else:
        inspiration.is_favorite = False
        inspiration.favorited_at = None
        action = "unfavorite"
    db.add(
        FavoriteEvent(
            inspiration_id=inspiration.id,
            action=action,
            source=source,
        )
    )
    return True


async def update_inspiration(
    db: AsyncSession,
    inspiration_id: str,
    data: InspirationUpdate,
) -> Inspiration:
    """更新灵感（收藏状态、作者等部分字段），不存在则抛出 404。"""
    result = await db.execute(
        select(Inspiration)
        .options(
            *inspiration_load_options(),
        )
        .where(Inspiration.id == inspiration_id)
    )
    inspiration = result.unique().scalar_one_or_none()
    if not inspiration:
        raise HTTPException(status_code=404, detail="灵感素材未找到")
    # 2026-11-12 收藏审查：垃圾桶素材不参与收藏（收藏合集查询排除垃圾桶，
    # 允许收藏会出现「收藏成功但合集里看不到」的误导）
    if data.is_favorite is not None and inspiration.deleted_at is not None:
        raise HTTPException(
            status_code=400,
            detail="垃圾桶中的素材不能收藏，请先恢复素材",
        )

    if data.is_favorite is not None:
        # 收藏状态变化才写 favorited_at 与事件（单条接口来源 web）
        _record_favorite_change(
            db, inspiration, data.is_favorite, source=FAVORITE_SOURCE_WEB
        )
    if data.rating is not None:
        inspiration.rating = data.rating
    if data.source_author is not None:
        inspiration.source_author = data.source_author
    if data.quality_status is not None:
        # 人工复核翻案：修改审核状态，同时处理原因
        inspiration.quality_status = data.quality_status
        # 人工改质量状态 → 记来源，供随机复审判断「不得覆盖人工判定」
        inspiration.quality_reviewed_by = "human"
        if data.quality_status in ("approved", "pending"):
            inspiration.quality_reason = None
            # 结构化原因码必须一起清：只清自由文本会让「按原因码筛选/统计」
            # 继续把这条已通过（或待审）的素材算成被拒项
            inspiration.quality_reason_code = None
        else:
            # rejected：显式传入的原因优先；未传时清空旧原因，避免
            # 「旧拒绝原因张冠李戴」（如上一轮 rejected 的原因残留到新一轮）
            inspiration.quality_reason = data.quality_reason
            # 人工拒绝没有结构化原因码（请求体不带该字段），旧码同样不能留
            inspiration.quality_reason_code = None

    if data.is_ai_generated is not None:
        # 人工复核翻案：标记或取消「疑似 AI」标记。
        # 例外：本地出图（source_type='generated'）是确定的 AI 生成，不允许翻成非 AI
        # （与质量审核、批量翻案同一条铁律）：显式传 False 也保持/钉为 True，
        # 避免历史非法数据（generated + 非 AI）在人工翻案时被继续保留。
        if inspiration.source_type == "generated":
            inspiration.is_ai_generated = True
        else:
            inspiration.is_ai_generated = data.is_ai_generated
    if data.is_pornographic is not None:
        inspiration.is_pornographic = data.is_pornographic

    await db.flush()
    await db.refresh(inspiration)
    return inspiration


async def batch_favorite_inspirations(
    db: AsyncSession,
    inspiration_ids: list[str],
    is_favorite: bool,
) -> int:
    """批量设置素材收藏状态，返回**实际发生状态变化**的行数。

    仅作用于未删除素材；已删除/不存在的 ID 被静默忽略。先按 dict 保序去重，
    避免重复 ID 撑大 IN 列表（前端全选 + 手动追加时可能出现重复）。
    只有真实变化才写 favorited_at 与 favorite_events（重复收藏/取消幂等），
    事件 source=batch。
    """
    unique_ids = list(dict.fromkeys(inspiration_ids))
    if not unique_ids:
        return 0
    rows = (
        await db.execute(
            select(Inspiration).where(
                Inspiration.id.in_(unique_ids), NOT_DELETED
            )
        )
    ).unique().scalars().all()
    changed = 0
    for inspiration in rows:
        if _record_favorite_change(
            db, inspiration, is_favorite, source=FAVORITE_SOURCE_BATCH
        ):
            changed += 1
    if changed:
        await db.commit()
    return changed


async def batch_update_inspirations(
    db: AsyncSession,
    inspiration_ids: list[str],
    *,
    source_type: str | None = None,
    is_favorite: bool | None = None,
    rating: int | None = None,
    quality_status: str | None = None,
    is_ai_generated: bool | None = None,
    is_pornographic: bool | None = None,
) -> dict[str, int]:
    """批量编辑素材元数据，仅更新显式提供的字段。

    返回 ``{"updated": n, "favorite_changed": m}``：

    - ``updated``：本次生效的素材条数——只带收藏时是**真实翻转**条数（幂等重复
      操作返回 0）；带其它字段时是命中的未删除素材数（整批 UPDATE 生效）。
    - ``favorite_changed``：其中收藏状态真实翻转的条数（不带 is_favorite 时为 0）。
      两个数分开返回，避免「同时改收藏与其它字段」时把命中数当成收藏变化数。

    审核状态翻案为 approved/pending 时清空拒绝原因（与单条更新语义一致）。
    """
    if source_type is not None and source_type not in SOURCE_TYPES:
        raise HTTPException(status_code=400, detail=f"来源类型非法: {source_type!r}")
    values: dict = {"updated_at": utcnow()}
    if source_type == "generated":
        # 本地出图是确定的 AI 生成：把来源改为 generated 时，不变量要求
        # is_ai_generated 必须为 True。不能靠下方按「旧 source_type」求值的 CASE
        # （旧行还不是 generated），也不能被显式 is_ai_generated=False 覆盖。
        values["source_type"] = source_type
        values["is_ai_generated"] = True
    else:
        if source_type is not None:
            values["source_type"] = source_type
        if is_ai_generated is not None:
            if is_ai_generated:
                values["is_ai_generated"] = True
            else:
                # 本地出图是确定的 AI 生成，批量编辑也不能把它翻成非 AI：
                # 传 False 时用 CASE 把（旧）generated 行钉死为 True，其余行照常置 False。
                values["is_ai_generated"] = case(
                    (Inspiration.source_type == "generated", True), else_=False
                )
    if rating is not None:
        values["rating"] = rating
    if quality_status is not None:
        values["quality_status"] = quality_status
        # 人工（含批量）改质量状态 → 记来源
        values["quality_reviewed_by"] = "human"
        # 与单条更新语义一致：翻案为 approved/pending 清空原因；
        # rejected 时本函数无原因参数，一并清空旧原因避免张冠李戴。
        # 结构化原因码同理必须一起清，否则按原因码筛选时已通过的素材仍会被算成被拒项。
        values["quality_reason"] = None
        values["quality_reason_code"] = None
    if is_pornographic is not None:
        values["is_pornographic"] = is_pornographic

    if len(values) == 1 and is_favorite is None:  # 仅 updated_at，无任何业务字段
        return {"updated": 0, "favorite_changed": 0}

    unique_ids = list(dict.fromkeys(inspiration_ids))
    if not unique_ids:
        return {"updated": 0, "favorite_changed": 0}

    # 收藏必须逐行判断真实变化（才能维护 favorited_at 并写事件），不能无差别 UPDATE
    favorite_changed = 0
    if is_favorite is not None:
        favorite_rows = (
            await db.execute(
                select(Inspiration).where(
                    Inspiration.id.in_(unique_ids), NOT_DELETED
                )
            )
        ).unique().scalars().all()
        for inspiration in favorite_rows:
            if _record_favorite_change(
                db, inspiration, is_favorite, source=FAVORITE_SOURCE_BATCH
            ):
                favorite_changed += 1

    if len(values) == 1:
        # 只有 is_favorite：由上面的逐行逻辑完成，无需再执行整批 UPDATE
        if favorite_changed:
            await db.commit()
        return {"updated": favorite_changed, "favorite_changed": favorite_changed}

    result = await db.execute(
        update(Inspiration)
        .where(Inspiration.id.in_(unique_ids), NOT_DELETED)
        .values(**values)
    )
    await db.commit()
    # 混合场景 updated 是命中行数（整批 UPDATE 生效），收藏真实变化数单独给
    return {"updated": result.rowcount, "favorite_changed": favorite_changed}
