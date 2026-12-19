"""Spider_XHS 采集任务（task type: ``spider_xhs_fetch``）。

方案 A 执行链路：
1. 校验外部 Spider_XHS 仓库 + 独立 Python 环境 + 项目内小红书 Cookie；
2. 子进程运行 ``scripts/spider_xhs_bridge.py``（独立环境），下载媒体并输出
   manifest.json；
3. ``importer`` 逐媒体校验/去重/入库（source_type=scraper，按笔记 URL 归属）；
4. 汇总导入结果写回任务 ``result``，任务状态由 worker 统一维护。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.scraper import ScraperTask
from app.models.task import TaskQueue
from app.services.spider_xhs import bridge
from app.services.spider_xhs.importer import import_spider_xhs_manifest
from app.services.spider_xhs.task_results import record_task_imported_ids
from app.services.task_runners.common import (
    PermanentTaskError,
    RecoverableTaskError,
    is_cancelled,
    utcnow,
)

logger = logging.getLogger(__name__)

_COMMENTS_PREVIEW_LIMIT = 50


class SpiderXhsTaskConflict(RuntimeError):
    """已有进行中的小红书采集/同步任务，拒绝并发创建。"""


async def find_active_spider_xhs_task_id(db: AsyncSession) -> int | None:
    """返回进行中的 Spider_XHS 采集任务 ID（无则 None）。"""
    return (
        await db.execute(
            select(TaskQueue.id)
            .where(
                TaskQueue.type == "spider_xhs_fetch",
                TaskQueue.status.in_(["pending", "running"]),
            )
            .order_by(TaskQueue.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _ensure_xhs_idle(db: AsyncSession) -> None:
    """同一时间只允许一条小红书采集相关任务，避免并发访问加重风控。"""
    scraper_id = (
        await db.execute(
            select(ScraperTask.id)
            .where(
                ScraperTask.platform == "xiaohongshu",
                ScraperTask.status.in_(["pending", "running"]),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if scraper_id is not None:
        raise SpiderXhsTaskConflict("已有小红书采集任务正在运行或排队，请等待完成或取消后再试")
    row = (
        await db.execute(
            select(TaskQueue.type, TaskQueue.id)
            .where(
                TaskQueue.type.in_(["spider_xhs_fetch", "xhs_follow_sync"]),
                TaskQueue.status.in_(["pending", "running"]),
            )
            .order_by(TaskQueue.id.desc())
            .limit(1)
        )
    ).first()
    if row is not None:
        task_type, task_id = row
        if task_type == "spider_xhs_fetch":
            raise SpiderXhsTaskConflict(f"已有进行中的 Spider_XHS 采集任务（#{task_id}），请等待完成后再试")
        raise SpiderXhsTaskConflict(f"已有进行中的小红书关注同步任务（#{task_id}），请等待完成后再试")


async def create_spider_xhs_fetch_task(db: AsyncSession, payload: dict[str, Any]) -> TaskQueue:
    """创建 Spider_XHS 采集任务（载荷：mode/query/url/limit/sort_type/note_type）。

    Raises:
        SpiderXhsTaskConflict: 已有进行中的小红书采集/关注同步任务。
    """
    await _ensure_xhs_idle(db)
    task = TaskQueue(
        type="spider_xhs_fetch",
        status="pending",
        progress=0,
        total=0,
        done=0,
        result=dict(payload),
        max_retries=1,
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    logger.info("已创建 Spider_XHS 采集任务: #%s mode=%s", task.id, payload.get("mode"))
    return task


def _precheck() -> None:
    """执行前检查外部环境、桥接脚本与 Cookie 文件。"""
    status = bridge.spider_xhs_status()
    if not status["available"]:
        raise PermanentTaskError("Spider_XHS 未就绪：" + "；".join(status.get("reasons") or ["未知原因"]))
    cookie_file = bridge.cookie_file_path()
    if not cookie_file.is_file():
        raise PermanentTaskError(
            "未找到小红书 Cookie（storage/cookies/xiaohongshu_cookies.json），"
            "请先在采集管理页导入或一键获取 Cookie 后重试"
        )


async def execute_spider_xhs_fetch(db: AsyncSession, task: TaskQueue) -> None:
    """执行 Spider_XHS 桥接采集并导入素材库。"""
    payload = dict(task.result or {})
    mode = str(payload.get("mode") or "search")
    _precheck()
    if await is_cancelled(db, task):
        task.status = "cancelled"
        task.updated_at = utcnow()
        await db.commit()
        return

    try:
        bridge_result = await bridge.run_bridge(task.id, payload)
    except asyncio.CancelledError:
        raise
    except bridge.SpiderXhsTimeoutError as exc:
        raise RecoverableTaskError(str(exc)) from exc
    except bridge.SpiderXhsBridgeError as exc:
        raise PermanentTaskError(str(exc)) from exc

    try:
        manifest = bridge.load_manifest(bridge_result.manifest_path)
    except bridge.SpiderXhsBridgeError as exc:
        raise PermanentTaskError(str(exc)) from exc
    if mode == "comments" and not isinstance(manifest.get("comments"), list):
        raise PermanentTaskError("Spider_XHS 评论结果格式异常（comments 不是列表）")
    raw_comments = manifest.get("comments")
    comments_list = raw_comments if isinstance(raw_comments, list) else []
    comments_preview = comments_list[:_COMMENTS_PREVIEW_LIMIT]
    notes = manifest.get("notes") if isinstance(manifest.get("notes"), list) else []
    total_media = sum(
        len(note.get("media_files") or [])
        for note in notes
        if isinstance(note, dict) and isinstance(note.get("media_files"), list)
    )
    task.total = total_media
    task.done = 0
    task.progress = 0
    task.updated_at = utcnow()
    await db.commit()

    def _on_progress(done: int, total: int) -> None:
        task.done = min(done, max(total, 0))
        task.progress = round(done / total * 100) if total else 100

    try:
        stats = await import_spider_xhs_manifest(
            db,
            bridge_result.manifest_path,
            bridge_result.output_dir,
            task_id=task.id,
            on_progress=_on_progress,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 —— 入库异常转成永久任务错误便于展示
        logger.exception("Spider_XHS 入库异常 task=%s: %s", task.id, exc)
        raise PermanentTaskError(f"Spider_XHS 结果入库失败: {type(exc).__name__}: {exc}") from exc

    task.done = stats["total_media"]
    task.progress = 100
    task.error = None
    task.updated_at = utcnow()
    task.result = {
        **payload,
        "notes_found": stats["notes_found"],
        "total_media": stats["total_media"],
        "imported": stats["imported"],
        "skipped_duplicate": stats["skipped_duplicate"],
        "skipped_seen": stats["skipped_seen"],
        "failed": stats["failed"],
        "comments_count": stats["comments_count"],
        "comments": comments_preview,
        "comments_truncated": len(comments_list) > len(comments_preview),
        "errors": stats["errors"][:50],
        "bridge_errors": stats["bridge_errors"][:50],
        "manifest_path": str(bridge_result.manifest_path),
        "log_path": str(bridge_result.log_path),
        "batch_id": f"spider-xhs-{task.id}",
        "message": (
            f"Spider_XHS {mode} 完成：笔记 {stats['notes_found']} 篇，"
            f"媒体 {stats['total_media']} 个，入库 {stats['imported']}，"
            f"内容重复 {stats['skipped_duplicate']}，已见跳过 {stats['skipped_seen']}，"
            f"失败 {stats['failed']}"
        ),
    }
    batch_path = await asyncio.to_thread(record_task_imported_ids, task.id, stats.get("imported_ids") or [])
    task.result["batch_file"] = str(batch_path)
    await db.commit()
    logger.info(
        "Spider_XHS 任务完成: #%s notes=%s media=%s imported=%s skipped=%s failed=%s",
        task.id,
        stats["notes_found"],
        stats["total_media"],
        stats["imported"],
        stats["skipped_duplicate"] + stats["skipped_seen"],
        stats["failed"],
    )
    if (
        mode != "comments"
        and stats["notes_found"] == 0
        and stats["total_media"] == 0
        and (stats["bridge_errors"] or stats["errors"])
    ):
        detail = stats["bridge_errors"] or stats["errors"]
        raise PermanentTaskError(
            "Spider_XHS 未获取到任何笔记：" + str(detail[0] if detail else "无有效结果")[:300]
        )
