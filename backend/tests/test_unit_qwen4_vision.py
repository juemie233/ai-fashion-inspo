"""Qwen4 图生图参考图识别服务单测（调用本地 llama.cpp OpenAI 兼容接口）。"""

import httpx
import pytest
from PIL import Image

from app.config import settings
from app.database import async_session
from app.models.inspiration import Inspiration
from app.routers import generate as gen_rt
from app.schemas.generation import PromptVisionRequest
from app.services import qwen4_vision


def _write_image(rel: str = "images/qwen4-ref.jpg") -> str:
    path = settings.storage_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), "red").save(path, format="JPEG")
    return rel


async def _add_insp(rel: str, **fields) -> str:
    import uuid

    insp_id = str(uuid.uuid4())
    payload = {
        "source_type": "manual_upload",
        "file_path": rel,
        "media_type": "image",
        "quality_status": "approved",
        "rating": 0,
    }
    payload.update(fields)
    async with async_session() as db:
        db.add(Inspiration(id=insp_id, **payload))
        await db.commit()
    return insp_id


class _Resp:
    def __init__(self, status_code: int = 200, payload: object = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self) -> object:
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class _Client:
    def __init__(self, response: _Resp | Exception, captured: dict) -> None:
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


def _mock_client(monkeypatch, response: _Resp | Exception) -> dict:
    captured: dict = {}
    monkeypatch.setattr(
        qwen4_vision.httpx,
        "AsyncClient",
        lambda **_kwargs: _Client(response, captured),
    )
    return captured


async def test_describe_reference_images_sends_image_and_returns_prompt(client, monkeypatch):
    rel = _write_image("images/qwen4-one.jpg")
    insp_id = await _add_insp(rel)
    captured = _mock_client(
        monkeypatch,
        _Resp(
            200,
            {
                "model": "qwen4",
                "choices": [
                    {"message": {"content": "白色衬衫配黑色百褶短裙，室内柔光。"}}
                ],
            },
        ),
    )

    async with async_session() as db:
        out = await qwen4_vision.describe_reference_images(db, [insp_id])

    assert out["prompt"] == "白色衬衫配黑色百褶短裙，室内柔光。"
    assert out["image_count"] == 1
    assert out["inspiration_ids"] == [insp_id]
    assert captured["url"].endswith("/v1/chat/completions")
    payload = captured["payload"]
    assert payload["model"] == "qwen4"
    content = payload["messages"][1]["content"]
    assert content[0]["type"] == "text"
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    # 两张图也存在顺序；这里只断言 body 里带图，避免引入对 prompt 文案的硬耦合
    assert "图生图" in content[0]["text"]


async def test_describe_reference_images_rejects_more_than_max(client, monkeypatch):
    rel = _write_image("images/qwen4-many.jpg")
    ids = [await _add_insp(rel) for _ in range(settings.image_gen_qwen4_max_images + 1)]
    captured = _mock_client(monkeypatch, _Resp(200, {}))

    async with async_session() as db:
        with pytest.raises(qwen4_vision.Qwen4VisionError) as exc:
            await qwen4_vision.describe_reference_images(db, ids)

    assert exc.value.status_code == 400
    assert "最多识别" in exc.value.message
    assert captured == {}


async def test_describe_reference_images_missing_service_returns_launch_hint(
    client, monkeypatch
):
    rel = _write_image("images/qwen4-down.jpg")
    insp_id = await _add_insp(rel)
    _mock_client(monkeypatch, httpx.ConnectError("refused"))

    async with async_session() as db:
        with pytest.raises(qwen4_vision.Qwen4VisionError) as exc:
            await qwen4_vision.describe_reference_images(db, [insp_id])

    assert exc.value.status_code == 503
    assert "run_qwen4_iq3xxs.bat" in exc.value.message


async def test_describe_reference_images_strips_think_and_fence(client, monkeypatch):
    rel = _write_image("images/qwen4-think.jpg")
    insp_id = await _add_insp(rel)
    _mock_client(
        monkeypatch,
        _Resp(
            200,
            {
                "choices": [
                    {
                        "message": {
                            "content": "<think>思考</think>\n```markdown\n黑色连裤袜穿搭\n```"
                        }
                    }
                ]
            },
        ),
    )

    async with async_session() as db:
        out = await qwen4_vision.describe_reference_images(db, [insp_id])

    assert out["prompt"] == "黑色连裤袜穿搭"


async def test_describe_reference_images_http_error_includes_detail(client, monkeypatch):
    rel = _write_image("images/qwen4-error.jpg")
    insp_id = await _add_insp(rel)
    _mock_client(
        monkeypatch,
        _Resp(500, {"error": {"message": "model not loaded"}}),
    )

    async with async_session() as db:
        with pytest.raises(qwen4_vision.Qwen4VisionError) as exc:
            await qwen4_vision.describe_reference_images(db, [insp_id])

    assert exc.value.status_code == 502
    assert "model not loaded" in exc.value.message


def test_resolve_image_path_rejects_traversal(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    with pytest.raises(qwen4_vision.Qwen4VisionError) as exc:
        qwen4_vision._resolve_image_path("../outside.jpg")
    assert exc.value.status_code == 400
    assert "非法" in exc.value.message


async def test_router_surfaces_service_error_as_http_detail(client, monkeypatch):
    """服务未启动等错误要变成带中文 detail 的 HTTP 503，而不是裸 500。"""
    from fastapi import HTTPException

    async def _boom(_db, _ids):
        raise qwen4_vision.Qwen4VisionError(qwen4_vision.QWEN4_START_HINT, 503)

    monkeypatch.setattr(qwen4_vision, "describe_reference_images", _boom)
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await gen_rt.preview_prompt_vision(
                PromptVisionRequest(inspiration_ids=["missing"]), db=db
            )
    assert exc.value.status_code == 503
    assert "run_qwen4_iq3xxs.bat" in exc.value.detail
