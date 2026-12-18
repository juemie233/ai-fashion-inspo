"""f2 按博主独立排期（TODO 方案 B）。

职责：
- 单个博主的排期 CRUD（``f2_author_schedules``）；
- 到期判定与批量任务创建：按该博主最近一次 ``f2_import`` 任务创建时间 +
  ``interval_minutes`` 计算，日期窗口相同的到期博主合并成一个任务；
- 只能选择 f2 用户库中匹配到已登记抖音博主的账号（与全局 post 白名单一致）。

与全局自动获取的关系：
- 独立排期不受全局 ``F2_IMPORT_AUTO_ENABLED`` 影响；
- 只要存在排期记录（启用或停用），该博主就不会进入全局 post 任务；
- 停用表示彻底停止自动获取；删除排期后才回到全局；
- 当前同一时间仍只允许一个 f2_import 任务（复用现有并发锁）。
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.scraper import F2AuthorSchedule
from app.schemas.scraper import F2AuthorScheduleCreate, F2AuthorScheduleUpdate
from app.utils.time import utcnow

logger = logging.getLogger(__name__)

F2_SCHEDULE_MAX_INTERVAL_MINUTES = 43200  # 30 天

_TASK_HISTORY_DAYS = F2_SCHEDULE_MAX_INTERVAL_MINUTES // (24 * 60) + 2


def eligible_authors() -> dict[str, dict[str, Any]]:
    """f2 用户库中匹配到「已登记抖音博主」的账号，按 sec_user_id 索引。

    注意这里要求 f2 可执行：创建排期后还要靠 f2 跑后续下载；f2 未安装或用户库
    不存在时返回空字典，由调用方给出明确原因。
    """
    from app.services import f2

    if not f2.f2_available():
        return {}
    authors = f2.load_f2_authors(f2.DEFAULT_F2_DIR)
    if not authors:
        return {}
    bloggers = f2.load_douyin_bloggers()
    if not bloggers:
        # 仅允许「已登记」博主；一个都没有时没有合法候选
        return {}
    out: dict[str, dict[str, Any]] = {}
    for author, blogger in f2.match_authors(authors, bloggers):
        if blogger is None:
            continue
        sec = str(author.get("sec_user_id") or "").strip()
        if sec:
            out[sec] = {
                **author,
                "blogger_id": blogger.get("id"),
                "blogger_name": blogger.get("name"),
            }
    return out


def eligibility_error() -> str:
    """返回「为什么没有可排期博主」的可读原因。"""
    from app.services import f2

    if not f2.f2_available():
        return "未检测到 f2（python -m f2 不可用）：请先安装 f2"
    if not f2.DEFAULT_F2_DIR.exists():
        return f"未找到 f2 工作目录：{f2.DEFAULT_F2_DIR}"
    if not f2.load_f2_authors(f2.DEFAULT_F2_DIR):
        return (
            f"f2 用户库为空（{f2.DEFAULT_F2_DIR / f2.F2_AUTHOR_DB}）："
            "请先手动跑一次 f2 完成首次下载"
        )
    if not f2.load_douyin_bloggers():
        return "库内还没有已登记的抖音博主：请先登记博主并补全 sec_user_id"
    return "f2 用户库中没有匹配到已登记抖音博主的账号"


def _serialize(schedule: F2AuthorSchedule, last_activity_at: datetime | None) -> dict:
    """转成 API 输出字段；next_run_at 由真实任务历史计算（无历史表示立即到期）。"""
    interval = max(1, int(schedule.interval_minutes or 1440))
    next_run_at = (
        last_activity_at + timedelta(minutes=interval)
        if last_activity_at is not None
        else None
    )
    return {
        "id": schedule.id,
        "author_sec_user_id": schedule.author_sec_user_id,
        "author_name": schedule.author_name,
        "enabled": bool(schedule.enabled),
        "interval_minutes": schedule.interval_minutes,
        "since_days": schedule.since_days,
        "last_run_at": last_activity_at,
        "next_run_at": next_run_at,
        "last_task_id": schedule.last_task_id,
        "run_count": schedule.run_count,
        "last_error": schedule.last_error,
        "created_at": schedule.created_at,
        "updated_at": schedule.updated_at,
    }


def _task_history_cutoff(now: datetime) -> datetime:
    return now - timedelta(days=_TASK_HISTORY_DAYS)


def _result_dict(result: Any) -> dict:
    if isinstance(result, dict):
        return result
    if isinstance(result, str):
        import json

        try:
            parsed = json.loads(result)
        except ValueError:
            logger.debug("f2 排期读取任务结果失败（忽略非 JSON 结果）")
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


async def latest_author_task_times(
    db: AsyncSession, schedules: list[F2AuthorSchedule]
) -> dict[int, datetime]:
    """返回 {排期 id: 该博主最近一次 f2_import 任务创建时间}。

    兼容三类历史任务：
    1. 本功能创建的专属排期任务：按 ``f2_schedule_ids`` / sec_user_id 精确命中；
    2. 手动点名作者的任务：按 ``authors`` 归一化昵称或 ``profiles`` sec_user_id 命中；
    3. 旧全局 post 任务：``authors``/``profiles`` 都为空时视为包含所有已登记博主。
    """
    if not schedules:
        return {}
    from app.models.task import TaskQueue
    from app.services import f2

    now = utcnow()
    rows = (
        await db.execute(
            select(TaskQueue.id, TaskQueue.created_at, TaskQueue.result)
            .where(
                TaskQueue.type == "f2_import",
                TaskQueue.created_at >= _task_history_cutoff(now),
            )
            .order_by(TaskQueue.created_at.desc(), TaskQueue.id.desc())
        )
    ).all()

    by_id = {s.id: s for s in schedules}
    latest: dict[int, datetime] = {}

    for _task_id, created_at, raw_result in rows:
        result = _result_dict(raw_result)
        if (result.get("fetch_mode") or "post") != "post":
            continue
        schedule_ids_raw = result.get("f2_schedule_ids")
        schedule_ids: set[int] = set()
        if isinstance(schedule_ids_raw, list):
            for raw_id in schedule_ids_raw:
                try:
                    schedule_ids.add(int(raw_id))
                except (TypeError, ValueError) as exc:
                    logger.debug("f2 排期忽略非法 schedule_id %r：%s", raw_id, exc)
                    continue

        sec_ids_raw = result.get("f2_schedule_author_sec_user_ids")
        sec_ids = (
            {str(item) for item in sec_ids_raw if item}
            if isinstance(sec_ids_raw, list)
            else set()
        )
        authors_raw = result.get("authors")
        author_names = (
            {
                f2.normalize_author(str(item))
                for item in authors_raw
                if str(item).strip()
            }
            if isinstance(authors_raw, list)
            else set()
        )
        profile_secs: set[str] = set()
        profiles_raw = result.get("profiles")
        if isinstance(profiles_raw, list):
            for raw in profiles_raw:
                parsed = f2.profile_author(str(raw))
                if parsed and parsed.get("sec_user_id"):
                    profile_secs.add(str(parsed["sec_user_id"]))

        all_authors = (
            not schedule_ids
            and not sec_ids
            and not author_names
            and not profile_secs
        )

        for schedule in schedules:
            sid = schedule.id
            if sid in latest:
                continue
            schedule_name = f2.normalize_author(schedule.author_name or "")
            if (
                sid in schedule_ids
                or schedule.author_sec_user_id in sec_ids
                or schedule.author_sec_user_id in profile_secs
                or (schedule_name and schedule_name in author_names)
                or all_authors
            ):
                latest[sid] = created_at

    # 防止某个 schedule 的 by_name 映射异常时漏匹配：上面的条件已覆盖常规情况；
    # 这里只保留明确存在的调度行，避免把未知 id 带进返回。
    return {sid: ts for sid, ts in latest.items() if sid in by_id}


def _last_activity_at(
    schedule: F2AuthorSchedule, latest: dict[int, datetime]
) -> datetime | None:
    candidates = [
        value
        for value in (latest.get(schedule.id), schedule.last_run_at)
        if value is not None
    ]
    return max(candidates) if candidates else None


async def schedule_to_dict(db: AsyncSession, schedule: F2AuthorSchedule) -> dict:
    latest = await latest_author_task_times(db, [schedule])
    return _serialize(schedule, _last_activity_at(schedule, latest))


async def list_schedules(db: AsyncSession) -> list[dict]:
    rows = list(
        (
            await db.execute(
                select(F2AuthorSchedule).order_by(F2AuthorSchedule.id.desc())
            )
        )
        .scalars()
        .all()
    )
    latest = await latest_author_task_times(db, rows)
    return [_serialize(row, _last_activity_at(row, latest)) for row in rows]


async def create_schedule(
    db: AsyncSession, data: F2AuthorScheduleCreate
) -> F2AuthorSchedule:
    sec = data.author_sec_user_id.strip()
    if not sec:
        raise HTTPException(status_code=400, detail="author_sec_user_id 不能为空")
    existing = (
        await db.execute(
            select(F2AuthorSchedule).where(F2AuthorSchedule.author_sec_user_id == sec)
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=f"博主 {existing.author_name} 已有独立排期，请直接编辑或删除后重建",
        )
    authors = eligible_authors()
    author = authors.get(sec)
    if author is None:
        raise HTTPException(
            status_code=400,
            detail=f"无法为该账号创建排期：{eligibility_error()}",
        )
    schedule = F2AuthorSchedule(
        author_sec_user_id=sec,
        author_name=str(author.get("nickname") or sec)[:128],
        enabled=data.enabled,
        interval_minutes=data.interval_minutes,
        since_days=data.since_days,
    )
    db.add(schedule)
    await db.commit()
    await db.refresh(schedule)
    return schedule


async def update_schedule(
    db: AsyncSession, schedule_id: int, data: F2AuthorScheduleUpdate
) -> F2AuthorSchedule:
    schedule = await db.get(F2AuthorSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="f2 博主排期不存在")
    fields = data.model_fields_set
    if "interval_minutes" in fields and data.interval_minutes is not None:
        schedule.interval_minutes = data.interval_minutes
    if "since_days" in fields:
        schedule.since_days = data.since_days
    if "enabled" in fields and data.enabled is not None:
        schedule.enabled = data.enabled
    await db.commit()
    await db.refresh(schedule)
    return schedule


async def delete_schedule(db: AsyncSession, schedule_id: int) -> dict:
    schedule = await db.get(F2AuthorSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="f2 博主排期不存在")
    await db.delete(schedule)
    await db.commit()
    return {"deleted": 1, "id": schedule_id}


async def _create_task_for_schedules(
    db: AsyncSession,
    schedules: list[F2AuthorSchedule],
    authors: list[dict[str, Any]],
    since_days: int,
):
    """为一批博主创建一个 f2_import 任务；已有进行中任务时返回 None。"""
    from app.services.task_runners.f2_import import create_f2_import_task_if_idle

    author_names = [
        author.get("nickname") or "" for author in authors
    ]
    normalized = list(
        dict.fromkeys(
            str(name).strip()
            for name in author_names
            if str(name).strip()
        )
    )
    task, running_id = await create_f2_import_task_if_idle(
        db,
        fetch=True,
        authors=normalized,
        since_days=since_days,
        fetch_mode="post",
        skip_live=bool(settings.f2_import_auto_skip_live),
        make_thumbnails=True,
        include_unknown_authors=False,
        f2_schedule_ids=[schedule.id for schedule in schedules],
        f2_schedule_author_sec_user_ids=[
            schedule.author_sec_user_id for schedule in schedules
        ],
    )
    if task is None:
        logger.info(
            "[f2 独立排期] 跳过本轮：已有进行中的 f2_import 任务（#%s）", running_id
        )
    return task


async def run_schedule_now(db: AsyncSession, schedule_id: int) -> dict:
    """立即执行某条博主排期：创建只含该博主（或同窗口单条）的 f2_import 任务。"""
    schedule = await db.get(F2AuthorSchedule, schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="f2 博主排期不存在")
    author = eligible_authors().get(schedule.author_sec_user_id)
    if author is None:
        raise HTTPException(
            status_code=400,
            detail=f"无法执行该排期：{eligibility_error()}",
        )
    since_days = int(
        schedule.since_days
        if schedule.since_days is not None
        else settings.f2_fetch_since_days
    )
    task = await _create_task_for_schedules(db, [schedule], [author], since_days)
    if task is None:
        from app.services.task_runners.f2_import import _running_f2_task_id

        running_id = await _running_f2_task_id(db)
        raise HTTPException(
            status_code=409,
            detail=(
                f"已有进行中的一键获取素材任务（#{running_id}），"
                "请等待完成或先取消后再执行排期"
            ),
        )
    now = utcnow()
    schedule.author_name = str(author.get("nickname") or schedule.author_sec_user_id)[:128]
    schedule.last_run_at = now
    schedule.last_task_id = task.id
    schedule.run_count = int(schedule.run_count or 0) + 1
    schedule.last_error = None
    await db.commit()
    return {"message": f"已为博主 {schedule.author_name} 创建 f2 获取任务", "task_id": task.id}


def _set_error(schedule: F2AuthorSchedule, message: str | None) -> bool:
    if schedule.last_error == message:
        return False
    schedule.last_error = message
    return True


async def run_due_f2_schedules(db: AsyncSession) -> int:
    """检查并创建到期的 f2 博主排期任务；返回本轮新建任务数（0 或 1）。"""
    schedules = list(
        (
            await db.execute(
                select(F2AuthorSchedule).where(F2AuthorSchedule.enabled.is_(True))
            )
        )
        .scalars()
        .all()
    )
    if not schedules:
        return 0
    from app.services.task_runners.f2_import import _running_f2_task_id

    if await _running_f2_task_id(db) is not None:
        logger.debug("[f2 独立排期] 当前已有 f2_import 任务在跑，本轮跳过")
        return 0

    authors_map = eligible_authors()
    changed = False
    if not authors_map:
        reason = eligibility_error()
        for schedule in schedules:
            changed = _set_error(schedule, reason) or changed
        if changed:
            await db.commit()
        return 0

    latest = await latest_author_task_times(db, schedules)
    now = utcnow()
    due_groups: dict[int, list[tuple[F2AuthorSchedule, dict[str, Any], datetime]]] = defaultdict(list)
    for schedule in schedules:
        last_at = _last_activity_at(schedule, latest)
        interval = max(1, int(schedule.interval_minutes or 1440))
        if last_at is not None and now < last_at + timedelta(minutes=interval):
            continue
        author = authors_map.get(schedule.author_sec_user_id)
        if author is None:
            changed = _set_error(
                schedule,
                eligibility_error(),
            ) or changed
            continue
        effective_since_days = int(
            schedule.since_days
            if schedule.since_days is not None
            else settings.f2_fetch_since_days
        )
        due_at = last_at + timedelta(minutes=interval) if last_at is not None else now
        due_groups[effective_since_days].append((schedule, author, due_at))

    if not due_groups:
        if changed:
            await db.commit()
        return 0

    # 每个日期窗口一组；同一 tick 最多创建一组（全局单任务串行），
    # 按最早到期时间选择，剩余组保持待执行状态等下一轮。
    since_days, group = min(
        due_groups.items(),
        key=lambda item: (min(row[2] for row in item[1]), item[0]),
    )
    group_schedules = [row[0] for row in group]
    group_authors = [row[1] for row in group]
    task = await _create_task_for_schedules(
        db, group_schedules, group_authors, since_days
    )
    if task is None:
        if changed:
            await db.commit()
        return 0
    completed_at = utcnow()
    for schedule, author, _due_at in group:
        schedule.author_name = str(
            author.get("nickname") or schedule.author_sec_user_id
        )[:128]
        schedule.last_run_at = completed_at
        schedule.last_task_id = task.id
        schedule.run_count = int(schedule.run_count or 0) + 1
        schedule.last_error = None
    await db.commit()
    logger.info(
        "[f2 独立排期] 已创建任务 #%s，包含 %s 位博主（日期窗口 %s 天）",
        task.id,
        len(group_schedules),
        since_days,
    )
    return 1
