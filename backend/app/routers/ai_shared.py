"""AI 路由共享工具：.env 更新、可用模型解析、体积格式化等。

2026-11-16（task-9 / R2）起，单图 AI 分析已并入 worker 任务队列：
``routers/ai_analysis.py`` 的 ``analyze_inspiration`` 创建 ``batch_analyze`` 任务
（priority=10、force_retry=True），由独立 worker 执行并受 ``GPU_EXCLUSIVE_TASK_TYPES``
互斥约束。此前的 **API 进程内存分析队列与 ``_run_analysis`` 已删除**，不再保留旁路：
内存队列既不受 task_queue 的审计/重试/看门狗保护，也会与 worker 的重负载任务并发抢 GPU。

2026-12-15「参数调优重构」起新增「可用模型」口径（见 ``docs/features/参数调优重构.md``）：
已安装 Ollama 模型（排除文本嵌入模型）∪ ``model_configs.json`` 键 ∪
``prompt_configs.json`` 键 ∪ 当前激活模型；配置/Prompt 接口与单图试跑都只能操作
该集合内的模型，未知模型统一 404 中文提示。
"""

import asyncio
import logging
import re
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi import HTTPException

from app.config import settings
from app.services.model_config import get_all_model_configs
from app.services.model_prompt import get_all_model_prompts

logger = logging.getLogger(__name__)

# 查询 Ollama 已安装模型的超时（秒）：总览/校验都在交互路径上，5s 内必须给出结论
_OLLAMA_TAGS_TIMEOUT = 5.0


def normalize_model_name(name: str) -> str:
    """规范化模型名：无 tag 时补 ``:latest``，使 ``foo`` 与 ``foo:latest`` 等价。

    与 ``routers/ai_models.py`` 的同名工具同口径（Ollama 对无 tag 模型默认按
    ``:latest`` 处理）；此处重复一份是为了避免 ai_shared ↔ ai_models 循环导入。
    """
    if not name:
        return name
    return name if ":" in name else f"{name}:latest"


@dataclass(frozen=True)
class AvailableModels:
    """一次可用模型收集的结果（模型总览与模型校验共用）。

    Attributes:
        ollama_connected: Ollama ``/api/tags`` 是否可用。
        installed: 已安装的 Ollama 分析模型（已排除文本嵌入模型）。
        names: 最终可用模型名（已按「激活优先 + 名称升序」排序）。
    """

    ollama_connected: bool
    installed: list[str]
    names: list[str]


async def _fetch_installed_models() -> tuple[bool, list[str]]:
    """查询 Ollama ``/api/tags`` 的已安装模型列表。

    返回 ``(ollama_connected, installed_names)``；Ollama 不可用时返回
    ``(False, [])`` 且不抛异常（总览/配置接口在离线时仍要能展示已有配置）。
    网络错误按类型分类记录：超时/HTTP 错误记 warning，连接失败按离线降级记
    info，非预期异常记 exception（带堆栈）。
    """
    try:
        async with httpx.AsyncClient(timeout=_OLLAMA_TAGS_TIMEOUT) as client:
            resp = await client.get(f"{settings.ollama_base_url}/api/tags")
            resp.raise_for_status()
            payload = resp.json()
    except httpx.TimeoutException as exc:
        logger.warning(
            "查询 Ollama 已安装模型超时（%s）：%s",
            settings.ollama_base_url,
            exc,
        )
        return False, []
    except httpx.ConnectError as exc:
        logger.info(
            "Ollama 不可用（无法连接 %s），按离线模式处理：%s",
            settings.ollama_base_url,
            exc,
        )
        return False, []
    except httpx.HTTPStatusError as exc:
        logger.warning(
            "查询 Ollama 已安装模型失败（HTTP %s）：%s",
            exc.response.status_code,
            exc,
        )
        return False, []
    except Exception as exc:
        logger.exception("查询 Ollama 已安装模型出现非预期错误：%s", exc)
        return False, []

    raw_models = payload.get("models", []) if isinstance(payload, dict) else []
    names = [
        str(item["name"])
        for item in raw_models
        if isinstance(item, dict) and item.get("name")
    ]
    return True, names


async def collect_available_models() -> AvailableModels:
    """收集当前可用模型集合。

    可用模型 = 已安装 Ollama 模型（排除 ``settings.ollama_embedding_model``）
    ∪ ``model_configs.json`` 键 ∪ ``prompt_configs.json`` 键 ∪ 当前激活模型。
    Ollama 不可用时 ``ollama_connected=False``、``installed=[]``，但已有配置、
    已保存 Prompt 与激活模型仍保留在列表中（仍可编辑）。
    """
    connected, raw_installed = await _fetch_installed_models()
    embedding_norm = normalize_model_name(settings.ollama_embedding_model)
    installed = [
        name
        for name in raw_installed
        if normalize_model_name(name) != embedding_norm
    ]

    active = settings.ollama_vision_model
    configs = get_all_model_configs()
    prompts = get_all_model_prompts()

    available: set[str] = set(installed)
    available.update(configs.keys())
    available.update(prompts.keys())
    available.add(active)
    # 文本嵌入模型不可作为分析模型出现（除非它恰好被设为当前激活模型）
    available = {
        name
        for name in available
        if normalize_model_name(name) != embedding_norm or name == active
    }

    # 激活优先、其余按名称升序（激活模型在集合内必然存在，用精确名保证只排最前）
    names = sorted(available, key=lambda name: (0 if name == active else 1, name))
    return AvailableModels(
        ollama_connected=connected,
        installed=installed,
        names=names,
    )


async def resolve_model(model: str | None) -> str:
    """解析并校验目标模型名。

    Args:
        model: 目标模型名；空/None 时取当前激活模型。

    Returns:
        校验通过的目标模型名。

    Raises:
        HTTPException: 404，模型不在可用模型集合内（中文提示）。
    """
    active = settings.ollama_vision_model
    target = (model or "").strip()
    if not target:
        return active

    # 配置 / Prompt / 激活模型无需网络请求即可判定可用（常见路径零额外 I/O）
    known = set(get_all_model_configs()) | set(get_all_model_prompts()) | {active}
    if target in known:
        return target

    available = await collect_available_models()
    if target in available.names:
        return target
    raise HTTPException(
        status_code=404,
        detail=f"模型 '{target}' 不存在或不可用，请从可用模型中选择",
    )


async def _update_env_file(updates: dict[str, str]) -> None:
    """将键值对更新写入 .env 文件（保留其他配置不变）。"""
    env_path = Path(__file__).parent.parent.parent / ".env"

    def _write() -> None:
        if env_path.exists():
            content = env_path.read_text(encoding="utf-8")
        else:
            content = ""

        for key, value in updates.items():
            if re.search(rf"^{key}=.*$", content, re.MULTILINE):
                content = re.sub(rf"^{key}=.*$", f"{key}={value}", content, flags=re.MULTILINE)
            else:
                if content and not content.endswith("\n"):
                    content += "\n"
                content += f"{key}={value}\n"

        env_path.write_text(content, encoding="utf-8")

    await asyncio.to_thread(_write)
    logger.info(f"已更新 .env: {list(updates.keys())}")


def _format_size(size_bytes: int) -> str:
    """将字节数转换为可读格式。"""
    if size_bytes == 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    size = float(size_bytes)
    while size >= 1024 and i < len(units) - 1:
        size /= 1024
        i += 1
    return f"{size:.1f} {units[i]}"
