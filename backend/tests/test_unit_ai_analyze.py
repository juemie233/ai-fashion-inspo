"""AI 分析编排（单图 + 视频多帧）的测试。

这一层是「打标」的唯一入口，也是全项目最贵的一步（12.5 秒/条）。它有两个特别值得锁的点：

1. **重试阶梯**：`_call_ollama_vision` 会对「图片超出上下文窗口」「输出被 token 预算截断」
   「思考模型返回空内容」分别重试。重试错了不会报错，只会**白白多烧一轮 GPU**；
   重试漏了则整条素材直接失败，而这三种情况都可以通过加倍 num_ctx / 关掉 think 救回来。
2. **成败判定与日志**：无论成功失败都必须写一条分析日志（含 error 与处理耗时）——
   失败不写日志，用户就看不到「为什么没打上标」，也没法一键重试失败项。

Ollama 在测试里用假 HTTP 客户端替身（按调用次数返回预设响应）。
"""

import asyncio
import json

import httpx
from sqlalchemy import select
import pytest

from app.database import async_session
from app.models.inspiration import AIAnalysisLog, Inspiration
from app.models.tag import InspirationTag
from app.services.ai_service import analyze as az
from app.services.ai_tag_saver import save_tags


# ── 假 Ollama 客户端 ──


class _Resp:
    def __init__(self, payload=None, status: int = 200, error: str | None = None):
        self._payload = payload
        self.status_code = status
        self._error = error

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=httpx.Request("POST", "http://ollama/api/chat"),
                response=self,
            )
        return None

    def json(self):
        if self._error is not None:
            return {"error": self._error}
        return self._payload


class _FakeOllama:
    """按队列返回响应（每项是 _Resp 或异常）；记录每次请求的 payload。"""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests: list[dict] = []
        self.calls = 0

    async def post(self, url, json=None):
        self.calls += 1
        self.requests.append(json or {})
        item = self._responses.pop(0) if self._responses else _Resp({"message": {"content": "{}"}})
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture(autouse=True)
def _fake_http(monkeypatch):
    """默认返回一段合法 JSON 输出；用例可替换 holder['client']。"""
    holder = {"client": _FakeOllama([_Resp({"message": {"content": '{"items": [{"type": "针织开衫"}]}'}})])}

    class _Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return holder["client"]

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    monkeypatch.setattr(az, "get_model_config", lambda name: {
        "timeout": 5, "temperature": 0.1, "top_p": 0.9, "top_k": 40,
        "num_predict": 512, "num_ctx": 4096, "think": False,
    })
    monkeypatch.setattr(az, "get_model_prompt", lambda name: "分析这张穿搭图")

    async def _read(path):
        return "base64data", 0.5

    monkeypatch.setattr(az, "_read_image_base64", _read)
    return holder


async def _insp(insp_id: str, *, media_type: str = "image") -> str:
    async with async_session() as db:
        db.add(
            Inspiration(
                id=insp_id,
                source_type="douyin",
                file_path=f"images/x/{insp_id}.jpg",
                media_type=media_type,
                quality_status="approved",
            )
        )
        await db.commit()
    return insp_id


# ── 纯函数 ──


def test_prompt_version_is_short_hex_hash():
    v = az._prompt_version("同样的提示词")
    assert len(v) == 8 and all(c in "0123456789abcdef" for c in v)
    assert v == az._prompt_version("同样的提示词")  # 稳定，可用于版本追溯
    assert v != az._prompt_version("不同的提示词")
    assert az._prompt_version("") == ""


@pytest.mark.parametrize(
    "status,detail,size,expect",
    [
        (400, "image decode failed", 0.5, "不支持视觉功能"),
        (400, "too big", 8.0, "图片过大"),
        (400, "context length exceeded", 0.5, "超出模型上下文限制"),
        (400, "", 0.5, "请求参数错误"),
        (404, "", 0.5, "未安装"),
        (413, "", 9.0, "超过服务端限制"),
        (429, "", 0.5, "请求过于频繁"),
        (500, "boom", 0.5, "Ollama 服务内部错误"),
        (502, "", 0.5, "暂时不可用"),
        (503, "", 0.5, "暂时不可用"),
        (418, "teapot", 0.5, "HTTP 418"),
    ],
)
def test_http_error_message_maps_each_status(status, detail, size, expect):
    assert expect in az._http_error_message(status, detail, size, "m1")


# ── _call_ollama_vision：重试阶梯 ──


async def test_call_returns_content_on_success(_fake_http):
    _fake_http["client"] = _FakeOllama([_Resp({"message": {"content": "结果"}})])

    out = await az._call_ollama_vision("b64", "p", {"num_predict": 512, "num_ctx": 4096,
                                                    "temperature": 0.1, "top_p": 0.9,
                                                    "top_k": 40, "timeout": 5}, 0.5, "i1", "m1")

    assert out == "结果"
    body = _fake_http["client"].requests[0]
    assert body["model"] == "m1"
    assert body["messages"][0]["images"] == ["b64"]
    assert body["options"]["num_ctx"] == 4096


async def test_call_doubles_num_ctx_when_image_exceeds_context(_fake_http):
    """400 + context 关键词：先加倍 num_ctx 重试，第二次成功就算成功（不白失败）。"""
    _fake_http["client"] = _FakeOllama([
        _Resp(status=400, error="input is too long for context window"),
        _Resp({"message": {"content": "恢复成功"}}),
    ])

    out = await az._call_ollama_vision("b64", "p", {"num_predict": 512, "num_ctx": 4096,
                                                    "temperature": 0.1, "top_p": 0.9,
                                                    "top_k": 40, "timeout": 5}, 0.5, "i1", "m1")

    assert out == "恢复成功"
    client = _fake_http["client"]
    assert client.calls == 2
    assert client.requests[0]["options"]["num_ctx"] == 4096
    assert client.requests[1]["options"]["num_ctx"] == 8192  # 加倍


async def test_call_raises_context_error_when_still_too_small(_fake_http):
    _fake_http["client"] = _FakeOllama([
        _Resp(status=400, error="context window exceeded"),
        _Resp(status=400, error="context window exceeded"),
    ])

    with pytest.raises(RuntimeError) as exc:
        await az._call_ollama_vision("b64", "p", {"num_predict": 512, "num_ctx": 4096,
                                                  "temperature": 0.1, "top_p": 0.9,
                                                  "top_k": 40, "timeout": 5}, 0.5, "i1", "m1")

    assert "上下文窗口" in str(exc.value)


