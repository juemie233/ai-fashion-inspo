"""采集管理写操作服务：f2 自动获取开关/修复、关注同步与话题榜查询。

从 ``app/routers/scraper.py`` 下沉；路由层只保留 Query/Depends 参数校验与调用。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.utils.time import format_utc


async def set_f2_auto(
    enabled: bool,
    interval_hours: int | None,
    skip_live: bool | None,
    mode: str | None,
    collect_ids: str | None,
    persist: bool,
    db: AsyncSession,
) -> dict:
    """开关 f2 每日自动获取素材（f2 增量下载 → 去重 → 入库）。

    与手动入口同一条链路，区别是由后端调度循环按间隔自动创建任务；到期判定见
    `maybe_schedule_auto_import`（已有任务在跑或未到间隔则跳过）。
    ``mode`` 决定自动跑哪个入口（博主主页作品 / 我的喜欢 / 我的收藏）。
    配置写入 settings 并（默认）持久化到 .env，重启后保持。
    """
    from app.config import settings
    from app.routers.ai_shared import _update_env_file
    from app.services.task_runner import get_f2_auto_status

    # 先完成全部校验再改 settings：否则 422 返回失败，但进程内开关/模式已经被改掉。
    normalized_collect_ids: str | None = None
    if collect_ids is not None:
        parsed_ids = [item.strip() for item in collect_ids.split(",") if item.strip()]
        if any(not item.isdigit() for item in parsed_ids):
            raise HTTPException(
                status_code=422,
                detail="collect_ids 必须是收藏夹数字 ID（逗号分隔）",
            )
        normalized_collect_ids = ",".join(dict.fromkeys(parsed_ids))

    settings.f2_import_auto_enabled = enabled
    if interval_hours is not None:
        settings.f2_import_interval_hours = interval_hours
    if skip_live is not None:
        settings.f2_import_auto_skip_live = skip_live
    if mode is not None:
        settings.f2_import_auto_mode = mode
    if normalized_collect_ids is not None:
        settings.f2_import_auto_collect_ids = normalized_collect_ids

    if persist:
        updates = {"F2_IMPORT_AUTO_ENABLED": "true" if enabled else "false"}
        if interval_hours is not None:
            updates["F2_IMPORT_INTERVAL_HOURS"] = str(interval_hours)
        if skip_live is not None:
            updates["F2_IMPORT_AUTO_SKIP_LIVE"] = "true" if skip_live else "false"
        if mode is not None:
            updates["F2_IMPORT_AUTO_MODE"] = mode
        if collect_ids is not None:
            updates["F2_IMPORT_AUTO_COLLECT_IDS"] = settings.f2_import_auto_collect_ids
        await _update_env_file(updates)

    status = await get_f2_auto_status(db)
    mode_label = {
        "post": "博主主页作品",
        "like": "我的喜欢",
        "collection": "我的收藏",
    }.get(status["mode"], status["mode"])
    return {
        "message": f"每日自动获取素材已{'开启' if enabled else '关闭'}"
        f"（间隔 {status['interval_hours']} 小时，入口：{mode_label}）",
        "auto": status,
    }


async def repair_f2_auto(
    persist: bool,
    db: AsyncSession,
) -> dict:
    """检测并修复「每日自动获取」的配置漂移。

    用于用户遇到「开关看起来开着但一直不跑 / 收藏模式没有选夹」时的一键自检：
    - 模式非法 → 回退 post；
    - 收藏模式没有配置收藏夹 → 关闭自动获取（避免每 30 秒空转），提示先选夹；
    - 我的列表模式缺主页链接 / f2 不可用 → 关闭自动获取；
    - 把当前运行时配置重新写回 .env，修复 `.env` 与进程内配置不一致。

    只做保守修复，不会自动开启自动获取，也不会自动替用户选收藏夹。
    """
    from app.config import settings
    from app.routers.ai_shared import _update_env_file
    from app.services.task_runner import get_f2_auto_status
    from app.services.task_runners.f2_import import auto_collect_ids

    issues: list[str] = []
    repairs: list[str] = []
    warnings: list[str] = []

    raw_mode = str(settings.f2_import_auto_mode or "post")
    if raw_mode not in ("post", "like", "collection"):
        issues.append(f"自动获取模式非法：{raw_mode}")
        settings.f2_import_auto_mode = "post"
        repairs.append("已将自动获取模式回退为「博主主页作品」")

    status = await get_f2_auto_status(db)
    if status["enabled"]:
        mode = str(status["mode"] or "post")
        if mode == "post":
            ready = bool(status["available"])
            not_ready_reason = str(status["reason"])
        else:
            ready = bool(status["like_available"])
            not_ready_reason = str(status["like_reason"])
        if not ready:
            issues.append(f"自动获取当前模式不可用：{not_ready_reason}")
            settings.f2_import_auto_enabled = False
            repairs.append("已关闭自动获取（当前模式不可用）")
        elif mode == "collection" and not auto_collect_ids():
            issues.append("收藏模式已开启，但还没有选择自动收藏夹")
            settings.f2_import_auto_enabled = False
            repairs.append("已先关闭自动获取；请选择自动收藏夹后再重新开启")
        elif status["running_task_id"] is not None:
            warnings.append(f"当前已有采集任务 #{status['running_task_id']} 在执行")

    # 把生效配置写回 .env，修复「界面显示 / 进程内配置 / 文件」三者漂移。
    if persist:
        await _update_env_file(
            {
                "F2_IMPORT_AUTO_ENABLED": ("true" if settings.f2_import_auto_enabled else "false"),
                "F2_IMPORT_INTERVAL_HOURS": str(settings.f2_import_interval_hours),
                "F2_IMPORT_AUTO_SKIP_LIVE": ("true" if settings.f2_import_auto_skip_live else "false"),
                "F2_IMPORT_AUTO_MODE": str(settings.f2_import_auto_mode),
                "F2_IMPORT_AUTO_COLLECT_IDS": str(settings.f2_import_auto_collect_ids or ""),
            }
        )
        repairs.append("已把生效配置同步写入 .env")
    return {
        "ok": not issues,
        "issues": issues,
        "warnings": warnings,
        "repairs": repairs,
        "auto": await get_f2_auto_status(db),
    }


async def create_xhs_follow_sync(
    db: AsyncSession,
) -> dict:
    """提交「同步我的小红书关注列表」后台任务。

    拉取当前登录账号的关注列表，幂等登记/补全小红书博主；同步完成后可在
    「小红书博主自动采集」中为博主开启定时增量采集。
    """

    from app.config import settings
    from app.services.scraper.process import has_active_platform_scraper_task
    from app.services.task_runners.xhs_follow_sync import (
        create_xhs_follow_sync_task,
    )
    from app.services.task_runners.spider_xhs_fetch import (
        find_active_spider_xhs_task_id,
    )

    if await has_active_platform_scraper_task(db, "xiaohongshu"):
        raise HTTPException(
            status_code=409,
            detail="已有小红书采集任务正在运行或排队，请等待完成后再同步关注列表",
        )
    spider_task_id = await find_active_spider_xhs_task_id(db)
    if spider_task_id is not None:
        raise HTTPException(
            status_code=409,
            detail=(f"已有进行中的 Spider_XHS 采集任务（#{spider_task_id}），请等待完成后再同步关注列表"),
        )
    cookie_path = Path(settings.storage_root) / "cookies" / "xiaohongshu_cookies.json"
    if not cookie_path.exists():
        raise HTTPException(
            status_code=400,
            detail=(
                "未找到小红书 Cookie（storage/cookies/xiaohongshu_cookies.json），"
                "请先在源配置页导入小红书 Cookie 后再同步关注列表"
            ),
        )
    task, running_id = await create_xhs_follow_sync_task(db)
    if task is None:
        raise HTTPException(
            status_code=409,
            detail=f"已有进行中的小红书关注同步任务（#{running_id}）",
        )
    return {
        "task_id": task.id,
        "message": "已提交小红书关注列表同步任务",
    }


async def scraper_hashtags(
    sort: str,
    min_count: int,
    limit: int,
    platform: str | None,
    db: AsyncSession,
) -> dict:
    """采集话题标签存档：详情页提取的 #话题 按平台隔离统计。

    供「话题 → 定时采集关键词」闭环：定时计划配置页按热度勾选话题
    写入计划 keywords。sort=count（按出现次数）/ recent（按最近出现）；
    platform 传入时只返回该平台（小红书/抖音），不传保持全量兼容。
    """
    from sqlalchemy import select

    from app.models.person import Blogger
    from app.models.scraper import ScraperHashtag

    stmt = (
        select(
            ScraperHashtag.name,
            ScraperHashtag.platform,
            ScraperHashtag.seen_count,
            ScraperHashtag.last_seen_at,
            ScraperHashtag.source_kind,
            ScraperHashtag.source_id,
            Blogger.name.label("blogger_name"),
        )
        .outerjoin(Blogger, Blogger.id == ScraperHashtag.source_id)
        .where(ScraperHashtag.seen_count >= min_count)
    )
    if platform:
        stmt = stmt.where(ScraperHashtag.platform == platform)
    if sort == "recent":
        stmt = stmt.order_by(ScraperHashtag.last_seen_at.desc(), ScraperHashtag.seen_count.desc())
    else:
        stmt = stmt.order_by(ScraperHashtag.seen_count.desc(), ScraperHashtag.last_seen_at.desc())
    stmt = stmt.limit(limit)
    rows = (await db.execute(stmt)).all()
    return {
        "items": [
            {
                "name": r[0],
                "platform": r[1],
                "seen_count": r[2],
                "last_seen_at": format_utc(r[3]),
                "source_kind": r[4],
                "source_id": r[5],
                "blogger_name": r[6],
            }
            for r in rows
        ],
        "total": len(rows),
    }
