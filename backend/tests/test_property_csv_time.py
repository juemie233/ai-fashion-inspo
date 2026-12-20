"""CSV 公式注入防护与时间格式化的属性测试（Hypothesis）。"""

from __future__ import annotations

import csv
import io
import re
from datetime import UTC, datetime

from hypothesis import example, given, strategies as st

from app.utils.csv_safety import sanitize_csv_cell
from app.utils.time import format_utc, utcnow, utcnow_iso
from property_strategies import csv_cell, formula_cell

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


@given(st.one_of(csv_cell, formula_cell))
@example("=cmd|' /C calc'!A0")
@example("=1+1")
@example("+8613800000000")
def test_sanitize_csv_cell_neutralizes_formula_prefix(value: str):
    out = sanitize_csv_cell(value)
    assert isinstance(out, str)
    if value.startswith(_FORMULA_PREFIXES):
        assert out == "'" + value
        assert out.startswith("'")
    else:
        assert out == value
    assert not out.startswith(_FORMULA_PREFIXES)
    assert sanitize_csv_cell(out) == out


def test_sanitize_csv_cell_handles_none_and_scalars():
    assert sanitize_csv_cell(None) == ""
    assert sanitize_csv_cell(42) == "42"
    assert sanitize_csv_cell(True) == "True"


@given(st.lists(st.text(max_size=30), min_size=2, max_size=6))
def test_csv_roundtrip_preserves_cells(cells: list[str]):
    buf = io.StringIO()
    csv.writer(buf).writerow(cells)
    parsed = list(csv.reader(io.StringIO(buf.getvalue())))
    assert parsed == [cells]


@given(st.lists(formula_cell, min_size=1, max_size=5))
def test_csv_roundtrip_after_sanitizing_is_safe(cells: list[str]):
    safe = [sanitize_csv_cell(cell) for cell in cells]
    buf = io.StringIO()
    csv.writer(buf).writerow(safe)
    parsed = list(csv.reader(io.StringIO(buf.getvalue())))
    assert parsed == [safe]
    assert all(not cell.startswith(_FORMULA_PREFIXES) for cell in parsed[0])


@given(
    st.datetimes(
        min_value=datetime(1000, 1, 1),
        max_value=datetime(9999, 12, 31, 23, 59, 59),
        timezones=st.none(),
    )
)
@example(datetime(2026, 12, 20, 8, 0, 0))
def test_format_utc_roundtrip_and_shape(dt: datetime):
    out = format_utc(dt)
    assert out is not None
    assert _UTC_RE.match(out)
    assert out == dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert format_utc(dt.replace(microsecond=0)) == out
    assert datetime.strptime(out, "%Y-%m-%dT%H:%M:%SZ") == dt.replace(microsecond=0)


def test_time_helpers_contract():
    assert format_utc(None) is None
    now = utcnow()
    assert now.tzinfo is None
    assert utcnow_iso().endswith("+00:00")
    parsed = datetime.fromisoformat(utcnow_iso())
    assert parsed.tzinfo == UTC
