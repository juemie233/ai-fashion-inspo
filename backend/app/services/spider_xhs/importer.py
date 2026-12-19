"""把 Spider_XHS 桥接 manifest 中的笔记媒体导入本地素材库。

导入语义与项目既有采集链路保持一致：
- 媒体合法性复用 ``file_service.validate_media``，大小受上传上限约束；
- 去重：内容 SHA-256 去重 + ``scraper_seen_urls`` 已见/墓碑 URL 去重
  （导入前检查笔记 URL 与媒体 URL；笔记无失败项时登记笔记 URL，每个媒体入库后登记媒体 URL）；
- 入库字段：source_type=scraper、source_url=笔记页 URL、source_author=昵称、
  caption=正文/标题、media_type=image/video、quality_status=pending；
- 图片/视频缩略图复用 ``file_service.generate_thumbnail``（视频 ffmpeg 首帧）；
- 若本地人物库已有同 user_id / 主页的小红书博主则自动建立博主关联；
- 登记向量回填；不自动触发 AI 打标，不修改素材原有标签。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.inspiration import Inspiration
from app.models.person import Blogger, InspirationBlogger
from app.models.scraper import ScraperSeenURL
from app.services import file_service
from app.services.inspiration_dedupe import find_duplicate_by_hash
from app.services.spider_xhs.identity import spider_xhs_platform_id
from app.utils.file_hash import file_sha256
from app.utils.time import utcnow

logger = logging.getLogger(__name__)

_VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def _load_manifest_dict(manifest_path: Path) -> dict[str, Any]:
    try:
        data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"读取 Spider_XHS manifest 失败: {manifest_path} — {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Spider_XHS manifest 不是 JSON 对象: {manifest_path}")
    return data


async def _load_seen_urls(db: AsyncSession, urls: set[str]) -> set[str]:
    """批量读取 scraper_seen_urls 中已存在的 URL（每批 500 防 SQLite 变量上限）。"""
    if not urls:
        return set()
    unique = sorted(url for url in urls if url)
    seen: set[str] = set()
    for start in range(0, len(unique), 500):
        chunk = unique[start : start + 500]
        rows = await db.execute(select(ScraperSeenURL.source_url).where(ScraperSeenURL.source_url.in_(chunk)))
        seen.update(str(row[0]) for row in rows.all() if row[0])
    return seen


async def _find_blogger_id(db: AsyncSession, user_id: str, home_url: str) -> int | None:
    """按小红书 platform_user_id / 主页链接匹配本地已登记博主。"""
    conditions = []
    if user_id:
        conditions.append(Blogger.platform_user_id == user_id)
    if home_url:
        conditions.append(Blogger.profile_url == home_url)
    if not conditions:
        return None
    result = await db.execute(
        select(Blogger.id).where(Blogger.platform == "xiaohongshu", or_(*conditions)).limit(1)
    )
    return result.scalar_one_or_none()


def _resolve_media_type(raw_type: str, source_path: Path) -> str:
    if raw_type in ("image", "video"):
        return raw_type
    suffix = source_path.suffix.lower()
    if suffix in _VIDEO_EXTS:
        return "video"
    if suffix in _IMAGE_EXTS:
        return "image"
    return "image"


def _pick_extension(media_type: str, source_path: Path) -> str:
    suffix = source_path.suffix.lower()
    allowed = _VIDEO_EXTS if media_type == "video" else _IMAGE_EXTS
    if suffix in allowed:
        return suffix
    return ".mp4" if media_type == "video" else ".jpg"


async def import_spider_xhs_manifest(
    db: AsyncSession,
    manifest_path: Path,
    output_dir: Path,
    *,
    task_id: int | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """将 manifest 中的笔记媒体导入素材库，返回导入统计。

    Args:
        db: 数据库会话（导入路径逐个媒体提交，单条失败只回滚当前条）
        manifest_path: 桥接输出的 manifest.json
        output_dir: 桥接媒体输出目录（manifest 中 path 相对它）
        task_id: 关联任务 ID（仅用于日志）
        on_progress: 可选进度回调 ``on_progress(done, total)``
    """
    manifest = _load_manifest_dict(manifest_path)
    notes = manifest.get("notes")
    notes = [note for note in notes if isinstance(note, dict)] if isinstance(notes, list) else []
    output_root = Path(output_dir).resolve()
    today = utcnow().strftime("%Y-%m")

    total_media = sum(
        len(note.get("media_files") or []) for note in notes if isinstance(note.get("media_files"), list)
    )
    stats: dict[str, Any] = {
        "notes_found": len(notes),
        "total_media": total_media,
        "imported": 0,
        "skipped_duplicate": 0,
        "skipped_seen": 0,
        "failed": 0,
        "errors": [],
        "bridge_errors": manifest.get("errors") if isinstance(manifest.get("errors"), list) else [],
        "comments_count": len(manifest.get("comments") or [])
        if isinstance(manifest.get("comments"), list)
        else 0,
        "imported_ids": [],
    }

    candidate_urls: set[str] = set()
    for note in notes:
        note_url = note.get("note_url")
        if isinstance(note_url, str) and note_url:
            candidate_urls.add(note_url)
        media_files = note.get("media_files")
        if isinstance(media_files, list):
            for media in media_files:
                if isinstance(media, dict) and isinstance(media.get("url"), str):
                    candidate_urls.add(media["url"])
    seen_urls = await _load_seen_urls(db, candidate_urls)

    blogger_cache: dict[tuple[str, str], int | None] = {}
    processed = 0

    def _advance() -> None:
        nonlocal processed
        processed += 1
        if on_progress is not None:
            on_progress(processed, total_media)

    for note in notes:
        note_id = str(note.get("note_id") or "").strip()
        note_url = str(note.get("note_url") or "").strip()
        media_files = note.get("media_files")
        if not isinstance(media_files, list):
            media_files = []
        if not note_id or not note_url:
            stats["failed"] += len(media_files) or 1
            stats["errors"].append(
                {
                    "note_id": note_id,
                    "error": "笔记记录缺少 note_id 或 note_url",
                }
            )
            for _ in media_files:
                _advance()
            continue
        if note_url in seen_urls:
            stats["skipped_seen"] += len(media_files)
            for _ in media_files:
                _advance()
            continue

        user_id = str(note.get("user_id") or "").strip()
        home_url = str(note.get("home_url") or "").strip()
        cache_key = (user_id, home_url)
        if cache_key not in blogger_cache:
            blogger_cache[cache_key] = await _find_blogger_id(db, user_id, home_url)
        blogger_id = blogger_cache[cache_key]
        nickname = str(note.get("nickname") or "").strip()[:128] or None
        caption = str(note.get("desc") or "").strip() or str(note.get("title") or "").strip() or None

        note_failed = False
        for media_index, media in enumerate(media_files):
            _advance()
            if not isinstance(media, dict):
                note_failed = True
                stats["failed"] += 1
                stats["errors"].append({"note_id": note_id, "error": "media 记录不是对象"})
                continue
            media_url = str(media.get("url") or "").strip()
            if media_url and media_url in seen_urls:
                stats["skipped_seen"] += 1
                continue
            rel_media = media.get("path")
            if not isinstance(rel_media, str) or not rel_media.strip():
                note_failed = True
                stats["failed"] += 1
                stats["errors"].append({"note_id": note_id, "error": "media.path 缺失"})
                continue
            source_path = (output_root / rel_media).resolve()
            if not source_path.is_relative_to(output_root):
                note_failed = True
                stats["failed"] += 1
                stats["errors"].append(
                    {
                        "note_id": note_id,
                        "error": f"媒体路径越界：{rel_media}",
                    }
                )
                continue
            if not source_path.is_file():
                note_failed = True
                stats["failed"] += 1
                stats["errors"].append(
                    {
                        "note_id": note_id,
                        "error": f"媒体文件不存在：{rel_media}",
                    }
                )
                continue

            media_type = _resolve_media_type(str(media.get("type") or ""), source_path)
            dest: Path | None = None
            rel_path: str | None = None
            thumb: str | None = None
            rel_thumb: str | None = None
            try:
                size = source_path.stat().st_size
                limit_mb = (
                    int(settings.max_video_upload_mb)
                    if media_type == "video"
                    else int(settings.max_image_upload_mb)
                )
                if limit_mb > 0 and size > limit_mb * 1024 * 1024:
                    raise ValueError(f"媒体超过大小上限（{limit_mb}MB）：{size / 1024 / 1024:.1f}MB")
                await asyncio.to_thread(file_service.validate_media, source_path, None)
                content_hash = await asyncio.to_thread(file_sha256, source_path)
                if content_hash and await find_duplicate_by_hash(db, content_hash):
                    stats["skipped_duplicate"] += 1
                    continue

                subdir = "videos" if media_type == "video" else "images"
                dest_dir = Path(settings.storage_root) / subdir / today
                dest_dir.mkdir(parents=True, exist_ok=True)
                ext = _pick_extension(media_type, source_path)
                dest_name = f"{uuid.uuid4().hex[:16]}{ext}"
                dest = dest_dir / dest_name
                rel_path = f"{subdir}/{today}/{dest_name}"
                await asyncio.to_thread(shutil.copy2, source_path, dest)
                await asyncio.to_thread(os.utime, dest, None)
                thumb = await file_service.generate_thumbnail(dest, settings.thumbnails_dir)
                rel_thumb = thumb

                insp = Inspiration(
                    source_type="scraper",
                    source_url=note_url,
                    source_author=nickname,
                    source_platform_id=spider_xhs_platform_id(note_id, media_index),
                    file_path=rel_path,
                    file_size=size,
                    thumbnail_path=thumb,
                    content_hash=content_hash,
                    media_type=media_type,
                    caption=caption,
                    quality_status="pending",
                )
                db.add(insp)
                await db.flush()
                if blogger_id is not None:
                    db.add(
                        InspirationBlogger(
                            inspiration_id=insp.id,
                            blogger_id=blogger_id,
                            confidence=1.0,
                        )
                    )
                new_seen_url = media_url if media_url and media_url not in seen_urls else ""
                if new_seen_url:
                    db.add(ScraperSeenURL(source_url=new_seen_url))
                try:
                    from app.services.task_runners.vector_backfill import (
                        enqueue_vector_backfills,
                    )

                    await enqueue_vector_backfills(db, [insp.id])
                except Exception as exc:  # noqa: BLE001 —— 回填登记失败不阻断入库
                    logger.warning(
                        "登记向量回填失败（忽略，不影响 Spider_XHS 入库）%s: %s",
                        insp.id,
                        exc,
                    )
                await db.commit()
                if new_seen_url:
                    seen_urls.add(new_seen_url)
                stats["imported"] += 1
                stats["imported_ids"].append(insp.id)
            except Exception as exc:  # noqa: BLE001 —— 单条失败不影响整批
                note_failed = True
                await db.rollback()
                if dest is not None and rel_path is not None:
                    file_service.delete_files(rel_path, rel_thumb)
                stats["failed"] += 1
                stats["errors"].append(
                    {
                        "note_id": note_id,
                        "path": rel_media,
                        "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                    }
                )
                logger.warning(
                    "Spider_XHS 媒体入库失败（跳过）task=%s note=%s path=%s: %s",
                    task_id,
                    note_id,
                    rel_media,
                    exc,
                )

        # 整篇笔记没有失败媒体时才登记笔记 URL：有失败媒体时保留重试机会
        if not note_failed and note_url and note_url not in seen_urls:
            try:
                db.add(ScraperSeenURL(source_url=note_url))
                await db.commit()
                seen_urls.add(note_url)
            except Exception as exc:  # noqa: BLE001 —— 登记失败不推翻已入库媒体
                await db.rollback()
                logger.warning(
                    "Spider_XHS 登记笔记 URL 失败（忽略）task=%s note=%s: %s",
                    task_id,
                    note_url,
                    exc,
                )

    # 完整保留本次导入 ID：任务执行器据此写入持久化批次清单，供采集历史
    # 查看本批结果/质量审查/提交 AI 分析；截断到 200 会让大批次历史缺素材。
    return stats
