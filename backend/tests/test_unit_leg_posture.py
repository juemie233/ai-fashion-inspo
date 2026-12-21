"""腿部姿态新词表/门控/高风险验证的纯函数测试。"""

import pytest

from app.services.ai_service import leg_posture_verify
from app.services.ai_service.leg_posture_verify import (
    VERIFY_PROMPT,
    _parse_verdict,
    derive_verdict_posture,
    filter_leg_posture_by_verdict,
    has_high_risk_leg_tag,
    maybe_verify_leg_posture,
    needs_leg_posture_verification,
)
from app.services.ai_tag_saver import iter_extracted_tags
from app.utils.leg_posture import (
    CANONICAL_POSTURES,
    infer_body_posture,
    normalize_leg_posture,
    pose_allowed_for_body,
)


def _names(data: dict, category: str = "leg_posture") -> list[str]:
    return [name for name, cat, _conf in iter_extracted_tags(data) if cat == category]


def test_default_standing_no_longer_generates_plain_binglong():
    data = {"attributes": ["全身", "站姿"], "leg_posture": ["并拢"]}
    assert _names(data) == ["双腿并拢"]


def test_half_body_visibility_gate_drops_all_leg_tags():
    data = {"attributes": ["半身", "站姿"], "leg_posture": ["并拢", "跷腿"]}
    assert _names(data) == []


def test_new_vocabulary_maps_legacy_synonyms():
    data = {
        "attributes": ["全身", "坐姿"],
        "Leg_Posture": ["跷腿", "交叉腿"],
    }
    # 多个关系词无法判定主次：保守清空（二次裁剪可兜底）
    assert _names(data) == []

    data = {"Leg_Posture": ["交叉腿"]}
    assert _names(data) == ["双腿交叉"]


def test_together_conflicts_with_other_relation():
    data = {"attributes": ["全身"], "leg_posture": ["双腿并拢", "双腿分开"]}
    assert _names(data) == ["双腿分开"]


def test_together_requires_full_body():
    data = {"attributes": ["坐姿"], "leg_posture": ["双腿并拢"]}
    assert _names(data) == []


def test_attribute_aliases_and_full_body_whitelist():
    assert normalize_leg_posture(["双腿并拢"], ["全身照"]) == ["双腿并拢"]
    assert normalize_leg_posture(["双腿并拢"], ["半身照"]) == []
    assert normalize_leg_posture(["踮脚"], []) == []
    assert normalize_leg_posture(["踮脚"], ["全身"]) == ["踮脚"]
    assert normalize_leg_posture(["单腿抬起"], ["半身照"]) == []
    assert normalize_leg_posture(["脚踝交叉"], ["七分身"]) == []
    assert normalize_leg_posture(["屈膝"], []) == ["屈膝"]


def test_string_and_whitespace_inputs_are_safe():
    assert normalize_leg_posture("并拢", " 全身 ") == ["双腿并拢"]
    assert normalize_leg_posture(" 并拢 ", None) == []
    assert normalize_leg_posture(["  "], ["全身"]) == []
    assert normalize_leg_posture([None, 1, "并拢"], ["全身"]) == ["双腿并拢"]


def test_new_aliases_and_identity_removed():
    assert normalize_leg_posture(["翘二郎腿"], ["全身"]) == ["二郎腿"]
    assert normalize_leg_posture(["双脚交叉"], ["全身"]) == ["脚踝交叉"]
    assert normalize_leg_posture(["脚尖点地"], ["全身"]) == ["踮脚"]
    assert normalize_leg_posture(["岔开腿"], ["全身"]) == ["双腿分开"]
    # 单腿伸展语义不明确，不再错误归一成单腿抬起
    assert normalize_leg_posture(["单腿伸展"], ["全身"]) == []


def test_multiple_relations_and_conflict_are_conservative():
    assert normalize_leg_posture(["并拢", "屈膝"], ["全身"]) == ["屈膝"]
    assert normalize_leg_posture(["二郎腿", "双腿交叉"], ["全身"]) == []
    assert normalize_leg_posture(["跷腿", "二郎腿"], ["全身"]) == ["二郎腿"]


