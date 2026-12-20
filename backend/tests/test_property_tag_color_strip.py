"""标签颜色剥离与分片纯函数的属性测试（Hypothesis）。

覆盖 ``tag_color_strip`` 的前缀剥离/分片/摘要/时间序列化，以及
``ai_tag_saver.base_item_type_for_compare`` 的袜类/鞋靴颜色前缀剥离契约。
"""

from __future__ import annotations

from datetime import datetime

from hypothesis import example, given, strategies as st

from app.services.ai_tag_saver import (
    base_item_type_for_compare,
    DEFAULT_COLOR_PREFIXES,
)
from app.services.tag_color_strip import (
    _chunks,
    _iso_datetime,
    _strip_color_prefix,
    _summarize,
)
from property_strategies import json_value


@given(
    st.text(max_size=8),
    st.lists(
        st.text(alphabet="黑色白色米浅蓝红", min_size=1, max_size=3),
        max_size=4,
    ),
)
@example("黑色连衣裙", ["黑色", "白色"])
@example("黑色", ["黑色"])
@example("米白色衬衫", ["白色", "米白色"])
@example("", ["黑色"])
def test_strip_color_prefix_contract(name: str, prefixes: list[str]):
    base, hit = _strip_color_prefix(name, prefixes)
    expected: tuple[str, str | None] = (name, None)
    for prefix in prefixes:
        if name.startswith(prefix) and len(name) > len(prefix):
            expected = (name[len(prefix) :], prefix)
            break
    assert (base, hit) == expected


@given(st.lists(json_value, max_size=12), st.integers(min_value=1, max_value=5))
@example([1, 2, 3], 2)
@example([], 3)
def test_chunks_preserve_order_and_size(values: list, size: int):
    chunks = list(_chunks(values, size))
    assert all(isinstance(chunk, list) and 0 < len(chunk) <= size for chunk in chunks)
    assert [item for chunk in chunks for item in chunk] == values
    assert len(chunks) == (len(values) + size - 1) // size


@given(
    st.lists(
        st.fixed_dictionaries({"action": st.sampled_from(["rename", "merge", "skip", "other"])}),
        max_size=8,
    ),
    st.integers(min_value=0, max_value=5),
    st.integers(min_value=0, max_value=5),
)
@example([{"action": "rename"}, {"action": "skip"}], 1, 2)
@example([], 0, 0)
def test_summarize_plans_counts(plans: list[dict], alias_skipped: int, cross_category_skipped: int):
    out = _summarize(plans, alias_skipped, cross_category_skipped)
    assert out == {
        "renamed": sum(1 for plan in plans if plan["action"] == "rename"),
        "merged": sum(1 for plan in plans if plan["action"] == "merge"),
        "skipped": sum(1 for plan in plans if plan["action"] == "skip"),
        "alias_skipped": alias_skipped,
        "cross_category_skipped": cross_category_skipped,
    }


@given(
    st.datetimes(
        min_value=datetime(2000, 1, 1),
        max_value=datetime(2030, 1, 1),
    )
)
@example(datetime(2026, 12, 20, 0, 0, 0))
def test_iso_datetime_formats_datetime(value: datetime):
    assert _iso_datetime(value) == value.isoformat()


@given(st.one_of(st.none(), st.integers(), st.text(max_size=6)))
def test_iso_datetime_falls_back_for_non_datetime(value: object):
    if value is None:
        assert _iso_datetime(value) is None
    else:
        assert _iso_datetime(value) == str(value)


@given(
    st.sampled_from(["黑色", "白色", "米白色", "浅蓝色", "红色", "粉色"]),
    st.sampled_from(["连裤袜", "过膝袜", "高跟鞋", "短靴"]),
)
@example("白色", "连裤袜")
@example("红色", "高跟鞋")
def test_base_item_type_for_compare_strips_custom_color_prefix(prefix: str, base: str):
    assert base_item_type_for_compare(prefix + base, [prefix]) == base
    assert base_item_type_for_compare(prefix + base, [prefix]) != prefix + base


@given(st.sampled_from(DEFAULT_COLOR_PREFIXES))
@example("白色")
@example("黑色")
def test_base_item_type_for_compare_uses_default_prefixes(prefix: str):
    assert base_item_type_for_compare(prefix + "连裤袜") == "连裤袜"
    assert base_item_type_for_compare(prefix + "高跟鞋") == "高跟鞋"
