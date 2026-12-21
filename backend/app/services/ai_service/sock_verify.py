"""高风险袜类细分二次验证：腿部放大裁剪 + 证据清单 + 代码侧判定。

背景（数据诊断）：8B 视觉模型在整图分析时经常把「黑色连裤袜」看错成
「黑色过膝袜」（看不清袜口/裆部时按常见搭配联想填空，最热单品「黑色过膝袜」
占产出 24%，远超真实比例）。仅靠提示词防守不根治——模型的视觉判据
（袜口边、裸露大腿、裆部连接）在整图里常不可见。

本模块在对模型输出做**落库前**的二道校验：
- 只对「高风险细分」（过膝袜/大腿袜/长筒袜，与连裤袜最易混淆）触发；
- 用原图**下半身放大裁剪**（腿部是判别信息的主要区域）发给模型一次
  定向提问，要求输出「证据清单」而不是直接猜最终标签；
- 由代码按证据推导最终标签（袜口位置/裸露大腿/连续到腰/裆部相连），
  避免视觉模型在过膝袜与连裤袜之间凭搭配联想二选一；
- 不确定/校验失败时不保留高风险「过膝袜」：深色/肤色连腿袜保守降级为
  「连裤袜」，其它颜色宁可暂时丢弃该袜类单品，避免把错误细分写进标签体系。

验证调用失败不阻断分析，日志 raw_response 始终保留模型原始输出以便追溯，
改写只发生在落库标签上。
"""

import asyncio
import base64
import json
from io import BytesIO

from PIL import Image, ImageOps

from app.config import settings
from app.services.ai_service.common import logger

# 与连裤袜最易混淆的高风险细分（命中才触发二次验证）
RISK_SOCK_MARKERS = ("过膝袜", "大腿袜", "长筒袜")
# 非风险袜类标记（出现则跳过验证，避免把正确的短袜/中筒/堆堆袜也拉去校验）
_SAFE_SOCK_MARKERS = ("中筒袜", "短袜", "及踝袜", "堆堆袜", "踩脚袜", "连裤袜", "吊带袜")

VERDICTS = ("过膝袜", "大腿袜", "长筒袜", "连裤袜", "无袜子", "不确定")
_EVIDENCE_BOOL_KEYS = (
    "boot_shaft_cover",
    "cuff_visible",
    "bare_thigh_above_cuff",
    "continuous_to_waist",
    "crotch_connected",
)
_EVIDENCE_KEYS = (*_EVIDENCE_BOOL_KEYS, "cuff_position", "confidence")
_CUFF_POSITIONS = {"above_knee", "near_hip", "below_knee", "none", "unknown"}
# 深色/肤色连腿袜在证据不足时保守降级为连裤袜（与主 Prompt 的默认规则一致）；
# 其它颜色（如白色过膝袜）证据不足时宁可丢弃袜类单品，避免乱归类。
_FALLBACK_TIGHTS_MARKERS = (
    "黑",
    "深",
    "藏青",
    "藏蓝",
    "酒红",
    "咖",
    "棕",
    "灰",
    "肉色",
    "肤色",
    "裸色",
    "光腿神器",
)

