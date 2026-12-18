"""人脸相关服务的未覆盖分支补测（client / crop / candidates / scan runner）。

覆盖四块：

- `face_client`：成功响应解析、非 JSON 错误体回退、传输层异常包装、register/match/
  list/delete 的路径与参数构造；
- `face_crop`：非法 bbox 面积/裁剪降级、子服务非 404 错误、无脸与裁剪异常回退整图；
- `person.face_candidates`：空素材列表、脏维度 embedding 过滤、聚类组里混入未知 ID；
- `task_runners.face_scan`：非法 scope、取消/缺文件/视频帧、永久错误 vs 可恢复重试、
  embed-batch 异常 item 容错、保留「已确认/已驳回」记录并重排序号。

全部不碰真实人脸子服务/浏览器/ffmpeg：HTTP 层用假响应，关键帧与嵌入用 monkeypatch。
"""

import io
import json

import httpx
import numpy as np
import pytest
from PIL import Image

from app.config import settings
from app.database import async_session
from app.models.face import InspirationFaceDetection
from app.models.inspiration import Inspiration
from app.models.person import Blogger, InspirationBlogger
from app.models.task import TaskQueue
from app.services import face_crop
from app.services.face_client import (
    FaceRecognitionClient,
    FaceServiceHttpError,
    FaceServiceUnavailableError,
)
from app.services.person import face_candidates
from app.services.task_runners import face_scan as runner
from app.services.task_runners.common import PermanentTaskError, RecoverableTaskError


# ── 通用造数辅助 ──


