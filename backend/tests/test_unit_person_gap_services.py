"""人物/头像/资料补全与 AI 二次验证服务的未覆盖分支补测。

四块内容，都是「平时不跑、跑起来就出错」的边界：

- `ai_service.leg_posture_verify`：非 dict/标量输入、JSON 片段解析、布尔/置信度
  宽松解析、无效判定保守丢弃「双腿并拢」；
- `ai_service.sock_verify`：脏 items（非 dict）、下半身裁剪缩放、坏 JSON 判定、
  裁剪/调用失败保持原样、非 list items 防御、普通长筒袜改写；
- `task_runners.blogger_avatar_fill`：bbox 合法性/面积、坏图解码、匹配人脸逐级
  跳过（坏 bbox / 空 bbox / 图读不出 / 尺寸 0 / 人脸过小 / 裁剪失败）、空任务、
  博主已删除记录失败；
- `task_runners.enrich_blogger_profile`：无缺口不建任务、空任务、取消、博主缺失、
  抖音深度解析四种结果（无变化/补全成功/失败/名额耗尽）、小红书失败与关闭异常。

外部依赖（人脸子服务、Ollama、浏览器）全部打桩；图片用真实 PIL 字节落进
`settings.storage_root`，不碰真实数据。
"""

import base64
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from app.config import settings
from app.database import async_session
from app.models.face import InspirationFaceDetection
from app.models.inspiration import Inspiration
from app.models.person import Blogger, InspirationBlogger
from app.models.task import TaskQueue
from app.services.ai_service import leg_posture_verify, sock_verify
from app.services.face_client import FaceServiceHttpError
from app.services.task_runners import blogger_avatar_fill as avatar_fill
from app.services.task_runners import enrich_blogger_profile as enrich_runner


