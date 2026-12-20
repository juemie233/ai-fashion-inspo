"""风格判定后处理（``style_rules``）纯函数的属性测试（Hypothesis）。

覆盖 JK 制服 / 学院风的确定性区分：非 dict 原样返回、无 JK 不改写、
幂等、只改 style、强校服特征与「裙+领结/领带」保护、普通学院风改判、
合并字符串拆分、私有辅助函数契约，以及已知回归样例（``@example``）。
"""

from __future__ import annotations

import re

from hypothesis import example, given, strategies as st

from app.utils.style_rules import (
    JK_UNIFORM_MARKERS,
    PREPPY_STYLE,
    _has_jk_entry,
    _is_jk_name,
    _iter_strings,
    enforce_jk_style_rule,
)
from property_strategies import json_value

_STYLE_EXTRA = ["法式", "日系", "甜美风", "学院风", "JK", "jk制服", "JK制服/学院风", "JK制服、学院风", ""]
_ANALYSIS_DATA = st.dictionaries(
    st.sampled_from(["style", "items", "design_detail", "other"]),
    st.one_of(
        st.lists(
            st.one_of(st.text(max_size=10), st.sampled_from(_STYLE_EXTRA)),
            max_size=4,
        ),
        st.lists(
            st.dictionaries(
                st.sampled_from(["type", "name", "color"]),
                st.text(max_size=8),
                max_size=2,
            ),
            max_size=3,
        ),
        st.text(max_size=20),
        json_value,
    ),
    max_size=4,
)


def _split_style(value: str) -> list[str]:
    return [part.strip() for part in re.split(r"[、,，/／]", value) if part.strip()]


def _preppy_part_count(styles: list[object]) -> int:
    return sum(
        part == PREPPY_STYLE for value in styles if isinstance(value, str) for part in _split_style(value)
    )


@given(st.one_of(st.none(), st.booleans(), st.integers(), st.text(), st.lists(json_value, max_size=3)))
@example("JK制服")
@example(None)
@example([{"style": ["JK"]}])
def test_non_dict_input_returned_as_is(value: object):
    assert enforce_jk_style_rule(value) is value


@given(_ANALYSIS_DATA)
@example({"style": ["法式", "日系"], "items": ["白色衬衫"]})
@example({"items": ["白色衬衫"]})
@example({"style": "JK制服"})
def test_no_jk_style_returns_same_object(data: dict):
    styles = data.get("style")
    if not (isinstance(styles, list) and any(_has_jk_entry(value) for value in styles)):
        assert enforce_jk_style_rule(data) is data


@given(_ANALYSIS_DATA)
@example({"style": ["JK制服"], "items": ["白色衬衫", "格纹百褶短裙"]})
@example({"style": ["JK制服/学院风"], "items": ["水手服"]})
@example({"style": ["JK", "法式"], "items": ["白色衬衫"]})
def test_enforce_jk_style_rule_is_idempotent(data: dict):
    once = enforce_jk_style_rule(data)
    assert enforce_jk_style_rule(once) == once


@given(_ANALYSIS_DATA)
@example({"style": ["JK"], "items": ["白色衬衫", "格纹百褶短裙"]})
def test_only_style_key_may_change(data: dict):
    out = enforce_jk_style_rule(data)
    if out is data:
        return
    assert set(out) == set(data)
    for key, value in data.items():
        if key != "style":
            assert out[key] == value


@given(
    st.text(max_size=8),
    st.sampled_from(JK_UNIFORM_MARKERS),
    st.text(max_size=8),
    st.sampled_from(["JK", "jk制服", "JK制服/学院风"]),
)
@example("白色", "水手服", "", "JK制服")
@example("", "校徽", "", "JK")
def test_uniform_marker_protects_jk_style(prefix: str, marker: str, suffix: str, style: str):
    data = {"style": [style], "items": [prefix + marker + suffix]}
    assert enforce_jk_style_rule(data) is data


@given(st.text(max_size=8), st.sampled_from(["领结", "领带"]))
@example("格纹百褶短", "领结")
@example("百褶", "领带")
def test_skirt_and_tie_protects_jk_style(prefix: str, tie: str):
    data = {"style": ["JK制服"], "items": [prefix + "裙", tie]}
    assert enforce_jk_style_rule(data) is data


@given(st.lists(st.sampled_from(_STYLE_EXTRA), max_size=5))
@example([])
@example(["学院风"])
@example(["JK制服/学院风"])
@example(["学院风", "学院风"])
def test_preppy_outfit_removes_jk_and_adds_preppy(extra_styles: list[str]):
    data = {
        "style": ["JK制服", *extra_styles],
        "items": ["白色衬衫", "格纹百褶短裙"],
    }
    out = enforce_jk_style_rule(data)
    style = out["style"]
    assert isinstance(style, list)
    assert all(not _has_jk_entry(value) for value in style if isinstance(value, str))
    # 原本已有多少个「学院风」就保留多少个；没有时自动补 1 个
    assert _preppy_part_count(style) == max(1, _preppy_part_count(data["style"]))


@given(st.lists(st.sampled_from(_STYLE_EXTRA), max_size=4))
@example([])
@example(["法式"])
@example(["学院风"])
def test_non_preppy_outfit_removes_jk_without_auto_preppy(extra_styles: list[str]):
    data = {"style": ["JK制服", *extra_styles], "items": ["白色衬衫"]}
    out = enforce_jk_style_rule(data)
    style = out["style"]
    assert isinstance(style, list)
    assert all(not _has_jk_entry(value) for value in style if isinstance(value, str))
    assert _preppy_part_count(style) == _preppy_part_count(data["style"])


@given(st.text(max_size=12))
@example(" JK ")
@example("jk制服")
@example("JK制服")
@example("jk风")
def test_is_jk_name_contract(name: str):
    assert _is_jk_name(name) is (name.strip().lower() in ("jk", "jk制服"))


@given(
    st.lists(st.text(alphabet="法式连衣裙甜美风JK", max_size=3), max_size=4),
    st.sampled_from(["、", ",", "，", "/", "／"]),
)
@example(["JK", "法式"], "、")
@example(["法式JK"], "、")
def test_has_jk_entry_matches_any_split_part(parts: list[str], separator: str):
    value = separator.join(parts)
    assert _has_jk_entry(value) is any(_is_jk_name(part) for part in parts)


@given(json_value)
@example({"items": [{"type": "白色衬衫"}, {"name": "裙"}], "note": "法式"})
@example(None)
def test_iter_strings_collects_nested_string_leaves(value: object):
    def walk(node: object) -> list[str]:
        if isinstance(node, str):
            return [node]
        if isinstance(node, dict):
            return [text for child in node.values() for text in walk(child)]
        if isinstance(node, list):
            return [text for child in node for text in walk(child)]
        return []

    assert _iter_strings(value) == walk(value)
