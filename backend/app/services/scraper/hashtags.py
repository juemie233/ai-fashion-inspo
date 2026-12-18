"""采集话题存档（``scraper_hashtags``）的唯一写入实现。

采集脚本（小红书/抖音 CDP）与 f2 导入共用本模块，避免两份 SQL 漂移。
话题按 ``(name, platform)`` 隔离；``source_meta`` 只保留最近若干条来源明细。
"""

from __future__ import annotations

import json
import logging
import sqlite3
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

    原子性：整批话题在同一 SAVEPOINT 内写入，任一失败会回滚本批并向上抛出，
    由调用方决定是否回滚外层事务（避免「部分话题写入 + 作品去重标记已提交」
    导致永久漏计、后续无法重试）。并发撞唯一索引时重试一次按 UPDATE 累加。
    """
    platform_value = str(platform or "other").strip() or "other"
    names = normalize_hashtags(tags)
    if not names:
        return 0
    now_str = utcnow().strftime("%Y-%m-%d %H:%M:%S")
    saved = 0
    conn.execute("SAVEPOINT hashtag_upsert")
    try:
        for name in names:
            item: dict[str, Any] = {
                "kind": source_kind,
                "id": source_id,
                "note_url": note_url,
                "at": now_str,
            }
            if source_meta_extra:
                item.update(source_meta_extra)
            for attempt in range(2):
                row = conn.execute(
                    "SELECT seen_count, source_meta FROM scraper_hashtags "
                    "WHERE name = ? AND platform = ?",
                    (name, platform_value),
                ).fetchone()
                if row is None:
                    try:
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
                        saved += 1
                        break
                    except sqlite3.IntegrityError:
                        # 并发写入者刚插入同一 (name, platform)：重读后按 UPDATE 累加
                        if attempt == 0:
                            continue
                        raise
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
                break
        conn.execute("RELEASE SAVEPOINT hashtag_upsert")
        return saved
    except Exception as exc:
        try:
            conn.execute("ROLLBACK TO SAVEPOINT hashtag_upsert")
            conn.execute("RELEASE SAVEPOINT hashtag_upsert")
        except Exception as rollback_exc:  # noqa: BLE001 —— 回滚失败只记录，不掩盖原始异常
            logger.debug("话题存档 savepoint 回滚失败（忽略）：%s", rollback_exc)
        logger.warning(
            "话题存档写入失败（platform=%s）：%s: %s",
            platform_value,
            type(exc).__name__,
            str(exc)[:120],
        )
        raise