async def test_call_retries_when_output_truncated(_fake_http):
    """done_reason=length：残缺输出要丢弃并用更大窗口重试（不能把半截 JSON 当结果）。"""
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": '{"items": ['}, "done_reason": "length"}),
        _Resp({"message": {"content": '{"items": [{"type": "针织开衫"}]}'}, "done_reason": "stop"}),
    ])

    out = await az._call_ollama_vision("b64", "p", {"num_predict": 512, "num_ctx": 4096,
                                                    "temperature": 0.1, "top_p": 0.9,
                                                    "top_k": 40, "timeout": 5}, 0.5, "i1", "m1")

    assert out == '{"items": [{"type": "针织开衫"}]}'
    assert _fake_http["client"].calls == 2
    assert _fake_http["client"].requests[1]["options"]["num_predict"] == 1024


async def test_call_raises_truncated_error_when_always_incomplete(_fake_http):
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": "{"}, "done_reason": "length"}),
        _Resp({"message": {"content": "{"}, "done_reason": "length"}),
    ])

    with pytest.raises(RuntimeError) as exc:
        await az._call_ollama_vision("b64", "p", {"num_predict": 512, "num_ctx": 4096,
                                                  "temperature": 0.1, "top_p": 0.9,
                                                  "top_k": 40, "timeout": 5}, 0.5, "i1", "m1")

    assert "截断" in str(exc.value)


async def test_call_falls_back_to_non_think_when_thinking_returns_empty(_fake_http, monkeypatch):
    """思考模型思维链耗尽预算会返回空内容：要自动关掉 think 再试一次。"""
    monkeypatch.setattr(az, "get_model_config", lambda name: {
        "timeout": 5, "temperature": 0.1, "top_p": 0.9, "top_k": 40,
        "num_predict": 512, "num_ctx": 4096, "think": True,
    })
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": ""}}),
        _Resp({"message": {"content": "非思考结果"}}),
    ])

    out = await az._call_ollama_vision("b64", "p", {"num_predict": 512, "num_ctx": 4096,
                                                    "temperature": 0.1, "top_p": 0.9,
                                                    "top_k": 40, "timeout": 5,
                                                    "think": True}, 0.5, "i1", "m1")

    assert out == "非思考结果"
    client = _fake_http["client"]
    assert client.requests[0]["think"] is True
    assert client.requests[1]["think"] is False
    assert client.requests[0]["options"]["num_predict"] >= 8192  # 思考模式放大预算


@pytest.mark.parametrize(
    "exc,expect",
    [
        (httpx.ConnectError("refused"), "无法连接 Ollama"),
        (httpx.TimeoutException("slow"), "超时"),
    ],
)
async def test_call_maps_network_failures(_fake_http, exc, expect):
    _fake_http["client"] = _FakeOllama([exc])

    with pytest.raises(RuntimeError) as error:
        await az._call_ollama_vision("b64", "p", {"num_predict": 512, "num_ctx": 4096,
                                                  "temperature": 0.1, "top_p": 0.9,
                                                  "top_k": 40, "timeout": 5}, 0.5, "i1", "m1")

    assert expect in str(error.value)


async def test_call_rejects_malformed_response(_fake_http):
    _fake_http["client"] = _FakeOllama([_Resp({"unexpected": True})])

    with pytest.raises(RuntimeError) as exc:
        await az._call_ollama_vision("b64", "p", {"num_predict": 512, "num_ctx": 4096,
                                                  "temperature": 0.1, "top_p": 0.9,
                                                  "top_k": 40, "timeout": 5}, 0.5, "i1", "m1")

    assert "格式异常" in str(exc.value)


async def test_call_raises_when_ollama_returns_empty(_fake_http):
    # 空内容不是截断也不是上下文超限 → 会按「加倍 num_ctx」再试一轮，共两次请求
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": ""}}),
        _Resp({"message": {"content": ""}}),
    ])

    with pytest.raises(RuntimeError) as exc:
        await az._call_ollama_vision("b64", "p", {"num_predict": 512, "num_ctx": 4096,
                                                  "temperature": 0.1, "top_p": 0.9,
                                                  "top_k": 40, "timeout": 5}, 0.5, "i1", "m1")

    assert "空内容" in str(exc.value)


# ── analyze_image ──


async def _logs(insp_id: str) -> list[AIAnalysisLog]:
    async with async_session() as db:
        rows = (
            await db.execute(
                __import__("sqlalchemy").select(AIAnalysisLog).where(
                    AIAnalysisLog.inspiration_id == insp_id
                )
            )
        ).scalars().all()
    return list(rows)


async def test_analyze_image_success_writes_log_and_tags(_fake_http):
    await _insp("ai1")
    _fake_http["client"] = _FakeOllama([
        _Resp(
            {
                "message": {
                    "content": json.dumps(
                        {
                            "style": ["极简"],
                            "items": [{"type": "针织开衫", "color": "米色"}],
                            "dominant_colors": ["#ffffff // 主色（明显）", "（忽略）"],
                        },
                        ensure_ascii=False,
                    )
                }
            }
        )
    ])

    async with async_session() as db:
        ok = await az.analyze_image(db, "ai1", "images/x/ai1.jpg")

    assert ok is True
    logs = await _logs("ai1")
    assert len(logs) == 1
    assert logs[0].error is None
    assert logs[0].prompt_version  # 记录 prompt 版本，便于回溯
    async with async_session() as db:
        insp = await db.get(Inspiration, "ai1")
    # 主色调清洗：去掉 // 注释与括号描述，空值丢弃
    assert json.loads(insp.dominant_colors) == ["#FFFFFF"]


async def test_analyze_image_apply_tags_false_keeps_material_tags(_fake_http):
    """多模型组合分析：只写日志与快照，不改素材正式标签。"""
    await _insp("ai2")
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": json.dumps({"items": [{"type": "阔腿裤"}]}, ensure_ascii=False)}})
    ])

    async with async_session() as db:
        ok = await az.analyze_image(db, "ai2", "images/x/ai2.jpg", apply_tags=False)

    assert ok is True
    logs = await _logs("ai2")
    assert logs[-1].apply_tags is False  # 日志记录 apply_tags=False，才不会被算「已分析」
    async with async_session() as db:
        from app.models.tag import InspirationTag

        links = (
            await db.execute(
                __import__("sqlalchemy").select(InspirationTag).where(
                    InspirationTag.inspiration_id == "ai2"
                )
            )
        ).scalars().all()
    assert links == []  # 素材标签保持不变


async def test_analyze_image_failure_records_error_log(_fake_http):
    """失败必须留日志（用户要能看到原因并一键重试）。"""
    await _insp("ai3")
    _fake_http["client"] = _FakeOllama([httpx.ConnectError("refused")])

    async with async_session() as db:
        ok = await az.analyze_image(db, "ai3", "images/x/ai3.jpg")

    assert ok is False
    logs = await _logs("ai3")
    assert len(logs) == 1
    assert "无法连接" in (logs[0].error or "")


