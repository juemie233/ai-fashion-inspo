"""视频关键帧提取服务。

用 ffmpeg 从视频素材中提取关键帧，保存到 ``storage/keyframes/{inspiration_id}/``：
- 不新增数据库表/字段，关键帧按「素材 ID 命名的目录」约定组织，
  前端通过 ``GET /api/files/keyframes/{inspiration_id}`` 按需列目录获取；
- 提取幂等（懒提取）：缓存有效时直接返回；元数据记录抽帧参数、视频指纹与
  帧时间戳，参数/视频变化或旧版无元数据缓存会自动失效重抽；
- 提取失败（文件缺失 / ffmpeg 报错 / 超时）静默降级返回空列表并记日志，
  不抛异常阻断上传、向量、人脸等主流程。

提取策略：
- 混合场景检测 + 固定间隔（``keyframe_scene_threshold`` > 0 时按画面突变或
  距上次抽帧超过 ``keyframe_interval_seconds`` 抽帧；阈值 0 仅固定间隔）；
- 内容过滤：过滤黑场/纯色/明显模糊/转场帧，近重复帧仅保留更清晰的一张；
- 短视频（抽不到间隔帧）先抽取候选帧再按清晰度与差异挑最多 3 帧；
- 单视频最多提取 ``keyframe_max_frames`` 帧，避免长视频刷爆磁盘。

关键帧的下游消费方：
- 向量链路（vector/similarity.py）：均匀采样多帧分别编码后聚合为 CLIP 图像向量；
- 人脸扫描（task_runners/face_scan.py）：均匀采样最多 N 帧（首尾优先）做人脸检测；
- AI 视频分析（主线收口）：按视频时长/变化密度自适应采样关键帧；
- 详情页（web DetailView）：横向滚动缩略图 + 帧级分析标记展示。
"""

import asyncio
import json
import logging
import math
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)

# ffmpeg 单次提取超时（秒）：长视频全量解码 + 大量抽帧需放宽，
# 超时强制终止避免挂死调用方（向量回填 / 人脸扫描任务）
_FFMPEG_TIMEOUT = 120
# ffprobe 探测时长超时（秒）
_FFPROBE_TIMEOUT = 10.0

# 关键帧缓存元数据文件名与算法版本（算法/字段变化时版本递增使旧缓存失效）
_KEYFRAME_META_FILE = "meta.json"
_KEYFRAME_META_VERSION = 2

# 短视频（按间隔/场景抽不到帧）兜底：先抽候选帧，再由内容过滤挑出至多 3 帧
_SHORT_VIDEO_CANDIDATE_FRAMES = 8
_SHORT_VIDEO_KEEP_FRAMES = 3

# 内容质量阈值（64×64 灰度；FIND_EDGES 去掉 2px 边框避免边缘高估）
_MIN_FRAME_LUMA = 10.0  # 平均亮度低于此值判黑场
_MIN_FRAME_STDDEV = 4.0  # 对比度过低判纯色/过曝/转场空白
_MIN_FRAME_EDGE = 2.0  # 边缘能量低于此值判模糊
_DUPLICATE_HAMMING_DISTANCE = 6  # dHash 64 位汉明距离 ≤ 此值视为近重复帧


class _FfmpegFailed:
    """标记 ffmpeg 启动失败/超时/非零退出（与「成功但无时间戳」的空列表区分）。"""


_FFMPEG_FAILED = _FfmpegFailed()

# showinfo 输出中的时间戳（如 `pts_time:2.5`）
_PTS_TIME_RE = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")

# 防止后台预热任务被垃圾回收的引用集合（任务结束后自动移除）
_prewarm_tasks: set[asyncio.Task] = set()


@dataclass
class _FrameFeature:
    """单张候选关键帧的视觉特征（用于过滤/去重/多样性采样）。"""

    name: str
    timestamp_seconds: float
    mean_luma: float
    std_luma: float
    sharpness: float
    dhash: str


def keyframes_dir(inspiration_id: str) -> Path:
    """返回指定素材的关键帧目录（``storage/keyframes/{inspiration_id}``）。"""
    return settings.keyframes_dir / inspiration_id


def _list_frame_files(directory: Path) -> list[Path]:
    """列出指定目录内的关键帧文件（按文件名排序，帧序号即时间顺序）。"""
    if not directory.is_dir():
        return []
    return sorted(directory.glob("frame_*.jpg"))


def _list_frames(directory: Path) -> list[Path]:
    """列出现有关键帧（只读正式目录，读不到临时抽帧目录里的半成品）。"""
    return _list_frame_files(directory)


def _temp_keyframes_dir(out_dir: Path) -> Path:
    """构造与正式目录同级的临时抽帧目录（含 pid + uuid，并发提取互不覆盖）。

    临时目录以 ``.`` 开头且不匹配 ``frame_*.jpg``，即使被误列也不会被当成缓存；
    抽帧完成后通过 :func:`_publish_keyframes` 原子改名为正式目录。
    """
    return out_dir.parent / f".{out_dir.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}"


def _build_filter_args() -> list[str]:
    """根据配置构造 ffmpeg 抽帧的 ``-vf`` 过滤参数。

    - 混合模式（threshold > 0）：画面突变（``scene > t``）**或**距上次抽帧超过
      ``keyframe_interval_seconds`` 都抽一帧；首帧由 ``isnan(prev_selected_t)`` 选中。
      表达式内逗号必须转义，否则会被 ffmpeg 当成过滤器分隔符；
    - 固定间隔模式（threshold ≤ 0）：``fps=1/interval`` 每隔 interval 秒抽一帧。
    - 场景/混合输出用 ``-fps_mode vfr``（ffmpeg 5.1+ 替代已移除的 ``-vsync vfr``）。
    """
    threshold = settings.keyframe_scene_threshold
    interval = max(settings.keyframe_interval_seconds, 0.1)
    if threshold and threshold > 0:
        expr = (
            f"gt(scene\\,{threshold})+isnan(prev_selected_t)+"
            f"gte(t-prev_selected_t\\,{interval})"
        )
        return ["-vf", f"select={expr}", "-fps_mode", "vfr"]
    return ["-vf", f"fps=1/{interval}"]


