"""若干工具纯函数的属性测试（Hypothesis）。

覆盖袜类定向验证解析、标签去重缓存 key、任务 result 摘要裁剪（预算/优先字段/
回退标记），固化 8KB 前缀截断导致摘要变空与缓存 key 口径回归。
"""

from __future__ import annotations

import hashlib
import json

from hypothesis import example, given, strategies as st

from app.services.ai_service.sock_verify import (
    RISK_SOCK_MARKERS,
    _SAFE_SOCK_MARKERS,
    _extract_color_prefix,
    _parse_verdict,
    _replace_type,
    find_risky_sock_types,
)
from app.services.tag_dedupe_cache import compute_cache_key
from app.utils import task_summary
from property_strategies import json_value

_VERDICTS = ("过膝袜", "大腿袜", "长筒袜", "连裤袜", "无袜子", "不确定")
_SOCK_PIECES = "黑色白色蕾丝过膝袜大腿长筒连裤中筒短吊带连衣裙"


@given(
    st.one_of(
        st.none(),
        st.text(max_size=5),
        st.booleans(),
        st.integers(),
        st.dictionaries(
            st.sampled_from(["items"]),
            st.one_of(
                st.text(max_size=5),
                st.lists(
                    st.one_of(
                        st.text(max_size=5),
                        st.integers(),
                        st.none(),
                        st.dictionaries(
                            st.sampled_from(["type", "color"]),
                            st.text(alphabet=_SOCK_PIECES, max_size=8),
                            max_size=2,
                        ),
                    ),
                    max_size=5,
                ),
            ),
            max_size=1,
        ),
    )
)
@example({"items": [{"type": "黑色过膝袜"}]})
@example({"items": [{"type": "黑色吊带袜"}]})
@example({"items": "黑色过膝袜"})
@example(None)
def test_find_risky_sock_types_contract(tags_data: object):
    out = find_risky_sock_types(tags_data)  # type: ignore[arg-type]
    assert isinstance(out, list)
    assert all(isinstance(item, str) for item in out)
    if not isinstance(tags_data, dict) or not isinstance(tags_data.get("items"), list):
        assert out == []
        return
    expected: list[str] = []
    for item in tags_data["items"]:
        if not isinstance(item, dict):
            continue
        type_name = str(item.get("type", ""))
        if any(marker in type_name for marker in RISK_SOCK_MARKERS) and not any(
            marker in type_name for marker in _SAFE_SOCK_MARKERS
        ):
            expected.append(type_name)
    assert out == expected


@given(st.text(max_size=15))
@example("黑色过膝袜")
@example("过膝袜")
@example("连衣裙")
@example("")
def test_extract_color_prefix_contract(type_name: str):
    index = len(type_name)
    for marker in RISK_SOCK_MARKERS:
        found = type_name.find(marker)
        if 0 <= found < index:
            index = found
    expected = type_name[:index] if index > 0 else ""
    assert _extract_color_prefix(type_name) == expected


@given(st.text(max_size=12), st.sampled_from(["连裤袜", "过膝袜", "无袜子"]))
@example("黑色过膝袜", "连裤袜")
@example("过膝袜", "连裤袜")
def test_replace_type_keeps_color_prefix(type_name: str, target: str):
    color = _extract_color_prefix(type_name)
    expected = f"{color}{target}" if color else target
    assert _replace_type(type_name, target) == expected


@given(st.text(max_size=80))
@example('{"sock": "连裤袜"}')
@example('{"sock": 连裤袜}')
@example("不好意思，我看图后觉得是连裤袜")
@example("")
def test_parse_verdict_never_raises_and_returns_known_or_none(raw: str):
    out = _parse_verdict(raw)
    assert out is None or out in _VERDICTS


@given(
    st.sampled_from(_VERDICTS),
    st.text(alphabet=" \t\nabc", max_size=3),
)
@example("连裤袜", "")
@example("无袜子", "  ")
def test_parse_verdict_accepts_valid_verdicts(verdict: str, pad: str):
    raw = pad + json.dumps({"sock": verdict}, ensure_ascii=False) + pad
    assert _parse_verdict(raw) == verdict


