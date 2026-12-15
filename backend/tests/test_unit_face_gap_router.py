"""人脸扫描路由（`routers/face_scan.py`）的未覆盖分支补测。

`test_unit_face_scan_router.py` 已覆盖主状态机（扫描/匹配/候选/确认/驳回/聚合组），
这里补它没走到的边角——这些分支线上平时不触发，一旦触发就是「页面 500」或
「审核结果写错人」：

1. **子服务异常态**：进程活着但模型没加载（`model_loaded=False`）必须报不可用，
   否则用户点下去才逐个 503；
2. **候选查询分支**：按 `person_type` 单列过滤、未匹配区 `status=confirmed`、
   仅博主表命中 `_person_type_of`；
3. **人脸裁剪接口**：检测/素材不存在、图片读不出、老数据无 bbox、bbox 非法/越界、
   PIL 解码失败分别给出 404 或中心兜底，不能 500；
4. **确认接口的模型分支**：确认模特、同请求重复 detection 去重；
5. **聚合组人工动作**：整组忽略（含空组 404）、新建人物（空名 422 / 无可关联人脸 404 /
   注册异常回滚 503 / 并发已被处理 409 / 成功建人并确认）；
6. `_cluster_group_detection_ids` 在无任务、空组、越界下标时一律 404（旧结果已过期）。

必须直接 `await` handler：TestClient 跑在 anyio portal 线程里，pytest-cov 追踪不到。
"""

import io
import json

import pytest
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import select

from app.database import async_session
from app.models.face import BloggerFaceEmbedding, InspirationFaceDetection
from app.models.inspiration import Inspiration
from app.models.person import Blogger, InspirationBlogger, Model
from app.models.task import TaskQueue
from app.routers import face_scan as rt
from app.schemas.face_scan import (
    FaceClusterCreatePersonIn,
    FaceConfirmIn,
)


async def _insp(insp_id: str, *, file_path: str | None = None, media: str = "image") -> str:
    """造一条素材行（默认不落到磁盘，文件存在性由各用例自己控制）。"""
    async with async_session() as db:
        db.add(
            Inspiration(
                id=insp_id,
                source_type="douyin",
                file_path=file_path or f"images/x/{insp_id}.jpg",
                media_type=media,
            )
        )
        await db.commit()
    return insp_id


async def _person(name: str, *, model: bool = False) -> int:
    async with async_session() as db:
        p = (
            Model(name=name, platform="other", source="manual")
            if model
            else Blogger(name=name, platform="douyin", source="manual")
        )
        db.add(p)
        await db.commit()
        return p.id


async def _det(
    insp_id: str,
    *,
    status: str | None = "pending",
    blogger_id: int | None = None,
    model_id: int | None = None,
    excluded: bool = False,
    score: float = 0.9,
    face_index: int = 0,
    bbox: str | None = None,
    embedding: bytes = b"\x00" * 8,
) -> int:
    async with async_session() as db:
        d = InspirationFaceDetection(
            inspiration_id=insp_id,
            face_index=face_index,
            embedding=embedding,
            bbox=bbox,
            det_score=score,
            match_status=status,
            matched_blogger_id=blogger_id,
            matched_model_id=model_id,
            match_excluded=excluded,
        )
        db.add(d)
        await db.commit()
        return d.id


async def _cluster_task(groups: list[dict], *, status: str = "success") -> None:
    async with async_session() as db:
        db.add(
            TaskQueue(
                type="face_cluster",
                status=status,
                total=1,
                done=1,
                progress=100,
                result={"groups": groups},
            )
        )
        await db.commit()


# ── 子服务状态：模型未加载 ──


async def test_service_status_reports_model_not_loaded(monkeypatch):
    """子服务活着但模型没加载：必须按不可用提示（否则后续 embed 才 503）。"""

    class _Client:
        enabled = True

        async def health(self, timeout=0):
            return {"model_loaded": False, "model": "buffalo_l"}

    monkeypatch.setattr("app.services.face_client.face_client", _Client(), raising=False)

    data = await rt.face_service_status()

    assert data["enabled"] is True
    assert data["reachable"] is False
    assert "模型未加载" in data["message"]
    assert data["detail"]["model"] == "buffalo_l"


