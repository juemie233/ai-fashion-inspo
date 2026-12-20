"""标签合规规则（``tag_compliance``）纯函数的属性测试（Hypothesis）。

覆盖：四类裸词判定与组合、原因码分类与存量口径、袜类/鞋类单品识别、
颜色合成幂等与已带颜色语义、原型边界与固定回归样例（``@example``）。
"""

from __future__ import annotations

from hypothesis import example, given, strategies as st

from app.utils.tag_compliance import (
    COLOR_HINTS,
    HOSIERY_LENGTH_HINTS,
    HOSIERY_SHORT_ITEM_NAMES,
    HOSIERY_TYPE_SUFFIXES,
    NONCOMPLIANT_REASONS,
    SHOE_BARE_WORDS,
    SHOE_ITEM_SUFFIXES,
    SKIRT_LENGTH_WORDS,
    classify_noncompliant,
    classify_noncompliant_stored,
    compose_colored_item_type,
    is_bare_garment_word,
    is_bare_hosiery_word,
    is_bare_shoe_word,
    is_bare_skirt_word,
    is_color_carry_item_type,
    is_hosiery_item_name,
    is_lengthless_silk_word,
    is_shoe_item_name,
    item_type_has_color_word,
)
from property_strategies import tag_text

_PREDICATES = (
    is_bare_hosiery_word,
    is_lengthless_silk_word,
    is_bare_skirt_word,
    is_bare_shoe_word,
    is_hosiery_item_name,
    is_shoe_item_name,
    is_color_carry_item_type,
    is_bare_garment_word,
)


@given(st.text(max_size=30))
@example("丝袜")
@example("白色袜子")
@example("光腿神器")
@example("尖头细跟红底高跟鞋")
@example("")
def test_all_predicates_return_bool_without_raising(name: str):
    for predicate in _PREDICATES:
        assert isinstance(predicate(name), bool)


@given(tag_text)
@example("丝袜")
@example("黑色丝袜")
@example("短裙")
@example("高跟鞋")
def test_bare_garment_word_is_union_of_four_rules(name: str):
    expected = (
        is_bare_hosiery_word(name)
        or is_lengthless_silk_word(name)
        or is_bare_skirt_word(name)
        or is_bare_shoe_word(name)
    )
    assert is_bare_garment_word(name) is expected


@given(tag_text)
@example("丝袜")
@example("黑色丝袜")
@example("迷你短裙")
@example("高跟鞋")
@example("针织衫")
def test_classify_noncompliant_matches_predicates_and_reason_table(name: str):
    if is_bare_hosiery_word(name):
        expected = "bare_hosiery"
    elif is_lengthless_silk_word(name):
        expected = "lengthless_silk"
    elif is_bare_skirt_word(name):
        expected = "bare_skirt"
    elif is_bare_shoe_word(name):
        expected = "bare_shoe"
    else:
        expected = None
    reason = classify_noncompliant(name)
    assert reason == expected
    if reason is not None:
        assert reason in NONCOMPLIANT_REASONS


@given(tag_text)
@example("袜子")
@example("过膝袜")
@example("黑色丝袜")
@example("黑色连裤丝袜")
@example("高跟鞋")
@example("短裙")
def test_stored_classification_is_subset_and_length_aware(name: str):
    stored = classify_noncompliant_stored(name)
    assert stored in (None, "bare_hosiery", "lengthless_silk")
    if stored is not None:
        assert stored in NONCOMPLIANT_REASONS
        assert classify_noncompliant(name) is not None
    # 不命中袜类裸词 / 缺长度丝袜的，在存量口径一律合法（鞋/裙基础名不误报）
    if not is_bare_hosiery_word(name) and not is_lengthless_silk_word(name):
        assert stored is None
    if stored == "bare_hosiery":
        assert is_bare_hosiery_word(name)
        assert not any(hint in name for hint in HOSIERY_LENGTH_HINTS)
    if stored == "lengthless_silk":
        assert is_lengthless_silk_word(name)


@given(st.text(max_size=25))
@example("白色袜子")
@example("白色过膝袜")
@example("黑丝")
@example("光腿神器")
@example("靴子")
@example("红色细跟高跟鞋")
def test_color_carry_item_type_is_union_of_hosiery_and_shoe(name: str):
    assert is_color_carry_item_type(name) is (is_hosiery_item_name(name) or is_shoe_item_name(name))


