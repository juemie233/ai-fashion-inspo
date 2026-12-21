"""腿部姿态二次验证（``ai_service.leg_posture_verify``）纯函数的属性测试。

覆盖布尔/置信度/姿态/坐具证据解析、JSON 提取、判定推导规则（二郎腿硬条件、
蹲跪交错纠正、身体姿态相容）以及应用/清除验证结论时不修改入参。
"""

from __future__ import annotations

import copy
import json

from hypothesis import example, given, strategies as st

from app.services.ai_service import leg_posture_verify as lpv
from app.utils.leg_posture import CANONICAL_POSTURES, TOGETHER_TAG
from property_strategies import json_value

_VALID_POSES = CANONICAL_POSTURES | {"none", "uncertain"}
_BODY_ENUM = tuple(sorted(lpv._BODY_ENUM))
_HIP_VALUES = ("seat", "ground", "none", "uncertain")
_LEG_KEYS = ("leg_posture", "Leg_Posture")
_TAGS_DATA = st.one_of(
    st.none(),
    st.text(max_size=5),
    st.integers(),
    st.dictionaries(
        st.sampled_from(["leg_posture", "Leg_Posture", "attributes", "body_posture", "other"]),
        st.one_of(
            st.text(max_size=8),
            st.lists(st.one_of(st.text(max_size=8), st.integers(), st.none()), max_size=4),
            json_value,
        ),
        max_size=4,
    ),
)
_VERDICT = st.one_of(
    st.none(),
    st.dictionaries(
        st.sampled_from(
            [
                "legs_visible",
                "body_posture",
                "hip_supported",
                "front_knee_raised",
                "rear_knee_ground",
                "lower_leg_over_thigh",
                "leg_pose",
                "leg_relation",
                "confidence",
                "is_default_standing",
            ]
        ),
        st.one_of(st.booleans(), st.text(max_size=6), st.none(), json_value),
        max_size=6,
    ),
)


@given(st.one_of(st.booleans(), st.integers(min_value=-3, max_value=3), st.text(max_size=8), st.none()))
@example(True)
@example(" true ")
@example(1)
@example("否")
@example("maybe")
def test_parse_bool_contract(value: object):
    out = lpv._parse_bool(value)
    assert out is None or isinstance(out, bool)
    if isinstance(value, bool):
        assert out is value
    elif isinstance(value, int) and not isinstance(value, bool):
        assert out is (bool(value) if value in (0, 1) else None)
    elif isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "是"}:
            assert out is True
        elif lowered in {"false", "0", "no", "否"}:
            assert out is False
        else:
            assert out is None
    else:
        assert out is None


@given(
    st.one_of(
        st.floats(allow_nan=False, allow_infinity=False),
        st.integers(min_value=-5, max_value=5),
        st.booleans(),
        st.text(max_size=8),
        st.none(),
    )
)
@example(0.5)
@example(" 0.9 ")
@example(True)
@example("abc")
def test_parse_confidence_contract(value: object):
    out = lpv._parse_confidence(value)
    if isinstance(value, bool):
        assert out is None
    elif isinstance(value, (int, float)):
        assert out == max(0.0, min(1.0, float(value)))
    elif isinstance(value, str):
        try:
            expected = max(0.0, min(1.0, float(value.strip())))
        except ValueError:
            expected = None
        assert out == expected
    else:
        assert out is None
    if out is not None:
        assert 0.0 <= out <= 1.0


@given(st.one_of(st.none(), st.text(max_size=8)))
@example("坐")
@example("坐姿")
@example("standing")
@example("")
@example("unknown")
def test_parse_body_posture_enum_contract(value: str | None):
    out = lpv._parse_body_posture_enum(value)
    assert out in _BODY_ENUM
    if value is None or not str(value).strip():
        assert out == "uncertain"


@given(st.one_of(st.none(), st.text(max_size=8)))
@example("椅子")
@example("floor")
@example("")
@example("unknown")
def test_parse_hip_supported_contract(value: str | None):
    out = lpv._parse_hip_supported(value)
    assert out in _HIP_VALUES
    if value is None or not str(value).strip():
        assert out == "uncertain"