# ── 候选查询分支 ──


async def test_person_type_of_returns_blogger():
    """未显式传 person_type 时按博主表推断类型（此前只测过模特分支）。"""
    await _insp("pt-b")
    bid = await _person("推断博主")
    await _det("pt-b", blogger_id=bid)

    async with async_session() as db:
        assert await rt._person_type_of(db, bid) == "blogger"


async def test_aggregate_page_filters_single_person_type():
    """按 person_type 过滤时只能看到该类型人物（博主/模特混合场景）。"""
    await _insp("agg-mix")
    bid = await _person("聚合博主")
    mid = await _person("聚合模特", model=True)
    await _det("agg-mix", status="pending", blogger_id=bid, face_index=0)
    await _det("agg-mix", status="pending", model_id=mid, face_index=1)

    async with async_session() as db:
        only_bloggers, total_b = await rt._person_aggregate_page(
            db, "pending", "blogger", 1, 50
        )
        only_models, total_m = await rt._person_aggregate_page(
            db, "pending", "model", 1, 50
        )

    assert total_b == 1 and only_bloggers[0]["person_type"] == "blogger"
    assert total_m == 1 and only_models[0]["person_type"] == "model"


async def test_unmatched_page_confirmed_filters_confirmed_only():
    """unmatched + status=confirmed 只返回已确认未匹配记录（走独立过滤分支）。"""
    await _insp("unm-c")
    await _det("unm-c", status="confirmed", face_index=0)
    await _det("unm-c", status="pending", face_index=1)

    async with async_session() as db:
        items, total = await rt._unmatched_page(db, "confirmed", 1, 50)

    assert total == 1
    assert items[0]["inspiration_id"] == "unm-c"


# ── 人脸裁剪接口 ──


def _jpeg_bytes(size: tuple[int, int] = (64, 64)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (120, 130, 140)).save(buf, format="JPEG")
    return buf.getvalue()


async def _write_insp_image(insp_id: str, data: bytes) -> str:
    """落一张真实图片并把素材 file_path 指过去。"""
    from app.config import settings

    rel = f"images/face-gap/{insp_id}.jpg"
    target = settings.storage_root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    await _insp(insp_id, file_path=rel)
    return rel


async def test_detection_face_crop_404_when_detection_missing():
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.detection_face_crop(999999, db=db)
    assert exc.value.status_code == 404
    assert "人脸检测记录不存在" in exc.value.detail


async def test_detection_face_crop_404_when_inspiration_missing():
    """检测行还在但所属素材已丢（异常数据）：返回 404 而不是 AttributeError。"""

    class _FakeDb:
        def __init__(self, det):
            self._det = det
            self.calls = 0

        async def get(self, model, pk):
            self.calls += 1
            return self._det if self.calls == 1 else None

    det = InspirationFaceDetection(id=1, inspiration_id="ghost", face_index=0, embedding=b"")
    with pytest.raises(HTTPException) as exc:
        await rt.detection_face_crop(1, db=_FakeDb(det))
    assert exc.value.status_code == 404
    assert "人脸所属素材不存在" in exc.value.detail


async def test_detection_face_crop_404_when_image_unreadable():
    """素材文件在磁盘上不存在：返回 404 给人话，而不是让 PIL 抛异常。"""
    await _insp("crop-missing-file", file_path="images/not-exist.jpg")
    did = await _det("crop-missing-file", bbox=json.dumps([0, 0, 20, 20]))

    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.detection_face_crop(did, db=db)
    assert exc.value.status_code == 404
    assert "素材图片无法读取" in exc.value.detail


