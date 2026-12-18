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

import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.scraper import F2AuthorSchedule
from app.schemas.scraper import F2AuthorScheduleCreate, F2AuthorScheduleUpdate
from app.utils.time import utcnow

logger = logging.getLogger(__name__)

F2_SCHEDULE_MAX_INTERVAL_MINUTES = 43200  # 30 天

_TASK_HISTORY_DAYS = F2_SCHEDULE_MAX_INTERVAL_MINUTES // (24 * 60) + 2

"""任务失败/取消后的重试退避上限（分钟）：不等完整 interval（最长 30 天）。"""
_FAILED_RETRY_DELAY_MINUTES = 10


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
        if not sec:
            continue
        # 昵称为空/归一化后为空的账号无法用于 f2 的 --authors 过滤（也不应生成
        # authors=[] 的任务，否则执行侧会当作「不过滤」下载全部已登记博主）。
        if not f2.normalize_author(str(author.get("nickname") or "")):
            logger.debug("f2 排期忽略昵称为空或无法归一化的账号：%s", sec)
            continue
        out[sec] = {
            **author,
            "blogger_id": blogger.get("id"),
            "blogger_name": blogger.get("name"),
        }
    return out


def _normalized_author_name(author: dict[str, Any]) -> str:
    """f2 作者昵称 → 任务 ``authors`` 过滤用的归一化名（可能为空串）。"""
    from app.services import f2

    return f2.normalize_author(str(author.get("nickname") or ""))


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


def _task_failure_message(task_info: dict[str, Any] | None) -> str | None:
    """最近一次排期任务失败/取消时的错误文案；成功/运行中/无任务返回 None。"""
    if not task_info:
        return None
    status = str(task_info.get("status") or "")
    if status == "failed":
        return str(task_info.get("error") or "f2 获取任务失败")[:1000]
    if status == "cancelled":
        return str(task_info.get("error") or "f2 获取任务已取消")[:1000]
    return None


def _serialize(
    schedule: F2AuthorSchedule,
    last_activity_at: datetime | None,
    task_info: dict[str, Any] | None = None,
) -> dict:
    """转成 API 输出字段；next_run_at 由真实任务历史计算（无历史表示立即到期）。"""
    interval = max(1, int(schedule.interval_minutes or 1440))
    failure_message = _task_failure_message(task_info)
    next_run_at = None
    if last_activity_at is not None:
        # 失败/取消的任务按较短退避（min(interval, 10 分钟)）显示下次重试时间
        delay_minutes = (
            min(interval, _FAILED_RETRY_DELAY_MINUTES)
            if failure_message is not None
            else interval
        )
        next_run_at = last_activity_at + timedelta(minutes=delay_minutes)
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
        "last_error": failure_message if failure_message is not None else schedule.last_error,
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


