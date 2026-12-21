"""穿搭分析编排：图片单帧 / 视频多帧分析，并保存标签、日志与向量。

按阶段拆分：
- _call_ollama_vision：调用 + 截断/上下文窗口重试
- _parse_and_save_tags：解析响应并保存标签
- _update_dominant_colors：主色调字段清洗与写回
- _write_analysis_log：分析日志与标签快照落库
- analyze_image_detail / analyze_video_detail：对外编排入口
- analyze_image / analyze_video：保留布尔契约的兼容包装
主函数只保留编排与向量重建。
"""

import asyncio
import json
import re
import time

from collections.abc import Sequence
from contextvars import ContextVar, Token
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.inspiration import AIAnalysisLog, AIAnalysisTag, Inspiration
from app.services.ai_parser import (
    is_empty_tag_payload,
    looks_truncated,
    parse_analysis_response,
)
from app.services.ai_service.common import _read_image_base64, logger
from app.services.model_prompt import prompt_version as _prompt_version
from app.services.ai_tag_saver import (
    base_item_type_for_compare,
    clear_ai_tags,
    color_prefixes_for_db,
    iter_extracted_tags,
    iter_extracted_tags_for_db,
    link_tag,
    resolve_tag_ids,
    save_tags,
)
from app.services.model_config import get_model_config
from app.services.model_prompt import get_model_prompt, resolve_prompt_metadata
from app.services.tag_service import get_or_create_tag


_ANALYSIS_TASK_ID: ContextVar[int | None] = ContextVar("analysis_task_id", default=None)
_ANALYSIS_PROMPT_META: ContextVar[tuple[int | None, str | None] | None] = ContextVar(
    "analysis_prompt_meta", default=None
)


def set_analysis_task_id(task_id: int | None) -> Token[int | None]:
    """设置当前协程上下文的分析任务 id，返回供 :func:`reset_analysis_task_id` 使用的 token。

    为什么用 contextvar 而不是新增函数参数：``analyze_image_detail`` / ``analyze_image``
    被大量调用方与单测直接调用，改公开签名会连锁破坏；contextvar 让执行器在
    ``asyncio.gather`` 前设置一次，日志写入函数（``_write_analysis_log`` /
    ``write_unavailable_log``）自动带上当前任务 id，直接调用分析函数时保持 NULL。
    """
    return _ANALYSIS_TASK_ID.set(task_id)


def reset_analysis_task_id(token: Token[int | None]) -> None:
    """恢复进入分析上下文前的任务 id（与 :func:`set_analysis_task_id` 成对使用）。"""
    _ANALYSIS_TASK_ID.reset(token)


def get_analysis_task_id() -> int | None:
    """读取当前分析上下文的任务 id；未设置时返回 None。"""
    return _ANALYSIS_TASK_ID.get()


def set_analysis_prompt_metadata(
    prompt_id: int | None, prompt_name: str | None
) -> Token[tuple[int | None, str | None] | None]:
    """设置当前协程上下文的分析提示词快照（模板 id / 名称），供日志写入使用。

    组合分析在 gather 前按组合设置一次，子协程继承；直接调用分析函数时保持 None，
    由分析器按提示词文本与模型当前绑定实时反查。
    """
    return _ANALYSIS_PROMPT_META.set((prompt_id, prompt_name))


def reset_analysis_prompt_metadata(
    token: Token[tuple[int | None, str | None] | None],
) -> None:
    """恢复进入分析上下文前的提示词快照。"""
    _ANALYSIS_PROMPT_META.reset(token)


def get_analysis_prompt_metadata() -> tuple[int | None, str | None] | None:
    """读取当前协程上下文的分析提示词快照；未设置时返回 None。"""
    return _ANALYSIS_PROMPT_META.get()


@dataclass(frozen=True)
class AnalysisOutcome:
    """一次分析的结果（比裸 bool 多两个信息：是否「无穿搭内容」、失败原因）。

    为什么不再返回裸 bool：批量分析要据此决定「这张图片没有穿搭内容 → 物理删除」，
    调用方还要在任务结果里区分「成功 / 无内容 / 失败」。保留 ``__bool__`` 让所有
    ``if ok:`` 的老调用点无需改动。

    Attributes:
        success: 分析成功（含「模型判定无穿搭内容」这种情况）。
        empty_payload: 模型返回了**合法但全空**的 JSON（不是解析失败）。
        error: 失败原因（成功时为 None）。
    """

    success: bool
    empty_payload: bool = False
    error: str | None = None

    def __bool__(self) -> bool:
        return self.success


async def write_unavailable_log(
    inspiration_id: str,
    error: str,
    model_name: str | None = None,
    prompt: str | None = None,
    apply_tags: bool = True,
    prompt_id: int | None = None,
    prompt_name: str | None = None,
) -> bool:
    """写入「分析源不可用」的失败日志（视频抽帧失败 / 素材已删除）。

    为什么必须落一条日志：抽帧失败原先只记 logger，素材既没有成功日志（仍算未分析）
    也没有失败记录（历史里看不到原因），用户只能看到一个永远清不掉的「未分析」计数。
    落库后它至少能在分析历史里被看见、被筛出来人工处理。

    Args:
        inspiration_id: 素材 ID。
        error: 失败原因（会直接展示在分析历史里）。
        model_name: 本次分析所用模型名（组合分析必须传，才能按组合追溯/重试）；
            缺省回退到全局默认视觉模型。
        prompt: 本次分析所用 Prompt 文本（写 prompt_version，供重试恢复上下文）；
            缺省写空版本。
        apply_tags: 本次分析是否会合并标签（组合分析 False 时不能算「已分析」）。
        prompt_id / prompt_name: 本次实际使用的提示词模板 id 与名称快照；
            缺省时按 prompt 文本与模型当前绑定反查（找不到则为 NULL）。

    Returns:
        日志是否成功写入（失败不抛异常，由调用方计入 failed_items）。
    """
    from app.database import async_session

    normalized_error = (error or "").strip() or "分析源不可用（未记录具体原因）"
    used_model = model_name or settings.ollama_vision_model
    if prompt_id is None and prompt_name is None and prompt:
        context_meta = get_analysis_prompt_metadata()
        if context_meta is not None:
            prompt_id, prompt_name = context_meta
        else:
            meta = resolve_prompt_metadata(used_model, prompt)
            prompt_id = meta.get("prompt_id")
            prompt_name = meta.get("prompt_name")
    try:
        async with async_session() as db:
            db.add(
                AIAnalysisLog(
                    inspiration_id=inspiration_id,
                    task_id=get_analysis_task_id(),
                    model_name=used_model,
                    model_version=used_model,
                    prompt_version=_prompt_version(prompt) if prompt else "",
                    prompt_id=prompt_id,
                    prompt_name=prompt_name,
                    processing_time_ms=0,
                    error=normalized_error,
                    apply_tags=apply_tags,
                )
            )
            await db.commit()
        return True
    except asyncio.CancelledError:
        raise
    except Exception as log_err:  # 日志失败不能影响分析主流程
        logger.exception(f"写入分析源不可用日志出错 {inspiration_id}: {log_err}")
        return False


