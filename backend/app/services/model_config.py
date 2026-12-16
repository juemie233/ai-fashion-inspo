"""模型级配置管理：为每个模型保存独立的采样参数与超时，实现配置隔离。

配置存储于 ``backend/model_configs.json``，键为模型名（如 ``qwen3-vl:8b-thinking``）。
未显式配置的模型回退到 ``.env`` / ``config.py`` 中的全局默认值。

设计目的：思考型模型（如 qwen3-vl:8b-thinking）推理慢、token 消耗大，
需要更大的超时与 num_predict；普通模型（如 qwen3-vl:8b-instruct）则用更紧凑的值。

2026-12-15「参数调优重构」起：与全局默认相等的字段不再写入覆盖（保存即清理），
模型没有任何覆盖键时从 ``model_configs.json`` 删除该模型条目，避免残留
「看起来有覆盖、实际等于默认」的脏数据。
"""

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)

_CONFIG_FILE = Path(__file__).resolve().parent.parent.parent / "model_configs.json"

# 参数覆盖的规范字段顺序（接口返回、总览 config_fields 均按此顺序展示）
CONFIG_FIELDS: tuple[str, ...] = (
    "timeout",
    "temperature",
    "top_p",
    "top_k",
    "num_predict",
    "num_ctx",
    "think",
)

# 串行化读-改-写，避免并发更新互相覆盖
_write_lock = asyncio.Lock()

# 读缓存（按文件 mtime 失效重载）：get_model_config 位于 AI 分析高频路径，
# 每次读盘解析 JSON 会放大 I/O；文件被写入后 mtime 变化自动失效
_cache: dict = {"mtime": None, "data": None}


def _defaults() -> dict[str, Any]:
    """全局默认配置（来自 .env / config.py）。"""
    return {
        "timeout": settings.ai_analysis_timeout,
        "temperature": settings.ai_temperature,
        "top_p": settings.ai_top_p,
        "top_k": settings.ai_top_k,
        "num_predict": settings.ai_num_predict,
        # 上下文窗口：必须显式传给 Ollama，默认 4096 会截断视觉模型输出
        "num_ctx": settings.ai_num_ctx,
        "think": False,
    }


def get_default_config() -> dict[str, Any]:
    """返回全局默认配置（仅来自 .env / config.py，只读）。

    与 ``_defaults()`` 同源；对外接口（``GET /api/ai/config`` 等）用本函数，
    避免 router 直接依赖私有函数。
    """
    return _defaults()


def _load() -> dict[str, dict[str, Any]]:
    """读取配置文件（按 mtime 缓存）；文件不存在或损坏时返回空字典。"""
    if not _CONFIG_FILE.exists():
        _cache["mtime"] = None
        _cache["data"] = None
        return {}
    try:
        mtime = _CONFIG_FILE.stat().st_mtime
    except OSError as exc:
        logger.debug("_load: 忽略异常（预期降级）：%s", exc)
        return _cache["data"] or {}
    if _cache["mtime"] == mtime and _cache["data"] is not None:
        return _cache["data"]
    try:
        raw = json.loads(_CONFIG_FILE.read_text(encoding="utf-8"))
        data = raw if isinstance(raw, dict) else {}
    except Exception as exc:
        logger.debug("_load: 忽略异常（预期降级）：%s", exc)
        data = {}
    # 只保留「模型名 → 覆盖字典」的合法条目，坏条目不参与后续合并（避免 update 抛异常）
    data = {
        str(name): dict(cfg)
        for name, cfg in data.items()
        if isinstance(name, str) and isinstance(cfg, dict)
    }
    _cache["mtime"] = mtime
    _cache["data"] = data
    return data


def _invalidate_cache() -> None:
    """清空读缓存：任何写入后调用，保证下一次读取拿到磁盘上的最新内容。"""
    _cache["mtime"] = None
    _cache["data"] = None


def _prune_defaults(model_cfg: dict[str, Any]) -> dict[str, Any]:
    """剔除与全局默认相等的覆盖键，只保留真正偏离默认的覆盖。"""
    defaults = _defaults()
    return {
        key: value
        for key, value in model_cfg.items()
        if key not in defaults or value != defaults[key]
    }


def get_model_config(model_name: str) -> dict[str, Any]:
    """返回指定模型的完整配置（全局默认值 + 文件覆盖）。"""
    cfg = _defaults()
    cfg.update(_load().get(model_name, {}))
    return cfg


async def update_model_config(
    model_name: str, updates: dict[str, Any]
) -> dict[str, Any]:
    """更新指定模型的配置并持久化，返回更新后的完整配置。

    自动剔除与全局默认相等的字段：显式写入默认值等于撤销该键覆盖（前端
    「恢复默认」保存即清理）；合并后若模型没有任何覆盖键，则从配置文件中
    删除该模型条目。

    参数:
        model_name: 模型名（作为配置键）
        updates: 要更新的字段（值为 None 的字段会被忽略）

    返回:
        更新后的完整配置字典
    """
    async with _write_lock:
        data = {name: dict(cfg) for name, cfg in _load().items()}
        model_cfg = data.get(model_name, {})
        model_cfg.update({k: v for k, v in updates.items() if v is not None})
        pruned = _prune_defaults(model_cfg)
        if pruned:
            data[model_name] = pruned
        else:
            data.pop(model_name, None)

        def _write() -> None:
            _CONFIG_FILE.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )

        await asyncio.to_thread(_write)
        _invalidate_cache()
    return get_model_config(model_name)


async def reset_model_config(model_name: str) -> dict[str, Any]:
    """删除指定模型的全部自定义配置（回退到全局默认值），返回默认配置。

    参数:
        model_name: 模型名（配置键）

    返回:
        全局默认配置字典
    """
    async with _write_lock:
        data = {name: dict(cfg) for name, cfg in _load().items()}
        if model_name in data:
            del data[model_name]

            def _write() -> None:
                _CONFIG_FILE.write_text(
                    json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
                )

            await asyncio.to_thread(_write)
            _invalidate_cache()
    return get_model_config(model_name)


def get_all_model_configs() -> dict[str, dict[str, Any]]:
    """返回所有有自定义覆盖的模型参数（仅覆盖项，不含全局默认值）。"""
    return _load()


async def copy_model_config(source: str, destination: str) -> None:
    """将源模型的参数覆盖复制到目标模型（无覆盖则忽略）。"""
    async with _write_lock:
        data = {name: dict(cfg) for name, cfg in _load().items()}
        if source in data:
            data[destination] = dict(data[source])

            def _write() -> None:
                _CONFIG_FILE.write_text(
                    json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
                )

            await asyncio.to_thread(_write)
            _invalidate_cache()
