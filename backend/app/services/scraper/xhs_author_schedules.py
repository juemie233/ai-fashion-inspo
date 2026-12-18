"""小红书已登记博主的自动采集排期。

职责：
- 单博主排期 CRUD（``xhs_author_schedules``）；
- 给全部已登记小红书博主补齐排期（关注同步后可一键开启）；
- 到期检查：同一时间只认领一条（小红书任务与 CDP 会话共用活动任务互斥）；
- 立即执行：创建按博主采集任务并启动。

任务本身仍走 ``scripts/run_scraper.py`` 的 ``collect_mode=user`` 路径，
复用站内接口拉笔记列表、详情页 / 接口详情与下载入库；已入库源地址会在
``run_blogger_mode`` 阶段跳过，实现增量。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.person import Blogger
from app.models.scraper import ScraperTask, XhsAuthorSchedule
from app.schemas.scraper import (
    ScraperTaskCreate,
    XhsAuthorScheduleBulkCreate,
    XhsAuthorScheduleCreate,
    XhsAuthorScheduleUpdate,
)
from app.services.scraper.process import has_active_platform_scraper_task
from app.services.scraper.tasks import create_scraper_task
from app.utils.time import format_utc, utcnow

logger = logging.getLogger(__name__)

_XHS_PROFILE_PREFIX = "https://www.xiaohongshu.com/user/profile/"


def _canonical_profile_url(uid: str) -> str:
    """由小红书 UID 拼主页地址。"""
    return f"{_XHS_PROFILE_PREFIX}{uid}"


def _advance_next_run(
    interval_minutes: int, due_at: datetime, now: datetime
) -> datetime:
    """从到期点推进到未来，保持固定节奏（与关键词计划的调度语义一致）。"""
    nxt = due_at
    step = max(1, int(interval_minutes))
    while nxt <= now:
        nxt += timedelta(minutes=step)
    return nxt


def _has_identity(blogger: Blogger) -> bool:
    return bool(
        str(blogger.profile_url or "").strip()
        or str(blogger.platform_user_id or "").strip()
    )


def _validate_blogger(
    blogger: Blogger | None, *, require_followed: bool = True
) -> Blogger:
    if blogger is None:
        raise HTTPException(status_code=404, detail="博主不存在")
    if blogger.platform != "xiaohongshu":
        raise HTTPException(
            status_code=400,
            detail="只有小红书博主可以配置小红书自动采集排期",
        )
    if require_followed and blogger.xhs_followed is not True:
        raise HTTPException(
            status_code=400,
            detail="该博主不在最近一次同步的关注列表中，请先同步关注列表并确认关注状态",
        )
    if not require_followed and blogger.xhs_followed is False:
        raise HTTPException(
            status_code=400,
            detail="该博主已不在最近一次同步的关注列表中，排期不再执行",
        )
    if not _has_identity(blogger):
        raise HTTPException(
            status_code=400,
            detail="该博主缺少主页链接 / 平台用户 ID，请先在人物管理补全资料",
        )
    return blogger


def _serialize(schedule: XhsAuthorSchedule, blogger: Blogger) -> dict:
    return {
        "id": schedule.id,
        "blogger_id": schedule.blogger_id,
        "blogger_name": blogger.name,
        "platform_user_id": blogger.platform_user_id,
        "profile_url": blogger.profile_url,
        "enabled": bool(schedule.enabled),
        "interval_minutes": schedule.interval_minutes,
        "max_notes": schedule.max_notes,
        "next_run_at": schedule.next_run_at,
        "last_run_at": schedule.last_run_at,
        "last_task_id": schedule.last_task_id,
        "run_count": schedule.run_count,
        "last_error": schedule.last_error,
        "created_at": schedule.created_at,
        "updated_at": schedule.updated_at,
    }


async def list_schedules(db: AsyncSession) -> list[dict]:
    """列出全部小红书博主自动采集排期（按 ID 倒序）。"""
    rows = (
        await db.execute(
            select(XhsAuthorSchedule, Blogger)
            .join(Blogger, XhsAuthorSchedule.blogger_id == Blogger.id)
            .order_by(XhsAuthorSchedule.id.desc())
        )
    ).all()
    return [_serialize(schedule, blogger) for schedule, blogger in rows]


async def list_eligible_bloggers(db: AsyncSession) -> list[dict]:
    """列出可供配置排期的小红书博主（含是否已有排期/身份是否完整）。"""
    rows = (
        await db.execute(
            select(Blogger, XhsAuthorSchedule.id)
            .outerjoin(
                XhsAuthorSchedule,
                XhsAuthorSchedule.blogger_id == Blogger.id,
            )
            .where(Blogger.platform == "xiaohongshu")
            .where(Blogger.xhs_followed.is_(True))
            .order_by(Blogger.name, Blogger.id)
        )
    ).all()
    return [
        {
            "id": blogger.id,
            "name": blogger.name,
            "platform_user_id": blogger.platform_user_id,
            "profile_url": blogger.profile_url,
            "has_schedule": schedule_id is not None,
            "can_schedule": _has_identity(blogger),
            "xhs_followed": blogger.xhs_followed,
            "xhs_follow_synced_at": format_utc(blogger.xhs_follow_synced_at),
        }
        for blogger, schedule_id in rows
    ]


async def create_schedule(
    db: AsyncSession, data: XhsAuthorScheduleCreate
) -> dict:
    """为单个已登记小红书博主创建排期；重复创建返回 409。"""
    blogger = _validate_blogger(await db.get(Blogger, data.blogger_id))
    existing = (
        await db.execute(
            select(XhsAuthorSchedule.id).where(
                XhsAuthorSchedule.blogger_id == data.blogger_id
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=409, detail="该博主已配置小红书自动采集排期"
        )
    now = utcnow()
    schedule = XhsAuthorSchedule(
        blogger_id=blogger.id,
        enabled=data.enabled,
        interval_minutes=data.interval_minutes,
        max_notes=data.max_notes,
        next_run_at=now if data.enabled else None,
    )
    db.add(schedule)
    await db.commit()
    await db.refresh(schedule)
    return _serialize(schedule, blogger)


async def update_schedule(
    db: AsyncSession, schedule_id: int, data: XhsAuthorScheduleUpdate
) -> dict:
    """更新博主排期；停用清空下一次到期，重新启用立即到期，改间隔从当前时间重算。"""
    schedule = await db.get(XhsAuthorSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="小红书博主排期不存在")
    # 兼容升级前已存在的排期（关注状态为 NULL 时按旧行为继续；明确取关才停止）
    blogger = _validate_blogger(
        await db.get(Blogger, schedule.blogger_id), require_followed=False
    )
    interval_changed = (
        data.interval_minutes is not None
        and data.interval_minutes != schedule.interval_minutes
    )
    if data.interval_minutes is not None:
        schedule.interval_minutes = data.interval_minutes
    if data.max_notes is not None:
        schedule.max_notes = data.max_notes
    if data.enabled is not None:
        was_enabled = bool(schedule.enabled)
        schedule.enabled = data.enabled
        if data.enabled and not was_enabled:
            # 从停用恢复：立即进入下一次调度检查，避免误以为“开启了不跑”
            schedule.next_run_at = utcnow()
        elif data.enabled and interval_changed:
            schedule.next_run_at = utcnow() + timedelta(
                minutes=schedule.interval_minutes
            )
        elif not data.enabled:
            schedule.next_run_at = None
    elif interval_changed and schedule.enabled:
        schedule.next_run_at = utcnow() + timedelta(
            minutes=schedule.interval_minutes
        )
    await db.commit()
    await db.refresh(schedule)
    return _serialize(schedule, blogger)


async def delete_schedule(db: AsyncSession, schedule_id: int) -> dict:
    schedule = await db.get(XhsAuthorSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="小红书博主排期不存在")
    await db.delete(schedule)
    await db.commit()
    return {"deleted": 1, "id": schedule_id}


async def _create_collection_task(
    db: AsyncSession,
    schedule: XhsAuthorSchedule,
    blogger: Blogger,
) -> ScraperTask:
    """为排期创建并启动按博主采集任务。"""
    return await create_scraper_task(
        db,
        ScraperTaskCreate(
            platform="xiaohongshu",
            collect_mode="user",
            blogger_id=blogger.id,
            max_notes=schedule.max_notes,
            headless=True,
            cdp_port=settings.chrome_debug_port,
        ),
    )


async def run_schedule_now(db: AsyncSession, schedule_id: int) -> dict:
    """立即创建一条该博主的小红书采集任务。"""
    schedule = await db.get(XhsAuthorSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="小红书博主排期不存在")
    blogger = _validate_blogger(
        await db.get(Blogger, schedule.blogger_id), require_followed=False
    )
    task = await _create_collection_task(db, schedule, blogger)
    now = utcnow()
    schedule.last_run_at = now
    schedule.last_task_id = task.id
    schedule.run_count = int(schedule.run_count or 0) + 1
    schedule.last_error = task.error if task.status == "failed" else None
    if (
        schedule.enabled
        and schedule.next_run_at is not None
        and schedule.next_run_at <= now
    ):
        schedule.next_run_at = _advance_next_run(
            schedule.interval_minutes, schedule.next_run_at, now
        )
    await db.commit()
    return {
        "message": f"已为博主 {blogger.name} 创建小红书采集任务",
        "task_id": task.id,
    }


async def run_due_xhs_author_schedules(db: AsyncSession) -> int:
    """检查到期的小红书博主排期；同一时间只创建一个任务（串行）。

    已有小红书活动任务时保留到期状态，等当前任务结束后下一 tick 再触发。
    """
    if await has_active_platform_scraper_task(db, "xiaohongshu"):
        return 0
    now = utcnow()
    schedule = (
        await db.execute(
            select(XhsAuthorSchedule)
            .where(
                XhsAuthorSchedule.enabled.is_(True),
                XhsAuthorSchedule.next_run_at.is_not(None),
                XhsAuthorSchedule.next_run_at <= now,
            )
            .order_by(XhsAuthorSchedule.next_run_at, XhsAuthorSchedule.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if schedule is None:
        return 0

    claimed = await db.execute(
        update(XhsAuthorSchedule)
        .where(
            XhsAuthorSchedule.id == schedule.id,
            XhsAuthorSchedule.enabled.is_(True),
            XhsAuthorSchedule.next_run_at == schedule.next_run_at,
        )
        .values(
            next_run_at=_advance_next_run(
                schedule.interval_minutes, schedule.next_run_at, now
            ),
            last_run_at=now,
            run_count=XhsAuthorSchedule.run_count + 1,
        )
    )
    if claimed.rowcount == 0:
        await db.rollback()
        return 0
    await db.commit()

    try:
        blogger = _validate_blogger(
            await db.get(Blogger, schedule.blogger_id), require_followed=False
        )
        task = await _create_collection_task(db, schedule, blogger)
    except HTTPException as exc:
        detail = exc.detail
        message = (
            str(detail.get("error") or detail)
            if isinstance(detail, dict)
            else str(detail)
        )[:1000]
        schedule.last_error = message
        await db.commit()
        logger.warning(
            "[小红书博主排期] 排期 %s（博主 %s）创建任务失败：%s",
            schedule.id,
            schedule.blogger_id,
            message,
        )
        return 0

    schedule.last_task_id = task.id
    schedule.last_error = task.error if task.status == "failed" else None
    await db.commit()
    logger.info(
        "[小红书博主排期] 已为博主 %s 创建采集任务 #%s",
        schedule.blogger_id,
        task.id,
    )
    return 1


async def ensure_schedules_for_bloggers(
    db: AsyncSession,
    blogger_ids: list[int],
    interval_minutes: int,
    max_notes: int,
    enable_existing: bool = True,
) -> dict:
    """为一组已登记小红书博主补齐/启用排期（不覆盖已有间隔/篇数）。"""
    if not blogger_ids:
        return {"created": 0, "enabled": 0, "skipped": 0}
    bloggers = {
        blogger.id: blogger
        for blogger in (
            await db.execute(
                select(Blogger).where(
                    Blogger.id.in_(blogger_ids),
                    Blogger.platform == "xiaohongshu",
                    Blogger.xhs_followed.is_(True),
                )
            )
        )
        .scalars()
        .all()
    }
    existing = {
        schedule.blogger_id: schedule
        for schedule in (
            await db.execute(
                select(XhsAuthorSchedule).where(
                    XhsAuthorSchedule.blogger_id.in_(blogger_ids)
                )
            )
        )
        .scalars()
        .all()
    }
    created = 0
    enabled = 0
    skipped = 0
    now = utcnow()
    for blogger_id in blogger_ids:
        blogger = bloggers.get(blogger_id)
        if blogger is None or not _has_identity(blogger):
            skipped += 1
            continue
        schedule = existing.get(blogger_id)
        if schedule is None:
            db.add(
                XhsAuthorSchedule(
                    blogger_id=blogger_id,
                    enabled=True,
                    interval_minutes=interval_minutes,
                    max_notes=max_notes,
                    next_run_at=now,
                )
            )
            created += 1
        elif enable_existing and not schedule.enabled:
            schedule.enabled = True
            schedule.next_run_at = now
            enabled += 1
        else:
            skipped += 1
    await db.commit()
    return {"created": created, "enabled": enabled, "skipped": skipped}


async def bulk_create_schedules(
    db: AsyncSession, data: XhsAuthorScheduleBulkCreate
) -> dict:
    """为全部已登记小红书博主（有主页/UID）补齐排期。"""
    rows = (
        await db.execute(
            select(Blogger.id).where(Blogger.platform == "xiaohongshu")
            .where(Blogger.xhs_followed.is_(True))
        )
    ).scalars().all()
    result = await ensure_schedules_for_bloggers(
        db,
        list(rows),
        data.interval_minutes,
        data.max_notes,
        enable_existing=data.enable_existing,
    )
    return {
        **result,
        "message": (
            f"已为 {result['created']} 位博主新建排期"
            + (f"，重新启用 {result['enabled']} 位" if result["enabled"] else "")
            + (f"，跳过 {result['skipped']} 位（已有排期/缺少主页信息）" if result["skipped"] else "")
        ),
    }


async def create_full_history_task(
    db: AsyncSession, blogger_ids: list[int] | None = None
) -> dict:
    """为全部/指定已登记小红书博主创建一次性全量历史采集任务。"""
    stmt = select(Blogger).where(
        Blogger.platform == "xiaohongshu",
        Blogger.xhs_followed.is_(True),
        or_(Blogger.source.is_(None), Blogger.source != "auto_collect"),
    )
    if blogger_ids:
        stmt = stmt.where(Blogger.id.in_(blogger_ids))
    bloggers = (await db.execute(stmt.order_by(Blogger.id))).scalars().all()
    eligible = [blogger for blogger in bloggers if _has_identity(blogger)]
    if not eligible:
        raise HTTPException(
            status_code=400,
            detail="没有可采集的已登记小红书博主（请先同步关注列表或补全主页信息）",
        )
    ids = [blogger.id for blogger in eligible]
    task = await create_scraper_task(
        db,
        ScraperTaskCreate(
            platform="xiaohongshu",
            collect_mode="user_batch",
            blogger_ids=ids,
            fetch_all_history=True,
            headless=True,
            cdp_port=settings.chrome_debug_port,
        ),
    )
    return {
        "task_id": task.id,
        "blogger_count": len(ids),
        "message": f"已提交 {len(ids)} 位小红书博主的全量历史采集任务",
    }
