"""AI 响应解析纯函数（``ai_parser``）的属性测试（Hypothesis）。

覆盖：任意文本解析不抛异常、合法 JSON 直通、截断修复与括号平衡、
去尾部逗号的字符串感知（含 `@example` 回归种子）、裸词数组/Python set 修复、
is_outfit 严格解析、递归标签提取过滤与「合法但全空」判定。
"""

from __future__ import annotations

import json

from hypothesis import example, given, strategies as st

from app.config import settings
from app.services.ai_parser import (
    _strip_trailing_commas,
    extract_tag_names,
    fix_python_sets,
    is_empty_tag_payload,
    looks_truncated,
    parse_analysis_response,
    parse_is_outfit,
    quote_bare_array_words,
    repair_truncated_json,
)
from app.utils.style_rules import enforce_jk_style_rule
from app.utils.tag_normalizer import ALLOWED_ENGLISH_TAGS
from property_strategies import (
    json_object,
    json_value,
    safe_tag_word,
)

_OUTFIT_TRUE = ("true", "1", "是", "yes", "y")
_OUTFIT_FALSE = ("false", "0", "否", "no", "n")


@given(st.text(max_size=200))
@example('{"style": ["法式"], "items": [{"type": "连衣裙"}], "dominant_colors": ["#FFFFFF"]}')
@example('```json\n{"style": ["日系"] /* 注释 */}\n```')
@example('{bad json} {"style": ["法式"], "items": []}')
@example("{oops: 1}")
@example("完全不是 JSON")
def test_parse_analysis_response_never_raises_and_returns_dict(raw: str):
    assert isinstance(parse_analysis_response(raw), dict)


@given(json_object)
@example({"style": ["法式"], "items": [{"type": "连衣裙"}]})
@example({"style": ["JK制服"], "items": [{"type": "白色衬衫"}]})
def test_parse_valid_json_object_passes_through_jk_rule(obj: dict):
    raw = json.dumps(obj, ensure_ascii=False)
    assert parse_analysis_response(raw) == enforce_jk_style_rule(obj)


@given(st.text(max_size=200))
@example('{"style": ["日系"], "fit": {"法式", "宽松"}}')
@example('{"style": ["日系"] /* 注释 */}')
def test_parse_result_is_stable_when_reparsed(raw: str):
    data = parse_analysis_response(raw)
    assert parse_analysis_response(json.dumps(data, ensure_ascii=False)) == data


@given(json_value)
@example(["黑,}"])
@example({"a": 1, "b": "x,y}"})
@example([{"\\": None}])
def test_strip_trailing_commas_keeps_valid_json_unchanged(value: object):
    raw = json.dumps(value, ensure_ascii=False)
    assert _strip_trailing_commas(raw) == raw


_json_container = st.one_of(
    st.lists(json_value, max_size=4),
    st.dictionaries(st.text(max_size=8), json_value, max_size=4),
)


@given(_json_container)
@example(["黑,}"])
@example([1, 2])
@example([{"\\": None}])
def test_strip_trailing_commas_removes_structural_trailing_comma(value: object):
    raw = json.dumps(value, ensure_ascii=False)
    tail = raw[-1]
    assert tail in ("]", "}")
    with_comma = raw[:-1] + "," + tail
    assert _strip_trailing_commas(with_comma) == raw


@given(st.text(max_size=120))
@example('{"style": ["法式"], "fit": ["宽')
@example(r'{"a": "x\"y')
@example('{"a": {"b": 1}')
@example("没有花括号")
@example("")
def test_repair_truncated_json_never_raises_and_balances(text: str):
    repaired = repair_truncated_json(text)
    if "{" not in text:
        assert repaired is None
        return
    if repaired is not None:
        assert repaired.startswith("{")
        assert looks_truncated(repaired) is False


@given(json_object)
@example({"style": ["法式"], "fit": ["宽松"]})
@example({"a": {"b": [1, "x,}"]}})
def test_repair_missing_closing_brace_recovers_object(obj: dict):
    raw = json.dumps(obj, ensure_ascii=False)
    if not raw.startswith("{"):
        return
    repaired = repair_truncated_json(raw[:-1])
    assert repaired is not None
    assert json.loads(repaired) == obj


@given(json_value)
@example({"style": ["法式"]})
@example(["[", "]", '"', "x\\", "a,b}"])
def test_looks_truncated_is_false_for_valid_json(value: object):
    assert looks_truncated(json.dumps(value, ensure_ascii=False)) is False