def _png_bytes(size: tuple[int, int] = (120, 160), color=(120, 130, 140)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


# ═══════════════════════════════════════════════════════════════
#  leg_posture_verify
# ═══════════════════════════════════════════════════════════════


def test_leg_values_handles_scalar_and_non_dict():
    """腿部值允许标量/None；非 dict 入参按空处理（不能 500）。"""
    assert leg_posture_verify._as_leg_list("并拢") == ["并拢"]
    assert leg_posture_verify._as_leg_list(None) == []
    assert leg_posture_verify._as_leg_list(["a", "b"]) == ["a", "b"]
    assert leg_posture_verify._leg_values("not-a-dict") == []
    assert leg_posture_verify._leg_values({"leg_posture": "并拢"}) == ["并拢"]
    assert leg_posture_verify._leg_values(
        {"leg_posture": ["并拢"], "Leg_Posture": ["交叉腿"]}
    ) == ["并拢", "交叉腿"]


def test_parse_bool_and_confidence_variants():
    """布尔/置信度宽松解析：兼容 int/字符串，非法值返回 None（不误判）。"""
    assert leg_posture_verify._parse_bool(True) is True
    assert leg_posture_verify._parse_bool(False) is False
    assert leg_posture_verify._parse_bool(1) is True
    assert leg_posture_verify._parse_bool(0) is False
    assert leg_posture_verify._parse_bool("是") is True
    assert leg_posture_verify._parse_bool("false") is False
    assert leg_posture_verify._parse_bool("maybe") is None
    assert leg_posture_verify._parse_bool(2) is None

    assert leg_posture_verify._parse_confidence(True) is None
    assert leg_posture_verify._parse_confidence(0.75) == pytest.approx(0.75)
    assert leg_posture_verify._parse_confidence(2) == 1.0
    assert leg_posture_verify._parse_confidence("0.5") == pytest.approx(0.5)
    assert leg_posture_verify._parse_confidence("  ") is None
    assert leg_posture_verify._parse_confidence("abc") is None
    assert leg_posture_verify._parse_confidence(None) is None


def test_load_json_object_skips_invalid_braces_before_valid_json():
    """思考文本里先出现非法 `{` 片段、后面才是合法 JSON：要跳过坏片段继续找。"""
    raw = '思考 {不是合法json} 结论 {"legs_visible":"full","leg_relation":"none","confidence":0.8}'
    obj = leg_posture_verify._load_json_object(raw)
    assert obj is not None
    assert obj["legs_visible"] == "full"
    assert leg_posture_verify._load_json_object(None) is None
    assert leg_posture_verify._load_json_object("全是文字没有花括号") is None


def test_parse_verdict_rejects_bad_visible_and_confidence():
    """legs_visible 不在枚举 / confidence 解析失败：判定无效（保守丢弃）。"""
    assert (
        leg_posture_verify._parse_verdict(
            '{"legs_visible":"weird","leg_relation":"together","confidence":0.9}'
        )
        is None
    )
    assert (
        leg_posture_verify._parse_verdict(
            '{"legs_visible":"full","leg_relation":"together","confidence":"abc"}'
        )
        is None
    )
    assert (
        leg_posture_verify._parse_verdict(
            '{"legs_visible":"full","leg_relation":"together","confidence":0.9}'
        )
        is not None
    )


async def test_maybe_verify_non_dict_returns_as_is():
    """非 dict 入参原样返回（不尝试裁剪/调用模型）。"""
    data = ["不是 dict"]
    out = await leg_posture_verify.maybe_verify_leg_posture("x.jpg", data, {}, "m", "i")
    assert out is data


async def test_maybe_verify_invalid_verdict_removes_together(monkeypatch):
    """模型输出无法解析：保守删除高风险「并拢」标签，不阻断整条分析。"""

    async def _crop(_file_path: str) -> str:
        return "data:image/jpeg;base64,xxx"

    async def _vision(*_args, **_kwargs) -> str:
        return "模型没按格式回答"

    monkeypatch.setattr(leg_posture_verify, "_crop_posture_context", _crop)
    monkeypatch.setattr(leg_posture_verify, "_call_ollama_vision", _vision)
    data = {"attributes": ["全身"], "leg_posture": ["并拢"]}

    out = await leg_posture_verify.maybe_verify_leg_posture("x.jpg", data, {}, "m", "i")

    assert out["leg_posture"] == []


# ═══════════════════════════════════════════════════════════════
#  sock_verify
# ═══════════════════════════════════════════════════════════════


def test_find_risky_skips_non_dict_items_and_non_list():
    assert sock_verify.find_risky_sock_types(None) == []
    assert sock_verify.find_risky_sock_types({"items": "黑色过膝袜"}) == []
    data = {
        "items": [
            None,
            "raw-string",
            {"type": "黑色过膝袜"},
            {"type": "白色堆堆袜"},
        ]
    }
    assert sock_verify.find_risky_sock_types(data) == ["黑色过膝袜"]


def test_crop_lower_body_sync_resizes_large_image():
    """下半身裁剪：长边超过 max_side 时等比缩小（控制 token 成本），输出 base64 JPEG。"""
    rel = "images/gap/sock-large.png"
    target = settings.storage_root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_png_bytes((1600, 2400)))

    encoded = sock_verify._crop_lower_body_sync(rel, ratio=0.6, max_side=512)

    with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
        assert image.format == "JPEG"
        assert max(image.size) <= 512
        # 原图 1600x2400，下半身 60% = 1600x1440；缩到长边 512 后宽 512、高约 460
        assert image.width == 512
        assert 440 <= image.height <= 480


def test_parse_verdict_bad_json_inside_braces_returns_none():
    """花括号里有内容但不是合法 JSON：返回 None（保持原结果）。"""
    assert sock_verify._parse_verdict('{"sock": 连裤袜}') is None
    assert sock_verify._parse_verdict('{"sock": "连裤袜"}') == "连裤袜"


async def test_maybe_verify_crop_failure_downgrades_black(monkeypatch):
    """下半身裁剪失败：不阻断分析，深色高风险过膝袜保守降级为连裤袜。"""
    data = {"items": [{"type": "黑色过膝袜"}]}

    async def _boom(_file_path: str) -> str:
        raise RuntimeError("坏图")

    monkeypatch.setattr(sock_verify, "_crop_lower_body", _boom)
    out = await sock_verify.maybe_verify_socks("x.jpg", data, {}, "m", "i")
    assert [it["type"] for it in out["items"]] == ["黑色连裤袜"]


