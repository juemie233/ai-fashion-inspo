"""裁剪检测纯函数的属性测试（Hypothesis）。

覆盖截图置信度映射、字形底行 → 裁剪比例换算（小图用真实全高与上限）、
Glyph 旧 tuple 兼容归一，以及右侧图标同带印证判定。
"""

from __future__ import annotations

from hypothesis import example, given, strategies as st

from app.services.image_cropping import screenshot_confidence
from app.services.image_cropping_glyph import (
    _GLYPH_BG_STD_MAX,
    _GLYPH_MARGIN_ROWS,
    _GLYPH_RIGHT_ICON_X,
    _GLYPH_TOP_FRAC_CAP,
    Glyph,
    _as_glyph,
    _glyph_top_frac,
    _right_icon_supports,
)


@given(
    st.dictionaries(
        st.sampled_from(["top_bar", "bottom_bar", "other"]),
        st.one_of(st.booleans(), st.integers(min_value=-1, max_value=2), st.none(), st.text(max_size=2)),
        max_size=3,
    )
)
@example({"top_bar": True, "bottom_bar": True})
@example({"top_bar": True, "bottom_bar": False})
@example({"top_bar": False, "bottom_bar": False})
def test_screenshot_confidence_matches_feature_presence(features: dict):
    top = bool(features.get("top_bar", False))
    bottom = bool(features.get("bottom_bar", False))
    expected = "high" if top and bottom else "medium" if top or bottom else "low"
    assert screenshot_confidence(features) == expected


@given(
    st.integers(min_value=0, max_value=2000),
    st.integers(min_value=1, max_value=2000),
    st.one_of(st.none(), st.integers(min_value=-5, max_value=3000)),
)
@example(5, 12, 100)
@example(6, 12, 30)
@example(10, 12, None)
@example(10, 12, 0)
def test_glyph_top_frac_contract(bottom_row: int, strip_h: int, full_h: int | None):
    image_h = full_h if full_h and full_h > 0 else strip_h
    expected = min(_GLYPH_TOP_FRAC_CAP, (bottom_row + _GLYPH_MARGIN_ROWS) / image_h)
    out = _glyph_top_frac(bottom_row, strip_h, full_h)
    assert out == expected
    assert 0.0 <= out <= _GLYPH_TOP_FRAC_CAP


@given(
    st.integers(min_value=0, max_value=100),
    st.integers(min_value=101, max_value=500),
    st.integers(min_value=1, max_value=300),
)
def test_glyph_top_frac_is_monotonic_in_bottom_row(low: int, high: int, height: int):
    assert _glyph_top_frac(low, height, height) <= _glyph_top_frac(high, height, height)


@given(
    st.tuples(
        st.integers(min_value=-100, max_value=200),
        st.integers(min_value=-100, max_value=200),
        st.integers(min_value=-100, max_value=200),
        st.integers(min_value=-100, max_value=200),
        st.integers(min_value=0, max_value=1_000_000),
        st.floats(min_value=0, max_value=100, allow_nan=False, allow_infinity=False),
    )
)
@example((10, 50, 2, 12, 300, 5.0))
def test_as_glyph_accepts_legacy_tuple(raw: tuple):
    glyph = _as_glyph(raw)
    assert isinstance(glyph, Glyph)
    assert tuple(glyph) == raw
    assert _as_glyph(glyph) is glyph


@given(
    st.integers(min_value=1, max_value=1000),
    st.tuples(
        st.integers(min_value=0, max_value=200),
        st.integers(min_value=0, max_value=200),
        st.integers(min_value=0, max_value=100),
        st.integers(min_value=0, max_value=100),
        st.integers(min_value=1, max_value=10000),
        st.floats(min_value=0, max_value=30, allow_nan=False, allow_infinity=False),
    ),
)
@example(320, (10, 50, 2, 12, 300, 5.0))
def test_right_icon_supports_rejects_lone_self(width: int, raw_glyph: tuple):
    glyph = _as_glyph(raw_glyph)
    assert _right_icon_supports(glyph, [glyph], width) is False
    # 旧 tuple 同引用也不能把自己当右侧图标
    assert _right_icon_supports(raw_glyph, [raw_glyph], width) is False


@given(
    st.integers(min_value=100, max_value=800),
    st.lists(
        st.builds(
            Glyph,
            x0=st.integers(min_value=0, max_value=300),
            x1=st.integers(min_value=0, max_value=300),
            y0=st.integers(min_value=0, max_value=80),
            y1=st.integers(min_value=0, max_value=80),
            area=st.integers(min_value=1, max_value=10000),
            bg_std=st.floats(min_value=0, max_value=30, allow_nan=False, allow_infinity=False),
        ),
        max_size=4,
    ),
)
def test_right_icon_supports_contract(width: int, glyphs: list[Glyph]):
    if not glyphs:
        return
    candidate = glyphs[0]
    expected = False
    for other in glyphs:
        if other is candidate:
            continue
        if (other.x0 + other.x1) / 2 <= width * _GLYPH_RIGHT_ICON_X:
            continue
        if other.bg_std > _GLYPH_BG_STD_MAX:
            continue
        overlap = min(candidate.y1, other.y1) - max(candidate.y0, other.y0)
        if overlap >= 0.5 * min(candidate.y1 - candidate.y0, other.y1 - other.y0):
            expected = True
            break
    assert _right_icon_supports(candidate, glyphs, width) is expected
