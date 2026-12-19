"""人物素材查询 Mixin：统计、分页列表、随机素材与作品列表。

从 ``person/base.py`` 抽出；依赖基类的 model/link_model/_link_id_col/_to_dict。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inspiration import Inspiration
from app.utils.time import format_utc


class PersonInspirationQueryMixin:
    """人物素材查询方法集（博主/模特共用）。"""

    async def inspiration_stats(
        self, db: AsyncSession, person_id: int
    ) -> tuple[int, datetime | None, int, int]:
        """详情页聚合：有效素材数、最近入库时间、评分分子/已评数。

        与列表页的素材统计/评分聚合保持同一口径，避免详情头部与列表显示不一致。
        """
        assert self.link_model is not None
        link_model = self.link_model
        link_id = self._link_id_col()
        row = (
            await db.execute(
                select(
                    func.count(link_model.inspiration_id),
                    func.max(Inspiration.created_at),
                    func.coalesce(
                        func.sum(case((Inspiration.rating > 0, Inspiration.rating), else_=0)),
                        0,
                    ),
                    func.coalesce(
                        func.sum(case((Inspiration.rating > 0, 1), else_=0)),
                        0,
                    ),
                )
                .join(Inspiration, Inspiration.id == link_model.inspiration_id)
                .where(
                    link_id == person_id,
                    Inspiration.deleted_at.is_(None),
                )
            )
        ).one()
        return (
            int(row[0] or 0),
            row[1],
            int(row[2] or 0),
            int(row[3] or 0),
        )

    def _inspiration_filter_clauses(self, filters: dict):
        """把素材筛选条件翻译成 SQL 条件列表（人设无关，博主/模特共用）。"""
        from app.models.face import InspirationFaceDetection

        clauses = []
        if filters.get("media_type"):
            clauses.append(Inspiration.media_type == filters["media_type"])
        if filters.get("quality_status"):
            clauses.append(Inspiration.quality_status == filters["quality_status"])
        if filters.get("rating_min"):
            clauses.append(Inspiration.rating >= filters["rating_min"])
        if filters.get("unrated"):
            # 未评分 = rating 为空或 0（与首页随机评分、素材列表的 unrated 筛选同一口径）
            clauses.append(or_(Inspiration.rating.is_(None), Inspiration.rating == 0))
        if filters.get("favorite"):
            clauses.append(Inspiration.is_favorite.is_(True))
        if filters.get("tag_name"):
            from app.models.tag import InspirationTag, Tag

            tag_subq = (
                select(InspirationTag.inspiration_id)
                .join(Tag, Tag.id == InspirationTag.tag_id)
                .where(Tag.name == filters["tag_name"])
            )
            clauses.append(Inspiration.id.in_(tag_subq))
        if filters.get("face_matched"):
            # 基类没有 kind 属性：用关联表外键名推导（blogger_id / model_id）
            person_kind = "blogger" if self.link_id_field == "blogger_id" else "model"
            person_col = (
                InspirationFaceDetection.matched_blogger_id
                if person_kind == "blogger"
                else InspirationFaceDetection.matched_model_id
            )
            # 与「人脸候选」同一口径：只认人工确认过 / 历史单素材结果，排除被标记
            # 「不匹配」的检测——否则筛选会把 AI 候选、甚至复核时否掉的脸也算成已匹配
            face_subq = select(InspirationFaceDetection.inspiration_id).where(
                person_col == filters["person_id"],
                or_(
                    InspirationFaceDetection.match_status.is_(None),
                    InspirationFaceDetection.match_status == "confirmed",
                    InspirationFaceDetection.match_status == "manual",
                ),
                InspirationFaceDetection.match_excluded.is_not(True),
            )
            clauses.append(Inspiration.id.in_(face_subq))
        return clauses

    async def list_inspirations(
        self,
        db: AsyncSession,
        person_id: int,
        page: int,
        size: int,
        sort: str,
        *,
        media_type: str | None = None,
        quality_status: str | None = None,
        tag_name: str | None = None,
        rating_min: int | None = None,
        favorite: bool = False,
        face_matched: bool = False,
    ) -> dict | None:
        """获取主体的素材列表（分页 + 排序 + 筛选）。主体不存在返回 None。

        筛选为什么放在服务层：详情页素材区与「质量构成/标签」入口要共用同一口径，
        前端换筛选条件只需透传参数，不必自己拼多套请求。全部筛选走同一张关联表的
        IN 子查询，避免 join 造成分页重复。
        """
        assert self.model is not None and self.link_model is not None
        model, link_model = self.model, self.link_model
        link_id = self._link_id_col()

        person = await db.get(model, person_id)
        if not person:
            return None

        filters = {
            "person_id": person_id,
            "media_type": media_type,
            "quality_status": quality_status,
            "tag_name": tag_name,
            "rating_min": rating_min,
            "favorite": favorite,
            "face_matched": face_matched,
        }
        extra = self._inspiration_filter_clauses(filters)

        base_where = [link_id == person_id, Inspiration.deleted_at.is_(None), *extra]

        # 统计总数（排除软删除素材 + 筛选条件一致，否则分页分母与列表对不上）
        count_result = await db.execute(
            select(func.count())
            .select_from(link_model)
            .join(Inspiration, Inspiration.id == link_model.inspiration_id)
            .where(*base_where)
        )
        total = count_result.scalar() or 0

        # 分页获取素材 — 只查需要的列，避免 Inspiration 的 selectin 预加载
        stmt = (
            select(
                Inspiration.id,
                Inspiration.file_path,
                Inspiration.thumbnail_path,
                Inspiration.media_type,
                Inspiration.created_at,
                link_model.confidence,
                Inspiration.quality_status,
                Inspiration.rating,
                Inspiration.is_favorite,
                Inspiration.is_pornographic,
            )
            .join(Inspiration, link_model.inspiration_id == Inspiration.id)
            .where(*base_where)
            .order_by(
                link_model.confidence.desc()
                if sort == "confidence"
                else Inspiration.created_at.asc()
                if sort == "oldest"
                else Inspiration.created_at.desc(),
                Inspiration.id.desc() if sort != "oldest" else Inspiration.id.asc(),
            )
            .offset((page - 1) * size)
            .limit(size)
        )
        rows = (await db.execute(stmt)).all()

        items = [
            {
                "inspiration_id": row[0],
                "file_path": row[1],
                "thumbnail_path": row[2],
                "media_type": row[3],
                "confidence": round(row[5], 2) if row[5] else 0,
                "created_at": format_utc(row[4]),
                "quality_status": row[6],
                "rating": row[7],
                "is_favorite": bool(row[8]),
                "is_pornographic": bool(row[9]),
            }
            for row in rows
        ]

        return {
            "person": {
                "id": person.id,
                "name": person.name,
                "platform": person.platform,
            },
            "items": items,
            "total": total,
            "page": page,
            "size": size,
        }

    async def random_inspirations(
        self,
        db: AsyncSession,
        person_id: int,
        size: int = 1,
        *,
        media_type: str | None = None,
        quality_status: str | None = None,
        tag_name: str | None = None,
        rating_min: int | None = None,
        unrated: bool = False,
        favorite: bool = False,
        face_matched: bool = False,
    ) -> dict | None:
        """随机取该人物的若干素材（详情页「随机浏览」）。

        为什么需要：9 位博主的素材在 500~3,426 条，瀑布流按页翻几乎不可能逛完；
        随机浏览是「想看看她都有什么」的最短路径（与分页、筛选共用同一套条件，
        所以在筛选结果里随机也成立）。

        实现要点：`ORDER BY random()` 在单人物子集上代价可接受（实测人物最多 3,426 条，
        join 后随机排序 ~10~30ms）；`size` 由路由限制上限，避免一次捞回上千条。

        Returns:
            与 :meth:`list_inspirations` 同形（`items/total`），`total` 是该人物
            **满足筛选条件**的素材总数（前端可显示「从 N 张里随机」）；人物不存在返回 None。
        """
        assert self.model is not None and self.link_model is not None
        link_model, link_id = self.link_model, self._link_id_col()

        person = await db.get(self.model, person_id)
        if not person:
            return None

        filters = {
            "person_id": person_id,
            "media_type": media_type,
            "quality_status": quality_status,
            "tag_name": tag_name,
            "rating_min": rating_min,
            "unrated": unrated,
            "favorite": favorite,
            "face_matched": face_matched,
        }
        where = [
            link_id == person_id,
            Inspiration.deleted_at.is_(None),
            *self._inspiration_filter_clauses(filters),
        ]

        total = (
            await db.execute(
                select(func.count())
                .select_from(link_model)
                .join(Inspiration, Inspiration.id == link_model.inspiration_id)
                .where(*where)
            )
        ).scalar() or 0

        rows = (
            await db.execute(
                select(
                    Inspiration.id,
                    Inspiration.file_path,
                    Inspiration.thumbnail_path,
                    Inspiration.media_type,
                    Inspiration.created_at,
                    link_model.confidence,
                    Inspiration.quality_status,
                    Inspiration.rating,
                    Inspiration.is_favorite,
                    Inspiration.is_pornographic,
                )
                .join(Inspiration, Inspiration.id == link_model.inspiration_id)
                .where(*where)
                .order_by(func.random())
                .limit(size)
            )
        ).all()

        return {
            "person": {"id": person.id, "name": person.name, "platform": person.platform},
            "items": [
                {
                    "inspiration_id": row[0],
                    "file_path": row[1],
                    "thumbnail_path": row[2],
                    "media_type": row[3],
                    "confidence": round(row[5], 2) if row[5] else 0,
                    "created_at": format_utc(row[4]),
                    "quality_status": row[6],
                    "rating": row[7],
                    "is_favorite": bool(row[8]),
                    "is_pornographic": bool(row[9]),
                }
                for row in rows
            ],
            "total": total,
        }

    async def list_works(self, db: AsyncSession, person_id: int, page: int, size: int) -> dict | None:
        """按「作品」分组分页（B1）：同一抖音作品的 6~9 张图算一组。

        分组键是 ``inspirations.source_platform_id``（形如 ``f2:{aweme_id}#image3``）：
        取 ``#`` 之前的部分作为作品 ID，没有该字段的素材自成一组（``work_id=None``）。

        为什么要这个视图：9 位博主的素材量 500+（最大 3,426），逐张瀑布流翻不动；
        作品视图按「一次发布」的粒度看，才和她主页上的观感一致。

        实现：先在 SQL 里取该人物的**全部**素材的 (workkey, id)，在 Python 归组后
        分页——因为要同时给出「组数」与「组封面」，用窗口函数在 SQLite 里写会明显更慢
        且难读；单人物素材上限 3,426 条，内存归组是毫秒级。
        """
        assert self.model is not None and self.link_model is not None
        link_model = self.link_model
        link_id = self._link_id_col()

        person = await db.get(self.model, person_id)
        if not person:
            return None

        rows = (
            await db.execute(
                select(
                    Inspiration.id,
                    Inspiration.source_platform_id,
                    Inspiration.thumbnail_path,
                    Inspiration.file_path,
                    Inspiration.media_type,
                    Inspiration.created_at,
                    Inspiration.is_pornographic,
                )
                .join(link_model, link_model.inspiration_id == Inspiration.id)
                .where(link_id == person_id, Inspiration.deleted_at.is_(None))
                .order_by(Inspiration.created_at.desc())
            )
        ).all()

        groups: dict[str | None, dict] = {}
        for iid, platform_id, thumb, file_path, media_type, created_at, is_pornographic in rows:
            work_id = None
            if platform_id:
                work_id = str(platform_id).split("#", 1)[0] or None
            # 组内预览项带上缩略图/原图路径：前端卡片直接铺小图、点击开灯箱，
            # 不必再为每个作品发一次请求（3426 条素材的博主有 3382 个作品组）。
            preview = {
                "inspiration_id": iid,
                "thumbnail_path": thumb,
                "file_path": file_path,
                # 作品组里可能混有视频（首图/第 N 张是 mp4）；前端开图片灯箱前要按类型过滤，
                # 否则第一张视频会被当 <img> 加载，表现为「点了作品什么都不显示」。
                "media_type": media_type or "image",
                "is_pornographic": bool(is_pornographic),
            }
            is_image = (media_type or "image") != "video"
            group = groups.get(work_id)
            if group is None:
                groups[work_id] = {
                    "work_id": work_id,
                    "count": 1,
                    "cover": preview,
                    "media_type": media_type,
                    "created_at": format_utc(created_at),
                    "items": [preview],
                    # 预览 items 只取前 12 张；一键出图需要该作品的全部图片 ID。
                    # 视频不参与图片出图输入；色情图片仍保留，由生成页自行确认。
                    "image_ids": [iid] if is_image else [],
                }
            else:
                group["count"] += 1
                if is_image:
                    group["image_ids"].append(iid)
                if len(group["items"]) < 12:  # 组内预览上限：一屏能看够就行
                    group["items"].append(preview)

        ordered = list(groups.values())
        total_works = len(ordered)
        start = (page - 1) * size
        return {
            "person": {"id": person.id, "name": person.name, "platform": person.platform},
            "works": ordered[start : start + size],
            "total": total_works,
            "total_items": len(rows),
            "page": page,
            "size": size,
        }
