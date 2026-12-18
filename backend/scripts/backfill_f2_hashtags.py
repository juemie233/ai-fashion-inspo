"""把历史 f2 素材 caption 里的 #话题回填到 scraper_hashtags。

默认只读预览；``--apply`` 才写库。按作品键去重（写入 ``f2_hashtag_works``），
同一作品多张图/多段视频只累计一次；重复执行不会再累加。

用法：
    cd backend
    python -m scripts.backfill_f2_hashtags              # 预览
    python -m scripts.backfill_f2_hashtags --apply      # 写库
    python -m scripts.backfill_f2_hashtags --apply --limit 100
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.services.f2.common import HASHTAG_RE, normalize_author  # noqa: E402
from app.services.scraper.hashtags import upsert_hashtags  # noqa: E402
from app.utils.time import utcnow  # noqa: E402
from app.config import settings  # noqa: E402

COMMIT_BATCH = 200


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="回填历史 f2 素材的 #话题 到话题库")
    parser.add_argument("--apply", action="store_true", help="真正写库（默认只预览）")
    parser.add_argument("--limit", type=int, default=0, help="最多处理多少个作品（0=不限）")
    parser.add_argument("--db", type=Path, default=None, help="SQLite 数据库路径（默认 app 配置库）")
    return parser.parse_args(argv)


def _work_key_from_platform_id(source_platform_id: str | None) -> str | None:
    raw = str(source_platform_id or "")
    if not raw.startswith("f2:"):
        return None
    key = raw[3:].split("#", 1)[0].strip()
    return key or None


def _extract_tags(caption: str | None) -> list[str]:
    return [tag.strip() for tag in HASHTAG_RE.findall(caption or "") if tag.strip()]


def _check_schema(conn: sqlite3.Connection) -> None:
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "scraper_hashtags" not in tables:
        raise RuntimeError("缺少 scraper_hashtags 表，请先执行 Alembic 迁移")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(scraper_hashtags)").fetchall()}
    if "platform" not in columns:
        raise RuntimeError(
            "scraper_hashtags 缺少 platform 列，请先执行 Alembic 迁移 d5e6f7a8b9c0"
        )
    if "f2_hashtag_works" not in tables:
        raise RuntimeError("缺少 f2_hashtag_works 表，请先执行 Alembic 迁移 d5e6f7a8b9c0")


def _load_blogger_lookup(conn: sqlite3.Connection) -> tuple[dict[str, set[int]], dict[str, set[int]]]:
    links: dict[str, set[int]] = {}
    for insp_id, blogger_id in conn.execute(
        "SELECT inspiration_id, blogger_id FROM inspiration_bloggers"
    ).fetchall():
        if insp_id and blogger_id:
            links.setdefault(str(insp_id), set()).add(int(blogger_id))
    by_author: dict[str, set[int]] = {}
    for blogger_id, name in conn.execute(
        "SELECT id, name FROM bloggers WHERE platform = 'douyin'"
    ).fetchall():
        key = normalize_author(str(name or ""))
        if key:
            by_author.setdefault(key, set()).add(int(blogger_id))
    return links, by_author


def backfill(db_path: Path, *, apply: bool, limit: int = 0) -> dict[str, Any]:
    """扫描历史 f2 素材并（可选）写入话题库，返回统计。"""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        _check_schema(conn)
        rows = conn.execute(
            "SELECT id, source_platform_id, source_url, source_author, caption "
            "FROM inspirations "
            "WHERE deleted_at IS NULL AND source_type = 'douyin' "
            "AND source_platform_id LIKE 'f2:%' ORDER BY id"
        ).fetchall()
        links, bloggers_by_author = _load_blogger_lookup(conn)
        works: dict[str, dict[str, Any]] = {}
        for row in rows:
            key = _work_key_from_platform_id(row["source_platform_id"])
            if not key:
                continue
            work = works.setdefault(
                key,
                {
                    "caption": "",
                    "note_url": None,
                    "inspiration_ids": [],
                    "source_author": "",
                },
            )
            work["inspiration_ids"].append(str(row["id"]))
            if not work["caption"] and row["caption"]:
                work["caption"] = str(row["caption"])
            if not work["note_url"] and row["source_url"]:
                work["note_url"] = str(row["source_url"])
            if not work["source_author"] and row["source_author"]:
                work["source_author"] = str(row["source_author"])

        existing = {
            row[0] for row in conn.execute("SELECT work_key FROM f2_hashtag_works").fetchall()
        }
        selected = list(works.items())
        if limit and limit > 0:
            selected = selected[:limit]

        stats: dict[str, Any] = {
            "inspirations": len(rows),
            "works": len(works),
            "selected_works": len(selected),
            "works_with_tags": 0,
            "works_no_tags": 0,
            "works_skipped_existing": 0,
            "works_written": 0,
            "hashtags_saved": 0,
            "errors": 0,
            "apply": apply,
        }
        pending_commit = 0
        for work_key, work in selected:
            tags = _extract_tags(work["caption"])
            if not tags:
                stats["works_no_tags"] += 1
                continue
            stats["works_with_tags"] += 1
            if work_key in existing:
                stats["works_skipped_existing"] += 1
                continue
            if not apply:
                stats["works_written"] += 1
                stats["hashtags_saved"] += len(dict.fromkeys(tags))
                continue

            blogger_ids: set[int] = set()
            for insp_id in work["inspiration_ids"]:
                blogger_ids.update(links.get(insp_id, set()))
            if not blogger_ids:
                author_key = normalize_author(work["source_author"])
                blogger_ids = bloggers_by_author.get(author_key, set())
            blogger_id = next(iter(blogger_ids)) if len(blogger_ids) == 1 else None
            try:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO f2_hashtag_works "
                    "(work_key, note_url, created_at) VALUES (?, ?, ?)",
                    (work_key, work["note_url"], utcnow().strftime("%Y-%m-%d %H:%M:%S")),
                )
                if cur.rowcount:
                    saved = upsert_hashtags(
                        conn,
                        tags,
                        platform="douyin",
                        source_kind="f2",
                        source_id=blogger_id,
                        note_url=work["note_url"],
                        source_meta_extra={"work_key": work_key},
                    )
                    stats["hashtags_saved"] += saved
                    stats["works_written"] += 1
                    pending_commit += 1
                else:
                    stats["works_skipped_existing"] += 1
                if pending_commit >= COMMIT_BATCH:
                    conn.commit()
                    pending_commit = 0
            except Exception as exc:  # noqa: BLE001 —— 单作品失败不阻断整批
                conn.rollback()
                stats["errors"] += 1
                print(f"[warn] work={work_key} 回填失败：{type(exc).__name__}: {exc}")
        if apply:
            conn.commit()
        return stats
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    db_path = args.db or settings.db_file_path
    if not db_path.exists():
        print(f"数据库不存在：{db_path}")
        return 1
    stats = backfill(db_path, apply=args.apply, limit=args.limit)
    mode = "已写库" if args.apply else "预览（未写库）"
    print(f"{mode}：{stats}")
    if not args.apply:
        print("加 --apply 才真正写入话题库")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
