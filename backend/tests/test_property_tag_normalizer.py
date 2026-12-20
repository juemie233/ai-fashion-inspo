"""标签标准化纯函数的属性测试（Hypothesis）。

覆盖：同义词归一化幂等、字符串相似度的对称/有界/自反、大类后缀剥离幂等、
大类近似判定对称与后缀等价、标签名合法性校验的边界性质。
"""

from __future__ import annotations

import pytest
from hypothesis import example, given, strategies as st

from app.utils.tag_normalizer import (
    ALLOWED_ENGLISH_TAGS,
    SYNONYM_MAP,
    _strip_category_suffix,
    is_similar_category_tag,
    normalize_tag_name,
    string_similarity,
    validate_tag_name,
)
from property_strategies import safe_chinese_tag, tag_text

_CATEGORY_SUFFIXES = ("氛围", "风格", "风", "感", "系", "款")


@given(tag_text)
@example("JK")
@example("Jk")
@example("甜美风")
def test_normalize_tag_name_is_idempotent(name: str):
    once = normalize_tag_name(name)
    assert normalize_tag_name(once) == once


def test_synonym_map_values_normalize_to_themselves():
    for key, value in SYNONYM_MAP.items():
        assert normalize_tag_name(key) == value
        assert normalize_tag_name(value) == value


@given(tag_text)
def test_string_similarity_bounds_and_identity(text: str):
    score = string_similarity(text, text)
    assert score == pytest.approx(1.0)
    assert 0.0 <= string_similarity(text, "甜美") <= 1.0


@given(tag_text, tag_text)
@example("甜美", "甜美风")
@example("甜", "甜美")
def test_string_similarity_is_symmetric(a: str, b: str):
    s1 = string_similarity(a, b)
    s2 = string_similarity(b, a)
    assert 0.0 <= s1 <= 1.0
    assert s1 == pytest.approx(s2, abs=1e-12)


@given(tag_text)
def test_strip_category_suffix_is_idempotent(text: str):
    once = _strip_category_suffix(text)
    assert once != ""
    assert _strip_category_suffix(once) == once
    assert len(once) <= len(text)


@given(tag_text)
def test_similar_category_tag_is_reflexive_for_nonempty(text: str):
    assert is_similar_category_tag(text, text) is True


@given(tag_text, tag_text)
def test_similar_category_tag_is_symmetric(a: str, b: str):
    assert is_similar_category_tag(a, b) == is_similar_category_tag(b, a)


@given(st.one_of(st.just(""), tag_text), st.one_of(st.just(""), tag_text))
def test_similar_category_tag_requires_both_nonempty(a: str, b: str):
    if not a or not b:
        assert is_similar_category_tag(a, b) is False


@given(safe_chinese_tag, st.sampled_from(_CATEGORY_SUFFIXES))
@example("甜美", "风")
@example("法式", "感")
def test_similar_category_tag_treats_suffix_variants_as_equivalent(base: str, suffix: str):
    assert is_similar_category_tag(base, base + suffix) is True


@given(
    st.integers(min_value=1, max_value=40),
    st.integers(min_value=1, max_value=40),
)
@example(12, 12)
@example(13, 12)
def test_validate_tag_name_length_boundary(length: int, max_length: int):
    ok, reason = validate_tag_name("中" * length, max_length=max_length)
    assert ok is (length <= max_length)
    if not ok:
        assert reason and "过长" in reason


@given(safe_chinese_tag)
def test_safe_chinese_tag_is_valid(text: str):
    ok, reason = validate_tag_name(text, max_length=12)
    assert (ok, reason) == (True, None)


@given(
    st.sampled_from(["#", ""]),
    st.text(alphabet="0123456789abcdefABCDEF", min_size=6, max_size=6),
)
def test_hex_color_like_tag_is_rejected(prefix: str, body: str):
    ok, reason = validate_tag_name(prefix + body, max_length=12)
    assert ok is False
    assert reason and ("hex 颜色" in reason or "英文" in reason)


def test_allowed_english_tags_are_valid():
    for tag in ALLOWED_ENGLISH_TAGS:
        assert validate_tag_name(tag, max_length=12) == (True, None)


@given(st.text(alphabet="abcdefg", min_size=3, max_size=8))
@example("abcdef")
def test_plain_english_word_is_rejected(word: str):
    if word.lower() in ALLOWED_ENGLISH_TAGS:
        return
    ok, reason = validate_tag_name(word, max_length=12)
    assert ok is False
    assert reason and "英文" in reason
