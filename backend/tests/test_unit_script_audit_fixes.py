"""独立脚本审查修复回归测试（2026-12-19）。

覆盖：
- cleanup_artifacts 最新快照永不删除 + CLI 拒绝 0 参数；
- clean_test_files 白名单查询失败时 --delete fail-closed；
- merge_duplicate_bloggers 迁移全部 bloggers 外键引用并备份；
- translate_docs 不切断围栏代码块；
- generate_api_key 写入 .env 且输出脱敏；
- supervisor.stop Windows 进程树终止；
- backup_retention 删除失败不谎报成功。
"""

from __future__ import annotations

import importlib.util
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, rel: str):
    path = REPO_ROOT / rel
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cleanup_artifacts_never_deletes_newest_snapshot(tmp_path, monkeypatch):
    mod = _load("cleanup_artifacts_under_test", "scripts/ops/cleanup_artifacts.py")
    snapshot_dir = tmp_path / "snapshots"
    snapshot_dir.mkdir()
    now = time.time()
    # 三份都快于 keep-days（1 天），但最新一份（mtime 最近）仍必须保留
    for idx, name in enumerate(("old.db", "mid.db", "newest.db")):
        p = snapshot_dir / name
        p.write_bytes(b"db")
        ts = now - (10 - idx) * 86400
        os.utime(p, (ts, ts))
    monkeypatch.setattr(mod, "SNAPSHOT_DIR", snapshot_dir)

    victims = mod.collect_old_snapshots(keep_days=1, keep_count=1)

    assert sorted(p.name for p in victims) == ["mid.db", "old.db"]
    assert (snapshot_dir / "newest.db") not in victims


def test_cleanup_artifacts_rejects_zero_keep_args(monkeypatch):
    mod = _load("cleanup_artifacts_cli_under_test", "scripts/ops/cleanup_artifacts.py")
    for arg in (["--keep-count", "0"], ["--keep-days", "0"]):
        with pytest.raises(SystemExit) as exc:
            mod.main(arg)
        assert exc.value.code == 2


def test_clean_test_files_refuses_delete_when_whitelist_query_fails(
    tmp_path, monkeypatch
):
    mod = _load("clean_test_files_under_test", "scripts/data/clean_test_files.py")
    db_path = tmp_path / "empty.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE dummy (x INTEGER)")
    conn.commit()
    conn.close()

    storage = tmp_path / "storage"
    images = storage / "images"
    images.mkdir(parents=True)
    target = images / "test.jpg"
    target.write_bytes(b"fake")
    old_ts = time.time() - 3600
    os.utime(target, (old_ts, old_ts))

    monkeypatch.setattr(mod, "DB_PATH", db_path)
    monkeypatch.setattr(mod, "STORAGE_DIR", storage)
    monkeypatch.setattr(sys, "argv", ["clean_test_files.py", "--delete"])

    with pytest.raises(SystemExit) as exc:
        mod.main()
    assert exc.value.code == 1
    assert target.exists()


