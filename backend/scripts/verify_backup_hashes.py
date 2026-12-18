"""备份 `--verify-hash` 的全量校验辅助脚本：Rust 优先，Python 自动回退。

职责：
1. 在备份端 storage 上计算全量 SHA-256（`hash-tree`），输出与 `manifest.json`
   的 `hashes` 兼容的 `{相对路径: 十六进制}` 映射；
2. 将源端 storage 与备份端 storage 做双端全量比对（`verify-copy --live-source`），
   区分缺失 / 同大小内容不一致（corrupt）/ 备份后源端又写（changed）/ 多余文件；
3. Rust 二进制缺失、退出码非零、输出非法时，自动回退现有 Python 实现
   （`verify_backup_sample.py` 的全量模式 + 顺序哈希），并在报告中标注引擎与告警。

边界：只读、不删改任何备份/源端文件；最终哪些问题判失败、写入 manifest 由
`backup_data.sh` 的校验块决定（本脚本退出码 0 表示报告已生成）。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

try:  # 作为包导入（测试：from scripts.verify_backup_hashes import ...）
    from .verify_backup_sample import (
        EXCLUDED_DIR_PREFIXES,
        EXCLUDED_DIRS,
        sha256_file,
        verify,
    )
except ImportError:  # 直接执行脚本：backend/scripts 已在 sys.path
    from verify_backup_sample import (  # type: ignore[no-redef]
        EXCLUDED_DIR_PREFIXES,
        EXCLUDED_DIRS,
        sha256_file,
        verify,
    )

"""写入报告时每类问题最多保留的样例条数（完整计数仍保留）。"""
SAMPLE_LIMIT = 20

"""单次 Rust 调用超时（秒）；超时按失败处理并回退 Python。"""
RUST_TIMEOUT_SECONDS = 7200


def _read_env_value(env_path: Path, key: str) -> str:
    """从 .env 文件读取一个键（去 CR/引号），异常或缺失返回空串。"""
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    prefix = f"{key}="
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(prefix):
            value = stripped[len(prefix) :].strip().strip('"').strip("'")
            return value
    return ""


def resolve_worker_bin(explicit: str | None = None) -> Path | None:
    """解析 media-worker 二进制路径；显式参数为空/不存在时不回退到 .env。"""
    if explicit is not None:
        raw = explicit.strip()
        if not raw:
            return None
        candidate = Path(raw)
        return candidate if candidate.is_file() else None

    raw = os.environ.get("MEDIA_WORKER_BIN", "").strip()
    if not raw:
        env_path = Path(__file__).resolve().parents[2] / "backend" / ".env"
        raw = _read_env_value(env_path, "MEDIA_WORKER_BIN")
    if not raw:
        return None
    candidate = Path(raw)
    if candidate.is_file():
        return candidate
    if os.name == "nt" and not raw.lower().endswith(".exe"):
        with_exe = Path(f"{raw}.exe")
        if with_exe.is_file():
            return with_exe
    return None


def collect_hash_dirs(backup_dir: Path) -> tuple[list[str], list[str]]:
    """从备份步骤 5 之前冻结的源端统计文件推导全量哈希目录列表。

    与 `backup_data.sh` 内联校验的 `dir_stats` 口径一致：只包含源端存在
    （统计非 null）的目录，以及 lancedb 快照（若源端有）。
    """
    dirs: list[str] = []
    warnings: list[str] = []
    source_stats = backup_dir / ".source_stats.json"
    try:
        with source_stats.open(encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            for name, stats in data.items():
                if stats is not None and name not in dirs:
                    dirs.append(str(name))
        else:
            warnings.append("源端统计快照 .source_stats.json 格式异常，无法确定全部哈希目录")
    except (OSError, ValueError) as exc:
        warnings.append(f"读取源端统计快照失败（{exc}），无法确定全部哈希目录")

    lance_stats = backup_dir / ".lancedb_stats.json"
    if lance_stats.exists():
        try:
            with lance_stats.open(encoding="utf-8") as fh:
                lancedb_data = json.load(fh)
            if lancedb_data is not None and "lancedb" not in dirs:
                dirs.append("lancedb")
        except (OSError, ValueError) as exc:
            warnings.append(f"读取 lancedb 统计快照失败（{exc}）")
    return dirs, warnings


def backup_exclude_tokens() -> list[str]:
    """供 Rust `--exclude-dirs` 使用的排除清单，与抽样校验口径保持一致。"""
    tokens = sorted(EXCLUDED_DIRS)
    tokens.append("lancedb")
    tokens.extend(f"{prefix}*" for prefix in EXCLUDED_DIR_PREFIXES)
    deduped: list[str] = []
    for token in tokens:
        if token not in deduped:
            deduped.append(token)
    return deduped


def _run_rust_json(worker: Path, args: list[str]) -> tuple[dict[str, Any] | None, str]:
    """调用 Rust CLI 并解析 stdout JSON；任何失败都返回 (None, 原因)。"""
    try:
        proc = subprocess.run(
            [str(worker), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=RUST_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"启动失败：{exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:300]
        return None, f"退出码 {proc.returncode}：{detail}"
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        return None, f"输出不是合法 JSON：{exc}"
    if not isinstance(data, dict):
        return None, "输出 JSON 不是对象"
    return data, ""


def _rust_hash_tree(worker: Path, dest: Path, dirs: list[str]) -> tuple[dict[str, str] | None, str]:
    raw, reason = _run_rust_json(worker, ["hash-tree", str(dest), "--dirs", ",".join(dirs)])
    if raw is None:
        return None, reason
    errors = raw.get("errors")
    if errors:
        return None, f"报告 {len(errors)} 个文件错误"
    hashes = raw.get("hashes")
    if not isinstance(hashes, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in hashes.items()
    ):
        return None, "hashes 字段格式错误"
    return hashes, ""


def _python_hash_tree(dest: Path, dirs: list[str]) -> tuple[dict[str, str], list[str]]:
    """Python 顺序全量哈希回退（与原备份脚本内联实现等价）。"""
    hashes: dict[str, str] = {}
    warnings: list[str] = []
    for dirname in dirs:
        root_dir = dest / dirname
        if not root_dir.is_dir():
            continue
        for dirpath, _dirnames, filenames in os.walk(root_dir):
            for filename in filenames:
                file_path = Path(dirpath) / filename
                rel = file_path.relative_to(dest).as_posix()
                try:
                    hashes[rel] = sha256_file(file_path)
                except OSError as exc:
                    warnings.append(f"哈希计算失败 {rel}: {exc}")
    return dict(sorted(hashes.items())), warnings


def _summarize_rust_verify(raw: dict[str, Any]) -> dict[str, Any]:
    missing = list(raw.get("missing") or [])
    source_only = list(raw.get("source_only") or [])
    corrupt = list(raw.get("corrupt") or [])
    changed = list(raw.get("changed") or [])
    extra = list(raw.get("extra") or [])
    size_mismatches = list(raw.get("size_mismatches") or [])
    errors = list(raw.get("errors") or [])
    return {
        "engine": "rust",
        "ok": bool(raw.get("ok")),
        "live_source": bool(raw.get("live_source", False)),
        "total": int(raw.get("total") or 0),
        "dest_files": int(raw.get("dest_files") or 0),
        "checked": int(raw.get("checked") or 0),
        "bytes_hashed": int(raw.get("bytes_hashed") or 0),
        "missing_count": len(missing),
        "missing": missing[:SAMPLE_LIMIT],
        "source_only_count": len(source_only),
        "source_only": source_only[:SAMPLE_LIMIT],
        "corrupt_count": len(corrupt),
        "corrupt": corrupt[:SAMPLE_LIMIT],
        "changed_count": len(changed),
        "changed": changed[:SAMPLE_LIMIT],
        "extra_count": len(extra),
        "extra": extra[:SAMPLE_LIMIT],
        "size_mismatch_count": len(size_mismatches),
        "size_mismatches": size_mismatches[:SAMPLE_LIMIT],
        "error_count": len(errors),
        "errors": errors[:SAMPLE_LIMIT],
        "elapsed_ms": int(raw.get("elapsed_ms") or 0),
    }


def _summarize_python_verify(raw: dict[str, Any], elapsed_ms: int) -> dict[str, Any]:
    changed = list(raw.get("changed") or [])
    changed_count = int(raw.get("changed_count", len(changed)))
    extra = list(raw.get("extra") or [])
    return {
        "engine": "python",
        "ok": bool(raw.get("ok")),
        "live_source": True,
        "total": int(raw.get("total") or 0),
        "dest_files": None,
        "checked": int(raw.get("checked") or 0),
        "bytes_hashed": None,
        "missing_count": int(raw.get("missing_count", len(raw.get("missing") or []))),
        "missing": list(raw.get("missing") or [])[:SAMPLE_LIMIT],
        "source_only_count": int(raw.get("source_only_count", len(raw.get("source_only") or []))),
        "source_only": list(raw.get("source_only") or [])[:SAMPLE_LIMIT],
        "corrupt_count": int(raw.get("corrupt_count", len(raw.get("corrupt") or []))),
        "corrupt": list(raw.get("corrupt") or [])[:SAMPLE_LIMIT],
        "changed_count": changed_count,
        "changed": changed[:SAMPLE_LIMIT],
        "extra_count": int(raw.get("extra_count", len(extra))),
        "extra": extra[:SAMPLE_LIMIT],
        "size_mismatch_count": changed_count,
        "size_mismatches": [{"path": rel} for rel in changed[:SAMPLE_LIMIT]],
        "error_count": 0,
        "errors": [],
        "elapsed_ms": elapsed_ms,
    }


def _rust_verify_copy(
    worker: Path, src: Path, dest: Path, exclude_tokens: list[str]
) -> tuple[dict[str, Any] | None, str]:
    args = ["verify-copy", str(src), str(dest), "--live-source"]
    if exclude_tokens:
        args.extend(["--exclude-dirs", ",".join(exclude_tokens)])
    raw, reason = _run_rust_json(worker, args)
    if raw is None:
        return None, reason
    required = (
        "ok",
        "total",
        "checked",
        "missing",
        "source_only",
        "corrupt",
        "changed",
        "extra",
        "errors",
    )
    if any(key not in raw for key in required):
        return None, "报告缺少必要字段"
    list_keys = (
        "missing",
        "source_only",
        "corrupt",
        "changed",
        "extra",
        "size_mismatches",
        "errors",
    )
    if any(not isinstance(raw.get(key), list) for key in list_keys):
        return None, "报告列表字段格式错误"
    return raw, ""


def run_backup_full_verify(
    src: Path,
    dest: Path,
    *,
    hash_dirs: list[str],
    worker_bin: Path | None,
    exclude_tokens: list[str] | None = None,
) -> dict[str, Any]:
    """执行备份全量哈希 + 双端内容比对；Rust 失败/缺失自动回退 Python。"""
    started = time.perf_counter()
    warnings: list[str] = []
    hashes: dict[str, str] = {}
    hash_engine = "none"

    if hash_dirs:
        if worker_bin is not None:
            rust_hashes, reason = _rust_hash_tree(worker_bin, dest, hash_dirs)
            if rust_hashes is not None:
                hashes = dict(sorted(rust_hashes.items()))
                hash_engine = "rust"
            else:
                warnings.append(f"Rust hash-tree 不可用/失败（{reason}），回退 Python 全量哈希")
        if hash_engine != "rust":
            hashes, py_warnings = _python_hash_tree(dest, hash_dirs)
            hash_engine = "python"
            warnings.extend(py_warnings)

    verify_summary: dict[str, Any] | None = None
    verify_engine = "none"
    if not src.is_dir() or not dest.is_dir():
        warnings.append("跳过双端全量校验：源端或备份端 storage 目录不存在")
    else:
        if worker_bin is not None:
            raw, reason = _rust_verify_copy(
                worker_bin,
                src,
                dest,
                exclude_tokens if exclude_tokens is not None else backup_exclude_tokens(),
            )
            if raw is not None:
                verify_summary = _summarize_rust_verify(raw)
                verify_engine = "rust"
            else:
                warnings.append(f"Rust verify-copy 不可用/失败（{reason}），回退 Python 全量校验")
        if verify_summary is None:
            fallback_started = time.perf_counter()
            raw_py = verify(src, dest, full=True, live_source=True)
            elapsed_ms = int((time.perf_counter() - fallback_started) * 1000)
            verify_summary = _summarize_python_verify(raw_py, elapsed_ms)
            verify_engine = "python"

    return {
        "hash_engine": hash_engine,
        "verify_engine": verify_engine,
        "hashes": hashes,
        "verify": verify_summary,
        "warnings": warnings,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="备份全量哈希校验（Rust 优先，失效回退 Python）")
    parser.add_argument("--src", required=True, type=Path, help="源端 storage 根目录")
    parser.add_argument("--dest", required=True, type=Path, help="备份端 storage 根目录")
    parser.add_argument("--backup-dir", required=True, type=Path, help="本次备份根目录（读冻结统计）")
    parser.add_argument("--json", type=Path, default=None, help="报告输出路径；不填则打印到 stdout")
    parser.add_argument("--worker-bin", default=None, help="media-worker 路径；不填读环境/.env")
    args = parser.parse_args(argv)

    hash_dirs, warnings = collect_hash_dirs(args.backup_dir)
    worker_bin = resolve_worker_bin(args.worker_bin)
    result = run_backup_full_verify(
        args.src,
        args.dest,
        hash_dirs=hash_dirs,
        worker_bin=worker_bin,
    )
    result["warnings"] = warnings + result["warnings"]
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    verify_info = result.get("verify") or {}
    print(
        f"全量哈希校验完成：hash_engine={result['hash_engine']} "
        f"verify_engine={result['verify_engine']} "
        f"hashes={len(result['hashes'])} "
        f"checked={verify_info.get('checked', 0)}/{verify_info.get('total', 0)} "
        f"missing={verify_info.get('missing_count', 0)} "
        f"source_only={verify_info.get('source_only_count', 0)} "
        f"corrupt={verify_info.get('corrupt_count', 0)} "
        f"changed={verify_info.get('changed_count', 0)} "
        f"extra={verify_info.get('extra_count', 0)}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
