"""AI 子路由：分析配置、按模型 Prompt 与版本、模型配置总览、人物简介 Prompt。

2026-12-15「参数调优重构」第一批（``docs/features/参数调优重构.md`` §5）：
- 删除旧 ``GET/PUT /api/ai/settings``、``GET/PUT /api/ai/sampling-params`` 与
  置信度阈值（``AI_LOW_CONFIDENCE_THRESHOLD`` 全仓无消费者，已移除）；
- 新增 ``GET/PUT /api/ai/config``：全局默认（只读）+ 模型覆盖，单请求原子保存；
- 模型配置接口支持任意可用模型（缺省当前激活模型），新增按模型清除；
- Prompt 接口全部按模型读写，新增 ``DELETE /api/ai/prompt`` 回退默认 Prompt；
- 人物简介 Prompt 接口保持不变（前端迁移到人物管理页仅改调用位置）。
"""

import asyncio
import json
import logging
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query

from app.config import settings
from app.services.model_prompt import atomic_write_json
from app.routers.ai_shared import (
    collect_available_models,
    normalize_model_name,
    resolve_model as _resolve_model,
)
from app.schemas.ai_settings import (
    AIConfigResponse,
    AIConfigUpdate,
    AIConfigUpdateResponse,
    ModelConfigCopyRequest,
    ModelConfigCopyResponse,
    ModelConfigDeleteResponse,
    ModelConfigOverviewResponse,
    PromptInfoResponse,
    PromptResetResponse,
    PromptRollbackRequest,
    PromptRollbackResponse,
    PromptSaveVersionResponse,
    PromptUpdateRequest,
    PromptUpdateResponse,
    PromptVersionsResponse,
)
from app.services.model_prompt import prompt_version as _prompt_version
from app.services.model_config import (
    CONFIG_FIELDS,
    copy_model_config,
    get_all_model_configs,
    get_default_config,
    get_model_config,
    reset_model_config,
    update_model_config,
)
from app.services.model_prompt import (
    copy_model_prompt,
    get_all_model_prompts,
    get_model_prompt,
    is_model_prompt_custom,
    reset_model_prompt,
    set_model_prompt,
)
from app.services.person_bio_prompt import (
    DEFAULT_PERSON_BIO_PROMPT,
    get_person_bio_prompt,
    reset_person_bio_prompt,
    set_person_bio_prompt,
)
from app.utils.time import format_utc, utcnow

logger = logging.getLogger(__name__)
router = APIRouter()

# 可选 query 参数 model：缺省取当前激活模型（Annotated 写法让直接调用 handler 时也能省参）
ModelQuery = Annotated[str | None, Query(description="目标模型；缺省为当前激活模型")]


# ============ Prompt 版本管理 ============

# prompt 版本历史文件路径
_prompt_versions_file = Path(__file__).parent.parent.parent / "prompt_versions.json"
# 版本历史的读-改-写串行锁（与分析侧共享同一文件；写盘本身走原子替换）
_prompt_versions_lock = asyncio.Lock()


