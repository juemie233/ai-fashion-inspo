"""采集话题存档（``scraper_hashtags``）的唯一写入实现。

采集脚本（小红书/抖音 CDP）与 f2 导入共用本模块，避免两份 SQL 漂移。
话题按 ``(name, platform)`` 隔离；``source_meta`` 只保留最近若干条来源明细。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.utils.time import utcnow

logger = logging.getLogger(__name__)

HASHTAG_META_MAX = 10
HASHTAG_PER_WORK_MAX = 20


def normalize_hashtags(tags: list[Any] | tuple[Any, ...] | None) -> list[str]:
    """去 #、去空、去重并截断到单作品上限；超过 64 字的话题忽略。"""
    names: list[str] = []
    for raw in tags or []:
        name = str(raw or "").strip().lstrip("#").strip()
        if not name or len(name) > 64 or name in names:
            continue
        names.append(name)
        if len(names) >= HASHTAG_PER_WORK_MAX:
            break
    return names


def upsert_hashtags(
    conn: Any,
    tags: list[Any] | tuple[Any, ...] | None,
    *,
    platform: str,
    source_kind: str,
    source_id: int | None,
    note_url: str | None,
    source_meta_extra: dict[str, Any] | None = None,
) -> int:
    """把话题 upsert 进 ``scraper_hashtags``，返回本次写入的话题记录数。

    调用方负责事务提交；单条话题写入失败只告警并继续，不阻断素材入库。
    """
    platform_value = str(platform or "other").strip() or "other"
    names = normalize_hashtags(tags)
    if not names:
        return 0
    now_str = utcnow().strftime("%Y-%m-%d %H:%M:%S")
    saved = 0
    for name in names:
        try:
            row = conn.execute(
                "SELECT seen_count, source_meta FROM scraper_hashtags "
                "WHERE name = ? AND platform = ?",
                (name, platform_value),
            ).fetchone()
            item: dict[str, Any] = {
                "kind": source_kind,
                "id": source_id,
                "note_url": note_url,
                "at": now_str,
            }
            if source_meta_extra:
                item.update(source_meta_extra)
            if row is None:
                conn.execute(
                    "INSERT INTO scraper_hashtags "
                    "(name, platform, seen_count, first_seen_at, last_seen_at, "
                    "source_kind, source_id, note_url, source_meta) "
                    "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?)",
                    (
                        name,
                        platform_value,
                        now_str,
                        now_str,
                        source_kind,
                        source_id,
                        note_url,
                        json.dumps([item], ensure_ascii=False),
                    ),
                )
            else:
                items: list[Any] = []
                if row[1]:
                    try:
                        parsed = json.loads(row[1])
                    except (TypeError, ValueError) as exc:
                        logger.debug(
                            "话题来源明细不是合法 JSON，重置为单条（话题 %s）：%s",
                            name,
                            exc,
                        )
                        parsed = []
                    if isinstance(parsed, list):
                        items = parsed
                items = (items + [item])[-HASHTAG_META_MAX:]
                conn.execute(
                    "UPDATE scraper_hashtags SET seen_count = seen_count + 1, "
                    "last_seen_at = ?, source_kind = ?, source_id = ?, "
                    "note_url = ?, source_meta = ? "
                    "WHERE name = ? AND platform = ?",
                    (
                        now_str,
                        source_kind,
                        source_id,
                        note_url,
                        json.dumps(items, ensure_ascii=False),
                        name,
                        platform_value,
                    ),
                )
            saved += 1
        except Exception as exc:  # noqa: BLE001 —— 单条失败不影响主流程，但必须留痕
            logger.warning(
                "话题存档写入失败 %s（platform=%s）：%s: %s",
                name,
                platform_value,
                type(exc).__name__,
                str(exc)[:120],
            )
    return saved
