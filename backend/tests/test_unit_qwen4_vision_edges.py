"""Qwen4 参考图识别的边界用例：图片编码、参考图过滤、响应解析与错误映射。"""

from __future__ import annotations

import base64
import io
import uuid

import httpx
import pytest
from PIL import Image

from app.config import settings
from app.database import async_session
from app.models.inspiration import Inspiration
from app.services import qwen4_vision

_NO_JSON = object()


class _Resp:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is _NO_JSON:
            raise ValueError("not json")
        return self._payload


class _Client:
    def __init__(self, response, captured):
        self._response = response
        self._captured = captured

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def post(self, url, json=None):
        self._captured["url"] = url
        self._captured["payload"] = json
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


def _mock_client(monkeypatch, response) -> dict:
    captured: dict = {}
    monkeypatch.setattr(
        qwen4_vision.httpx,
        "AsyncClient",
        lambda **_kwargs: _Client(response, captured),
    )
    return captured


def _write_image(
    rel: str | None = None,
    *,
    mode: str = "RGB",
    size: tuple[int, int] = (64, 48),
    fmt: str = "JPEG",
    color="red",
) -> str:
    if fmt == "JPEG" and mode not in ("RGB", "L"):
        fmt = "PNG"
    rel = rel or f"images/qwen4-edge-{uuid.uuid4().hex}.{fmt.lower()}"
    path = settings.storage_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new(mode, size, color).save(path, format=fmt)
    return rel


async def _add_insp(rel: str, **overrides) -> str:
    insp_id = str(uuid.uuid4())
    payload = {
        "source_type": "manual_upload",
        "file_path": rel,
        "media_type": "image",
        "quality_status": "approved",
        "rating": 0,
    }
    payload.update(overrides)
    async with async_session() as db:
        db.add(Inspiration(id=insp_id, **payload))
        await db.commit()
    return insp_id


def test_encode_reference_image_converts_modes_and_limits_size():
    rel = _write_image(mode="RGBA", size=(2048, 512))
    path = settings.storage_root / rel
    encoded = qwen4_vision._encode_reference_image(path)
    raw = base64.b64decode(encoded)
    with Image.open(io.BytesIO(raw)) as decoded:
        assert decoded.mode == "RGB"
        assert decoded.size == (1024, 256)

    gray_rel = _write_image(mode="L", size=(32, 32), fmt="PNG")
    gray = qwen4_vision._encode_reference_image(settings.storage_root / gray_rel)
    with Image.open(io.BytesIO(base64.b64decode(gray))) as decoded:
        assert decoded.mode == "RGB"


def test_resolve_image_path_accepts_nested_relative_path(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    target = tmp_path / "images" / "a.jpg"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"x")
    assert qwen4_vision._resolve_image_path("images/a.jpg") == target.resolve()


def test_extract_content_variants():
    extract = qwen4_vision._extract_content
    assert extract(None) == ""
    assert extract([]) == ""
    assert extract({}) == ""
    assert extract({"choices": []}) == ""
    assert extract({"choices": "bad"}) == ""
    assert extract({"choices": ["not-dict"]}) == ""
    assert extract({"choices": [{"message": "bad"}]}) == ""
    assert extract({"choices": [{"message": {"content": None}}]}) == ""
    assert extract({"choices": [{"message": {"content": " 文本 "}}]}) == "文本"
    assert (
        extract(
            {
                "choices": [
                    {
                        "message": {
                            "content": [
                                {"type": "text", "text": "第一"},
                                {"type": "image_url", "text": "忽略"},
                                "bad-part",
                                {"type": "text", "text": "第二"},
                            ]
                        }
                    }
                ]
            }
        )
        == "第一第二"
    )
    assert (
        extract({"choices": [{"message": {"content": "<THINK>x</THINK>\n```python\n正文\n```\n"}}]}) == "正文"
    )


def test_error_detail_handles_json_and_plain_text():
    detail = qwen4_vision._error_detail
    assert detail(httpx.Response(500, text="plain failure")) == "plain failure"
    assert detail(httpx.Response(500, text="   ")) == "HTTP 500"
    assert detail(httpx.Response(500, json={"error": "字符串错误"})) == "字符串错误"
    assert detail(httpx.Response(500, json={"error": {"message": "对象错误"}})) == "对象错误"
    assert detail(httpx.Response(500, json={"detail": "detail错误"})) == "detail错误"
    assert detail(httpx.Response(500, json={"other": "x"})) == '{"other":"x"}'
    assert detail(httpx.Response(500, json=["list"])) == '["list"]'


async def test_load_reference_images_empty_ids_rejected(client):
    async with async_session() as db:
        with pytest.raises(qwen4_vision.Qwen4VisionError) as exc:
            await qwen4_vision._load_reference_images(db, ["", ""])
    assert exc.value.status_code == 400
    assert "至少 1 张" in exc.value.message