# 定向验证提示词：要求先输出证据字段（袜口/裸露大腿/连续到腰/裆部相连），
# 不再让模型直接猜最终标签；`sock` 仍保留作为综合候选词，由代码结合证据裁决。
VERIFY_PROMPT = (
    "这是同一套穿搭的腿部放大裁剪图（尽量包含腰部/大腿根到脚）。"
    "只根据图中可见证据输出一个 JSON 对象，不要任何其他文字：\n"
    '{"sock":"过膝袜|大腿袜|长筒袜|连裤袜|无袜子|不确定",'
    '"boot_shaft_cover":false,'
    '"cuff_visible":false,'
    '"cuff_position":"above_knee|near_hip|below_knee|none|unknown",'
    '"bare_thigh_above_cuff":false,'
    '"continuous_to_waist":false,'
    '"crotch_connected":false,'
    '"confidence":0.0}\n'
    "判定证据规则（严格按可见证据，不要按常见搭配联想）：\n"
    "- cuff_visible：是否能看到一圈独立袜口边（罗纹/蕾丝/提花收口边）。\n"
    "- cuff_position：袜口在膝盖上方（above_knee）、近大腿根（near_hip）、"
    "膝盖下方（below_knee）还是没有（none）/看不清（unknown）。\n"
    "- bare_thigh_above_cuff：袜口之上是否能直接看到裸露大腿皮肤。\n"
    "- continuous_to_waist：腿部是否从脚一路被同一连续布料包裹到裙摆/画面顶端。\n"
    "- crotch_connected：大腿根/裆部区域两条腿之间是否由同一块连体布料相连。\n"
    "- boot_shaft_cover：腿部是否被长靴/高筒靴的硬质靴筒覆盖（靴筒不是袜子）。\n"
    "- 过膝袜/大腿袜：必须 cuff_visible=true 且 cuff_position=above_knee/near_hip，"
    "同时 bare_thigh_above_cuff=true；大腿袜袜口更靠近大腿根。\n"
    "- 长筒袜：cuff_visible=true 且 cuff_position=below_knee。\n"
    "- 连裤袜：cuff_visible=false，且 continuous_to_waist=true 或 crotch_connected=true。\n"
    "- 无袜子：只有裸露皮肤（光腿），或腿部被长靴/长裤覆盖（boot_shaft_cover=true）。\n"
    "- 任一关键证据看不清/不确定时 sock 填「不确定」，confidence 给低值；"
    "不要为了填满字段猜过膝袜。"
)


def find_risky_sock_types(tags_data: dict) -> list[str]:
    """从解析结果 items 中找出高风险袜类 type 列表（过膝袜/大腿袜/长筒袜）。

    仅命中含「风险细分」且不含「安全袜类」的条目（如「黑色吊带袜」不会误触发；
    「蕾丝过膝袜」命中；「白色堆堆袜」跳过）。
    """
    risky: list[str] = []
    items = tags_data.get("items") if isinstance(tags_data, dict) else None
    if not isinstance(items, list):
        return risky
    for it in items:
        if not isinstance(it, dict):
            continue
        ty = str(it.get("type", ""))
        if any(m in ty for m in RISK_SOCK_MARKERS) and not any(m in ty for m in _SAFE_SOCK_MARKERS):
            risky.append(ty)
    return risky


def _is_risky_sock_type(type_name: str) -> bool:
    return any(m in type_name for m in RISK_SOCK_MARKERS) and not any(
        m in type_name for m in _SAFE_SOCK_MARKERS
    )


def _extract_color_prefix(type_name: str) -> str:
    """从 type 提取颜色前缀（如「黑色过膝袜」→「黑色」），供改写目标词复用。

    取袜类标记词（过膝袜/大腿袜/长筒袜）之前的全部文本作为前缀；
    模型命名惯例是「颜色(+款式) + 袜类词」，前缀即颜色部分。
    """
    idx = len(type_name)
    for marker in RISK_SOCK_MARKERS:
        i = type_name.find(marker)
        if i >= 0 and i < idx:
            idx = i
    return type_name[:idx] if idx > 0 else ""


def _replace_type(orig: str, target: str) -> str:
    """构造改写后的 type：保持颜色前缀 + 目标袜类词（保留特征细节由 features 承载）。"""
    color = _extract_color_prefix(orig)
    return f"{color}{target}" if color else target


def _conservative_fallback_type(type_name: str) -> str | None:
    """证据不足时的保守改写：深色/肤色连腿袜降级为连裤袜，其余返回 None（丢弃）。

    不能原样保留「过膝袜」——它正是第一轮误报率最高的高风险细分。
    """
    color = _extract_color_prefix(type_name)
    if color and any(marker in color for marker in _FALLBACK_TIGHTS_MARKERS):
        return f"{color}连裤袜"
    return None