async def latest_author_task_info(
    db: AsyncSession, schedules: list[F2AuthorSchedule]
) -> dict[int, dict[str, Any]]:
    """返回 {排期 id: 该博主最近一次 f2_import 任务信息}。

    信息包含 ``created_at`` / ``status`` / ``error``，供到期计算与失败展示使用。
    兼容三类历史任务：
    1. 本功能创建的专属排期任务：按 ``f2_schedule_ids`` 命中时**同时核对**
       ``f2_schedule_author_sec_user_ids``（防 SQLite 主键复用把旧任务误归属
       到新建排期）；无 sec 标记的异常/历史任务仍按 id 兜底；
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
            select(
                TaskQueue.id,
                TaskQueue.created_at,
                TaskQueue.status,
                TaskQueue.error,
                TaskQueue.result,
            )
            .where(
                TaskQueue.type == "f2_import",
                TaskQueue.created_at >= _task_history_cutoff(now),
            )
            .order_by(TaskQueue.created_at.desc(), TaskQueue.id.desc())
        )
    ).all()

    by_id = {s.id: s for s in schedules}
    latest: dict[int, dict[str, Any]] = {}

    for _task_id, created_at, status, error, raw_result in rows:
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
            # 专属任务 id 命中时若任务带有 sec 标记，必须同属该作者；否则视为
            # 主键复用产生的旧任务，不能归属到当前排期。
            schedule_id_matches = sid in schedule_ids and (
                not sec_ids or schedule.author_sec_user_id in sec_ids
            )
            if (
                schedule_id_matches
                or schedule.author_sec_user_id in sec_ids
                or schedule.author_sec_user_id in profile_secs
                or (schedule_name and schedule_name in author_names)
                or all_authors
            ):
                latest[sid] = {
                    "created_at": created_at,
                    "status": str(status or ""),
                    "error": error,
                }

    # 只保留明确存在的调度行，避免把未知 id 带进返回。
    return {sid: info for sid, info in latest.items() if sid in by_id}


async def latest_author_task_times(
    db: AsyncSession, schedules: list[F2AuthorSchedule]
) -> dict[int, datetime]:
    """兼容接口：返回 {排期 id: 该博主最近一次 f2_import 任务创建时间}。"""
    info = await latest_author_task_info(db, schedules)
    return {sid: item["created_at"] for sid, item in info.items()}


def _task_times_from_info(info: dict[int, dict[str, Any]]) -> dict[int, datetime]:
    return {sid: item["created_at"] for sid, item in info.items()}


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
    info = await latest_author_task_info(db, [schedule])
    times = _task_times_from_info(info)
    return _serialize(
        schedule, _last_activity_at(schedule, times), info.get(schedule.id)
    )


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
    info = await latest_author_task_info(db, rows)
    times = _task_times_from_info(info)
    return [
        _serialize(row, _last_activity_at(row, times), info.get(row.id))
        for row in rows
    ]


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
    authors = await asyncio.to_thread(eligible_authors)
    author = authors.get(sec)
    if author is None:
        reason = await asyncio.to_thread(eligibility_error)
        raise HTTPException(
            status_code=400,
            detail=f"无法为该账号创建排期：{reason}",
        )
    author_name = str(author.get("nickname") or sec)[:128]
    schedule = F2AuthorSchedule(
        author_sec_user_id=sec,
        author_name=author_name,
        enabled=data.enabled,
        interval_minutes=data.interval_minutes,
        since_days=data.since_days,
    )
    db.add(schedule)
    try:
        await db.commit()
    except IntegrityError:
        # 查重与插入之间的并发窗口：唯一索引兜底，转 409 而不是 500
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail=f"博主 {author_name} 已有独立排期，请直接编辑或删除后重建",
        ) from None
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

    # 必须写归一化名：f2_import 执行阶段会用 authors（归一化集合）与白名单
    # allowed_keys（也是归一化名）求交集，传原始昵称（如带 √/尾部数字）会导致
    # 下载完成但入库计划把全部文件过滤掉（0 入库）。
    normalized = list(
        dict.fromkeys(
            name
            for name in (_normalized_author_name(author) for author in authors)
            if name
        )
    )
    if not normalized:
        raise ValueError("排期任务缺少可用的归一化博主昵称")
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
    authors_map = await asyncio.to_thread(eligible_authors)
    author = authors_map.get(schedule.author_sec_user_id)
    if author is None:
        reason = await asyncio.to_thread(eligibility_error)
        raise HTTPException(
            status_code=400,
            detail=f"无法执行该排期：{reason}",
        )
    if not _normalized_author_name(author):
        raise HTTPException(
            status_code=400,
            detail="无法执行该排期：博主昵称为空或无法归一化",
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

    # 先只读任务历史（异步 DB），判断哪些排期到期；未到期时不触碰 f2 用户库。
    latest_info = await latest_author_task_info(db, schedules)
    latest_times = _task_times_from_info(latest_info)
    now = utcnow()
    changed = False
    due_candidates: list[tuple[F2AuthorSchedule, datetime]] = []
    for schedule in schedules:
        info = latest_info.get(schedule.id)
        failure_message = _task_failure_message(info)
        if failure_message is not None:
            # 最近一次排期任务失败/取消：回写错误供界面展示，并走短退避重试
            changed = _set_error(schedule, failure_message) or changed
        interval = max(1, int(schedule.interval_minutes or 1440))
        last_at = _last_activity_at(schedule, latest_times)
        if failure_message is not None:
            retry_delay = min(interval, _FAILED_RETRY_DELAY_MINUTES)
            base_at = last_at or (info.get("created_at") if info else None)
            if base_at is not None and now < base_at + timedelta(minutes=retry_delay):
                continue
            due_at = (
                base_at + timedelta(minutes=retry_delay)
                if base_at is not None
                else now
            )
        else:
            if last_at is not None and now < last_at + timedelta(minutes=interval):
                continue
            due_at = last_at + timedelta(minutes=interval) if last_at is not None else now
        due_candidates.append((schedule, due_at))

    if not due_candidates:
        if changed:
            await db.commit()
        return 0

    # 只有存在到期排期时才构造可排期账号（同步 sqlite 读放线程池，避免阻塞事件循环）。
    authors_map = await asyncio.to_thread(eligible_authors)
    if not authors_map:
        reason = await asyncio.to_thread(eligibility_error)
        for schedule in schedules:
            changed = _set_error(schedule, reason) or changed
        if changed:
            await db.commit()
        return 0

    missing_reason: str | None = None
    due_groups: dict[int, list[tuple[F2AuthorSchedule, dict[str, Any], datetime]]] = defaultdict(list)
    for schedule, due_at in due_candidates:
        author = authors_map.get(schedule.author_sec_user_id)
        if author is None:
            if missing_reason is None:
                missing_reason = await asyncio.to_thread(eligibility_error)
            changed = _set_error(schedule, missing_reason) or changed
            continue
        if not _normalized_author_name(author):
            changed = (
                _set_error(schedule, "博主昵称为空或无法归一化，无法创建排期任务")
                or changed
            )
            continue
        effective_since_days = int(
            schedule.since_days
            if schedule.since_days is not None
            else settings.f2_fetch_since_days
        )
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