def _build_ffmpeg_cmd(
    video_path: Path, out_dir: Path, extra_args: list[str]
) -> list[str]:
    """拼出 ffmpeg 命令；给已有 ``-vf``/兜底输出追加 showinfo 以读取抽帧时间戳。"""
    args = list(extra_args)
    has_showinfo = any("showinfo" in item for item in args)
    if not has_showinfo:
        if "-vf" in args:
            idx = args.index("-vf")
            if idx + 1 < len(args):
                args[idx + 1] = f"{args[idx + 1]},showinfo"
        elif "-frames:v" in args:
            args = ["-vf", "showinfo", *args]
    return [
        "ffmpeg", "-y",
        "-i", str(video_path),
        *args,
        "-q:v", "2",
        str(out_dir / "frame_%03d.jpg"),
    ]


def _parse_showinfo_timestamps(log_path: Path) -> list[float]:
    """从 ffmpeg showinfo 日志解析按输出顺序的帧时间戳（秒）。"""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        logger.debug("读取 ffmpeg showinfo 日志失败（忽略）: %s", exc)
        return []
    return [float(value) for value in _PTS_TIME_RE.findall(text)]


async def _run_ffmpeg(
    video_path: Path, out_dir: Path, extra_args: list[str], video_rel_path: str
) -> list[float] | _FfmpegFailed:
    """跑一次 ffmpeg 抽帧（失败/超时只记日志，不抛异常），返回 showinfo 时间戳。

    超时、运行异常或 ffmpeg 非零退出时返回 ``_FFMPEG_FAILED`` 标记：调用方必须
    丢弃本次临时产出，绝不能把 ffmpeg 中途写出的半成品帧当作完整缓存发布。


    单独抽成函数是为了让「兜底重试」与测试都能复用同一段调用逻辑（子进程启动、
    超时终止、僵尸回收、时间戳日志读取）。输出文件命名固定 ``frame_%03d.jpg``。

    取消语义：协程被 cancel 时 ``asyncio.wait_for`` 抛 ``CancelledError``，
    ffmpeg 子进程不会自动退出，必须先 kill 并回收再向上抛——否则会留下孤儿
    ffmpeg 继续占用 CPU/文件句柄（Windows 上还会锁住临时目录导致清理失败）。
    """
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        log_path = out_dir / f".ffmpeg-log-{uuid.uuid4().hex[:8]}.txt"
        log_handle = open(log_path, "wb")  # noqa: SIM115 —— 子进程 stderr 需要持续持有的文件句柄
    except OSError as e:
        logger.warning(f"关键帧提取失败（创建日志文件失败，忽略）: {video_rel_path} — {e}")
        return _FFMPEG_FAILED
    try:
        cmd = _build_ffmpeg_cmd(video_path, out_dir, extra_args)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=log_handle,
            )
        except Exception as e:
            logger.warning(f"关键帧提取失败（ffmpeg 启动异常，忽略）: {video_rel_path} — {e}")
            return _FFMPEG_FAILED
        try:
            await asyncio.wait_for(proc.wait(), timeout=_FFMPEG_TIMEOUT)
        except TimeoutError:
            await _kill_and_reap(proc)
            logger.warning(f"关键帧提取超时（{_FFMPEG_TIMEOUT}s），已终止: {video_rel_path}")
            return _FFMPEG_FAILED
        except asyncio.CancelledError:
            # 暂停/取消/进程关闭触发的协程取消：必须先终止并回收子进程再向上抛
            await _kill_and_reap(proc)
            raise
        except Exception as e:
            await _kill_and_reap(proc)
            logger.warning(f"关键帧提取失败（ffmpeg 运行异常，忽略）: {video_rel_path} — {e}")
            return _FFMPEG_FAILED
        except BaseException:
            # KeyboardInterrupt / SystemExit 等同样不能留下孤儿 ffmpeg
            await _kill_and_reap(proc)
            raise
        returncode = getattr(proc, "returncode", 0)
        if returncode not in (0, None):
            logger.warning(
                f"关键帧提取失败（ffmpeg 退出码 {returncode}，丢弃可能的部分帧）: {video_rel_path}"
            )
            return _FFMPEG_FAILED
        try:
            log_handle.flush()
            return _parse_showinfo_timestamps(log_path)
        except OSError as exc:
            logger.debug("解析 showinfo 时间戳失败（忽略）: %s", exc)
            return []
    finally:
        try:
            log_handle.close()
        except OSError as exc:
            logger.debug("关闭 ffmpeg 日志句柄失败（忽略）: %s", exc)
        try:
            log_path.unlink()
        except OSError as exc:
            logger.debug("删除 ffmpeg 临时日志失败（忽略）: %s", exc)


async def _kill_and_reap(proc: asyncio.subprocess.Process) -> None:
    """终止 ffmpeg 子进程并回收（kill 后必须 wait，避免僵尸进程/句柄泄漏）。"""
    try:
        proc.kill()
    except ProcessLookupError as exc:
        logger.debug("_kill_and_reap: 进程已退出（预期降级）：%s", exc)
    except Exception as exc:  # noqa: BLE001 —— 清理失败不能掩盖原始异常/取消
        logger.debug("_kill_and_reap: kill 失败（忽略）：%s", exc)
    try:
        await proc.wait()
    except Exception as exc:  # noqa: BLE001 —— 回收失败同样只记日志
        logger.debug("_kill_and_reap: 回收子进程失败（忽略）：%s", exc)


