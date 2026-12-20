"""视频关键帧纯逻辑与排期推进的属性测试（Hypothesis）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from hypothesis import example, given, strategies as st

from app.services.scraper.xhs_author_schedules import _advance_next_run
from app.services import video_service as vs
from property_strategies import hex_hash64


@given(st.integers(min_value=0, max_value=30), st.integers(min_value=-2, max_value=40))
@example(5, 3)
@example(3, 1)
@example(0, 0)
def test_sample_frames_bounds_order_and_endpoints(count: int, max_n: int):
    frames = [Path(f"frame_{i:04d}.jpg") for i in range(count)]
    out = vs.sample_frames(frames, max_n)
    if max_n <= 0:
        assert out == frames
        return
    assert len(out) <= min(len(frames), max_n)
    assert len({p.name for p in out}) == len(out)
    indexes = [frames.index(p) for p in out]
    assert indexes == sorted(indexes)
    if frames:
        assert out[0] == frames[0]
    if max_n >= 2 and frames:
        assert out[-1] == frames[-1]


@given(hex_hash64, hex_hash64, hex_hash64)
@example("0000000000000000", "ffffffffffffffff", "0f0f0f0f0f0f0f0f")
def test_hamming_hex_is_a_metric(a: str, b: str, c: str):
    assert vs._hamming_hex(a, a) == 0
    ab = vs._hamming_hex(a, b)
    assert 0 <= ab <= 64
    assert vs._hamming_hex(b, a) == ab
    assert vs._hamming_hex(a, c) <= ab + vs._hamming_hex(b, c)


@given(st.text(max_size=20))
def test_hamming_hex_invalid_input_returns_max_distance(raw: str):
    assert vs._hamming_hex("not-hex", raw) == 64


@given(
    st.lists(
        st.text(alphabet="abcdefgh", min_size=1, max_size=8),
        min_size=0,
        max_size=10,
        unique=True,
    ),
    st.lists(
        st.floats(min_value=0, max_value=1000, allow_nan=False, allow_infinity=False),
        max_size=12,
    ),
    st.one_of(
        st.none(),
        st.floats(min_value=0, max_value=5000, allow_nan=False, allow_infinity=False),
    ),
    st.booleans(),
)
@example(["a"], [1.234], 10.0, False)
@example(["a", "b"], [], None, True)
def test_assign_frame_timestamps_contract(
    names: list[str], raw: list[float], duration: float | None, fallback: bool
):
    frames = [Path(f"{name}.jpg") for name in names]
    timestamps, source = vs._assign_frame_timestamps(frames, raw, duration, fallback_used=fallback)
    assert set(timestamps) == {f.name for f in frames}
    if len(raw) == len(frames):
        assert source == "ffmpeg"
        for frame, value in zip(frames, raw, strict=True):
            assert timestamps[frame.name] == round(float(value), 3)
        return
    assert source == "estimated"
    values = [timestamps[f.name] for f in frames]
    assert values == sorted(values)
    assert all(v >= 0 for v in values)
    if duration is not None and duration > 0:
        assert max(values, default=0.0) <= round(duration, 3)


@given(
    st.integers(min_value=1, max_value=1440),
    st.datetimes(min_value=datetime(2000, 1, 1), max_value=datetime(2030, 1, 1)),
    st.integers(min_value=0, max_value=2000),
)
@example(60, datetime(2026, 12, 20, 0, 0, 0), 0)
@example(1440, datetime(2026, 12, 20, 0, 0, 0), 1500)
def test_advance_next_run_keeps_rhythm_and_moves_future(interval: int, due: datetime, delta_minutes: int):
    now = due + timedelta(minutes=delta_minutes)
    nxt = _advance_next_run(interval, due, now)
    assert nxt > now
    assert (nxt - due) % timedelta(minutes=interval) == timedelta(0)
    assert _advance_next_run(interval, nxt, now) == nxt


@given(
    st.integers(min_value=1, max_value=1440),
    st.datetimes(min_value=datetime(2001, 1, 1), max_value=datetime(2030, 1, 1)),
    st.integers(min_value=1, max_value=1000),
)
def test_advance_next_run_keeps_future_due_time(interval: int, due: datetime, ahead: int):
    now = due - timedelta(minutes=ahead)
    assert _advance_next_run(interval, due, now) == due