def _jpeg_bytes(size: tuple[int, int] = (64, 64), color=(80, 90, 100)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


async def _image_insp(insp_id: str, *, data: bytes | None = None, media: str = "image",
                      file_path: str | None = None) -> str:
    """插入一条素材行；给了 data 时把文件真实落到 storage。"""
    rel = file_path if file_path is not None else f"images/face-gap/{insp_id}.jpg"
    if data is not None:
        target = settings.storage_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    async with async_session() as db:
        db.add(
            Inspiration(
                id=insp_id,
                source_type="douyin",
                file_path=rel,
                media_type=media,
            )
        )
        await db.commit()
    return insp_id


async def _blogger(name: str = "候选博主") -> int:
    async with async_session() as db:
        row = Blogger(name=name, platform="douyin", source="manual")
        db.add(row)
        await db.commit()
        return row.id


# ═══════════════════════════════════════════════════════════════
#  face_client
# ═══════════════════════════════════════════════════════════════


class _FakeHttpClient:
    """最小假 httpx.AsyncClient：按预置响应/异常返回。"""

    def __init__(self, *, result=None, error: Exception | None = None):
        self._result = result
        self._error = error

    @property
    def is_closed(self) -> bool:
        return False

    async def request(self, *_args, **_kwargs):
        if self._error is not None:
            raise self._error
        return self._result


class _FakeResponse:
    def __init__(self, *, payload=None, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


async def test_client_success_returns_json(monkeypatch):
    """2xx 正常响应：返回解析后的 JSON（此前只覆盖了异常路径）。"""
    c = FaceRecognitionClient(base_url="http://face.test", timeout=5.0)
    monkeypatch.setattr(
        "app.services.face_client.httpx.AsyncClient",
        lambda **_kwargs: _FakeHttpClient(result=_FakeResponse(payload={"ok": True})),
    )
    assert await c.health() == {"ok": True}


async def test_client_http_error_with_plain_text_body(monkeypatch):
    """错误响应不是 JSON（如网关 HTML）：detail 退化为响应文本，不抛 JSONDecodeError。"""

    class _FakeClient:
        @property
        def is_closed(self) -> bool:
            return False

        async def request(self, method, url, **_kwargs):
            request = httpx.Request(method, url)
            response = httpx.Response(
                500, request=request, content=b"<html>gateway error</html>"
            )
            raise httpx.HTTPStatusError("500", request=request, response=response)

    monkeypatch.setattr(
        "app.services.face_client.httpx.AsyncClient", lambda **_kwargs: _FakeClient()
    )
    c = FaceRecognitionClient(base_url="http://face.test", timeout=5.0)

    with pytest.raises(FaceServiceHttpError) as exc:
        await c.health()
    assert exc.value.status_code == 500
    assert "gateway error" in exc.value.detail


async def test_client_transport_error_wrapped_as_unavailable(monkeypatch):
    """连接失败/超时等传输异常：包装为 FaceServiceUnavailableError（可恢复语义）。"""
    c = FaceRecognitionClient(base_url="http://face.test", timeout=5.0)
    monkeypatch.setattr(
        "app.services.face_client.httpx.AsyncClient",
        lambda **_kwargs: _FakeHttpClient(error=httpx.ConnectError("refused")),
    )

    with pytest.raises(FaceServiceUnavailableError) as exc:
        await c.health()
    assert "不可用" in str(exc.value)
    assert isinstance(exc.value, FaceServiceUnavailableError)


async def test_client_person_methods_construct_paths(monkeypatch):
    """register / match / list_persons / delete_person 的路径、方法与表单字段。"""
    captured: list[tuple] = []

    async def fake_request(method, path, *, timeout=None, **kwargs):
        captured.append((method, path, kwargs))
        return {"ok": True}

    c = FaceRecognitionClient(base_url="http://face.test", timeout=5.0)
    monkeypatch.setattr(c, "_request", fake_request)

    await c.register("p-1", "某博主", b"img")
    await c.match(b"face", top_k=3)
    await c.list_persons()
    await c.delete_person("p-1")

    assert captured[0][0:2] == ("POST", "/api/face/register")
    assert captured[0][2]["data"] == {"person_id": "p-1", "person_name": "某博主"}
    assert captured[0][2]["files"]["file"][0] == "image.jpg"
    assert captured[1][0:2] == ("POST", "/api/face/match")
    assert captured[1][2]["data"] == {"top_k": 3}
    assert captured[2][0:2] == ("GET", "/api/face/persons")
    assert captured[3][0:2] == ("DELETE", "/api/face/persons/p-1")


# ═══════════════════════════════════════════════════════════════
#  face_crop
# ═══════════════════════════════════════════════════════════════


def test_crop_face_rejects_zero_area_bbox():
    """bbox 退化零面积：抛 ValueError（调用方按「回退整图」处理）。"""
    with pytest.raises(ValueError) as exc:
        face_crop.crop_face(_jpeg_bytes(), [10, 10, 10, 10])
    assert "无效" in str(exc.value)


def test_face_area_handles_bad_bbox_shapes():
    """_face_area 对缺失/非四元/非数字 bbox 一律按 0 处理（挑主体脸时不炸）。"""
    assert face_crop._face_area({}) == 0.0
    assert face_crop._face_area({"bbox": None}) == 0.0
    assert face_crop._face_area({"bbox": [1, 2, 3]}) == 0.0
    assert face_crop._face_area({"bbox": "0,0,10,10"}) == 0.0
    assert face_crop._face_area({"bbox": ["a", "b", "c", "d"]}) == 0.0
    # 正常 bbox 按面积计算（负宽高按 0）
    assert face_crop._face_area({"bbox": [0, 0, 10, 20]}) == 200.0
    assert face_crop._face_area({"bbox": [10, 10, 0, 0]}) == 0.0


async def test_face_avatar_none_when_no_faces(monkeypatch):
    """子服务返回空 faces：不裁剪，直接回退整图。"""

    async def _embed(_data):
        return {"faces": []}

    monkeypatch.setattr(face_crop.face_client, "embed", _embed)
    assert await face_crop.face_avatar(_jpeg_bytes()) is None


async def test_face_avatar_none_on_non_404_http_error(monkeypatch):
    """子服务 500（非 404）：按不可用回退整图。"""

    async def _embed(_data):
        raise FaceServiceHttpError(500, "内部错误")

    monkeypatch.setattr(face_crop.face_client, "embed", _embed)
    assert await face_crop.face_avatar(_jpeg_bytes()) is None


async def test_face_avatar_none_when_crop_fails(monkeypatch):
    """人脸 bbox 非法导致裁剪失败：捕获异常回退整图（不向上抛）。"""

    async def _embed(_data):
        return {"faces": [{"bbox": ["x", "y", "z", "w"]}]}

    monkeypatch.setattr(face_crop.face_client, "embed", _embed)
    assert await face_crop.face_avatar(_jpeg_bytes()) is None


# ═══════════════════════════════════════════════════════════════
#  person.face_candidates
# ═══════════════════════════════════════════════════════════════


async def test_single_face_inspiration_ids_empty_input_returns_empty_set():
    async with async_session() as db:
        assert await face_candidates._single_face_inspiration_ids(db, []) == set()


async def test_list_face_candidates_skips_corrupt_embedding_dimension():
    """单条非 512 维脏 embedding 不能让整块面板 500：跳过它，其余口径照常。"""
    bid = await _blogger("脏向量博主")
    await _image_insp("fc-bad")
    async with async_session() as db:
        db.add(InspirationBlogger(inspiration_id="fc-bad", blogger_id=bid))
        db.add(
            InspirationFaceDetection(
                inspiration_id="fc-bad",
                face_index=0,
                embedding=b"\x00" * 8,  # 维度 2，脏数据
                det_score=0.9,
            )
        )
        await db.commit()

    async with async_session() as db:
        data = await face_candidates.list_face_candidates(db, bid)

    assert data["clusters"] == []
    assert data["candidate_faces"] == 0
    assert data["matched"] == []
    assert data["face_dim"] == face_candidates.FACE_DIM


async def test_list_face_candidates_builds_cluster_from_similar_faces():
    """三张同向量单脸素材 → 聚成一簇，包含封面/均分/前 3 张候选明细。"""
    bid = await _blogger("聚类候选博主")
    emb = np.full(face_candidates.FACE_DIM, 0.1, dtype=np.float32).tobytes()
    insp_ids = [f"fc-{i}" for i in range(3)]
    for iid in insp_ids:
        await _image_insp(iid)
    async with async_session() as db:
        for idx, iid in enumerate(insp_ids):
            db.add(InspirationBlogger(inspiration_id=iid, blogger_id=bid))
            db.add(
                InspirationFaceDetection(
                    inspiration_id=iid,
                    face_index=0,
                    embedding=emb,
                    det_score=0.8 + idx * 0.01,
                    bbox=json.dumps([0, 0, 10, 10]),
                )
            )
        await db.commit()

    async with async_session() as db:
        data = await face_candidates.list_face_candidates(db, bid)

    assert data["candidate_faces"] == 3
    assert len(data["clusters"]) == 1
    cluster = data["clusters"][0]
    assert cluster["size"] == 3
    assert len(cluster["candidates"]) == 3
    # 候选按 det_score 降序：最高的那张是封面
    assert cluster["candidates"][0]["det_score"] == pytest.approx(0.82)
    assert cluster["thumbnail_path"] == cluster["candidates"][0]["thumbnail_path"]


async def test_list_face_candidates_skips_cluster_with_unknown_detection_ids(monkeypatch):
    """聚类返回的组里若全是未知 detection id（脏结果）：跳过该组而非 KeyError。"""
    bid = await _blogger("脏聚类博主")
    emb = np.full(face_candidates.FACE_DIM, 0.1, dtype=np.float32).tobytes()
    await _image_insp("fc-dirty")
    async with async_session() as db:
        db.add(InspirationBlogger(inspiration_id="fc-dirty", blogger_id=bid))
        db.add(
            InspirationFaceDetection(
                inspiration_id="fc-dirty",
                face_index=0,
                embedding=emb,
                det_score=0.9,
            )
        )
        await db.commit()

    def _bad_clustering(*_args, **_kwargs):
        return {"groups": [{"detection_ids": [999999]}]}

    monkeypatch.setattr(face_candidates, "_run_clustering", _bad_clustering)

    async with async_session() as db:
        data = await face_candidates.list_face_candidates(db, bid)

    assert data["clusters"] == []
    assert data["candidate_faces"] == 1


# ═══════════════════════════════════════════════════════════════
#  task_runners.face_scan
# ═══════════════════════════════════════════════════════════════


async def test_create_face_scan_task_rejects_unknown_scope():
    async with async_session() as db:
        with pytest.raises(ValueError) as exc:
            await runner.create_face_scan_task(db, scope="bogus")
    assert "未知扫描范围" in str(exc.value)


async def test_create_face_scan_task_persists_scope_and_counts():
    """创建扫描任务：total 按 scope 统计，result 记录 scope/auto_match。"""
    await _image_insp("scan-img", data=_jpeg_bytes())
    await _image_insp("scan-vid", data=b"fake", media="video")
    bid = await _blogger("范围博主")
    async with async_session() as db:
        db.add(
            InspirationFaceDetection(
                inspiration_id="scan-img",
                face_index=0,
                embedding=b"\x00" * 8,
                match_status="confirmed",
                matched_blogger_id=bid,
            )
        )
        await db.commit()

    async with async_session() as db:
        inc = await runner.create_face_scan_task(db, scope="incremental", auto_match=True)
        semi = await runner.create_face_scan_task(db, scope="semi")
        full = await runner.create_face_scan_task(db, scope="all")

    assert (inc.total, semi.total, full.total) == (1, 1, 2)
    assert inc.result == {"scope": "incremental", "auto_match": True}
    assert inc.type == "face_scan" and inc.status == "pending"
    # 增量：扫描所有无检测记录素材；semi：跳过已有 confirmed 的素材；all：不过滤
    assert (inc.max_retries, full.max_retries) == (2, 2)


async def _make_scan_task(*, scope: str = "incremental", auto_match: bool = False,
                          status: str = "running") -> int:
    async with async_session() as db:
        task = TaskQueue(
            type="face_scan",
            status=status,
            progress=0,
            total=0,
            done=0,
            result={"scope": scope, "auto_match": auto_match},
            max_retries=2,
        )
        db.add(task)
        await db.commit()
        return task.id


async def test_execute_face_scan_already_cancelled_stops_without_match_task():
    """任务在开跑前已 cancelled：不扫任何素材、不建匹配任务，状态保持 cancelled。"""
    await _image_insp("scan-cancel", data=_jpeg_bytes())
    task_id = await _make_scan_task(scope="incremental", auto_match=True, status="cancelled")

    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        await runner.execute_face_scan(db, task)
        await db.refresh(task)

    assert task.status == "cancelled"
    assert task.result["cancelled"] is True
    assert task.result["scanned"] == 0
    assert task.result["match_task_id"] is None
    async with async_session() as db:
        match_tasks = (
            await db.execute(
                TaskQueue.__table__.select().where(TaskQueue.type == "face_match")
            )
        ).all()
    assert match_tasks == []


async def test_execute_face_scan_skips_row_without_file_path():
    """素材行 file_path 为空：计 failed_files 并剔除，不会死循环或 IndexError。"""
    await _image_insp("scan-empty-path", file_path="")
    task_id = await _make_scan_task()

    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        await runner.execute_face_scan(db, task)
        await db.refresh(task)

    assert task.result["scanned"] == 1
    assert task.result["failed_files"] == 1
    assert task.result["faces"] == 0
    assert task.total == 1


async def test_execute_face_scan_uses_video_keyframes(tmp_path, monkeypatch):
    """视频素材走关键帧检测（多帧合并到该素材名下）。"""
    frame = tmp_path / "frame.png"
    frame.write_bytes(_jpeg_bytes())

    async def _fake_keyframes(_insp_id, _fpath):
        return [frame, frame]

    monkeypatch.setattr(
        "app.services.task_runners.face_scan.video_service.extract_keyframes_for_video",
        _fake_keyframes,
    )

    async def _fake_embed_batch(images, filenames=None):
        return {
            "items": [
                {"index": i, "faces": [{"embedding": [0.1] * 4, "bbox": [0, 0, 2, 2], "det_score": 0.9}]}
                for i in range(len(images))
            ]
        }

    monkeypatch.setattr(runner.face_client, "embed_batch", _fake_embed_batch)
    await _image_insp("scan-video", data=b"fake", media="video")
    task_id = await _make_scan_task()

    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        await runner.execute_face_scan(db, task)
        await db.refresh(task)

    assert task.result["scanned"] == 1
    assert task.result["faces"] == 2  # 两帧各一张脸
    assert task.result["failed_files"] == 0


async def test_execute_face_scan_video_without_frames_counts_failed(monkeypatch):
    """视频抽不到关键帧（OSError 分支）：计 failed_files，不阻塞整批。"""

    async def _no_frames(_insp_id, _fpath):
        return []

    monkeypatch.setattr(
        "app.services.task_runners.face_scan.video_service.extract_keyframes_for_video",
        _no_frames,
    )
    await _image_insp("scan-video-empty", data=b"fake", media="video")
    task_id = await _make_scan_task()

    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        await runner.execute_face_scan(db, task)
        await db.refresh(task)

    assert task.result["scanned"] == 1
    assert task.result["failed_files"] == 1


async def test_execute_face_scan_http_error_is_permanent(monkeypatch):
    """子服务返回 4xx/5xx：按永久错误终止（重试不会好转）。"""
    await _image_insp("scan-http", data=_jpeg_bytes())

    async def _raise(_images, filenames=None):
        raise FaceServiceHttpError(400, "无法解析图片")

    monkeypatch.setattr(runner.face_client, "embed_batch", _raise)
    task_id = await _make_scan_task()

    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        with pytest.raises(PermanentTaskError) as exc:
            await runner.execute_face_scan(db, task)
    assert "400" in str(exc.value)


async def test_execute_face_scan_unavailable_retries_then_recoverable(monkeypatch):
    """子服务不可用：连续失败达阈值 → 可恢复错误（交 worker 重试），期间记录 error。"""
    await _image_insp("scan-unavail", data=_jpeg_bytes())
    monkeypatch.setattr(runner, "MAX_CONSECUTIVE_FAILED_BATCHES", 2)

    calls = {"n": 0}

    async def _unavailable(_images, filenames=None):
        calls["n"] += 1
        raise FaceServiceUnavailableError("connection refused")

    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr(runner.face_client, "embed_batch", _unavailable)
    monkeypatch.setattr(runner.asyncio, "sleep", _no_sleep)
    task_id = await _make_scan_task()

    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        with pytest.raises(RecoverableTaskError) as exc:
            await runner.execute_face_scan(db, task)

    assert calls["n"] == 2
    assert "连续 2 批不可用" in str(exc.value)


async def test_embed_batch_concurrent_skips_invalid_index_and_error_items(monkeypatch):
    """embed-batch 响应里缺 index/越界/单张 error 都被容错（不抛、不错位）。"""
    faces = [{"embedding": [0.1] * 4, "bbox": [0, 0, 2, 2], "det_score": 0.9}]

    async def _fake_batch(images, filenames=None):
        return {
            "items": [
                {"face_count": 0},  # 缺 index → 忽略
                {"index": 99, "faces": faces},  # 越界 → 忽略
                {"index": 0, "error": "decode failed"},  # 单张失败 → 空列表
                {"index": 1, "faces": faces},
            ]
        }

    monkeypatch.setattr(runner.face_client, "embed_batch", _fake_batch)

    out = await runner._embed_batch_concurrent([b"a", b"b"])

    assert out == [[], faces]


async def test_write_detections_preserves_excluded_and_reindexes():
    """重扫写入：已确认（锁定）与人工驳回记录保留、重排连续序号，新脸接在后面。"""
    await _image_insp("wd-keep")
    emb_locked = np.full(4, 0.5, dtype=np.float32).tobytes()
    emb_new = np.full(4, 0.9, dtype=np.float32).tobytes()
    async with async_session() as db:
        db.add(
            InspirationFaceDetection(
                inspiration_id="wd-keep",
                face_index=5,
                embedding=emb_locked,
                match_status="confirmed",
                det_score=0.95,
            )
        )
        db.add(
            InspirationFaceDetection(
                inspiration_id="wd-keep",
                face_index=9,
                embedding=b"\x01\x02\x03\x04",
                match_status=None,
                match_excluded=True,
            )
        )
        await db.commit()

    async with async_session() as db:
        await runner._write_detections(
            db,
            ["wd-keep"],
            [[{"embedding": [0.9, 0.9, 0.9, 0.9], "bbox": [0, 0, 10, 10], "det_score": 0.8}]],
        )
        await db.commit()

    async with async_session() as db:
        rows = (
            await db.execute(
                InspirationFaceDetection.__table__.select().where(
                    InspirationFaceDetection.inspiration_id == "wd-keep"
                )
            )
        ).all()
    # 锁定记录保留并重排为 face_index=0；被驳回记录保留并重排为 1；新脸为 2
    assert len(rows) == 3
    locked = [r for r in rows if r.match_status == "confirmed"]
    excluded = [r for r in rows if r.match_excluded]
    new_rows = [r for r in rows if r.match_status is None and not r.match_excluded]
    assert len(locked) == 1 and locked[0].face_index == 0
    assert len(excluded) == 1 and excluded[0].face_index == 1
    assert len(new_rows) == 1
    assert new_rows[0].face_index == 2
    assert new_rows[0].embedding == emb_new


async def test_execute_face_scan_samples_video_frames_evenly(tmp_path, monkeypatch):
    """视频人脸扫描均匀采样（首/中/尾），不再是只取前 N 帧。"""
    frames = []
    for index in range(5):
        frame = tmp_path / f"frame_{index + 1}.jpg"
        frame.write_bytes(f"frame-{index}".encode())
        frames.append(frame)

    async def _fake_keyframes(_insp_id, _fpath):
        return frames

    monkeypatch.setattr(
        "app.services.task_runners.face_scan.video_service.extract_keyframes_for_video",
        _fake_keyframes,
    )
    monkeypatch.setattr(settings, "face_scan_video_max_frames", 3)
    seen_images: list[list[bytes]] = []

    async def _fake_embed_batch(images, filenames=None):
        seen_images.append(list(images))
        return {
            "items": [
                {"index": i, "faces": [{"embedding": [0.1] * 4, "bbox": [0, 0, 2, 2], "det_score": 0.9}]}
                for i in range(len(images))
            ]
        }

    monkeypatch.setattr(runner.face_client, "embed_batch", _fake_embed_batch)
    await _image_insp("scan-video-sample", data=b"fake", media="video")
    task_id = await _make_scan_task()

    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        await runner.execute_face_scan(db, task)
        await db.refresh(task)

    assert seen_images == [[b"frame-0", b"frame-2", b"frame-4"]]
    assert task.result["faces"] == 3