async def test_detection_face_crop_falls_back_to_center_when_bbox_bad():
    """老数据 bbox 缺失或非法 JSON：退回中心 60% 区域，仍返回 JPEG。"""
    data = _jpeg_bytes((80, 60))
    await _write_insp_image("crop-bad-bbox", data)
    bad_json = await _det("crop-bad-bbox", bbox="not-json", face_index=0)
    no_bbox = await _det("crop-bad-bbox", bbox=None, face_index=1)

    async with async_session() as db:
        for did in (bad_json, no_bbox):
            resp = await rt.detection_face_crop(did, db=db)
            assert resp.status_code == 200
            assert resp.media_type == "image/jpeg"
            assert resp.body[:2] == b"\xff\xd8"


async def test_detection_face_crop_rejects_out_of_range_bbox():
    """bbox 落在画面外（退化零面积）：404「人脸检测框异常」。"""
    data = _jpeg_bytes((40, 40))
    await _write_insp_image("crop-out-of-range", data)
    did = await _det("crop-out-of-range", bbox=json.dumps([200, 200, 260, 260]))

    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.detection_face_crop(did, db=db)
    assert exc.value.status_code == 404
    assert "人脸检测框异常" in exc.value.detail


async def test_detection_face_crop_maps_decode_error_to_404(monkeypatch):
    """PIL 解码阶段抛非 HTTP 异常：统一映射为 404（不让接口 500）。"""
    data = _jpeg_bytes((48, 48))
    await _write_insp_image("crop-decode-error", data)
    did = await _det("crop-decode-error", bbox=json.dumps([0, 0, 20, 20]))

    async def _fake_load(_inspiration):
        # 跳过入口归一化，直接让裁剪阶段拿到「看似合法」的字节
        return data, ""

    def _broken_open(*_args, **_kwargs):
        raise RuntimeError("解码器异常")

    monkeypatch.setattr(
        "app.services.face_image.load_inspiration_image", _fake_load
    )
    monkeypatch.setattr(Image, "open", _broken_open)

    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.detection_face_crop(did, db=db)
    assert exc.value.status_code == 404
    assert "人脸裁剪失败" in exc.value.detail


# ── 确认接口的模型分支 / 重复项 ──


async def test_confirm_model_branch_links_model_and_confirms():
    """确认到模特：写 inspiration_models + matched_model_id（此前只测过博主分支）。"""
    from app.models.person import InspirationModel

    await _insp("cd-model")
    mid = await _person("被确认模特", model=True)
    did = await _det("cd-model", status="pending", model_id=mid)

    async with async_session() as db:
        out = await rt.confirm(
            FaceConfirmIn(
                action="confirm",
                items=[{"detection_id": did, "person_type": "model", "person_id": mid}],
            ),
            db,
        )

    assert out["confirmed"] == 1
    async with async_session() as db:
        det = await db.get(InspirationFaceDetection, did)
        assert det.match_status == "confirmed"
        assert det.matched_model_id == mid
        assert det.matched_blogger_id is None
        # 写的是模特关联表，不能错写进博主关联表
        blogger_links = (
            await db.execute(
                select(InspirationBlogger).where(
                    InspirationBlogger.inspiration_id == "cd-model"
                )
            )
        ).scalars().all()
        model_links = (
            await db.execute(
                select(InspirationModel).where(
                    InspirationModel.inspiration_id == "cd-model"
                )
            )
        ).scalars().all()
    assert blogger_links == []
    assert [link.model_id for link in model_links] == [mid]


async def test_confirm_deduplicates_same_detection_in_payload():
    """同一 detection 在请求里出现两次：第二次计入 skipped（不重复写关联）。"""
    await _insp("cd-dup")
    bid = await _person("去重博主")
    did = await _det("cd-dup", status="pending", blogger_id=bid)

    async with async_session() as db:
        out = await rt.confirm(
            FaceConfirmIn(
                action="confirm",
                items=[
                    {"detection_id": did, "person_type": "blogger", "person_id": bid},
                    {"detection_id": did, "person_type": "blogger", "person_id": bid},
                ],
            ),
            db,
        )

    assert out["confirmed"] == 1
    assert out["skipped"] == 1


# ── 聚合组人工动作 ──