async def test_analyze_image_unparsable_output_records_error(_fake_http):
    await _insp("ai4")
    _fake_http["client"] = _FakeOllama([_Resp({"message": {"content": "这不是 JSON"}})])

    async with async_session() as db:
        ok = await az.analyze_image(db, "ai4", "images/x/ai4.jpg")

    assert ok is False
    logs = await _logs("ai4")
    assert "无法解析" in (logs[0].error or "") or "截断" in (logs[0].error or "")


async def test_analyze_image_vector_rebuild_failure_is_swallowed(_fake_http, monkeypatch):
    """向量重建失败不能影响分析结果（分析已成功落库）。"""
    await _insp("ai5")
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": json.dumps({"items": [{"type": "针织开衫"}]}, ensure_ascii=False)}})
    ])

    import app.services.vector_service as vector_service

    async def _boom(db, insp_id):
        raise RuntimeError("lance 挂了")

    monkeypatch.setattr(vector_service, "rebuild_inspiration_vectors", _boom)

    async with async_session() as db:
        ok = await az.analyze_image(db, "ai5", "images/x/ai5.jpg")

    assert ok is True


# ── analyze_video：多帧融合 ──


async def test_zero_valid_tags_reanalysis_keeps_old_ai_tags(_fake_http):
    """本次标签全被过滤掉时，不能把上一次 AI 标签清空。"""
    await _insp("ai-zero")
    async with async_session() as db:
        await save_tags(db, "ai-zero", {"style": ["极简"]})
        await db.commit()

    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": json.dumps({"items": [{"type": "丝袜"}]}, ensure_ascii=False)}})
    ])
    async with async_session() as db:
        outcome = await az.analyze_image_detail(db, "ai-zero", "images/x/ai-zero.jpg")

    assert outcome.success is False
    assert outcome.empty_payload is False
    async with async_session() as db:
        rows = (
            await db.execute(
                __import__("sqlalchemy").select(InspirationTag).where(
                    InspirationTag.inspiration_id == "ai-zero"
                )
            )
        ).scalars().all()
    assert len(rows) == 1


async def test_valid_empty_payload_reanalysis_clears_old_ai_tags(_fake_http):
    """图片合法空结果（无穿搭内容）应清掉旧 AI 标签，与视频路径一致。"""
    await _insp("ai-empty-ok")
    async with async_session() as db:
        await save_tags(db, "ai-empty-ok", {"style": ["极简"]})
        await db.commit()

    _fake_http["client"] = _FakeOllama([
        _Resp(
            {
                "message": {
                    "content": json.dumps(
                        {"style": [], "items": [], "fit": []}, ensure_ascii=False
                    )
                }
            }
        )
    ])
    async with async_session() as db:
        outcome = await az.analyze_image_detail(
            db, "ai-empty-ok", "images/x/ai-empty-ok.jpg"
        )

    assert outcome.success is True
    assert outcome.empty_payload is True
    async with async_session() as db:
        rows = (
            await db.execute(
                select(InspirationTag).where(
                    InspirationTag.inspiration_id == "ai-empty-ok"
                )
            )
        ).scalars().all()
    assert rows == []


async def test_empty_dict_is_not_empty_payload(_fake_http):
    """{} 是解析失败，不是“无穿搭内容”；不能触发图片物理删除。"""
    await _insp("ai-empty")
    _fake_http["client"] = _FakeOllama([_Resp({"message": {"content": "{}"}})])
    async with async_session() as db:
        outcome = await az.analyze_image_detail(db, "ai-empty", "images/x/ai-empty.jpg")
    assert outcome.success is False
    assert outcome.empty_payload is False


async def test_apply_tags_false_never_reports_empty_payload(_fake_http):
    await _insp("ai-noapply-empty")
    _fake_http["client"] = _FakeOllama([_Resp({"message": {"content": "{}"}})])
    async with async_session() as db:
        outcome = await az.analyze_image_detail(
            db, "ai-noapply-empty", "images/x/ai-noapply-empty.jpg", apply_tags=False
        )
    assert outcome.success is False
    assert outcome.empty_payload is False


async def test_video_apply_tags_false_writes_snapshot(_fake_http):
    """组合分析视频：不写素材关联，但新标签必须能在快照里解析到。"""
    await _insp("v10", media_type="video")
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": json.dumps({"items": [{"type": "阔腿裤"}]}, ensure_ascii=False)}})
    ])
    async with async_session() as db:
        outcome = await az.analyze_video_detail(db, "v10", ["kf/1.jpg"], apply_tags=False)
    assert outcome.success is True
    async with async_session() as db:
        logs = (
            await db.execute(
                __import__("sqlalchemy").select(AIAnalysisLog).where(
                    AIAnalysisLog.inspiration_id == "v10"
                )
            )
        ).scalars().all()
        snapshot = (
            await db.execute(
                __import__("sqlalchemy").select(__import__("app.models.inspiration", fromlist=["AIAnalysisTag"]).AIAnalysisTag).where(
                    __import__("app.models.inspiration", fromlist=["AIAnalysisTag"]).AIAnalysisTag.log_id == logs[0].id
                )
            )
        ).scalars().all()
    assert snapshot


async def test_analyze_video_without_frames_returns_false():
    async with async_session() as db:
        assert await az.analyze_video(db, "v0", []) is False


async def test_analyze_video_detail_without_frames_returns_outcome(client):
    await _insp("v0d", media_type="video")
    async with async_session() as db:
        outcome = await az.analyze_video_detail(db, "v0d", [])
    assert outcome.success is False
    assert outcome.empty_payload is False
    assert "无可用关键帧" in (outcome.error or "")
    logs = await _logs("v0d")
    assert logs and "无可用关键帧" in (logs[-1].error or "")


def test_merge_video_frame_tags_support_weight_and_category_vote():
    frame_tags = [
        (
            1,
            [
                ("极简", "style", 0.8),
                ("宽松", "fit", 0.8),
                ("针织开衫", "item_type", 0.8),
            ],
        ),
        (2, [("极简", "style", 0.8), ("宽松", "style", 0.8)]),
        (3, [("极简", "style", 0.8), ("宽松", "style", 0.8)]),
    ]
    fused, details = az._merge_video_frame_tags(frame_tags, ok_frames=3)

    assert fused["极简"] == ("style", 0.8)
    assert fused["宽松"][0] == "style"
    assert fused["宽松"][1] == 0.8
    expected_single = round(0.8 * (0.6 + 0.4 * (1 / 3)), 4)
    assert fused["针织开衫"] == ("item_type", expected_single)
    by_name = {item["name"]: item for item in details}
    assert by_name["针织开衫"]["frames"] == [1]
    assert by_name["针织开衫"]["support"] == 1
    assert by_name["针织开衫"]["support_ratio"] == 0.3333
    assert by_name["宽松"]["frames"] == [1, 2, 3]
    assert "category_votes" in by_name["宽松"]
    assert by_name["宽松"]["category_votes"]["style"] == 1.6


