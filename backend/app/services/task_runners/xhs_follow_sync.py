"""小红书关注列表同步任务（task type: ``xhs_follow_sync``）。

把当前小红书登录账号的「我关注的用户」同步/登记到博主库：
- 关注列表走 ``XiaohongshuScraper.list_following_sync``（复用已导入的 Cookie，
  不打开详情页、不访问主页）；
- 按平台 UID 幂等 upsert 小红书博主，补齐缺失的主页链接 / 平台用户 ID；
- 已有博主不覆盖手动改过的昵称/主页，只补空缺字段；新关注创建为已登记博主，
  供后续「小红书博主自动采集」排期使用；
- 同类型任务同时只允许一个（由 API 入口与这里双重检查）。
"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.person import Blogger
from app.models.task import TaskQueue
from app.services.task_runners.common import (
    PermanentTaskError,
    is_cancelled,
    utcnow,
)

logger = logging.getLogger(__name__)

_XHS_COOKIE_FILE = "xiaohongshu_cookies.json"
_XHS_PROFILE_PREFIX = "https://www.xiaohongshu.com/user/profile/"


def _profile_url(uid: str) -> str:
    return f"{_XHS_PROFILE_PREFIX}{uid}"


def _profile_uid(profile_url: str | None) -> str:
    """从主页链接提取 uid（兼容带 query 的历史链接）。"""
    raw = str(profile_url or "").split("?", 1)[0].rstrip("/")
    marker = "/user/profile/"
    if marker not in raw:
        return ""
    return raw.split(marker, 1)[1].strip("/")


async def create_xhs_follow_sync_task(
    db: AsyncSession,
) -> tuple[TaskQueue | None, int | None]:
    """创建小红书关注同步任务；已有进行中任务时返回 (None, 进行中任务 id)。"""
    running_id = (
        await db.execute(
            select(TaskQueue.id)
            .where(
                TaskQueue.type == "xhs_follow_sync",
                TaskQueue.status.in_(["pending", "running"]),
            )
            .order_by(TaskQueue.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if running_id is not None:
        return None, int(running_id)
    task = TaskQueue(
        type="xhs_follow_sync",
        status="pending",
        progress=0,
        total=0,
        done=0,
        result={},
        max_retries=2,
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    logger.info("已创建小红书关注同步任务: #%s", task.id)
    return task, None


async def execute_xhs_follow_sync(db: AsyncSession, task: TaskQueue) -> None:
    """拉取小红书关注列表并幂等登记/补全小红书博主。"""
    cookie_path = Path(settings.storage_root) / "cookies" / _XHS_COOKIE_FILE
    if not cookie_path.exists():
        raise PermanentTaskError(
            "未找到小红书 Cookie（storage/cookies/xiaohongshu_cookies.json），"
            "请先在采集管理页导入小红书 Cookie 后重试"
        )

    from app.scrapers.xiaohongshu import XiaohongshuScraper

    scraper = XiaohongshuScraper(
        headless=settings.scraper_browser_headless,
        cookie_file=str(cookie_path),
    )
    loop = asyncio.get_event_loop()
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="xhs-follow-sync")
    rows: list[dict] = []
    try:
        rows = await loop.run_in_executor(executor, scraper.list_following_sync)
    finally:
        try:
            await loop.run_in_executor(executor, scraper.close_sync)
        except Exception as exc:  # noqa: BLE001 关闭失败不影响同步结果
            logger.debug(
                "execute_xhs_follow_sync: 关闭浏览器异常（预期降级）：%s", exc
            )
        executor.shutdown(wait=False)

    if await is_cancelled(db, task):
        task.status = "cancelled"
        task.updated_at = utcnow()
        await db.commit()
        return
    if not rows:
        raise PermanentTaskError(
            "小红书关注列表为空或接口异常：请确认 Chrome 中已登录小红书后重试"
        )

    existing_bloggers = (
        await db.execute(
            select(Blogger).where(Blogger.platform == "xiaohongshu")
        )
    ).scalars().all()
    # 先按精确 platform_user_id，再用主页 URL 里的 uid 兜底匹配旧数据
    by_uid: dict[str, Blogger] = {}
    for blogger in existing_bloggers:
        uid = str(blogger.platform_user_id or "").strip()
        if uid and uid not in by_uid:
            by_uid[uid] = blogger
    for blogger in existing_bloggers:
        uid = _profile_uid(blogger.profile_url)
        if uid and uid not in by_uid:
            by_uid[uid] = blogger

    now = utcnow()
    followed_uids = {
        str(row.get("uid") or "").strip()[:128]
        for row in rows
        if str(row.get("uid") or "").strip()
    }
    if not followed_uids:
        raise PermanentTaskError(
            "小红书关注列表未解析到有效 UID：请确认 Chrome 登录态后重试"
        )
    followed_existing = 0
    not_followed = 0
    unknown_follow = 0
    # 关注列表是本次同步的当前关注集合；没出现在列表里的旧小红书博主
    # 标记为未关注，供排期/全量候选按关注口径筛选；缺 UID 的无法判断记 NULL。
    for blogger in existing_bloggers:
        blogger.xhs_follow_synced_at = now
        uid = (
            str(blogger.platform_user_id or "").strip()
            or _profile_uid(blogger.profile_url)
        )
        if not uid:
            blogger.xhs_followed = None
            unknown_follow += 1
        elif uid in followed_uids:
            blogger.xhs_followed = True
            followed_existing += 1
        else:
            blogger.xhs_followed = False
            not_followed += 1

    created = 0
    updated = 0
    unchanged = 0
    skipped = 0
    task.total = len(rows)
    task.done = 0
    for idx, row in enumerate(rows, 1):
        uid = str(row.get("uid") or "").strip()[:128]
        if not uid:
            skipped += 1
            task.done = idx
            continue
        nickname = str(row.get("nickname") or "").strip()[:128] or uid
        profile_url = _profile_url(uid)
        blogger = by_uid.get(uid)
        if blogger is None:
            blogger = Blogger(
                name=nickname,
                platform="xiaohongshu",
                platform_user_id=uid,
                profile_url=profile_url,
                source="manual",
                xhs_followed=True,
                xhs_follow_synced_at=now,
            )
            db.add(blogger)
            by_uid[uid] = blogger
            created += 1
        else:
            changed = False
            if not str(blogger.platform_user_id or "").strip():
                blogger.platform_user_id = uid
                changed = True
            if not str(blogger.profile_url or "").strip():
                blogger.profile_url = profile_url
                changed = True
            if not str(blogger.name or "").strip():
                blogger.name = nickname
                changed = True
            if changed:
                updated += 1
            else:
                unchanged += 1
        task.done = idx
        if idx % 50 == 0:
            task.progress = round(idx / max(1, len(rows)) * 100)
            task.updated_at = utcnow()
            await db.commit()

    task.progress = 100
    task.updated_at = utcnow()
    task.result = {
        **(task.result or {}),
        "following_total": len(rows),
        "created": created,
        "updated": updated,
        "unchanged": unchanged,
        "skipped": skipped,
        "followed": followed_existing + created,
        "not_followed": not_followed,
        "unknown": unknown_follow,
        "message": (
            f"关注列表 {len(rows)} 人：新增 {created} 位博主，"
            f"补全 {updated} 位，未变 {unchanged} 位"
            + (f"，跳过 {skipped} 位" if skipped else "")
        ),
    }
    await db.commit()
    logger.info(
        "小红书关注同步任务结束: #%s 关注 %s 新增 %s 补全 %s 跳过 %s",
        task.id,
        len(rows),
        created,
        updated,
        skipped,
    )