async def test_cluster_group_ignore_marks_faces_excluded():
    """整组忽略：组内未匹配人脸置 match_excluded，第二次调用 ignored=0（幂等）。"""
    await _insp("ig-1")
    did = await _det("ig-1", status=None, excluded=False)
    await _cluster_task([{"detection_ids": [did]}])

    async with async_session() as db:
        first = await rt.cluster_group_ignore(0, db=db)
        second = await rt.cluster_group_ignore(0, db=db)

    assert first == {"group_id": 0, "ignored": 1}
    assert second == {"group_id": 0, "ignored": 0}
    async with async_session() as db:
        det = await db.get(InspirationFaceDetection, did)
        assert det.match_excluded is True
        assert det.match_status is None


async def test_cluster_group_ignore_404_when_group_empty():
    await _cluster_task([{"detection_ids": []}])
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.cluster_group_ignore(0, db=db)
    assert exc.value.status_code == 404
    assert "没有可忽略的人脸" in exc.value.detail


async def test_cluster_group_detection_ids_404_variants():
    """无任务 / 空 groups / 越界 / 负下标都按 404（聚类结果过期口径一致）。"""
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt._cluster_group_detection_ids(db, 0)
        assert exc.value.status_code == 404

    await _cluster_task([])
    async with async_session() as db:
        with pytest.raises(HTTPException):
            await rt._cluster_group_detection_ids(db, 0)

    await _cluster_task([{"detection_ids": [1]}])
    async with async_session() as db:
        for bad in (-1, 1, 99):
            with pytest.raises(HTTPException) as exc:
                await rt._cluster_group_detection_ids(db, bad)
            assert exc.value.status_code == 404


async def test_cluster_group_create_person_rejects_blank_name():
    await _insp("cp-blank")
    did = await _det("cp-blank", status=None)
    await _cluster_task([{"detection_ids": [did]}])

    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.cluster_group_create_person(
                0, FaceClusterCreatePersonIn(name="   "), db=db
            )
    assert exc.value.status_code == 422
    assert "不能为空" in exc.value.detail


async def test_cluster_group_create_person_404_when_no_unmatched_face():
    """组内人脸全被确认/驳回后：没有可关联的未匹配人脸 → 404。"""
    await _insp("cp-none")
    did = await _det("cp-none", status=None, excluded=True)
    await _cluster_task([{"detection_ids": [did]}])

    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.cluster_group_create_person(
                0, FaceClusterCreatePersonIn(name="新博主"), db=db
            )
    assert exc.value.status_code == 404
    assert "没有可关联的未匹配人脸" in exc.value.detail


async def test_cluster_group_create_person_success(monkeypatch):
    """正常建人：新建博主 + 关联素材 + 注册特征 + 整组确认，全部同一事务。"""
    await _insp("cp-ok")
    did = await _det("cp-ok", status=None, score=0.93, face_index=0)
    await _cluster_task([{"detection_ids": [did]}])
    calls: dict = {}

    async def _fake_register(db, blogger_id, images, ids, *, commit=True):
        calls["blogger_id"] = blogger_id
        calls["ids"] = list(ids)
        calls["commit"] = commit
        db.add(BloggerFaceEmbedding(blogger_id=blogger_id, embedding=b"\x01" * 8))
        await db.flush()
        return {"photos_used": len(ids), "warnings": []}

    monkeypatch.setattr(
        "app.services.blogger_face.register_blogger_face", _fake_register
    )

    async with async_session() as db:
        out = await rt.cluster_group_create_person(
            0,
            FaceClusterCreatePersonIn(name=" 聚类新博主 ", platform="douyin"),
            db=db,
        )

    assert out["name"] == "聚类新博主"
    assert out["registered"] is True
    assert out["face_count"] == 1
    assert out["assigned"] == 1
    assert out["group_id"] == 0
    assert calls["ids"] == ["cp-ok"]
    assert calls["commit"] is False  # 建人/关联/注册/确认必须同事务

    async with async_session() as db:
        blogger = await db.get(Blogger, out["blogger_id"])
        assert blogger.platform == "douyin"
        det = await db.get(InspirationFaceDetection, did)
        assert det.match_status == "confirmed"
        assert det.matched_blogger_id == out["blogger_id"]
        links = (
            await db.execute(
                select(InspirationBlogger).where(
                    InspirationBlogger.blogger_id == out["blogger_id"]
                )
            )
        ).scalars().all()
    assert [link.inspiration_id for link in links] == ["cp-ok"]


