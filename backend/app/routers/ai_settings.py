"""AI 子路由：分析配置、提示词库与模型绑定、模型配置总览、人物简介 Prompt。

2026-12-15「参数调优重构」第一批（``docs/features/参数调优重构.md`` §5）：
- 删除旧 ``GET/PUT /api/ai/settings``、``GET/PUT /api/ai/sampling-params`` 与
  置信度阈值（``AI_LOW_CONFIDENCE_THRESHOLD`` 全仓无消费者，已移除）；
- 新增 ``GET/PUT /api/ai/config``：全局默认（只读）+ 模型覆盖，单请求原子保存；
- 模型配置接口支持任意可用模型（缺省当前激活模型），新增按模型清除；
- 人物简介 Prompt 接口保持不变（前端迁移到人物管理页仅改调用位置）。

2026-12-21 提示词库（``docs/features/参数调优重构.md`` §11）：
- 新增全局命名提示词 CRUD 与复制：``/api/ai/prompts``、``/api/ai/prompts/{id}``；
- 模型当前 Prompt 改为绑定模板：``GET/PUT/DELETE /api/ai/prompt``，移除旧版本历史/
  保存版本/回滚接口；提示词库文件 ``prompt_library.json`` 保留隐藏内容快照供旧日志还原。
"""

import logging
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query

from app.config import settings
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
    PromptBindRequest,
    PromptBindResponse,
    PromptCreateRequest,
    PromptDeleteResponse,
    PromptDuplicateRequest,
    PromptInfoResponse,
    PromptItem,
    PromptListResponse,
    PromptUpdateRequest,
)
from app.services.model_config import (
    CONFIG_FIELDS,
    copy_model_config,
    get_all_model_configs,
    get_default_config,
    get_model_config,
    reset_model_config,
    update_model_config,
)
from app.services import model_prompt as prompt_lib
from app.services.model_prompt import (
    copy_model_prompt,
    get_all_model_prompts,
    PromptLibraryCorruptError,
    PromptLibraryError,
    PromptNameConflictError,
    PromptNotFoundError,
    PromptInUseError,
)
from app.services.person_bio_prompt import (
    DEFAULT_PERSON_BIO_PROMPT,
    get_person_bio_prompt,
    reset_person_bio_prompt,
    set_person_bio_prompt,
)

logger = logging.getLogger(__name__)
router = APIRouter()

# 可选 query 参数 model：缺省取当前激活模型（Annotated 写法让直接调用 handler 时也能省参）
ModelQuery = Annotated[str | None, Query(description="目标模型；缺省为当前激活模型")]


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


def _prompt_http_error(exc: PromptLibraryError) -> HTTPException:
    """把提示词库异常映射为中文 HTTP 错误。"""
    if isinstance(exc, PromptNotFoundError):
        status_code = 404
    elif isinstance(exc, (PromptInUseError, PromptNameConflictError, PromptLibraryCorruptError)):
        status_code = 409
    else:
        status_code = 400
    return HTTPException(status_code=status_code, detail=str(exc))


def _prompt_info(model: str) -> dict[str, Any]:
    """组装模型当前生效提示词 + 绑定信息（GET / PUT / DELETE /prompt 共用）。"""
    binding = prompt_lib.get_model_prompt_binding(model)
    prompt = binding["content"] if binding else settings.ai_analysis_prompt
    return {
        "prompt": prompt,
        "default_prompt": settings.ai_analysis_prompt,
        "length": len(prompt),
        "model": model,
        "is_custom": binding is not None,
        "prompt_version": prompt_lib.prompt_version(prompt),
        "default_prompt_version": prompt_lib.prompt_version(settings.ai_analysis_prompt),
        "prompt_id": binding["id"] if binding else None,
        "prompt_name": binding["name"] if binding else "系统默认提示词",
    }


# ---------- 提示词库 CRUD ----------


@router.get("/prompts", response_model=PromptListResponse)
async def list_prompts_endpoint() -> dict[str, Any]:
    """列出全部命名提示词模板（按 id 升序）及当前被哪些模型使用。"""
    if prompt_lib.is_prompt_library_corrupt():
        raise HTTPException(
            status_code=409,
            detail=(
                "提示词库文件 backend/prompt_library.json 无法解析，已拒绝写入以保护原文件；"
                "请先备份并检查/修复该文件后再试"
            ),
        )
    items = prompt_lib.list_prompts()
    return {"items": items, "total": len(items)}