async def test_maybe_verify_invalid_verdict_downgrades_black(monkeypatch):
    """模型输出不是合法判定：不保留高风险过膝袜，深色降级为连裤袜。"""

    async def _crop(_file_path: str) -> str:
        return "crop"

    async def _vision(*_args, **_kwargs) -> str:
        return "模型说不知道"

    monkeypatch.setattr(sock_verify, "_crop_lower_body", _crop)
    monkeypatch.setattr("app.services.ai_service.analyze._call_ollama_vision", _vision)
    data = {"items": [{"type": "黑色过膝袜"}]}

    out = await sock_verify.maybe_verify_socks("x.jpg", data, {}, "m", "i")
    assert [it["type"] for it in out["items"]] == ["黑色连裤袜"]


async def test_maybe_verify_keeps_non_dict_items_and_rewrites_long_sock(monkeypatch):
    """items 里混入非 dict 项要原样保留；判定长筒袜时把高风险袜类改写为长筒袜。"""

    async def _crop(_file_path: str) -> str:
        return "crop"

    async def _vision(*_args, **_kwargs) -> str:
        return '{"sock": "长筒袜"}'

    monkeypatch.setattr(sock_verify, "_crop_lower_body", _crop)
    monkeypatch.setattr("app.services.ai_service.analyze._call_ollama_vision", _vision)
    data = {
        "items": [
            None,
            "raw-string",
            {"type": "白色过膝袜", "color": "白色"},
            {"type": "黑色长筒袜", "color": "黑色"},
        ]
    }

    out = await sock_verify.maybe_verify_socks("x.jpg", data, {}, "m", "i")

    assert out["items"][0] is None
    assert out["items"][1] == "raw-string"
    assert [it["type"] for it in out["items"][2:]] == ["白色长筒袜", "黑色长筒袜"]


async def test_maybe_verify_non_list_items_defensive(monkeypatch):
    """脏数据：风险判定已触发但 items 不是 list（并发改写等）：原样返回不 500。"""

    async def _crop(_file_path: str) -> str:
        return "crop"

    async def _vision(*_args, **_kwargs) -> str:
        return '{"sock": "连裤袜"}'

    monkeypatch.setattr(sock_verify, "find_risky_sock_types", lambda _d: ["黑色过膝袜"])
    monkeypatch.setattr(sock_verify, "_crop_lower_body", _crop)
    monkeypatch.setattr("app.services.ai_service.analyze._call_ollama_vision", _vision)
    data = {"items": "corrupted"}

    out = await sock_verify.maybe_verify_socks("x.jpg", data, {}, "m", "i")
    assert out is data


# ═══════════════════════════════════════════════════════════════
#  blogger_avatar_fill
# ═══════════════════════════════════════════════════════════════


def test_bbox_helpers_handle_invalid_inputs():
    """bbox/尺寸/面积工具函数对脏输入一律降级（不能因一条脏检测 500）。"""
    assert avatar_fill._bbox_list(None) is None
    assert avatar_fill._bbox_list([1, 2, 3]) is None
    assert avatar_fill._bbox_list("0,0,10,10") is None
    assert avatar_fill._bbox_list(["a", "b", "c", "d"]) is None
    assert avatar_fill._bbox_list([10, 10, 10, 20]) is None
    assert avatar_fill._bbox_list([0, 0, 10, 20]) == [0.0, 0.0, 10.0, 20.0]
    assert avatar_fill._bbox_area(None) == 0.0
    assert avatar_fill._bbox_area([0, 0, 10, 20]) == 200.0
    assert avatar_fill._image_size(b"not-an-image") == (0, 0)


