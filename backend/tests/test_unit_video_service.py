"""视频关键帧服务（`services/video_service.py`）的抽帧/兜底/采样/清理测试。

原覆盖 50.8%，缺的正好是「视频链路为什么会静默没有分析源」的关键分支：
- 抽帧过滤器：场景检测（阈值>0）与固定间隔两套参数，逗号必须转义；
- ffmpeg：启动异常、超时（kill + 回收 + 告警）都不能阻塞上传/向量/人脸主流程；
- 幂等：已有帧直接返回；**短视频按间隔抽不到帧时退化为「取前 3 帧」**，
  否则 < 间隔的抖音片段永远「不可分析」；仍无帧则删空目录以便下次重试；
- 采样：均匀采样覆盖全片且首尾优先、去重；
- 分析源：图片给原图、视频给采样帧相对路径、其它类型空；
- 清理：物理删除时删关键帧目录（失败只告警）；预热是 fire-and-forget 且异常吞掉。
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import video_service as vs

_REAL_PROBE_VIDEO_DURATION = vs._probe_video_duration


@pytest.fixture(autouse=True)
def _tmp_storage(tmp_path, monkeypatch):
    monkeypatch.setattr(vs.settings, "storage_root", tmp_path)
    monkeypatch.setattr(vs.settings, "keyframes_dir", tmp_path / "keyframes")
    monkeypatch.setattr(vs.settings, "keyframe_scene_threshold", 0)
    monkeypatch.setattr(vs.settings, "keyframe_interval_seconds", 30)
    monkeypatch.setattr(vs.settings, "keyframe_max_frames", 60)
    monkeypatch.setattr(vs.settings, "video_analysis_min_frames", 3)
    monkeypatch.setattr(vs.settings, "video_analysis_max_frames", 3)

    async def _probe(_video_path, _rel_path=""):
        return 10.0

    monkeypatch.setattr(vs, "_probe_video_duration", _probe)
    vs._prewarm_tasks.clear()
    return tmp_path


def _video(tmp_path, name="videos/a.mp4") -> str:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fake-video")
    return name


def _frames_dir(tmp_path, inspiration_id="insp-1"):
    return tmp_path / "keyframes" / inspiration_id


async def _fake_ffmpeg_writer(frames: int):
    """返回一个 _run_ffmpeg 替身：在输出目录写 frames 个帧文件。"""

    async def _run(video_path, out_dir, extra_args, video_rel_path):
        out_dir.mkdir(parents=True, exist_ok=True)
        for i in range(1, frames + 1):
            (out_dir / f"frame_{i:03d}.jpg").write_bytes(b"jpeg")

    return _run


class TestPathsAndFilters:
    def test_keyframes_dir_and_list(self, tmp_path):
        assert vs.keyframes_dir("abc") == tmp_path / "keyframes" / "abc"
        assert vs._list_frames(tmp_path / "missing") == []

        directory = _frames_dir(tmp_path)
        directory.mkdir(parents=True)
        (directory / "frame_002.jpg").write_bytes(b"2")
        (directory / "frame_001.jpg").write_bytes(b"1")
        assert [p.name for p in vs._list_frames(directory)] == ["frame_001.jpg", "frame_002.jpg"]

    def test_filter_args_scene_and_interval(self, monkeypatch):
        monkeypatch.setattr(vs.settings, "keyframe_scene_threshold", 0.3)
        monkeypatch.setattr(vs.settings, "keyframe_interval_seconds", 30)
        args = vs._build_filter_args()
        assert args[0] == "-vf" and args[1].startswith("select=gt(scene")
        assert "0.3" in args[1]
        assert "isnan(prev_selected_t)" in args[1]  # 首帧也要选出
        assert "gte(t-prev_selected_t\\,30)" in args[1]  # 混合回退到固定间隔
        assert "\\," in args[1]  # 逗号转义，避免被当过滤器分隔符
        assert args[2:] == ["-fps_mode", "vfr"]

        monkeypatch.setattr(vs.settings, "keyframe_scene_threshold", 0)
        monkeypatch.setattr(vs.settings, "keyframe_interval_seconds", 5)
        assert vs._build_filter_args() == ["-vf", "fps=1/5"]

        monkeypatch.setattr(vs.settings, "keyframe_interval_seconds", 0)
        assert vs._build_filter_args() == ["-vf", "fps=1/0.1"]  # 下限 0.1 秒


class _FakeProc:
    def __init__(self, *, wait_impl=None):
        self.killed = False
        self._wait_impl = wait_impl or (lambda: asyncio.sleep(0))

    async def wait(self):
        return await self._wait_impl()

    def kill(self):
        self.killed = True


class _BlockingProc:
    """假 ffmpeg 进程：wait 一直挂起，直到被 kill 才返回（验证取消/超时回收）。"""

    def __init__(self):
        self.killed = False
        self.wait_calls = 0
        self.started = asyncio.Event()

    async def wait(self):
        self.wait_calls += 1
        self.started.set()
        if not self.killed:
            await asyncio.Event().wait()

    def kill(self):
        self.killed = True


class TestRunFfmpeg:
    async def test_success_runs_command(self, monkeypatch, tmp_path):
        recorded: dict = {}
        proc = _FakeProc()

        async def _spawn(*cmd, **kwargs):
            recorded.update(cmd=cmd, kwargs=kwargs)
            return proc

        monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", _spawn)

        await vs._run_ffmpeg(tmp_path / "v.mp4", tmp_path / "out", ["-vf", "x"], "videos/v.mp4")

        assert recorded["cmd"][0] == "ffmpeg"
        assert "videos/v.mp4" not in recorded["cmd"]  # 用的是绝对路径
        assert str(tmp_path / "v.mp4") in recorded["cmd"]

    async def test_timeout_kills_and_reaps(self, monkeypatch, tmp_path):
        post_timeout = {"n": 0}

        async def _slow():
            post_timeout["n"] += 1
            if post_timeout["n"] == 1:
                await asyncio.sleep(10)

        proc = _FakeProc(wait_impl=_slow)
        monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", _spawn_proc(proc))
        monkeypatch.setattr(vs, "_FFMPEG_TIMEOUT", 0.01)

        await vs._run_ffmpeg(tmp_path / "v.mp4", tmp_path, [], "videos/v.mp4")  # 不抛

        assert proc.killed is True
        assert post_timeout["n"] >= 2  # 超时后被取消的一轮 + 回收 wait

    async def test_cancel_kills_and_reaps_subprocess(self, monkeypatch, tmp_path):
        """协程取消（暂停/取消/进程关闭）必须 kill 并回收 ffmpeg 子进程后再抛出。"""
        proc = _BlockingProc()
        monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", _spawn_proc(proc))

        task = asyncio.create_task(
            vs._run_ffmpeg(tmp_path / "v.mp4", tmp_path, [], "videos/v.mp4")
        )
        await proc.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert proc.killed is True
        assert proc.wait_calls >= 2  # 被取消的那次 wait + kill 后回收 wait

    async def test_base_exception_kills_and_reaps_subprocess(self, monkeypatch, tmp_path):
        """BaseException（如 KeyboardInterrupt/SystemExit）同样先终止子进程再向上抛。"""
        class _FatalSignal(BaseException):
            pass

        state = {"wait_calls": 0}

        class _FatalProc:
            def __init__(self):
                self.killed = False

            async def wait(self):
                state["wait_calls"] += 1
                if state["wait_calls"] == 1:
                    raise _FatalSignal("fatal")
                return 0

            def kill(self):
                self.killed = True

        proc = _FatalProc()
        monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", _spawn_proc(proc))

        with pytest.raises(_FatalSignal):
            await vs._run_ffmpeg(tmp_path / "v.mp4", tmp_path, [], "videos/v.mp4")

        assert proc.killed is True
        assert state["wait_calls"] >= 2

    async def test_spawn_exception_is_logged(self, monkeypatch, tmp_path):
        async def _boom(*_a, **_k):
            raise OSError("ffmpeg 不存在")

        monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", _boom)

        await vs._run_ffmpeg(tmp_path / "v.mp4", tmp_path, [], "videos/v.mp4")  # 不抛


def _spawn_proc(proc):
    async def _spawn(*_cmd, **_kwargs):
        return proc

    return _spawn


class TestExtractKeyframes:
    async def test_empty_path_or_missing_video(self, tmp_path):
        assert await vs.extract_keyframes_for_video("i1", "") == []
        assert await vs.extract_keyframes_for_video("i1", "videos/missing.mp4") == []

    async def test_idempotent_when_cache_valid(self, tmp_path, monkeypatch):
        rel = _video(tmp_path)
        calls: list = []
        writer = await _fake_ffmpeg_writer(1)

        async def _run(*args):
            calls.append(1)
            await writer(*args)

        monkeypatch.setattr(vs, "_run_ffmpeg", _run)
        frames = await vs.extract_keyframes_for_video("insp-1", rel)
        assert [p.name for p in frames] == ["frame_001.jpg"]
        assert calls == [1]

        calls.clear()
        again = await vs.extract_keyframes_for_video("insp-1", rel)
        assert [p.name for p in again] == ["frame_001.jpg"]
        assert calls == []  # 元数据/参数/视频指纹匹配时已有帧不重复抽

    async def test_normal_extraction(self, tmp_path, monkeypatch):
        rel = _video(tmp_path)
        monkeypatch.setattr(vs, "_run_ffmpeg", await _fake_ffmpeg_writer(2))

        frames = await vs.extract_keyframes_for_video("insp-1", rel)

        assert [p.name for p in frames] == ["frame_001.jpg", "frame_002.jpg"]

    async def test_short_video_falls_back_to_candidate_frames(self, tmp_path, monkeypatch):
        rel = _video(tmp_path)
        calls: list[list[str]] = []

        async def _run(_video_path, out_dir, extra_args, _rel):
            calls.append(extra_args)
            if len(calls) == 2:  # 第二次（兜底）才产出帧
                out_dir.mkdir(parents=True, exist_ok=True)
                for i in range(1, 4):
                    (out_dir / f"frame_{i:03d}.jpg").write_bytes(b"x")

        monkeypatch.setattr(vs, "_run_ffmpeg", _run)

        frames = await vs.extract_keyframes_for_video("insp-1", rel)

        assert len(frames) == 3
        assert len(calls) == 2
        assert "fps=1/30" in calls[0][1]  # 主路径：固定间隔
        assert calls[1] == ["-frames:v", "8"]  # 兜底：先抽 8 个候选帧

    async def test_no_frames_cleans_empty_dir(self, tmp_path, monkeypatch):
        rel = _video(tmp_path)

        async def _run(*_a):
            return None  # 一帧都不产出

        monkeypatch.setattr(vs, "_run_ffmpeg", _run)

        frames = await vs.extract_keyframes_for_video("insp-1", rel)

        assert frames == []
        assert not _frames_dir(tmp_path).exists()  # 空目录删掉，下次可重试

    async def test_partial_frames_not_visible_until_published(self, tmp_path, monkeypatch):
        """抽帧输出到临时目录：抽到一半的帧不能被 _list_frames/get_keyframes 当完整缓存。"""
        rel = _video(tmp_path)
        started = asyncio.Event()
        release = asyncio.Event()
        out_dirs: list = []

        async def _run(_video_path, out_dir, _extra, _rel):
            out_dirs.append(out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "frame_001.jpg").write_bytes(b"partial")
            started.set()
            await release.wait()
            (out_dir / "frame_002.jpg").write_bytes(b"done")

        monkeypatch.setattr(vs, "_run_ffmpeg", _run)
        task = asyncio.create_task(vs.extract_keyframes_for_video("insp-1", rel))
        await started.wait()

        formal = _frames_dir(tmp_path)
        assert out_dirs and out_dirs[0] != formal
        assert out_dirs[0].parent == formal.parent  # 与正式目录同级
        assert out_dirs[0].name.startswith(".insp-1.tmp-")
        assert not formal.exists()
        assert vs._list_frames(formal) == []
        assert await vs.get_keyframes("insp-1") == []  # 半成品不可见

        release.set()
        frames = await task
        assert [p.name for p in frames] == ["frame_001.jpg", "frame_002.jpg"]
        assert [p.name for p in vs._list_frames(formal)] == [
            "frame_001.jpg",
            "frame_002.jpg",
        ]
        assert not out_dirs[0].exists()  # rename 后临时路径消失

    async def test_concurrent_extractions_publish_one_complete_set(self, tmp_path, monkeypatch):
        """两个并发提取各自写临时目录，只有一个原子落盘；另一个回退现有帧并清临时目录。"""
        rel = _video(tmp_path)
        release = asyncio.Event()
        out_dirs: list = []
        counter = {"n": 0}

        async def _run(_video_path, out_dir, _extra, _rel):
            idx = counter["n"]
            counter["n"] += 1
            out_dirs.append(out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            for i in range(1, 3 + idx):  # 两批帧数不同，便于确认最终只落一份完整结果
                (out_dir / f"frame_{i:03d}.jpg").write_bytes(b"x")
            if counter["n"] == 2:
                release.set()
            await release.wait()

        monkeypatch.setattr(vs, "_run_ffmpeg", _run)
        first, second = await asyncio.gather(
            vs.extract_keyframes_for_video("insp-1", rel),
            vs.extract_keyframes_for_video("insp-1", rel),
        )

        formal = _frames_dir(tmp_path)
        published = vs._list_frames(formal)
        assert len(published) in (2, 3)
        assert [p.name for p in first] == [p.name for p in published]
        assert [p.name for p in second] == [p.name for p in published]
        assert len(out_dirs) == 2 and out_dirs[0] != out_dirs[1]
        leftovers = [
            p for p in formal.parent.iterdir() if p.name.startswith(".insp-1.tmp-")
        ]
        assert leftovers == []

    async def test_existing_target_race_falls_back_to_existing_frames(self, tmp_path, monkeypatch):
        """Windows rename 已存在目录失败（FileExistsError）：丢弃临时目录并返回现有帧。"""
        rel = _video(tmp_path)
        formal = _frames_dir(tmp_path)
        monkeypatch.setattr(
            vs.os,
            "replace",
            lambda *_a, **_k: (_ for _ in ()).throw(FileExistsError("exists")),
        )

        async def _run(_video_path, out_dir, _extra, _rel):
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "frame_001.jpg").write_bytes(b"temp")
            # 模拟另一个并发提取已经先把正式目录落盘
            formal.mkdir(parents=True, exist_ok=True)
            (formal / "frame_001.jpg").write_bytes(b"winner")
            (formal / "frame_002.jpg").write_bytes(b"winner")

        monkeypatch.setattr(vs, "_run_ffmpeg", _run)
        frames = await vs.extract_keyframes_for_video("insp-1", rel)

        assert [p.name for p in frames] == ["frame_001.jpg", "frame_002.jpg"]
        assert frames[0].read_bytes() == b"winner"
        leftovers = [
            p for p in formal.parent.iterdir() if p.name.startswith(".insp-1.tmp-")
        ]
        assert leftovers == []

    async def test_empty_target_dir_retries_publish(self, tmp_path, monkeypatch):
        """目标目录存在但无帧（历史空目录残留）：清掉空目录后重试原子落盘。"""
        rel = _video(tmp_path)
        formal = _frames_dir(tmp_path)
        real_replace = vs.os.replace
        calls = {"n": 0}

        def _flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] == 1:
                raise FileExistsError("exists")
            return real_replace(src, dst)

        monkeypatch.setattr(vs.os, "replace", _flaky_replace)

        async def _run(_video_path, out_dir, _extra, _rel):
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "frame_001.jpg").write_bytes(b"ok")
            formal.mkdir(parents=True, exist_ok=True)  # 空目录残留

        monkeypatch.setattr(vs, "_run_ffmpeg", _run)
        frames = await vs.extract_keyframes_for_video("insp-1", rel)

        assert [p.name for p in frames] == ["frame_001.jpg"]
        assert calls["n"] == 2
        leftovers = [
            p for p in formal.parent.iterdir() if p.name.startswith(".insp-1.tmp-")
        ]
        assert leftovers == []

    async def test_cancel_cleans_temp_dir_and_leaves_no_formal(self, tmp_path, monkeypatch):
        """抽帧协程被取消：临时目录必须清理，正式目录不能出现半成品。"""
        rel = _video(tmp_path)
        started = asyncio.Event()
        out_dirs: list = []

        async def _run(_video_path, out_dir, _extra, _rel):
            out_dirs.append(out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "frame_001.jpg").write_bytes(b"partial")
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(vs, "_run_ffmpeg", _run)
        task = asyncio.create_task(vs.extract_keyframes_for_video("insp-1", rel))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        formal = _frames_dir(tmp_path)
        assert not formal.exists()
        assert out_dirs and not out_dirs[0].exists()
        leftovers = [
            p for p in formal.parent.iterdir() if p.name.startswith(".insp-1.tmp-")
        ]
        assert leftovers == []

    async def test_extract_keyframes_only_for_video(self):
        image = SimpleNamespace(id="i1", file_path="images/a.jpg", media_type="image")
        assert await vs.extract_keyframes(image) == []

        video = SimpleNamespace(id="i2", file_path="", media_type="video")
        assert await vs.extract_keyframes(video) == []  # 空路径 → 空（委托内部早退）

    async def test_get_frames_and_first_frame(self, tmp_path, monkeypatch):
        directory = _frames_dir(tmp_path)
        directory.mkdir(parents=True)
        (directory / "frame_001.jpg").write_bytes(b"x")

        assert len(await vs.get_keyframes("insp-1")) == 1

        async def _extract(_inspiration):
            return [directory / "frame_001.jpg"]

        monkeypatch.setattr(vs, "extract_keyframes", _extract)
        assert (await vs.ensure_first_frame(SimpleNamespace())).name == "frame_001.jpg"

        async def _empty(_inspiration):
            return []

        monkeypatch.setattr(vs, "extract_keyframes", _empty)
        assert await vs.ensure_first_frame(SimpleNamespace()) is None


class TestSampleFrames:
    def _frames(self, n):
        return [SimpleNamespace(name=f"f{i}") for i in range(n)]

    def test_limits(self):
        frames = self._frames(5)
        assert vs.sample_frames(frames, 0) == frames  # <=0 不限制
        assert vs.sample_frames(frames, 10) == frames  # 不超过上限原样
        assert vs.sample_frames(frames, 1) == [frames[0]]

    def test_even_sampling_keeps_first_and_last(self):
        frames = self._frames(100)
        sampled = vs.sample_frames(frames, 3)
        assert sampled[0] is frames[0] and sampled[-1] is frames[-1]
        assert len(sampled) == 3

        many = vs.sample_frames(self._frames(4), 3)
        assert len(many) == len(dict.fromkeys(id(f) for f in many))  # 去重后仍唯一


class TestCleanupAndPrewarm:
    def test_cleanup_sync(self, tmp_path, monkeypatch):
        directory = _frames_dir(tmp_path)
        directory.mkdir(parents=True)
        (directory / "a.jpg").write_bytes(b"x")

        vs._cleanup_keyframes_sync("insp-1")
        assert not directory.exists()

        vs._cleanup_keyframes_sync("missing")  # 不存在 → 不抛

        directory.mkdir(parents=True)
        import shutil as _shutil

        monkeypatch.setattr(
            _shutil, "rmtree", lambda *_a, **_k: (_ for _ in ()).throw(OSError("占用"))
        )
        vs._cleanup_keyframes_sync("insp-1")  # 失败只告警

    async def test_cleanup_async_and_batch(self, tmp_path, monkeypatch):
        cleaned: list[str] = []
        monkeypatch.setattr(vs, "_cleanup_keyframes_sync", lambda i: cleaned.append(str(i)))

        await vs.cleanup_keyframes("i1")
        await vs.cleanup_keyframes_batch(["i2", "i3"])

        assert cleaned == ["i1", "i2", "i3"]

    async def test_resolve_analysis_frames(self, tmp_path, monkeypatch):
        image = SimpleNamespace(id="i1", file_path="images/a.jpg", media_type="image")
        assert await vs.resolve_analysis_frames(image) == ["images/a.jpg"]

        other = SimpleNamespace(id="i2", file_path="x.pdf", media_type="file")
        assert await vs.resolve_analysis_frames(other) == []

        video = SimpleNamespace(id="i3", file_path="videos/a.mp4", media_type="video")
        frame_paths = []
        for i in range(6):
            path = tmp_path / "keyframes" / "i3" / f"frame_{i:03d}.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
            frame_paths.append(path)

        async def _extract(_inspiration):
            return frame_paths

        monkeypatch.setattr(vs, "extract_keyframes", _extract)

        resolved = await vs.resolve_analysis_frames(video)
        assert len(resolved) == 3  # 按 video_analysis_max_frames 采样
        assert all(not p.startswith("/") and "keyframes/i3" in p for p in resolved)

        async def _none(_inspiration):
            return []

        monkeypatch.setattr(vs, "extract_keyframes", _none)
        assert await vs.resolve_analysis_frames(video) == []

    async def test_prewarm_only_video_and_swallows_errors(self, monkeypatch):
        await asyncio.sleep(0)
        called: list[tuple] = []

        async def _extract(insp_id, rel_path):
            called.append((insp_id, rel_path))
            raise RuntimeError("ffmpeg 失败")  # 预热失败必须吞掉

        monkeypatch.setattr(vs, "extract_keyframes_for_video", _extract)

        vs.prewarm_keyframes(SimpleNamespace(id="i1", file_path="images/a.jpg", media_type="image"))
        await asyncio.sleep(0)
        assert called == []  # 图片不预热

        vs.prewarm_keyframes(SimpleNamespace(id="i2", file_path="videos/a.mp4", media_type="video"))
        await asyncio.sleep(0.05)
        assert called == [("i2", "videos/a.mp4")]
        assert not vs._prewarm_tasks  # 任务结束后从引用集合移除


# ── 内容感知过滤 / 元数据缓存 / 自适应分析帧数 ──


def _write_pattern_image(path, variant: int = 0, kind: str = "pattern") -> None:
    from PIL import Image, ImageDraw

    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "black":
        Image.new("RGB", (120, 160), (0, 0, 0)).save(path, "JPEG")
        return
    if kind == "gray":
        Image.new("RGB", (120, 160), (128, 128, 128)).save(path, "JPEG")
        return
    if kind == "gradient":
        Image.linear_gradient("L").resize((120, 160)).convert("RGB").save(path, "JPEG")
        return
    image = Image.new("RGB", (120, 160), (30, 30, 30))
    draw = ImageDraw.Draw(image)
    if variant % 4 == 0:
        draw.rectangle([5, 5, 55, 150], fill=(245, 245, 245))
        draw.rectangle([70, 20, 110, 80], fill=(255, 80, 30))
    elif variant % 4 == 1:
        draw.rectangle([65, 5, 115, 150], fill=(245, 245, 245))
        draw.rectangle([10, 80, 50, 140], fill=(30, 200, 255))
    elif variant % 4 == 2:
        draw.ellipse([20, 20, 100, 140], fill=(250, 250, 250))
        draw.line([(20, 20), (100, 140)], fill=(0, 0, 0), width=8)
    else:
        draw.polygon([(10, 150), (60, 10), (110, 150)], fill=(250, 250, 250))
        draw.line([(10, 10), (110, 10)], fill=(255, 0, 0), width=10)
    image.save(path, "JPEG")


class TestFrameFiltering:
    def test_filters_black_blank_blur_and_near_duplicates(self, tmp_path):
        frames = []
        for index, (kind, variant) in enumerate(
            [
                ("black", 0),
                ("gray", 0),
                ("gradient", 0),
                ("pattern", 0),
                ("pattern", 1),
                ("pattern", 0),  # 与 frame_004 完全重复
            ],
            start=1,
        ):
            path = tmp_path / f"frame_{index:03d}.jpg"
            _write_pattern_image(path, variant=variant, kind=kind)
            frames.append(path)
        timestamps = {path.name: float(index) for index, path in enumerate(frames)}

        kept, features, stats = vs._filter_and_select_keyframes(frames, timestamps)

        kept_names = [path.name for path in kept]
        assert kept_names == ["frame_004.jpg", "frame_005.jpg"]
        assert [item.name for item in features] == kept_names
        assert stats["dropped_dark"] == 1
        assert stats["dropped_blank"] == 1
        assert stats["dropped_blur"] == 1
        assert stats["dropped_duplicate"] == 1
        assert not (tmp_path / "frame_001.jpg").exists()
        assert not (tmp_path / "frame_006.jpg").exists()

    def test_short_candidate_pool_keeps_sharpest_distinct_frames(self, tmp_path):
        frames = []
        for index in range(4):
            path = tmp_path / f"frame_{index + 1:03d}.jpg"
            _write_pattern_image(path, variant=index)
            frames.append(path)
        timestamps = {path.name: float(index) for index, path in enumerate(frames)}

        kept, _features, stats = vs._filter_and_select_keyframes(
            frames, timestamps, max_keep=3
        )

        assert len(kept) == 3
        assert stats["dropped_limit"] == 1
        assert stats["kept_frames"] == 3

    def test_invalid_fake_frames_keep_all_for_backward_compatibility(self, tmp_path):
        frames = [tmp_path / f"frame_{i:03d}.jpg" for i in (1, 2)]
        for path in frames:
            path.write_bytes(b"jpeg")

        kept, features, stats = vs._filter_and_select_keyframes(frames, {})

        assert kept == frames
        assert features == []
        assert stats["decoded_frames"] == 0
        assert stats["kept_frames"] == 2


class TestMetadataAndCache:
    async def test_extract_writes_metadata_and_timestamps(self, tmp_path, monkeypatch):
        rel = _video(tmp_path)
        timestamps = [0.5, 2.5]

        async def _run(_video_path, out_dir, _extra_args, _rel):
            out_dir.mkdir(parents=True, exist_ok=True)
            for index in range(1, 3):
                _write_pattern_image(out_dir / f"frame_{index:03d}.jpg", variant=index)
            return timestamps

        monkeypatch.setattr(vs, "_run_ffmpeg", _run)
        frames = await vs.extract_keyframes_for_video("insp-meta", rel)

        assert len(frames) == 2
        meta = vs._load_keyframes_meta(_frames_dir(tmp_path, "insp-meta"))
        assert meta is not None
        assert meta["version"] == vs._KEYFRAME_META_VERSION
        assert meta["video"]["rel_path"] == rel
        assert meta["params"]["interval_seconds"] == 30
        assert meta["duration_seconds"] == 10.0
        assert meta["timestamps_source"] == "ffmpeg"
        assert meta["change_score"] > 0
        by_name = {entry["name"]: entry for entry in meta["frames"]}
        assert by_name["frame_001.jpg"]["timestamp_seconds"] == 0.5
        assert by_name["frame_002.jpg"]["timestamp_seconds"] == 2.5
        assert by_name["frame_001.jpg"]["dhash"]
        assert by_name["frame_001.jpg"]["sharpness"] > 0

    async def test_cache_invalidates_on_video_or_param_change(self, tmp_path, monkeypatch):
        rel = _video(tmp_path)
        calls: list[int] = []

        async def _run(_video_path, out_dir, _extra_args, _rel):
            calls.append(1)
            out_dir.mkdir(parents=True, exist_ok=True)
            for index in range(1, 3):
                _write_pattern_image(out_dir / f"frame_{index:03d}.jpg", variant=index)
            return []

        monkeypatch.setattr(vs, "_run_ffmpeg", _run)
        await vs.extract_keyframes_for_video("insp-cache", rel)
        assert len(calls) == 1

        # 视频文件变化 → 重新抽帧并替换正式目录
        (tmp_path / rel).write_bytes(b"fake-video-changed")
        frames = await vs.extract_keyframes_for_video("insp-cache", rel)
        assert len(calls) == 2
        assert len(frames) == 2

        # 抽帧参数变化 → 再次失效重抽
        monkeypatch.setattr(vs.settings, "keyframe_interval_seconds", 5)
        await vs.extract_keyframes_for_video("insp-cache", rel)
        assert len(calls) == 3
        meta = vs._load_keyframes_meta(_frames_dir(tmp_path, "insp-cache"))
        assert meta["params"]["interval_seconds"] == 5

    async def test_legacy_cache_without_metadata_is_rebuilt(self, tmp_path, monkeypatch):
        rel = _video(tmp_path)
        legacy_dir = _frames_dir(tmp_path, "insp-legacy")
        legacy_dir.mkdir(parents=True)
        _write_pattern_image(legacy_dir / "frame_001.jpg", variant=0)
        calls: list[int] = []

        async def _run(_video_path, out_dir, _extra_args, _rel):
            calls.append(1)
            out_dir.mkdir(parents=True, exist_ok=True)
            _write_pattern_image(out_dir / "frame_001.jpg", variant=1)
            return []

        monkeypatch.setattr(vs, "_run_ffmpeg", _run)
        await vs.extract_keyframes_for_video("insp-legacy", rel)

        assert calls == [1]
        meta = vs._load_keyframes_meta(legacy_dir)
        assert meta is not None and meta["frames"][0]["dhash"]

    def test_parse_showinfo_timestamps_and_build_command(self, tmp_path):
        log = tmp_path / "ffmpeg.log"
        log.write_text(
            "[showinfo] n:0 pts_time:0.5\n"
            "[showinfo] n:1 pts_time:2.25\n",
            encoding="utf-8",
        )
        assert vs._parse_showinfo_timestamps(log) == [0.5, 2.25]

        cmd = vs._build_ffmpeg_cmd(
            tmp_path / "v.mp4", tmp_path, ["-vf", "fps=1/3", "-frames:v", "60"]
        )
        assert "fps=1/3,showinfo" in cmd
        fallback = vs._build_ffmpeg_cmd(
            tmp_path / "v.mp4", tmp_path, ["-frames:v", "8"]
        )
        assert "-vf" in fallback and "showinfo" in fallback
        assert fallback[-1].endswith("frame_%03d.jpg")


class TestAdaptiveAnalysisFrames:
    def test_adaptive_count_by_duration_and_change_density(self):
        count = vs.adaptive_analysis_frame_count
        assert count(None) == 3
        assert count(4) == 3
        assert count(10) == 4
        assert count(25) == 5
        assert count(45) == 6
        assert count(90) == 7
        assert count(200) == 8
        assert count(45, change_score=0.3) == 7
        assert count(45, change_score=0.05) == 5
        assert count(10, min_frames=3, max_frames=3) == 3
        assert count(200, min_frames=4, max_frames=6) == 6

    def test_select_analysis_frames_prefers_diverse_dhash(self):
        frames = [Path(f"/tmp/f{i}.jpg") for i in range(6)]
        hashes = [
            "0000000000000000",
            "0000000000000001",
            "ffffffffffffffff",
            "fffffffffffffffe",
            "00ff00ff00ff00ff",
            "ff00ff00ff00ff00",
        ]
        features = {
            frame.name: {"dhash": dhash, "sharpness": float(index)}
            for index, (frame, dhash) in enumerate(zip(frames, hashes, strict=True))
        }

        picked = vs.select_analysis_frames(frames, 4, features)

        assert picked[0] == frames[0]
        assert picked[-1] == frames[-1]
        assert len(picked) == 4
        assert len(set(picked)) == 4
        # 无 dhash 元数据时回退均匀采样
        assert vs.select_analysis_frames(frames, 3, {}) == vs.sample_frames(frames, 3)

    async def test_resolve_analysis_frames_uses_metadata_adaptive_count(
        self, tmp_path, monkeypatch
    ):
        frames = []
        entries = []
        for index in range(10):
            path = _frames_dir(tmp_path, "insp-adaptive") / f"frame_{index + 1:03d}.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            _write_pattern_image(path, variant=index)
            frames.append(path)
            entries.append({
                "name": path.name,
                "dhash": f"{index * 0x1111111111111111 & ((1 << 64) - 1):016x}",
                "sharpness": float(index + 1),
            })
        (_frames_dir(tmp_path, "insp-adaptive") / vs._KEYFRAME_META_FILE).write_text(
            json.dumps(
                {
                    "version": vs._KEYFRAME_META_VERSION,
                    "duration_seconds": 30.0,
                    "change_score": 0.3,
                    "frames": entries,
                }
            ),
            encoding="utf-8",
        )

        async def _extract(_inspiration):
            return frames

        monkeypatch.setattr(vs, "extract_keyframes", _extract)
        monkeypatch.setattr(vs.settings, "video_analysis_min_frames", 3)
        monkeypatch.setattr(vs.settings, "video_analysis_max_frames", 8)
        video = SimpleNamespace(id="insp-adaptive", file_path="videos/a.mp4", media_type="video")

        resolved = await vs.resolve_analysis_frames(video)

        # 30s → base=5，变化密集(≥0.25) +1 → 6 帧
        assert len(resolved) == 6
        assert all("keyframes/insp-adaptive/" in item for item in resolved)


class TestProbeAndTimestampAssign:
    async def test_probe_video_duration_parses_and_degrades(self, tmp_path, monkeypatch):
        monkeypatch.setattr(vs, "_probe_video_duration", _REAL_PROBE_VIDEO_DURATION)

        class _Proc:
            def __init__(self, out: bytes):
                self._out = out
                self.killed = False

            async def communicate(self):
                return self._out, b""

            def kill(self):
                self.killed = True

            async def wait(self):
                return 0

        async def _spawn_ok(*_args, **_kwargs):
            return _Proc(b"12.5\n")

        monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", _spawn_ok)
        assert await vs._probe_video_duration(tmp_path / "v.mp4") == 12.5

        async def _spawn_bad(*_args, **_kwargs):
            return _Proc(b"not-a-number\n")

        monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", _spawn_bad)
        assert await vs._probe_video_duration(tmp_path / "v.mp4") is None

    def test_assign_frame_timestamps_falls_back_to_estimate(self, tmp_path):
        frames = [tmp_path / f"frame_{i:03d}.jpg" for i in (1, 2, 3)]
        mapping, source = vs._assign_frame_timestamps(
            frames, [0.5, 2.5], 12.0, fallback_used=False
        )
        assert source == "estimated"
        assert mapping["frame_001.jpg"] == 0.0
        assert mapping["frame_002.jpg"] == 12.0  # 按间隔估算并截断到视频时长
        assert mapping["frame_003.jpg"] == 12.0  # 不超过视频时长


async def test_resolve_vector_frames_samples_evenly(monkeypatch):
    """视频向量源帧：均匀采样最多 video_vector_max_frames 帧（首/中/尾）。"""
    from types import SimpleNamespace

    frames = [Path(f"frame_{index}.jpg") for index in range(1, 6)]

    async def _extract(_insp):
        return frames

    monkeypatch.setattr(vs, "extract_keyframes", _extract)
    monkeypatch.setattr(vs.settings, "video_vector_max_frames", 3)
    out = await vs.resolve_vector_frames(SimpleNamespace(media_type="video"))
    assert [path.name for path in out] == [
        "frame_1.jpg",
        "frame_3.jpg",
        "frame_5.jpg",
    ]
    assert await vs.resolve_vector_frames(SimpleNamespace(media_type="document")) == []


class TestFfmpegFailureSafety:
    async def test_timeout_returns_failed_marker(self, monkeypatch, tmp_path):
        async def _slow():
            await asyncio.sleep(10)

        proc = _FakeProc(wait_impl=_slow)
        monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", _spawn_proc(proc))
        monkeypatch.setattr(vs, "_FFMPEG_TIMEOUT", 0.01)

        result = await vs._run_ffmpeg(tmp_path / "v.mp4", tmp_path, [], "videos/v.mp4")

        assert isinstance(result, vs._FfmpegFailed)
        assert proc.killed is True

    async def test_nonzero_exit_code_returns_failed_marker(self, monkeypatch, tmp_path):
        class _FailProc:
            returncode = 1
            killed = False

            async def wait(self):
                return 1

            def kill(self):
                self.killed = True

        proc = _FailProc()
        monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", _spawn_proc(proc))

        result = await vs._run_ffmpeg(tmp_path / "v.mp4", tmp_path, [], "videos/v.mp4")

        assert isinstance(result, vs._FfmpegFailed)
        assert proc.killed is False

    async def test_spawn_exception_returns_failed_marker(self, monkeypatch, tmp_path):
        async def _boom(*_a, **_k):
            raise OSError("ffmpeg 不存在")

        monkeypatch.setattr(vs.asyncio, "create_subprocess_exec", _boom)
        result = await vs._run_ffmpeg(tmp_path / "v.mp4", tmp_path, [], "videos/v.mp4")
        assert isinstance(result, vs._FfmpegFailed)

    async def test_ffmpeg_failure_discards_partial_frames(self, tmp_path, monkeypatch):
        """ffmpeg 失败/超时写出的半成品帧不能发布为正式缓存。"""
        rel = _video(tmp_path)

        async def _partial_then_fail(_video_path, out_dir, _extra, _rel):
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "frame_001.jpg").write_bytes(b"partial")
            return vs._FFMPEG_FAILED

        monkeypatch.setattr(vs, "_run_ffmpeg", _partial_then_fail)
        frames = await vs.extract_keyframes_for_video("insp-partial-fail", rel)

        assert frames == []
        assert not vs.keyframes_dir("insp-partial-fail").exists()
        assert not list(vs.keyframes_dir("insp-partial-fail").parent.glob(".insp-partial-fail*"))


async def test_filter_outputs_features_sorted_by_timestamp(tmp_path, monkeypatch):
    """近重复帧替换后 features 仍按时间序输出，change_score 计算相邻帧距离。"""
    frames = []
    for index in range(1, 4):
        path = tmp_path / f"frame_{index:03d}.jpg"
        path.write_bytes(b"x")
        frames.append(path)

    def _fake_feature(path, timestamp_seconds):
        # frame_001 与 frame_003 近重复；frame_003 更清晰并替换 frame_001
        return vs._FrameFeature(
            name=path.name,
            timestamp_seconds=timestamp_seconds,
            mean_luma=100.0,
            std_luma=50.0,
            sharpness=30.0 if path.name == "frame_003.jpg" else 10.0,
            dhash="0000000000000000" if path.name != "frame_002.jpg" else "ffffffffffffffff",
        )

    monkeypatch.setattr(vs, "_analyze_frame_feature", _fake_feature)
    kept, features, stats = vs._filter_and_select_keyframes(
        frames,
        {"frame_001.jpg": 0.0, "frame_002.jpg": 5.0, "frame_003.jpg": 10.0},
    )
    assert [path.name for path in kept] == ["frame_002.jpg", "frame_003.jpg"]
    assert [item.name for item in features] == ["frame_002.jpg", "frame_003.jpg"]
    assert [item.timestamp_seconds for item in features] == [5.0, 10.0]
    assert stats["dropped_duplicate"] == 1


async def test_residue_meta_directory_is_replaced(tmp_path, monkeypatch):
    """正式目录只有残留 meta.json（没有帧文件）时仍能成功发布新帧。"""
    rel = _video(tmp_path)
    out_dir = vs.keyframes_dir("insp-residue")
    out_dir.mkdir(parents=True)
    (out_dir / "meta.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(vs, "_run_ffmpeg", await _fake_ffmpeg_writer(1))

    frames = await vs.extract_keyframes_for_video("insp-residue", rel)

    assert [path.name for path in frames] == ["frame_001.jpg"]
    meta = vs._load_keyframes_meta(out_dir)
    assert meta is not None and meta["version"] == vs._KEYFRAME_META_VERSION
