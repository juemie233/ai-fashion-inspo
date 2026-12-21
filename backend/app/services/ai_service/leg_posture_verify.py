"""腿部姿态二次验证：整图上下文 + 证据清单 + 代码侧结论。

历史审计结论：泛化的 `并拢` 最容易被模型按“常见站姿”联想出来。``双腿并拢``
已改为**仅人工维护**、不再由 AI prompt 自动输出；本验证仍兼容历史数据。

2026-12-21 扩展：
- 触发范围不再只限 `双腿并拢`，所有规范腿部姿态（尤其二郎腿/交叉/蹲跪姿）
  都进入验证，避免「单膝交错侧蹲」被第一轮误判成二郎腿后无人纠正；
- 送验证的图片改为**整图上下文**（保留椅子/地面/臀部支撑信息），不再只裁
  底部 60%——坐姿与蹲姿的判别必须看到臀部是否坐在坐具上；
- 校验模型输出证据字段（身体姿态/坐具支撑/前膝抬起/后膝着地/小腿叠大腿），
  由代码硬规则推导姿态：二郎腿必须坐姿+臀部有支撑+小腿叠大腿；蹲/跪姿即使
  两腿交错也只能判「单膝交错侧蹲」或清空，绝不判二郎腿；
- 证据不足/裁剪/调用/解析失败 → 删除该腿部姿态标签（保守，不保留错误标签）。
"""

from __future__ import annotations

import json
from typing import Any

from app.services.ai_service.analyze import _call_ollama_vision
from app.services.ai_service.common import logger
from app.services.ai_service.sock_verify import _crop_full_image
from app.utils.leg_posture import (
    CANONICAL_POSTURES,
    LEGACY_ALIASES,
    TOGETHER_TAG as LEG_POSTURE_TAG,
    VISIBILITY_BLOCKING_ATTRS,
    canonical_pose_names,
    map_body_posture,
    normalize_attributes,
    pose_allowed_for_body,
)

_LEG_KEYS = ("leg_posture", "Leg_Posture")
_CONFIDENCE_MIN = 0.6
# 旧版 leg_relation 枚举（历史日志/旧测试兼容）
_VALID_RELATIONS = {
    "none",
    "together",
    "crossed",
    "apart",
    "one_leg_raised",
    "tiptoe",
    "bent",
    "other",
}
_BODY_ENUM = {
    "standing",
    "sitting",
    "squatting",
    "kneeling",
    "lying",
    "dynamic",
    "uncertain",
}
_ZH_TO_BODY_ENUM = {
    "站姿": "standing",
    "坐姿": "sitting",
    "蹲姿": "squatting",
    "跪姿": "kneeling",
    "躺卧": "lying",
    "动态": "dynamic",
}
_BODY_ENUM_TO_ZH = {value: key for key, value in _ZH_TO_BODY_ENUM.items()}
_HIP_SUPPORT_VALUES = {"seat", "ground", "none", "uncertain"}
_HIP_SUPPORT_ALIASES = {
    "seat": "seat",
    "chair": "seat",
    "椅子": "seat",
    "坐具": "seat",
    "沙发": "seat",
    "台阶": "seat",
    "ground": "ground",
    "floor": "ground",
    "地面": "ground",
    "none": "none",
    "无": "none",
    "没有": "none",
    "uncertain": "uncertain",
    "不确定": "uncertain",
}
_LEGACY_RELATION_TO_POSE = {
    "together": LEG_POSTURE_TAG,
    "crossed": "双腿交叉",
    "apart": "双腿分开",
    "one_leg_raised": "单腿抬起",
    "tiptoe": "踮脚",
    "bent": "屈膝",
}
_LEGACY_POSE_ALIASES = {
    "together": LEG_POSTURE_TAG,
    "crossed": "双腿交叉",
    "apart": "双腿分开",
    "one_leg_raised": "单腿抬起",
    "tiptoe": "踮脚",
    "bent": "屈膝",
    "other": "none",
}
# 所有规范姿态都进入二次验证；无姿态标签的帧不触发额外模型调用
VERIFY_TRIGGER_TAGS = frozenset(CANONICAL_POSTURES)

