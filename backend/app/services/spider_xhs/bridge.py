"""Spider_XHS 外部进程桥接（方案 A）。

后端不直接 import 第三方 Spider_XHS 仓库（它的依赖与签名 JS 运行环境独立于
后端 Python 3.12），而是：

1. 探测外部仓库目录 + 独立虚拟环境 Python；
2. 用该 Python 启动仓库内的 ``scripts/spider_xhs_bridge.py``；
3. 桥接脚本下载媒体并输出标准化 ``manifest.json``，后端读取后入库。

Cookie 只通过文件路径传给子进程，不进入命令行参数或日志。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)

# 仓库内桥接脚本（对路径 parents 计算：backend/app/services/spider_xhs/bridge.py）
_BRIDGE_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "spider_xhs_bridge.py"
_COOKIE_FILE_NAME = "xiaohongshu_cookies.json"
_ALLOWED_MODES = ("note", "search", "user", "likes", "collects", "comments")


class SpiderXhsBridgeError(RuntimeError):
    """Spider_XHS 桥接配置错误或子进程失败。"""


class SpiderXhsTimeoutError(TimeoutError):
    """Spider_XHS 桥接子进程超时（任务层按可恢复错误处理）。"""


@dataclass(frozen=True)
class BridgeResult:
    """一次桥接子进程执行的结果。"""

    returncode: int
    manifest_path: Path
    output_dir: Path
    log_path: Path


def _bridge_script_path() -> Path:
    return _BRIDGE_SCRIPT


def _resolve_python_candidate(value: str) -> Path | None:
    text = (value or "").strip()
    if not text:
        return None
    candidate = Path(os.path.expandvars(text)).expanduser()
    return candidate if candidate.is_file() else None


def resolve_spider_xhs_python() -> Path | None:
    """解析外部 Spider_XHS 独立环境 Python 解释器。

    优先使用 ``SPIDER_XHS_PYTHON``；未配置时自动探测
    ``<SPIDER_XHS_DIR>/{.venv,venv}/{Scripts/python.exe,bin/python}``。
    """
    configured = _resolve_python_candidate(str(settings.spider_xhs_python or ""))
    if configured is not None:
        return configured
    base = Path(str(settings.spider_xhs_dir or "")).expanduser()
    if not base.is_dir():
        return None
    for relative in (
        Path(".venv") / "Scripts" / "python.exe",
        Path("venv") / "Scripts" / "python.exe",
        Path(".venv") / "bin" / "python",
        Path("venv") / "bin" / "python",
    ):
        candidate = base / relative
        if candidate.is_file():
            return candidate
    return None


def spider_xhs_status() -> dict[str, Any]:
    """返回 Spider_XHS 接入状态与不可用原因（供 API/诊断使用）。"""
    base = Path(str(settings.spider_xhs_dir or "")).expanduser()
    python_path = resolve_spider_xhs_python()
    dir_ok = (base / "apis" / "xhs_pc_apis.py").is_file()
    bridge_ok = _bridge_script_path().is_file()
    cookie_path = cookie_file_path()
    cookie_ok = cookie_path.is_file() and cookie_path.stat().st_size > 0
    node_path = shutil.which("node")
    node_ok = bool(node_path)
    reasons: list[str] = []
    warnings: list[str] = []
    if not base.is_dir():
        reasons.append(
            f"未找到 Spider_XHS 外部仓库目录：{base}（可从 GitHub 克隆后配置 SPIDER_XHS_DIR）"
        )
    elif not dir_ok:
        reasons.append(f"Spider_XHS 目录缺少 apis/xhs_pc_apis.py：{base}")
    if python_path is None:
        if str(settings.spider_xhs_python or "").strip():
            reasons.append(
                f"SPIDER_XHS_PYTHON 指向的解释器不存在：{settings.spider_xhs_python}"
            )
        else:
            reasons.append(
                "未找到 Spider_XHS 独立环境 Python（请配置 SPIDER_XHS_PYTHON "
                "或在外部仓库创建 .venv/venv）"
            )
    if not bridge_ok:
        reasons.append(f"缺少桥接脚本：{_bridge_script_path()}")
    if not cookie_ok:
        reasons.append(
            f"未找到小红书 Cookie：{cookie_path}（请先在采集管理页导入或一键获取）"
        )
    if not node_ok:
        warnings.append("未找到 Node.js（Spider_XHS 的 JS 签名脚本需要 Node.js 20+）")
    return {
        "available": not reasons,
        "dir": str(base),
        "dir_ok": dir_ok,
        "python": str(python_path) if python_path else None,
        "python_ok": python_path is not None,
        "bridge_script": str(_bridge_script_path()),
        "bridge_script_ok": bridge_ok,
        "cookie_ok": cookie_ok,
        "node_ok": node_ok,
        "node": node_path or None,
        "warnings": warnings,
        "reasons": reasons,
    }


def cookie_file_path() -> Path:
    """当前项目保存的小红书 Cookie 文件（与采集/关注同步共用同一份）。"""
    return Path(settings.storage_root) / "cookies" / _COOKIE_FILE_NAME


def bridge_output_dir(task_id: int) -> Path:
    """任务级桥接输出目录（位于 storage/spider_xhs/task_{id}）。"""
    return Path(settings.storage_root) / "spider_xhs" / f"task_{task_id}"


def bridge_log_path(task_id: int) -> Path:
    """任务级桥接子进程日志路径。"""
    return Path(settings.storage_root) / "logs" / "spider_xhs" / f"task_{task_id}.log"


def build_bridge_command(
    payload: dict[str, Any],
    *,
    output_dir: Path,
    manifest_path: Path,
    cookie_file: Path,
) -> list[str]:
    """构造外部 Python 执行桥接脚本的命令行参数列表（不含 Cookie 原文）。"""
    mode = str(payload.get("mode") or "search").strip()
    if mode not in _ALLOWED_MODES:
        raise SpiderXhsBridgeError(f"不支持的 Spider_XHS 模式：{mode}")
    python_path = resolve_spider_xhs_python()
    if python_path is None:
        raise SpiderXhsBridgeError(
            "未找到 Spider_XHS 独立环境 Python：请配置 SPIDER_XHS_PYTHON 或创建 venv"
        )
    base = Path(str(settings.spider_xhs_dir or "")).expanduser()
    cmd = [
        str(python_path),
        "-u",
        str(_bridge_script_path()),
        "--spider-dir",
        str(base),
        "--mode",
        mode,
        "--limit",
        str(int(payload.get("limit") or 20)),
        "--output-dir",
        str(output_dir),
        "--manifest",
        str(manifest_path),
        "--cookie-file",
        str(cookie_file),
    ]
    query = str(payload.get("query") or "").strip()
    if query:
        cmd += ["--query", query]
    raw_url = payload.get("url")
    urls: list[str] = []
    if isinstance(raw_url, str) and raw_url.strip():
        urls.append(raw_url.strip())
    raw_urls = payload.get("urls")
    if isinstance(raw_urls, list):
        urls.extend(str(item).strip() for item in raw_urls if str(item).strip())
    for url in dict.fromkeys(urls):
        cmd += ["--url", url]
    if payload.get("sort_type") is not None:
        cmd += ["--sort-type", str(int(payload.get("sort_type") or 0))]
    if payload.get("note_type") is not None:
        cmd += ["--note-type", str(int(payload.get("note_type") or 0))]
    delay_min = float(getattr(settings, "spider_xhs_note_delay_min", 1.5) or 0)
    delay_max = float(getattr(settings, "spider_xhs_note_delay_max", 3.5) or 0)
    if delay_max < delay_min:
        delay_min, delay_max = delay_max, delay_min
    cmd += ["--delay-min", str(max(0.0, delay_min)), "--delay-max", str(max(0.0, delay_max))]
    return cmd


def _read_log_tail(path: Path, max_lines: int = 20) -> str:
    """读取日志尾部若干行（失败返回空串，供错误摘要展示）。"""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        logger.debug("读取 Spider_XHS 日志尾部失败（忽略）: %s — %s", path, exc)
        return ""
    return "\n".join(lines[-max_lines:])


async def _kill_process(proc: asyncio.subprocess.Process) -> None:
    """终止桥接子进程并回收（取消/超时路径统一调用）。"""
    try:
        proc.kill()
    except ProcessLookupError as exc:
        logger.debug("Spider_XHS 子进程已退出（预期降级）: %s", exc)
    except Exception as exc:  # noqa: BLE001 —— 清理失败不掩盖原始异常
        logger.debug("Spider_XHS 子进程 kill 失败（忽略）: %s", exc)
    try:
        await proc.wait()
    except Exception as exc:  # noqa: BLE001 —— 回收失败只记日志
        logger.debug("Spider_XHS 子进程回收失败（忽略）: %s", exc)


def reset_bridge_output_dir(output_dir: Path) -> None:
    """清理任务级输出目录，避免重试时复用上一轮的旧 manifest/媒体文件。"""
    if output_dir.exists():
        try:
            shutil.rmtree(output_dir)
        except OSError as exc:
            raise SpiderXhsBridgeError(
                f"清理 Spider_XHS 输出目录失败：{output_dir} — {exc}"
            ) from exc
    output_dir.mkdir(parents=True, exist_ok=True)


async def run_bridge(task_id: int, payload: dict[str, Any]) -> BridgeResult:
    """启动外部 Spider_XHS 桥接脚本并等待完成。

    Raises:
        SpiderXhsBridgeError: 配置缺失/启动失败。
        SpiderXhsTimeoutError: 超过 ``spider_xhs_timeout_seconds``。
        asyncio.CancelledError: 任务被取消（会先终止并回收子进程）。
    """
    output_dir = bridge_output_dir(task_id)
    manifest_path = output_dir / "manifest.json"
    log_path = bridge_log_path(task_id)
    reset_bridge_output_dir(output_dir)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_bridge_command(
        payload,
        output_dir=output_dir,
        manifest_path=manifest_path,
        cookie_file=cookie_file_path(),
    )
    log_handle = open(log_path, "wb")
    try:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=log_handle,
                stderr=asyncio.subprocess.STDOUT,
                cwd=str(Path(str(settings.spider_xhs_dir or "")).expanduser()),
                env={
                    **os.environ,
                    "PYTHONIOENCODING": "utf-8",
                    "PYTHONUNBUFFERED": "1",
                },
            )
        except Exception as exc:  # noqa: BLE001 —— 启动失败按桥接错误上抛
            raise SpiderXhsBridgeError(
                f"启动 Spider_XHS 桥接子进程失败: {type(exc).__name__}: {exc}"
            ) from exc
        timeout = float(settings.spider_xhs_timeout_seconds or 600)
        try:
            await asyncio.wait_for(proc.wait(), timeout=timeout)
        except TimeoutError as exc:
            await _kill_process(proc)
            raise SpiderXhsTimeoutError(
                f"Spider_XHS 桥接执行超时（>{timeout:.0f} 秒），已终止子进程"
            ) from exc
        except asyncio.CancelledError:
            await _kill_process(proc)
            raise
        returncode = int(proc.returncode if proc.returncode is not None else 1)
    finally:
        log_handle.close()
    if returncode != 0:
        tail = await asyncio.to_thread(_read_log_tail, log_path)
        raise SpiderXhsBridgeError(
            f"Spider_XHS 桥接执行失败（退出码 {returncode}）"
            + (f"：{tail}" if tail else "")
        )
    return BridgeResult(
        returncode=returncode,
        manifest_path=manifest_path,
        output_dir=output_dir,
        log_path=log_path,
    )


def load_manifest(path: Path) -> dict[str, Any]:
    """读取并校验桥接脚本输出的 manifest.json。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SpiderXhsBridgeError(f"读取 Spider_XHS manifest 失败: {path} — {exc}") from exc
    if not isinstance(data, dict):
        raise SpiderXhsBridgeError(f"Spider_XHS manifest 不是 JSON 对象: {path}")
    if not isinstance(data.get("notes"), list):
        raise SpiderXhsBridgeError(f"Spider_XHS manifest 缺少 notes 列表: {path}")
    return data
