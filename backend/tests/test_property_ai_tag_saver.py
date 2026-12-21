"""AI 打标落库辅助（``ai_tag_saver``）纯函数的属性测试（Hypothesis）。

覆盖 ``_as_list``、颜色前缀检测/剥离、item_type 输出解析、颜色归一与十六进制
推断、袜/鞋单品解析；已有缺陷（颜色前缀误判、颜色占位值）用 ``@example`` 固化。
"""

from __future__ import annotations

from hypothesis import example, given, strategies as st

from app.services.ai_tag_saver import (
    _as_list,
    _detect_color_prefix,
    _resolve_item_type_output,
    _strip_color_prefixes,
    guess_color_from_hex,
    normalize_color,
    parse_color_carry_item,
)
from app.utils.tag_compliance import (
    compose_colored_item_type,
    is_color_carry_item_type,
)
from app.utils.tag_normalizer import normalize_tag_name
from property_strategies import hex_color_lower, json_value

_COLOR_PREFIX_POOL = ["黑色", "白色", "米白色", "浅蓝色", "红色", "粉色"]
_PLACEHOLDERS = ["无", "无色", "无颜色", "未知", "不确定", "none", "NONE", "NULL", "N/A", "NA", "UNKNOWN"]


@given(st.one_of(json_value, st.tuples(st.integers(), st.text(max_size=3))))
@example(None)
@example([])
@example((1, 2))
@example("连衣裙")
def test_as_list_normalizes_scalars_and_sequences(value: object):
    out = _as_list(value)
    if value is None:
        assert out == []
    elif isinstance(value, list):
        assert out is value
    elif isinstance(value, tuple):
        assert out == list(value)
    else:
        assert out == [value]
    assert isinstance(out, list)


@given(
    st.text(max_size=10),
    st.one_of(st.just(""), st.text(alphabet="黑白色米红", max_size=2)),
    st.lists(
        st.text(alphabet="黑白色米红浅蓝", min_size=1, max_size=3),
        max_size=4,
    ),
)
@example("黑色连裤袜", "黑色", ["白色"])
@example("米白色衬衫", "", ["白色", "米白色"])
def test_detect_color_prefix_returns_longest_match(value: str, color: str, prefixes: list[str]):
    candidates: list[str] = []
    if color and len(value) > len(color) and value.startswith(color):
        candidates.append(color)
    for prefix in prefixes:
        if len(value) > len(prefix) and value.startswith(prefix):
            candidates.append(prefix)
    expected = max(candidates, key=len) if candidates else None
    assert _detect_color_prefix(value, color, prefixes) == expected


@given(
    st.text(max_size=10),
    st.one_of(st.just(""), st.sampled_from(["黑色", "白色", "无", "未知"])),
    st.lists(st.sampled_from(_COLOR_PREFIX_POOL), max_size=4),
)
@example("黑色连裤袜", "黑色", ["黑色", "白色"])
@example("白色黑色连衣裙", "", ["白色", "黑色"])
def test_strip_color_prefixes_contract(value: str, color: str, prefixes: list[str]):
    base, hits = _strip_color_prefixes(value, color, prefixes)
    assert isinstance(base, str)
    assert isinstance(hits, list)
    assert len(hits) <= 4
    allowed_hits = set(prefixes) | ({color} if color else set())
    assert all(hit in allowed_hits for hit in hits)
    if not hits:
        assert base == value