@given(st.one_of(st.none(), st.text(max_size=10)))
@example("并拢")
@example("other")
@example("unknown")
@example("水手服")
@example("")
def test_normalize_verdict_pose_contract(value: str | None):
    out = lpv._normalize_verdict_pose(value)
    assert out in _VALID_POSES


@given(json_value)
@example({"leg_pose": "二郎腿", "confidence": 0.9})
def test_load_json_object_roundtrip(value: object):
    if not isinstance(value, dict):
        return
    raw = json.dumps(value, ensure_ascii=False)
    assert lpv._load_json_object(raw) == value


@given(st.text(max_size=100))
@example('前缀 {"a": 1} 后缀')
@example('{"a": "x} y"}')
@example("no json")
@example("{bad}")
def test_load_json_object_never_raises(raw: str):
    out = lpv._load_json_object(raw)
    assert out is None or isinstance(out, dict)


@given(st.text(max_size=100))
@example('{"legs_visible": "full", "leg_relation": "together", "confidence": 0.9}')
@example(
    '{"legs_visible": "full", "body_posture": "squatting", "hip_supported": "ground", '
    '"front_knee_raised": true, "rear_knee_ground": true, "leg_pose": "单膝交错侧蹲", "confidence": 0.8}'
)
def test_parse_verdict_never_raises(raw: str):
    out = lpv._parse_verdict(raw)
    assert out is None or isinstance(out, dict)
    if out is None:
        return
    assert out["legs_visible"] in {"none", "partial", "full"}
    assert 0.0 <= out["confidence"] <= 1.0
    if "leg_pose" in out:
        assert out["body_posture"] in _BODY_ENUM
        assert out["hip_supported"] in _HIP_VALUES
        assert out["leg_pose"] in _VALID_POSES
        assert out["front_knee_raised"] in (True, False, None)
        assert out["rear_knee_ground"] in (True, False, None)
        assert out["lower_leg_over_thigh"] in (True, False, None)
    else:
        assert out["leg_relation"] in lpv._VALID_RELATIONS
        assert out["is_default_standing"] in (True, False, None)


@given(
    st.sampled_from(tuple(sorted(_VALID_POSES))),
    st.sampled_from(_BODY_ENUM),
    st.sampled_from(_HIP_VALUES),
    st.booleans(),
    st.booleans(),
    st.booleans(),
    st.floats(min_value=0, max_value=1, allow_nan=False, allow_infinity=False),
)
@example("二郎腿", "sitting", "seat", False, False, True, 0.9)
@example("二郎腿", "squatting", "ground", True, True, False, 0.8)
@example("单膝交错侧蹲", "squatting", "ground", True, True, False, 0.8)
@example("单膝交错侧蹲", "sitting", "seat", True, True, True, 0.8)
def test_derive_verdict_posture_hard_rules(
    leg_pose: str,
    body_posture: str,
    hip_supported: str,
    front_knee_raised: bool,
    rear_knee_ground: bool,
    lower_leg_over_thigh: bool,
    confidence: float,
):
    verdict = {
        "legs_visible": "full",
        "body_posture": body_posture,
        "hip_supported": hip_supported,
        "front_knee_raised": front_knee_raised,
        "rear_knee_ground": rear_knee_ground,
        "lower_leg_over_thigh": lower_leg_over_thigh,
        "leg_pose": leg_pose,
        "confidence": confidence,
    }
    out = lpv.derive_verdict_posture(verdict)
    assert out is None or out in CANONICAL_POSTURES
    # 二郎腿硬条件：必须坐姿 + 臀部坐于坐具 + 小腿叠大腿；蹲跪交错证据纠正为单膝交错侧蹲
    if leg_pose == "二郎腿":
        if (
            body_posture in ("squatting", "kneeling")
            and hip_supported != "seat"
            and front_knee_raised
            and rear_knee_ground
        ):
            assert out == "单膝交错侧蹲"
        elif body_posture != "sitting" or hip_supported != "seat" or not lower_leg_over_thigh:
            assert out is None
        else:
            assert out == "二郎腿"
    # 蹲/跪姿交错永远不得输出二郎腿
    assert out != "二郎腿" or (body_posture == "sitting" and hip_supported == "seat" and lower_leg_over_thigh)