async def test_load_reference_images_dedups_and_skips_unusable(client):
    rel = _write_image()
    insp_id = await _add_insp(rel)
    deleted_id = await _add_insp(rel)
    async with async_session() as db:
        row = await db.get(Inspiration, deleted_id)
        from app.utils.time import utcnow

        row.deleted_at = utcnow()
        await db.commit()

    async with async_session() as db:
        used_ids, parts = await qwen4_vision._load_reference_images(
            db, [insp_id, insp_id, "", deleted_id, "not-exist"]
        )
    assert used_ids == [insp_id]
    assert len(parts) == 1
    assert parts[0]["type"] == "image_url"


async def test_load_reference_images_skips_video_missing_file_and_bad_image(client, tmp_path):
    video_rel = _write_image(fmt="JPEG")
    video_id = await _add_insp(video_rel, media_type="video")
    missing_id = await _add_insp("images/does-not-exist-xyz.jpg")
    bad_rel = "images/qwen4-bad-bytes.jpg"
    bad_path = settings.storage_root / bad_rel
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    bad_path.write_bytes(b"not an image")
    bad_id = await _add_insp(bad_rel)

    async with async_session() as db:
        with pytest.raises(qwen4_vision.Qwen4VisionError) as exc:
            await qwen4_vision._load_reference_images(db, [video_id, missing_id, bad_id])
    assert exc.value.status_code == 404
    assert "未找到可用的参考图片" in exc.value.message


async def test_describe_multiple_images_builds_intro_and_order(client, monkeypatch):
    id1 = await _add_insp(_write_image())
    id2 = await _add_insp(_write_image())
    captured = _mock_client(
        monkeypatch,
        _Resp(
            200,
            {"choices": [{"message": {"content": "两张参考图的描述"}}]},
        ),
    )
    async with async_session() as db:
        out = await qwen4_vision.describe_reference_images(db, [id1, id2])
    assert out["image_count"] == 2
    assert out["inspiration_ids"] == [id1, id2]
    assert out["prompt"] == "两张参考图的描述"
    assert isinstance(out["elapsed_ms"], int)
    text = captured["payload"]["messages"][1]["content"][0]["text"]
    assert "以下 2 张参考图中第 1 张为主参考" in text


async def test_describe_timeout_maps_to_504(client, monkeypatch):
    insp_id = await _add_insp(_write_image())
    _mock_client(monkeypatch, httpx.ReadTimeout("timeout"))
    async with async_session() as db:
        with pytest.raises(qwen4_vision.Qwen4VisionError) as exc:
            await qwen4_vision.describe_reference_images(db, [insp_id])
    assert exc.value.status_code == 504
    assert "超时" in exc.value.message


async def test_describe_other_http_error_maps_to_502(client, monkeypatch):
    insp_id = await _add_insp(_write_image())
    _mock_client(monkeypatch, httpx.ReadError("broken pipe"))
    async with async_session() as db:
        with pytest.raises(qwen4_vision.Qwen4VisionError) as exc:
            await qwen4_vision.describe_reference_images(db, [insp_id])
    assert exc.value.status_code == 502
    assert "Qwen4 请求失败" in exc.value.message


async def test_describe_http_error_with_plain_text_body(client, monkeypatch):
    insp_id = await _add_insp(_write_image())
    _mock_client(monkeypatch, _Resp(503, _NO_JSON, text="overloaded"))
    async with async_session() as db:
        with pytest.raises(qwen4_vision.Qwen4VisionError) as exc:
            await qwen4_vision.describe_reference_images(db, [insp_id])
    assert exc.value.status_code == 502
    assert "overloaded" in exc.value.message


async def test_describe_invalid_json_maps_to_502(client, monkeypatch):
    insp_id = await _add_insp(_write_image())
    _mock_client(monkeypatch, _Resp(200, _NO_JSON))
    async with async_session() as db:
        with pytest.raises(qwen4_vision.Qwen4VisionError) as exc:
            await qwen4_vision.describe_reference_images(db, [insp_id])
    assert exc.value.status_code == 502
    assert "无法解析" in exc.value.message


async def test_describe_empty_content_maps_to_502(client, monkeypatch):
    insp_id = await _add_insp(_write_image())
    _mock_client(monkeypatch, _Resp(200, {"choices": [{"message": {"content": "   "}}]}))
    async with async_session() as db:
        with pytest.raises(qwen4_vision.Qwen4VisionError) as exc:
            await qwen4_vision.describe_reference_images(db, [insp_id])
    assert exc.value.status_code == 502
    assert "空描述" in exc.value.message


def test_vision_error_keeps_status_and_message():
    err = qwen4_vision.Qwen4VisionError("出错了", 418)
    assert str(err) == "出错了"
    assert err.message == "出错了"
    assert err.status_code == 418
    assert qwen4_vision.Qwen4VisionError("默认").status_code == 502
