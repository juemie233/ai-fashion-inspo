"""AI 分析编排（``ai_service.analyze``）纯函数辅助的属性测试（Hypothesis）。

覆盖主色清洗、视频主色聚合、视频 prompt 后缀、多帧标签融合与换装推断，
并固化次正规/视频换装相关回归样例（``@example``）。
"""

from __future__ import annotations

import re

from hypothesis import example, given, strategies as st

from app.config import settings
from app.services.ai_service.analyze import (
    _aggregate_video_dominant_colors,
    _clean_dominant_colors,
    _derive_video_outfit_change,
    _merge_video_frame_tags,
    _video_prompt_with_suffix,
)
from property_strategies import hex_color_lower, safe_tag_word

_HEX_RE = re.compile(r"#[0-9A-Fa-f]{6}")
_CATEGORIES = ("style", "fit", "color", "item_type", "design_detail")
_TAG = st.tuples(
    safe_tag_word,
    st.sampled_from(_CATEGORIES),
    st.floats(min_value=0, max_value=1, allow_nan=False, allow_infinity=False),
)


def _merge_case() -> st.SearchStrategy:
    return st.integers(min_value=0, max_value=5).flatmap(
        lambda ok_frames: st.tuples(
            st.lists(
                st.tuples(
                    st.integers(min_value=0, max_value=max(0, ok_frames - 1)),
                    st.lists(_TAG, max_size=4),
                ),
                max_size=4,
            ),
            st.just(ok_frames),
            st.integers(min_value=0, max_value=3),
        )
    )


@given(
    st.recursive(
        st.one_of(st.none(), st.booleans(), st.integers(), st.text(max_size=20)),
        lambda children: st.one_of(
            st.lists(children, max_size=5),
            st.dictionaries(st.text(max_size=5), children, max_size=3),
        ),
        max_leaves=10,
    )
)
@example({"dominant_colors": ["#aabbcc", "#AABBCC", "#123456//主色", "blue"]})
@example({"dominant_colors": "not-a-list"})
@example("not-a-dict")
def test_clean_dominant_colors_contract(tags_data: object):
    out = _clean_dominant_colors(tags_data)  # type: ignore[arg-type]
    assert isinstance(out, list)
    assert len(out) <= 3
    assert len(out) == len(set(out))
    assert all(isinstance(color, str) and re.fullmatch(r"#[0-9A-F]{6}", color) for color in out)


@given(
    st.lists(
        st.tuples(
            hex_color_lower,
            st.sampled_from(["", " ", "// 注释", " (主色)", "（说明）", " // 颜色"]),
        ),
        max_size=8,
    )
)
@example([("#aabbcc", ""), ("#aabbcc", " (主色)"), ("#123456", "// 注释")])
def test_clean_dominant_colors_normalizes_decorated_hex(items: list[tuple[str, str]]):
    raw = [f"{color}{suffix}" for color, suffix in items]
    out = _clean_dominant_colors({"dominant_colors": raw})
    expected: list[str] = []
    for color, _suffix in items:
        upper = color.upper()
        if upper not in expected:
            expected.append(upper)
    assert out == expected[:3]


@given(
    st.lists(
        st.lists(
            st.one_of(st.text(max_size=12), hex_color_lower),
            max_size=6,
        ),
        max_size=6,
    )
)
@example([["#aabbcc"], ["#AABBCC", "#123456"]])
@example([["#111111", "#222222", "#333333", "#444444"]])
def test_aggregate_video_dominant_colors_contract(frames: list[list[str]]):
    out = _aggregate_video_dominant_colors(frames)
    assert isinstance(out, list)
    assert len(out) <= 3
    assert len(out) == len(set(out))
    assert all(isinstance(color, str) and re.fullmatch(r"#[0-9A-F]{6}", color) for color in out)
    valid = {
        color.strip().upper()
        for colors in frames
        for color in colors[:3]
        if isinstance(color, str) and _HEX_RE.fullmatch(color.strip())
    }
    assert set(out) <= valid
    if not valid:
        assert out == []