@given(st.text(alphabet="abc水手服", min_size=1, max_size=4))
@example("水手服")
@example("abc")
def test_parse_verdict_rejects_unknown_word(word: str):
    if word in _VERDICTS:
        return
    assert _parse_verdict(json.dumps({"sock": word}, ensure_ascii=False)) is None


@given(
    st.text(max_size=30),
    st.floats(min_value=-10, max_value=10, allow_nan=False, allow_infinity=False),
)
@example("2026-12-20T00:00:00Z", 0.75)
@example("", 0.0)
def test_compute_cache_key_contract(tags_last_modified: str, threshold: float):
    key = compute_cache_key(tags_last_modified, threshold)
    expected = hashlib.sha256(f"{tags_last_modified}:{threshold:.2f}".encode()).hexdigest()[:16]
    assert key == expected
    assert len(key) == 16
    assert all(char in "0123456789abcdef" for char in key)
    assert compute_cache_key(tags_last_modified, threshold) == key
    assert compute_cache_key(tags_last_modified + "x", threshold) != key


_TRIM_VALUE = st.recursive(
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(min_value=-1000, max_value=1000),
        st.text(max_size=520),
    ),
    lambda children: st.one_of(
        st.lists(children, max_size=12),
        st.dictionaries(st.text(max_size=5), children, max_size=42),
    ),
    max_leaves=12,
)


@given(_TRIM_VALUE)
@example("x" * 600)
@example(list(range(12)))
@example({str(i): i for i in range(45)})
@example({"a": ["x" * 600]})
def test_trim_contract_and_idempotence(value: object):
    out = task_summary._trim(value)
    assert task_summary._trim(out) == out
    if isinstance(value, str):
        if len(value) <= task_summary.STRING_LIMIT:
            assert out == value
        else:
            assert out == value[: task_summary.STRING_LIMIT] + "…"
            assert len(out) == task_summary.STRING_LIMIT + 1
    elif isinstance(value, list):
        assert isinstance(out, list)
        assert len(out) <= task_summary.LIST_LIMIT
        assert out == [task_summary._trim(item) for item in value[: task_summary.LIST_LIMIT]]
    elif isinstance(value, dict):
        assert isinstance(out, dict)
        assert len(out) <= task_summary.DICT_LIMIT
        assert list(out.keys()) == [str(key) for key in list(value.keys())[: task_summary.DICT_LIMIT]]
        assert out == {
            str(key): task_summary._trim(item) for key, item in list(value.items())[: task_summary.DICT_LIMIT]
        }
    else:
        assert out == value


@given(st.dictionaries(st.text(max_size=5), json_value, max_size=20))
@example({"done": 1, "message": "ok"})
@example({"items": list(range(100))})
def test_summarize_result_contract_and_idempotence(result: dict):
    out = task_summary.summarize_result(result)
    if not result:
        assert out is None
        return
    assert isinstance(out, dict)
    assert out is result or task_summary._serialized_len(out) <= task_summary.SUMMARY_LIMIT
    assert task_summary.summarize_result(out) == out


@given(st.text(max_size=9000), st.lists(st.integers(), max_size=50))
@example("x" * 9000, list(range(50)))
def test_summarize_result_oversize_respects_budget_and_keeps_priority(text_value: str, items: list[int]):
    result = {
        "done": 1,
        "message": "完成",
        "text": text_value,
        "items": items,
        "big": "z" * 600,
    }
    out = task_summary.summarize_result(result)
    assert out is not None
    assert task_summary._serialized_len(out) <= task_summary.SUMMARY_LIMIT
    assert out.get("done") == 1
    assert out.get("message") == "完成"


@example({"errors": ["e" * 500] * 10, "notices": ["n" * 500] * 10, "results": ["r" * 500] * 10})
@given(
    st.lists(st.text(min_size=450, max_size=550), min_size=8, max_size=10),
)
def test_summarize_result_priority_fields_too_large_falls_back(
    payload: list[str],
):
    result = {
        "errors": payload,
        "notices": payload,
        "results": payload,
    }
    out = task_summary.summarize_result(result)
    assert out == {
        "_truncated": True,
        "message": "结果过大，完整内容见任务详情",
    }


@given(json_value)
def test_summarize_result_invalid_input_returns_none(value: object):
    if isinstance(value, dict) and value:
        return
    assert task_summary.summarize_result(value) is None  # type: ignore[arg-type]