async def _call_ollama_vision(
    image_data: str,
    prompt: str,
    model_cfg: dict,
    file_size_mb: float,
    inspiration_id: str,
    model_name: str,
) -> str:
    """调用 Ollama 视觉 API 获取原始输出（含截断/上下文窗口自动重试），失败抛 RuntimeError。

    参数:
        model_name: 本次分析使用的视觉模型名（支持多模型组合分析，不再硬编码全局默认）
    """
    import httpx

    think_enabled = model_cfg.get("think", False)
    # 思考模型：思维链会消耗 num_predict 预算，需放大预算以避免 JSON 答案被截断
    num_predict = model_cfg["num_predict"]
    if think_enabled:
        num_predict = max(num_predict, 8192)
    # 上下文窗口：视觉模型对高分辨率图片编码消耗大量 token（实测约 4000），
    # 若沿用 Ollama 默认 4096，输出会被硬性截断（done_reason=length）
    num_ctx = model_cfg["num_ctx"]
    num_predict_attempt = num_predict

    async with httpx.AsyncClient(timeout=model_cfg["timeout"]) as client:
        raw_response = ""
        truncated = False
        ctx_too_small = False
        # 思考模式若思维链耗尽预算会返回空内容，此时回退到非思考模式重试
        think_attempts = [think_enabled, False] if think_enabled else [False]
        # 输出被 token 预算截断时加倍 num_ctx 重试一次（封顶 65536）
        ctx_attempts = [num_ctx]
        doubled_ctx = min(num_ctx * 2, 65536)
        if doubled_ctx > num_ctx:
            ctx_attempts.append(doubled_ctx)
        for num_ctx_attempt in ctx_attempts:
            got_complete = False
            for think in think_attempts:
                try:
                    response = await client.post(
                        f"{settings.ollama_base_url}/api/chat",
                        json={
                            "model": model_name,
                            "messages": [
                                {
                                    "role": "user",
                                    "content": prompt,
                                    "images": [image_data],
                                }
                            ],
                            "stream": False,
                            "think": think,  # 关闭思考模式（可每模型配置）
                            "options": {
                                "temperature": model_cfg["temperature"],
                                "top_p": model_cfg["top_p"],
                                "top_k": model_cfg["top_k"],
                                "num_predict": num_predict_attempt,
                                "num_ctx": num_ctx_attempt,
                            },
                        },
                    )
                    response.raise_for_status()
                except httpx.HTTPStatusError as e:
                    # 将 HTTP 状态码转为人可读的中文错误信息
                    status = e.response.status_code
                    detail = ""
                    try:
                        detail = e.response.json().get("error", "")
                    except Exception as exc:
                        logger.debug("_call_ollama_vision: 忽略异常（预期降级）：%s", exc)
                    # 400 + 上下文相关错误：图片 token 超过当前窗口，若还有更大窗口则继续重试
                    if status == 400 and ("context" in detail.lower() or "window" in detail.lower()):
                        ctx_too_small = True
                        logger.warning(
                            "图片超出上下文窗口 (num_ctx=%s)，加倍窗口重试: %s",
                            num_ctx_attempt,
                            inspiration_id,
                        )
                        break
                    raise RuntimeError(_http_error_message(status, detail, file_size_mb, model_name)) from e
                except httpx.TimeoutException:
                    raise RuntimeError(
                        f"AI 模型响应超时 ({model_cfg['timeout']} 秒，模型 {model_name})，"
                        "请检查 Ollama 是否正常运行或尝试增大该模型超时时间"
                    ) from None
                except httpx.ConnectError:
                    raise RuntimeError("无法连接 Ollama 服务，请确认 Ollama 已启动") from None
                except (httpx.ReadError, httpx.RemoteProtocolError) as exc:
                    raise RuntimeError(f"读取 Ollama 响应失败: {exc}") from None

                try:
                    result = response.json()
                except ValueError as exc:
                    raise RuntimeError("Ollama 返回了非 JSON 响应") from exc
                if not isinstance(result, dict) or "message" not in result:
                    raise RuntimeError("Ollama 返回格式异常，缺少 message 字段")
                raw_response = result["message"].get("content") or ""
                if raw_response and result.get("done_reason") != "length":
                    got_complete = True
                    break
                if raw_response and result.get("done_reason") == "length":
                    # token 预算耗尽：同时提高 num_ctx 与 num_predict；只加倍窗口、
                    # 输出预算不变时大概率再次截断，白花一轮视觉推理。
                    truncated = True
                    raw_response = ""
                    num_predict_attempt = min(max(num_predict_attempt * 2, 1024), 8192)
                    logger.warning(
                        "输出被 token 预算截断 (done_reason=length, num_ctx=%s, "
                        "num_predict=%s)，加倍窗口/输出预算重试: %s",
                        num_ctx_attempt,
                        num_predict_attempt,
                        inspiration_id,
                    )
                    break
                if think:
                    logger.warning("思考模型返回空内容，改用非思考模式重试: %s", inspiration_id)
            if got_complete:
                break

    if not raw_response:
        if ctx_too_small:
            raise RuntimeError(
                "图片占用的 token 超过模型上下文窗口（已尝试加倍 num_ctx 仍不足），"
                "请增大该模型的 num_ctx，或压缩图片分辨率后重试"
            )
        if truncated:
            raise RuntimeError(
                "AI 输出被 token 预算截断（已尝试加倍上下文窗口仍不完整），"
                "请重试，或增大该模型的 num_ctx / num_predict"
            )
        raise RuntimeError("Ollama 返回空内容，模型可能不支持视觉功能或图片无效")
    return raw_response


async def _parse_and_save_tags(
    db: AsyncSession,
    inspiration_id: str,
    raw_response: str,
    apply_tags: bool = True,
    tags_data: dict | None = None,
) -> tuple[dict, list[tuple[str, str, float]], str | None]:
    """解析模型输出并保存标签，返回 (tags_data, 提取到的标签, 错误消息)。

    参数:
        apply_tags: 是否把标签合并到素材（inspiration_tags 关联）。为 False 时
            仅确保标签存在于标签表（供结构化快照引用），不建立素材关联，
            素材的正式标签保持不变（多模型 × 多提示词组合分析场景）。
        tags_data: 可选，已解析好的结果（用于落库前二次验证后传入）；
            缺省由本函数从 raw_response 解析。
    """
    if tags_data is None:
        tags_data = parse_analysis_response(raw_response)
    extracted_tags: list[tuple[str, str, float]] = []
    error_msg: str | None = None

    if not tags_data:
        if looks_truncated(raw_response):
            error_msg = (
                "AI 输出的 JSON 不完整（提前截断），自动修复未能恢复完整数据。"
                "可尝试点击重试；若反复失败，可增大该模型的 num_predict"
            )
        else:
            error_msg = "AI 响应无法解析为 JSON，原始输出无法识别"
        logger.warning(f"分析解析失败 {inspiration_id}: {raw_response[:200]}")
    else:
        extracted_tags = await iter_extracted_tags_for_db(db, tags_data)
        if apply_tags:
            tag_count = await save_tags(db, inspiration_id, tags_data)
        else:
            # 不应用模式：只确保标签在标签表中存在（快照按 tag_id 引用），
            # 不写入 inspiration_tags 关联，素材标签保持不变
            name_categories = {name: category for name, category, _conf in extracted_tags}
            for name, category in name_categories.items():
                await get_or_create_tag(db, name, category, "ai_generated")
            tag_count = len(name_categories)
        if tag_count == 0:
            if is_empty_tag_payload(tags_data):
                # 合法但全空：模型正确回答「这张图没有穿搭内容」（蛋糕/风景/纯文字截图），
                # 不是失败。记成功 + 0 标签，素材才能离开「未分析」；是否物理删除由调用方决定
                logger.info(f"分析结果无穿搭内容（模型未给出任何标签）: {inspiration_id}")
            else:
                error_msg = f"AI 未提取到任何有效标签（原始输出 {len(raw_response)} 字符）"
                logger.warning(f"零标签分析 {inspiration_id}: {raw_response[:200]}")

    return tags_data, extracted_tags, error_msg


_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
# 视频主色聚合：每帧前 3 个主色按名次加权（1.0 / 0.6 / 0.3）累计总分；
# 同一颜色跨帧出现会自然累积，换装片段的各段主色也参与竞争，取总分前 3。
_VIDEO_COLOR_RANK_WEIGHTS = (1.0, 0.6, 0.3)


