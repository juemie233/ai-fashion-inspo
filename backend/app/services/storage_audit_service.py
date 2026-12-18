"""存储完整性 Rust sidecar 调用（可选）。

`storage-audit` 是独立只读 CLI：输入数据库 expected 路径清单（可附带
`size` / `sha256`），扫描 images/thumbnails/videos，返回缺失/孤立/大小不一致；
`verify_hash=True` 时开启 `--hash`，额外逐文件 SHA-256 比对。未配置二进制、
超时或失败时返回 None，由 `admin_stats_service` 回退原 Python 扫描实现。
"""

import asyncio
import json
import logging
import tempfile
from pathlib import Path
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)


def find_storage_audit_binary() -> Path | None:
    """从 MEDIA_WORKER_BIN 同目录查找 storage audit 二进制。

    约定：media-worker.exe 与 storage_audit.exe 一起构建/部署；不单独新增配置项。
    支持 Windows 的 storage_audit.exe 和 Rust 默认生成的 storage_audit。
    """
    configured = (settings.media_worker_bin or "").strip()
    if not configured:
        return None
    worker = Path(configured).expanduser()
    for name in ("storage_audit.exe", "storage_audit", "storage-audit.exe", "storage-audit"):
        candidate = worker.with_name(name)
        if candidate.is_file():
            return candidate
    return None


def _normalize_expected_entries(
    expected_paths: list[str | dict[str, Any]],
) -> list[dict[str, Any]]:
    """把调用方入参归一成 Rust manifest 的 expected 条目。

    支持两种形态（向后兼容旧调用方）：
    - `"images/a.jpg"` → `{"path": "images/a.jpg"}`；
    - `{"path": ..., "size": int, "sha256": str}` → 保留合法的 size/sha256，
      供 Rust 做大小/哈希比对；非法值忽略（不传错字段导致解析失败）。
    """
    entries: list[dict[str, Any]] = []
    for raw in expected_paths:
        if isinstance(raw, dict):
            path = str(raw.get("path") or "").strip()
            if not path:
                continue
            entry: dict[str, Any] = {"path": path}
            size = raw.get("size")
            if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
                entry["size"] = size
            sha256 = raw.get("sha256")
            if isinstance(sha256, str):
                normalized_sha = sha256.strip().lower()
                if len(normalized_sha) == 64 and all(
                    ch in "0123456789abcdef" for ch in normalized_sha
                ):
                    entry["sha256"] = normalized_sha
            entries.append(entry)
        else:
            entries.append({"path": str(raw)})
    return entries


async def run_storage_audit(
    expected_paths: list[str | dict[str, Any]],
    *,
    verify_hash: bool = False,
) -> dict | None:
    """调用 Rust 扫描；未配置/失败返回 None。

    Args:
        expected_paths: 期望存在的相对路径列表，或带 size/sha256 的条目 dict 列表。
        verify_hash: 是否开启 `--hash`（对 manifest 中带 sha256 的条目逐文件校验）。

    Returns:
        Rust 报告的 dict（missing / orphans / size_mismatches / hash_mismatches ...），
        调用方负责映射业务字段。
    """
    binary = find_storage_audit_binary()
    if binary is None:
        return None
    with tempfile.TemporaryDirectory(
        prefix="storage-audit-", dir=settings.storage_root
    ) as temp_dir:
        temp_path = Path(temp_dir)
        manifest_path = temp_path / "manifest.json"
        report_path = temp_path / "report.json"
        manifest_path.write_text(
            json.dumps(
                {"expected": _normalize_expected_entries(expected_paths)},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        args = [
            str(binary),
            str(settings.storage_root),
            str(manifest_path),
            "--dirs",
            "images,thumbnails,videos",
            "--output",
            str(report_path),
        ]
        if verify_hash:
            args.append("--hash")
        process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=settings.media_worker_audit_timeout_seconds,
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            logger.warning("Rust storage-audit 超时，回退 Python 完整性检查")
            return None
        if process.returncode != 0:
            logger.warning(
                "Rust storage-audit 失败（exit %s），回退 Python：%s",
                process.returncode,
                stderr.decode("utf-8", errors="replace")[:500],
            )
            return None
        try:
            return json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            logger.warning("Rust storage-audit 报告无法解析，回退 Python：%s", exc)
            return None
