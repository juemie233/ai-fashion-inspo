"""模型级 Prompt 管理：每个模型拥有独立的分析 Prompt，完全隔离。

Prompt 存储于 ``backend/prompt_configs.json``，键为模型名（如 ``qwen3-vl:8b-instruct``）。
未显式配置的模型回退到全局默认 ``settings.ai_analysis_prompt``。
"""

import asyncio
import hashlib
import json
import logging
import os
import tempfile
from pathlib import Path

from app.config import settings

logger = logging.getLogger(__name__)

_PROMPT_FILE = Path(__file__).resolve().parent.parent.parent / "prompt_configs.json"

# 串行化读-改-写，避免并发更新互相覆盖
_write_lock = asyncio.Lock()

# 读缓存（按文件 mtime 失效重载）：get_model_prompt 位于 AI 分析高频路径
_cache: dict = {"mtime": None, "data": None}


def prompt_version(prompt: str) -> str:
    """计算 Prompt 的内容版本（SHA-256 前 8 位），用于追溯分析所用 Prompt。

    prompt 为空时返回空串，避免把 `sha256("")` 的假版本写入日志。
    """
    if not prompt:
        return ""
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:8]


def atomic_write_json(path: Path, data: object) -> None:
    """原子写 JSON 配置：同目录临时文件 + fsync + os.replace。

    分析进程随时会读 prompt_configs.json；直接 write_text 在 Windows 上可能
    截断/半写，读取侧只能静默回退默认 Prompt，导致分析口径悄悄漂移。临时文件
    写完后原子替换，读者要么看到旧完整文件、要么看到新完整文件。
    """
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception as exc:
        logger.debug("atomic_write_json: 清理临时文件前忽略异常（预期降级）：%s", exc)
        try:
            os.unlink(tmp_name)
        except OSError as cleanup_exc:
            logger.debug("atomic_write_json: 删除临时文件失败（预期降级）：%s", cleanup_exc)
        raise


def _load() -> dict[str, str]:
    """读取 Prompt 配置（按 mtime 缓存）；文件不存在或损坏时返回空字典。"""
    if not _PROMPT_FILE.exists():
        _cache["mtime"] = None
        _cache["data"] = None
        return {}
    try:
        mtime = _PROMPT_FILE.stat().st_mtime
    except OSError as exc:
        logger.debug("_load: 忽略异常（预期降级）：%s", exc)
        return _cache["data"] or {}
    if _cache["mtime"] == mtime and _cache["data"] is not None:
        return _cache["data"]
    try:
        raw = json.loads(_PROMPT_FILE.read_text(encoding="utf-8"))
        data = raw if isinstance(raw, dict) else {}
    except Exception as exc:
        logger.debug("_load: 忽略异常（预期降级）：%s", exc)
        data = {}
    # 只保留「模型名 → Prompt 字符串」的合法条目，坏条目不参与后续读写
    data = {
        str(name): value for name, value in data.items() if isinstance(name, str) and isinstance(value, str)
    }
    _cache["mtime"] = mtime
    _cache["data"] = data
    return data


def _invalidate_cache() -> None:
    """清空读缓存：任何写入后调用，保证下一次读取拿到磁盘上的最新内容。"""
    _cache["mtime"] = None
    _cache["data"] = None


def get_model_prompt(model_name: str) -> str:
    """返回指定模型的分析 Prompt（未配置则用全局默认）。"""
    return _load().get(model_name) or settings.ai_analysis_prompt


def is_model_prompt_custom(model_name: str) -> bool:
    """返回指定模型是否配置了自定义 Prompt（空串视为未配置，回退全局默认）。"""
    return bool(_load().get(model_name))


async def set_model_prompt(model_name: str, prompt: str) -> None:
    """保存指定模型的分析 Prompt（持久化到 prompt_configs.json）。"""
    async with _write_lock:
        data = dict(_load())
        data[model_name] = prompt

        def _write() -> None:
            atomic_write_json(_PROMPT_FILE, data)

        await asyncio.to_thread(_write)
        _invalidate_cache()


async def reset_model_prompt(model_name: str) -> None:
    """删除指定模型的自定义 Prompt，回退全局默认（幂等：无覆盖时不写文件）。"""
    async with _write_lock:
        data = dict(_load())
        if model_name in data:
            del data[model_name]

            def _write() -> None:
                atomic_write_json(_PROMPT_FILE, data)

            await asyncio.to_thread(_write)
            _invalidate_cache()


def get_all_model_prompts() -> dict[str, str]:
    """返回所有有自定义 Prompt 的模型（键为模型名）。"""
    return _load()


# Prompt 版本历史文件（由 AI 设置页的「保存版本 / 回滚」接口写入，
# 多模型组合分析读取该文件把历史版本 Prompt 解析为文本用于分析）
_VERSIONS_FILE = Path(__file__).resolve().parent.parent.parent / "prompt_versions.json"


def get_prompt_versions(model_name: str) -> list[dict]:
    """读取指定模型的 Prompt 版本历史（与 AI 设置页共用 prompt_versions.json）。

    返回按保存顺序排列的版本列表（最早的为 #1），每项含
    ``prompt`` / ``saved_at`` / ``length`` 字段；文件不存在或损坏时返回空列表。
    """
    if not _VERSIONS_FILE.exists():
        return []
    try:
        data = json.loads(_VERSIONS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            versions = data.get(model_name, [])
        else:
            versions = []  # 兼容旧的平铺格式（不按模型隔离的已废弃格式）
        return versions if isinstance(versions, list) else []
    except Exception as exc:
        logger.debug("get_prompt_versions: 忽略异常（预期降级）：%s", exc)
        return []


async def copy_model_prompt(source: str, destination: str) -> None:
    """将源模型的 Prompt 复制到目标模型（无自定义 Prompt 则忽略）。"""
    async with _write_lock:
        data = dict(_load())
        if source in data:
            data[destination] = data[source]

            def _write() -> None:
                atomic_write_json(_PROMPT_FILE, data)

            await asyncio.to_thread(_write)
            _invalidate_cache()