def _extract_params() -> dict[str, Any]:
    """当前抽帧策略参数快照（写入 meta.json，用于判断缓存是否过期）。"""
    return {
        "interval_seconds": float(settings.keyframe_interval_seconds),
        "scene_threshold": float(settings.keyframe_scene_threshold),
        "max_frames": int(settings.keyframe_max_frames),
        "short_candidate_frames": _SHORT_VIDEO_CANDIDATE_FRAMES,
    }


def _load_keyframes_meta(out_dir: Path) -> dict[str, Any] | None:
    """读取关键帧元数据；缺失/损坏/非对象返回 None。"""
    path = out_dir / _KEYFRAME_META_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.debug("读取关键帧元数据失败（按缓存失效处理）: %s — %s", path, exc)
        return None
    return data if isinstance(data, dict) else None


def _keyframes_cache_valid(
    out_dir: Path, video_path: Path, video_rel_path: str, frames: list[Path]
) -> bool:
    """缓存有效条件：算法版本、抽帧参数、视频指纹（路径/大小/mtime）与帧清单都一致。"""
    meta = _load_keyframes_meta(out_dir)
    if not meta or meta.get("version") != _KEYFRAME_META_VERSION:
        return False
    if meta.get("params") != _extract_params():
        return False
    try:
        stat = video_path.stat()
    except OSError as exc:
        logger.debug("读取视频指纹失败（按缓存失效处理）: %s — %s", video_path, exc)
        return False
    video_meta = meta.get("video")
    if not isinstance(video_meta, dict):
        return False
    if (
        video_meta.get("rel_path") != video_rel_path
        or video_meta.get("size") != stat.st_size
        or video_meta.get("mtime_ns") != stat.st_mtime_ns
    ):
        return False
    frame_entries = meta.get("frames")
    if not isinstance(frame_entries, list) or not frame_entries:
        return False
    names = {
        entry.get("name")
        for entry in frame_entries
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }
    return names == {path.name for path in frames}


def _hamming_hex(a: str, b: str) -> int:
    """64 位十六进制 dHash 的汉明距离；解析失败按最大距离处理。"""
    try:
        return (int(a, 16) ^ int(b, 16)).bit_count()
    except (TypeError, ValueError) as exc:
        logger.debug("dHash 解析失败（按最大距离处理）: %s / %s — %s", a, b, exc)
        return 64


def _compute_dhash(gray_image) -> str:
    """计算 64 位差异哈希 dHash（9×8 灰度相邻像素比较）。"""
    from PIL import Image

    small = gray_image.resize((9, 8), Image.Resampling.BILINEAR)
    pixels = small.tobytes()
    bits = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if pixels[base + col] > pixels[base + col + 1] else 0)
    return f"{bits:016x}"


def _analyze_frame_feature(path: Path, timestamp_seconds: float) -> _FrameFeature | None:
    """读取候选帧并计算亮度/对比度/清晰度/dHash；无法解码返回 None。"""
    try:
        from PIL import Image, ImageFilter, ImageStat

        with Image.open(path) as image:
            image.load()
            gray = image.convert("L")
            small = gray.resize((64, 64), Image.Resampling.BILINEAR)
            stat = ImageStat.Stat(small)
            mean_luma = float(stat.mean[0])
            std_luma = float(stat.stddev[0])
            # 去掉 2px 边框：FIND_EDGES 对图像边界按黑色处理，纯色图边框会虚高
            edges = small.filter(ImageFilter.FIND_EDGES).crop((2, 2, 62, 62))
            sharpness = float(ImageStat.Stat(edges).mean[0])
            dhash = _compute_dhash(gray)
    except Exception as exc:  # noqa: BLE001 —— 单帧解码失败按无效帧跳过
        logger.debug("候选关键帧解析失败（跳过）: %s — %s", path, exc)
        return None
    return _FrameFeature(
        name=path.name,
        timestamp_seconds=timestamp_seconds,
        mean_luma=mean_luma,
        std_luma=std_luma,
        sharpness=sharpness,
        dhash=dhash,
    )