@router.post("/prompts", response_model=PromptItem)
async def create_prompt_endpoint(payload: PromptCreateRequest) -> dict[str, Any]:
    """新建命名提示词模板（自动记录首份隐藏内容快照）。"""
    try:
        return await prompt_lib.create_prompt(payload.name, payload.note, payload.content)
    except PromptLibraryError as exc:
        raise _prompt_http_error(exc) from None


@router.get("/prompts/{prompt_id}", response_model=PromptItem)
async def get_prompt_endpoint(prompt_id: int) -> dict[str, Any]:
    """读取指定命名提示词模板详情。"""
    if prompt_lib.is_prompt_library_corrupt():
        raise HTTPException(
            status_code=409,
            detail="提示词库文件损坏，请先备份并检查/修复 backend/prompt_library.json",
        )
    record = prompt_lib.get_prompt(prompt_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"提示词 #{prompt_id} 不存在")
    return record


@router.put("/prompts/{prompt_id}", response_model=PromptItem)
async def update_prompt_endpoint(
    prompt_id: int,
    payload: PromptUpdateRequest,
) -> dict[str, Any]:
    """修改命名提示词的名称/备注/正文；正文变化自动追加隐藏内容快照。"""
    try:
        return await prompt_lib.update_prompt(
            prompt_id,
            name=payload.name,
            note=payload.note,
            content=payload.content,
        )
    except PromptLibraryError as exc:
        raise _prompt_http_error(exc) from None


@router.delete("/prompts/{prompt_id}", response_model=PromptDeleteResponse)
async def delete_prompt_endpoint(prompt_id: int) -> dict[str, Any]:
    """删除未被任何模型绑定的提示词模板；历史快照保留。"""
    try:
        await prompt_lib.delete_prompt(prompt_id)
    except PromptLibraryError as exc:
        raise _prompt_http_error(exc) from None
    return {"message": f"提示词 #{prompt_id} 已删除", "prompt_id": prompt_id}


@router.post("/prompts/{prompt_id}/copy", response_model=PromptItem)
async def duplicate_prompt_endpoint(
    prompt_id: int,
    payload: PromptDuplicateRequest,
) -> dict[str, Any]:
    """复制指定命名提示词为新模板。"""
    try:
        return await prompt_lib.duplicate_prompt(prompt_id, payload.name)
    except PromptLibraryError as exc:
        raise _prompt_http_error(exc) from None


# ---------- 模型当前提示词绑定 ----------


@router.get("/prompt", response_model=PromptInfoResponse)
async def get_prompt(model: ModelQuery = None) -> dict[str, Any]:
    """获取指定模型当前生效提示词（绑定模板或系统默认）与绑定信息。"""
    target = await _resolve_model(model)
    return _prompt_info(target)


@router.put("/prompt", response_model=PromptBindResponse)
async def update_prompt(
    payload: PromptBindRequest,
    model: ModelQuery = None,
) -> dict[str, Any]:
    """设置指定模型的当前提示词模板；prompt_id=null 回退系统默认。"""
    target = await _resolve_model(model)
    try:
        await prompt_lib.bind_model_prompt(target, payload.prompt_id)
    except PromptLibraryError as exc:
        raise _prompt_http_error(exc) from None
    info = _prompt_info(target)
    if payload.prompt_id is None:
        message = f"已恢复模型 '{target}' 使用系统默认提示词"
    else:
        message = f"已设置模型 '{target}' 当前提示词为「{info['prompt_name']}」"
    return {**info, "message": message}


@router.delete("/prompt", response_model=PromptBindResponse)
async def reset_prompt(model: ModelQuery = None) -> dict[str, Any]:
    """解除模型当前提示词绑定，回退只读系统默认 Prompt（幂等）。"""
    target = await _resolve_model(model)
    await prompt_lib.bind_model_prompt(target, None)
    info = _prompt_info(target)
    return {
        **info,
        "message": f"已恢复模型 '{target}' 使用系统默认提示词",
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