def test_merge_video_frame_tags_min_support_and_single_frame_fallback():
    frame_tags = [
        (
            1,
            [
                ("极简", "style", 0.8),
                ("针织开衫", "item_type", 0.8),
            ],
        ),
        (2, [("极简", "style", 0.8)]),
        (3, []),
    ]
    fused, details = az._merge_video_frame_tags(
        frame_tags, ok_frames=3, min_frame_support=2
    )

    assert list(fused) == ["极简"]
    assert fused["极简"][1] == round(0.8 * (0.6 + 0.4 * (2 / 3)), 4)
    assert [item["name"] for item in details] == ["极简"]

    single, _details = az._merge_video_frame_tags(
        [(1, [("极简", "style", 0.8)])], ok_frames=1, min_frame_support=2
    )
    assert single == {"极简": ("style", 0.8)}


async def test_video_prompt_suffix_and_version_summary(_fake_http, monkeypatch):
    suffix = "【视频后缀】只分析本帧"
    monkeypatch.setattr(az.settings, "video_analysis_prompt_suffix", suffix)
    await _insp("v-prompt", media_type="video")
    _fake_http["client"] = _FakeOllama(
        [
            _Resp({"message": {"content": json.dumps({"style": ["极简"]}, ensure_ascii=False)}}),
            _Resp({"message": {"content": json.dumps({"style": ["极简"]}, ensure_ascii=False)}}),
        ]
    )

    async with async_session() as db:
        outcome = await az.analyze_video_detail(
            db, "v-prompt", ["kf/1.jpg", "kf/2.jpg"]
        )

    assert outcome.success is True
    vision_requests = [
        req for req in _fake_http["client"].requests if "messages" in req
    ]
    assert len(vision_requests) == 2
    assert all(
        req["messages"][0]["content"] == f"分析这张穿搭图\n\n{suffix}"
        for req in vision_requests
    )
    log = (await _logs("v-prompt"))[0]
    # prompt_version 仍按基础 Prompt 记录，保持组合分析/重试的版本匹配口径
    assert log.prompt_version == az._prompt_version("分析这张穿搭图")
    async with async_session() as db:
        raw = (
            await db.execute(
                select(AIAnalysisLog.raw_response).where(
                    AIAnalysisLog.inspiration_id == "v-prompt"
                )
            )
        ).scalar_one()
    summary = json.loads(raw.split("[融合摘要] ", 1)[1])
    assert summary["prompt_suffix_version"] == az._prompt_version(suffix)
    assert summary["ok_frames"] == 2
    assert summary["tags"][0]["frames"] == [1, 2]


async def test_image_prompt_ignores_video_suffix(_fake_http, monkeypatch):
    monkeypatch.setattr(az.settings, "video_analysis_prompt_suffix", "【视频后缀】")
    await _insp("img-suffix")
    _fake_http["client"] = _FakeOllama(
        [
            _Resp({"message": {"content": json.dumps({"style": ["极简"]}, ensure_ascii=False)}}),
        ]
    )

    async with async_session() as db:
        outcome = await az.analyze_image_detail(
            db, "img-suffix", "images/x/img-suffix.jpg"
        )

    assert outcome.success is True
    content = _fake_http["client"].requests[0]["messages"][0]["content"]
    assert content == "分析这张穿搭图"


async def test_analyze_video_support_weighted_confidences_and_min_support(
    _fake_http, monkeypatch
):
    from app.models.tag import Tag

    responses = [
        _Resp({
            "message": {
                "content": json.dumps(
                    {"style": ["极简"], "items": [{"type": "针织开衫"}]},
                    ensure_ascii=False,
                )
            }
        }),
        _Resp({"message": {"content": json.dumps({"style": ["极简"]}, ensure_ascii=False)}}),
        _Resp({"message": {"content": json.dumps({"style": ["极简"]}, ensure_ascii=False)}}),
    ]

    await _insp("v-merge", media_type="video")
    monkeypatch.setattr(az.settings, "video_tag_min_frame_support", 1)
    _fake_http["client"] = _FakeOllama(responses)
    async with async_session() as db:
        outcome = await az.analyze_video_detail(
            db, "v-merge", ["kf/1.jpg", "kf/2.jpg", "kf/3.jpg"]
        )
    assert outcome.success is True
    async with async_session() as db:
        rows = (
            await db.execute(
                select(Tag.name, Tag.category, InspirationTag.confidence)
                .join(Tag, Tag.id == InspirationTag.tag_id)
                .where(InspirationTag.inspiration_id == "v-merge")
            )
        ).all()
    conf = {name: (category, confidence) for name, category, confidence in rows}
    assert conf["极简"] == ("style", 0.8)
    expected_single = round(0.8 * (0.6 + 0.4 * (1 / 3)), 4)
    assert conf["针织开衫"] == ("item_type", expected_single)

    async with async_session() as db:
        raw = (
            await db.execute(
                select(AIAnalysisLog.raw_response).where(
                    AIAnalysisLog.inspiration_id == "v-merge"
                )
            )
        ).scalar_one()
    summary = json.loads(raw.split("[融合摘要] ", 1)[1])
    details = {item["name"]: item for item in summary["tags"]}
    assert details["针织开衫"]["frames"] == [1]
    assert details["针织开衫"]["support"] == 1
    assert details["极简"]["frames"] == [1, 2, 3]

    # 最小命中帧数设为 2：只命中第 1 帧的标签被过滤
    await _insp("v-min2", media_type="video")
    monkeypatch.setattr(az.settings, "video_tag_min_frame_support", 2)
    _fake_http["client"] = _FakeOllama(responses)
    async with async_session() as db:
        outcome2 = await az.analyze_video_detail(
            db, "v-min2", ["kf/1.jpg", "kf/2.jpg", "kf/3.jpg"]
        )
    assert outcome2.success is True
    async with async_session() as db:
        rows2 = (
            await db.execute(
                select(Tag.name)
                .join(InspirationTag, InspirationTag.tag_id == Tag.id)
                .where(InspirationTag.inspiration_id == "v-min2")
            )
        ).scalars().all()
    assert rows2 == ["极简"]