@given(st.integers(min_value=0, max_value=3), st.integers(min_value=0, max_value=3))
@example(2, 2)
@example(3, 1)
@example(0, 2)
def test_aggregate_video_dominant_colors_counts_break_ties(n_first: int, n_second: int):
    first, second = "#111111", "#222222"
    frames = [[first]] * n_first + [[second]] * n_second
    out = _aggregate_video_dominant_colors(frames)
    if n_first == 0 and n_second == 0:
        assert out == []
        return
    if n_first >= n_second:
        assert out[0] == first.upper()
    else:
        assert out[0] == second.upper()
    assert len(out) == (1 if n_first == 0 or n_second == 0 else 2)


@given(st.text(max_size=120))
@example("")
@example("已有提示词")
def test_video_prompt_with_suffix_contract(base: str):
    suffix = (getattr(settings, "video_analysis_prompt_suffix", "") or "").strip()
    out = _video_prompt_with_suffix(base)
    if not suffix or suffix in base:
        assert out == base
    else:
        assert out == base.rstrip() + "\n\n" + suffix
    assert _video_prompt_with_suffix(out) == out


@given(_merge_case())
@example(([(0, [("白色衬衫", "item_type", 0.9)])], 1, 1))
@example(
    (
        [
            (0, [("白色衬衫", "item_type", 0.9), ("衬衫", "style", 0.4)]),
            (1, [("白色衬衫", "item_type", 0.7), ("法式", "style", 0.8)]),
        ],
        2,
        1,
    )
)
def test_merge_video_frame_tags_contract(case: tuple[list, int, int]):
    frames, ok_frames, min_support = case
    fused, details = _merge_video_frame_tags(frames, ok_frames=ok_frames, min_frame_support=min_support)
    if ok_frames <= 0:
        assert fused == {}
        assert details == []
        return
    effective_min = max(1, min(int(min_support or 1), ok_frames))
    frame_conf: dict[str, dict[int, float]] = {}
    order: list[str] = []
    for frame_idx, tags in frames:
        for name, _category, confidence in tags:
            if name not in frame_conf:
                order.append(name)
                frame_conf[name] = {}
            previous = frame_conf[name].get(frame_idx)
            if previous is None or confidence > previous:
                frame_conf[name][frame_idx] = confidence
    expected_names = [name for name in order if len(frame_conf[name]) >= effective_min]
    assert list(fused.keys()) == expected_names
    assert [detail["name"] for detail in details] == expected_names
    for detail in details:
        name = detail["name"]
        category, confidence = fused[name]
        assert detail["category"] == category
        assert detail["confidence"] == confidence
        assert 0.0 <= confidence <= 1.0
        assert detail["frames"] == sorted(frame_conf[name])
        assert detail["support"] == len(frame_conf[name]) == len(set(detail["frames"]))
        assert detail["support_ratio"] == round(detail["support"] / ok_frames, 4)
        average = sum(frame_conf[name].values()) / detail["support"]
        factor = 0.6 + 0.4 * detail["support"] / ok_frames
        assert confidence == round(max(0.0, min(1.0, average * factor)), 4)


@given(
    safe_tag_word,
    st.sampled_from(_CATEGORIES),
    st.floats(min_value=0, max_value=1, allow_nan=False, allow_infinity=False),
)
def test_merge_video_frame_tags_single_frame_keeps_confidence(name: str, category: str, confidence: float):
    fused, details = _merge_video_frame_tags([(0, [(name, category, confidence)])], ok_frames=1)
    expected = round(max(0.0, min(1.0, confidence)), 4)
    assert fused == {name: (category, expected)}
    assert details[0]["support"] == 1
    assert details[0]["support_ratio"] == 1.0


@given(st.lists(st.lists(safe_tag_word, max_size=2), max_size=1), st.integers(min_value=0, max_value=3))
def test_outfit_change_requires_two_valid_frames(token_sets: list[list[str]], min_support: int):
    frames = [
        (frame_idx, [(token, "item_type", 0.8) for token in tokens])
        for frame_idx, tokens in enumerate(token_sets)
    ]
    label, detail = _derive_video_outfit_change(
        frames,
        ok_frames=max(1, len(frames)),
        min_frame_support=min_support,
    )
    assert label is None
    assert detail is None


def test_outfit_change_ignores_non_item_type_tags():
    frames = [
        (0, [("法式", "style", 0.9), ("宽松", "fit", 0.8)]),
        (1, [("日系", "style", 0.9), ("修身", "fit", 0.8)]),
    ]
    assert _derive_video_outfit_change(frames, ok_frames=2) == (None, None)