def _clean_dominant_colors(tags_data: dict) -> list[str]:
    """清洗一帧的主色：只保留合法 #RRGGBB、去重并最多保留 3 个。"""
    if not isinstance(tags_data, dict):
        return []
    raw_colors = tags_data.get("dominant_colors")
    if not isinstance(raw_colors, list):
        return []
    clean_colors: list[str] = []
    for c in raw_colors:
        if not isinstance(c, str):
            continue
        # 去除 // 注释和括号描述
        c = c.split("//")[0].strip()
        c = re.sub(r"[（(][^)）]*[)）]", "", c).strip()
        if _HEX_COLOR_RE.match(c) and c.upper() not in clean_colors:
            clean_colors.append(c.upper())
    return clean_colors[:3]


def _aggregate_video_dominant_colors(frame_colors: list[list[str]]) -> list[str]:
    """按帧聚合视频主色调：名次加权总分 + 出现帧数，取前 3 个。"""
    scores: dict[str, float] = {}
    frame_counts: dict[str, int] = {}
    first_seen: dict[str, int] = {}
    for colors in frame_colors:
        seen_in_frame: set[str] = set()
        for rank, color in enumerate(colors[:3]):
            if not isinstance(color, str):
                continue
            normalized = color.strip().upper()
            if not _HEX_COLOR_RE.match(normalized):
                continue
            weight = (
                _VIDEO_COLOR_RANK_WEIGHTS[rank]
                if rank < len(_VIDEO_COLOR_RANK_WEIGHTS)
                else _VIDEO_COLOR_RANK_WEIGHTS[-1]
            )
            scores[normalized] = scores.get(normalized, 0.0) + weight
            first_seen.setdefault(normalized, len(first_seen))
            if normalized not in seen_in_frame:
                frame_counts[normalized] = frame_counts.get(normalized, 0) + 1
                seen_in_frame.add(normalized)
    ranked = sorted(
        scores,
        key=lambda color: (
            -round(scores[color], 4),
            -frame_counts.get(color, 0),
            first_seen[color],
        ),
    )
    return ranked[:3]


async def _set_dominant_colors(db: AsyncSession, inspiration_id: str, colors: list[str]) -> None:
    """把已清洗的主色（最多 3 个）写入素材字段；空列表跳过。"""
    if not colors:
        return
    # 只为写一个字符串字段，不要 ORM 加载整条素材（会触发 tags/analysis_logs 等
    # 集合的 selectin 预加载）；直接 UPDATE 单列。
    from sqlalchemy import update

    await db.execute(
        update(Inspiration)
        .where(Inspiration.id == inspiration_id)
        .values(dominant_colors=json.dumps(colors[:3], ensure_ascii=False))
    )
    await db.flush()


async def _update_dominant_colors(db: AsyncSession, inspiration_id: str, tags_data: dict) -> None:
    """更新素材的主色调字段（只接受 #RRGGBB，清理注释与括号描述）。

    不能把模型输出的 "N/A"、"米白色" 等任意字符串写进 dominant_colors：
    上传链路用 image_utils 生成的是 hex，混合格式会让主色调筛选和统计失效。
    """
    clean_colors = _clean_dominant_colors(tags_data)
    if not clean_colors:
        return
    await _set_dominant_colors(db, inspiration_id, clean_colors)


async def _write_analysis_log(
    db: AsyncSession,
    inspiration_id: str,
    prompt: str,
    raw_response: str | None,
    error_msg: str | None,
    processing_time: int,
    extracted_tags: list[tuple[str, str, float]],
    model_name: str | None = None,
    apply_tags: bool = True,
    frame_details: dict[str, Any] | None = None,
    prompt_id: int | None = None,
    prompt_name: str | None = None,
) -> bool:
    """记录分析日志与标签快照（同一会话写入，失败时回滚，避免脏会话）。

    参数:
        model_name: 本次分析所用模型名，缺省回退到全局默认视觉模型
        apply_tags: 本次分析是否合并素材标签（组合分析 False 时日志不计入「已分析」）
        frame_details: 视频帧级分析快照（每帧时间戳/标签/置信度/成败），图片日志留空
        prompt_id / prompt_name: 本次实际使用的提示词模板 id 与名称快照；
            缺省时按 prompt 文本与模型当前绑定反查。

    返回:
        True 表示日志已成功提交；False 表示写入失败（已回滚，调用方须把结果视为
        失败——即使标签已提交，也应让任务可重试，不能写成功日志/假成功）。

    日志口径（重要）：
    - 成功日志必须带 ``raw_response``；缺少模型原始输出时不写成功日志；
    - ``error`` 不得为空串：空/纯空白错误统一落兜底文案，避免出现
      ``error=""`` 这种「既非成功也非失败」的歧义日志。
    """
    # 统一错误口径：空串不是合法错误（读取侧按 error 是否为空判断成败），
    # 用兜底文案替代；若既没有 raw_response 也没有 error_msg，则不能写成功日志。
    normalized_error = error_msg
    if normalized_error is not None:
        normalized_error = normalized_error.strip() or "分析失败（未记录错误详情）"
    elif not raw_response:
        normalized_error = "分析失败（未获取到模型原始输出且未记录错误详情）"

    try:
        used_model = model_name or settings.ollama_vision_model
        if prompt_id is None and prompt_name is None and prompt:
            context_meta = get_analysis_prompt_metadata()
            if context_meta is not None:
                prompt_id, prompt_name = context_meta
            else:
                meta = resolve_prompt_metadata(used_model, prompt)
                prompt_id = meta.get("prompt_id")
                prompt_name = meta.get("prompt_name")
        log_entry = AIAnalysisLog(
            inspiration_id=inspiration_id,
            task_id=get_analysis_task_id(),
            model_name=used_model,
            prompt_version=_prompt_version(prompt) if prompt else "",
            prompt_id=prompt_id,
            prompt_name=prompt_name,
            model_version=used_model,
            raw_response=raw_response,
            frame_details=(
                json.dumps(frame_details, ensure_ascii=False) if frame_details is not None else None
            ),
            processing_time_ms=processing_time,
            error=normalized_error,
            apply_tags=apply_tags,
        )
        db.add(log_entry)
        await db.flush()

        # 结构化快照：记录「本次分析提取了哪些标签」（仅成功路径），
        # 支撑多版本对比与追溯；快照只引用已有标签，不创建新标签。
        if not normalized_error and extracted_tags:
            # get_or_create_tag 会做 DB 别名归并，提取名可能不是最终 Tag.name；
            # 快照按最终名反查，避免别名标签在快照里静默缺失。
            from app.utils.tag_normalizer import normalize_tag_name_async

            name_map: dict[str, str] = {}
            conf_map: dict[str, float] = {}
            for name, _category, conf in extracted_tags:
                actual_name = await normalize_tag_name_async(db, name)
                name_map[name] = actual_name
                conf_map[actual_name] = max(conf_map.get(actual_name, 0.0), conf)
            tag_ids = await resolve_tag_ids(db, list(dict.fromkeys(name_map.values())))
            for actual_name, tag_id in tag_ids.items():
                db.add(
                    AIAnalysisTag(
                        log_id=log_entry.id,
                        tag_id=tag_id,
                        confidence=conf_map.get(actual_name, 0.8),
                    )
                )
        await db.commit()
        return True
    except asyncio.CancelledError:
        # 取消不是「日志写入失败」，原样上抛让调用方按取消处理（不落成功日志）
        try:
            await db.rollback()
        except Exception as exc:
            logger.debug("_write_analysis_log 取消后回滚异常（预期降级）：%s", exc)
        raise
    except Exception as log_err:
        logger.exception(f"写入分析日志失败 {inspiration_id}: {log_err}")
        # 显式回滚，避免会话进入 pending-rollback 状态；
        # 否则后续查询会抛 PendingRollbackError，被误判为永久失败
        try:
            await db.rollback()
        except Exception as exc:
            logger.debug("_write_analysis_log: 忽略异常（预期降级）：%s", exc)
            pass
        return False


