"""服饰单品提取的本地生成式重绘（路线 B：ComfyUI Qwen-Image 2.1 i2i）。

实验结论见 ``docs/features/服饰鞋履单品提取实验-2026-12-17.md``：
本地 Qwen-Image 2.1 参考图改款在「单件单品 → 白底平铺商品图」上 30/30 成功，
稳态约 30 秒/件。本模块只负责纯函数部分（prompt / 工作流参数 / 文件名 /
错误文案），真正的队列轮询与落盘在 ``task_runners/garment_extract.py``。
"""

from __future__ import annotations

from typing import Any

from app.services.comfyui import workflow as wf
from app.services.comfyui.client import ComfyUIError
from app.services.comfyui.models import MODEL_SPECS

"""模型档位 key（与出图工作台共用同一份 MODEL_SPECS）。"""
GARMENT_MODEL_KEY = "qwen_2_1_i2i"
"""提取路线标识（写入任务与单品的 extraction_method）。"""
METHOD_REDRAW = "redraw"
"""默认随机种子基数；第 idx 个单品使用 seed_base + idx - 1。"""
DEFAULT_SEED_BASE = 12345

"""负向词：抑制人物/杂物/多个单品，与实验脚本保持一致并略作加强。"""
GARMENT_NEGATIVE_PROMPT = (
    "人物，模特，人台，衣架，水印，文字，标签，多余配饰，背景杂物，多个单品，半身人体，手，脚，多个物品"
)

_PROMPT_TEMPLATE = (
    "从图1中单独提取人物所穿的「{name}」（颜色：{color}；特征：{features}）。"
    "只保留这一件单品，其余人物身体、其他衣物、配饰与背景全部移除；"
    "若目标是上衣、下装或鞋包等单件，只生成该单件，不要生成连衣裙或整套服装。"
    "把该单品以纯白色背景、正面平铺（flat lay）的商品摄影方式完整展示，"
    "构图居中、完整不裁切、无遮挡；严格保持原图的颜色、图案、材质与光泽"
    "（亮片、漆皮、透明材质、厚底、鞋跟等细节）以及版型不变，"
    "不要添加原图没有的装饰或文字，不要出现人物、模特、人台、衣架或水印。"
)


def build_garment_prompt(
    name: str,
    color: str | None = None,
    features: list[str] | None = None,
    category: str | None = None,
) -> str:
    """为单个目标单品构造白底平铺商品图 prompt。

    Args:
        name: 单品名（如「黑色百褶短裙」）。
        color: 主色。
        features: 补充特征（款式/材质/细节）。
        category: 规范类目（upper/dress/...），仅用于为空时补语义提示。

    Returns:
        中文 prompt 字符串。
    """
    feature_text = "、".join(str(f).strip() for f in (features or []) if str(f).strip()) or "无"
    return _PROMPT_TEMPLATE.format(
        name=name.strip(),
        color=(color or "").strip() or "见原图",
        features=feature_text,
    )


def seed_for_item(seed_base: int, idx: int) -> int:
    """第 idx 个单品（从 1 开始）的 seed：确定可复现。"""
    return int(seed_base) + max(1, int(idx)) - 1


def candidate_filename(idx: int, seed: int) -> str:
    """候选图文件名：序号 + seed（与出图批次同一命名思路，便于复现）。"""
    return f"{int(idx):02d}_seed-{int(seed)}.png"


def get_garment_model_spec() -> dict[str, Any]:
    """取本路线模型档位；缺失时抛出可读错误（不静默退回其他模型）。"""
    spec = MODEL_SPECS.get(GARMENT_MODEL_KEY)
    if not spec:
        raise ValueError(f"未知出图档位: {GARMENT_MODEL_KEY}")
    return spec


def build_garment_workflow(
    template: dict[str, Any],
    *,
    reference_name: str,
    prompt: str,
    seed: int,
    prefix: str,
    negative: str | None = None,
) -> dict[str, Any]:
    """按 qwen_edit 模板构造单个单品的参考图编辑工作流。

    参数与出图工作台 ``qwen_2_1_i2i`` 档位默认值保持一致
    （resolution 1024 / steps 25 / cfg 1.0 / euler + simple）。
    """
    spec = get_garment_model_spec()
    defaults = spec.get("defaults") or {}
    return wf.build_edit_workflow(
        template,
        reference_names=[reference_name],
        PROMPT=prompt,
        NEGATIVE=negative if negative is not None else GARMENT_NEGATIVE_PROMPT,
        SEED=int(seed),
        STEPS=int(defaults.get("steps") or 25),
        CFG=float(defaults.get("cfg") or 1.0),
        SAMPLER=str(defaults.get("sampler") or "euler"),
        SCHEDULER=str(defaults.get("scheduler") or "simple"),
        RESOLUTION=int(defaults.get("width") or 1024),
        PREFIX=prefix,
    )


def friendly_comfy_error(exc: ComfyUIError) -> str:
    """把 ComfyUI 异常翻译成用户能照做的中文提示（与出图工作台同口径）。"""
    kind = getattr(exc, "kind", "")
    if kind == "cancelled":
        return "已取消"
    if kind == "not_running":
        return "ComfyUI 未启动：请先启动 ComfyUI（运行 run_nvidia_gpu.bat）后重试"
    if kind == "oom":
        return "显存不足：请关闭浏览器标签/其它占显存的程序，或先执行 ollama stop <模型>"
    if kind == "vram_timeout":
        return str(exc)
    if kind == "timeout":
        return f"生成超时：{exc}（可稍后重试）"
    if kind == "http_timeout":
        return f"ComfyUI 响应超时：{exc}"
    if kind == "invalid":
        return f"工作流与当前 ComfyUI/模型不匹配：{exc}"
    return f"生成失败：{exc}"
