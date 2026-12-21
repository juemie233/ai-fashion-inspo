"""后台任务公共辅助（重试分类/退避/分片/批量分析上下文）属性测试（Hypothesis）。

覆盖可恢复错误关键词、指数退避上限、分片保序、全失败异常分类与消息口径、
模型 × Prompt 版本 × 是否应用标签上下文集合。
"""

from __future__ import annotations

import pytest
from hypothesis import example, given, strategies as st

from app.config import settings
from app.services.model_prompt import get_model_prompt, prompt_version
from app.services.task_runners import batch_analyze_helpers as bah
from app.services.task_runners.common import (
    PermanentTaskError,
    RecoverableTaskError,
    _analyze_concurrency,
    _chunked,
    _is_recoverable_error,
    _retry_delay,
)
from property_strategies import safe_tag_word

_RECOVERABLE_SAMPLES = (
    "超时",
    "无法连接 Ollama",
    "Ollama 返回异常",
    "返回空内容",
    "database is locked",
    "读取 Ollama 响应失败",
    "调用失败",
    "ConnectionResetError",
    "RemoteProtocolError",
    "Server disconnected",
    "broken pipe",
)
_PERMANENT_ALPHABET = "图片损坏文件不存在模型未安装请求被拒绝"


@given(st.text(max_size=40))
@example("")
@example("图片损坏")
@example("读取 Ollama 响应失败")
@example("database is locked")
def test_is_recoverable_error_returns_bool(message: str):
    assert isinstance(_is_recoverable_error(message), bool)
    if not message:
        assert _is_recoverable_error(message) is False


@given(st.sampled_from(_RECOVERABLE_SAMPLES), st.text(max_size=20), st.text(max_size=20))
@example("调用失败", "前缀", "后缀")
def test_recoverable_keyword_is_detected_wherever_it_appears(keyword: str, prefix: str, suffix: str):
    assert _is_recoverable_error(prefix + keyword + suffix) is True


@given(st.text(alphabet=_PERMANENT_ALPHABET, max_size=20))
@example("图片损坏")
@example("文件不存在")
@example("")
def test_permanent_error_text_is_not_recoverable(message: str):
    assert _is_recoverable_error(message) is False


@given(st.integers(min_value=1, max_value=20))
@example(1)
@example(2)
@example(10)
def test_retry_delay_exponential_and_capped(retry_count: int):
    expected = min(120, 30 * (4 ** (retry_count - 1)))
    assert _retry_delay(retry_count) == expected
    assert 30 <= _retry_delay(retry_count) <= 120
    if retry_count >= 2:
        assert _retry_delay(retry_count) == 120


@given(st.lists(st.integers(), max_size=25), st.integers(min_value=1, max_value=7))
@example([1, 2, 3], 2)
@example([], 3)
def test_chunked_preserves_order_and_sizes(values: list[int], size: int):
    snapshot = list(values)
    chunks = _chunked(values, size)
    assert isinstance(chunks, list)
    assert all(isinstance(chunk, list) and 0 < len(chunk) <= size for chunk in chunks)
    assert [item for chunk in chunks for item in chunk] == values
    assert len(chunks) == (len(values) + size - 1) // size
    assert values == snapshot


def test_analyze_concurrency_reads_settings_dynamically():
    out = _analyze_concurrency()
    assert out == max(1, int(settings.analyze_concurrency))
    assert out >= 1


@given(
    st.integers(min_value=0, max_value=10),
    st.integers(min_value=0, max_value=5),
    st.lists(
        st.tuples(safe_tag_word, st.one_of(st.none(), st.text(max_size=10))),
        max_size=5,
    ),
    st.lists(st.text(max_size=5), max_size=3),
    st.integers(min_value=0, max_value=5),
)
@example(3, 0, [("id1", "图片损坏")], [], 0)
@example(10, 0, [("id1", "超时"), ("id2", "图片损坏")], ["id1"], 2)
@example(10, 1, [("id1", "超时")], ["id1"], 0)
@example(10, 0, [], [], 0)
def test_raise_if_all_failed_contract(
    task_total: int,
    success_count: int,
    failed_items: list[tuple[str, str | None]],
    recoverable_failed: list[str],
    unavailable: int,
):
    should_raise = task_total != 0 and success_count == 0 and bool(failed_items)
    if not should_raise:
        bah._raise_if_all_failed(task_total, success_count, failed_items, recoverable_failed, unavailable)
        return
    expected_exc = RecoverableTaskError if recoverable_failed else PermanentTaskError
    with pytest.raises(expected_exc) as exc_info:
        bah._raise_if_all_failed(task_total, success_count, failed_items, recoverable_failed, unavailable)
    message = str(exc_info.value)
    assert f"失败 {len(failed_items)} 张" in message
    if unavailable:
        assert f"另有 {unavailable} 张分析源不可用被跳过" in message
    sample = failed_items[0][1] or "未知错误"
    assert sample in message


@given(
    st.one_of(
        st.none(),
        st.text(max_size=5),
        st.integers(),
        st.booleans(),
        st.lists(st.integers(), max_size=3),
    )
)
def test_analysis_contexts_non_dict_returns_empty(payload: object):
    assert bah._analysis_contexts(payload) == set()


@given(
    st.lists(
        st.fixed_dictionaries(
            {
                "model": st.text(max_size=8),
                "prompt": st.text(max_size=15),
            }
        ),
        min_size=1,
        max_size=3,
    ),
    st.booleans(),
)
@example([{"model": "qwen3-vl:8b", "prompt": "穿搭分析"}], True)
def test_analysis_contexts_combinations(combinations: list[dict], apply_tags: bool):
    payload = {"combinations": combinations, "apply_tags": apply_tags}
    expected = {
        (
            str(combo.get("model") or ""),
            prompt_version(combo["prompt"]),
            bool(apply_tags),
        )
        for combo in combinations
    }
    assert bah._analysis_contexts(payload) == expected


@given(st.one_of(st.just({}), st.just({"combinations": []}), st.just({"combinations": "bad"})))
@example({})
def test_analysis_contexts_default_batch_context(payload: dict):
    model = settings.ollama_vision_model
    expected = {(model, prompt_version(get_model_prompt(model)), True)}
    assert bah._analysis_contexts(payload) == expected