def _filter_and_select_keyframes(
    frames: list[Path],
    timestamp_by_name: dict[str, float],
    *,
    max_keep: int | None = None,
) -> tuple[list[Path], list[_FrameFeature], dict[str, Any]]:
    """过滤黑场/空白/模糊/近重复帧并返回保留帧与特征。

    - 所有候选帧均无法解码时（单测假帧/非图片）原样保留全部帧，保持降级行为；
    - 全部被质量阈值过滤时回退保留所有可解码帧，避免整段视频无分析源；
    - 近重复帧（dHash 汉明距离 ≤ 阈值）只保留更清晰的一张；
    - ``max_keep`` 用于短视频候选池：按清晰度挑最多 N 帧（保持时间顺序）。
    """
    stats: dict[str, Any] = {
        "candidate_frames": len(frames),
        "decoded_frames": 0,
        "dropped_invalid": 0,
        "dropped_dark": 0,
        "dropped_blank": 0,
        "dropped_blur": 0,
        "dropped_duplicate": 0,
        "dropped_limit": 0,
        "kept_frames": 0,
    }
    features: list[_FrameFeature] = []
    for path in frames:
        feature = _analyze_frame_feature(path, timestamp_by_name.get(path.name, 0.0))
        if feature is None:
            stats["dropped_invalid"] += 1
            continue
        features.append(feature)
    stats["decoded_frames"] = len(features)
    if not features:
        stats["kept_frames"] = len(frames)
        return list(frames), [], stats

    usable: list[_FrameFeature] = []
    for feature in features:
        if feature.mean_luma < _MIN_FRAME_LUMA:
            stats["dropped_dark"] += 1
            continue
        if feature.std_luma < _MIN_FRAME_STDDEV:
            stats["dropped_blank"] += 1
            continue
        if feature.sharpness < _MIN_FRAME_EDGE:
            stats["dropped_blur"] += 1
            continue
        usable.append(feature)
    if not usable:
        # 全部低于阈值（例如整体很暗/很糊的视频）：回退保留可解码帧，不丢分析源
        usable = features
        stats["fallback_all_filtered"] = True

    kept: list[_FrameFeature] = []
    for feature in usable:
        duplicate_index = -1
        nearest = 65
        for index, existing in enumerate(kept):
            distance = _hamming_hex(feature.dhash, existing.dhash)
            if distance < nearest:
                nearest = distance
                duplicate_index = index
        if duplicate_index >= 0 and nearest <= _DUPLICATE_HAMMING_DISTANCE:
            stats["dropped_duplicate"] += 1
            if feature.sharpness > kept[duplicate_index].sharpness:
                kept[duplicate_index] = feature
            continue
        kept.append(feature)

    if max_keep is not None and max_keep > 0 and len(kept) > max_keep:
        ranked = sorted(
            kept,
            key=lambda item: (item.sharpness, item.timestamp_seconds),
            reverse=True,
        )[:max_keep]
        keep_names = {item.name for item in ranked}
        stats["dropped_limit"] = len(kept) - len(ranked)
        kept = [item for item in kept if item.name in keep_names]
    # 近重复替换可能让后一帧覆盖早先槽位；按时间戳重排，保证 change_score 计算的是时间相邻帧
    kept.sort(key=lambda item: (item.timestamp_seconds, item.name))

    keep_names = {item.name for item in kept}
    kept_paths: list[Path] = []
    for path in frames:
        if path.name in keep_names:
            kept_paths.append(path)
            continue
        try:
            path.unlink()
        except OSError as exc:
            logger.debug("删除被过滤关键帧失败（忽略）: %s — %s", path, exc)
    stats["kept_frames"] = len(kept_paths)
    return kept_paths, kept, stats


def _change_score_from_features(features: list[_FrameFeature]) -> float:
    """相邻保留帧的平均 dHash 距离（0~1），刻画视频画面变化密度。"""
    if len(features) < 2:
        return 0.0
    distances = [
        _hamming_hex(left.dhash, right.dhash)
        for left, right in zip(features, features[1:], strict=False)
    ]
    return round(sum(distances) / len(distances) / 64.0, 4)


def adaptive_analysis_frame_count(
    duration_seconds: float | None,
    change_score: float = 0.0,
    *,
    min_frames: int = 3,
    max_frames: int = 8,
) -> int:
    """按视频时长与画面变化密度自适应分析帧数（受 min/max 约束）。

    - 时长未知/探测失败：回退 min_frames（避免固定放大成本）；
    - 时长档位：≤5s→min；≤15s→+1；≤30s→+2；≤60s→+3；≤120s→+4；更长→+5；
    - change_score ≥0.25（变化密集）额外 +1；≤0.08 且时长 >20s 减 1；
    - 最终夹在 [min_frames, max_frames]；min > max 时以 max 为准。
    """
    lo_candidate = max(1, int(min_frames or 1))
    hi = max(1, int(max_frames or lo_candidate))
    lo = min(lo_candidate, hi)
    if duration_seconds is None or duration_seconds <= 0:
        return lo
    if duration_seconds <= 5:
        base = lo
    elif duration_seconds <= 15:
        base = lo + 1
    elif duration_seconds <= 30:
        base = lo + 2
    elif duration_seconds <= 60:
        base = lo + 3
    elif duration_seconds <= 120:
        base = lo + 4
    else:
        base = lo + 5
    if change_score >= 0.25:
        base += 1
    elif 0.0 < change_score <= 0.08 and duration_seconds > 20:
        base -= 1
    return max(lo, min(hi, base))


def select_analysis_frames(
    frames: list[Path],
    max_n: int,
    features_by_name: dict[str, dict[str, Any]] | None = None,
) -> list[Path]:
    """从时间序关键帧中选最多 max_n 帧：优先首尾覆盖，其余按 dHash 距离最大化多样性。

    无可用 dHash 元数据（旧缓存/假帧）时回退 :func:`sample_frames` 均匀采样，
    保证既有行为与首尾帧规则不变。
    """
    frames = list(frames)
    if max_n <= 0 or len(frames) <= max_n:
        return frames
    if max_n == 1:
        return [frames[0]]
    features = features_by_name or {}
    hashes: list[str] = []
    sharpness: list[float] = []
    for frame in frames:
        entry = features.get(frame.name) or {}
        dhash = entry.get("dhash")
        if not isinstance(dhash, str) or not dhash:
            return sample_frames(frames, max_n)
        hashes.append(dhash)
        raw_sharp = entry.get("sharpness")
        sharpness.append(float(raw_sharp) if isinstance(raw_sharp, (int, float)) else 0.0)

    selected = [0, len(frames) - 1]
    selected_set = set(selected)
    while len(selected) < max_n:
        best_index = -1
        best_score: tuple[int, float] | None = None
        for index in range(len(frames)):
            if index in selected_set:
                continue
            min_distance = min(
                _hamming_hex(hashes[index], hashes[chosen]) for chosen in selected
            )
            score = (min_distance, sharpness[index])
            if best_score is None or score > best_score:
                best_score = score
                best_index = index
        if best_index < 0:
            break
        selected.append(best_index)
        selected_set.add(best_index)
    return [frames[index] for index in sorted(selected)]


