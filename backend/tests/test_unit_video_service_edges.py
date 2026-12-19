"""视频关键帧服务（``video_service``）的边界分支补充测试。

覆盖：ffmpeg 日志/异常清理、缓存校验异常、元数据写入降级、ffprobe 各类失败、
原子发布回退、提取降级、时间戳/时长解析、向量帧解析与内容过滤回退。
"""

from __future__ import annotations

import asyncio
import builtins
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import video_service as vs


@pytest.fixture(autouse=True)
def _tmp_storage(tmp_path, monkeypatch):
    monkeypatch.setattr(vs.settings, "storage_root", tmp_path)
    monkeypatch.setattr(vs.settings, "keyframes_dir", tmp_path / "keyframes")
    monkeypatch.setattr(vs.settings, "keyframe_scene_threshold", 0)
    monkeypatch.setattr(vs.settings, "keyframe_interval_seconds", 30)
    monkeypatch.setattr(vs.settings, "keyframe_max_frames", 60)
    monkeypatch.setattr(vs.settings, "video_analysis_min_frames", 3)
    monkeypatch.setattr(vs.settings, "video_analysis_max_frames", 3)
    monkeypatch.setattr(vs.settings, "video_vector_max_frames", 3)
    vs._prewarm_tasks.clear()
    return tmp_path


def _frame(dir_path: Path, name: str = "frame_001.jpg", data: bytes = b"jpeg") -> Path:
    dir_path.mkdir(parents=True, exist_ok=True)
    path = dir_path / name
    path.write_bytes(data)
    return path


class _RunProc:
    def __init__(self, *, wait_exc=None, returncode=0):
        self.returncode = returncode
        self._wait_exc = wait_exc
        self.killed = 0
        self.wait_calls = 0

    def kill(self):
        self.killed += 1

    async def wait(self):
        self.wait_calls += 1
        if self._wait_exc is not None and self.wait_calls == 1:
            raise self._wait_exc
        return self.returncode


class _ProbeProc:
    def __init__(self, stdout: bytes = b"", *, comm_exc=None):
        self._stdout = stdout
        self._comm_exc = comm_exc
        self.killed = 0
        self.wait_calls = 0

    def kill(self):
        self.killed += 1

    async def wait(self):
        self.wait_calls += 1
        return 0

    async def communicate(self):
        if self._comm_exc is not None:
            raise self._comm_exc
        return self._stdout, b""


def test_parse_showinfo_missing_file_returns_empty(tmp_path):
    assert vs._parse_showinfo_timestamps(tmp_path / "missing.log") == []


def test_load_keyframes_meta_non_dict_returns_none(tmp_path):
    (tmp_path / vs._KEYFRAME_META_FILE).write_text('["not", "dict"]', encoding="utf-8")
    assert vs._load_keyframes_meta(tmp_path) is None


async def test_run_ffmpeg_log_creation_failure(tmp_path, monkeypatch):
    real_open = builtins.open

    def fake_open(file, mode="r", *args, **kwargs):
        if ".ffmpeg-log-" in str(file):
            raise OSError("disk full")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)
    out = await vs._run_ffmpeg(tmp_path / "v.mp4", tmp_path / "out", [], "v.mp4")
    assert isinstance(out, vs._FfmpegFailed)


async def test_run_ffmpeg_wait_exception_kills_and_reaps(tmp_path, monkeypatch):
    proc = _RunProc(wait_exc=RuntimeError("wait failed"), returncode=0)

    async def fake_exec(*_cmd, **_kwargs):
        return proc

    monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", fake_exec)
    out = await vs._run_ffmpeg(tmp_path / "v.mp4", tmp_path / "out", [], "v.mp4")
    assert isinstance(out, vs._FfmpegFailed)
    assert proc.killed == 1
    assert proc.wait_calls == 2


async def test_run_ffmpeg_parse_failure_returns_empty(tmp_path, monkeypatch):
    proc = _RunProc()

    async def fake_exec(*_cmd, **_kwargs):
        return proc

    def boom(_log_path):
        raise OSError("read failed")

    monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(vs, "_parse_showinfo_timestamps", boom)
    out = await vs._run_ffmpeg(tmp_path / "v.mp4", tmp_path / "out", [], "v.mp4")
    assert out == []


@pytest.mark.parametrize("kill_exc", [ProcessLookupError("gone"), RuntimeError("boom")])
async def test_kill_and_reap_ignores_kill_and_wait_failures(kill_exc):
    class _Proc:
        def kill(self):
            raise kill_exc

        async def wait(self):
            raise RuntimeError("wait failed")

    await vs._kill_and_reap(_Proc())