@given(st.text(max_size=120))
@example('{"style": ["法式"]')
@example('{"a": "q\\"q')
@example("")
def test_looks_truncated_returns_bool(raw: str):
    result = looks_truncated(raw)
    assert isinstance(result, bool)
    if raw == "":
        assert result is False
    if raw == '{"a": "q\\"q':
        assert result is True


@given(st.lists(safe_tag_word, min_size=0, max_size=4))
@example(["宽松"])
@example(["阔腿", "运动风"])
def test_quote_bare_array_words_produces_valid_json(words: list[str]):
    raw = "[" + ", ".join(words) + "]"
    out = quote_bare_array_words(raw)
    assert json.loads(out) == words
    assert quote_bare_array_words(out) == out


@given(st.text(max_size=120))
@example("[宽松]")
@example('["宽松"]')
@example("[阔腿, 运动风]")
def test_quote_bare_array_words_never_raises_and_is_idempotent(raw: str):
    once = quote_bare_array_words(raw)
    assert isinstance(once, str)
    assert quote_bare_array_words(once) == once


@given(st.lists(safe_tag_word, min_size=1, max_size=3))
@example(["过膝"])
@example(["V领", "短袖"])
def test_fix_python_sets_produces_valid_json(words: list[str]):
    raw = "{" + ", ".join(json.dumps(w, ensure_ascii=False) for w in words) + "}"
    out = fix_python_sets(raw)
    parsed = json.loads(out)
    assert parsed == (words[0] if len(words) == 1 else words)


@given(st.text(max_size=120))
@example('{"过膝"}')
@example('{"V领", "短袖"}')
@example('{"a": "b"}')
@example("普通文本")
def test_fix_python_sets_never_raises_and_is_idempotent(raw: str):
    once = fix_python_sets(raw)
    assert isinstance(once, str)
    assert fix_python_sets(once) == once


@given(json_value)
@example(True)
@example("  TRUE  ")
@example(" NO ")
@example("不确定")
@example(None)
@example(1)
@example(0)
def test_parse_is_outfit_result_type_and_booleans(value: object):
    out = parse_is_outfit(value)
    assert out is None or isinstance(out, bool)
    if isinstance(value, bool):
        assert out is value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        assert out is bool(value)


@given(
    st.sampled_from(_OUTFIT_TRUE),
    st.sampled_from(["", " ", "\t", "\n  "]),
    st.booleans(),
)
@example("true", "  ", True)
@example("是", "", False)
def test_parse_is_outfit_true_tokens_ignoring_space_and_case(token: str, pad: str, upper: bool):
    text = pad + (token.upper() if upper else token) + pad
    assert parse_is_outfit(text) is True


@given(
    st.sampled_from(_OUTFIT_FALSE),
    st.sampled_from(["", " ", "\t"]),
    st.booleans(),
)
def test_parse_is_outfit_false_tokens_ignoring_space_and_case(token: str, pad: str, upper: bool):
    text = pad + (token.upper() if upper else token) + pad
    assert parse_is_outfit(text) is False


@given(json_value)
@example("宽松，修身")
@example("室内拍摄（棚拍）")
@example("#F4D0A3")
@example({"face": True, "风格": "法式"})
@example("CleanFit")
@example("一二三四五六七八九十甲乙")
@example("一二三四五六七八九十甲乙丙")
def test_extract_tag_names_returns_filtered_strings(value: object):
    tags = extract_tag_names(value)
    assert isinstance(tags, list)
    max_len = settings.tag_name_max_length
    for tag in tags:
        assert isinstance(tag, str)
        assert 2 <= len(tag) <= max_len
        assert not any(c in tag for c in "。！？…~")
        assert not tag.startswith("#")
        assert not tag.isdigit()
        assert not (len(tag) == 6 and all(c in "0123456789ABCDEFabcdef" for c in tag))
        if tag.isascii() and not any(c.isdigit() for c in tag):
            assert tag.lower() in ALLOWED_ENGLISH_TAGS


@given(json_object)
@example({"style": [], "items": [], "dominant_colors": []})
@example({"style": [], "items": ["阔腿裤"]})
@example({"negative": None, "note": "", "count": 0})
@example({})
def test_is_empty_tag_payload_definition(data: dict):
    expected = bool(data) and all(not value for value in data.values())
    assert is_empty_tag_payload(data) is expected