def test_verify_parser_and_filter():
    verdict = _parse_verdict(
        '```json\n{"legs_visible":"full","leg_relation":"together",'
        '"is_default_standing":"false","confidence":0.9}\n```'
    )
    assert verdict is not None
    assert verdict["legs_visible"] == "full"
    assert verdict["leg_relation"] == "together"
    assert verdict["is_default_standing"] is False
    assert verdict["confidence"] == pytest.approx(0.9)

    assert _parse_verdict("no json") is None
    assert _parse_verdict('{"legs_visible":"full","leg_relation":"bad","confidence":0.9}') is None

    data = {"leg_posture": ["双腿并拢", "二郎腿"]}
    filtered = filter_leg_posture_by_verdict(
        data,
        {"legs_visible": "full", "leg_relation": "together", "confidence": 0.9},
    )
    # 验证结论为唯一权威：只保留验证确认的「双腿并拢」
    assert filtered["leg_posture"] == ["双腿并拢"]
    # 返回副本，调用方修改不影响原数据
    filtered["leg_posture"].append("修改")
    assert data["leg_posture"] == ["双腿并拢", "二郎腿"]

    filtered = filter_leg_posture_by_verdict(
        data,
        {"legs_visible": "full", "leg_relation": "together", "is_default_standing": True, "confidence": 0.9},
    )
    assert filtered["leg_posture"] == []

    # 低置信度不能保留
    filtered = filter_leg_posture_by_verdict(
        data,
        {"legs_visible": "full", "leg_relation": "together", "confidence": 0.2},
    )
    assert filtered["leg_posture"] == []


def test_detection_handles_legacy_name_and_both_keys():
    assert has_high_risk_leg_tag({"leg_posture": ["并拢"]}) is True
    assert has_high_risk_leg_tag({"leg_posture": ["屈膝"], "Leg_Posture": ["双腿并拢"]}) is True
    assert has_high_risk_leg_tag({"leg_posture": ["交叉腿"]}) is False


def test_filter_handles_both_leg_posture_keys():
    """大小写两个键同时存在时必须都过滤，否则未处理的那个键会让标签复活。"""
    data = {"leg_posture": [], "Leg_Posture": ["并拢"]}
    filtered = filter_leg_posture_by_verdict(
        data,
        {
            "legs_visible": "full",
            "leg_relation": "together",
            "is_default_standing": True,
            "confidence": 0.9,
        },
    )
    assert filtered["leg_posture"] == []
    assert filtered["Leg_Posture"] == []
    # 落库前的统一抽取不应再有「双腿并拢」
    assert _names(filtered) == []


@pytest.mark.asyncio
async def test_maybe_verify_removes_on_crop_failure(monkeypatch):
    async def boom(file_path: str) -> str:
        raise RuntimeError("crop failed")

    monkeypatch.setattr(leg_posture_verify, "_crop_posture_context", boom)
    data = {"attributes": ["全身"], "leg_posture": ["并拢"]}
    result = await maybe_verify_leg_posture("x.jpg", data, {}, "model", "insp")
    assert result["leg_posture"] == []


@pytest.mark.asyncio
async def test_maybe_verify_removes_on_call_failure(monkeypatch):
    async def fake_crop(file_path: str) -> str:
        return "data:image/jpeg;base64,xxx"

    async def boom(*args, **kwargs):
        raise RuntimeError("ollama failed")

    monkeypatch.setattr(leg_posture_verify, "_crop_posture_context", fake_crop)
    monkeypatch.setattr(leg_posture_verify, "_call_ollama_vision", boom)
    data = {"attributes": ["全身"], "leg_posture": ["并拢"]}
    result = await maybe_verify_leg_posture("x.jpg", data, {}, "model", "insp")
    assert result["leg_posture"] == []


@pytest.mark.asyncio
async def test_maybe_verify_keeps_only_with_confident_together(monkeypatch):
    async def fake_crop(file_path: str) -> str:
        return "data:image/jpeg;base64,xxx"

    async def fake_vision(*args, **kwargs) -> str:
        return '{"legs_visible":"full","leg_relation":"together","confidence":0.9}'

    monkeypatch.setattr(leg_posture_verify, "_crop_posture_context", fake_crop)
    monkeypatch.setattr(leg_posture_verify, "_call_ollama_vision", fake_vision)
    data = {"attributes": ["全身"], "leg_posture": ["并拢"]}
    result = await maybe_verify_leg_posture("x.jpg", data, {}, "model", "insp")
    assert result["leg_posture"] == ["双腿并拢"]


@pytest.mark.asyncio
async def test_maybe_verify_skips_vlm_when_rules_already_drop(monkeypatch):
    async def should_not_call(*args, **kwargs):
        raise AssertionError("不应调用 VLM")

    monkeypatch.setattr(leg_posture_verify, "_crop_posture_context", should_not_call)
    data = {"attributes": ["半身"], "leg_posture": ["并拢"]}
    result = await maybe_verify_leg_posture("x.jpg", data, {}, "model", "insp")
    assert result is data


# ── 新增：身体姿态门控 / 单膝交错侧蹲 / 二郎腿硬条件 ──