VERIFY_PROMPT = (
    "这是同一套穿搭的全身或腿部验证图。先判断身体姿态与支撑，再判断腿部关系；"
    "只根据图中可见证据输出一个 JSON 对象，不要其他文字：\n"
    '{"legs_visible":"none|partial|full",'
    '"body_posture":"standing|sitting|squatting|kneeling|lying|dynamic|uncertain",'
    '"hip_supported":"seat|ground|none|uncertain",'
    '"front_knee_raised":false,'
    '"rear_knee_ground":false,'
    '"lower_leg_over_thigh":false,'
    '"leg_pose":"none|不确定|单膝交错侧蹲|前后错位蹲|并腿全蹲|分腿宽蹲|'
    '单膝点地半跪|双膝正跪|双膝侧跪|W坐|抱膝蹲|弓步蹲|二郎腿|脚踝叠腿|斜叠腿|'
    '4字腿|全盘腿|半盘腿|日式正坐|双腿并拢正坐|双腿并拢侧坐|抱膝坐|长坐|'
    '一屈一伸坐|高脚凳悬空坐|开腿坐|前交叉腿|后交叉腿|并腿直立|自然重心站|'
    '丁字步|小八字|大八字|内八字|外八字|双腿交叉|双腿分开|单腿抬起|踮脚|'
    '屈膝|单腿后勾|一字马|悬空坐姿",'
    '"confidence":0.0}\n'
    "判定规则（严格按可见证据，不要按常见搭配联想）：\n"
    "- 可见性：半身/腰部以上或看不到腿→none；只见大腿/膝盖以上→partial；"
    "双腿双脚基本完整可见→full（full 才输出 leg_pose）。\n"
    "- 先判 body_posture：臀部有椅子/沙发/台阶/床等坐具支撑→sitting；"
    "臀部悬空、双膝深屈或一脚踩地一膝抬起→squatting；至少一膝着地→kneeling；"
    "双脚站立承重→standing；平躺/侧躺/半躺→lying；行走/奔跑/跳跃中→dynamic。\n"
    "- hip_supported：臀部/身体承重靠坐具→seat；靠地面→ground；无支撑→none。\n"
    "- 二郎腿硬条件：必须 body_posture=sitting 且 hip_supported=seat（臀部坐于坐具），"
    "一条腿的小腿/脚踝叠在另一条腿的大腿或膝盖上（lower_leg_over_thigh=true）。"
    "蹲姿/跪姿下两腿交错不是二郎腿，严禁输出二郎腿。\n"
    "- 单膝交错侧蹲：body_posture=squatting/kneeling，前腿屈膝脚掌踩地、"
    "前膝明显抬起（front_knee_raised=true），后腿折叠垫底/后膝着地"
    "（rear_knee_ground=true），臀部无坐具支撑（hip_supported≠seat）。"
    "此时 leg_pose 必须写「单膝交错侧蹲」，不能写二郎腿。\n"
    "- 其他姿态从 leg_pose 候选里选最贴合的一个；证据不足/看不清→"
    "leg_pose=\"不确定\"，confidence 给低值，不要猜。"
)


def _as_leg_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _leg_values(tags_data: dict) -> list:
    """同时取出 snake_case/PascalCase 两个键，避免只看第一个非空键。"""
    if not isinstance(tags_data, dict):
        return []
    values: list = []
    for key in _LEG_KEYS:
        values.extend(_as_leg_list(tags_data.get(key)))
    return values


def _is_together(value: Any) -> bool:
    """按归一化口径判断，兼容历史 `并拢`，而不是只匹配 `双腿并拢`。"""
    text = str(value).strip()
    return text == LEG_POSTURE_TAG or LEGACY_ALIASES.get(text) == LEG_POSTURE_TAG


def has_high_risk_leg_tag(tags_data: dict) -> bool:
    """是否含高风险并拢标签（兼容两个键与历史 `并拢`）。

    该函数保留给日志/历史测试；新的验证门控见 ``needs_leg_posture_verification``。
    """
    return any(_is_together(value) for value in _leg_values(tags_data))