async def _verify_frame_tags(
    file_path: str,
    tags_data: dict,
    model_cfg: dict,
    used_model: str,
    inspiration_id: str,
) -> dict:
    """对单帧解析结果做袜类 / 腿部姿态二次验证（图片与视频逐帧共用）。

    二次验证是增强项：任何未预期异常都只记录并沿用第一轮结果，不能让一个验证器
    把整帧分析打断；日志 raw_response 始终保留模型原始输出（调用方负责）。
    """
    try:
        from app.services.ai_service.sock_verify import maybe_verify_socks

        tags_data = await maybe_verify_socks(file_path, tags_data, model_cfg, used_model, inspiration_id)
    except Exception as verify_err:
        logger.exception(
            "袜类二次验证异常，沿用第一轮结果 %s: %s",
            inspiration_id,
            verify_err,
        )

    try:
        from app.services.ai_service.leg_posture_verify import (
            maybe_verify_leg_posture,
        )

        tags_data = await maybe_verify_leg_posture(
            file_path, tags_data, model_cfg, used_model, inspiration_id
        )
    except Exception as verify_err:
        logger.exception(
            "腿部姿态二次验证异常，沿用第一轮结果 %s: %s",
            inspiration_id,
            verify_err,
        )
    return tags_data


async def analyze_image_detail(
    db: AsyncSession,
    inspiration_id: str,
    file_path: str,
    model_name: str | None = None,
    prompt: str | None = None,
    apply_tags: bool = True,
    prompt_id: int | None = None,
    prompt_name: str | None = None,
) -> AnalysisOutcome:
    """分析单张图片：调用视觉模型并保存提取的标签。

    参数:
        db: 数据库会话
        inspiration_id: 素材 UUID
        file_path: 图片文件的相对路径
        model_name: 视觉模型名（缺省用全局默认，多模型组合分析时传入）
        prompt: 分析 Prompt 文本（缺省用该模型当前配置的 Prompt）
        apply_tags: 是否把标签合并到素材；False 时只写分析日志与标签快照，
            素材的正式标签（inspiration_tags）与主色调字段保持不变
        prompt_id / prompt_name: 本次实际使用的提示词模板 id 与名称快照；
            缺省时按 prompt 文本与模型当前绑定反查

    返回:
        :class:`AnalysisOutcome`：``success`` 为真表示分析成功（含模型判定「无穿搭内容」
        的情况）；``empty_payload`` 标记模型返回了合法但全空的 JSON——调用方据此决定
        是否物理删除这张图片（批量分析里会删，详见 batch_analyze）。

    取消语义：``asyncio.CancelledError`` 会先回滚事务再原样上抛，**不写成功日志**；
    否则被取消的分析会留下一条 error=None 的「成功」日志，素材被误判为已分析。
    """
    used_model = model_name or settings.ollama_vision_model
    start_time = time.time()
    error_msg: str | None = None
    raw_response: str | None = None
    used_prompt = ""
    extracted_tags: list[tuple[str, str, float]] = []
    success = False
    empty_payload = False
    cancelled = False

    try:
        # 先取配置与 Prompt，再读图：读图失败时日志也能记录真实 prompt_version，
        # 不再写入 sha256("") 的假版本。
        model_cfg = get_model_config(used_model)
        used_prompt = prompt or get_model_prompt(used_model)
        if prompt_id is None and prompt_name is None:
            context_meta = get_analysis_prompt_metadata()
            if context_meta is not None:
                prompt_id, prompt_name = context_meta
            else:
                prompt_meta = resolve_prompt_metadata(used_model, used_prompt)
                prompt_id = prompt_meta.get("prompt_id")
                prompt_name = prompt_meta.get("prompt_name")

        image_data, file_size_mb = await _read_image_base64(file_path)

        # 图片体积检查 (>5MB 可能导致 Ollama 400)
        if file_size_mb > 5:
            logger.warning(f"图片较大 ({file_size_mb:.1f}MB)，可能导致分析失败: {file_path}")

        # 调用 Ollama 视觉 API（含截断/上下文窗口自动重试）
        raw_response = await _call_ollama_vision(
            image_data, used_prompt, model_cfg, file_size_mb, inspiration_id, used_model
        )

        # 高风险袜类（过膝/大腿/长筒袜）二次验证：用腿部放大裁剪做定向判定，
        # 与第一轮结论不一致时改写 items（如「黑色过膝袜」验证为连裤袜）。
        # 日志 raw_response 保留模型原始输出以便追溯；验证失败静默按原结果保存。
        tags_data = parse_analysis_response(raw_response)
        # 「合法但全空」必须建立在解析成功（非空 dict）上；解析失败不是
        # 「模型判定没有穿搭内容」，否则下游会物理删除图片。
        empty_payload = bool(tags_data) and is_empty_tag_payload(tags_data)
        if tags_data:
            tags_data = await _verify_frame_tags(file_path, tags_data, model_cfg, used_model, inspiration_id)

        # 解析分析结果并保存标签（tags_data 已预解析，二次验证结果在此生效）
        tags_data, extracted_tags, error_msg = await _parse_and_save_tags(
            db, inspiration_id, raw_response, apply_tags=apply_tags, tags_data=tags_data
        )
        if error_msg:
            # 有错误时不提交半成品：save_tags 可能已清旧标签，rollback 把它恢复。
            await db.rollback()
        else:
            if apply_tags:
                # 主色调属于素材字段的写入，与标签合并同受 apply_tags 控制
                await _update_dominant_colors(db, inspiration_id, tags_data)
            await db.commit()
        success = error_msg is None
        if success and not raw_response:
            # 成功必须有模型原始输出可追溯；否则不能写成功日志（防假成功）
            success = False
            empty_payload = False
            error_msg = "分析失败（未获取到模型原始输出）"

        # AI 分析完成（单条分析与批量分析共用本函数，均运行于后台任务）：
        # 立即重建文本 + 图像向量，保证新素材可被语义搜索 / 相似推荐检索到。
        # 标签此刻已入库，文本向量有内容可生成；图像向量对视频素材自动跳过。
        # LanceDB / CLIP / Ollama 不可用时内部静默降级，不影响分析结果。
        # 不应用标签模式（apply_tags=False）下素材标签未变化，无需重建向量。
        if success and apply_tags:
            try:
                from app.services.vector_service import rebuild_inspiration_vectors

                await rebuild_inspiration_vectors(db, inspiration_id)
            except Exception as vec_err:
                logger.warning(f"分析完成后重建向量失败（忽略，不影响分析结果）{inspiration_id}: {vec_err}")
                # 主事务已提交；此处回滚只清理向量重建留下的脏会话状态，
                # 否则 finally 里写分析日志会撞 PendingRollbackError。
                try:
                    await db.rollback()
                except Exception as rollback_err:
                    logger.debug(
                        "analyze_image_detail 向量失败后回滚异常（预期降级）：%s",
                        rollback_err,
                    )

    except asyncio.CancelledError:
        # 任务被取消/超时打断：已提交的标签无法回滚（若取消发生在 commit 之后），
        # 但必须回滚当前事务并跳过成功日志，让任务按取消/重试处理，不能写假成功。
        cancelled = True
        success = False
        empty_payload = False
        error_msg = None
        try:
            await db.rollback()
        except Exception as exc:
            logger.debug("analyze_image_detail 取消后回滚异常（预期降级）：%s", exc)
        logger.info("AI 分析被取消 %s（不写成功日志）", inspiration_id)
        raise
    except Exception as e:
        error_msg = str(e)
        success = False
        # 异常路径不能把「空 payload」传给下游，否则会触发物理删除
        empty_payload = False
        logger.exception(f"AI 分析失败 {inspiration_id}: {e}")
        # 发生异常时回滚当前事务，确保日志记录不受脏事务影响
        try:
            await db.rollback()
        except Exception as exc:
            logger.debug("analyze_image_detail: 忽略异常（预期降级）：%s", exc)

    finally:
        # 取消时完全不写日志（包括失败日志）：取消不是分析结论，不能留下
        # error=None 的假成功，也不该把取消误报成一次失败记录。
        if not cancelled:
            processing_time = int((time.time() - start_time) * 1000)
            logged = await _write_analysis_log(
                db,
                inspiration_id,
                used_prompt,
                raw_response,
                error_msg,
                processing_time,
                extracted_tags,
                model_name=used_model,
                apply_tags=apply_tags,
                prompt_id=prompt_id,
                prompt_name=prompt_name,
            )
            if not logged:
                # 日志写入失败：即使标签已提交也不能算成功（素材会被当成已分析
                # 而跳过；失败结果让任务可重试并留下可观测原因）。
                success = False
                empty_payload = False
                if not error_msg:
                    error_msg = "分析日志写入失败（数据库写入异常，任务可重试）"

    # 注意：return 必须放在 finally 之外。放在 finally 里会**吞掉** try 块的异常
    # （Python 语义：finally 中的 return 会取代正在传播的异常），导致失败被伪装成正常返回。
    return AnalysisOutcome(
        success=success,
        # apply_tags=False 的对比分析不修改素材，更不能触发图片物理删除
        empty_payload=empty_payload and success and apply_tags,
        error=error_msg,
    )