@given(st.text(max_size=20), st.sampled_from(HOSIERY_TYPE_SUFFIXES))
@example("", "袜子")
@example("黑色", "过膝袜")
@example("", "丝袜")
def test_hosiery_suffix_always_recognized(prefix: str, suffix: str):
    name = prefix + suffix
    assert is_hosiery_item_name(name) is True
    assert is_color_carry_item_type(name) is True


@given(st.text(max_size=20), st.sampled_from(SHOE_ITEM_SUFFIXES))
@example("", "鞋子")
@example("切尔西", "靴")
@example("红色细跟高跟", "鞋")
def test_shoe_suffix_always_recognized(prefix: str, suffix: str):
    name = prefix + suffix
    assert is_shoe_item_name(name) is True
    assert is_color_carry_item_type(name) is True


@given(st.sampled_from(sorted(HOSIERY_SHORT_ITEM_NAMES)))
@example("黑丝")
@example("肉丝")
def test_hosiery_short_names_are_color_carry(short: str):
    assert is_hosiery_item_name(short) is True
    assert is_color_carry_item_type(short) is True


@given(tag_text)
@example("丝袜")
@example("白色袜子")
@example("黑丝连裤袜")
def test_bare_hosiery_definition(name: str):
    expected = name.endswith(HOSIERY_TYPE_SUFFIXES) and not any(hint in name for hint in COLOR_HINTS)
    assert is_bare_hosiery_word(name) is expected


@given(st.text(max_size=12), st.sampled_from(HOSIERY_TYPE_SUFFIXES), st.sampled_from(COLOR_HINTS))
@example("", "丝袜", "黑")
def test_color_hinted_hosiery_is_not_bare(prefix: str, suffix: str, hint: str):
    assert is_bare_hosiery_word(prefix + hint + suffix) is False


@given(tag_text)
@example("黑色丝袜")
@example("黑色连裤丝袜")
@example("肉色半透明肤色丝袜")
def test_lengthless_silk_definition(name: str):
    expected = name.endswith("丝袜") and not any(hint in name for hint in HOSIERY_LENGTH_HINTS)
    assert is_lengthless_silk_word(name) is expected


@given(st.text(max_size=12), st.sampled_from(HOSIERY_LENGTH_HINTS))
@example("黑色", "连裤")
@example("肉色半透明", "过膝")
def test_silk_with_length_hint_is_not_lengthless(prefix: str, hint: str):
    assert is_lengthless_silk_word(prefix + hint + "丝袜") is False


@given(st.lists(st.sampled_from(SKIRT_LENGTH_WORDS), min_size=1, max_size=4))
@example(["迷你", "短"])
@example(["超短"])
def test_skirt_length_combinations_are_bare(parts: list[str]):
    name = "".join(parts) + "裙"
    assert is_bare_skirt_word(name) is True
    assert is_bare_skirt_word("黑" + name) is False


@given(tag_text)
@example("高跟鞋")
@example("尖头细跟高跟鞋")
@example("短裙")
def test_bare_skirt_and_shoe_require_suffix_or_exact_table(name: str):
    assert is_bare_skirt_word(name) is (name.endswith("裙") and _only_skirt_length_words(name[:-1]))
    assert is_bare_shoe_word(name) is (name in SHOE_BARE_WORDS)


def _only_skirt_length_words(rest: str) -> bool:
    while rest:
        for word in SKIRT_LENGTH_WORDS:
            if rest.startswith(word):
                rest = rest[len(word) :]
                break
        else:
            return False
    return True


@given(tag_text)
@example("尖头细跟红底高跟鞋")
@example("小白鞋")
@example("黑丝")
def test_item_type_has_color_word_without_color_uses_color_hints(name: str):
    assert item_type_has_color_word(name) is any(hint in name for hint in COLOR_HINTS)


@given(tag_text, st.one_of(st.just(""), st.text(max_size=6)))
@example("尖头细跟红底高跟鞋", "黑色")
@example("红底高跟鞋", "黑色")
@example("小白鞋", "白色")
@example("白色连裤袜", "白色")
@example("黑丝", "黑色")
def test_compose_colored_item_type_contract(base: str, color: str):
    out = compose_colored_item_type(base, color)
    assert isinstance(out, str)
    if not base:
        assert out == ""
    elif not color or item_type_has_color_word(base, color):
        assert out == base
    else:
        assert out == f"{color}{base}"
    # 幂等：合成结果再次合成不变；非空 base+color 的结果一定带该颜色语义
    assert compose_colored_item_type(out, color) == out
    if base and color:
        assert item_type_has_color_word(out, color) is True
