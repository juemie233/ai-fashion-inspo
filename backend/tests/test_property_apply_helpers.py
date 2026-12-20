"""组合分析应用/回滚辅助（``apply_analysis_helpers``）纯函数的属性测试（Hypothesis）。

覆盖日志 id 归一/解析、快照读写宽容/严格双口径、日志成功判定、错误文案截断、
失败明细上限与 apply/rollback result 构造；关键边界用 ``@example`` 固化。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from hypothesis import example, given, strategies as st

from app.services.task_runners.apply_analysis_helpers import (
    APPLY_MODE_APPLY,
    APPLY_MODE_ROLLBACK,
    _MAX_FAILED_DETAILS,
    _build_apply_result,
    _build_rollback_result,
    _dump_snapshot,
    _failed_details,
    _log_succeeded,
    _normalize_log_ids,
    _parse_log_id,
    _read_snapshot,
    _require_snapshot,
    _short_error,
)
from app.services.task_runners.common import PermanentTaskError
from property_strategies import json_object

_COUNTS = st.integers(min_value=0, max_value=10**6)
_FAILED = st.lists(
    st.dictionaries(st.text(max_size=3), st.integers(), max_size=1),
    max_size=_MAX_FAILED_DETAILS + 10,
)


@given(
    st.integers(min_value=-(10**6), max_value=10**6),
    st.text(alphabet=" \t", max_size=2),
    st.text(alphabet=" \t", max_size=2),
)
@example(-1, "", "")
@example(0, " ", "\t")
def test_parse_log_id_parses_int_and_numeric_string(value: int, pad_left: str, pad_right: str):
    assert _parse_log_id(value) == value
    assert _parse_log_id(f"{pad_left}{value}{pad_right}") == value


@given(st.one_of(st.none(), st.booleans(), st.text(max_size=12)))
@example(None)
@example(True)
@example("")
@example("   ")
@example("1a")
@example(" 42 ")
def test_parse_log_id_invalid_returns_none(value: object):
    if value is None or isinstance(value, bool):
        expected = None
    else:
        text = str(value).strip()
        if not text:
            expected = None
        else:
            try:
                expected = int(text)
            except ValueError:
                expected = None
    assert _parse_log_id(value) == expected  # type: ignore[arg-type]


@given(
    st.lists(
        st.one_of(
            st.none(),
            st.booleans(),
            st.integers(min_value=-10, max_value=50),
            st.text(alphabet="0123456789 -", max_size=5),
        ),
        max_size=10,
    )
)
@example([1, " 1 ", "1", "abc", " abc ", None, True, "", 2])
def test_normalize_log_ids_matches_spec_and_is_idempotent(raw_ids: list):
    normalized: list[int | str] = []
    seen: set[tuple[str, int | str]] = set()
    for raw in raw_ids:
        if raw is None or isinstance(raw, bool):
            continue
        if isinstance(raw, int):
            key: tuple[str, int | str] = ("i", raw)
            value: int | str = raw
        else:
            text = str(raw).strip()
            if not text:
                continue
            try:
                value = int(text)
                key = ("i", value)
            except ValueError:
                value = text
                key = ("s", value)
        if key not in seen:
            seen.add(key)
            normalized.append(value)
    out = _normalize_log_ids(raw_ids)
    assert out == normalized
    assert _normalize_log_ids(out) == out


@given(st.lists(json_object, max_size=3))
@example([{"id": "1", "tag": "连衣裙", "score": 1.0}])
def test_snapshot_roundtrip_read_and_require(entries: list[dict]):
    dumped = _dump_snapshot(entries)
    batch = SimpleNamespace(id=1, snapshot=dumped)
    assert _read_snapshot(batch) == entries  # type: ignore[arg-type]
    assert _require_snapshot(batch) == entries  # type: ignore[arg-type]


def test_dump_snapshot_keeps_chinese_unescaped():
    dumped = _dump_snapshot([{"tag": "连衣裙"}])
    assert "连衣裙" in dumped
    assert "\\u" not in dumped


@given(st.one_of(st.none(), st.text(max_size=80)))
@example("not json")
@example("{}")
@example("123")
@example("[1, {}]")
def test_snapshot_readers_handle_arbitrary_text_without_unexpected_errors(raw: str | None):
    batch = SimpleNamespace(id=1, snapshot=raw)
    loose = _read_snapshot(batch)  # type: ignore[arg-type]
    assert isinstance(loose, list)
    assert all(isinstance(entry, dict) for entry in loose)
    try:
        strict = _require_snapshot(batch)  # type: ignore[arg-type]
    except PermanentTaskError:
        pass
    else:
        assert isinstance(strict, list)
        assert all(isinstance(entry, dict) for entry in strict)


@given(st.lists(st.one_of(json_object, st.integers(), st.none(), st.text(max_size=5)), max_size=4))
@example([{"a": 1}, 1, None, "x"])
@example([{"a": 1}, {"b": 2}])
def test_read_snapshot_filters_dicts_while_require_rejects_mixed(
    items: list[object],
):
    batch = SimpleNamespace(id=1, snapshot=json.dumps(items, ensure_ascii=False))
    assert _read_snapshot(batch) == [entry for entry in items if isinstance(entry, dict)]  # type: ignore[arg-type]
    if all(isinstance(entry, dict) for entry in items):
        assert _require_snapshot(batch) == items  # type: ignore[arg-type]
    else:
        with pytest.raises(PermanentTaskError):
            _require_snapshot(batch)  # type: ignore[arg-type]


@given(st.one_of(st.none(), st.text(max_size=15)))
@example(None)
@example("")
@example(" ")
def test_log_succeeded_contract(error: str | None):
    assert _log_succeeded(error) is (error is None or error == "")


@given(st.text(max_size=700))
@example("")
@example("   ")
@example("x" * 600)
def test_short_error_truncates_and_falls_back_to_class_name(message: str):
    out = _short_error(ValueError(message))
    expected_text = message.strip() or "ValueError"
    if len(expected_text) <= 500:
        assert out == expected_text
    else:
        assert out == expected_text[:500] + "…"
        assert len(out) == 501


@given(_FAILED)
@example([{"i": i} for i in range(_MAX_FAILED_DETAILS)])
@example([{"i": i} for i in range(_MAX_FAILED_DETAILS + 1)])
def test_failed_details_caps_and_sets_truncated(failed: list[dict]):
    details, truncated = _failed_details(failed)
    assert details == failed[:_MAX_FAILED_DETAILS]
    assert truncated is (len(failed) > _MAX_FAILED_DETAILS)
    assert len(details) <= _MAX_FAILED_DETAILS


@given(st.booleans(), _COUNTS, _COUNTS, _COUNTS, _COUNTS, _FAILED, st.integers(min_value=0, max_value=1000))
@example(True, 10, 8, 2, 0, [{"id": 1}], 99)
@example(False, 10, 8, 2, 0, [{"id": 1}], 99)
def test_build_result_contracts_for_apply_and_rollback(
    batch_present: bool,
    total: int,
    applied: int,
    failed_count: int,
    skipped: int,
    failed: list[dict],
    batch_id: int,
):
    batch = (
        SimpleNamespace(
            id=7,
            source_task_id=3,
            combo_key="combo",
            model_name="model",
            prompt_label="prompt",
            apply_task_id=9,
        )
        if batch_present
        else None
    )
    apply_result = _build_apply_result(
        batch=batch,  # type: ignore[arg-type]
        batch_id=batch_id,
        total_requested=total,
        applied_count=applied,
        failed_count=failed_count,
        skipped_count=skipped,
        failed=failed,
    )
    assert apply_result["mode"] == APPLY_MODE_APPLY
    assert apply_result["batch_id"] == (7 if batch_present else batch_id)
    assert apply_result["source_task_id"] == (3 if batch_present else None)
    assert apply_result["combo_key"] == ("combo" if batch_present else "")
    assert apply_result["model_name"] == ("model" if batch_present else "")
    assert apply_result["prompt_label"] == ("prompt" if batch_present else "")
    assert apply_result["total_requested"] == total
    assert apply_result["applied_count"] == applied
    assert apply_result["failed_count"] == failed_count
    assert apply_result["skipped_count"] == skipped
    assert apply_result["failed"] == failed[:_MAX_FAILED_DETAILS]
    assert apply_result["failed_truncated"] is (len(failed) > _MAX_FAILED_DETAILS)

    rollback_batch = SimpleNamespace(id=13, apply_task_id=9) if batch_present else None
    rollback_result = _build_rollback_result(
        batch=rollback_batch,  # type: ignore[arg-type]
        batch_id=batch_id,
        total_requested=total,
        restored_count=applied,
        failed_count=failed_count,
        skipped_count=skipped,
        failed=failed,
    )
    assert rollback_result["mode"] == APPLY_MODE_ROLLBACK
    assert rollback_result["batch_id"] == (13 if batch_present else batch_id)
    assert rollback_result["source_apply_task_id"] == (9 if batch_present else None)
    assert rollback_result["total_requested"] == total
    assert rollback_result["restored_count"] == applied
    assert rollback_result["failed_count"] == failed_count
    assert rollback_result["skipped_count"] == skipped
    assert rollback_result["failed"] == failed[:_MAX_FAILED_DETAILS]
    assert rollback_result["failed_truncated"] is (len(failed) > _MAX_FAILED_DETAILS)