def test_pick_dominant_face_returns_none_for_empty_or_too_small():
    """无有效人脸 / 人脸面积低于 0.2% / 多脸主次不分：都按「没检出可用主体脸」处理。"""
    assert avatar_fill._pick_dominant_face([], 1000, 1000) is None
    # 单张脸 10x10 = 100 像素 < 1000*1000*0.002 = 2000
    assert avatar_fill._pick_dominant_face([{"bbox": [0, 0, 10, 10]}], 1000, 1000) is None
    # 两张脸面积接近（10000 vs 9000），不满足 2 倍主次
    faces = [{"bbox": [0, 0, 100, 100]}, {"bbox": [500, 500, 600, 600]}]
    assert avatar_fill._pick_dominant_face(faces, 1000, 1000) is None
    # 面积达标且主次分明：取最大脸
    good = [{"bbox": [0, 0, 100, 100]}, {"bbox": [500, 500, 530, 530]}]
    assert avatar_fill._pick_dominant_face(good, 1000, 1000) == [0, 0, 100, 100]


async def test_detect_faces_404_is_no_face_but_other_errors_raise(monkeypatch):
    """子服务 404 表示没检出人脸（空列表）；其它状态码是故障，必须上抛。"""

    async def _no_face(_data: bytes):
        raise FaceServiceHttpError(404, "未检测到人脸")

    monkeypatch.setattr(avatar_fill.face_client, "embed", _no_face)
    assert await avatar_fill._detect_faces(b"img") == []

    async def _server_error(_data: bytes):
        raise FaceServiceHttpError(500, "服务异常")

    monkeypatch.setattr(avatar_fill.face_client, "embed", _server_error)
    with pytest.raises(FaceServiceHttpError):
        await avatar_fill._detect_faces(b"img")


async def test_crop_avatar_returns_none_when_image_unreadable(monkeypatch):
    async def _unreadable(_insp):
        return None, "素材文件读取失败"

    monkeypatch.setattr(avatar_fill, "load_inspiration_image", _unreadable)
    insp = Inspiration(
        id="af-unreadable",
        source_type="douyin",
        file_path="images/gap/x.jpg",
        media_type="image",
    )
    assert await avatar_fill._crop_avatar_from_inspiration(insp) == (None, 0.0)


async def test_crop_avatar_returns_none_when_crop_face_fails(monkeypatch):
    """裁剪抛异常（bbox 坐标异常等）：按「这张不行」返回 (None, 0)，不向上抛。"""

    async def _load(_insp):
        return _png_bytes(), ""

    async def _detect(_data: bytes):
        return [{"bbox": [0, 0, 60, 60]}]

    def _boom(*_args, **_kwargs):
        raise ValueError("bbox 越界")

    monkeypatch.setattr(avatar_fill, "load_inspiration_image", _load)
    monkeypatch.setattr(avatar_fill, "_detect_faces", _detect)
    monkeypatch.setattr(avatar_fill, "crop_face", _boom)
    insp = Inspiration(
        id="af-crop-fail",
        source_type="douyin",
        file_path="images/gap/x.jpg",
        media_type="image",
    )
    assert await avatar_fill._crop_avatar_from_inspiration(insp) == (None, 0.0)


async def _make_avatar_data() -> tuple[int, dict]:
    """造一位有素材+已匹配检测的博主，返回 (blogger_id, 各步素材 id)。"""
    async with async_session() as db:
        blogger = Blogger(name="头像跳过博主", platform="douyin", source="manual")
        db.add(blogger)
        await db.flush()
        bid = blogger.id
        ids = {}
        # A：bbox 非法 JSON；B：空数组；C：文件缺失；D：人脸过小；E：裁剪失败
        specs = [
            ("af-bad-json", "not-json", 0.9, None),
            ("af-empty-bbox", "[]", 0.8, None),
            ("af-missing-file", json.dumps([0, 0, 40, 40]), 0.7, None),
            ("af-tiny-face", json.dumps([0, 0, 1, 1]), 0.6, _png_bytes((100, 100))),
            ("af-crop-fail", json.dumps([0, 0, 60, 60]), 0.5, _png_bytes((100, 100))),
        ]
        for insp_id, bbox, score, data in specs:
            rel = f"images/gap/{insp_id}.png"
            if data is not None:
                target = settings.storage_root / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            db.add(
                Inspiration(
                    id=insp_id,
                    source_type="douyin",
                    file_path=rel,
                    media_type="image",
                )
            )
            db.add(InspirationBlogger(inspiration_id=insp_id, blogger_id=bid))
            db.add(
                InspirationFaceDetection(
                    inspiration_id=insp_id,
                    face_index=0,
                    embedding=b"\x00" * 8,
                    bbox=bbox,
                    det_score=score,
                    match_status="confirmed",
                    matched_blogger_id=bid,
                )
            )
            ids[insp_id] = insp_id
        await db.commit()
        return bid, ids