async def analyze_image(
    db: AsyncSession,
    inspiration_id: str,
    file_path: str,
    model_name: str | None = None,
    prompt: str | None = None,
    apply_tags: bool = True,
    prompt_id: int | None = None,
    prompt_name: str | None = None,
) -> bool:
    """分析单张图片，返回是否成功（保留既有布尔契约）。

    细节（是否「无穿搭内容」）请看 :func:`analyze_image_detail`：批量分析需要它来
    决定是否物理删除非穿搭图片；其余调用方只关心成败，用这个包装即可。
    """
    outcome = await analyze_image_detail(
        db,
        inspiration_id,
        file_path,
        model_name=model_name,
        prompt=prompt,
        apply_tags=apply_tags,
        prompt_id=prompt_id,
        prompt_name=prompt_name,
    )
    return bool(outcome)


# 视频多帧融合：单帧命中时置信度至少乘以该保底系数（另 40% 按支持率线性加权）。
# 支持率=100% 时置信度保持原平均值；支持率=1/3 时约降为原来的 73%。
_VIDEO_SUPPORT_CONFIDENCE_FLOOR = 0.6


def _video_prompt_with_suffix(base_prompt: str) -> str:
    """给视频逐帧分析追加专用 Prompt 后缀（空后缀/已包含后缀时不重复追加）。"""
    suffix = (getattr(settings, "video_analysis_prompt_suffix", "") or "").strip()
    if not suffix or suffix in base_prompt:
        return base_prompt
    return f"{base_prompt.rstrip()}\n\n{suffix}"


def _merge_video_frame_tags(
    frame_tags: list[tuple[int, list[tuple[str, str, float]]]],
    *,
    ok_frames: int,
    min_frame_support: int = 1,
) -> tuple[dict[str, tuple[str, float]], list[dict[str, Any]]]:
    """按命中支持率融合视频多帧标签。

    规则：
    - 每个标签按「命中帧数 / 成功解析帧数」计算支持率；
    - 置信度 = 各帧最高置信度均值 × (0.6 + 0.4 × 支持率)，即单帧命中会被降权，
      全部成功帧命中时保持原平均置信度（单帧成功时也保持原置信度）；
    - 同名标签跨帧出现多个类别时按各类别置信度加权投票，平票保留先出现类别；
    - 最小命中帧数可过滤单帧标签（默认 1 保留换装场景；单帧成功时自动按 1 处理）。

    Returns:
        ``(fused, details)``：``fused`` 保持标签首次出现顺序；
        ``details`` 为每个保留标签的 source frames / support / category 等摘要。
    """
    if ok_frames <= 0:
        return {}, []
    effective_min = max(1, min(int(min_frame_support or 1), ok_frames))
    stats: dict[str, dict[str, Any]] = {}
    for frame_idx, tags in frame_tags:
        for name, category, confidence in tags:
            entry = stats.get(name)
            if entry is None:
                entry = {"categories": {}, "frames": {}}
                stats[name] = entry
            categories: dict[str, float] = entry["categories"]
            categories[category] = categories.get(category, 0.0) + confidence
            frames: dict[int, float] = entry["frames"]
            previous = frames.get(frame_idx)
            if previous is None or confidence > previous:
                frames[frame_idx] = confidence

    fused: dict[str, tuple[str, float]] = {}
    details: list[dict[str, Any]] = []
    for name, entry in stats.items():
        frame_conf: dict[int, float] = entry["frames"]
        support = len(frame_conf)
        if support < effective_min:
            continue
        average_conf = sum(frame_conf.values()) / support
        support_ratio = support / ok_frames
        factor = _VIDEO_SUPPORT_CONFIDENCE_FLOOR + (1.0 - _VIDEO_SUPPORT_CONFIDENCE_FLOOR) * support_ratio
        confidence = round(max(0.0, min(1.0, average_conf * factor)), 4)
        category_scores: dict[str, float] = entry["categories"]
        category = max(category_scores.items(), key=lambda item: item[1])[0]
        fused[name] = (category, confidence)
        detail: dict[str, Any] = {
            "name": name,
            "category": category,
            "confidence": confidence,
            "frames": sorted(frame_conf),
            "support": support,
            "support_ratio": round(support_ratio, 4),
        }
        if len(category_scores) > 1:
            # 跨帧类别冲突：保留加权票数供排查（平票时 dict 顺序保留先出现类别）
            detail["category_votes"] = {key: round(value, 4) for key, value in category_scores.items()}
            logger.info(
                "视频标签类别冲突: 标签=%s 命中帧=%s 票数=%s → 采用=%s",
                name,
                sorted(frame_conf),
                detail["category_votes"],
                category,
            )
        details.append(detail)
    return fused, details