async def test_analyze_video_keeps_one_log_and_dominant_color(_fake_http):
    """融合后只写一条日志、raw_response 末尾带融合摘要；主色调取首个有值的帧。"""
    await _insp("v1", media_type="video")
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": json.dumps({"style": ["极简"]}, ensure_ascii=False)}}),
        _Resp({"message": {"content": json.dumps({"items": [{"type": "针织开衫"}], "dominant_colors": ["#000000"]}, ensure_ascii=False)}}),
    ])

    async with async_session() as db:
        ok = await az.analyze_video(db, "v1", ["kf/1.jpg", "kf/2.jpg"])

    assert ok is True
    logs = await _logs("v1")
    assert len(logs) == 1  # 整段视频只有一条日志
    async with async_session() as db:
        raw = (
            await db.execute(
                select(AIAnalysisLog.raw_response).where(
                    AIAnalysisLog.inspiration_id == "v1"
                )
            )
        ).scalar_one()
    assert raw and "[帧 1]" in raw
    assert "[融合摘要]" in raw
    async with async_session() as db:
        insp = await db.get(Inspiration, "v1")
    assert json.loads(insp.dominant_colors) == ["#000000"]


async def test_analyze_video_tolerates_partial_frame_failures(_fake_http):
    """一帧失败不影响其余帧（视频分析按帧独立，失败只记该帧）。"""
    await _insp("v2", media_type="video")
    _fake_http["client"] = _FakeOllama([
        httpx.ConnectError("boom"),
        _Resp({"message": {"content": json.dumps({"items": [{"type": "阔腿裤"}]}, ensure_ascii=False)}}),
    ])

    async with async_session() as db:
        ok = await az.analyze_video(db, "v2", ["kf/1.jpg", "kf/2.jpg"])

    assert ok is True


async def test_analyze_video_all_frames_fail_returns_false(_fake_http):
    await _insp("v3", media_type="video")
    _fake_http["client"] = _FakeOllama([httpx.ConnectError("boom"), httpx.ConnectError("boom")])

    async with async_session() as db:
        ok = await az.analyze_video(db, "v3", ["kf/1.jpg", "kf/2.jpg"])

    assert ok is False
    logs = await _logs("v3")
    assert "全部关键帧分析失败" in (logs[0].error or "")


async def test_analyze_video_zero_tags_is_success_no_content(_fake_http):
    """帧都解析成功但零标签 = 模型判定「没有穿搭内容」：算成功，不再算失败。

    回归（2026-10）：原先按失败计 → 这类素材永远挂在「未分析」里（实测 144 个未分析
    里 10 个是这种：蛋糕照/风景照）。
    """
    await _insp("v4", media_type="video")
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": json.dumps({"items": []}, ensure_ascii=False)}}),
    ])

    async with async_session() as db:
        outcome = await az.analyze_video_detail(db, "v4", ["kf/1.jpg"])

    assert outcome.success is True
    assert outcome.empty_payload is True
    logs = await _logs("v4")
    assert logs[0].error is None  # 成功日志：素材从此离开「未分析」


# ── P1-2 / P2 回归：取消、日志失败、apply_tags、视频二次验证 ──


async def test_analyze_image_cancel_does_not_write_success_log(_fake_http, monkeypatch):
    """取消不能落 error=None 的假成功日志（否则素材被误判已分析、任务重试空跑）。"""
    await _insp("ai-cancel")

    async def _cancelled(*args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(az, "_call_ollama_vision", _cancelled)

    async with async_session() as db:
        with pytest.raises(asyncio.CancelledError):
            await az.analyze_image_detail(db, "ai-cancel", "images/x/ai-cancel.jpg")

    assert await _logs("ai-cancel") == []


async def test_analyze_video_cancel_does_not_write_success_log(_fake_http, monkeypatch):
    """视频多帧路径取消同样不写日志（不落假成功库）。"""
    await _insp("v-cancel", media_type="video")

    async def _cancelled(*args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(az, "_call_ollama_vision", _cancelled)

    async with async_session() as db:
        with pytest.raises(asyncio.CancelledError):
            await az.analyze_video_detail(db, "v-cancel", ["kf/1.jpg", "kf/2.jpg"])

    assert await _logs("v-cancel") == []


async def test_log_write_failure_marks_outcome_failed(_fake_http, monkeypatch):
    """日志写入失败时即使标签已提交也必须返回失败（任务可重试，不产生假成功）。"""
    await _insp("ai-logfail")
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": json.dumps({"items": [{"type": "针织开衫"}]}, ensure_ascii=False)}})
    ])

    async def _log_fail(*args, **kwargs):
        return False

    monkeypatch.setattr(az, "_write_analysis_log", _log_fail)

    async with async_session() as db:
        outcome = await az.analyze_image_detail(db, "ai-logfail", "images/x/ai-logfail.jpg")

    assert outcome.success is False
    assert outcome.empty_payload is False
    assert "日志写入失败" in (outcome.error or "")


async def test_analyze_image_cancel_after_tags_commit_skips_log(_fake_http, monkeypatch):
    """取消发生在标签提交之后（如向量重建阶段）也不得再写成功日志。"""
    await _insp("ai-cancel2")
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": json.dumps({"items": [{"type": "针织开衫"}]}, ensure_ascii=False)}})
    ])

    import app.services.vector_service as vector_service

    async def _cancelled_rebuild(db, insp_id):
        raise asyncio.CancelledError()

    monkeypatch.setattr(vector_service, "rebuild_inspiration_vectors", _cancelled_rebuild)

    async with async_session() as db:
        with pytest.raises(asyncio.CancelledError):
            await az.analyze_image_detail(db, "ai-cancel2", "images/x/ai-cancel2.jpg")

    assert await _logs("ai-cancel2") == []


async def test_write_analysis_log_normalizes_empty_error(_fake_http):
    """_write_analysis_log 不得写入 error=""，也不得在无 raw_response 时写成功日志。"""
    await _insp("ai-norm")
    async with async_session() as db:
        ok = await az._write_analysis_log(
            db, "ai-norm", "p", '{"items": []}', "   ", 10, [], model_name="m"
        )
        assert ok is True
        ok2 = await az._write_analysis_log(
            db, "ai-norm", "p", None, None, 10, [], model_name="m"
        )
        assert ok2 is True

    logs = await _logs("ai-norm")
    assert len(logs) == 2
    assert all(log.error and log.error.strip() for log in logs)
    assert all(log.error != "" for log in logs)


async def test_video_apply_tags_false_does_not_change_dominant_colors(_fake_http):
    """视频组合分析 apply_tags=False：不得改素材主色调（只写日志与快照）。"""
    await _insp("v-nocolor", media_type="video")
    _fake_http["client"] = _FakeOllama([
        _Resp({
            "message": {
                "content": json.dumps(
                    {"items": [{"type": "阔腿裤"}], "dominant_colors": ["#000000"]},
                    ensure_ascii=False,
                )
            }
        })
    ])
    async with async_session() as db:
        outcome = await az.analyze_video_detail(
            db, "v-nocolor", ["kf/1.jpg"], apply_tags=False
        )
    assert outcome.success is True
    async with async_session() as db:
        insp = await db.get(Inspiration, "v-nocolor")
    assert insp.dominant_colors is None  # 主色调未被改写
    logs = await _logs("v-nocolor")
    assert logs[-1].apply_tags is False