@given(st.one_of(st.none(), json_value))
def test_derive_verdict_posture_never_raises(value: object):
    out = lpv.derive_verdict_posture(value)  # type: ignore[arg-type]
    assert out is None or out in CANONICAL_POSTURES


def test_derive_verdict_posture_legacy_rules():
    cases = [
        {"legs_visible": "full", "leg_relation": "together", "is_default_standing": False, "confidence": 0.9},
        {"legs_visible": "full", "leg_relation": "together", "is_default_standing": True, "confidence": 0.9},
        {
            "legs_visible": "partial",
            "leg_relation": "crossed",
            "is_default_standing": None,
            "confidence": 0.9,
        },
        {"legs_visible": "full", "leg_relation": "together", "is_default_standing": False, "confidence": 0.5},
    ]
    for verdict in cases:
        out = lpv.derive_verdict_posture(verdict)
        if verdict["legs_visible"] != "full" or verdict["confidence"] < 0.6:
            assert out is None
        elif verdict["leg_relation"] == "together":
            assert out == (None if verdict["is_default_standing"] is True else TOGETHER_TAG)
        else:
            assert out in CANONICAL_POSTURES


@given(_TAGS_DATA, _VERDICT)
def test_apply_leg_posture_verdict_never_raises_and_does_not_mutate(tags_data: object, verdict: object):
    snapshot = copy.deepcopy(tags_data)
    out = lpv.apply_leg_posture_verdict(tags_data, verdict)  # type: ignore[arg-type]
    assert tags_data == snapshot
    if not isinstance(tags_data, dict):
        assert out is tags_data
        return
    assert isinstance(out, dict)
    values: list = []
    for key in _LEG_KEYS:
        if key in out:
            assert isinstance(out[key], list)
            values.extend(out[key])
    assert len(values) <= 1
    assert all(value in CANONICAL_POSTURES for value in values)
    if verdict is None:
        assert values == []


def test_apply_verdict_corrects_squat_cross_to_single_knee_and_updates_attributes():
    original = {
        "leg_posture": ["二郎腿"],
        "attributes": ["坐姿", "半身照"],
        "body_posture": "坐姿",
        "other": "keep",
    }
    snapshot = copy.deepcopy(original)
    verdict = {
        "legs_visible": "full",
        "body_posture": "squatting",
        "hip_supported": "ground",
        "front_knee_raised": True,
        "rear_knee_ground": True,
        "lower_leg_over_thigh": False,
        "leg_pose": "二郎腿",
        "confidence": 0.9,
    }
    out = lpv.apply_leg_posture_verdict(original, verdict)
    assert original == snapshot
    assert out["leg_posture"] == ["单膝交错侧蹲"]
    assert out["body_posture"] == "蹲姿"
    assert out["attributes"] == ["半身照", "蹲姿", "全身"]
    assert out["other"] == "keep"


@given(_TAGS_DATA)
def test_needs_and_signature_contract(tags_data: object):
    needs = lpv.needs_leg_posture_verification(tags_data)  # type: ignore[arg-type]
    signature = lpv.leg_posture_risk_signature(tags_data)  # type: ignore[arg-type]
    assert isinstance(needs, bool)
    assert isinstance(signature, tuple)
    assert list(signature) == sorted(set(signature))
    assert all(pose in CANONICAL_POSTURES for pose in signature)
    if not isinstance(tags_data, dict):
        assert needs is False
        assert signature == ()
    else:
        attrs = lpv.normalize_attributes(tags_data.get("attributes"))
        candidates = lpv.canonical_pose_names(lpv._leg_values(tags_data))
        expected_needs = not (attrs & lpv.VISIBILITY_BLOCKING_ATTRS) and bool(candidates)
        assert needs is expected_needs
        assert signature == tuple(sorted(set(candidates)))