def test_body_posture_gate_blocks_squat_as_erlangtui():
    """蹲姿/跪姿 + 二郎腿冲突 → 丢弃，不再把单膝交错侧蹲归一成二郎腿。"""
    assert normalize_leg_posture(["二郎腿"], ["全身", "蹲姿"]) == []
    assert normalize_leg_posture(["二郎腿"], ["全身", "跪姿"]) == []
    assert normalize_leg_posture(["二郎腿"], ["全身"], "squatting") == []
    # 明确坐姿才允许二郎腿
    assert normalize_leg_posture(["二郎腿"], ["全身", "坐姿"]) == ["二郎腿"]
    assert infer_body_posture(["全身", "坐姿"]) == "坐姿"
    assert infer_body_posture(["全身"], "kneeling") == "跪姿"
    assert pose_allowed_for_body("二郎腿", "蹲姿") is False
    assert pose_allowed_for_body("二郎腿", "坐姿") is True


def test_single_knee_cross_squat_is_distinct_tag():
    """单膝交错侧蹲是独立标签，不再被别名归一成二郎腿/屈膝。"""
    assert normalize_leg_posture(["单膝交错侧蹲"], ["全身", "蹲姿"]) == ["单膝交错侧蹲"]
    assert normalize_leg_posture(["半跪侧蹲"], ["全身", "跪姿"]) == ["单膝交错侧蹲"]
    assert normalize_leg_posture(["鸭子坐"], ["全身", "坐姿"]) == ["W坐"]
    assert normalize_leg_posture(["4字腿"], ["全身", "坐姿"]) == ["4字腿"]
    # 新细分姿态需要全身；身体姿态矛盾时丢弃
    assert normalize_leg_posture(["单膝交错侧蹲"], ["坐姿"]) == []
    assert normalize_leg_posture(["单膝交错侧蹲"], ["全身", "坐姿"]) == []
    data = {
        "attributes": ["全身", "蹲姿"],
        "body_posture": "蹲姿",
        "leg_posture": ["单膝交错侧蹲"],
    }
    assert _names(data) == ["单膝交错侧蹲"]


def test_parse_evidence_squat_corrects_erlangtui():
    """验证模型先把姿态判成二郎腿，但证据为蹲姿/前膝抬起/后膝着地 → 纠正为单膝交错侧蹲。"""
    verdict = _parse_verdict(
        '{"legs_visible":"full","body_posture":"squatting","hip_supported":"none",'
        '"front_knee_raised":true,"rear_knee_ground":true,'
        '"lower_leg_over_thigh":false,"leg_pose":"二郎腿","confidence":0.9}'
    )
    assert verdict is not None
    assert derive_verdict_posture(verdict) == "单膝交错侧蹲"

    # 明确坐姿 + 坐具支撑 + 小腿叠大腿 → 二郎腿
    sitting = _parse_verdict(
        '{"legs_visible":"full","body_posture":"sitting","hip_supported":"seat",'
        '"front_knee_raised":false,"rear_knee_ground":false,'
        '"lower_leg_over_thigh":true,"leg_pose":"二郎腿","confidence":0.9}'
    )
    assert sitting is not None
    assert derive_verdict_posture(sitting) == "二郎腿"

    # 蹲姿却只给出二郎腿、没有蹲姿证据 → 清空而不是保留二郎腿
    ambiguous = _parse_verdict(
        '{"legs_visible":"full","body_posture":"squatting","hip_supported":"none",'
        '"front_knee_raised":false,"rear_knee_ground":false,'
        '"lower_leg_over_thigh":true,"leg_pose":"二郎腿","confidence":0.9}'
    )
    assert ambiguous is not None
    assert derive_verdict_posture(ambiguous) is None

    # 坐姿不得输出单膝交错侧蹲
    sitting_squat = _parse_verdict(
        '{"legs_visible":"full","body_posture":"sitting","hip_supported":"seat",'
        '"front_knee_raised":true,"rear_knee_ground":true,'
        '"lower_leg_over_thigh":false,"leg_pose":"单膝交错侧蹲","confidence":0.9}'
    )
    assert sitting_squat is not None
    assert derive_verdict_posture(sitting_squat) is None

    # leg_pose 不确定但证据完整指向单膝交错侧蹲 → 仍可推导
    evidence_only = _parse_verdict(
        '{"legs_visible":"full","body_posture":"kneeling","hip_supported":"ground",'
        '"front_knee_raised":true,"rear_knee_ground":true,'
        '"lower_leg_over_thigh":false,"leg_pose":"不确定","confidence":0.9}'
    )
    assert evidence_only is not None
    assert derive_verdict_posture(evidence_only) == "单膝交错侧蹲"