def _derive_video_outfit_change(
    frame_tags: list[tuple[int, list[tuple[str, str, float]]]],
    *,
    ok_frames: int,
    min_frame_support: int = 1,
    color_prefixes: Sequence[str] | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    """按帧单品集合差异推断视频是否换装。

    单帧模型无法知道跨帧是否换装，因此在融合阶段做确定性判断：
    - 只使用 ``item_type`` 标签的基础单品名作为「穿搭签名」（不含颜色：袜类/
      鞋靴 item_type 带颜色前缀时先剥离，光线/近景导致白色/米白等颜色词不一致
      时不至于误判换装）；
    - 若存在包含 >=2 个单品的帧，则只用这些信息完整帧比较，忽略只检出 1 个单品
      的近景/局部帧；只有全部帧都只检出一个单品（如连衣裙单穿）时才使用全部帧；
    - 至少 2 个有效帧才判断；任意两帧 Jaccard 相似度最低值 < 0.5 判为换装，
      否则为同套穿搭；
    - 置信度同时受支持率与相似度信号影响，而非固定常量；
    - 结果作为额外标签返回（类别 ``outfit_change``），并附带 derived 摘要。
    """
    raw_frames: list[tuple[int, set[str]]] = []
    for frame_idx, tags in frame_tags:
        tokens = {
            base_item_type_for_compare(name, color_prefixes)
            for name, category, _confidence in tags
            if category == "item_type" and name
        }
        if tokens:
            raw_frames.append((frame_idx, tokens))
    rich_frames = [entry for entry in raw_frames if len(entry[1]) >= 2]
    # 存在信息完整帧时只用它们，避免近景/局部帧的单品漏检把同套穿搭误判成换装
    valid = rich_frames if rich_frames else raw_frames
    effective_min = max(1, min(int(min_frame_support or 1), ok_frames))
    if len(valid) < 2 or len(valid) < effective_min:
        return None, None
    min_similarity = 1.0
    for i, (_idx_i, tokens_i) in enumerate(valid):
        for _idx_j, tokens_j in valid[i + 1 :]:
            union = tokens_i | tokens_j
            similarity = len(tokens_i & tokens_j) / len(union) if union else 1.0
            min_similarity = min(min_similarity, similarity)
    changed = min_similarity < 0.5
    label = "换装" if changed else "同套穿搭"
    frames = sorted(frame_idx for frame_idx, _tokens in valid)
    support_ratio = len(frames) / ok_frames if ok_frames else 0.0
    support_factor = 0.6 + 0.4 * support_ratio
    signal = (1.0 - min_similarity) if changed else min_similarity
    base = 0.7 if changed else 0.8
    confidence = round(max(0.0, min(1.0, (base * 0.7 + 0.3 * signal) * support_factor)), 4)
    detail: dict[str, Any] = {
        "name": label,
        "category": "outfit_change",
        "confidence": confidence,
        "frames": frames,
        "support": len(frames),
        "support_ratio": round(support_ratio, 4),
        "derived": True,
        "outfit_similarity": round(min_similarity, 4),
    }
    return label, detail


async def _verify_video_frame_tags(
    frames: list[tuple[int, str, dict]],
    model_cfg: dict,
    used_model: str,
    inspiration_id: str,
) -> list[tuple[int, str, dict]]:
    """视频多帧高风险二次验证：按风险分组选代表帧调用一次，组内共享同一判定。

    - 袜类：按帧内「高风险袜类集合」签名分组（如黑色过膝袜 vs 白色大腿袜分开），
      每组只挑首个帧作为代表调用一次定向验证，再把同一判定应用到组内所有帧，
      避免逐帧重复调用与同一视频内结论不一致；
    - 腿部姿态：按预测姿态风险签名分组（如二郎腿 vs 单膝交错侧蹲分开），每组选
      代表帧验证一次并共享判定；判定缺失（裁剪/调用/解析失败）按保守口径清空该组
      腿部姿态标签；
    - 无高风险帧不产生额外模型调用；任一验证器出现未预期异常时沿用该组第一轮
      结果，不阻断整段视频分析。
    """
    if not frames:
        return []
    verified = list(frames)

    try:
        from app.services.ai_service.sock_verify import (
            apply_sock_verdict,
            find_risky_sock_types,
            request_sock_verdict,
        )
    except Exception as exc:  # noqa: BLE001 —— 验证器故障不能阻断分析主流程
        logger.exception("加载袜类验证器失败，沿用第一轮结果: %s", exc)
    else:
        sock_groups: dict[tuple[str, ...], list[int]] = {}
        for position, (_idx, _path, tags_data) in enumerate(verified):
            try:
                risky = find_risky_sock_types(tags_data)
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "视频袜类风险识别异常（沿用第一轮结果）%s: %s",
                    inspiration_id,
                    exc,
                )
                continue
            if risky:
                signature = tuple(sorted(set(risky)))
                sock_groups.setdefault(signature, []).append(position)
        for signature, positions in sock_groups.items():
            rep_idx, rep_path, _rep_data = verified[positions[0]]
            try:
                verdict = await request_sock_verdict(
                    rep_path, model_cfg, used_model, f"{inspiration_id}#f{rep_idx}"
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "视频袜类二次验证异常，沿用第一轮结果 %s: %s",
                    inspiration_id,
                    exc,
                )
                continue
            logger.info(
                "视频袜类二次验证: 代表帧=%s 组=%s 命中=%s 帧 → 判定=%s",
                rep_idx,
                signature,
                len(positions),
                verdict,
            )
            for position in positions:
                idx, path, data = verified[position]
                verified[position] = (
                    idx,
                    path,
                    apply_sock_verdict(data, verdict, inspiration_id),
                )

    try:
        from app.services.ai_service.leg_posture_verify import (
            apply_leg_posture_verdict,
            leg_posture_risk_signature,
            needs_leg_posture_verification,
            request_leg_posture_verdict,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("加载腿部姿态验证器失败，沿用第一轮结果: %s", exc)
    else:
        leg_groups: dict[tuple[str, ...], list[int]] = {}
        for position, (_idx, _path, tags_data) in enumerate(verified):
            try:
                if needs_leg_posture_verification(tags_data):
                    signature = leg_posture_risk_signature(tags_data)
                    leg_groups.setdefault(signature, []).append(position)
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "视频腿部姿态风险识别异常（沿用第一轮结果）%s: %s",
                    inspiration_id,
                    exc,
                )
        for signature, leg_positions in leg_groups.items():
            rep_idx, rep_path, _rep_data = verified[leg_positions[0]]
            try:
                verdict = await request_leg_posture_verdict(
                    rep_path, model_cfg, used_model, f"{inspiration_id}#f{rep_idx}"
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "视频腿部姿态二次验证异常，沿用第一轮结果 %s: %s",
                    inspiration_id,
                    exc,
                )
                continue
            logger.info(
                "视频腿部姿态二次验证: 代表帧=%s 组=%s 命中=%s 帧 → 判定=%s",
                rep_idx,
                signature,
                len(leg_positions),
                verdict,
            )
            for position in leg_positions:
                idx, path, data = verified[position]
                verified[position] = (
                    idx,
                    path,
                    apply_leg_posture_verdict(data, verdict),
                )
    return verified