async def test_avatar_from_matched_detection_skips_bad_rows(monkeypatch):
    """已匹配检测逐级跳过：坏 bbox / 空 bbox / 图读不出 / 人脸过小 / 裁剪失败。"""
    bid, _ids = await _make_avatar_data()

    def _crop_boom(*_args, **_kwargs):
        raise ValueError("裁剪失败")

    monkeypatch.setattr(avatar_fill, "crop_face", _crop_boom)
    async with async_session() as db:
        blogger = await db.get(Blogger, bid)
        avatar, note = await avatar_fill._avatar_from_matched_detection(db, blogger)

    assert avatar is None
    assert note == ""


async def test_avatar_from_matched_detection_skips_zero_size_image(monkeypatch):
    """图片能读到但尺寸解析为 0（坏图）：跳过该条，继续下一条/返回空。"""
    async with async_session() as db:
        blogger = Blogger(name="零尺寸博主", platform="douyin", source="manual")
        db.add(blogger)
        await db.flush()
        bid = blogger.id
        db.add(
            Inspiration(
                id="af-zero-size",
                source_type="douyin",
                file_path="images/gap/zero.png",
                media_type="image",
            )
        )
        db.add(
            InspirationFaceDetection(
                inspiration_id="af-zero-size",
                face_index=0,
                embedding=b"\x00" * 8,
                bbox=json.dumps([0, 0, 60, 60]),
                det_score=0.9,
                match_status="confirmed",
                matched_blogger_id=bid,
            )
        )
        await db.commit()

    async def _load(_insp):
        return b"fake-image-bytes", ""

    monkeypatch.setattr(avatar_fill, "load_inspiration_image", _load)
    monkeypatch.setattr(avatar_fill, "_image_size", lambda _data: (0, 0))

    async with async_session() as db:
        blogger = await db.get(Blogger, bid)
        avatar, note = await avatar_fill._avatar_from_matched_detection(db, blogger)

    assert avatar is None
    assert note == ""


async def test_avatar_from_matched_detection_skips_tiny_face_and_crop_failure(monkeypatch):
    """人脸过小跳过（<0.2%）；裁剪抛异常也跳过，最终返回空（调用方回退素材抽样）。"""
    async with async_session() as db:
        blogger = Blogger(name="裁剪失败博主", platform="douyin", source="manual")
        db.add(blogger)
        await db.flush()
        bid = blogger.id
        cases = [
            ("af-tiny-2", json.dumps([0, 0, 1, 1]), 0.9),
            ("af-crop-fail-2", json.dumps([0, 0, 60, 60]), 0.8),
        ]
        for insp_id, bbox, score in cases:
            rel = f"images/gap/{insp_id}.png"
            target = settings.storage_root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(_png_bytes((100, 100)))
            db.add(
                Inspiration(
                    id=insp_id,
                    source_type="douyin",
                    file_path=rel,
                    media_type="image",
                )
            )
            db.add(
                InspirationFaceDetection(
                    inspiration_id=insp_id,
                    face_index=0,
                    embedding=b"\x00" * 8,
                    bbox=bbox,
                    det_score=score,
                    match_status="confirmed",
                    matched_blogger_id=bid,
                )
            )
        await db.commit()

    def _crop_boom(*_args, **_kwargs):
        raise RuntimeError("裁剪器异常")

    monkeypatch.setattr(avatar_fill, "crop_face", _crop_boom)
    async with async_session() as db:
        blogger = await db.get(Blogger, bid)
        avatar, note = await avatar_fill._avatar_from_matched_detection(db, blogger)

    assert avatar is None
    assert note == ""


