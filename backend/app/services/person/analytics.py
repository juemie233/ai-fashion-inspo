"""人物服务分析/聚合查询 Mixin：风格画像、排行、评分队列与属地/平台统计。"""

from __future__ import annotations

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inspiration import Inspiration
from app.models.tag import InspirationTag, Tag

# 风格画像 top_tags 数量上限
STYLE_PROFILE_TOP_TAGS = 15


class PersonAnalyticsMixin:
    """依赖 PersonServiceBase 提供的 model/link_model/_link_id_col/_to_dict。"""

    async def style_profile(self, db: AsyncSession, person_id: int) -> dict:
        """主体风格画像：聚合其所有有效素材的标签频次/类别分布/时间趋势。"""
        assert self.link_model is not None
        link_model = self.link_model
        link_id = self._link_id_col()

        # 该主体的有效素材 id 子查询
        insp_ids_subq = (
            select(link_model.inspiration_id)
            .join(Inspiration, Inspiration.id == link_model.inspiration_id)
            .where(link_id == person_id, Inspiration.deleted_at.is_(None))
        )

        # top_tags：素材标签聚合
        top_result = await db.execute(
            select(
                Tag.id,
                Tag.name,
                Tag.category,
                func.count().label("cnt"),
            )
            .join(InspirationTag, InspirationTag.tag_id == Tag.id)
            .where(InspirationTag.inspiration_id.in_(insp_ids_subq))
            .group_by(Tag.id)
            .order_by(func.count().desc(), Tag.name.asc())
            .limit(STYLE_PROFILE_TOP_TAGS)
        )
        top_tags = [{"tag_id": r[0], "name": r[1], "category": r[2], "count": r[3]} for r in top_result.all()]

        # by_category：按标签类别聚合
        cat_result = await db.execute(
            select(Tag.category, func.count().label("cnt"))
            .join(InspirationTag, InspirationTag.tag_id == Tag.id)
            .where(InspirationTag.inspiration_id.in_(insp_ids_subq))
            .group_by(Tag.category)
            .order_by(func.count().desc())
        )
        by_category = {r[0]: r[1] for r in cat_result.all()}

        # trend：按素材创建时间月分桶
        trend_result = await db.execute(
            select(
                func.strftime("%Y-%m", Inspiration.created_at).label("bucket"),
                func.count().label("cnt"),
            )
            .join(link_model, link_model.inspiration_id == Inspiration.id)
            .where(link_id == person_id, Inspiration.deleted_at.is_(None))
            .group_by("bucket")
            .order_by("bucket")
        )
        trend = [{"bucket": r[0], "count": r[1]} for r in trend_result.all()]

        return {"top_tags": top_tags, "by_category": by_category, "trend": trend}

    async def top(self, db: AsyncSession, limit: int) -> list[dict]:
        """按素材数倒序返回排行。"""
        assert self.model is not None and self.link_model is not None
        model, link_model = self.model, self.link_model
        link_id = self._link_id_col()
        count_subq = (
            select(
                link_id.label("pid"),
                func.count(link_model.inspiration_id).label("cnt"),
            )
            .join(Inspiration, Inspiration.id == link_model.inspiration_id)
            .where(Inspiration.deleted_at.is_(None))
            .group_by(link_id)
            .subquery()
        )
        result = await db.execute(
            select(model, func.coalesce(count_subq.c.cnt, 0).label("cnt"))
            .outerjoin(count_subq, model.id == count_subq.c.pid)
            .order_by(func.coalesce(count_subq.c.cnt, 0).desc(), model.id.desc())
            .limit(limit)
        )
        return [self._to_dict(p, cnt) for p, cnt in result.all()]

    async def rating_priority(self, db: AsyncSession, limit: int = 200) -> dict:
        """按「已评占比升序」返回有待评分图片素材的人物队列。

        供「人物优先评分」页使用（类似首页随机评分，但按人物排队逐张评）：

        - 只统计**图片**（``media_type=image``）且未删除的素材；
        - 纳入所有**还有未评分图片**的人物（不设素材数门槛）；
        - 已评 = ``rating > 0``；未评 = ``rating`` 为空或 0；
        - 排序（升序）：已评占比 → 已评数 → 图片素材数 → id，让「最缺评分」的排在前面；
        - ``total`` 是符合条件的人物总数（不受 ``limit`` 影响），供前端显示队列规模。

        Returns:
            ``{"items": [{blogger_id, name, platform, avatar_path, image_count,
            rated_count, unrated_count, rating_average, coverage}], "total"}``。
        """
        assert self.model is not None and self.link_model is not None
        model, link_model = self.model, self.link_model
        link_id = self._link_id_col()

        rated_expr = func.sum(case((Inspiration.rating > 0, 1), else_=0))
        unrated_expr = func.sum(
            case(
                (or_(Inspiration.rating.is_(None), Inspiration.rating == 0), 1),
                else_=0,
            )
        )
        rating_sum_expr = func.sum(case((Inspiration.rating > 0, Inspiration.rating), else_=0))
        image_count_expr = func.count(Inspiration.id)
        coverage_expr = rated_expr * 1.0 / func.nullif(image_count_expr, 0)

        grouped = (
            select(
                model.id.label("blogger_id"),
                model.name.label("name"),
                model.platform.label("platform"),
                model.avatar_path.label("avatar_path"),
                image_count_expr.label("image_count"),
                rated_expr.label("rated_count"),
                unrated_expr.label("unrated_count"),
                rating_sum_expr.label("rating_sum"),
            )
            .join(link_model, link_id == model.id)
            .join(Inspiration, Inspiration.id == link_model.inspiration_id)
            .where(
                Inspiration.deleted_at.is_(None),
                Inspiration.media_type == "image",
            )
            .group_by(
                model.id,
                model.name,
                model.platform,
                model.avatar_path,
            )
            .having(unrated_expr > 0)
        )

        total = (await db.execute(select(func.count()).select_from(grouped.subquery()))).scalar() or 0

        rows = (
            await db.execute(
                grouped.order_by(
                    coverage_expr.asc(),
                    rated_expr.asc(),
                    image_count_expr.asc(),
                    model.id.asc(),
                ).limit(limit)
            )
        ).all()

        items: list[dict] = []
        for row in rows:
            image_count = int(row.image_count or 0)
            rated_count = int(row.rated_count or 0)
            items.append(
                {
                    "blogger_id": row.blogger_id,
                    "name": row.name,
                    "platform": row.platform,
                    "avatar_path": row.avatar_path,
                    "image_count": image_count,
                    "rated_count": rated_count,
                    "unrated_count": int(row.unrated_count or 0),
                    "rating_average": (
                        round(float(row.rating_sum) / rated_count, 2) if rated_count else None
                    ),
                    "coverage": (round(rated_count / image_count, 4) if image_count else 0.0),
                }
            )
        return {"items": items, "total": int(total)}

    async def ip_location_stats(self, db: AsyncSession, limit: int = 30) -> dict:
        """按 IP 属地分组统计主体数量（空属地归入「未知」）。

        供人物管理页展示属地分布（如穿搭博主的地域画像）。

        返回:
            {"total": 主体总数, "items": [{"ip_location", "count"}, ...]}
            items 按数量降序、同名按属地排序，最多 limit 条。
        """
        assert self.model is not None
        model = self.model
        total = (await db.execute(select(func.count(model.id)))).scalar() or 0
        result = await db.execute(
            select(
                func.coalesce(model.ip_location, "未知").label("ip"),
                func.count(model.id).label("cnt"),
            )
            .group_by("ip")
            .order_by(func.count(model.id).desc(), "ip")
            .limit(limit)
        )
        items = [{"ip_location": r[0], "count": r[1]} for r in result.all()]
        return {"total": total, "items": items}

    async def platform_stats(self, db: AsyncSession) -> dict:
        """按平台分组统计主体数量（人物管理页顶部统计卡片用）。

        返回:
            {"total": 主体总数, "items": [{"platform", "count"}, ...]}
        """
        assert self.model is not None
        model = self.model
        total = (await db.execute(select(func.count(model.id)))).scalar() or 0
        result = await db.execute(
            select(model.platform, func.count(model.id).label("cnt")).group_by(model.platform)
        )
        items = [{"platform": r[0], "count": r[1]} for r in result.all()]
        return {"total": total, "items": items}

    async def suggest(self, db: AsyncSession, name: str, limit: int = 10) -> list[dict]:
        """按名称模糊匹配主体（用于前端选择去重）。"""
        assert self.model is not None
        result = await db.execute(
            select(self.model)
            .where(self.model.name.contains(name.strip()))
            .order_by(self.model.name.asc())
            .limit(limit)
        )
        return [self._to_dict(p) for p in result.scalars().all()]