def _assign_frame_timestamps(
    frames: list[Path],
    raw_timestamps: list[float],
    duration_seconds: float | None,
    *,
    fallback_used: bool,
) -> tuple[dict[str, float], str]:
    """把 ffmpeg showinfo 时间戳映射到帧；缺失时按策略估算并标注来源。"""
    if len(raw_timestamps) == len(frames):
        return (
            {path.name: round(float(value), 3) for path, value in zip(frames, raw_timestamps, strict=True)},
            "ffmpeg",
        )
    interval = max(settings.keyframe_interval_seconds, 0.1)
    step = min(interval, 0.5) if fallback_used else interval
    timestamps: dict[str, float] = {}
    for index, path in enumerate(frames):
        value = index * step
        if duration_seconds is not None and duration_seconds > 0:
            value = min(value, duration_seconds)
        timestamps[path.name] = round(value, 3)
    return timestamps, "estimated"


def _write_keyframes_meta(
    out_dir: Path,
    *,
    video_path: Path,
    video_rel_path: str,
    frames: list[Path],
    features: list[_FrameFeature],
    timestamp_by_name: dict[str, float],
    duration_seconds: float | None,
    change_score: float,
    stats: dict[str, Any],
    timestamps_source: str,
) -> None:
    """写入关键帧缓存元数据（视频指纹/抽帧参数/帧时间戳与质量特征）。"""
    try:
        stat = video_path.stat()
    except OSError as exc:
        logger.debug("写入关键帧元数据前读取视频指纹失败（跳过写入）: %s — %s", video_path, exc)
        return
    feature_by_name = {item.name: item for item in features}
    frame_entries: list[dict[str, Any]] = []
    for path in frames:
        feature = feature_by_name.get(path.name)
        frame_entries.append({
            "name": path.name,
            "timestamp_seconds": round(timestamp_by_name.get(path.name, 0.0), 3),
            "dhash": feature.dhash if feature else None,
            "sharpness": round(feature.sharpness, 3) if feature else None,
        })
    meta = {
        "version": _KEYFRAME_META_VERSION,
        "video": {
            "rel_path": video_rel_path,
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        },
        "params": _extract_params(),
        "duration_seconds": round(duration_seconds, 3)
        if duration_seconds is not None and duration_seconds > 0
        else None,
        "change_score": round(change_score, 4),
        "timestamps_source": timestamps_source,
        "stats": stats,
        "frames": frame_entries,
    }
    try:
        (out_dir / _KEYFRAME_META_FILE).write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning("写入关键帧元数据失败（忽略）: %s — %s", out_dir, exc)


async def _probe_video_duration(
    video_path: Path, video_rel_path: str = ""
) -> float | None:
    """用 ffprobe 读取视频时长（秒）；失败/超时返回 None（不影响抽帧主流程）。"""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(video_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except Exception as exc:  # noqa: BLE001 —— 探测失败按未知时长降级
        logger.debug("ffprobe 启动失败（忽略时长探测）: %s — %s", video_rel_path, exc)
        return None
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=_FFPROBE_TIMEOUT)
    except TimeoutError:
        await _kill_and_reap(proc)
        logger.debug("ffprobe 超时（忽略时长探测）: %s", video_rel_path)
        return None
    except asyncio.CancelledError:
        await _kill_and_reap(proc)
        raise
    except Exception as exc:  # noqa: BLE001 —— 含测试替身缺少 communicate 的情况
        if hasattr(proc, "communicate"):
            await _kill_and_reap(proc)
        logger.debug("ffprobe 读取失败（忽略时长探测）: %s — %s", video_rel_path, exc)
        return None
    try:
        duration = float(stdout.decode("utf-8", "replace").strip())
    except ValueError:
        logger.debug("ffprobe 输出非数字（忽略时长探测）: %s", video_rel_path)
        return None
    return duration if math.isfinite(duration) and duration > 0 else None


