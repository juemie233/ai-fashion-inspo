"""历史 f2 素材话题回填脚本测试（作品去重 + 平台/博主归属 + 幂等）。"""

import sqlite3

from scripts import backfill_f2_hashtags as bf


def _make_db(tmp_path):
    db = tmp_path / "lib.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE inspirations (
            id TEXT PRIMARY KEY, source_type TEXT, source_url TEXT, source_author TEXT,
            source_platform_id TEXT, caption TEXT, deleted_at TEXT
        );
        CREATE TABLE inspiration_bloggers (inspiration_id TEXT, blogger_id INTEGER);
        CREATE TABLE bloggers (id INTEGER, name TEXT, platform TEXT);
        CREATE TABLE scraper_hashtags (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name VARCHAR(64) NOT NULL,
            platform VARCHAR(32) NOT NULL DEFAULT 'other', seen_count INTEGER NOT NULL,
            first_seen_at DATETIME NOT NULL, last_seen_at DATETIME NOT NULL,
            source_kind VARCHAR(16) NOT NULL, source_id INTEGER, note_url TEXT,
            source_meta TEXT
        );
        CREATE UNIQUE INDEX ux_scraper_hashtags_name_platform
            ON scraper_hashtags (name, platform);
        CREATE TABLE f2_hashtag_works (
            id INTEGER PRIMARY KEY AUTOINCREMENT, work_key VARCHAR(64) NOT NULL,
            note_url TEXT, created_at DATETIME NOT NULL
        );
        CREATE UNIQUE INDEX ux_f2_hashtag_works_work_key
            ON f2_hashtag_works (work_key);
        """
    )
    conn.execute("INSERT INTO bloggers VALUES (7, '里香', 'douyin')")
    conn.execute(
        "INSERT INTO inspirations VALUES "
        "('i1', 'douyin', 'https://www.douyin.com/note/123', '里香', 'f2:123#image1', "
        "'#jk #穿搭', NULL)"
    )
    conn.execute(
        "INSERT INTO inspirations VALUES "
        "('i2', 'douyin', 'https://www.douyin.com/note/123', '里香', 'f2:123#image2', "
        "'#jk #穿搭', NULL)"
    )
    conn.execute(
        "INSERT INTO inspirations VALUES "
        "('i3', 'douyin', NULL, '里香', 'f2:456#image1', '没有话题', NULL)"
    )
    conn.execute("INSERT INTO inspiration_bloggers VALUES ('i1', 7)")
    conn.commit()
    conn.close()
    return db


def test_backfill_preview_writes_nothing(tmp_path):
    db = _make_db(tmp_path)
    stats = bf.backfill(db, apply=False)
    assert stats["inspirations"] == 3
    assert stats["works"] == 2
    assert stats["works_with_tags"] == 1
    assert stats["works_no_tags"] == 1
    assert stats["hashtags_saved"] == 2
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM scraper_hashtags").fetchone()[0] == 0
    conn.close()


def test_backfill_apply_is_idempotent_and_attributes_blogger(tmp_path):
    db = _make_db(tmp_path)
    first = bf.backfill(db, apply=True)
    assert first["works_written"] == 1
    assert first["hashtags_saved"] == 2

    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT name, platform, seen_count, source_kind, source_id "
        "FROM scraper_hashtags ORDER BY name"
    ).fetchall()
    assert rows == [("jk", "douyin", 1, "f2", 7), ("穿搭", "douyin", 1, "f2", 7)]
    assert conn.execute("SELECT COUNT(*) FROM f2_hashtag_works").fetchone()[0] == 1
    conn.close()

    second = bf.backfill(db, apply=True)
    assert second["hashtags_saved"] == 0
    assert second["works_skipped_existing"] == 1
    conn = sqlite3.connect(db)
    assert conn.execute(
        "SELECT seen_count FROM scraper_hashtags WHERE name='jk' AND platform='douyin'"
    ).fetchone()[0] == 1
    conn.close()


def test_backfill_limit_advances_across_runs(tmp_path):
    """--limit 必须先剔除已登记/无话题作品再截断，重复执行才能推进到后续作品。"""
    db = _make_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO inspirations VALUES "
        "('i4', 'douyin', 'https://www.douyin.com/note/789', '里香', 'f2:789#image1', "
        "'#通勤', NULL)"
    )
    conn.commit()
    conn.close()

    first = bf.backfill(db, apply=True, limit=1)
    assert first["selected_works"] == 1
    assert first["works_written"] == 1
    second = bf.backfill(db, apply=True, limit=1)
    assert second["selected_works"] == 1
    assert second["works_written"] == 1
    assert second["works_skipped_existing"] == 1

    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM f2_hashtag_works").fetchone()[0] == 2
    conn.close()


def test_backfill_failure_rolls_back_marker_and_can_retry(tmp_path):
    """upsert 失败时 f2_hashtag_works 标记随事务回滚，重复执行可重试而非永久漏计。"""
    db = _make_db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TRIGGER fail_tag BEFORE INSERT ON scraper_hashtags "
        "WHEN NEW.name = '穿搭' BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )
    conn.commit()
    conn.close()

    failed = bf.backfill(db, apply=True)
    assert failed["errors"] == 1
    assert failed["works_written"] == 0
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM f2_hashtag_works").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM scraper_hashtags").fetchone()[0] == 0
    conn.execute("DROP TRIGGER fail_tag")
    conn.commit()
    conn.close()

    retried = bf.backfill(db, apply=True)
    assert retried["errors"] == 0
    assert retried["works_written"] == 1
    assert retried["hashtags_saved"] == 2


def test_main_returns_nonzero_when_errors(tmp_path, monkeypatch):
    db = _make_db(tmp_path)
    monkeypatch.setattr(
        bf,
        "backfill",
        lambda *_args, **_kwargs: {"errors": 1, "apply": True},
    )
    assert bf.main(["--apply", "--db", str(db)]) == 1