async def test_video_frames_run_same_second_verification(_fake_http, monkeypatch):
    """视频高风险二次验证按风险组选代表帧调用一次，并将同一判定应用到组内所有帧。"""
    await _insp("v-verify", media_type="video")
    risky = {
        "items": [{"type": "黑色过膝袜"}],
        "attributes": ["全身"],
        "leg_posture": ["并拢"],
    }
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": json.dumps(risky, ensure_ascii=False)}}),
        _Resp({"message": {"content": json.dumps(risky, ensure_ascii=False)}}),
    ])

    from app.services.ai_service import leg_posture_verify, sock_verify

    calls: list[tuple[str, str]] = []

    async def _fake_sock_verdict(file_path, model_cfg, model_name, inspiration_id):
        calls.append(("sock", file_path))
        return "连裤袜"

    async def _fake_leg_verdict(file_path, model_cfg, model_name, inspiration_id):
        calls.append(("leg", file_path))
        return {"legs_visible": "full", "leg_relation": "together", "confidence": 0.9}

    monkeypatch.setattr(sock_verify, "request_sock_verdict", _fake_sock_verdict)
    monkeypatch.setattr(
        leg_posture_verify, "request_leg_posture_verdict", _fake_leg_verdict
    )

    async with async_session() as db:
        outcome = await az.analyze_video_detail(
            db, "v-verify", ["kf/1.jpg", "kf/2.jpg"]
        )

    assert outcome.success is True
    # 两帧风险签名完全相同：袜类/腿部姿态各只调用一次，且选择首个帧作为代表帧
    assert calls == [("sock", "kf/1.jpg"), ("leg", "kf/1.jpg")]
    from app.models.inspiration import AIAnalysisTag
    from app.models.tag import Tag

    log_id = (await _logs("v-verify"))[0].id
    async with async_session() as db:
        tags_rows = (
            await db.execute(
                select(Tag.name)
                .join(AIAnalysisTag, AIAnalysisTag.tag_id == Tag.id)
                .where(AIAnalysisTag.log_id == log_id)
            )
        ).scalars().all()
    # 判定“连裤袜”已应用到两帧，融合后为带颜色完整名「黑色连裤袜」而不是过膝袜
    assert "黑色连裤袜" in tags_rows
    assert "连裤袜" not in tags_rows
    assert "过膝袜" not in tags_rows
    assert "双腿并拢" in tags_rows  # 腿部验证保留高置信度并拢
    async with async_session() as db:
        raw = (
            await db.execute(
                select(AIAnalysisLog.raw_response).where(
                    AIAnalysisLog.inspiration_id == "v-verify"
                )
            )
        ).scalar_one() or ""
    assert "黑色过膝袜" in raw  # 日志保留模型原始输出，不被二次验证改写


async def test_video_verification_distinct_sock_signatures_use_separate_representatives(
    monkeypatch,
):
    """不同高风险袜类签名（不同颜色/款式）各自选代表帧验证，组内共享判定。"""
    from app.services.ai_service import sock_verify

    frames = [
        (1, "kf/1.jpg", {"items": [{"type": "黑色过膝袜"}]}),
        (2, "kf/2.jpg", {"items": [{"type": "黑色过膝袜"}]}),
        (3, "kf/3.jpg", {"items": [{"type": "白色大腿袜"}]}),
    ]
    calls: list[str] = []

    async def _fake_verdict(file_path, model_cfg, model_name, inspiration_id):
        calls.append(file_path)
        return "连裤袜"

    monkeypatch.setattr(sock_verify, "request_sock_verdict", _fake_verdict)
    verified = await az._verify_video_frame_tags(frames, {}, "m", "insp")
    types = [[it["type"] for it in data["items"]] for _idx, _path, data in verified]

    assert calls == ["kf/1.jpg", "kf/3.jpg"]
    assert types == [["黑色连裤袜"], ["黑色连裤袜"], ["白色连裤袜"]]


async def test_video_verification_exception_keeps_first_round_result(_fake_http, monkeypatch):
    """二次验证异常只记录并沿用第一轮结果，不打断整段视频分析。"""
    await _insp("v-verify-err", media_type="video")
    _fake_http["client"] = _FakeOllama([
        _Resp({
            "message": {
                "content": json.dumps(
                    {
                        "items": [{"type": "黑色过膝袜"}],
                        "attributes": ["全身"],
                        "leg_posture": ["并拢"],
                    },
                    ensure_ascii=False,
                )
            }
        })
    ])

    from app.services.ai_service import leg_posture_verify, sock_verify

    async def _boom(*args, **kwargs):
        raise RuntimeError("验证器故障")

    monkeypatch.setattr(sock_verify, "request_sock_verdict", _boom)
    monkeypatch.setattr(leg_posture_verify, "request_leg_posture_verdict", _boom)

    async with async_session() as db:
        outcome = await az.analyze_video_detail(
            db, "v-verify-err", ["kf/1.jpg"]
        )
    assert outcome.success is True
    logs = await _logs("v-verify-err")
    assert logs and logs[0].error is None
    from app.models.inspiration import AIAnalysisTag
    from app.models.tag import Tag

    async with async_session() as db:
        tags_rows = (
            await db.execute(
                select(Tag.name)
                .join(AIAnalysisTag, AIAnalysisTag.tag_id == Tag.id)
                .where(AIAnalysisTag.log_id == logs[0].id)
            )
        ).scalars().all()
    # 验证器异常时保留第一轮结果（保留带颜色过膝袜、不删除双腿并拢）
    assert "黑色过膝袜" in tags_rows
    assert "双腿并拢" in tags_rows


def test_aggregate_video_dominant_colors_weights_ranks_and_frames():
    result = az._aggregate_video_dominant_colors([
        ["#000000"],
        ["#FFFFFF", "#000000"],
        ["#FFFFFF"],
        ["#FF0000", "#FFFFFF", "#000000"],
    ])
    # 白: 1.0+1.0+0.6=2.6；黑: 1.0+0.6+0.3=1.9；红: 1.0
    assert result == ["#FFFFFF", "#000000", "#FF0000"]
    assert az._aggregate_video_dominant_colors([["#aabbcc", "#AABBCC", "bad"]]) == [
        "#AABBCC"
    ]
    assert az._aggregate_video_dominant_colors([]) == []