def _publish_keyframes(
    tmp_dir: Path, out_dir: Path, *, replace_existing: bool = False
) -> list[Path]:
    """把临时抽帧目录原子发布为正式关键帧目录，返回正式目录中的帧列表。

    - 目标目录不存在：``os.replace`` 原子改名为正式目录（同文件系统 rename）；
    - ``replace_existing=True``（参数/视频变化/旧缓存无元数据）：先把旧目录原子
      移到同级备份目录，再 rename 新目录；失败时恢复旧目录，避免丢失现有帧；
    - 目标目录已存在（并发提取抢先完成 / 历史遗留）：丢弃临时目录并返回现有帧；
      若目标目录存在但没有帧（空目录），先移除空目录再重试一次，避免卡在
      「目录存在但无帧、每次 rename 都失败」的死循环；
    - Windows 对已存在目录 rename 会抛 ``FileExistsError`` / ``PermissionError``
      （均为 ``OSError``），统一走上述回退逻辑；
    - 其它 ``OSError``：记录告警并回退读取正式目录现有帧（没有则返回空）。
    """
    if replace_existing and out_dir.exists():
        backup_dir = out_dir.parent / f".{out_dir.name}.old-{uuid.uuid4().hex[:8]}"
        try:
            os.replace(out_dir, backup_dir)
        except OSError as exc:
            logger.warning(
                "关键帧旧缓存目录替换失败（保留旧缓存）: %s — %s", out_dir.name, exc
            )
            return _list_frames(out_dir)
        try:
            os.replace(tmp_dir, out_dir)
        except OSError as exc:
            try:
                os.replace(backup_dir, out_dir)
            except OSError as restore_exc:
                logger.warning(
                    "关键帧新缓存发布失败且恢复旧缓存失败: %s — %s / %s",
                    out_dir.name,
                    exc,
                    restore_exc,
                )
            else:
                logger.warning(
                    "关键帧新缓存发布失败，已恢复旧缓存: %s — %s", out_dir.name, exc
                )
            return _list_frames(out_dir)
        shutil.rmtree(backup_dir, ignore_errors=True)
        return _list_frames(out_dir)
    try:
        os.replace(tmp_dir, out_dir)
        return _list_frames(out_dir)
    except OSError as exc:
        existing = _list_frames(out_dir)
        if existing:
            logger.info(
                "关键帧正式目录已由其它提取生成（%s 帧），丢弃本次临时目录: %s（%s）",
                len(existing),
                out_dir.name,
                exc,
            )
            return existing
        # 目标存在但没有任何帧（空目录/仅残留 meta.json 等非帧文件）：清理后原子改名
        try:
            if out_dir.is_dir():
                if any(out_dir.iterdir()):
                    shutil.rmtree(out_dir)
                else:
                    out_dir.rmdir()
            os.replace(tmp_dir, out_dir)
            return _list_frames(out_dir)
        except OSError as retry_exc:
            logger.warning(
                "关键帧临时目录落盘失败（回退现有帧）: %s — %s / %s",
                out_dir.name,
                exc,
                retry_exc,
            )
            return _list_frames(out_dir)


async def extract_keyframes_for_video(
    inspiration_id: str, video_rel_path: str
) -> list[Path]:
    """提取单个视频的关键帧（带缓存校验/内容过滤/元数据），返回帧绝对路径列表。

    参数:
        inspiration_id: 素材 ID（作为关键帧子目录名）
        video_rel_path: 视频文件相对 storage_root 的路径（如 ``videos/2026-08/x.mp4``）

    说明:
        - **缓存命中**：已有帧 + meta.json 中的算法版本/抽帧参数/视频指纹（路径、
          大小、mtime）」与帧清单全部一致才直接返回；参数或视频变化/旧缓存无元数据
          自动重抽并替换正式目录；
        - **混合抽帧**：场景变化 + 间隔兜底；内容过滤会丢弃黑场/空白/模糊帧，
          近重复帧只保留更清晰一张；短视频先抽 8 个候选再挑至多 3 帧；
        - **时间戳元数据**：ffmpeg showinfo 读取帧 pts_time；失败时按间隔估算并标注
          ``timestamps_source=estimated``；``meta.json`` 同时记录时长与变化密度；
        - **并发安全与原子落盘**：ffmpeg 输出到与正式目录同级的临时目录
          （含 pid + uuid），成功后原子 rename 为正式目录；目标目录已存在
          （别的提取抢先完成）则丢弃临时目录并返回现有帧。这样 ``_list_frames``
          只会看到完整帧集合，不会把「抽到一半的帧」当缓存；
        - 视频文件缺失、ffmpeg 报错或超时均静默降级返回空列表，仅记日志，
          不抛异常（调用方多为上传/向量/人脸主流程，失败不应阻断）。
    """
    if not video_rel_path:
        return []
    video_path = settings.storage_root / video_rel_path
    if not video_path.exists():
        logger.warning(f"关键帧提取跳过（视频文件缺失）: {video_rel_path}")
        return []

    out_dir = keyframes_dir(inspiration_id)
    existing = _list_frames(out_dir)
    if existing and _keyframes_cache_valid(out_dir, video_path, video_rel_path, existing):
        return existing
    # 目录已存在（哪怕只有残留 meta/空目录）都走替换流程，避免 os.replace 因目标非空失败
    stale_existing = out_dir.exists()

    tmp_dir = _temp_keyframes_dir(out_dir)
    try:
        tmp_dir.mkdir(parents=True, exist_ok=True)
        # 主路径：混合场景检测 + 固定间隔抽帧 + 帧数上限（长视频不会把磁盘刷爆）
        primary_result = await _run_ffmpeg(
            video_path,
            tmp_dir,
            [*_build_filter_args(), "-frames:v", str(settings.keyframe_max_frames)],
            video_rel_path,
        )
        if isinstance(primary_result, _FfmpegFailed):
            logger.warning(f"关键帧抽取失败（ffmpeg 异常/超时，放弃本次产出）: {video_rel_path}")
            return []
        raw_timestamps = primary_result or []
        raw_frames = _list_frame_files(tmp_dir)
        fallback_used = False
        if not raw_frames:
            # 兜底：对短于抽帧间隔的视频先抽一批候选帧，再由内容过滤挑清晰且互异的帧
            fallback_n = max(
                1, min(_SHORT_VIDEO_CANDIDATE_FRAMES, int(settings.keyframe_max_frames))
            )
            logger.info(
                f"关键帧按主策略抽取为空，改用「抽取 {fallback_n} 个候选帧」兜底: {video_rel_path}"
            )
            fallback_result = await _run_ffmpeg(
                video_path,
                tmp_dir,
                ["-frames:v", str(fallback_n)],
                video_rel_path,
            )
            if isinstance(fallback_result, _FfmpegFailed):
                logger.warning(
                    f"关键帧兜底抽取失败（ffmpeg 异常/超时，放弃本次产出）: {video_rel_path}"
                )
                return []
            raw_timestamps = fallback_result or []
            raw_frames = _list_frame_files(tmp_dir)
            fallback_used = True
        if not raw_frames:
            logger.warning(f"关键帧提取失败（无帧产出，忽略）: {video_rel_path}")
            return []

        # 探测时长放在主抽取之后：既用于元数据/自适应帧数，也不阻塞 ffmpeg 主路径；
        # 测试替身不支持 communicate 时自动降级 None。
        duration = await _probe_video_duration(video_path, video_rel_path)
        timestamp_by_name, timestamps_source = _assign_frame_timestamps(
            raw_frames,
            raw_timestamps,
            duration,
            fallback_used=fallback_used,
        )
        max_keep = (
            min(_SHORT_VIDEO_KEEP_FRAMES, int(settings.keyframe_max_frames))
            if fallback_used
            else None
        )
        kept_frames, features, stats = await asyncio.to_thread(
            _filter_and_select_keyframes,
            raw_frames,
            timestamp_by_name,
            max_keep=max_keep,
        )
        if not kept_frames:
            logger.warning(f"关键帧过滤后无可用帧，忽略: {video_rel_path}")
            return []
        stats["fallback_used"] = fallback_used
        change_score = _change_score_from_features(features)
        _write_keyframes_meta(
            tmp_dir,
            video_path=video_path,
            video_rel_path=video_rel_path,
            frames=kept_frames,
            features=features,
            timestamp_by_name=timestamp_by_name,
            duration_seconds=duration,
            change_score=change_score,
            stats=stats,
            timestamps_source=timestamps_source,
        )
        published = _publish_keyframes(
            tmp_dir, out_dir, replace_existing=stale_existing
        )
        if published:
            logger.info(
                f"关键帧提取完成: 素材 {inspiration_id}，共 {len(published)} 帧 "
                f"(候选 {stats['candidate_frames']}，丢弃重复 {stats['dropped_duplicate']})"
            )
        return published
    finally:
        # 成功 rename 后 tmp_dir 已不存在；失败/取消/空产出都清理临时目录
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)