async def test_cluster_group_create_person_rolls_back_on_http_error(monkeypatch):
    """注册返回 HTTPException：回滚新建的博主与检测改动，异常原样抛出。"""
    await _insp("cp-http")
    did = await _det("cp-http", status=None)
    await _cluster_task([{"detection_ids": [did]}])

    async def _register_reject(db, *args, **kwargs):
        raise HTTPException(status_code=400, detail="未检出清晰人脸")

    monkeypatch.setattr(
        "app.services.blogger_face.register_blogger_face", _register_reject
    )

    before = 0
    async with async_session() as db:
        before = len((await db.execute(select(Blogger.id))).scalars().all())
        with pytest.raises(HTTPException) as exc:
            await rt.cluster_group_create_person(
                0, FaceClusterCreatePersonIn(name="回滚博主"), db=db
            )
    assert exc.value.status_code == 400

    async with async_session() as db:
        after = len((await db.execute(select(Blogger.id))).scalars().all())
        det = await db.get(InspirationFaceDetection, did)
    assert after == before  # 半成品博主已回滚
    assert det.match_status is None


async def test_cluster_group_create_person_503_on_unexpected_error(monkeypatch):
    """子服务/DB 未知异常统一转 503 并回滚（不把内部错误栈抛给前端）。"""
    await _insp("cp-503")
    did = await _det("cp-503", status=None)
    await _cluster_task([{"detection_ids": [did]}])

    async def _register_boom(db, *args, **kwargs):
        raise RuntimeError("face service exploded")

    monkeypatch.setattr(
        "app.services.blogger_face.register_blogger_face", _register_boom
    )

    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.cluster_group_create_person(
                0, FaceClusterCreatePersonIn(name="异常博主"), db=db
            )
    assert exc.value.status_code == 503
    assert "新建人物注册失败" in exc.value.detail

    async with async_session() as db:
        det = await db.get(InspirationFaceDetection, did)
        assert det.match_status is None


async def test_cluster_group_create_person_409_when_face_already_taken(monkeypatch):
    """并发/重复请求：注册期间人脸已被别人确认走 → 更新 0 行 → 409 并回滚建人。"""
    from sqlalchemy import update

    await _insp("cp-409")
    did = await _det("cp-409", status=None)
    await _cluster_task([{"detection_ids": [did]}])

    async def _register_race(db, *args, **kwargs):
        # 模拟另一请求把这张脸确认走了（同事务内改状态 → 后续 UPDATE 命中 0 行）
        await db.execute(
            update(InspirationFaceDetection)
            .where(InspirationFaceDetection.id == did)
            .values(match_excluded=True)
        )
        return {"photos_used": 1, "warnings": []}

    monkeypatch.setattr(
        "app.services.blogger_face.register_blogger_face", _register_race
    )

    async with async_session() as db:
        before = len((await db.execute(select(Blogger.id))).scalars().all())
        with pytest.raises(HTTPException) as exc:
            await rt.cluster_group_create_person(
                0, FaceClusterCreatePersonIn(name="并发博主"), db=db
            )
    assert exc.value.status_code == 409
    assert "已被处理" in exc.value.detail

    async with async_session() as db:
        after = len((await db.execute(select(Blogger.id))).scalars().all())
    assert after == before  # 回滚了新建人物


async def test_scan_results_unmatched_confirmed_mode():
    """unmatched + status=confirmed 走 handler 时 mode=unmatched 且只含已确认记录。"""
    await _insp("unm-handler")
    await _det("unm-handler", status="confirmed")

    async with async_session() as db:
        data = await rt.scan_results(
            status="confirmed",
            person_type=None,
            person_id=None,
            unmatched=True,
            page=1,
            size=50,
            db=db,
        )

    assert data["mode"] == "unmatched"
    assert data["total"] == 1
    assert data["items"][0]["inspiration_id"] == "unm-handler"