async def test_analyze_video_aggregates_dominant_colors_across_frames(_fake_http):
    await _insp("v-color-agg", media_type="video")
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": json.dumps({"style": ["极简"], "dominant_colors": ["#000000"]}, ensure_ascii=False)}}),
        _Resp({"message": {"content": json.dumps({"style": ["极简"], "dominant_colors": ["#FFFFFF", "#000000"]}, ensure_ascii=False)}}),
        _Resp({"message": {"content": json.dumps({"style": ["极简"], "dominant_colors": ["#FFFFFF"]}, ensure_ascii=False)}}),
    ])

    async with async_session() as db:
        outcome = await az.analyze_video_detail(
            db, "v-color-agg", ["kf/1.jpg", "kf/2.jpg", "kf/3.jpg"]
        )

    assert outcome.success is True
    async with async_session() as db:
        insp = await db.get(Inspiration, "v-color-agg")
    assert json.loads(insp.dominant_colors) == ["#FFFFFF", "#000000"]
    async with async_session() as db:
        raw = (
            await db.execute(
                select(AIAnalysisLog.raw_response).where(
                    AIAnalysisLog.inspiration_id == "v-color-agg"
                )
            )
        ).scalar_one()
    summary = json.loads(raw.split("[融合摘要] ", 1)[1])
    assert summary["dominant_colors"] == ["#FFFFFF", "#000000"]


async def test_video_leg_verification_failure_drops_together_for_all_group_frames(
    monkeypatch,
):
    """代表帧验证失败（None）时按保守口径统一丢弃组内所有高风险并拢标签。"""
    from app.services.ai_service import leg_posture_verify

    frames = [
        (1, "kf/1.jpg", {"attributes": ["全身"], "leg_posture": ["并拢"]}),
        (2, "kf/2.jpg", {"attributes": ["全身"], "leg_posture": ["并拢"]}),
    ]
    calls: list[str] = []

    async def _none_verdict(file_path, model_cfg, model_name, inspiration_id):
        calls.append(file_path)
        return None

    monkeypatch.setattr(
        leg_posture_verify, "request_leg_posture_verdict", _none_verdict
    )
    verified = await az._verify_video_frame_tags(frames, {}, "m", "insp")

    assert calls == ["kf/1.jpg"]
    assert [data["leg_posture"] for _idx, _path, data in verified] == [[], []]


async def test_video_leg_verification_groups_by_pose_signature(monkeypatch):
    """不同预测姿态（二郎腿 vs 单膝交错侧蹲）分组选代表帧，不能共享错误判定。"""
    from app.services.ai_service import leg_posture_verify

    frames = [
        (1, "kf/1.jpg", {"attributes": ["全身", "坐姿"], "leg_posture": ["二郎腿"]}),
        (2, "kf/2.jpg", {"attributes": ["全身", "蹲姿"], "leg_posture": ["单膝交错侧蹲"]}),
        (3, "kf/3.jpg", {"attributes": ["全身", "坐姿"], "leg_posture": ["二郎腿"]}),
    ]
    calls: list[str] = []

    async def _none_verdict(file_path, model_cfg, model_name, inspiration_id):
        calls.append(file_path)
        return None

    monkeypatch.setattr(
        leg_posture_verify, "request_leg_posture_verdict", _none_verdict
    )
    verified = await az._verify_video_frame_tags(frames, {}, "m", "insp")

    # 两组姿态签名各调用一次代表帧（frame1 二郎腿组、frame2 单膝组）
    assert calls == ["kf/1.jpg", "kf/2.jpg"]
    assert [data["leg_posture"] for _idx, _path, data in verified] == [[], [], []]


async def test_analyze_video_persists_frame_details_with_timestamps_and_failures(
    _fake_http, monkeypatch
):
    """视频分析落库 frame_details：逐帧时间戳/标签/置信度/成败，失败帧也保留记录。"""
    await _insp("v-frame-snap", media_type="video")
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": json.dumps(
            {"items": [{"type": "针织开衫"}], "dominant_colors": ["#000000"]},
            ensure_ascii=False,
        )}}),
        httpx.ConnectError("第 2 帧网络失败"),
        _Resp({"message": {"content": json.dumps(
            {"style": ["极简"]}, ensure_ascii=False,
        )}}),
    ])
    from app.services import video_service

    monkeypatch.setattr(
        video_service,
        "get_analysis_frame_timings",
        lambda _insp_id, _paths: ([1.5, 4.0, 7.25], 12.0),
    )
    fingerprint = {
        "video": {"rel_path": "videos/x.mp4", "size": 10, "mtime_ns": 1},
        "params": {"interval_seconds": 3.0},
    }
    monkeypatch.setattr(
        video_service, "get_keyframes_fingerprint", lambda _insp_id: fingerprint
    )
    frames = [
        "keyframes/v-frame-snap/frame_001.jpg",
        "keyframes/v-frame-snap/frame_002.jpg",
        "keyframes/v-frame-snap/frame_003.jpg",
    ]
    async with async_session() as db:
        outcome = await az.analyze_video_detail(db, "v-frame-snap", frames)
    assert outcome.success is True

    log_id = (await _logs("v-frame-snap"))[0].id
    from app.services import ai_analysis_service as ai_svc

    async with async_session() as db:
        detail = await ai_svc.get_analysis_detail(db, log_id)
    assert detail is not None
    snapshot = detail["frame_details"]
    assert snapshot["version"] == 1
    assert snapshot["duration_seconds"] == 12.0
    assert snapshot["keyframes_fingerprint"] == fingerprint
    by_index = {frame["frame_index"]: frame for frame in snapshot["frames"]}
    assert sorted(by_index) == [1, 2, 3]
    assert by_index[1]["success"] is True
    assert by_index[1]["frame_name"] == "frame_001.jpg"
    assert by_index[1]["timestamp_seconds"] == 1.5
    assert any(t["name"] == "针织开衫" and 0 < t["confidence"] <= 1 for t in by_index[1]["tags"])
    assert by_index[2]["success"] is False
    assert "Ollama" in (by_index[2]["error"] or "")
    assert by_index[2]["timestamp_seconds"] == 4.0
    assert by_index[2]["tags"] == []
    assert by_index[3]["success"] is True
    assert by_index[3]["timestamp_seconds"] == 7.25
    assert any(t["name"] == "极简" for t in by_index[3]["tags"])


async def test_analyze_image_log_has_no_frame_details(_fake_http):
    """图片单帧分析不写 frame_details（字段保持 NULL）。"""
    await _insp("img-no-frame")
    async with async_session() as db:
        outcome = await az.analyze_image_detail(db, "img-no-frame", "images/x/img-no-frame.jpg")
    assert outcome.success is True
    async with async_session() as db:
        raw = (
            await db.execute(
                select(AIAnalysisLog.frame_details).where(
                    AIAnalysisLog.inspiration_id == "img-no-frame"
                )
            )
        ).scalar_one()
    assert raw is None