async def extract_keyframes(inspiration) -> list[Path]:
    """提取素材关键帧（懒提取入口，对 image/非视频素材返回空列表）。

    幂等：已提取过（帧数 > 0）直接返回；失败静默降级返回空列表。
    """
    # 同步读取属性后再进入子流程，避免会话关闭后属性过期（expire_on_commit）问题
    insp_id = inspiration.id
    rel_path = inspiration.file_path
    if getattr(inspiration, "media_type", None) != "video":
        return []
    return await extract_keyframes_for_video(str(insp_id), rel_path)


async def get_keyframes(inspiration_id: str) -> list[Path]:
    """列出现有关键帧（只读，不触发提取），返回按时间序排序的路径列表。"""
    return _list_frames(keyframes_dir(str(inspiration_id)))


def get_keyframes_metadata(inspiration_id: str) -> dict[str, Any] | None:
    """返回当前算法版本的有效关键帧元数据（缺失/旧版本返回 None）。"""
    meta = _load_keyframes_meta(keyframes_dir(str(inspiration_id)))
    if not meta or meta.get("version") != _KEYFRAME_META_VERSION:
        return None
    return meta


def keyframes_fingerprint_from_meta(
    meta: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """从关键帧元数据提取缓存指纹（视频指纹 + 抽帧参数）；无元数据返回 None。"""
    if not isinstance(meta, dict):
        return None
    return {"video": meta.get("video"), "params": meta.get("params")}


def get_keyframes_fingerprint(inspiration_id: str) -> dict[str, Any] | None:
    """返回当前有效关键帧缓存的指纹（分析快照据此判断帧是否已被重抽替换）。"""
    return keyframes_fingerprint_from_meta(get_keyframes_metadata(inspiration_id))


def get_keyframe_timestamp_map(inspiration_id: str) -> dict[str, float]:
    """返回关键帧文件名 → 时间戳（秒）映射；无有效元数据返回空字典。"""
    meta = get_keyframes_metadata(inspiration_id)
    if not meta:
        return {}
    result: dict[str, float] = {}
    entries = meta.get("frames")
    if not isinstance(entries, list):
        return result
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        ts = entry.get("timestamp_seconds")
        if (
            isinstance(name, str)
            and isinstance(ts, (int, float))
            and math.isfinite(float(ts))
            and float(ts) >= 0
        ):
            result[name] = round(float(ts), 3)
    return result


def get_analysis_frame_timings(
    inspiration_id: str, frame_paths: list[str]
) -> tuple[list[float | None], float | None]:
    """解析参与分析帧的时间戳与视频时长（供帧级快照写入日志）。

    按帧文件名匹配关键帧元数据；旧缓存/元数据缺失时时间戳为 None，
    不阻断分析主流程（前端降级展示帧序号）。
    """
    meta = get_keyframes_metadata(inspiration_id)
    if not meta:
        return [None] * len(frame_paths), None
    ts_by_name = get_keyframe_timestamp_map(inspiration_id)
    raw_duration = meta.get("duration_seconds")
    duration = (
        float(raw_duration)
        if isinstance(raw_duration, (int, float))
        and math.isfinite(float(raw_duration))
        and float(raw_duration) > 0
        else None
    )
    timestamps: list[float | None] = []
    for frame_path in frame_paths:
        timestamps.append(ts_by_name.get(Path(frame_path).name))
    return timestamps, duration


async def ensure_first_frame(inspiration) -> Path | None:
    """确保关键帧已提取并返回第一帧路径（兼容入口：AI 测试分析首帧等）。

    图像向量已改为多帧聚合（``resolve_vector_frames``），人脸扫描已改为均匀采样。
    无帧可提取（非视频、文件缺失、ffmpeg 失败）返回 None，调用方据此降级。
    """
    frames = await extract_keyframes(inspiration)
    return frames[0] if frames else None


def _cleanup_keyframes_sync(inspiration_id: str) -> None:
    """同步删除素材的关键帧目录（物理删除链路调用，失败仅记日志）。"""
    directory = keyframes_dir(inspiration_id)
    try:
        if directory.is_dir():
            shutil.rmtree(directory)
    except OSError as e:
        logger.warning(f"清理关键帧目录失败（忽略）: {inspiration_id} — {e}")


async def cleanup_keyframes(inspiration_id: str) -> None:
    """删除单个素材的关键帧目录（素材物理删除时调用，幂等）。"""
    await asyncio.to_thread(_cleanup_keyframes_sync, str(inspiration_id))


def sample_frames(frames: list[Path], max_n: int) -> list[Path]:
    """从时间序帧列表中均匀采样最多 max_n 帧（覆盖全片而非只取开头）。

    max_n <= 0 视为不限制（返回全部帧）；帧数不超过上限时原样返回；
    超过时按等距索引采样（首尾帧优先保留：开头交代整体、结尾常有完整
    造型，中间均匀取点）。
    """
    frames = list(frames)
    if max_n <= 0 or len(frames) <= max_n:
        return frames
    if max_n == 1:
        return [frames[0]]
    positions = [round(i * (len(frames) - 1) / (max_n - 1)) for i in range(max_n)]
    # 去重（round 可能产生重复位置）并保持时间序
    return [frames[i] for i in dict.fromkeys(positions)]


async def resolve_vector_frames(inspiration) -> list[Path]:
    """解析素材的图像向量编码源帧列表（相对/绝对路径由本函数统一）。

    - 图片素材 → 原图（存在时返回单元素列表）；
    - 视频素材 → 懒提取关键帧后均匀采样最多 ``video_vector_max_frames`` 帧
      （首尾优先，覆盖全片穿搭，而非只看首帧）；
    - 其他类型 / 文件缺失 / 无可用关键帧 → 空列表（调用方按无法编码降级）。
    """
    media_type = getattr(inspiration, "media_type", None)
    if media_type == "video":
        frames = await extract_keyframes(inspiration)
        if not frames:
            return []
        max_frames = max(1, int(getattr(settings, "video_vector_max_frames", 3) or 3))
        return sample_frames(frames, max_frames)
    if media_type == "image":
        rel_path = getattr(inspiration, "file_path", None)
        if not rel_path:
            return []
        full_path = settings.storage_root / rel_path
        return [full_path] if full_path.exists() else []
    return []


async def resolve_analysis_frames(inspiration) -> list[str]:
    """解析素材的「多帧分析源」：返回相对 storage_root 的帧路径列表。

    图片素材 → [原图相对路径]（单帧，与既有 analyze_image 链路一致）；
    视频素材 → 提取关键帧后按视频时长/变化密度自适应分析帧数（受
    ``video_analysis_min_frames`` / ``video_analysis_max_frames`` 约束），再用
    dHash 多样性采样（首尾优先 + 最远距离补齐）；无元数据时退化为均匀采样；
    其余类型 → []。
    """
    media_type = getattr(inspiration, "media_type", None)
    if media_type == "image":
        return [inspiration.file_path]
    if media_type != "video":
        return []

    insp_id = str(inspiration.id)
    frames = await extract_keyframes(inspiration)
    if not frames:
        return []
    meta = _load_keyframes_meta(keyframes_dir(insp_id))
    duration: float | None = None
    change_score = 0.0
    features_by_name: dict[str, dict[str, Any]] = {}
    if meta and meta.get("version") == _KEYFRAME_META_VERSION:
        raw_duration = meta.get("duration_seconds")
        if isinstance(raw_duration, (int, float)) and raw_duration > 0:
            duration = float(raw_duration)
        raw_change = meta.get("change_score")
        if isinstance(raw_change, (int, float)):
            change_score = max(0.0, min(1.0, float(raw_change)))
        entries = meta.get("frames")
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                    features_by_name[entry["name"]] = entry
    min_frames = int(getattr(settings, "video_analysis_min_frames", 3) or 1)
    max_frames = int(getattr(settings, "video_analysis_max_frames", 3) or 1)
    target = adaptive_analysis_frame_count(
        duration,
        change_score,
        min_frames=min_frames,
        max_frames=max_frames,
    )
    sampled = select_analysis_frames(frames, target, features_by_name)
    return [f.relative_to(settings.storage_root).as_posix() for f in sampled]


async def cleanup_keyframes_batch(inspiration_ids: list[str]) -> None:
    """批量删除多个素材的关键帧目录（批量物理删除/清空垃圾桶时调用，幂等）。"""
    for insp_id in inspiration_ids:
        await asyncio.to_thread(_cleanup_keyframes_sync, str(insp_id))


def prewarm_keyframes(inspiration) -> None:
    """视频入库后后台预热关键帧（fire-and-forget，不阻塞上传响应）。

    从 ORM 对象同步捕获所需属性后调度后台任务，规避会话提交后属性过期；
    提取失败仅记日志（详情页首次访问 / 向量回填 / 人脸扫描会懒提取兜底）。
    """
    insp_id = str(inspiration.id)
    rel_path = inspiration.file_path
    if getattr(inspiration, "media_type", None) != "video":
        return

    async def _run() -> None:
        try:
            await extract_keyframes_for_video(insp_id, rel_path)
        except Exception as e:  # 兜底：预热失败绝不影响主流程
            logger.warning(f"关键帧后台预热失败（忽略）: {insp_id} — {e}")

    task = asyncio.create_task(_run())
    _prewarm_tasks.add(task)
    task.add_done_callback(_prewarm_tasks.discard)