def _load_prompt_versions(model_name: str) -> list[dict]:
    """加载指定模型的 prompt 版本历史。

    兼容旧版顶层直接是列表的平铺格式（老用户的历史不能凭空消失）；服务层
    ``model_prompt.get_prompt_versions`` 出于「不跨模型套用版本」的严格口径
    忽略平铺格式，AI 设置页这里保留兼容读取，两者分工不同。
    """
    if not _prompt_versions_file.exists():
        return []
    try:
        data = json.loads(_prompt_versions_file.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            versions = data.get(model_name, [])
            return versions if isinstance(versions, list) else []
        return data if isinstance(data, list) else []  # 兼容旧的平铺格式
    except Exception as exc:
        logger.debug("_load_prompt_versions: 忽略异常（预期降级）：%s", exc)
        return []


def _save_prompt_versions(model_name: str, versions: list[dict]) -> None:
    """保存指定模型的 prompt 版本历史（保留最近 50 条）。"""
    data = {}
    if _prompt_versions_file.exists():
        try:
            data = json.loads(_prompt_versions_file.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except Exception as exc:
            logger.debug("_save_prompt_versions: 忽略异常（预期降级）：%s", exc)
            data = {}
    data[model_name] = versions[-50:]
    atomic_write_json(_prompt_versions_file, data)


# ============ 配置读取辅助 ============


def _ordered_overrides(raw: dict[str, Any]) -> dict[str, Any]:
    """按规范字段顺序整理模型的覆盖项（未知键追加在后，输出稳定）。"""
    ordered = {field: raw[field] for field in CONFIG_FIELDS if field in raw}
    ordered.update({key: value for key, value in raw.items() if key not in ordered})
    return ordered


def _model_overrides(model_name: str) -> dict[str, Any]:
    """返回模型在 ``model_configs.json`` 中的原始覆盖项（无覆盖为空字典）。"""
    raw = get_all_model_configs().get(model_name) or {}
    return _ordered_overrides(raw)


# ============ 分析配置（全局默认 + 模型覆盖） ============


@router.get("/config", response_model=AIConfigResponse)
async def get_ai_config(model: ModelQuery = None) -> dict[str, Any]:
    """获取指定模型的生效参数、全局默认值与模型覆盖项。

    ``defaults`` 来自 ``.env`` / 代码默认（只读）；``values`` = 默认 + 覆盖；
    ``overrides`` 仅返回该模型在 ``model_configs.json`` 中的覆盖键。
    """
    target = await _resolve_model(model)
    return {
        "active_model": settings.ollama_vision_model,
        "model": target,
        "ollama_base_url": settings.ollama_base_url,
        "defaults": get_default_config(),
        "values": get_model_config(target),
        "overrides": _model_overrides(target),
    }


@router.put("/config", response_model=AIConfigUpdateResponse)
async def update_ai_config(payload: AIConfigUpdate) -> dict[str, Any]:
    """保存指定模型的参数（一次写入 ``model_configs.json``，写锁串行化）。

    与全局默认相等的字段不写入覆盖（已有覆盖也会被清理）；模型无任何覆盖键时
    从 ``model_configs.json`` 删除该模型条目。``model`` 缺省为当前激活模型；
    未知模型 404；未提供任何参数 400。
    """
    target = await _resolve_model(payload.model)
    updates = payload.provided_updates()
    if not updates:
        raise HTTPException(status_code=400, detail="请至少提供一个参数")

    await update_model_config(target, updates)
    overrides = _model_overrides(target)
    message = (
        f"模型 '{target}' 的参数已保存"
        if overrides
        else f"模型 '{target}' 的参数已保存（当前无覆盖项，使用全局默认值）"
    )
    return {
        "message": message,
        "model": target,
        "values": get_model_config(target),
        "overrides": overrides,
        "defaults": get_default_config(),
    }


# ============ 按模型 Prompt ============


@router.get("/prompt", response_model=PromptInfoResponse)
async def get_prompt(model: ModelQuery = None) -> dict[str, Any]:
    """获取指定模型生效的分析 Prompt、是否自定义与内容版本哈希。"""
    target = await _resolve_model(model)
    prompt = get_model_prompt(target)
    default_prompt = settings.ai_analysis_prompt
    return {
        "prompt": prompt,
        "length": len(prompt),
        "model": target,
        "is_custom": is_model_prompt_custom(target),
        "prompt_version": _prompt_version(prompt),
        "default_prompt_version": _prompt_version(default_prompt),
    }


@router.put("/prompt", response_model=PromptUpdateResponse)
async def update_prompt(
    payload: PromptUpdateRequest,
    model: ModelQuery = None,
) -> dict[str, Any]:
    """更新指定模型的 AI 分析 Prompt（按模型持久化到 prompt_configs.json）。"""
    target = await _resolve_model(model)
    prompt = payload.prompt
    if not prompt or not prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt 不能为空")
    await set_model_prompt(target, prompt)
    return {
        "message": f"Prompt 已更新（模型 {target}，{len(prompt)} 字符）",
        "model": target,
        "is_custom": is_model_prompt_custom(target),
        "prompt_version": _prompt_version(prompt),
    }


@router.delete("/prompt", response_model=PromptResetResponse)
async def reset_prompt(model: ModelQuery = None) -> dict[str, Any]:
    """删除指定模型的自定义 Prompt，回退全局默认 Prompt（幂等）。"""
    target = await _resolve_model(model)
    await reset_model_prompt(target)
    prompt = get_model_prompt(target)
    return {
        "message": f"已清除模型 '{target}' 的自定义 Prompt，恢复默认 Prompt",
        "model": target,
        "prompt": prompt,
        "is_custom": False,
        "prompt_version": _prompt_version(prompt),
    }


# ============ Prompt 版本历史 ============


@router.get("/prompt/versions", response_model=PromptVersionsResponse)
async def prompt_versions(model: ModelQuery = None) -> dict[str, Any]:
    """获取指定模型的 prompt 版本历史列表（最新在前）。"""
    target = await _resolve_model(model)
    versions = _load_prompt_versions(target)
    current = get_model_prompt(target)
    return {
        "versions": versions[::-1],  # 最新的在前
        "current": current[:100] + "...",
        "model": target,
        "current_prompt_version": _prompt_version(current),
    }


@router.post("/prompt/rollback", response_model=PromptRollbackResponse)
async def rollback_prompt(payload: PromptRollbackRequest) -> dict[str, Any]:
    """回滚指定模型的 prompt 到指定版本。

    请求体 ``{"index": 0, "model": "..."}``：``index`` 0 = 最新版本（从 0 开始
    的新→旧序号）；``model`` 缺省为当前激活模型。
    """
    target = await _resolve_model(payload.model)
    versions = _load_prompt_versions(target)
    idx = payload.index
    real_idx = len(versions) - 1 - idx
    if real_idx < 0 or real_idx >= len(versions):
        raise HTTPException(status_code=400, detail="无效的版本索引")
    version = versions[real_idx]
    if not isinstance(version, dict) or not isinstance(version.get("prompt"), str):
        raise HTTPException(status_code=400, detail="版本记录损坏，无法回滚")
    prompt_text = version["prompt"]
    await set_model_prompt(target, prompt_text)
    return {
        # versions 是旧→新存储，index 是新→旧序号；UI 展示的版本号也是旧→新编号
        "message": f"已回滚到版本 #{len(versions) - idx}",
        "prompt": prompt_text,
        "model": target,
        "current_prompt_version": _prompt_version(get_model_prompt(target)),
    }


@router.post("/prompt/save-version", response_model=PromptSaveVersionResponse)
async def save_prompt_version(model: ModelQuery = None) -> dict[str, Any]:
    """将指定模型当前生效的 prompt 保存为一个版本（用于回滚和对比）。"""
    target = await _resolve_model(model)
    async with _prompt_versions_lock:
        versions = _load_prompt_versions(target)
        prompt_text = get_model_prompt(target)
        versions.append(
            {
                "prompt": prompt_text,
                "saved_at": format_utc(utcnow()),
                "length": len(prompt_text),
            }
        )
        _save_prompt_versions(target, versions)
    return {
        "message": f"已保存版本 #{len(versions)}",
        "total_versions": len(versions),
        "model": target,
    }


# ============ 模型配置（总览 / 清除 / 复制） ============


@router.delete("/model-config", response_model=ModelConfigDeleteResponse)
async def reset_model_config_endpoint(model: ModelQuery = None) -> dict[str, Any]:
    """清除指定模型的参数覆盖（不影响 Prompt），回退全局默认值；无覆盖时幂等。

    用于「该模型参数改乱后想恢复默认」的场景；与「恢复默认」保存后自动清理
    覆盖不同，本接口直接删除该模型在 ``model_configs.json`` 中的条目。
    """
    target = await _resolve_model(model)
    values = await reset_model_config(target)
    return {
        "message": f"已清除模型 '{target}' 的参数覆盖，恢复全局默认值",
        "model": target,
        "values": values,
        "overrides": _model_overrides(target),
    }


@router.get("/model-config/overview", response_model=ModelConfigOverviewResponse)
async def model_config_overview() -> dict[str, Any]:
    """返回全部可用模型的参数/Prompt 定制总览（激活优先 + 名称排序）。

    ``overrides`` 为该模型在 ``model_configs.json`` 中的原始覆盖键值对象；
    ``has_config`` = 覆盖非空；``config_fields`` 按规范字段顺序列出覆盖键。
    Ollama 不可用时不抛错：``ollama_connected=false``、全部 ``installed=false``，
    已有配置 / Prompt / 激活模型仍会列出。
    """
    available = await collect_available_models()
    configs = get_all_model_configs()
    prompts = get_all_model_prompts()
    active = settings.ollama_vision_model
    installed_norms = {normalize_model_name(name) for name in available.installed}

    models: list[dict[str, Any]] = []
    for name in available.names:
        overrides = _ordered_overrides(configs.get(name) or {})
        raw_prompt = prompts.get(name) or ""
        models.append(
            {
                "name": name,
                "is_active": name == active,
                "installed": normalize_model_name(name) in installed_norms,
                "has_config": bool(overrides),
                "config_fields": list(overrides.keys()),
                "overrides": overrides,
                "has_prompt": bool(raw_prompt),
                "prompt_length": len(raw_prompt) if raw_prompt else 0,
            }
        )
    return {
        "ollama_connected": available.ollama_connected,
        "defaults": get_default_config(),
        "models": models,
    }


@router.post("/model-config/copy", response_model=ModelConfigCopyResponse)
async def copy_model_config_endpoint(payload: ModelConfigCopyRequest) -> dict[str, Any]:
    """把某模型的参数覆盖与 Prompt 复制到另一模型。

    请求体 ``{"source": ..., "destination": ...}``：两者必须为可用模型且不同；
    源必须至少有一项参数或 Prompt 覆盖，否则 400；复制为整份覆盖目标现有值
    （源没有 Prompt 覆盖时不动目标 Prompt）。
    """
    source = payload.source.strip()
    destination = payload.destination.strip()
    if not source or not destination:
        raise HTTPException(status_code=400, detail="请提供 source 与 destination")
    if source == destination:
        raise HTTPException(status_code=400, detail="源模型与目标模型不能相同")

    source = await _resolve_model(source)
    destination = await _resolve_model(destination)

    configs = get_all_model_configs()
    prompts = get_all_model_prompts()
    has_config = bool(configs.get(source))
    has_prompt = bool(prompts.get(source))
    if not has_config and not has_prompt:
        raise HTTPException(
            status_code=400,
            detail=f"源模型 '{source}' 没有可复制的参数或 Prompt 覆盖",
        )

    if has_config:
        await copy_model_config(source, destination)
    if has_prompt:
        await copy_model_prompt(source, destination)

    copied_parts = []
    if has_config:
        copied_parts.append("参数覆盖")
    if has_prompt:
        copied_parts.append("Prompt")
    return {
        "message": f"已将 '{source}' 的{'与'.join(copied_parts)}复制到 '{destination}'",
        "source": source,
        "destination": destination,
        "copied_config": has_config,
        "copied_prompt": has_prompt,
    }


# ============ 人物简介生成 Prompt ============
#
# 单一全局模板（不按模型隔离），通过 {kind}/{name}/{platform}/{ip_location}/
# {top_tags}/{category_summary} 占位符注入人物信息；前端「人物管理 → 详情
# → AI 生成简介」按钮使用。模板错误（未知占位符）会在生成时返回 502。


@router.get("/person-bio-prompt")
async def get_person_bio_prompt_endpoint() -> dict:
    """获取人物简介生成 Prompt 与默认值（供设置页编辑与「恢复默认」）。"""
    return {
        "prompt": get_person_bio_prompt(),
        "default": DEFAULT_PERSON_BIO_PROMPT,
        "length": len(get_person_bio_prompt()),
        "is_default": get_person_bio_prompt() == DEFAULT_PERSON_BIO_PROMPT,
    }


@router.put("/person-bio-prompt")
async def update_person_bio_prompt_endpoint(body: dict) -> dict[str, str | int]:
    """更新人物简介生成 Prompt（持久化到 person_bio_prompt.json）。"""
    prompt = body.get("prompt", "")
    if not isinstance(prompt, str) or not prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt 不能为空")
    try:
        await set_person_bio_prompt(prompt)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    return {
        "message": f"人物简介 Prompt 已更新（{len(prompt)} 字符）",
        "length": len(prompt),
    }


@router.delete("/person-bio-prompt")
async def reset_person_bio_prompt_endpoint() -> dict[str, str | int]:
    """删除自定义 Prompt，回退到默认模板。"""
    reset_person_bio_prompt()
    return {
        "message": "已恢复默认人物简介 Prompt",
        "prompt": DEFAULT_PERSON_BIO_PROMPT,
        "length": len(DEFAULT_PERSON_BIO_PROMPT),
    }