def _crop_lower_body_sync(
    file_path: str, ratio: float = 0.75, max_side: int = 1024
) -> str:
    """裁剪图片下半身（腿部判别区）并转 JPEG base64；失败抛异常由调用方兜底。

    默认取底部 75%（比旧 60% 多保留腰/髋与裙摆下缘，便于判断裆部是否连体）。
    """
    storage_root = settings.storage_root.resolve()
    full_path = (storage_root / file_path).resolve()
    full_path.relative_to(storage_root)  # 路径穿越防护（与 _read_image_base64 同口径）
    with Image.open(full_path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        w, h = im.size
        # 腿部通常在画面下半部：裁出底部 ratio 高度
        top = int(h * (1.0 - ratio))
        im = im.crop((0, top, w, h))
        # 缩到长边 ≤max_side，控制 token 成本
        scale = min(1.0, max_side / max(im.size))
        if scale < 1.0:
            im = im.resize((int(im.width * scale), int(im.height * scale)))
        buf = BytesIO()
        im.save(buf, "JPEG", quality=92)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


async def _crop_lower_body(
    file_path: str, ratio: float = 0.75, max_side: int = 1024
) -> str:
    """异步裁剪下半身（线程池执行）。"""
    return await asyncio.to_thread(_crop_lower_body_sync, file_path, ratio, max_side)


def _crop_full_image_sync(file_path: str, max_side: int = 1024) -> str:
    """读取整图并等比缩到长边 ≤max_side 转 JPEG base64（姿态验证用，保留坐具/地面上下文）。"""
    storage_root = settings.storage_root.resolve()
    full_path = (storage_root / file_path).resolve()
    full_path.relative_to(storage_root)
    with Image.open(full_path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        scale = min(1.0, max_side / max(im.size))
        if scale < 1.0:
            im = im.resize((int(im.width * scale), int(im.height * scale)))
        buf = BytesIO()
        im.save(buf, "JPEG", quality=92)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


async def _crop_full_image(file_path: str, max_side: int = 1024) -> str:
    """异步整图缩放裁剪（线程池执行）。"""
    return await asyncio.to_thread(_crop_full_image_sync, file_path, max_side)


def _load_json_object(raw: str | None) -> dict | None:
    """从文本中找第一个可解析的 JSON 对象（兼容 markdown 代码块/前后说明文字）。"""
    text = raw or ""
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            obj, _end = decoder.raw_decode(text[index:])
        except (ValueError, TypeError) as exc:
            logger.debug("袜类验证跳过不可解析的 JSON 片段: %s", exc)
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _parse_bool_value(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "是", "有"}:
            return True
        if lowered in {"false", "0", "no", "否", "没有"}:
            return False
    return None


def _parse_confidence(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(0.0, min(1.0, float(value)))
    if isinstance(value, str):
        try:
            return max(0.0, min(1.0, float(value.strip())))
        except ValueError as exc:
            logger.debug("袜类验证置信度无法解析，按缺失处理: %s", exc)
            return None
    return None


def _normalize_cuff_position(value: object) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    lowered = raw.lower()
    if lowered in _CUFF_POSITIONS:
        return lowered
    if "大腿根" in raw or "大腿上" in raw or "近髋" in raw or "近大腿根" in raw:
        return "near_hip"
    if "膝上" in raw or "膝盖上方" in raw:
        return "above_knee"
    if "膝下" in raw or "膝盖下方" in raw or "及膝" in raw:
        return "below_knee"
    if raw in {"无", "没有", "none"}:
        return "none"
    if raw in {"不确定", "unknown", "看不清"}:
        return "unknown"
    return None


def parse_sock_evidence(raw: str | None) -> dict | None:
    """解析袜类验证 JSON 为证据字典；非法输出返回 None。

    兼容仅含 ``{"sock": "..."}`` 的旧格式（无证据字段）；此时只保留 sock。
    """
    obj = _load_json_object(raw)
    if obj is None:
        return None
    raw_sock = obj.get("sock")
    sock = str(raw_sock).strip() if raw_sock is not None else ""
    if sock and sock not in VERDICTS:
        return None
    has_evidence = any(key in obj for key in _EVIDENCE_KEYS)
    if not sock and not has_evidence:
        return None
    result: dict = {"sock": sock if sock in VERDICTS else "不确定"}
    if has_evidence:
        # 即使证据字段值全是 null/无法解析，也要标记「已按证据格式输出」：
        # 否则会被误当成旧格式只含 sock，直接相信 sock 里的过膝袜。
        result["_evidence_present"] = True
    for key in _EVIDENCE_BOOL_KEYS:
        if key in obj:
            parsed = _parse_bool_value(obj.get(key))
            if parsed is not None:
                result[key] = parsed
    if "cuff_position" in obj:
        pos = _normalize_cuff_position(obj.get("cuff_position"))
        if pos is not None:
            result["cuff_position"] = pos
    if "confidence" in obj:
        conf = _parse_confidence(obj.get("confidence"))
        if conf is not None:
            result["confidence"] = conf
    return result


def _has_sock_evidence(payload: dict) -> bool:
    return payload.get("_evidence_present") is True or any(
        key in payload for key in _EVIDENCE_KEYS
    )


def derive_sock_verdict(payload: dict) -> str | None:
    """根据证据字段推导最终袜类判定（代码规则优先于模型综合猜测）。"""
    sock = payload.get("sock") if payload.get("sock") in VERDICTS else "不确定"
    if not _has_sock_evidence(payload):
        # 旧格式（仅 sock）：保持历史兼容
        return sock if sock in VERDICTS else None

    confidence = payload.get("confidence")
    if isinstance(confidence, (int, float)) and confidence < 0.5:
        return "不确定"

    boot = payload.get("boot_shaft_cover")
    cuff = payload.get("cuff_visible")
    pos = payload.get("cuff_position")
    bare = payload.get("bare_thigh_above_cuff")
    cont = payload.get("continuous_to_waist")
    crotch = payload.get("crotch_connected")

    if boot is True and cuff is not True and cont is not True:
        return "无袜子"
    if cuff is True:
        if pos in ("above_knee", "near_hip"):
            if bare is True:
                if sock == "大腿袜" or pos == "near_hip":
                    return "大腿袜"
                return "过膝袜"
            if cont is True or crotch is True:
                return "连裤袜"
            return "不确定"
        if pos == "below_knee":
            return "长筒袜"
        return "不确定"
    # cuff_visible 为 false / 缺失：没有独立袜口证据，不能被 sock 的过膝袜带入歧途
    if cont is True or crotch is True:
        return "连裤袜"
    # 新证据格式下，连裤袜/长筒袜同样必须有对应证据（连续到腰/裆部相连
    # 或膝下独立袜口）；仅凭 sock 字段不能直接保留高风险袜类细分。
    if sock in {"连裤袜", "长筒袜"} and cuff is not True:
        return "不确定"
    if sock == "无袜子":
        return "无袜子"
    return "不确定"


def _parse_verdict(raw: str) -> str | None:
    """解析定向验证答案并推导判定词；兼容旧格式（仅 sock 字段）。

    证据字段存在时不再直接相信 sock 里的「过膝袜/大腿袜」，而按证据推导；
    旧格式 ``{"sock":"连裤袜"}`` 仍原样返回（属性测试与旧调用方兼容）。
    """
    payload = parse_sock_evidence(raw)
    if payload is None:
        return None
    return derive_sock_verdict(payload)


async def request_sock_verdict(
    file_path: str,
    model_cfg: dict,
    model_name: str,
    inspiration_id: str,
) -> str | None:
    """跑一次袜类定向验证并返回判定词；裁剪/调用/解析失败返回 None。

    视频多帧分析对同一风险签名只选代表帧调用一次本函数，再把判定应用到
    同组所有帧（见 ``analyze._verify_video_frame_tags``），避免逐帧重复调用
    与帧间结论不一致。
    """
    try:
        crop_data = await _crop_lower_body(file_path)
    except Exception as e:
        logger.warning(f"袜类验证裁剪失败（将按保守降级规则处理）{inspiration_id}: {e}")
        return None

    try:
        from app.services.ai_service.analyze import _call_ollama_vision

        raw = await _call_ollama_vision(
            crop_data,
            VERIFY_PROMPT,
            model_cfg,
            0.0,
            f"{inspiration_id}#sock",
            model_name,
        )
    except Exception as e:
        logger.warning(f"袜类验证调用失败（将按保守降级规则处理）{inspiration_id}: {e}")
        return None

    payload = parse_sock_evidence(raw)
    if payload is None:
        logger.info(f"袜类验证无有效判定（将按保守降级规则处理）{inspiration_id}: {raw[:120]}")
        return None
    verdict = derive_sock_verdict(payload)
    logger.info(
        "袜类验证证据 %s: payload=%s → 判定=%s",
        inspiration_id,
        payload,
        verdict,
    )
    return verdict


def apply_sock_verdict(
    tags_data: dict, verdict: str | None, inspiration_id: str = ""
) -> dict:
    """把袜类判定应用到一条解析结果；非 dict / items 异常时原样返回。

    ``verdict`` 为 None 或「不确定」时不再保留高风险过膝袜：按保守规则降级
    （深色/肤色连腿袜 → 连裤袜）或删除该袜类单品（其它颜色）。
    """
    if not isinstance(tags_data, dict):
        return tags_data
    items = tags_data.get("items")
    if not isinstance(items, list):
        return tags_data

    new_items: list[dict] = []
    for it in items:
        if not isinstance(it, dict):
            new_items.append(it)
            continue
        ty = str(it.get("type", ""))
        if not _is_risky_sock_type(ty):
            new_items.append(it)
            continue

        if verdict in ("过膝袜", "大腿袜"):
            marker = verdict
            if marker in ty:
                new_items.append(it)
            else:
                it = dict(it)
                it["type"] = _replace_type(ty, marker)
                new_items.append(it)
        elif verdict == "长筒袜":
            it = dict(it)
            it["type"] = _replace_type(ty, "长筒袜")
            new_items.append(it)
        elif verdict == "连裤袜":
            it = dict(it)
            it["type"] = _replace_type(ty, "连裤袜")
            new_items.append(it)
        elif verdict == "无袜子":
            logger.info(f"袜类验证判定无袜子，删除该单品 {inspiration_id}: {ty}")
            continue
        else:
            # 不确定 / None / 异常：不能原样保留高风险过膝袜
            fallback = _conservative_fallback_type(ty)
            if fallback:
                it = dict(it)
                it["type"] = fallback
                new_items.append(it)
                logger.info(
                    "袜类验证证据不足，保守降级 %s: %s → %s",
                    inspiration_id,
                    ty,
                    fallback,
                )
            else:
                logger.info(
                    "袜类验证证据不足且非深色/肤色，删除高风险单品 %s: %s",
                    inspiration_id,
                    ty,
                )
                continue
    result = dict(tags_data)
    result["items"] = new_items
    return result


async def maybe_verify_socks(
    file_path: str,
    tags_data: dict,
    model_cfg: dict,
    model_name: str,
    inspiration_id: str,
) -> dict:
    """对含高风险袜类的解析结果做二次验证；无风险直接返回原数据。

    改写语义（与证据推导出的判定一一对应）：
    - 过膝袜/大腿袜 → 确认膝上袜口+裸露大腿证据时保留/改写为该细分；
    - 长筒袜 → 改写为「{颜色}长筒袜」（膝下筒袜）；
    - 连裤袜 → 改写为「{颜色}连裤袜」（最大收益：过膝袜误报纠正为连裤袜）；
    - 无袜子 → 删除该 item（验证发现根本没穿袜子/只是靴筒）；
    - 不确定 / 解析失败 / 请求异常 → 保守降级：深色/肤色改连裤袜，其它颜色删除。
    """
    risky = find_risky_sock_types(tags_data)
    if not risky:
        return tags_data
    verdict = await request_sock_verdict(
        file_path, model_cfg, model_name, inspiration_id
    )
    logger.info(f"袜类二次验证 {inspiration_id}: 原始={risky} → 判定={verdict}")
    return apply_sock_verdict(tags_data, verdict, inspiration_id)