def test_keyframes_cache_valid_rejects_bad_meta_and_missing_video(tmp_path, monkeypatch):
    out_dir = tmp_path / "cache"
    video = tmp_path / "videos" / "a.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"vid")
    frame = _frame(out_dir)
    frames = [frame]

    monkeypatch.setattr(vs, "_load_keyframes_meta", lambda _d: None)
    assert not vs._keyframes_cache_valid(out_dir, video, "videos/a.mp4", frames)

    monkeypatch.setattr(vs, "_load_keyframes_meta", lambda _d: {"version": -1, "params": {}})
    assert not vs._keyframes_cache_valid(out_dir, video, "videos/a.mp4", frames)

    meta = {"version": vs._KEYFRAME_META_VERSION, "params": {"different": True}}
    monkeypatch.setattr(vs, "_load_keyframes_meta", lambda _d: meta)
    assert not vs._keyframes_cache_valid(out_dir, video, "videos/a.mp4", frames)

    meta = {
        "version": vs._KEYFRAME_META_VERSION,
        "params": vs._extract_params(),
        "video": None,
        "frames": [{"name": frame.name}],
    }
    monkeypatch.setattr(vs, "_load_keyframes_meta", lambda _d: meta)
    assert not vs._keyframes_cache_valid(out_dir, video, "videos/a.mp4", frames)

    meta["video"] = {
        "rel_path": "videos/a.mp4",
        "size": video.stat().st_size,
        "mtime_ns": video.stat().st_mtime_ns,
    }
    meta["frames"] = []
    assert not vs._keyframes_cache_valid(out_dir, video, "videos/a.mp4", frames)

    meta["frames"] = [{"name": frame.name}]
    assert vs._keyframes_cache_valid(out_dir, video, "videos/a.mp4", frames)
    assert not vs._keyframes_cache_valid(out_dir, video, "videos/a.mp4", [_frame(out_dir, "frame_002.jpg")])
    assert not vs._keyframes_cache_valid(out_dir, tmp_path / "missing.mp4", "videos/missing.mp4", frames)


def test_hamming_hex_invalid_returns_64():
    assert vs._hamming_hex("zz", "00") == 64
    assert vs._hamming_hex("00", "00") == 0