@given(st.lists(safe_tag_word, min_size=1, max_size=3), st.integers(min_value=2, max_value=4))
@example(["白色衬衫"], 2)
@example(["白色衬衫", "格纹百褶短裙"], 3)
def test_outfit_change_identical_frames_are_same_outfit(tokens: list[str], frame_count: int):
    frames = [
        (frame_idx, [(token, "item_type", 0.9) for token in tokens]) for frame_idx in range(frame_count)
    ]
    label, detail = _derive_video_outfit_change(frames, ok_frames=frame_count)
    assert label == "同套穿搭"
    assert detail is not None
    assert detail["category"] == "outfit_change"
    assert detail["outfit_similarity"] == 1.0
    assert detail["frames"] == list(range(frame_count))
    assert detail["support"] == frame_count
    assert detail["support_ratio"] == 1.0
    assert 0.0 <= detail["confidence"] <= 1.0


@given(
    st.lists(
        st.text(alphabet="衬衫", min_size=1, max_size=2),
        min_size=2,
        max_size=2,
        unique=True,
    ),
    st.lists(
        st.text(alphabet="连衣裙", min_size=1, max_size=2),
        min_size=2,
        max_size=2,
        unique=True,
    ),
)
@example(["白色衬衫", "衬衫"], ["红色连衣裙", "连衣裙"])
def test_outfit_change_disjoint_frames_are_different_outfit(first: list[str], second: list[str]):
    frames = [
        (0, [(token, "item_type", 0.9) for token in first]),
        (1, [(token, "item_type", 0.9) for token in second]),
    ]
    label, detail = _derive_video_outfit_change(frames, ok_frames=2)
    assert label == "换装"
    assert detail is not None
    assert detail["outfit_similarity"] == 0.0
    assert detail["frames"] == [0, 1]
    assert detail["derived"] is True


@example([(0, [("白色连裤袜", "item_type", 0.9)]), (1, [("黑色连裤袜", "item_type", 0.9)])])
@example([(0, [("白色高跟鞋", "item_type", 0.9)]), (1, [("黑色高跟鞋", "item_type", 0.9)])])
@given(
    st.sampled_from(
        [
            [(0, [("白色连裤袜", "item_type", 0.9)]), (1, [("黑色连裤袜", "item_type", 0.9)])],
            [(0, [("白色高跟鞋", "item_type", 0.9)]), (1, [("黑色高跟鞋", "item_type", 0.9)])],
        ]
    )
)
def test_outfit_change_ignores_color_prefix_difference(frames: list):
    label, detail = _derive_video_outfit_change(frames, ok_frames=2)
    assert label == "同套穿搭"
    assert detail is not None
    assert detail["outfit_similarity"] == 1.0


def test_outfit_change_uses_rich_frames_only():
    frames = [
        (0, [("白色衬衫", "item_type", 0.9), ("格纹百褶短裙", "item_type", 0.9)]),
        (1, [("白色衬衫", "item_type", 0.9), ("格纹百褶短裙", "item_type", 0.9)]),
        (2, [("红色连衣裙", "item_type", 0.9)]),
    ]
    label, detail = _derive_video_outfit_change(frames, ok_frames=3)
    assert label == "同套穿搭"
    assert detail is not None
    assert detail["frames"] == [0, 1]
    assert detail["support"] == 2
    assert detail["support_ratio"] == round(2 / 3, 4)


@given(
    st.lists(
        st.lists(st.sampled_from(["衬衫", "裙", "鞋", "袜", "衣", "连衣裙"]), max_size=3),
        max_size=4,
    )
)
def test_outfit_change_detail_contract(token_sets: list[list[str]]):
    frames = [
        (frame_idx, [(token, "item_type", 0.9) for token in tokens])
        for frame_idx, tokens in enumerate(token_sets)
    ]
    label, detail = _derive_video_outfit_change(frames, ok_frames=max(1, len(frames)))
    if label is None:
        assert detail is None
        return
    assert label in ("换装", "同套穿搭")
    assert detail is not None
    assert detail["name"] == label
    assert detail["category"] == "outfit_change"
    assert detail["derived"] is True
    assert 0.0 <= detail["confidence"] <= 1.0
    assert 0.0 <= detail["outfit_similarity"] <= 1.0
    assert detail["frames"] == sorted(set(detail["frames"]))
    assert detail["support"] == len(detail["frames"])
    assert detail["support"] <= max(1, len(frames))