def _make_blogger_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE bloggers (
            id INTEGER PRIMARY KEY, platform TEXT, name TEXT,
            platform_user_id TEXT, xhs_id TEXT, ip_location TEXT,
            profile_url TEXT, avatar_path TEXT, bio TEXT, source TEXT,
            person_group_id INTEGER, face_match_threshold REAL,
            follower_count INTEGER, following_count INTEGER,
            aweme_count INTEGER, total_favorited INTEGER, stats_synced_at TEXT
        );
        CREATE TABLE inspiration_bloggers (inspiration_id TEXT, blogger_id INTEGER);
        CREATE TABLE blogger_face_embeddings (
            id INTEGER PRIMARY KEY, blogger_id INTEGER, embedding BLOB
        );
        CREATE TABLE blogger_enrichment_skips (
            id INTEGER PRIMARY KEY, blogger_id INTEGER
        );
        CREATE TABLE inspiration_face_detections (
            id INTEGER PRIMARY KEY, matched_blogger_id INTEGER
        );
        CREATE TABLE person_groups (
            id INTEGER PRIMARY KEY, name TEXT, primary_blogger_id INTEGER
        );
        CREATE TABLE xhs_author_schedules (
            id INTEGER PRIMARY KEY, blogger_id INTEGER UNIQUE
        );
        """
    )
    return conn


def test_merge_duplicate_bloggers_migrates_all_references(tmp_path):
    mod = _load("merge_duplicate_bloggers_under_test", "backend/scripts/merge_duplicate_bloggers.py")
    conn = _make_blogger_db(tmp_path / "bloggers.db")
    try:
        conn.execute(
            "INSERT INTO bloggers (id, platform, name, platform_user_id) VALUES (1, 'douyin', '同名博主', 'uid1')"
        )
        conn.execute(
            "INSERT INTO bloggers (id, platform, name, platform_user_id) VALUES (2, 'douyin', '同名博主', NULL)"
        )
        conn.execute("INSERT INTO inspiration_bloggers VALUES ('insp1', 2)")
        conn.execute(
            "INSERT INTO blogger_face_embeddings (id, blogger_id, embedding) VALUES (1, 2, ?)",
            (b"secret",),
        )
        conn.execute("INSERT INTO blogger_enrichment_skips (id, blogger_id) VALUES (1, 2)")
        conn.execute("INSERT INTO inspiration_face_detections (id, matched_blogger_id) VALUES (1, 2)")
        conn.execute("INSERT INTO person_groups (id, name, primary_blogger_id) VALUES (1, '组', 2)")
        conn.execute("INSERT INTO xhs_author_schedules (id, blogger_id) VALUES (10, 2)")
        conn.commit()

        rows = conn.execute(
            "SELECT * FROM bloggers WHERE platform='douyin' AND name='同名博主' ORDER BY id"
        ).fetchall()
        backup = mod._build_backup(conn, [rows])
        refs = backup["groups"][0]["donor_references"]["2"]
        assert refs["works"]
        assert refs["face_embeddings"]
        assert refs["enrichment_skips"]
        assert refs["matched_face_detections"]
        assert refs["person_groups_primary"]
        assert refs["xhs_author_schedules"]
        assert refs["face_embeddings"][0]["embedding"] == {"hex": b"secret".hex()}

        canonical_id, donor_count = mod._merge_group(conn, rows)
        conn.commit()

        assert (canonical_id, donor_count) == (1, 1)
        assert conn.execute("SELECT COUNT(*) FROM bloggers WHERE id=2").fetchone()[0] == 0
        assert conn.execute("SELECT blogger_id FROM inspiration_bloggers").fetchone()[0] == 1
        assert conn.execute("SELECT blogger_id FROM blogger_face_embeddings").fetchone()[0] == 1
        assert conn.execute("SELECT blogger_id FROM blogger_enrichment_skips").fetchone()[0] == 1
        assert (
            conn.execute("SELECT matched_blogger_id FROM inspiration_face_detections").fetchone()[0]
            == 1
        )
        assert (
            conn.execute("SELECT primary_blogger_id FROM person_groups").fetchone()[0] == 1
        )
        assert (
            conn.execute("SELECT blogger_id FROM xhs_author_schedules WHERE id=10").fetchone()[0]
            == 1
        )

        # 双方都已有排期：保留 canonical 的排期，删除 donor 的排期，不触发 UNIQUE 冲突
        conn.execute(
            "INSERT INTO bloggers (id, platform, name, platform_user_id) VALUES (3, 'douyin', '双排期', 'uid3')"
        )
        conn.execute(
            "INSERT INTO bloggers (id, platform, name, platform_user_id) VALUES (4, 'douyin', '双排期', NULL)"
        )
        conn.execute("INSERT INTO xhs_author_schedules (id, blogger_id) VALUES (30, 3)")
        conn.execute("INSERT INTO xhs_author_schedules (id, blogger_id) VALUES (40, 4)")
        conn.commit()
        rows2 = conn.execute(
            "SELECT * FROM bloggers WHERE name='双排期' ORDER BY id"
        ).fetchall()
        canonical2, donors2 = mod._merge_group(conn, rows2)
        assert (canonical2, donors2) == (3, 1)
        schedule_ids = [
            r[0] for r in conn.execute("SELECT id FROM xhs_author_schedules ORDER BY id")
        ]
        assert 30 in schedule_ids and 40 not in schedule_ids
    finally:
        conn.close()


def test_translate_docs_split_chunks_keeps_fenced_code_block():
    mod = _load("translate_docs_under_test", "scripts/data/translate_docs.py")
    text = "intro paragraph\n\n```python\na = 1\n\nb = 2\n```\n\noutro paragraph"
    chunks = mod.split_chunks(text, size=25)
    assert len(chunks) >= 2
    code_chunks = [c for c in chunks if "```" in c]
    assert len(code_chunks) == 1
    assert "a = 1\n\nb = 2" in code_chunks[0]
    assert all(c.count("```") % 2 == 0 for c in chunks)


def test_generate_api_key_writes_env_and_masks_output(tmp_path, monkeypatch, capsys):
    mod = _load("generate_api_key_under_test", "scripts/ops/generate_api_key.py")
    env_file = tmp_path / ".env"
    env_file.write_text("PORT=18888\nOTHER=1\n", encoding="utf-8")
    monkeypatch.setattr(mod, "ENV_FILE", env_file)

    with pytest.raises(SystemExit) as exc:
        mod.main()
    assert exc.value.code == 0
    output = capsys.readouterr().out
    lines = env_file.read_text(encoding="utf-8").splitlines()
    key_line = next(line for line in lines if line.startswith("API_KEY="))
    key = key_line.split("=", 1)[1]
    assert len(key) > 20
    assert key not in output  # 明文密钥不再打印到终端
    assert f"{key[:4]}…{key[-4:]}" in output
    assert "PORT=18888" in lines and "OTHER=1" in lines

    # 再次运行：已有密钥不覆盖，继续只输出掩码（该分支直接 return）
    mod.main()
    assert env_file.read_text(encoding="utf-8").splitlines().count(key_line) == 1
    out2 = capsys.readouterr().out
    assert key not in out2
    assert f"{key[:4]}…{key[-4:]}" in out2


def test_supervisor_stop_uses_process_tree_on_windows(tmp_path, monkeypatch):
    mod = _load("supervisor_stop_under_test", "scripts/ops/supervisor.py")

    class _FakeProc:
        pid = 43210
        waited = False
        terminated = False
        killed = False

        def poll(self):
            return None

        def wait(self, timeout=None):
            self.waited = True
            return 0

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.killed = True

    svc = object.__new__(mod.ManagedService)
    calls: list[list[str]] = []

    def _fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(mod.subprocess, "run", _fake_run)

    # Windows 分支：taskkill /T 结束进程树并 wait
    proc_win = _FakeProc()
    svc.proc = proc_win
    with monkeypatch.context() as m:
        m.setattr(mod.os, "name", "nt")
        svc.stop()
    assert svc.proc is None
    assert proc_win.waited is True
    assert any("taskkill" in c[0] and "/T" in c for c in calls)

    # 非 Windows 分支：直接 terminate + wait，不调用 taskkill（两条分支都测，
    # 避免「本机 Windows 绿、CI ubuntu 走 else 才暴露断言写错对象」的平台盲区）
    calls.clear()
    proc_posix = _FakeProc()
    svc.proc = proc_posix
    with monkeypatch.context() as m:
        m.setattr(mod.os, "name", "posix")
        svc.stop()
    assert svc.proc is None
    assert proc_posix.terminated is True
    assert proc_posix.waited is True
    assert calls == []


def test_backup_retention_reports_delete_failures(tmp_path, monkeypatch):
    from scripts import backup_retention

    root = tmp_path / "backups"
    for stamp in ("2026-08-01_030000", "2026-08-02_030000"):
        d = root / stamp
        d.mkdir(parents=True)
        (d / "SUCCESS").write_text("ok", encoding="utf-8")

    def _boom(_path):
        raise OSError("permission denied")

    monkeypatch.setattr(
        backup_retention, "shutil", SimpleNamespace(rmtree=_boom)
    )
    result = backup_retention.prune_backups(root, keep_count=1)

    assert result["deleted"] == []
    assert len(result["failed"]) == 1
    assert (root / "2026-08-01_030000").exists()