async def analyze_video_detail(
    db: AsyncSession,
    inspiration_id: str,
    frame_paths: list[str],
    model_name: str | None = None,
    prompt: str | None = None,
    apply_tags: bool = True,
    prompt_id: int | None = None,
    prompt_name: str | None = None,
) -> AnalysisOutcome:
    """多帧融合分析视频素材：逐帧调用视觉模型，标签按帧支持率加权融合后一次性落库。

    融合语义（与单图分析「先清后写」语义对齐）：
    - Prompt：每帧调用使用 ``基础 Prompt + settings.video_analysis_prompt_suffix``，
      但日志 ``prompt_version`` 仍按基础 Prompt 哈希记录（兼容组合分析/重试的既有
      Prompt 版本匹配），后缀内容版本写入融合摘要 ``prompt_suffix_version``；
    - 标签：逐帧提取 (名称, 类别, 置信度)，同名标签按命中支持率加权置信度、
      类别按加权票数决定（详见 :func:`_merge_video_frame_tags`）；
      全部帧融合完成后**一次性**清旧写新——不能逐帧调 save_tags（其先清
      后写语义会导致后一帧覆盖前一帧的标签）；
    - 高风险二次验证：袜类/腿部姿态不逐帧调用，而是按风险分组选代表帧验证一次，
      同组帧共享判定（详见 :func:`_verify_video_frame_tags`）；
    - 主色调：按帧聚合（前 3 色按名次加权累计 + 出现帧数排序取前 3），而非取首个
      有值帧；换装片段各段主色都参与权重竞争；
    - 日志：整个视频只写一条分析日志（raw_response 按帧拼接并在末尾追加
      ``[融合摘要]`` JSON，含每标签命中帧/支持率/后缀版本/聚合主色；processing_time 为
      全部帧总耗时），快照记录融合后的标签集合。

    参数:
        db: 数据库会话
        inspiration_id: 素材 UUID（必须是视频素材，帧由调用方提取）
        frame_paths: 关键帧相对路径列表（相对 storage_root，时间序）
        model_name: 视觉模型名（缺省用全局默认，多模型组合分析时传入）
        prompt: 分析 Prompt 文本（缺省用该模型当前配置的 Prompt）
        apply_tags: 是否把融合标签写入素材；False 时只写日志与快照
        prompt_id / prompt_name: 本次实际使用的提示词模板 id 与名称快照；
            缺省时按 prompt 文本与模型当前绑定反查

    返回:
        :class:`AnalysisOutcome`：至少一帧解析成功即 ``success``；``empty_payload`` 表示
        帧都解析成功但一条标签都没得到（无穿搭内容）。视频不做自动删除（仅图片删）。

    取消语义：任意时刻收到 ``asyncio.CancelledError`` 都会回滚并原样上抛，
    且不写成功日志（避免取消后留下 error=None 的假成功记录）。
    """
    used_model = model_name or settings.ollama_vision_model
    used_prompt = prompt or get_model_prompt(used_model)
    if prompt_id is None and prompt_name is None:
        context_meta = get_analysis_prompt_metadata()
        if context_meta is not None:
            prompt_id, prompt_name = context_meta
        else:
            prompt_meta = resolve_prompt_metadata(used_model, used_prompt)
            prompt_id = prompt_meta.get("prompt_id")
            prompt_name = prompt_meta.get("prompt_name")
    video_prompt = _video_prompt_with_suffix(used_prompt)
    if not frame_paths:
        message = "视频无可用关键帧"
        logger.warning("视频分析无可用关键帧: %s", inspiration_id)
        await write_unavailable_log(
            inspiration_id,
            message,
            model_name=used_model,
            prompt=used_prompt,
            apply_tags=apply_tags,
            prompt_id=prompt_id,
            prompt_name=prompt_name,
        )
        return AnalysisOutcome(success=False, error=message)

    start_time = time.time()
    model_cfg = get_model_config(used_model)

    fused: dict[str, tuple[str, float]] = {}
    tags_data_list: list[dict] = []  # 经二次验证后的各帧解析结果（主色调/标签融合）
    frame_tag_batches: list[tuple[int, list[tuple[str, str, float]]]] = []
    frame_records: list[tuple[int, str, dict]] = []  # (帧序号, 帧路径, 原始解析结果)
    frame_entries: list[dict[str, Any]] = []  # 所有帧（含失败帧）的有序处理记录
    video_frame_snapshot: dict[str, Any] | None = None
    outfit_change_label: str | None = None
    aggregated_colors: list[str] = []
    raw_parts: list[str] = []  # 各帧原始输出（日志留痕）
    frame_errors: list[str] = []
    ok_frames = 0
    error_msg: str | None = None
    empty_payload = False
    success = False
    cancelled = False
    color_prefixes = await color_prefixes_for_db(db)
    try:
        for idx, frame_rel in enumerate(frame_paths, start=1):
            try:
                image_data, file_size_mb = await _read_image_base64(frame_rel)
                raw_response = await _call_ollama_vision(
                    image_data,
                    video_prompt,
                    model_cfg,
                    file_size_mb,
                    f"{inspiration_id}#f{idx}",
                    used_model,
                )
                tags_data = parse_analysis_response(raw_response)
                if not tags_data:
                    frame_errors.append(f"第 {idx} 帧: AI 响应无法解析为 JSON")
                    frame_entries.append(
                        {
                            "frame_index": idx,
                            "frame_path": frame_rel,
                            "success": False,
                            "error": "AI 响应无法解析为 JSON",
                        }
                    )
                    logger.warning(f"视频第 {idx}/{len(frame_paths)} 帧解析失败 {inspiration_id}")
                    continue
                ok_frames += 1
                raw_parts.append(f"[帧 {idx}] {raw_response}")
                frame_entries.append(
                    {
                        "frame_index": idx,
                        "frame_path": frame_rel,
                        "success": True,
                        "error": None,
                    }
                )
                # 二次验证延后到全部帧解析完成：按风险分组只验证代表帧（避免逐帧调用
                # 与帧间结论不一致），且 raw_parts 始终保留模型原始输出。
                frame_records.append((idx, frame_rel, tags_data))
            except Exception as e:
                frame_errors.append(f"第 {idx} 帧: {e}")
                frame_entries.append(
                    {
                        "frame_index": idx,
                        "frame_path": frame_rel,
                        "success": False,
                        "error": str(e),
                    }
                )
                logger.warning(f"视频第 {idx}/{len(frame_paths)} 帧分析失败 {inspiration_id}: {e}")

        verified_frames = await _verify_video_frame_tags(frame_records, model_cfg, used_model, inspiration_id)
        tags_data_list = [data for _idx, _path, data in verified_frames]
        frame_tag_batches = [
            (idx, list(iter_extracted_tags(data, color_prefixes=color_prefixes)))
            for idx, _path, data in verified_frames
        ]
        verified_by_index = {idx: data for idx, _path, data in verified_frames}
        keyframes_fingerprint: dict[str, Any] | None = None
        try:
            from app.services import video_service

            frame_timestamps, video_duration = await asyncio.to_thread(
                video_service.get_analysis_frame_timings, inspiration_id, frame_paths
            )
            keyframes_fingerprint = await asyncio.to_thread(
                video_service.get_keyframes_fingerprint, inspiration_id
            )
        except Exception as exc:  # noqa: BLE001 —— 元数据读取失败降级为无时间戳
            logger.debug("读取帧时间戳元数据失败（按未知时间戳继续）%s: %s", inspiration_id, exc)
            frame_timestamps, video_duration = [None] * len(frame_paths), None
        snapshot_frames: list[dict[str, Any]] = []
        for entry in frame_entries:
            idx = int(entry["frame_index"])
            data = verified_by_index.get(idx) if entry["success"] else None
            frame_tags: list[dict[str, Any]] = []
            if isinstance(data, dict):
                deduped: dict[str, tuple[str, float]] = {}
                for name, category, confidence in iter_extracted_tags(data, color_prefixes=color_prefixes):
                    previous = deduped.get(name)
                    if previous is None or confidence > previous[1]:
                        deduped[name] = (category, float(confidence))
                frame_tags = [
                    {
                        "name": name,
                        "category": category,
                        "confidence": round(confidence, 4),
                    }
                    for name, (category, confidence) in deduped.items()
                ]
            timestamp = frame_timestamps[idx - 1] if 0 <= idx - 1 < len(frame_timestamps) else None
            snapshot_frames.append(
                {
                    "frame_index": idx,
                    "frame_path": entry["frame_path"],
                    "frame_name": Path(entry["frame_path"]).name,
                    "timestamp_seconds": timestamp,
                    "success": bool(entry["success"] and isinstance(data, dict)),
                    "error": entry["error"],
                    "tags": frame_tags,
                }
            )
        video_frame_snapshot = {
            "version": 1,
            "duration_seconds": video_duration,
            "keyframes_fingerprint": keyframes_fingerprint,
            "frames": snapshot_frames,
        }
        aggregated_colors = _aggregate_video_dominant_colors(
            [_clean_dominant_colors(data) for data in tags_data_list]
        )
        fused, tag_merge_details = _merge_video_frame_tags(
            frame_tag_batches,
            ok_frames=ok_frames,
            min_frame_support=getattr(settings, "video_tag_min_frame_support", 1),
        )
        outfit_change_label, outfit_change_detail = _derive_video_outfit_change(
            frame_tag_batches,
            ok_frames=ok_frames,
            min_frame_support=getattr(settings, "video_tag_min_frame_support", 1),
            color_prefixes=color_prefixes,
        )
        if outfit_change_label and outfit_change_detail:
            fused[outfit_change_label] = (
                outfit_change_detail["category"],
                outfit_change_detail["confidence"],
            )
            tag_merge_details.append(outfit_change_detail)
        suffix_text = (getattr(settings, "video_analysis_prompt_suffix", "") or "").strip()
        if raw_parts:
            merge_summary = {
                "ok_frames": ok_frames,
                "total_frames": len(frame_paths),
                "frame_errors": frame_errors,
                "prompt_suffix_version": _prompt_version(suffix_text),
                "min_frame_support": getattr(settings, "video_tag_min_frame_support", 1),
                "dominant_colors": aggregated_colors,
                "outfit_change": outfit_change_label,
                "tags": tag_merge_details,
            }
            raw_parts.append("[融合摘要] " + json.dumps(merge_summary, ensure_ascii=False))

        # 判定整体成败：至少一帧解析出结果即视为成功。
        # 「帧都解析成功但一条标签都没有」= 模型判定没有穿搭内容（短视频的封面帧、
        # 纯环境镜头），属正确回答而不是失败——记成功 + 0 标签，让它离开「未分析」。
        empty_payload = ok_frames > 0 and not fused
        if ok_frames == 0:
            error_msg = "视频全部关键帧分析失败：" + ("；".join(frame_errors[:3]) or "未知错误")
            empty_payload = False
        elif empty_payload:
            # 和图片路径对齐：只有所有帧都是「合法但全空」才算无穿搭内容；
            # 帧有标签但全部被规则过滤掉，是失败，不能静默离开未分析队列。
            has_raw_content = any(not is_empty_tag_payload(data) for data in tags_data_list)
            if has_raw_content:
                error_msg = "视频关键帧未提取到任何有效标签"
                empty_payload = False
            else:
                logger.info(f"视频分析结果无穿搭内容（{ok_frames} 帧均无标签）: {inspiration_id}")

        success = error_msg is None

        if success:
            if apply_tags:
                # 先清后写一次（与 save_tags 的「重新分析」语义一致），同名标签
                # 已按帧融合去重，link_tag 内部还会处理并发与置信度更新
                await clear_ai_tags(db, inspiration_id)
                for name, (category, confidence) in fused.items():
                    tag = await get_or_create_tag(db, name, category, "ai_generated")
                    await link_tag(db, inspiration_id, tag.id, confidence=confidence)
                # 主色调：跨帧名次加权聚合（与标签合并同受 apply_tags 控制，
                # 组合分析 apply_tags=False 时不得改素材主色调）。
                if aggregated_colors:
                    await _set_dominant_colors(db, inspiration_id, aggregated_colors)
            else:
                # 不应用模式也要确保标签存在于 tags 表，否则快照 resolve_tag_ids
                # 查不到新标签，组合分析的视频快照会静默缺失。
                for name, (category, _confidence) in fused.items():
                    await get_or_create_tag(db, name, category, "ai_generated")

        await db.commit()

        if success and apply_tags:
            try:
                from app.services.vector_service import rebuild_inspiration_vectors

                await rebuild_inspiration_vectors(db, inspiration_id)
            except Exception as vec_err:
                logger.warning(f"视频分析完成后重建向量失败（忽略）{inspiration_id}: {vec_err}")
                try:
                    await db.rollback()
                except Exception as rollback_err:
                    logger.debug(
                        "analyze_video_detail 向量失败后回滚异常（预期降级）：%s",
                        rollback_err,
                    )
    except asyncio.CancelledError:
        # 取消/超时打断：回滚并跳过日志，绝不落 error=None 的假成功记录
        cancelled = True
        success = False
        empty_payload = False
        error_msg = None
        try:
            await db.rollback()
        except Exception as exc:
            logger.debug("analyze_video_detail 取消后回滚异常（预期降级）：%s", exc)
        logger.info("视频分析被取消 %s（不写成功日志）", inspiration_id)
        raise
    except Exception as e:
        error_msg = error_msg or str(e)
        success = False
        empty_payload = False
        logger.exception(f"视频分析落库失败 {inspiration_id}: {e}")
        try:
            await db.rollback()
        except Exception as exc:
            logger.debug("analyze_video_detail: 忽略异常（预期降级）：%s", exc)

    extracted = [(name, cat, conf) for name, (cat, conf) in fused.items()]
    if not cancelled:
        processing_time = int((time.time() - start_time) * 1000)
        logged = await _write_analysis_log(
            db,
            inspiration_id,
            used_prompt,
            "\n----\n".join(raw_parts) if raw_parts else None,
            error_msg,
            processing_time,
            extracted,
            model_name=used_model,
            apply_tags=apply_tags,
            frame_details=video_frame_snapshot,
            prompt_id=prompt_id,
            prompt_name=prompt_name,
        )
        if not logged:
            success = False
            empty_payload = False
            if not error_msg:
                error_msg = "分析日志写入失败（数据库写入异常，任务可重试）"
    logger.info(
        f"视频多帧分析完成 {inspiration_id}: {ok_frames}/{len(frame_paths)} 帧有效，"
        f"融合标签 {len(extracted)} 个，成功={success}"
    )
    return AnalysisOutcome(
        success=success,
        empty_payload=empty_payload and success,
        error=error_msg,
    )