def test_evidence_hard_conditions_match_prompt():
    """二郎腿必须有坐具支撑；单膝交错侧蹲必须有蹲/跪 + 前膝抬起/后膝着地且非坐具。"""
    hip_ground = _parse_verdict(
        '{"legs_visible":"full","body_posture":"sitting","hip_supported":"ground",'
        '"front_knee_raised":false,"rear_knee_ground":false,'
        '"lower_leg_over_thigh":true,"leg_pose":"二郎腿","confidence":0.9}'
    )
    assert hip_ground is not None
    assert derive_verdict_posture(hip_ground) is None

    missing_over_thigh = _parse_verdict(
        '{"legs_visible":"full","body_posture":"sitting","hip_supported":"seat",'
        '"front_knee_raised":false,"rear_knee_ground":false,'
        '"leg_pose":"二郎腿","confidence":0.9}'
    )
    assert missing_over_thigh is not None
    assert derive_verdict_posture(missing_over_thigh) is None

    weak_squat = _parse_verdict(
        '{"legs_visible":"full","body_posture":"squatting","hip_supported":"none",'
        '"front_knee_raised":false,"rear_knee_ground":false,'
        '"lower_leg_over_thigh":false,"leg_pose":"单膝交错侧蹲","confidence":0.9}'
    )
    assert weak_squat is not None
    assert derive_verdict_posture(weak_squat) is None

    seat_squat = _parse_verdict(
        '{"legs_visible":"full","body_posture":"squatting","hip_supported":"seat",'
        '"front_knee_raised":true,"rear_knee_ground":true,'
        '"lower_leg_over_thigh":false,"leg_pose":"单膝交错侧蹲","confidence":0.9}'
    )
    assert seat_squat is not None
    assert derive_verdict_posture(seat_squat) is None


def test_filter_replaces_erlangtui_with_single_knee_squat():
    data = {"attributes": ["全身", "蹲姿"], "leg_posture": ["二郎腿"]}
    verdict = _parse_verdict(
        '{"legs_visible":"full","body_posture":"squatting","hip_supported":"none",'
        '"front_knee_raised":true,"rear_knee_ground":true,'
        '"lower_leg_over_thigh":false,"leg_pose":"二郎腿","confidence":0.9}'
    )
    result = filter_leg_posture_by_verdict(data, verdict)
    assert result["leg_posture"] == ["单膝交错侧蹲"]
    assert data["leg_posture"] == ["二郎腿"]  # 不修改入参


def test_verification_updates_stale_posture_attr_so_corrected_tag_survives():
    """第一轮把姿态写成坐姿+二郎腿；验证纠正为蹲姿后，落库归一化不能把修正标签丢掉。"""
    data = {"attributes": ["全身", "坐姿"], "leg_posture": ["二郎腿"]}
    verdict = _parse_verdict(
        '{"legs_visible":"full","body_posture":"squatting","hip_supported":"none",'
        '"front_knee_raised":true,"rear_knee_ground":true,'
        '"lower_leg_over_thigh":false,"leg_pose":"二郎腿","confidence":0.9}'
    )
    result = filter_leg_posture_by_verdict(data, verdict)
    assert result["leg_posture"] == ["单膝交错侧蹲"]
    assert result["body_posture"] == "蹲姿"
    assert "坐姿" not in result["attributes"]
    assert _names(result) == ["单膝交错侧蹲"]
    # 原数据不被修改
    assert data["attributes"] == ["全身", "坐姿"]


def test_uncertain_verdict_clears_leg_posture_without_dropping_body_attr():
    """验证不确认姿态时只清空腿部姿态，保留第一轮可用的身体姿态属性。"""
    data = {"attributes": ["全身", "坐姿"], "leg_posture": ["二郎腿"]}
    verdict = _parse_verdict(
        '{"legs_visible":"full","body_posture":"sitting","hip_supported":"seat",'
        '"front_knee_raised":false,"rear_knee_ground":false,'
        '"lower_leg_over_thigh":false,"leg_pose":"不确定","confidence":0.9}'
    )
    assert verdict is not None
    result = filter_leg_posture_by_verdict(data, verdict)
    assert result["leg_posture"] == []
    assert "坐姿" in result["attributes"]


def test_verify_prompt_lists_all_canonical_poses():
    """二次验证提示词必须覆盖全部规范腿姿，避免新增词表后验证端无法选择。"""
    missing = sorted(pose for pose in CANONICAL_POSTURES if pose not in VERIFY_PROMPT)
    assert missing == []


def test_needs_verification_covers_erlangtui_and_squat_pose():
    """旧门控只校验双腿并拢；现在二郎腿/单膝交错侧蹲等也会触发二次校验。"""
    assert needs_leg_posture_verification(
        {"attributes": ["全身", "坐姿"], "leg_posture": ["二郎腿"]}
    )
    assert needs_leg_posture_verification(
        {"attributes": ["全身", "蹲姿"], "leg_posture": ["单膝交错侧蹲"]}
    )
    assert not needs_leg_posture_verification(
        {"attributes": ["半身", "坐姿"], "leg_posture": ["二郎腿"]}
    )