def test_write_keyframes_meta_missing_video_and_write_failure(tmp_path, monkeypatch):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    frame = _frame(out_dir)
    kwargs = dict(
        video_rel_path="videos/a.mp4",
        frames=[frame],
        features=[],
        timestamp_by_name={frame.name: 1.0},
        duration_seconds=5.0,
        change_score=0.2,
        stats={},
        timestamps_source="estimated",
    )
    vs._write_keyframes_meta(out_dir, video_path=tmp_path / "missing.mp4", **kwargs)
    assert not (out_dir / vs._KEYFRAME_META_FILE).exists()

    video = tmp_path / "v.mp4"
    video.write_bytes(b"vid")
    real_write_text = Path.write_text

    def boom(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", boom)
    vs._write_keyframes_meta(out_dir, video_path=video, **kwargs)
    monkeypatch.setattr(Path, "write_text", real_write_text)
    assert not (out_dir / vs._KEYFRAME_META_FILE).exists()


async def test_probe_spawn_exception_returns_none(tmp_path, monkeypatch):
    async def fake_exec(*_cmd, **_kwargs):
        raise OSError("ffprobe not found")

    monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", fake_exec)
    assert await vs._probe_video_duration(tmp_path / "v.mp4") is None


@pytest.mark.parametrize(
    "stdout,expected",
    [
        (b"12.5\n", 12.5),
        (b"not-a-number", None),
        (b"-1", None),
        (b"0", None),
        (b"nan", None),
        (b"", None),
    ],
)
async def test_probe_duration_parses_output(tmp_path, monkeypatch, stdout, expected):
    proc = _ProbeProc(stdout=stdout)

    async def fake_exec(*_cmd, **_kwargs):
        return proc

    monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", fake_exec)
    assert await vs._probe_video_duration(tmp_path / "v.mp4") == expected


async def test_probe_timeout_kills_and_returns_none(tmp_path, monkeypatch):
    proc = _ProbeProc()
    reaped: list[object] = []

    async def fake_exec(*_cmd, **_kwargs):
        return proc

    async def fake_wait_for(awaitable, timeout=None):
        awaitable.close()
        raise TimeoutError

    async def fake_reap(target):
        reaped.append(target)

    monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(vs.asyncio, "wait_for", fake_wait_for)
    monkeypatch.setattr(vs, "_kill_and_reap", fake_reap)
    assert await vs._probe_video_duration(tmp_path / "v.mp4") is None
    assert reaped == [proc]


async def test_probe_cancelled_reaps_and_reraises(tmp_path, monkeypatch):
    proc = _ProbeProc()
    reaped: list[object] = []

    async def fake_exec(*_cmd, **_kwargs):
        return proc

    async def fake_wait_for(awaitable, timeout=None):
        awaitable.close()
        raise asyncio.CancelledError()

    async def fake_reap(target):
        reaped.append(target)

    monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(vs.asyncio, "wait_for", fake_wait_for)
    monkeypatch.setattr(vs, "_kill_and_reap", fake_reap)
    with pytest.raises(asyncio.CancelledError):
        await vs._probe_video_duration(tmp_path / "v.mp4")
    assert reaped == [proc]


async def test_probe_communicate_exception_reaps_and_returns_none(tmp_path, monkeypatch):
    proc = _ProbeProc(comm_exc=RuntimeError("pipe broke"))
    reaped: list[object] = []

    async def fake_exec(*_cmd, **_kwargs):
        return proc

    async def fake_reap(target):
        reaped.append(target)

    monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(vs, "_kill_and_reap", fake_reap)
    assert await vs._probe_video_duration(tmp_path / "v.mp4") is None
    assert reaped == [proc]


def test_publish_replace_existing_old_move_failure_keeps_old(tmp_path, monkeypatch):
    out_dir = tmp_path / "out"
    tmp_dir = tmp_path / "tmp"
    old = _frame(out_dir, "frame_001.jpg", b"old")
    _frame(tmp_dir, "frame_001.jpg", b"new")

    def boom(_src, _dst):
        raise OSError("locked")

    monkeypatch.setattr(vs.os, "replace", boom)
    out = vs._publish_keyframes(tmp_dir, out_dir, replace_existing=True)
    assert out == [old]


def test_publish_replace_existing_publish_failure_restores_old(tmp_path, monkeypatch):
    out_dir = tmp_path / "out"
    tmp_dir = tmp_path / "tmp"
    _frame(out_dir, "frame_001.jpg", b"old")
    _frame(tmp_dir, "frame_001.jpg", b"new")
    real_replace = os.replace
    calls: list[tuple[Path, Path]] = []

    def fake_replace(src, dst):
        calls.append((Path(src), Path(dst)))
        if len(calls) == 2:
            raise OSError("publish failed")
        return real_replace(src, dst)

    monkeypatch.setattr(vs.os, "replace", fake_replace)
    out = vs._publish_keyframes(tmp_dir, out_dir, replace_existing=True)
    assert [p.name for p in out] == ["frame_001.jpg"]
    assert out[0].read_bytes() == b"old"
    assert len(calls) == 3


def test_publish_replace_existing_restore_failure_is_swallowed(tmp_path, monkeypatch):
    out_dir = tmp_path / "out"
    tmp_dir = tmp_path / "tmp"
    _frame(out_dir, "frame_001.jpg", b"old")
    _frame(tmp_dir, "frame_001.jpg", b"new")
    real_replace = os.replace
    calls = {"n": 0}

    def fake_replace(src, dst):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise OSError("failed")
        return real_replace(src, dst)

    monkeypatch.setattr(vs.os, "replace", fake_replace)
    out = vs._publish_keyframes(tmp_dir, out_dir, replace_existing=True)
    assert out == []
    assert calls["n"] == 3


def test_publish_no_replace_existing_frames_wins(tmp_path, monkeypatch):
    out_dir = tmp_path / "out"
    tmp_dir = tmp_path / "tmp"
    old = _frame(out_dir, "frame_001.jpg", b"old")
    _frame(tmp_dir, "frame_001.jpg", b"new")

    def boom(_src, _dst):
        raise OSError("target exists")

    monkeypatch.setattr(vs.os, "replace", boom)
    assert vs._publish_keyframes(tmp_dir, out_dir) == [old]


def test_publish_no_replace_residue_dir_is_cleaned_and_retried(tmp_path, monkeypatch):
    out_dir = tmp_path / "out"
    tmp_dir = tmp_path / "tmp"
    out_dir.mkdir()
    (out_dir / "meta.json").write_text("{}", encoding="utf-8")
    _frame(tmp_dir, "frame_001.jpg", b"new")
    real_replace = os.replace
    calls = {"n": 0}

    def fake_replace(src, dst):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("dir not empty")
        return real_replace(src, dst)

    monkeypatch.setattr(vs.os, "replace", fake_replace)
    out = vs._publish_keyframes(tmp_dir, out_dir)
    assert [p.name for p in out] == ["frame_001.jpg"]
    assert out[0].read_bytes() == b"new"
    assert not (out_dir / "meta.json").exists()


def test_publish_no_replace_retry_failure_returns_existing(tmp_path, monkeypatch):
    out_dir = tmp_path / "out"
    tmp_dir = tmp_path / "tmp"
    out_dir.mkdir()
    _frame(tmp_dir, "frame_001.jpg", b"new")

    def boom(_src, _dst):
        raise OSError("locked")

    monkeypatch.setattr(vs.os, "replace", boom)
    assert vs._publish_keyframes(tmp_dir, out_dir) == []


async def test_extract_video_fallback_failure_returns_empty(tmp_path, monkeypatch):
    video_rel = "videos/a.mp4"
    video = tmp_path / video_rel
    video.parent.mkdir(parents=True)
    video.write_bytes(b"vid")
    calls: list[list[str]] = []

    async def fake_ffmpeg(_video_path, _out_dir, extra_args, _rel):
        calls.append(extra_args)
        return [] if len(calls) == 1 else vs._FFMPEG_FAILED

    monkeypatch.setattr(vs, "_run_ffmpeg", fake_ffmpeg)
    out = await vs.extract_keyframes_for_video("insp-fallback", video_rel)
    assert out == []
    assert len(calls) == 2
    assert "-frames:v" in calls[1]


async def test_extract_video_filter_leaves_no_frames(tmp_path, monkeypatch):
    video_rel = "videos/b.mp4"
    video = tmp_path / video_rel
    video.parent.mkdir(parents=True)
    video.write_bytes(b"vid")

    async def fake_ffmpeg(_video_path, out_dir, _extra_args, _rel):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "frame_001.jpg").write_bytes(b"jpeg")
        return []

    async def fake_probe(_video_path, _rel=""):
        return None

    monkeypatch.setattr(vs, "_run_ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(vs, "_probe_video_duration", fake_probe)
    monkeypatch.setattr(
        vs,
        "_filter_and_select_keyframes",
        lambda *_args, **_kwargs: ([], [], {"fallback_used": False}),
    )
    out = await vs.extract_keyframes_for_video("insp-empty", video_rel)
    assert out == []
    assert not vs.keyframes_dir("insp-empty").exists()


def test_filter_all_threshold_filtered_falls_back_to_decoded(tmp_path, monkeypatch):
    frames = [_frame(tmp_path, f"frame_00{i}.jpg") for i in range(1, 3)]
    monkeypatch.setattr(
        vs,
        "_analyze_frame_feature",
        lambda path, ts: vs._FrameFeature(
            name=path.name,
            timestamp_seconds=ts,
            mean_luma=0.0,
            std_luma=10.0,
            sharpness=10.0,
            dhash="00" if path.name.endswith("1.jpg") else "ffffffffffffffff",
        ),
    )
    kept, features, stats = vs._filter_and_select_keyframes(frames, {})
    assert [p.name for p in kept] == ["frame_001.jpg", "frame_002.jpg"]
    assert len(features) == 2
    assert stats["fallback_all_filtered"] is True
    assert stats["dropped_dark"] == 2


def test_filter_limit_drop_unlink_failure_is_ignored(tmp_path, monkeypatch):
    frames = [_frame(tmp_path, "frame_001.jpg"), _frame(tmp_path, "frame_002.jpg")]
    features_by_name = {
        "frame_001.jpg": vs._FrameFeature(
            name="frame_001.jpg",
            timestamp_seconds=0.0,
            mean_luma=50.0,
            std_luma=20.0,
            sharpness=5.0,
            dhash="00",
        ),
        "frame_002.jpg": vs._FrameFeature(
            name="frame_002.jpg",
            timestamp_seconds=1.0,
            mean_luma=50.0,
            std_luma=20.0,
            sharpness=10.0,
            dhash="ffffffffffffffff",
        ),
    }
    monkeypatch.setattr(
        vs,
        "_analyze_frame_feature",
        lambda path, _ts: features_by_name[path.name],
    )

    def boom(_self):
        raise OSError("locked")

    monkeypatch.setattr(Path, "unlink", boom)
    kept, _features, stats = vs._filter_and_select_keyframes(frames, {}, max_keep=1)
    assert [p.name for p in kept] == ["frame_002.jpg"]
    assert stats["dropped_limit"] == 1


def _write_meta_dir(root: Path, insp_id: str, meta: dict) -> None:
    out = root / "keyframes" / insp_id
    out.mkdir(parents=True, exist_ok=True)
    (out / vs._KEYFRAME_META_FILE).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def test_timestamp_map_and_metadata_edge_entries(tmp_path):
    _write_meta_dir(
        tmp_path,
        "insp-bad",
        {"version": vs._KEYFRAME_META_VERSION, "frames": "not-a-list"},
    )
    assert vs.get_keyframe_timestamp_map("insp-bad") == {}

    _write_meta_dir(
        tmp_path,
        "insp-ok",
        {
            "version": vs._KEYFRAME_META_VERSION,
            "frames": [
                None,
                {"name": 1, "timestamp_seconds": 2},
                {"name": "a.jpg", "timestamp_seconds": "2"},
                {"name": "b.jpg", "timestamp_seconds": -1},
                {"name": "c.jpg", "timestamp_seconds": float("nan")},
                {"name": "d.jpg", "timestamp_seconds": 2.3456},
                {"name": "e.jpg", "timestamp_seconds": 0},
            ],
        },
    )
    assert vs.get_keyframe_timestamp_map("insp-ok") == {
        "d.jpg": 2.346,
        "e.jpg": 0.0,
    }
    assert vs.get_keyframes_metadata("insp-old") is None
    _write_meta_dir(tmp_path, "insp-old", {"version": 1})
    assert vs.get_keyframes_metadata("insp-old") is None


def test_fingerprint_from_meta_variants():
    assert vs.keyframes_fingerprint_from_meta(None) is None
    assert vs.keyframes_fingerprint_from_meta([]) is None
    meta = {"video": {"size": 1}, "params": {"interval_seconds": 30}}
    assert vs.keyframes_fingerprint_from_meta(meta) == {
        "video": {"size": 1},
        "params": {"interval_seconds": 30},
    }


def test_analysis_frame_timings_edges(tmp_path):
    assert vs.get_analysis_frame_timings("missing", ["a.jpg", "b.jpg"]) == (
        [None, None],
        None,
    )
    _write_meta_dir(
        tmp_path,
        "insp-ok",
        {
            "version": vs._KEYFRAME_META_VERSION,
            "duration_seconds": 12.5,
            "frames": [
                {"name": "frame_001.jpg", "timestamp_seconds": 1.25},
            ],
        },
    )
    assert vs.get_analysis_frame_timings(
        "insp-ok", ["keyframes/insp-ok/frame_001.jpg", "/abs/frame_002.jpg"]
    ) == ([1.25, None], 12.5)

    _write_meta_dir(
        tmp_path,
        "insp-bad-duration",
        {
            "version": vs._KEYFRAME_META_VERSION,
            "duration_seconds": "not-a-number",
            "frames": [{"name": "frame_001.jpg", "timestamp_seconds": 0.5}],
        },
    )
    assert vs.get_analysis_frame_timings("insp-bad-duration", ["frame_001.jpg"]) == (
        [0.5],
        None,
    )


async def test_resolve_vector_frames_image_edges(tmp_path, monkeypatch):
    assert await vs.resolve_vector_frames(SimpleNamespace(media_type="image", file_path="")) == []
    assert (
        await vs.resolve_vector_frames(SimpleNamespace(media_type="image", file_path="images/missing.jpg"))
        == []
    )
    image = tmp_path / "images" / "one.jpg"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"img")
    assert await vs.resolve_vector_frames(
        SimpleNamespace(media_type="image", file_path="images/one.jpg")
    ) == [image]
    assert await vs.resolve_vector_frames(SimpleNamespace(media_type="audio", file_path="audio/a.mp3")) == []


async def test_resolve_vector_frames_video_no_frames_and_limit(monkeypatch):
    async def empty(_insp):
        return []

    monkeypatch.setattr(vs, "extract_keyframes", empty)
    assert await vs.resolve_vector_frames(SimpleNamespace(media_type="video", file_path="v.mp4")) == []

    frames = [Path(f"frame_{i:03d}.jpg") for i in range(1, 6)]

    async def five(_insp):
        return frames

    monkeypatch.setattr(vs, "extract_keyframes", five)
    monkeypatch.setattr(vs.settings, "video_vector_max_frames", 0)
    out = await vs.resolve_vector_frames(SimpleNamespace(media_type="video", file_path="v.mp4"))
    assert len(out) == 3