def test_video_prompt_suffix_requests_video_dimensions():
    """视频专用后缀要求额外输出 action/shot_type/scene，且不要求逐帧输出 outfit_change。"""
    from app.config import _DEFAULT_VIDEO_ANALYSIS_PROMPT_SUFFIX as suffix

    assert "action" in suffix
    assert "shot_type" in suffix
    assert "scene" in suffix
    assert "outfit_change" in suffix
    assert "不要输出 outfit_change" in suffix


def test_derive_video_outfit_change_same_and_changed():
    same = [
        (1, [("针织开衫", "item_type", 0.8), ("米色", "color", 0.8)]),
        (2, [("针织开衫", "item_type", 0.8), ("米色", "color", 0.8)]),
    ]
    label, detail = az._derive_video_outfit_change(same, ok_frames=2)
    assert label == "同套穿搭"
    assert detail is not None and detail["category"] == "outfit_change"
    assert detail["derived"] is True
    assert detail["frames"] == [1, 2]

    changed = [
        (1, [("针织开衫", "item_type", 0.8), ("米色", "color", 0.8)]),
        (2, [("连衣裙", "item_type", 0.8), ("黑色", "color", 0.8)]),
    ]
    label2, detail2 = az._derive_video_outfit_change(changed, ok_frames=2)
    assert label2 == "换装"
    assert detail2 is not None and detail2["outfit_similarity"] == 0.0

    # 不足两帧非空或低于最小命中帧数 → 不产出换装维度标签
    assert az._derive_video_outfit_change(same[:1], ok_frames=1) == (None, None)
    assert az._derive_video_outfit_change(
        same, ok_frames=3, min_frame_support=3
    ) == (None, None)


async def test_analyze_video_adds_outfit_change_dimension(_fake_http):
    """多帧融合阶段自动产出 outfit_change 标签并写入融合摘要。"""
    await _insp("v-outfit-change", media_type="video")
    _fake_http["client"] = _FakeOllama([
        _Resp({"message": {"content": json.dumps(
            {"items": [{"type": "针织开衫", "color": "米色"}]}, ensure_ascii=False
        )}}),
        _Resp({"message": {"content": json.dumps(
            {"items": [{"type": "黑色连衣裙", "color": "黑色"}]}, ensure_ascii=False
        )}}),
    ])
    async with async_session() as db:
        outcome = await az.analyze_video_detail(
            db, "v-outfit-change", ["kf/1.jpg", "kf/2.jpg"]
        )
    assert outcome.success is True
    from app.models.tag import Tag

    async with async_session() as db:
        rows = (
            await db.execute(
                select(Tag.name, Tag.category)
                .join(InspirationTag, InspirationTag.tag_id == Tag.id)
                .where(InspirationTag.inspiration_id == "v-outfit-change")
            )
        ).all()
    assert ("换装", "outfit_change") in rows
    async with async_session() as db:
        raw = (
            await db.execute(
                select(AIAnalysisLog.raw_response).where(
                    AIAnalysisLog.inspiration_id == "v-outfit-change"
                )
            )
        ).scalar_one()
    summary = json.loads(raw.split("[融合摘要] ", 1)[1])
    assert summary["outfit_change"] == "换装"


def test_derive_outfit_change_ignores_partial_frames_and_color_synonyms():
    """近景/局部帧（只检出 1 个单品）与颜色词不一致不能被误判为换装。"""
    # 颜色词不同（白色 vs 米白色）但单品相同 → 同套穿搭
    same_items_color_var = [
        (1, [("针织开衫", "item_type", 0.8), ("百褶裙", "item_type", 0.8), ("白色", "color", 0.8)]),
        (2, [("针织开衫", "item_type", 0.8), ("百褶裙", "item_type", 0.8), ("米白色", "color", 0.8)]),
    ]
    label, detail = az._derive_video_outfit_change(same_items_color_var, ok_frames=2)
    assert label == "同套穿搭"
    assert detail is not None and detail["outfit_similarity"] == 1.0

    # 一帧完整穿搭 + 一帧只有配饰特写：忽略低信息帧，不足以判断 → 不产出标签
    full_plus_closeup = [
        (1, [("针织开衫", "item_type", 0.8), ("百褶裙", "item_type", 0.8)]),
        (2, [("包包", "item_type", 0.8)]),
    ]
    assert az._derive_video_outfit_change(full_plus_closeup, ok_frames=2) == (None, None)

    # 两帧完整穿搭 + 一帧局部：只比较完整帧，仍判同套穿搭
    two_full_one_partial = [
        (1, [("针织开衫", "item_type", 0.8), ("百褶裙", "item_type", 0.8)]),
        (2, [("针织开衫", "item_type", 0.8), ("百褶裙", "item_type", 0.8), ("玛丽珍鞋", "item_type", 0.8)]),
        (3, [("包包", "item_type", 0.8)]),
    ]
    label2, detail2 = az._derive_video_outfit_change(two_full_one_partial, ok_frames=3)
    assert label2 == "同套穿搭"
    assert detail2 is not None and detail2["frames"] == [1, 2]
    assert detail2["support_ratio"] == 0.6667

    # 置信度随支持率下降：同样换装，2/2 支持 > 2/4 支持
    changed2 = [
        (1, [("针织开衫", "item_type", 0.8), ("百褶裙", "item_type", 0.8)]),
        (2, [("连衣裙", "item_type", 0.8), ("高跟鞋", "item_type", 0.8)]),
    ]
    _, full_support = az._derive_video_outfit_change(changed2, ok_frames=2)
    _, low_support = az._derive_video_outfit_change(changed2, ok_frames=4)
    assert full_support is not None and low_support is not None
    assert full_support["confidence"] > low_support["confidence"]


def test_derive_outfit_change_strips_hosiery_and_shoe_colors():
    """袜类/鞋靴 item_type 带颜色完整名时，对比仍忽略颜色避免误判换装。"""
    same = [
        (
            1,
            [
                ("黑色百褶短裙", "item_type", 0.8),
                ("白色连裤袜", "item_type", 0.8),
                ("黑色细跟高跟鞋", "item_type", 0.8),
            ],
        ),
        (
            2,
            [
                ("黑色百褶短裙", "item_type", 0.8),
                ("米白色连裤袜", "item_type", 0.8),
                ("红色细跟高跟鞋", "item_type", 0.8),
            ],
        ),
    ]
    label, detail = az._derive_video_outfit_change(same, ok_frames=2)
    assert label == "同套穿搭"
    assert detail is not None and detail["outfit_similarity"] == 1.0

    changed = [
        (
            1,
            [
                ("白色连裤袜", "item_type", 0.8),
                ("红色细跟高跟鞋", "item_type", 0.8),
            ],
        ),
        (
            2,
            [
                ("黑色长筒袜", "item_type", 0.8),
                ("棕色切尔西短靴", "item_type", 0.8),
            ],
        ),
    ]
    label2, _ = az._derive_video_outfit_change(changed, ok_frames=2)
    assert label2 == "换装"