def _load_json_object(raw: str | None) -> dict | None:
    """从文本中找第一个可解析的 JSON 对象，避免贪婪正则在多对象/思考文本上失败。"""
    text = raw or ""
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            obj, _end = decoder.raw_decode(text[index:])
        except (ValueError, TypeError) as exc:
            logger.debug("腿部姿态验证跳过不可解析的 JSON 片段: %s", exc)
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _parse_bool(value: Any) -> bool | None:
    """兼容 bool/0/1/"true"/"false"；不再把字符串形式的布尔值当非法。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "是"}:
            return True
        if lowered in {"false", "0", "no", "否"}:
            return False
    return None


def _parse_confidence(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(0.0, min(1.0, float(value)))
    if isinstance(value, str):
        try:
            return max(0.0, min(1.0, float(value.strip())))
        except ValueError as exc:
            logger.debug("腿部姿态验证 confidence 非法: %s", exc)
            return None
    return None


def _parse_body_posture_enum(value: Any) -> str:
    if value is None:
        return "uncertain"
    raw = str(value).strip()
    if not raw:
        return "uncertain"
    lowered = raw.lower()
    if lowered in _BODY_ENUM:
        return lowered
    if lowered in {"none", ""}:
        return "uncertain"
    zh = map_body_posture(raw)
    return _ZH_TO_BODY_ENUM.get(zh or "", "uncertain")


def _parse_hip_supported(value: Any) -> str:
    if value is None:
        return "uncertain"
    raw = str(value).strip()
    if not raw:
        return "uncertain"
    lowered = raw.lower()
    return _HIP_SUPPORT_ALIASES.get(lowered, _HIP_SUPPORT_ALIASES.get(raw, "uncertain"))


def _normalize_verdict_pose(value: Any) -> str:
    if value is None:
        return "uncertain"
    raw = str(value).strip()
    if not raw:
        return "uncertain"
    lowered = raw.lower()
    if lowered in {"none", "无", "null", "其他", "other"}:
        return "none"
    if raw in {"不确定", "看不清", "unknown", "uncertain"} or lowered in {
        "unknown",
        "uncertain",
    }:
        return "uncertain"
    if lowered in _LEGACY_POSE_ALIASES:
        return _LEGACY_POSE_ALIASES[lowered]
    name = LEGACY_ALIASES.get(raw) or LEGACY_ALIASES.get(lowered) or raw
    if name in CANONICAL_POSTURES:
        return name
    return "uncertain"


def _parse_verdict(raw: str | None) -> dict | None:
    """解析验证 JSON；兼容旧版 leg_relation 字段。非法返回 None。"""
    obj = _load_json_object(raw)
    if obj is None:
        return None
    visible = str(obj.get("legs_visible", "")).strip()
    if visible not in {"none", "partial", "full"}:
        return None
    confidence = _parse_confidence(obj.get("confidence"))
    if confidence is None:
        return None

    new_mode = any(
        key in obj
        for key in (
            "body_posture",
            "hip_supported",
            "front_knee_raised",
            "rear_knee_ground",
            "lower_leg_over_thigh",
            "leg_pose",
        )
    )
    if new_mode:
        return {
            "legs_visible": visible,
            "body_posture": _parse_body_posture_enum(obj.get("body_posture")),
            "hip_supported": _parse_hip_supported(obj.get("hip_supported")),
            "front_knee_raised": _parse_bool(obj.get("front_knee_raised")),
            "rear_knee_ground": _parse_bool(obj.get("rear_knee_ground")),
            "lower_leg_over_thigh": _parse_bool(obj.get("lower_leg_over_thigh")),
            "leg_pose": _normalize_verdict_pose(obj.get("leg_pose")),
            "confidence": confidence,
        }

    # 旧版 leg_relation 格式（历史日志/旧测试兼容）
    relation = str(obj.get("leg_relation", "")).strip()
    if relation not in _VALID_RELATIONS:
        return None
    default = _parse_bool(obj.get("is_default_standing"))
    return {
        "legs_visible": visible,
        "leg_relation": relation,
        "is_default_standing": default,
        "confidence": confidence,
    }


def derive_verdict_posture(verdict: dict | None) -> str | None:
    """由证据/判定字典推导最终唯一腿部姿态；无法确认返回 None（不猜）。"""
    if not isinstance(verdict, dict):
        return None
    confidence = verdict.get("confidence", 0.0)
    if verdict.get("legs_visible") != "full":
        return None
    if not isinstance(confidence, (int, float)) or confidence < _CONFIDENCE_MIN:
        return None

    if "leg_pose" in verdict or "body_posture" in verdict:
        body = verdict.get("body_posture") or "uncertain"
        pose = verdict.get("leg_pose") or "uncertain"
        hip = verdict.get("hip_supported") or "uncertain"
        front_raised = verdict.get("front_knee_raised")
        rear_ground = verdict.get("rear_knee_ground")
        lower_over_thigh = verdict.get("lower_leg_over_thigh")
        body_zh = _BODY_ENUM_TO_ZH.get(body)

        # 错误把蹲/跪姿交错腿标成二郎腿时，优先用蹲跪证据纠正为单膝交错侧蹲
        if pose == "二郎腿":
            if body in ("squatting", "kneeling") and front_raised is True and rear_ground is True:
                return "单膝交错侧蹲"
            if body != "sitting":
                return None
            if hip == "none":
                return None
            if lower_over_thigh is False:
                return None
            return "二郎腿"

        if pose in CANONICAL_POSTURES:
            if pose == "单膝交错侧蹲":
                if body == "sitting":
                    return None
                if body in ("squatting", "kneeling") or (
                    front_raised is True and rear_ground is True
                ):
                    return pose
                return None
            if body_zh and not pose_allowed_for_body(pose, body_zh):
                return None
            return pose

        # leg_pose 为 none/不确定：尝试用结构化证据兜底推导
        if body in ("squatting", "kneeling") and front_raised is True and rear_ground is True:
            return "单膝交错侧蹲"
        if body == "sitting" and lower_over_thigh is True and hip != "none":
            return "二郎腿"
        return None

    relation = verdict.get("leg_relation")
    if relation == "together":
        if verdict.get("is_default_standing") is True:
            return None
        return LEG_POSTURE_TAG
    return _LEGACY_RELATION_TO_POSE.get(str(relation))


def _copy_leg_values(tags_data: dict) -> dict:
    """浅拷贝 dict，但把腿部列表/属性列表也复制，避免调用方修改影响入参。"""
    result = dict(tags_data)
    for key in (*_LEG_KEYS, "attributes"):
        if key in result:
            value = result[key]
            result[key] = list(_as_leg_list(value))
    return result


def _verdict_body_posture_zh(verdict: dict | None, final_pose: str | None) -> str | None:
    """从验证结论取规范中文身体姿态；leg_pose=单膝交错侧蹲 时兜底为蹲姿。"""
    if not isinstance(verdict, dict):
        return None
    if "body_posture" in verdict or "leg_pose" in verdict:
        body = verdict.get("body_posture")
        if isinstance(body, str):
            zh = _BODY_ENUM_TO_ZH.get(body)
            if zh:
                return zh
        if final_pose == "单膝交错侧蹲":
            return "蹲姿"
        return None
    return None


def _set_leg_posture(
    tags_data: dict,
    final_pose: str | None,
    *,
    body_posture_zh: str | None = None,
    full_body_visible: bool = False,
) -> dict:
    """用验证结论替换腿部姿态（两个键都清理，避免未处理键让旧标签复活）。

    若验证结论带出身体姿态/全身可见证据，同步修正 attributes 与 body_posture：
    否则第一轮误判的「坐姿」属性会在落库归一化时把纠正后的「单膝交错侧蹲」
    再次按身体姿态冲突丢掉。
    """
    if not isinstance(tags_data, dict):
        return tags_data
    result = _copy_leg_values(tags_data)
    for key in _LEG_KEYS:
        if key in result:
            result[key] = []
    if final_pose:
        target_key = (
            "leg_posture"
            if ("leg_posture" in result or "Leg_Posture" not in result)
            else "Leg_Posture"
        )
        result[target_key] = [final_pose]

    if body_posture_zh:
        result["body_posture"] = body_posture_zh
        attrs = _as_leg_list(result.get("attributes"))
        new_attrs: list[str] = []
        has_posture_attr = False
        for attr in attrs:
            if not isinstance(attr, str):
                new_attrs.append(attr)
                continue
            name = attr.strip()
            if not name:
                continue
            if map_body_posture(name):
                # 旧的第一轮身体姿态属性可能已被验证推翻，统一替换为验证结论
                has_posture_attr = True
                continue
            new_attrs.append(attr)
        if final_pose and not has_posture_attr:
            new_attrs.append(body_posture_zh)
        elif final_pose:
            new_attrs.append(body_posture_zh)
        result["attributes"] = new_attrs
    if full_body_visible and final_pose:
        attrs = _as_leg_list(result.get("attributes"))
        if not any(
            isinstance(attr, str) and normalize_attributes(attr) & {"全身"}
            for attr in attrs
        ):
            attrs.append("全身")
        result["attributes"] = attrs
    return result


def _remove_together(tags_data: dict) -> dict:
    """删除两个键中的全部并拢写法（保留给历史内部调用）。"""
    result = _copy_leg_values(tags_data)
    for key in _LEG_KEYS:
        if key not in result:
            continue
        values = _as_leg_list(result[key])
        result[key] = [value for value in values if not _is_together(value)]
    return result


def filter_leg_posture_by_verdict(tags_data: dict, verdict: dict) -> dict:
    """按二次验证结论替换腿部姿态（通过/修正/删除，均以验证证据为准）。"""
    final_pose = derive_verdict_posture(verdict)
    return _set_leg_posture(
        tags_data,
        final_pose,
        body_posture_zh=_verdict_body_posture_zh(verdict, final_pose),
        full_body_visible=verdict.get("legs_visible") == "full",
    )


def needs_leg_posture_verification(tags_data: dict) -> bool:
    """规则门控：含任意规范腿部姿态（含旧别名）且非半身/七分取景时触发校验。"""
    if not isinstance(tags_data, dict):
        return False
    attrs = normalize_attributes(tags_data.get("attributes"))
    if attrs & VISIBILITY_BLOCKING_ATTRS:
        return False
    candidates = canonical_pose_names(_leg_values(tags_data))
    return any(name in VERIFY_TRIGGER_TAGS for name in candidates)


def leg_posture_risk_signature(tags_data: dict) -> tuple[str, ...]:
    """视频多帧分组签名：同一预测姿态组共享一次代表帧验证结论。"""
    if not isinstance(tags_data, dict):
        return ()
    return tuple(sorted(set(canonical_pose_names(_leg_values(tags_data)))))


def apply_leg_posture_verdict(tags_data: dict, verdict: dict | None) -> dict:
    """应用腿部姿态验证判定；判定缺失（裁剪/调用/解析失败）按保守口径清空。

    视频多帧分析对同一风险签名选代表帧调用一次 ``request_leg_posture_verdict``，
    再把同一判定应用到组内所有帧，避免逐帧调用与帧间结论不一致。
    """
    if not isinstance(tags_data, dict):
        return tags_data
    if verdict is None:
        return _set_leg_posture(tags_data, None)
    return filter_leg_posture_by_verdict(tags_data, verdict)


async def _crop_posture_context(file_path: str) -> str:
    """姿态验证裁剪：保留整图上下文（坐具/地面/臀部支撑），不只裁腿部。"""
    return await _crop_full_image(file_path)


async def request_leg_posture_verdict(
    file_path: str,
    model_cfg: dict,
    model_name: str,
    inspiration_id: str,
) -> dict | None:
    """跑一次腿部姿态验证并返回解析后的判定；任何失败返回 None。"""
    try:
        crop_data = await _crop_posture_context(file_path)
    except Exception as exc:
        logger.warning(
            "腿部姿态验证裁剪失败，丢弃腿部姿态标签 %s: %s",
            inspiration_id,
            exc,
            exc_info=True,
        )
        return None

    try:
        raw = await _call_ollama_vision(
            crop_data,
            VERIFY_PROMPT,
            model_cfg,
            file_size_mb=0.0,
            inspiration_id=f"{inspiration_id}#leg",
            model_name=model_name,
        )
    except Exception as exc:
        logger.warning(
            "腿部姿态验证调用失败，丢弃腿部姿态标签 %s: %s",
            inspiration_id,
            exc,
            exc_info=True,
        )
        return None

    verdict = _parse_verdict(raw)
    if verdict is None:
        logger.warning(
            "腿部姿态验证无有效判定，丢弃腿部姿态标签 %s: %s",
            inspiration_id,
            (raw or "")[:120],
        )
        return None
    return verdict


async def maybe_verify_leg_posture(
    file_path: str,
    tags_data: dict,
    model_cfg: dict,
    model_name: str,
    inspiration_id: str,
) -> dict:
    """对含规范腿部姿态的解析结果做二次验证；无姿态返回原数据。"""
    if not isinstance(tags_data, dict):
        return tags_data
    if not needs_leg_posture_verification(tags_data):
        return tags_data

    verdict = await request_leg_posture_verdict(
        file_path, model_cfg, model_name, inspiration_id
    )
    result = apply_leg_posture_verdict(tags_data, verdict)
    final_pose = derive_verdict_posture(verdict)
    logger.info(
        "腿部姿态二次验证 %s: verdict=%s → final=%s",
        inspiration_id,
        verdict,
        final_pose,
    )
    return result