@given(
    st.text(max_size=8),
    st.text(max_size=8),
    st.lists(st.text(max_size=3), max_size=2),
    st.text(max_size=4),
)
@example("连裤袜", "", [], "白色")
@example("连裤袜", "连裤袜", [], "白色")
@example("黑色连裤袜", "连裤袜", ["黑色"], "黑色")
@example("连衣裙", "连衣裙", [], "白色")
@example("尖头细跟红底高跟鞋", "高跟鞋", [], "黑色")
def test_resolve_item_type_output_contract(
    item_type: str,
    base_type: str,
    hits: list[str],
    color: str,
):
    out = _resolve_item_type_output(item_type, base_type, hits, color)
    if not base_type:
        assert out == ("", "")
        return
    carry = is_color_carry_item_type(base_type) or is_color_carry_item_type(item_type)
    if hits:
        expected_display = item_type
    else:
        expected_display = compose_colored_item_type(item_type, color)
    expected_validation = expected_display if carry else item_type
    assert out == (expected_display, expected_validation)


@given(json_value)
@example([1, 2])
@example({"style": ["法式"]})
@example(" #FFFaF0 ")
def test_normalize_color_never_raises_and_returns_str(value: object):
    out = normalize_color(value)  # type: ignore[arg-type]
    assert isinstance(out, str)


@given(st.one_of(st.none(), st.text(max_size=20)))
@example("黑")
@example("纯黑")
@example("#黑色")
@example("BLACK")
@example("#FFFFFF")
@example("#FFFAF0")
def test_normalize_color_is_idempotent(value: str | None):
    once = normalize_color(value)
    assert normalize_color(once) == once


@given(hex_color_lower)
@example("#f1a0d6")
@example("#ff8fa3")
@example("#fffaF0")
def test_normalize_color_hex_case_insensitive_and_chinese(hex_value: str):
    lower = normalize_color(hex_value)
    upper = normalize_color(hex_value.upper())
    assert lower == upper
    assert lower != ""
    assert all("\u4e00" <= char <= "\u9fff" for char in lower)


@given(st.sampled_from(_PLACEHOLDERS), st.booleans())
@example("无", False)
@example("N/A", True)
@example("none", True)
def test_normalize_color_placeholders_return_empty(value: str, upper: bool):
    raw = value.upper() if upper else value.lower()
    assert normalize_color(raw) == ""
    assert normalize_color(f" {raw} ") == ""


@given(st.text(max_size=15))
@example("")
@example("#")
@example("#12")
@example("zzzzzz")
@example("#gggggg")
def test_guess_color_from_hex_never_raises(raw: str):
    out = guess_color_from_hex(raw)
    assert isinstance(out, str)
    if raw in ("", "#", "#12", "zzzzzz", "#gggggg"):
        assert out == ""


@given(hex_color_lower)
@example("#f00")
@example("#ff0000")
def test_guess_color_from_hex_valid_colors_are_case_insensitive(hex_value: str):
    lower = guess_color_from_hex(hex_value)
    upper = guess_color_from_hex(hex_value.upper())
    no_hash = guess_color_from_hex(hex_value.lstrip("#"))
    assert lower == upper == no_hash
    assert lower != ""
    assert all("\u4e00" <= char <= "\u9fff" for char in lower)


@given(st.tuples(*[st.sampled_from("0123456789abcdef") for _ in range(3)]).map(lambda parts: "".join(parts)))
@example("f00")
@example("abc")
def test_guess_color_from_hex_short_form_equals_expanded(short: str):
    expanded = "".join(char * 2 for char in short)
    assert guess_color_from_hex(f"#{short}") == guess_color_from_hex(f"#{expanded}")


@given(st.text(max_size=8), st.text(max_size=8))
@example("连衣裙", "黑色")
@example("连裤袜", "白色")
@example("黑色高跟鞋", "")
@example("黑色连裤袜", "无")
def test_parse_color_carry_item_contract(raw_type: str, raw_color: str):
    base, color = parse_color_carry_item(raw_type, raw_color)
    assert isinstance(base, str)
    assert isinstance(color, str)
    normalized_type = normalize_tag_name(raw_type.strip())
    if not normalized_type or not is_color_carry_item_type(normalized_type):
        assert (base, color) == ("", "")
        return
    assert base != ""
    normalized_color = normalize_color(raw_color.strip())
    if normalized_color:
        assert color == normalized_color
