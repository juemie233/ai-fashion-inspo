"""备份全量哈希/双端校验辅助脚本的单测（Rust 优先，失败回退 Python）。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from scripts import verify_backup_hashes

SHA256_A = hashlib.sha256(b"good").hexdigest()
SHA256_OLD = hashlib.sha256(b"old!").hexdigest()


def _write(root: Path, rel: str, data: bytes) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_collect_hash_dirs_skips_null_and_appends_lancedb(tmp_path: Path) -> None:
    backup = tmp_path / "backup"
    backup.mkdir()
    (backup / ".source_stats.json").write_text(
        json.dumps(
            {
                "images": {"files": 1, "bytes": 3},
                "videos": None,
                "thumbnails": {"files": 2, "bytes": 4},
            }
        ),
        encoding="utf-8",
    )
    (backup / ".lancedb_stats.json").write_text(json.dumps({"files": 1, "bytes": 2}), encoding="utf-8")

    dirs, warnings = verify_backup_hashes.collect_hash_dirs(backup)

    assert dirs == ["images", "thumbnails", "lancedb"]
    assert warnings == []


def test_collect_hash_dirs_reports_missing_stats(tmp_path: Path) -> None:
    dirs, warnings = verify_backup_hashes.collect_hash_dirs(tmp_path)
    assert dirs == []
    assert any(".source_stats.json" in warning for warning in warnings)


def test_resolve_worker_bin_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = tmp_path / "media-worker"
    worker.write_bytes(b"stub")
    monkeypatch.setenv("MEDIA_WORKER_BIN", str(worker))

    assert verify_backup_hashes.resolve_worker_bin() == worker
    assert verify_backup_hashes.resolve_worker_bin(str(worker)) == worker
    # 显式传入不存在/空路径时不回退到环境变量，便于强制走 Python 回退路径
    assert verify_backup_hashes.resolve_worker_bin(str(tmp_path / "missing")) is None
    assert verify_backup_hashes.resolve_worker_bin("") is None


def test_python_fallback_hashes_and_verifies(tmp_path: Path) -> None:
    src, dest = tmp_path / "src", tmp_path / "dest"
    _write(src, "images/good.bin", b"good")
    _write(dest, "images/good.bin", b"good")
    _write(src, "images/corrupt.bin", b"same")
    _write(dest, "images/corrupt.bin", b"SAME")
    _write(src, "images/changed.bin", b"new-size")
    _write(dest, "images/changed.bin", b"old!")
    _write(src, "images/missing.bin", b"x")
    _write(src, "lancedb/live.lance", b"live")

    result = verify_backup_hashes.run_backup_full_verify(src, dest, hash_dirs=["images"], worker_bin=None)

    assert result["hash_engine"] == "python"
    assert result["verify_engine"] == "python"
    assert result["hashes"]["images/good.bin"] == SHA256_A
    assert result["hashes"]["images/corrupt.bin"] == hashlib.sha256(b"SAME").hexdigest()
    assert result["hashes"]["images/changed.bin"] == SHA256_OLD
    verify_info = result["verify"]
    assert verify_info["ok"] is False
    assert verify_info["checked"] == 1
    assert verify_info["corrupt"] == ["images/corrupt.bin"]
    assert verify_info["changed"] == ["images/changed.bin"]
    # live_source 下仅在源端存在的文件视为快照后新增，不判缺失
    assert verify_info["missing"] == []
    assert verify_info["source_only"] == ["images/missing.bin"]
    assert verify_info["corrupt_count"] == 1
    assert verify_info["missing_count"] == 0
    assert verify_info["source_only_count"] == 1
    assert verify_info["changed_count"] == 1
    # lancedb 不参与双端比对，也不在 hash_dirs 里
    assert all(not key.startswith("lancedb/") for key in result["hashes"])
    assert result["warnings"] == []


def test_python_fallback_live_source_new_file_is_not_failure(tmp_path: Path) -> None:
    """备份后源端新增文件属于正常写入，回退 Python 路径也不应判备份失败。"""
    src, dest = tmp_path / "src", tmp_path / "dest"
    _write(src, "images/good.bin", b"good")
    _write(dest, "images/good.bin", b"good")
    _write(src, "images/new-after-backup.bin", b"new")

    result = verify_backup_hashes.run_backup_full_verify(src, dest, hash_dirs=["images"], worker_bin=None)

    verify_info = result["verify"]
    assert verify_info["ok"] is True
    assert verify_info["missing"] == []
    assert verify_info["missing_count"] == 0
    assert verify_info["source_only"] == ["images/new-after-backup.bin"]
    assert verify_info["source_only_count"] == 1


def test_missing_worker_binary_falls_back_with_warning(tmp_path: Path) -> None:
    src, dest = tmp_path / "src", tmp_path / "dest"
    _write(src, "images/a.bin", b"same")
    _write(dest, "images/a.bin", b"same")

    result = verify_backup_hashes.run_backup_full_verify(
        src,
        dest,
        hash_dirs=["images"],
        worker_bin=tmp_path / "no-such-media-worker",
    )

    assert result["hash_engine"] == "python"
    assert result["verify_engine"] == "python"
    assert result["verify"]["ok"] is True
    assert any("Rust hash-tree" in warning for warning in result["warnings"])
    assert any("Rust verify-copy" in warning for warning in result["warnings"])


def test_rust_outputs_are_used_when_available(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src, dest = tmp_path / "src", tmp_path / "dest"
    _write(src, "images/a.bin", b"same")
    _write(dest, "images/a.bin", b"same")
    calls: list[list[str]] = []

    def fake_run(worker: Path, args: list[str]):
        calls.append(args)
        if args[0] == "hash-tree":
            return {"hashes": {"images/a.bin": SHA256_A}, "errors": []}, ""
        if args[0] == "verify-copy":
            return {
                "ok": True,
                "live_source": True,
                "total": 1,
                "dest_files": 1,
                "checked": 1,
                "bytes_hashed": 8,
                "missing": [],
                "source_only": ["images/new.bin"],
                "corrupt": [],
                "changed": [],
                "extra": [],
                "size_mismatches": [],
                "errors": [],
                "elapsed_ms": 3,
            }, ""
        raise AssertionError(f"unexpected args: {args}")

    monkeypatch.setattr(verify_backup_hashes, "_run_rust_json", fake_run)

    result = verify_backup_hashes.run_backup_full_verify(
        src, dest, hash_dirs=["images"], worker_bin=Path("media-worker")
    )

    assert result["hash_engine"] == "rust"
    assert result["verify_engine"] == "rust"
    assert result["hashes"] == {"images/a.bin": SHA256_A}
    assert result["verify"]["ok"] is True
    assert result["verify"]["bytes_hashed"] == 8
    assert result["verify"]["source_only"] == ["images/new.bin"]
    assert result["verify"]["source_only_count"] == 1
    assert result["warnings"] == []
    verify_call = next(args for args in calls if args[0] == "verify-copy")
    assert "--live-source" in verify_call
    assert "--exclude-dirs" in verify_call
    exclude_arg = verify_call[verify_call.index("--exclude-dirs") + 1]
    assert "lancedb" in exclude_arg
    assert "lancedb_backup_*" in exclude_arg


def test_bad_rust_report_triggers_python_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src, dest = tmp_path / "src", tmp_path / "dest"
    _write(src, "images/a.bin", b"same")
    _write(dest, "images/a.bin", b"same")

    def fake_run(worker: Path, args: list[str]):
        if args[0] == "hash-tree":
            return {"hashes": "not-a-dict", "errors": []}, ""
        return {"ok": True}, ""

    monkeypatch.setattr(verify_backup_hashes, "_run_rust_json", fake_run)

    result = verify_backup_hashes.run_backup_full_verify(
        src, dest, hash_dirs=["images"], worker_bin=Path("media-worker")
    )

    assert result["hash_engine"] == "python"
    assert result["verify_engine"] == "python"
    assert result["hashes"]["images/a.bin"] == hashlib.sha256(b"same").hexdigest()
    assert result["verify"]["ok"] is True
    assert len(result["warnings"]) == 2


def test_cli_writes_report_with_worker_fallback(tmp_path: Path) -> None:
    src, dest = tmp_path / "src", tmp_path / "dest"
    backup = tmp_path / "backup"
    backup.mkdir()
    _write(src, "images/a.bin", b"good")
    _write(dest, "images/a.bin", b"good")
    (backup / ".source_stats.json").write_text(
        json.dumps({"images": {"files": 1, "bytes": 4}}), encoding="utf-8"
    )
    (backup / ".lancedb_stats.json").write_text("null", encoding="utf-8")
    out = tmp_path / "report.json"

    code = verify_backup_hashes.main(
        [
            "--src",
            str(src),
            "--dest",
            str(dest),
            "--backup-dir",
            str(backup),
            "--json",
            str(out),
            "--worker-bin",
            "",
        ]
    )

    assert code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["hash_engine"] == "python"
    assert report["verify_engine"] == "python"
    assert report["verify"]["ok"] is True
    assert report["hashes"] == {"images/a.bin": SHA256_A}
