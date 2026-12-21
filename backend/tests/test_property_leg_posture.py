"""腿部姿态规范化规则（``utils.leg_posture``）纯函数的属性测试（Hypothesis）。

覆盖可见性/全身门控、身体姿态推断与相容性、别名归一、冲突丢弃与单姿态约束；
历史回归（半身照丢弃、蹲姿不得判二郎腿、并拢冲突）用 ``@example`` 固化。
"""

from __future__ import annotations

from hypothesis import example, given, strategies as st

from app.utils.leg_posture import (
    ATTRIBUTE_ALIASES,
    BODY_POSTURE_ALIASES,
    BODY_POSTURE_VALUES,
    CANONICAL_POSTURES,
    FULL_BODY_REQUIRED,
    LEGACY_ALIASES,
    TOGETHER_TAG,
    VISIBILITY_BLOCKING_ATTRS,
    _POSTURE_ALLOWED_BODY,
    canonical_pose_names,
    infer_body_posture,
    map_body_posture,
    normalize_attributes,
    normalize_leg_posture,
    pose_allowed_for_body,
)

_ATTRS = st.one_of(
    st.none(),
    st.text(max_size=10),
    st.lists(st.one_of(st.text(max_size=8), st.integers(), st.none()), max_size=5),
)
_POSES = st.one_of(
    st.none(),
    st.text(max_size=10),
    st.lists(
        st.one_of(
            st.text(max_size=8),
            st.integers(),
            st.none(),
            st.sampled_from(sorted(LEGACY_ALIASES)),
        ),
        max_size=5,
    ),
)
_BODY = st.one_of(st.none(), st.text(max_size=4), st.sampled_from(list(BODY_POSTURE_VALUES)))
_NAMES_INPUT = st.one_of(
    st.none(),
    st.text(max_size=10),
    st.lists(
        st.one_of(
            st.text(max_size=10),
            st.integers(),
            st.none(),
            st.sampled_from(sorted(LEGACY_ALIASES)),
            st.sampled_from(sorted(CANONICAL_POSTURES)),
        ),
        max_size=4,
    ),
)


@given(_ATTRS)
@example("半身照")
@example("全身照")
@example(["全身照", " 站 "])
@example(["", "  ", None, 3, "七分身"])
def test_normalize_attributes_contract(raw: object):
    out = normalize_attributes(raw)  # type: ignore[arg-type]
    assert isinstance(out, set)
    assert all(isinstance(item, str) and item and item == item.strip() for item in out)
    if isinstance(raw, str):
        name = raw.strip()
        expected = {ATTRIBUTE_ALIASES.get(name, name)} if name else set()
    elif raw is None:
        expected = set()
    else:
        expected = {
            ATTRIBUTE_ALIASES.get(str(item).strip(), str(item).strip())
            for item in raw
            if isinstance(item, str) and item.strip()
        }
    assert out == expected
    assert normalize_attributes(out) == out


@given(
    st.one_of(
        st.none(),
        st.text(max_size=12),
        st.lists(st.one_of(st.text(max_size=8), st.integers(), st.none()), max_size=4),
    )
)
@example("sitting")
@example("坐")
@example(" 站姿 ")
@example(["foo", "躺姿"])
@example("unknown")
def test_map_body_posture_contract(raw: object):
    out = map_body_posture(raw)
    assert out is None or out in BODY_POSTURE_VALUES
    if isinstance(raw, str):
        key = raw.strip()
        expected = (BODY_POSTURE_ALIASES.get(key) or BODY_POSTURE_ALIASES.get(key.lower())) if key else None
        assert out == expected
    if out is not None:
        assert map_body_posture(out) == out


@given(_ATTRS, st.one_of(st.none(), st.text(max_size=10), st.lists(st.text(max_size=6), max_size=3)))
@example("坐", ["蹲姿"])
@example(["蹲姿", "站姿"], None)
def test_infer_body_posture_contract(attributes: object, body_posture: object):
    out = infer_body_posture(attributes, body_posture)  # type: ignore[arg-type]
    assert out is None or out in BODY_POSTURE_VALUES
    explicit = map_body_posture(body_posture)
    if explicit:
        assert out == explicit
    else:
        attrs = normalize_attributes(attributes)  # type: ignore[arg-type]
        expected = next(
            (posture for posture in ("蹲姿", "跪姿", "躺卧", "坐姿", "站姿", "动态") if posture in attrs),
            None,
        )
        assert out == expected


@given(st.sampled_from(sorted(CANONICAL_POSTURES)), _BODY)
@example("二郎腿", "坐姿")
@example("二郎腿", "蹲姿")
@example("单膝交错侧蹲", "蹲姿")
@example("双腿交叉", None)
def test_pose_allowed_for_body_contract(pose: str, body_posture: str | None):
    out = pose_allowed_for_body(pose, body_posture)
    assert isinstance(out, bool)
    body = map_body_posture(body_posture)
    if not body:
        assert out is True
    else:
        allowed = _POSTURE_ALLOWED_BODY.get(pose)
        assert out is (allowed is None or body in allowed)


@given(_NAMES_INPUT)
@example(["并拢", "并膝"])
@example(["跷腿", "unknown", 3, "", None])
def test_canonical_pose_names_dedupe_and_order(raw: object):
    out = canonical_pose_names(raw)  # type: ignore[arg-type]
    assert isinstance(out, list)
    assert len(out) == len(set(out))
    assert all(name in CANONICAL_POSTURES for name in out)
    assert canonical_pose_names(out) == out


@given(_POSES, _ATTRS, _BODY)
@example(["双腿并拢"], ["半身照"], None)
@example(["双腿并拢"], ["全身"], "站姿")
@example(["二郎腿"], ["蹲姿"], None)
@example(["二郎腿"], ["坐姿"], None)
@example(["单膝交错侧蹲"], ["全身"], "蹲姿")
@example(["单膝交错侧蹲"], ["半身照"], "蹲姿")
@example(["双腿并拢", "双腿交叉"], ["全身"], "站姿")
@example(["双腿交叉", "双腿分开"], ["全身"], None)
@example(["并拢"], ["全身照"], "站姿")
def test_normalize_leg_posture_contract(names: object, attributes: object, body_posture: object):
    snapshot = [item for item in names] if isinstance(names, list) else names
    out = normalize_leg_posture(names, attributes, body_posture)  # type: ignore[arg-type]
    assert isinstance(out, list)
    assert len(out) <= 1
    assert all(name in CANONICAL_POSTURES for name in out)
    if isinstance(names, list):
        assert names == snapshot
    if normalize_attributes(attributes) & VISIBILITY_BLOCKING_ATTRS:  # type: ignore[arg-type]
        assert out == []
    assert normalize_leg_posture(out, attributes, body_posture) == out  # type: ignore[arg-type]


@given(_POSES, _ATTRS, _BODY)
def test_normalize_leg_posture_output_is_valid_single_tag(
    names: object, attributes: object, body_posture: object
):
    out = normalize_leg_posture(names, attributes, body_posture)  # type: ignore[arg-type]
    if not out:
        return
    pose = out[0]
    attrs = normalize_attributes(attributes)  # type: ignore[arg-type]
    if pose in FULL_BODY_REQUIRED:
        assert "全身" in attrs
    body = infer_body_posture(attrs, body_posture)  # type: ignore[arg-type]
    if body:
        assert pose_allowed_for_body(pose, body)
    if pose == TOGETHER_TAG:
        assert attrs & VISIBILITY_BLOCKING_ATTRS == set()
