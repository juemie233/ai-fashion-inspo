"""人脸扫描结果查询辅助：人物类型推断、按人物聚合/明细、未匹配列表与聚类分组读取。

从 ``app/routers/face_scan.py`` 抽出，保持路由层只做参数校验与任务编排。
"""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.face import InspirationFaceDetection
from app.models.inspiration import Inspiration
from app.models.person import Blogger, Model
from app.models.task import TaskQueue

logger = __import__("logging").getLogger(__name__)


async def _person_type_of(db: AsyncSession, person_id: int) -> str:
    """按 id 推断人物类型（博主/模特表分别查；都查不到抛 404）。"""
    if (await db.execute(select(Blogger.id).where(Blogger.id == person_id))).scalar_one_or_none():
        return "blogger"
    if (await db.execute(select(Model.id).where(Model.id == person_id))).scalar_one_or_none():
        return "model"
    raise HTTPException(status_code=404, detail="人物未找到")


async def _person_aggregate_page(
    db: AsyncSession, status: str, person_type: str | None, page: int, size: int
) -> tuple[list[dict], int]:
    """按人物聚合：命中数 + 最高置信度，分页（博主/模特混合，按 person_type 区分）。"""
    from sqlalchemy import case

    matched = InspirationFaceDetection.matched_blogger_id
    type_expr = case(
        (matched.is_not(None), "blogger"),
        else_="model",
    ).label("person_type")
    id_expr = func.coalesce(
        InspirationFaceDetection.matched_blogger_id,
        InspirationFaceDetection.matched_model_id,
    ).label("person_id")
    filters = [
        InspirationFaceDetection.match_status == status,
        InspirationFaceDetection.embedding != b"",
        # 人工「不匹配」的人脸不再显示在候选区
        InspirationFaceDetection.match_excluded.is_(False),
        InspirationFaceDetection.matched_blogger_id.is_not(None)
        | InspirationFaceDetection.matched_model_id.is_not(None),
    ]
    if person_type == "blogger":
        filters.append(InspirationFaceDetection.matched_blogger_id.is_not(None))
    elif person_type == "model":
        filters.append(InspirationFaceDetection.matched_model_id.is_not(None))

    base = (
        select(
            type_expr,
            id_expr,
            func.count().label("cnt"),
            func.max(InspirationFaceDetection.confidence).label("best_conf"),
            func.avg(InspirationFaceDetection.confidence).label("avg_conf"),
        )
        .join(Inspiration, Inspiration.id == InspirationFaceDetection.inspiration_id)
        .where(*filters, Inspiration.deleted_at.is_(None))
        .group_by("person_type", "person_id")
        .subquery()
    )
    total = (await db.execute(select(func.count()).select_from(base))).scalar() or 0
    rows = (
        await db.execute(
            select(
                base.c.person_type,
                base.c.person_id,
                base.c.cnt,
                base.c.best_conf,
                base.c.avg_conf,
            )
            .order_by(base.c.cnt.desc(), base.c.person_id)
            .offset((page - 1) * size)
            .limit(size)
        )
    ).all()
    blogger_ids = {pid for p_type, pid, *_ in rows if p_type == "blogger"}
    model_ids = {pid for p_type, pid, *_ in rows if p_type == "model"}
    bloggers = (
        {
            b.id: b
            for b in (await db.execute(select(Blogger).where(Blogger.id.in_(blogger_ids)))).scalars().all()
        }
        if blogger_ids
        else {}
    )
    models = (
        {m.id: m for m in (await db.execute(select(Model).where(Model.id.in_(model_ids)))).scalars().all()}
        if model_ids
        else {}
    )
    items = []
    for p_type, person_id, cnt, best_conf, avg_conf in rows:
        person = bloggers.get(person_id) if p_type == "blogger" else models.get(person_id)
        items.append(
            {
                "person_type": p_type,
                "person_id": person_id,
                "name": person.name if person else f"已删除人物 #{person_id}",
                # 头像只有手动设置这一条来源（上传/从 TA 的素材里选一张）
                "avatar_path": person.avatar_path if person else None,
                "count": cnt,
                "best_conf": round(best_conf, 4) if best_conf is not None else None,
                "avg_conf": round(avg_conf, 4) if avg_conf is not None else None,
            }
        )
    return items, total