async def analyze_video(
    db: AsyncSession,
    inspiration_id: str,
    frame_paths: list[str],
    model_name: str | None = None,
    prompt: str | None = None,
    apply_tags: bool = True,
    prompt_id: int | None = None,
    prompt_name: str | None = None,
) -> bool:
    """多帧融合分析视频，返回是否成功（保留既有布尔契约）。

    细节见 :func:`analyze_video_detail`。
    """
    outcome = await analyze_video_detail(
        db,
        inspiration_id,
        frame_paths,
        model_name=model_name,
        prompt=prompt,
        apply_tags=apply_tags,
        prompt_id=prompt_id,
        prompt_name=prompt_name,
    )
    return bool(outcome)


def _http_error_message(status: int, detail: str, file_size_mb: float, model_name: str | None = None) -> str:
    """将 Ollama HTTP 错误转为人可读的中文消息。"""
    used_model = model_name or settings.ollama_vision_model
    if status == 400:
        if "image" in detail.lower() or "vision" in detail.lower():
            return f"图片格式不支持或模型不支持视觉功能 ({detail})"
        if file_size_mb > 5:
            return f"图片过大 ({file_size_mb:.1f}MB) 导致请求被拒绝。请尝试压缩图片到 5MB 以下。"
        if "context" in detail.lower() or "token" in detail.lower():
            return f"图片太大超出模型上下文限制。请使用更小的图片 (当前 {file_size_mb:.1f}MB)。"
        return f"请求参数错误 (400): {detail or '请检查图片格式和大小'}"
    if status == 404:
        return f"模型 '{used_model}' 未安装。请先在模型管理页下载模型。"
    if status == 413:
        return f"图片体积过大 ({file_size_mb:.1f}MB)，超过服务端限制。请压缩图片。"
    if status == 429:
        return "请求过于频繁，请稍后再试。"
    if status == 500:
        return f"Ollama 服务内部错误 (500): {detail or '请检查 Ollama 日志'}。"
    if status == 502 or status == 503:
        return "Ollama 服务暂时不可用，请确认模型已加载且显存充足。"
    return f"Ollama 返回错误 (HTTP {status}): {detail or '未知错误'}"