async def test_list_avatar_fill_targets_filters_ids_and_overwrite():
    async with async_session() as db:
        for name in ("目标甲", "目标乙", "已有头像"):
            db.add(Blogger(name=name, platform="douyin", source="manual"))
        await db.flush()
        bloggers = (await db.execute(Blogger.__table__.select())).all()
        ids = [row.id for row in bloggers]
        for idx, bid in enumerate(ids):
            db.add(
                Inspiration(
                    id=f"af-target-{idx}",
                    source_type="douyin",
                    file_path=f"images/gap/t{idx}.png",
                    media_type="image",
                )
            )
            db.add(InspirationBlogger(inspiration_id=f"af-target-{idx}", blogger_id=bid))
        await db.commit()
        b1, b2, b3 = ids
        row3 = await db.get(Blogger, b3)
        row3.avatar_path = "avatars/avatar_custom.jpg"
        await db.commit()

        filtered = await avatar_fill.list_avatar_fill_targets(db, blogger_ids=[b2])
        assert [b.id for b in filtered] == [b2]

        default_targets = await avatar_fill.list_avatar_fill_targets(db)
        assert b3 not in [b.id for b in default_targets]

        overwrite_targets = await avatar_fill.list_avatar_fill_targets(db, overwrite=True)
        assert {b1, b2, b3}.issubset({b.id for b in overwrite_targets})

        task, count = await avatar_fill.create_avatar_fill_task(db, blogger_ids=[b2])
        assert count == 1 and task is not None and task.total == 1

        none_task, none_count = await avatar_fill.create_avatar_fill_task(
            db, blogger_ids=[999999]
        )
        assert none_task is None and none_count == 0


async def test_execute_avatar_fill_empty_targets_marks_done():
    async with async_session() as db:
        task = TaskQueue(
            type="blogger_avatar_fill",
            status="running",
            total=0,
            done=0,
            result={"blogger_ids": []},
        )
        db.add(task)
        await db.commit()
        await avatar_fill.execute_avatar_fill(db, task)
        await db.refresh(task)

    assert task.progress == 100
    assert task.result["message"] == "没有可补头像的博主"
    assert task.result["results"] == []


async def test_execute_avatar_fill_missing_blogger_recorded_failed(monkeypatch):
    """任务里的博主已被删除：逐位明细记 failed（不让整批崩掉）。"""

    async def _service_ok() -> None:
        return None

    monkeypatch.setattr(avatar_fill, "_ensure_face_service", _service_ok)
    async with async_session() as db:
        task = TaskQueue(
            type="blogger_avatar_fill",
            status="running",
            total=1,
            done=0,
            result={"blogger_ids": [999999]},
        )
        db.add(task)
        await db.commit()
        await avatar_fill.execute_avatar_fill(db, task)
        await db.refresh(task)

    assert task.result["failed"] == 1
    assert task.result["results"][0]["status"] == "failed"
    assert "博主不存在" in task.result["results"][0]["reason"]


# ═══════════════════════════════════════════════════════════════
#  enrich_blogger_profile
# ═══════════════════════════════════════════════════════════════


async def test_create_enrich_task_returns_none_when_no_missing_bloggers(monkeypatch):
    """没有缺口博主（或限定 ID 过滤后为空）：不建任务，返回 (None, 0)。"""

    async def _no_missing(_db, _ids):
        return []

    monkeypatch.setattr(enrich_runner, "list_missing_profile_bloggers", _no_missing)
    async with async_session() as db:
        assert await enrich_runner.create_enrich_blogger_profile_task(db) == (None, 0)

        # 限定 ID 后仍可能包含无缺口博主：按 id 过滤后为空
        other = Blogger(id=999, name="不在范围", platform="douyin")

        async def _with_other(_db, _ids):
            return [other]

        monkeypatch.setattr(enrich_runner, "list_missing_profile_bloggers", _with_other)
        assert await enrich_runner.create_enrich_blogger_profile_task(
            db, blogger_ids=[1]
        ) == (None, 0)


