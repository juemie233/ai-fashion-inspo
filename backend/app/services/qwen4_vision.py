"""Qwen4 视觉辅助：识别参考图并生成图生图描述。

Qwen4-35B-A3B 是视觉理解模型，不负责生图；这里只为图生图页面提供「参考图 →
中文画面描述」的提示词辅助，实际出图仍由 ComfyUI / Seedream 完成。

服务地址由 ``settings.image_gen_qwen4_base_url`` 指定（默认本机 8090，对应
``scripts/ops/run_qwen4_iq3xxs.bat`` 启动的 llama.cpp server）。请求走
llama.cpp 的 OpenAI 兼容 ``/v1/chat/completions`` 接口，图片以 JPEG base64
传入；参考图最多 ``settings.image_gen_qwen4_max_images`` 张，避免撑爆本地 4K 上下文。
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
import time
from pathlib import Path

import httpx
from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.inspiration import Inspiration

logger = logging.getLogger(__name__)

QWEN4_START_HINT = (
    "Qwen4 服务未启动：请先双击 scripts\\ops\\run_qwen4_iq3xxs.bat 启动后重试"
)
_MAX_IMAGE_SIDE = 1024
_MAX_TOKENS = 600

_SYSTEM_PROMPT = "你是专业的时尚图生图提示词助手，只输出客观、可执行的画面描述。"
_REFERENCE_PROMPT = (
    "请分析参考图，生成一段可直接用于「图生图」的中文描述（150~250字）：\n"
    "1. 先写人物主体与姿态，再写服装单品、颜色、材质、版型、鞋袜/配饰，最后写场景、背景、光线与构图；\n"
    "2. 只写画面中能看清的细节，不编造不存在的单品、品牌或人物身份；\n"
    "3. 如涉及 JK 制服，只依据可见的水手领、校徽/校章、领结/领带等特征判断，不要仅凭衬衫+裙子写成 JK制服；\n"
    "4. 只输出描述正文，不要标题、解释、Markdown 或 JSON。"
)


class Qwen4VisionError(Exception):
    """Qwen4 识别失败（由路由层转成中文 HTTPException）。"""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _resolve_image_path(file_path: str) -> Path:
    """把库内相对路径限制在 storage_root 内（防路径穿越）。"""
    root = settings.storage_root.resolve()
    full = (root / file_path).resolve()
    try:
        full.relative_to(root)
    except ValueError:
        raise Qwen4VisionError(f"非法的参考图路径：{file_path}", 400) from None
    return full


def _encode_reference_image(path: Path) -> str:
    """把参考图压缩成最长边 1024 的 JPEG，返回 data URL 内的 base64 文本。"""
    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image)
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        image.thumbnail((_MAX_IMAGE_SIDE, _MAX_IMAGE_SIDE))
        buf = io.BytesIO()
        image.convert("RGB").save(buf, format="JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode("ascii")


async def _load_reference_images(
    db: AsyncSession, inspiration_ids: list[str]
) -> tuple[list[str], list[dict]]:
    """按传入顺序读取参考图，返回 (实际使用的素材 ID 列表, 图片消息 parts)。"""
    # 去重但保留顺序；最多分析前 N 张，与前端提示保持一致
    ids = list(dict.fromkeys(i for i in inspiration_ids if i))
    if not ids:
        raise Qwen4VisionError("请先选择至少 1 张参考图", 400)
    if len(ids) > settings.image_gen_qwen4_max_images:
        raise Qwen4VisionError(
            f"Qwen4 一次最多识别 {settings.image_gen_qwen4_max_images} 张参考图", 400
        )

    result = await db.execute(
        select(Inspiration.id, Inspiration.file_path).where(
            Inspiration.id.in_(ids),
            Inspiration.deleted_at.is_(None),
            Inspiration.media_type == "image",
        )
    )
    path_map = {row[0]: row[1] for row in result.all()}
    used_ids: list[str] = []
    parts: list[dict] = []
    for insp_id in ids:
        file_path = path_map.get(insp_id)
        if not file_path:
            continue
        full_path = _resolve_image_path(file_path)
        if not full_path.is_file():
            logger.warning("Qwen4 参考图文件不存在，已跳过: %s (%s)", insp_id, full_path)
            continue
        try:
            b64 = await asyncio.to_thread(_encode_reference_image, full_path)
        except Exception as exc:
            logger.warning("Qwen4 参考图读取失败，已跳过: %s — %s", full_path, exc)
            continue
        used_ids.append(insp_id)
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
            }
        )

    if not parts:
        raise Qwen4VisionError("未找到可用的参考图片（素材不存在、已删除或文件缺失）", 404)
    return used_ids, parts


def _extract_content(data: object) -> str:
    """从 OpenAI 兼容响应中取正文；兼容 content 为字符串或 parts 数组。"""
    if not isinstance(data, dict):
        return ""
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    else:
        text = ""
    # 兜底清理：即使服务端关闭了思考模式，也避免把历史 <think> 段或代码围栏带进提示词
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _error_detail(response: httpx.Response) -> str:
    """尽量从 llama-server 错误体里取中文/原始 detail。"""
    try:
        data = response.json()
    except Exception as exc:
        logger.debug("_error_detail: 忽略异常（预期降级）：%s", exc)
        return response.text.strip() or f"HTTP {response.status_code}"
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, str):
            return error
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        if data.get("detail"):
            return str(data["detail"])
    return response.text.strip() or f"HTTP {response.status_code}"


async def describe_reference_images(
    db: AsyncSession, inspiration_ids: list[str]
) -> dict:
    """调用本地 Qwen4 识别参考图，返回可直接填进出图描述框的中文 prompt。"""
    used_ids, image_parts = await _load_reference_images(db, inspiration_ids)
    intro = (
        f"以下 {len(image_parts)} 张参考图中第 1 张为主参考，其余为补充参考。"
        if len(image_parts) > 1
        else "以下为 1 张参考图。"
    )
    payload = {
        "model": "qwen4",
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"{intro}\n{_REFERENCE_PROMPT}"},
                    *image_parts,
                ],
            },
        ],
        "temperature": 0.3,
        "max_tokens": _MAX_TOKENS,
        "stream": False,
    }
    started = time.monotonic()
    url = f"{settings.image_gen_qwen4_base_url.rstrip('/')}/v1/chat/completions"
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(settings.image_gen_qwen4_timeout, connect=3.0)
        ) as client:
            response = await client.post(url, json=payload)
    except httpx.TimeoutException:
        raise Qwen4VisionError(
            f"Qwen4 识别超时（{settings.image_gen_qwen4_timeout:g} 秒）：请确认模型已加载完成",
            504,
        ) from None
    except httpx.ConnectError:
        raise Qwen4VisionError(QWEN4_START_HINT, 503) from None
    except httpx.HTTPError as exc:
        raise Qwen4VisionError(f"Qwen4 请求失败：{exc}", 502) from None

    if response.status_code >= 400:
        raise Qwen4VisionError(
            f"Qwen4 识别失败：{_error_detail(response)}", 502
        )
    try:
        data = response.json()
    except ValueError:
        raise Qwen4VisionError("Qwen4 返回了无法解析的响应", 502) from None
    text = _extract_content(data)
    if not text:
        raise Qwen4VisionError("Qwen4 返回了空描述，请稍后重试", 502)
    elapsed_ms = int((time.monotonic() - started) * 1000)
    return {
        "prompt": text,
        "model": "qwen4",
        "elapsed_ms": elapsed_ms,
        "image_count": len(used_ids),
        "inspiration_ids": used_ids,
    }