async def _person_detail_page(
    db: AsyncSession, status: str, person_type: str, person_id: int, page: int, size: int
) -> tuple[list[dict], int]:
    """某人物命中素材明细分页（含缩略图路径）。"""
    col = (
        InspirationFaceDetection.matched_blogger_id
        if person_type == "blogger"
        else InspirationFaceDetection.matched_model_id
    )
    base = (
        select(
            InspirationFaceDetection.id.label("detection_id"),
            InspirationFaceDetection.inspiration_id,
            InspirationFaceDetection.confidence,
            Inspiration.file_path,
            Inspiration.thumbnail_path,
            Inspiration.media_type,
        )
        .join(Inspiration, Inspiration.id == InspirationFaceDetection.inspiration_id)
        .where(
            InspirationFaceDetection.match_status == status,
            InspirationFaceDetection.embedding != b"",
            # 人工「不匹配」的人脸不再显示在候选区
            InspirationFaceDetection.match_excluded.is_(False),
            col == person_id,
            Inspiration.deleted_at.is_(None),
        )
        .subquery()
    )
    total = (await db.execute(select(func.count()).select_from(base))).scalar() or 0
    rows = (
        await db.execute(
            select(base).order_by(base.c.confidence.desc()).offset((page - 1) * size).limit(size)
        )
    ).all()
    items = [
        {
            "detection_id": r.detection_id,
            "inspiration_id": r.inspiration_id,
            "confidence": round(r.confidence, 4) if r.confidence is not None else None,
            "file_path": r.file_path,
            "thumbnail_path": r.thumbnail_path,
            "media_type": r.media_type,
        }
        for r in rows
    ]
    return items, total


async def _unmatched_page(db: AsyncSession, status: str, page: int, size: int) -> tuple[list[dict], int]:
    """未匹配人脸明细分页（按素材去重：同一素材多张人脸仅显示一条）。

    未匹配人脸的新写入状态是 ``match_status=NULL``（NULL 也代表历史/手动结果），
    不能只按 ``status='pending'`` 查；``pending`` 页面应包含 NULL 与 pending，
    仅排除已确认（confirmed）。同时排除垃圾桶素材，total 与「按素材去重」同口径。
    """
    if status == "confirmed":
        status_filter = InspirationFaceDetection.match_status == "confirmed"
    else:
        status_filter = or_(
            InspirationFaceDetection.match_status.is_(None),
            InspirationFaceDetection.match_status == "pending",
        )
    filters = [
        status_filter,
        InspirationFaceDetection.embedding != b"",
        InspirationFaceDetection.match_excluded.is_(False),
        InspirationFaceDetection.matched_blogger_id.is_(None),
        InspirationFaceDetection.matched_model_id.is_(None),
        Inspiration.deleted_at.is_(None),
    ]
    subq = (
        select(
            InspirationFaceDetection.inspiration_id,
            func.min(InspirationFaceDetection.id).label("detection_id"),
        )
        .join(Inspiration, Inspiration.id == InspirationFaceDetection.inspiration_id)
        .where(*filters)
        .group_by(InspirationFaceDetection.inspiration_id)
        .subquery()
    )
    base = (
        select(
            subq.c.detection_id,
            subq.c.inspiration_id,
            Inspiration.file_path,
            Inspiration.thumbnail_path,
            Inspiration.media_type,
        )
        .join(Inspiration, Inspiration.id == subq.c.inspiration_id)
        .where(Inspiration.deleted_at.is_(None))
        .order_by(subq.c.inspiration_id)
        .offset((page - 1) * size)
        .limit(size)
        .subquery()
    )
    total = (
        await db.execute(
            select(func.count())
            .select_from(subq)
            .join(Inspiration, Inspiration.id == subq.c.inspiration_id)
            .where(Inspiration.deleted_at.is_(None))
        )
    ).scalar() or 0
    rows = (await db.execute(select(base))).all()
    items = [
        {
            "detection_id": r.detection_id,
            "inspiration_id": r.inspiration_id,
            "file_path": r.file_path,
            "thumbnail_path": r.thumbnail_path,
            "media_type": r.media_type,
        }
        for r in rows
    ]
    return items, total


async def _cluster_group_detection_ids(db: AsyncSession, group_id: int) -> list[int]:
    """取最近一次成功聚类结果里某组的 detection_ids（越界/无结果 404）。"""
    task = (
        await db.execute(
            select(TaskQueue)
            .where(TaskQueue.type == "face_cluster", TaskQueue.status == "success")
            .order_by(TaskQueue.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    groups = (task.result or {}).get("groups") if task and task.result else None
    if not groups or group_id < 0 or group_id >= len(groups):
        raise HTTPException(status_code=404, detail="聚类分组不存在或聚类结果已过期")
    return [int(i) for i in (groups[group_id].get("detection_ids") or [])]