async def test_execute_enrich_empty_ids_marks_done():
    async with async_session() as db:
        task = TaskQueue(
            type="enrich_blogger_profile",
            status="running",
            total=0,
            done=0,
            result={"blogger_ids": []},
        )
        db.add(task)
        await db.commit()
        await enrich_runner.execute_enrich_blogger_profile(db, task)
        await db.refresh(task)

    assert task.progress == 100
    assert task.result["message"] == "无可补全的博主"


async def _make_douyin_blogger() -> int:
    async with async_session() as db:
        row = Blogger(name="缺资料博主", platform="douyin", source="manual")
        db.add(row)
        await db.commit()
        return row.id


async def _make_enrich_task(ids: list[int], *, deep: bool = False) -> int:
    async with async_session() as db:
        task = TaskQueue(
            type="enrich_blogger_profile",
            status="running",
            total=len(ids),
            done=0,
            result={"blogger_ids": ids, "deep": deep},
        )
        db.add(task)
        await db.commit()
        return task.id


async def test_execute_enrich_cancelled_stops_and_marks_cancelled(monkeypatch):
    """任务在首轮即被取消：不处理任何博主，任务记 cancelled。"""
    bid = await _make_douyin_blogger()

    async def _cancel_now(_db, _task) -> bool:
        return True

    async def _no_ids(_db, _profiles, _ids):
        return {"filled": 0, "details": []}

    monkeypatch.setattr(enrich_runner, "is_cancelled", _cancel_now)
    monkeypatch.setattr(enrich_runner, "load_f2_profile_map", lambda: {})
    monkeypatch.setattr(enrich_runner, "backfill_douyin_ids_from_f2", _no_ids)

    task_id = await _make_enrich_task([bid])
    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        await enrich_runner.execute_enrich_blogger_profile(db, task)
        await db.refresh(task)

    assert task.status == "cancelled"
    assert task.result["cancelled"] is True
    assert task.result["results"] == []


async def test_execute_enrich_missing_blogger_recorded_failed():
    """任务指向的博主已被删除：记 failed 明细并计数，不抛出。"""
    task_id = await _make_enrich_task([999999])
    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        await enrich_runner.execute_enrich_blogger_profile(db, task)
        await db.refresh(task)

    assert task.result["failed"] == 1
    assert task.result["results"][0]["status"] == "failed"
    assert "博主不存在" in task.result["results"][0]["reason"]


async def _run_deep_case(monkeypatch, *, deep_result: dict, max_per_task: int | None = None):
    """跑一次抖音深度补全流程，返回任务结果（用于覆盖四种深度结果分支）。"""
    bid = await _make_douyin_blogger()

    async def _no_ids(_db, _profiles, _ids):
        return {"filled": 0, "details": []}

    async def _profile_skip(_db, _blogger, _profiles):
        return {"status": "skipped", "reason": "f2 用户库无记录", "updated_fields": []}

    async def _resolve(db, blogger, **_kwargs):
        if deep_result.get("_empty"):
            return {"ok": True, "source": "f2"}
        if deep_result.get("_failed"):
            return {"ok": False, "reason": "没有可用作品"}
        blogger.platform_user_id = "sec-deep-1"
        blogger.profile_url = "https://www.douyin.com/user/sec-deep-1"
        blogger.ip_location = "北京"
        await db.flush()
        return {"ok": True, "source": "f2"}

    monkeypatch.setattr(enrich_runner, "is_cancelled", _always_false)
    monkeypatch.setattr(enrich_runner, "load_f2_profile_map", lambda: {})
    monkeypatch.setattr(enrich_runner, "backfill_douyin_ids_from_f2", _no_ids)
    monkeypatch.setattr(enrich_runner, "backfill_douyin_profile_from_f2", _profile_skip)
    monkeypatch.setattr(enrich_runner, "resolve_douyin_profile", _resolve)
    if max_per_task is not None:
        monkeypatch.setattr(enrich_runner, "DEEP_ENRICH_MAX_PER_TASK", max_per_task)

    task_id = await _make_enrich_task([bid], deep=True)
    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        await enrich_runner.execute_enrich_blogger_profile(db, task)
        await db.refresh(task)
    return task.result


async def _always_false(_db, _task) -> bool:
    return False


