"""Spider_XHS 采集任务的历史结果、质量审查与 AI 分析入口。

任务执行器导入成功后把本批素材 ID 写入
``storage/import_batches/spider-xhs-{task_id}.json``（跨重试合并，避免桥接
输出目录被清空导致历史丢失）。采集历史面板据此浏览本批素材、筛选质量状态、
提交质量审核，并且只允许把**已通过质量审查**的素材提交到 AI 标签分析。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.inspiration import Inspiration
from app.models.task import TaskQueue
from app.services.ai_analysis_service import get_inflight_analysis_ids
from app.services.spider_xhs.identity import SPIDER_XHS_QUALITY_GATE_DETAIL
from app.services.task_runners.batch_analyze import create_batch_analyze_task
from app.services.task_runners.quality_check import (
    create_quality_check_task,
    quality_review_media_types,
)
from app.utils.time import format_utc, utcnow

logger = logging.getLogger(__name__)

RESULT_FILTERS = ("all", "pending", "approved", "rejected", "trash", "gone")
_ID_CHUNK = 800
_IMPORT_BATCH_DIRNAME = "import_batches"


def batch_file_path(task_id: int) -> Path:
    """本任务持久化导入批次清单路径（不随桥接输出目录清空而丢失）。"""
    return settings.storage_root / _IMPORT_BATCH_DIRNAME / f"spider-xhs-{task_id}.json"


def _read_batch_file(task_id: int) -> dict[str, Any]:
    path = batch_file_path(task_id)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.debug("读取 Spider_XHS 批次清单失败（按空处理）: %s — %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def load_task_import_ids(task_id: int) -> list[str]:
    """读取该采集任务累计导入的素材 ID（保持导入顺序、去重）。"""
    data = _read_batch_file(task_id)
    raw = data.get("imported")
    if not isinstance(raw, list):
        return []
    ids: list[str] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        value = str(entry.get("inspiration_id") or "")
        if value and value not in seen:
            seen.add(value)
            ids.append(value)
    return ids


def record_task_imported_ids(task_id: int, inspiration_ids: list[str]) -> Path:
    """把本次导入的素材 ID 合并写入任务批次清单（原子替换）。

    任务重试时桥接输出目录会被清空、已导入素材只会因 seen URL 被跳过而不会
    重新入库，因此清单必须跨重试合并，不能用最后一次导入覆盖历史。
    """
    existing = load_task_import_ids(task_id)
    merged = list(dict.fromkeys([*existing, *inspiration_ids]))
    path = batch_file_path(task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "task_id": task_id,
        "batch_id": f"spider-xhs-{task_id}",
        "updated_at": utcnow().isoformat(),
        "imported": [{"inspiration_id": iid} for iid in merged],
    }
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


async def _load_task(db: AsyncSession, task_id: int) -> TaskQueue:
    task = await db.get(TaskQueue, task_id)
    if task is None or task.type != "spider_xhs_fetch":
        raise HTTPException(status_code=404, detail="小红书 Spider_XHS 采集任务未找到")
    return task


def _task_brief(task: TaskQueue) -> dict[str, Any]:
    result = task.result if isinstance(task.result, dict) else {}

    def _int(key: str) -> int:
        try:
            return int(result.get(key) or 0)
        except (TypeError, ValueError) as exc:
            logger.debug(
                "读取 Spider_XHS 任务计数失败（按 0 处理）: %s=%r — %s",
                key,
                result.get(key),
                exc,
            )
            return 0

    return {
        "id": task.id,
        "status": task.status,
        "created_at": format_utc(task.created_at) or "",
        "updated_at": format_utc(task.updated_at) or "",
        "error": task.error,
        "mode": str(result.get("mode") or ""),
        "notes_found": _int("notes_found"),
        "total_media": _int("total_media"),
        "imported": _int("imported"),
        "failed": _int("failed"),
    }


async def _load_rows(db: AsyncSession, inspiration_ids: list[str]) -> dict[str, Any]:
    rows: dict[str, Any] = {}
    for start in range(0, len(inspiration_ids), _ID_CHUNK):
        chunk = inspiration_ids[start : start + _ID_CHUNK]
        result = await db.execute(
            select(
                Inspiration.id,
                Inspiration.media_type,
                Inspiration.caption,
                Inspiration.source_author,
                Inspiration.source_url,
                Inspiration.quality_status,
                Inspiration.file_path,
                Inspiration.thumbnail_path,
                Inspiration.is_favorite,
                Inspiration.trash_reason,
                Inspiration.created_at,
                Inspiration.deleted_at,
            ).where(Inspiration.id.in_(chunk))
        )
        for row in result.all():
            rows[row.id] = row  # type: ignore[index]
    return rows


async def get_spider_xhs_task_results(
    db: AsyncSession,
    task_id: int,
    page: int = 1,
    size: int = 60,
    state: str = "all",
    author: str = "",
) -> dict[str, Any]:
    """列出某次 Spider_XHS 采集任务导入的素材（与 f2 结果面板同形）。"""
    if state not in RESULT_FILTERS:
        raise HTTPException(status_code=400, detail=f"筛选口径不支持：{state}")

    task = await _load_task(db, task_id)
    ids = load_task_import_ids(task_id)
    rows = await _load_rows(db, ids)
    counts = {
        "total": len(ids),
        "live": 0,
        "trash": 0,
        "gone": 0,
        "pending": 0,
        "approved": 0,
        "rejected": 0,
    }
    author_counter: dict[str, int] = {}
    items: list[dict[str, Any]] = []

    for inspiration_id in ids:
        row = rows.get(inspiration_id)
        if row is None:
            counts["gone"] += 1
            items.append(
                {
                    "id": inspiration_id,
                    "state": "gone",
                    "quality_status": None,
                    "media_type": "",
                    "caption": "",
                    "author": "",
                    "file_path": None,
                    "thumbnail_path": None,
                    "is_favorite": False,
                    "trash_reason": None,
                    "source_url": None,
                    "created_at": "",
                }
            )
            continue

        quality = row.quality_status or "pending"
        if row.deleted_at is not None:
            state_of = "trash"
            counts["trash"] += 1
        else:
            state_of = quality
            counts["live"] += 1
            if quality in counts:
                counts[quality] += 1

        author_name = row.source_author or ""
        if author_name:
            author_counter[author_name] = author_counter.get(author_name, 0) + 1
        items.append(
            {
                "id": row.id,
                "state": state_of,
                "quality_status": row.quality_status,
                "media_type": row.media_type,
                "caption": row.caption or "",
                "author": author_name,
                "file_path": row.file_path,
                "thumbnail_path": row.thumbnail_path,
                "is_favorite": bool(row.is_favorite),
                "trash_reason": row.trash_reason,
                "source_url": row.source_url,
                "created_at": format_utc(row.created_at) or "",
            }
        )

    if author:
        items = [item for item in items if item["author"] == author]
    if state != "all":
        items = [item for item in items if item["state"] == state]
    total = len(items)
    start = (page - 1) * size
    return {
        "task": _task_brief(task),
        "batch_id": f"spider-xhs-{task_id}",
        "items": items[start : start + size],
        "total": total,
        "page": page,
        "size": size,
        "counts": counts,
        "authors": [
            {"name": name, "count": count}
            for name, count in sorted(author_counter.items(), key=lambda pair: (-pair[1], pair[0]))
        ],
        "has_batch": bool(ids),
    }


def _selected_ids(batch_ids: list[str], ids: list[str] | None) -> list[str]:
    """把请求 ID 收敛到本批范围内；未传 ids 表示整个批次。"""
    if ids is None:
        return list(batch_ids)
    allowed = set(batch_ids)
    wanted = set(ids)
    return [iid for iid in batch_ids if iid in wanted and iid in allowed]


async def submit_spider_xhs_quality_check(
    db: AsyncSession, task_id: int, ids: list[str] | None = None
) -> dict[str, Any]:
    """为任务批次中的待审核素材创建质量审核任务。"""
    await _load_task(db, task_id)
    target_ids = _selected_ids(load_task_import_ids(task_id), ids)
    if not target_ids:
        raise HTTPException(status_code=400, detail="该任务没有可审核的素材")

    media_types = quality_review_media_types()
    pending: list[str] = []
    for start in range(0, len(target_ids), _ID_CHUNK):
        chunk = target_ids[start : start + _ID_CHUNK]
        rows = await db.execute(
            select(Inspiration.id).where(
                Inspiration.id.in_(chunk),
                Inspiration.deleted_at.is_(None),
                Inspiration.media_type.in_(media_types),
                or_(
                    Inspiration.quality_status == "pending",
                    Inspiration.quality_status.is_(None),
                ),
            )
        )
        pending.extend(row[0] for row in rows.all())
    pending = [iid for iid in target_ids if iid in set(pending)]
    if not pending:
        raise HTTPException(status_code=400, detail="所选素材中没有待质量审核的素材")
    task = await create_quality_check_task(db, pending)
    return {
        "task_id": task.id,
        "count": len(pending),
        "message": f"已提交质量审核任务 #{task.id}（{len(pending)} 个素材）",
    }


async def submit_spider_xhs_analysis(
    db: AsyncSession, task_id: int, ids: list[str] | None = None
) -> dict[str, Any]:
    """只把已通过质量审查的 Spider_XHS 素材提交到 AI 标签分析。"""
    await _load_task(db, task_id)
    target_ids = _selected_ids(load_task_import_ids(task_id), ids)
    if not target_ids:
        raise HTTPException(status_code=400, detail="该任务没有可提交分析的素材")

    quality_by_id: dict[str, str] = {}
    for start in range(0, len(target_ids), _ID_CHUNK):
        chunk = target_ids[start : start + _ID_CHUNK]
        rows = await db.execute(
            select(Inspiration.id, Inspiration.quality_status).where(
                Inspiration.id.in_(chunk),
                Inspiration.deleted_at.is_(None),
                Inspiration.media_type.in_(("image", "video")),
            )
        )
        quality_by_id.update({row[0]: (row[1] or "pending") for row in rows.all()})

    approved = [iid for iid in target_ids if iid in quality_by_id and quality_by_id[iid] == "approved"]
    if not approved:
        pending_count = sum(1 for status in quality_by_id.values() if status == "pending")
        rejected_count = sum(1 for status in quality_by_id.values() if status == "rejected")
        raise HTTPException(
            status_code=400,
            detail=(
                SPIDER_XHS_QUALITY_GATE_DETAIL
                + f"（待审核 {pending_count}，已拒绝 {rejected_count}，已通过 0）"
            ),
        )

    inflight = await get_inflight_analysis_ids(db)
    target = [iid for iid in approved if iid not in inflight]
    skipped_inflight = len(approved) - len(target)
    if not target:
        raise HTTPException(status_code=400, detail="已通过质量审查的素材均已在分析队列中")

    task = await create_batch_analyze_task(
        db,
        target,
        force_retry=False,
        auto_delete_no_content=False,
    )
    not_approved = len(quality_by_id) - len(approved)
    message = f"已提交 AI 标签分析任务 #{task.id}（{len(target)} 个已通过质量审查的素材）"
    if not_approved:
        message += f"，已跳过 {not_approved} 个未通过质量审查的素材"
    if skipped_inflight:
        message += f"，{skipped_inflight} 个已在分析队列中"
    return {
        "task_id": task.id,
        "count": len(target),
        "skipped_not_approved": not_approved,
        "skipped_inflight": skipped_inflight,
        "message": message,
    }