async def test_execute_enrich_deep_success_updates_fields(monkeypatch):
    """深度解析补上了 sec_user_id/主页/IP：状态升为 updated，计入 deep_updated。"""
    result = await _run_deep_case(monkeypatch, deep_result={})
    assert result["updated"] == 1
    assert result["deep_attempted"] == 1
    assert result["deep_updated"] == 1
    assert result["douyin_updated"] == 1
    entry = result["results"][0]
    assert entry["status"] == "updated"
    assert entry["deep_source"] == "f2"
    assert set(entry["updated_fields"]) == {"sec_user_id", "profile_url", "ip_location"}


async def test_execute_enrich_deep_ok_without_new_fields(monkeypatch):
    """深度解析返回 ok 但字段无变化：仍记 skipped，只补 deep_source 溯源。"""
    result = await _run_deep_case(monkeypatch, deep_result={"_empty": True})
    assert result["updated"] == 0
    assert result["skipped"] == 1
    assert result["deep_attempted"] == 1
    assert result["deep_updated"] == 0
    entry = result["results"][0]
    assert entry["status"] == "skipped"
    assert entry["deep_source"] == "f2"


async def test_execute_enrich_deep_failure_appends_reason(monkeypatch):
    """深度解析失败：跳过原因后追加失败原因（不覆盖原始原因）。"""
    result = await _run_deep_case(monkeypatch, deep_result={"_failed": True})
    assert result["updated"] == 0
    assert result["skipped"] == 1
    assert result["deep_attempted"] == 1
    entry = result["results"][0]
    assert "f2 用户库无记录" in entry["reason"]
    assert "深度解析失败" in entry["reason"]
    assert "没有可用作品" in entry["reason"]


async def test_execute_enrich_deep_quota_exhausted(monkeypatch):
    """本轮深度补全名额为 0：不再调用深度解析，记 deep_remaining 并提示可重试。"""
    result = await _run_deep_case(monkeypatch, deep_result={}, max_per_task=0)
    assert result["deep_attempted"] == 0
    assert result["deep_updated"] == 0
    assert result["deep_remaining"] == 1
    entry = result["results"][0]
    assert "名额已用完" in entry["reason"]


async def test_execute_enrich_xhs_failure_and_close_error(monkeypatch):
    """小红书：enrich_one 返回 failed 计入 failed；关闭浏览器异常只告警不失败。"""
    async with async_session() as db:
        blogger = Blogger(name="小红书博主", platform="xiaohongshu", source="manual")
        db.add(blogger)
        await db.commit()
        bid = blogger.id

    cookie_path = Path(settings.storage_root) / "cookies" / "xiaohongshu_cookies.json"
    cookie_path.parent.mkdir(parents=True, exist_ok=True)
    cookie_path.write_text("{}", encoding="utf-8")

    closed: list[bool] = []

    class _FakeScraper:
        def __init__(self, **_kwargs) -> None:
            pass

        def list_following_sync(self):
            return [{"nickname": "小红书博主", "user_id": "xhs-u1"}]

        def close_sync(self):
            closed.append(True)
            raise RuntimeError("浏览器关闭失败")

    monkeypatch.setattr("app.scrapers.xiaohongshu.XiaohongshuScraper", _FakeScraper)
    monkeypatch.setattr(enrich_runner, "build_following_index", lambda _rows: {})
    monkeypatch.setattr(enrich_runner, "is_cancelled", _always_false)

    async def _enrich_failed(_db, _blogger, following=None):
        return {"blogger_id": bid, "status": "failed", "reason": "关注列表未命中"}

    monkeypatch.setattr(enrich_runner, "enrich_one", _enrich_failed)

    task_id = await _make_enrich_task([bid])
    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        await enrich_runner.execute_enrich_blogger_profile(db, task)
        await db.refresh(task)

    assert closed == [True]  # 关闭异常已被吞掉，仍执行了关闭
    assert task.result["failed"] == 1
    assert task.result["updated"] == 0
    assert task.result["results"][0]["status"] == "failed"
    assert task.result["results"][0]["reason"] == "关注列表未命中"
