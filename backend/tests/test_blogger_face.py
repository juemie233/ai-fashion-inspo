"""穿搭博主人脸特征库测试：注册（平均池化）/ 重新注册 / 素材检测匹配 / 手动关联。

人脸识别子服务通过 monkeypatch 替换 face_client.embed 模拟（不依赖真实子服务），
embedding 用固定 512 维单位向量保证匹配确定性。
"""

import numpy as np
import pytest
from sqlalchemy import func, select

from app.database import async_session
from app.models.face import BloggerFaceEmbedding, InspirationFaceDetection
from app.models.person import Blogger, InspirationBlogger


def _unit_embedding(seed: int = 1) -> list[float]:
    """生成 512 维单位向量（种子固定，测试确定性）。"""
    rng = np.random.default_rng(seed)
    emb = rng.standard_normal(512).astype(np.float32)
    emb = emb / np.linalg.norm(emb)
    return emb.tolist()


def _patch_embed(monkeypatch, embedding: list[float], det_score: float = 0.9):
    """把 face_client.embed 替换为固定返回单张人脸的假实现。"""

    async def fake_embed(image_bytes: bytes, filename: str = "image.jpg") -> dict:
        return {
            "face_count": 1,
            "faces": [{"bbox": [0, 0, 10, 10], "det_score": det_score, "embedding": embedding}],
        }

    monkeypatch.setattr("app.services.blogger_face.face_client.embed", fake_embed)


def _patch_no_face(monkeypatch):
    async def fake_embed(image_bytes: bytes, filename: str = "image.jpg") -> dict:
        return {"face_count": 0, "faces": []}

    monkeypatch.setattr("app.services.blogger_face.face_client.embed", fake_embed)


# ═══════════════════════════════════════════════════════════════
#  博主人脸注册
# ═══════════════════════════════════════════════════════════════


def test_register_blogger_face_and_status(client, create_blogger, monkeypatch):
    """注册：多张照片平均池化入库；状态查询；重复注册覆盖（重新注册）。"""
    blogger = create_blogger(name="脸博甲")
    emb_a = _unit_embedding(1)
    _patch_embed(monkeypatch, emb_a)

    r = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        files=[
            ("files", ("a.jpg", b"photo-a", "image/jpeg")),
            ("files", ("b.jpg", b"photo-b", "image/jpeg")),
        ],
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["registered"] is True
    assert body["photos_used"] == 2

    # 状态查询
    s = client.get(f"/api/bloggers/{blogger['id']}/face").json()
    assert s["registered"] is True
    assert s["updated_at"]

    # 重新注册（不同特征）→ 覆盖
    _patch_embed(monkeypatch, _unit_embedding(2))
    r2 = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        files=[("files", ("c.jpg", b"photo-c", "image/jpeg"))],
    )
    assert r2.status_code == 200
    assert r2.json()["photos_used"] == 1


def test_register_blogger_face_no_face_rejected(client, create_blogger, monkeypatch):
    """所有照片都检测不到人脸 → 400。"""
    blogger = create_blogger(name="无脸博")
    _patch_no_face(monkeypatch)
    r = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        files=[("files", ("a.jpg", b"photo", "image/jpeg"))],
    )
    assert r.status_code == 400


def test_register_blogger_face_missing_blogger(client, monkeypatch):
    """博主不存在 → 404。"""
    _patch_embed(monkeypatch, _unit_embedding(1))
    r = client.post(
        "/api/bloggers/999999/face",
        files=[("files", ("a.jpg", b"photo", "image/jpeg"))],
    )
    assert r.status_code == 404


def test_register_blogger_face_too_many_photos(client, create_blogger, monkeypatch):
    """超过 5 张 → 422。"""
    blogger = create_blogger(name="多图博")
    files = [("files", (f"p{i}.jpg", b"x", "image/jpeg")) for i in range(6)]
    r = client.post(f"/api/bloggers/{blogger['id']}/face", files=files)
    assert r.status_code == 422


def test_register_blogger_face_subservice_404_skipped(
    client, create_blogger, monkeypatch
):
    """子服务 404（照片未检测到人脸）：视为业务结果跳过，全部 404 → 400 友好提示。"""
    from app.services.face_client import FaceServiceHttpError

    blogger = create_blogger(name="404博")

    async def fake_embed_404(image_bytes: bytes, filename: str = "image.jpg") -> dict:
        raise FaceServiceHttpError(404, "未检测到人脸")

    monkeypatch.setattr("app.services.blogger_face.face_client.embed", fake_embed_404)
    r = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        files=[("files", ("a.jpg", b"photo", "image/jpeg"))],
    )
    assert r.status_code == 400
    assert "未检出清晰人脸" in r.json()["detail"]


def test_register_blogger_face_skipped_detail(
    client, create_blogger, monkeypatch, make_image
):
    """部分照片被跳过：photo_results 逐张给出原因（无脸/置信度低/人脸过小）。"""
    from app.services.face_client import FaceServiceHttpError

    blogger = create_blogger(name="明细博")
    data, _ctype = make_image()  # 真实 64x64 图片字节（PIL 可读尺寸）

    call_no = {"n": 0}

    async def fake_embed_sequence(
        image_bytes: bytes, filename: str = "image.jpg"
    ) -> dict:
        call_no["n"] += 1
        n = call_no["n"]
        if n == 1:
            raise FaceServiceHttpError(404, "未检测到人脸")
        if n == 2:
            # 置信度偏低（0.55 < 0.65）
            return {
                "face_count": 1,
                "faces": [
                    {
                        "bbox": [10, 10, 60, 70],
                        "det_score": 0.55,
                        "embedding": _unit_embedding(1),
                    }
                ],
            }
        if n == 3:
            # 人脸过小（bbox 宽 3px / 64px 图 = 4.7% < 5% 宽度占比）
            return {
                "face_count": 1,
                "faces": [
                    {
                        "bbox": [30, 30, 33, 40],
                        "det_score": 0.80,
                        "embedding": _unit_embedding(1),
                    }
                ],
            }
        # 合格
        return {
            "face_count": 1,
            "faces": [
                {
                    "bbox": [10, 10, 60, 70],
                    "det_score": 0.85,
                    "embedding": _unit_embedding(2),
                }
            ],
        }

    monkeypatch.setattr(
        "app.services.blogger_face.face_client.embed", fake_embed_sequence
    )
    r = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        files=[
            ("files", ("1.jpg", data, "image/jpeg")),
            ("files", ("2.jpg", data, "image/jpeg")),
            ("files", ("3.jpg", data, "image/jpeg")),
            ("files", ("4.jpg", data, "image/jpeg")),
        ],
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["photos_used"] == 1
    assert body["photos_total"] == 4
    results = {p["index"]: p for p in body["photo_results"]}
    assert results[1]["status"] == "skipped"
    assert results[1]["reason"] == "no_face"
    assert results[2]["status"] == "skipped"
    assert results[2]["reason"] == "low_confidence"
    assert "置信度偏低" in results[2]["message"]
    assert results[3]["status"] == "skipped"
    assert results[3]["reason"] == "small_face"
    assert "人脸过小" in results[3]["message"]
    assert results[4]["status"] == "used"
    assert results[4]["reason"] is None


def test_register_blogger_face_all_skipped_detail(
    client, create_blogger, monkeypatch
):
    """全部照片被跳过：400 且 detail 包含逐张原因摘要。"""
    from app.services.face_client import FaceServiceHttpError

    blogger = create_blogger(name="全跳博")

    async def fake_embed_404(image_bytes: bytes, filename: str = "image.jpg") -> dict:
        raise FaceServiceHttpError(404, "未检测到人脸")

    monkeypatch.setattr("app.services.blogger_face.face_client.embed", fake_embed_404)
    r = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        files=[("files", (f"p{i}.jpg", b"photo", "image/jpeg")) for i in range(3)],
    )
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert "第1张未检测到人脸" in detail
    assert "第2张未检测到人脸" in detail
    assert "第3张未检测到人脸" in detail


def test_register_blogger_face_subservice_500_unavailable(
    client, create_blogger, monkeypatch
):
    """子服务真实故障（500）→ 仍按服务不可用 503 提示，不吞掉故障。"""
    from app.services.face_client import FaceServiceHttpError

    blogger = create_blogger(name="500博")

    async def fake_embed_500(image_bytes: bytes, filename: str = "image.jpg") -> dict:
        raise FaceServiceHttpError(500, "Internal Server Error")

    monkeypatch.setattr("app.services.blogger_face.face_client.embed", fake_embed_500)
    r = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        files=[("files", ("a.jpg", b"photo", "image/jpeg"))],
    )
    assert r.status_code == 503
    assert "人脸识别子服务" in r.json()["detail"]


# ═══════════════════════════════════════════════════════════════
#  素材人脸检测与匹配
# ═══════════════════════════════════════════════════════════════


def test_detect_inspiration_faces_match(client, create_blogger, upload, monkeypatch):
    """检测命中：素材人脸与已注册博主特征一致 → 自动关联并带置信度。"""
    blogger = create_blogger(name="命中博")
    emb = _unit_embedding(7)
    _patch_embed(monkeypatch, emb)
    client.post(
        f"/api/bloggers/{blogger['id']}/face",
        files=[("files", ("m.jpg", b"blogger-photo", "image/jpeg"))],
    )

    insp_id = upload().json()["id"]
    r = client.post(f"/api/inspirations/{insp_id}/face-detect")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["face_count"] == 1
    det = body["detections"][0]
    assert det["matched_blogger_id"] == blogger["id"]
    assert det["confidence"] > 0.99  # 完全相同向量 → 相似度 ≈ 1

    # 列表接口带博主名
    lst = client.get(f"/api/inspirations/{insp_id}/face-detections").json()
    assert lst["detections"][0]["matched_blogger_name"] == "命中博"


def test_detect_inspiration_faces_no_match(client, create_blogger, upload, monkeypatch):
    """未命中：素材人脸与特征库差异大 → matched_blogger_id 为空（疑似未知人脸）。"""
    blogger = create_blogger(name="库博")
    _patch_embed(monkeypatch, _unit_embedding(1))
    client.post(
        f"/api/bloggers/{blogger['id']}/face",
        files=[("files", ("m.jpg", b"blogger-photo", "image/jpeg"))],
    )

    _patch_embed(monkeypatch, _unit_embedding(2))  # 素材人脸与库特征不同
    insp_id = upload().json()["id"]
    r = client.post(f"/api/inspirations/{insp_id}/face-detect")
    det = r.json()["detections"][0]
    assert det["matched_blogger_id"] is None
    assert det["confidence"] is None


def test_detect_manual_link_and_unlink(client, create_blogger, upload, monkeypatch):
    """手动关联/解除：低于阈值的人脸可手动指定博主，也可解除。"""
    blogger = create_blogger(name="手选博")
    _patch_embed(monkeypatch, _unit_embedding(5))
    client.post(
        f"/api/bloggers/{blogger['id']}/face",
        files=[("files", ("m.jpg", b"blogger-photo", "image/jpeg"))],
    )

    insp_id = upload().json()["id"]
    _patch_embed(monkeypatch, _unit_embedding(6))  # 未命中
    r = client.post(f"/api/inspirations/{insp_id}/face-detect")
    det_id = r.json()["detections"][0]["id"]

    # 手动关联
    r2 = client.put(
        f"/api/inspirations/{insp_id}/face-detections/{det_id}",
        json={"blogger_id": blogger["id"]},
    )
    assert r2.status_code == 200
    assert r2.json()["matched_blogger_id"] == blogger["id"]

    # 解除
    r3 = client.put(
        f"/api/inspirations/{insp_id}/face-detections/{det_id}",
        json={"blogger_id": None},
    )
    assert r3.json()["matched_blogger_id"] is None

    # 删除单条检测
    r4 = client.delete(f"/api/inspirations/{insp_id}/face-detections/{det_id}")
    assert r4.status_code == 200
    lst = client.get(f"/api/inspirations/{insp_id}/face-detections").json()
    assert lst["face_count"] == 0


def test_face_detect_missing_inspiration(client):
    """素材不存在 → 404。"""
    r = client.post("/api/inspirations/no-such-id/face-detect")
    assert r.status_code == 404


def test_detect_inspiration_faces_subservice_404_empty(client, upload, monkeypatch):
    """子服务 404（素材中无人脸）：清空旧记录并返回空结果，而非报错。"""
    from app.services.face_client import FaceServiceHttpError

    async def fake_embed_404(image_bytes: bytes, filename: str = "image.jpg") -> dict:
        raise FaceServiceHttpError(404, "未检测到人脸")

    monkeypatch.setattr("app.services.blogger_face.face_client.embed", fake_embed_404)
    insp_id = upload().json()["id"]
    r = client.post(f"/api/inspirations/{insp_id}/face-detect")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["face_count"] == 0
    assert body["detections"] == []


# ═══════════════════════════════════════════════════════════════
#  素材来源注册（从已关联素材中选择图片）
# ═══════════════════════════════════════════════════════════════


def _link_inspiration(client, insp_id: str, blogger_id: int) -> None:
    """把素材关联到博主（POST /api/inspirations/{id}/bloggers）。"""
    r = client.post(f"/api/inspirations/{insp_id}/bloggers", json={"person_ids": [blogger_id]})
    assert r.status_code == 200, r.text


def test_register_blogger_face_from_inspiration(client, create_blogger, upload, monkeypatch):
    """从已关联素材注册：inspiration_ids 作为 Form 字段传递，素材图片参与特征提取。"""
    blogger = create_blogger(name="素材脸博")
    insp_id = upload().json()["id"]
    _link_inspiration(client, insp_id, blogger["id"])
    _patch_embed(monkeypatch, _unit_embedding(3))

    r = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        data={"inspiration_ids": f'["{insp_id}"]'},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["registered"] is True
    assert body["photos_used"] == 1
    assert body["photo_results"][0]["source"] == "inspiration"

    # 状态已注册
    s = client.get(f"/api/bloggers/{blogger['id']}/face").json()
    assert s["registered"] is True


def test_register_blogger_face_mixed_sources(client, create_blogger, upload, monkeypatch):
    """上传照片 + 素材混合注册：合计特征平均池化，photo_results 区分来源。"""
    blogger = create_blogger(name="混合脸博")
    insp_id = upload().json()["id"]
    _link_inspiration(client, insp_id, blogger["id"])
    _patch_embed(monkeypatch, _unit_embedding(4))

    r = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        data={"inspiration_ids": f'["{insp_id}"]'},
        files=[("files", ("up.jpg", b"upload-photo", "image/jpeg"))],
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["photos_used"] == 2
    sources = {p["source"] for p in body["photo_results"]}
    assert sources == {"upload", "inspiration"}


def test_register_blogger_face_invalid_inspiration_warned(
    client, create_blogger, upload, monkeypatch
):
    """素材不存在/不属于该博主：跳过并记入 warnings；有效来源照常注册。"""
    blogger = create_blogger(name="无效素材博")
    insp_id = upload().json()["id"]
    _link_inspiration(client, insp_id, blogger["id"])
    _patch_embed(monkeypatch, _unit_embedding(5))

    # 一个有效素材 + 一个不存在 ID
    r = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        data={"inspiration_ids": f'["{insp_id}","no-such-id"]'},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["photos_used"] == 1
    assert body["warnings"], "应包含素材跳过警告"
    assert "no-such-id" in body["warnings"][0]

    # 不属于该博主的素材：先建另一博主并关联，再传给本博主 → 同样跳过
    other_blogger = create_blogger(name="他人博")
    other_insp = upload(color=(10, 200, 100)).json()["id"]
    _link_inspiration(client, other_insp, other_blogger["id"])
    r2 = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        data={"inspiration_ids": f'["{other_insp}"]'},
        files=[("files", ("up.jpg", b"upload-photo", "image/jpeg"))],
    )
    assert r2.status_code == 200, r2.text
    assert any("不属于该博主" in w for w in r2.json()["warnings"])


def test_register_blogger_face_no_source_400(client, create_blogger):
    """未提供任何来源（无照片、无素材 ID）→ 400。"""
    blogger = create_blogger(name="空源博")
    r = client.post(f"/api/bloggers/{blogger['id']}/face", data={})
    assert r.status_code == 400
    assert "至少提供一种来源" in r.json()["detail"]


def test_register_blogger_face_total_sources_limit(client, create_blogger, upload, monkeypatch):
    """照片 + 素材合计超过 5 张 → 422。"""
    import json

    blogger = create_blogger(name="超限博")
    ids = []
    for i in range(3):
        insp_id = upload(color=(i * 40, 100, 100)).json()["id"]
        _link_inspiration(client, insp_id, blogger["id"])
        ids.append(insp_id)
    _patch_embed(monkeypatch, _unit_embedding(6))

    r = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        data={"inspiration_ids": json.dumps(ids)},
        files=[("files", (f"p{i}.jpg", b"x", "image/jpeg")) for i in range(3)],
    )
    assert r.status_code == 422
    assert "合计最多" in r.json()["detail"]


def test_register_blogger_face_invalid_ids_format(client, create_blogger):
    """inspiration_ids 非 JSON 数组 → 422。"""
    blogger = create_blogger(name="格式博")
    r = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        data={"inspiration_ids": "not-a-json"},
    )
    assert r.status_code == 422


def test_detect_low_confidence_face_skips_match(client, create_blogger, upload, monkeypatch):
    """低置信度人脸不自动匹配：det_score 低于阈值的人脸即使特征与库一致也不关联。"""
    blogger = create_blogger(name="低信博")
    emb = _unit_embedding(7)
    _patch_embed(monkeypatch, emb)
    client.post(
        f"/api/bloggers/{blogger['id']}/face",
        files=[("files", ("m.jpg", b"blogger-photo", "image/jpeg"))],
    )

    # 素材含两张脸：脸0 高置信度（特征一致 → 命中）；脸1 低置信度（特征一致但跳过匹配）
    async def fake_embed_multi(image_bytes, filename="image.jpg"):
        return {
            "face_count": 2,
            "faces": [
                {"bbox": [0, 0, 10, 10], "det_score": 0.9, "embedding": emb},
                {"bbox": [10, 10, 20, 20], "det_score": 0.55, "embedding": emb},
            ],
        }

    monkeypatch.setattr("app.services.blogger_face.face_client.embed", fake_embed_multi)
    insp_id = upload().json()["id"]
    r = client.post(f"/api/inspirations/{insp_id}/face-detect")
    assert r.status_code == 200, r.text
    dets = sorted(r.json()["detections"], key=lambda d: d["face_index"])
    assert len(dets) == 2
    # 脸0：高置信度 → 自动匹配
    assert dets[0]["det_score"] == 0.9
    assert dets[0]["matched_blogger_id"] == blogger["id"]
    assert dets[0]["confidence"] > 0.99
    # 脸1：低置信度 → 不自动匹配（即使特征一致）
    assert dets[1]["det_score"] == 0.55
    assert dets[1]["matched_blogger_id"] is None
    assert dets[1]["confidence"] is None

    # 列表接口同样带 det_score 与空匹配（前端据此展示「低置信度人脸」）
    lst = client.get(f"/api/inspirations/{insp_id}/face-detections").json()
    lst_dets = sorted(lst["detections"], key=lambda d: d["face_index"])
    assert lst_dets[1]["det_score"] == 0.55
    assert lst_dets[1]["matched_blogger_id"] is None


# ═══════════════════════════════════════════════════════════════
#  注销人脸 / 博主维度解绑素材
# ═══════════════════════════════════════════════════════════════


def _link_blogger(client, insp_id: str, blogger_id: int) -> None:
    """建立素材-博主归属关联。"""
    r = client.post(
        f"/api/inspirations/{insp_id}/bloggers", json={"person_ids": [blogger_id]}
    )
    assert r.status_code == 200, r.text


def _setup_blogger_with_matched_insp(client, create_blogger, upload, monkeypatch, name):
    """创建博主 + 注册人脸 + 上传素材并检测匹配 + 建立归属关联，返回 (blogger, insp_id)。"""
    blogger = create_blogger(name=name)
    emb = _unit_embedding(11)
    _patch_embed(monkeypatch, emb)
    rr = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        files=[("files", ("m.jpg", b"blogger-photo", "image/jpeg"))],
    )
    assert rr.status_code == 200, rr.text

    insp_id = upload().json()["id"]
    dr = client.post(f"/api/inspirations/{insp_id}/face-detect")
    assert dr.status_code == 200, dr.text
    det = dr.json()["detections"][0]
    assert det["matched_blogger_id"] == blogger["id"]
    _link_blogger(client, insp_id, blogger["id"])
    return blogger, insp_id


async def test_unregister_blogger_face_clears_all(
    client, create_blogger, upload, monkeypatch
):
    """注销人脸：特征/人脸匹配记录/素材归属全清，博主账号保留。"""
    blogger, insp_id = _setup_blogger_with_matched_insp(
        client, create_blogger, upload, monkeypatch, "注销博"
    )
    bid = blogger["id"]

    r = client.delete(f"/api/bloggers/{bid}/face")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["registered"] is False
    assert body["embedding_deleted"] == 1
    assert body["face_detections_cleared"] == 1
    assert body["inspirations_unlinked"] == 1

    async with async_session() as db:
        # 人脸特征已删
        emb = (
            await db.execute(
                select(BloggerFaceEmbedding).where(BloggerFaceEmbedding.blogger_id == bid)
            )
        ).scalar_one_or_none()
        assert emb is None
        # 人脸检测记录回退为未匹配
        det = (
            await db.execute(
                select(InspirationFaceDetection).where(
                    InspirationFaceDetection.inspiration_id == insp_id
                )
            )
        ).scalar_one()
        assert det.matched_blogger_id is None
        assert det.match_status is None
        # 素材归属关联已解除
        link_count = (
            await db.execute(
                select(func.count())
                .select_from(InspirationBlogger)
                .where(InspirationBlogger.blogger_id == bid)
            )
        ).scalar()
        assert link_count == 0
        # 博主账号本身仍在
        assert (await db.get(Blogger, bid)) is not None

    # 状态查询变为未注册
    assert client.get(f"/api/bloggers/{bid}/face").json()["registered"] is False
    # 博主名下素材列表为空
    lst = client.get(f"/api/bloggers/{bid}/inspirations").json()
    assert lst["total"] == 0


async def test_unregister_blogger_face_unlocks_confirmed(
    client, create_blogger, upload, monkeypatch
):
    """注销人脸可回退已审核锁定（confirmed）的匹配记录（博主维度操作绕过单条锁）。"""
    blogger, insp_id = _setup_blogger_with_matched_insp(
        client, create_blogger, upload, monkeypatch, "锁定博"
    )
    bid = blogger["id"]
    det_id = client.get(f"/api/inspirations/{insp_id}/face-detections").json()[
        "detections"
    ][0]["id"]
    # 模拟扫描审核确认：直接置 confirmed（单条接口禁止改 confirmed，这里构造前置状态）
    async with async_session() as db:
        det = await db.get(InspirationFaceDetection, det_id)
        det.match_status = "confirmed"
        await db.commit()

    # 注销人脸：confirmed 记录也被回退（不抛 409）
    r = client.delete(f"/api/bloggers/{bid}/face")
    assert r.status_code == 200, r.text
    assert r.json()["face_detections_cleared"] == 1

    async with async_session() as db:
        det = await db.get(InspirationFaceDetection, det_id)
        assert det.matched_blogger_id is None
        assert det.match_status is None


async def test_unbind_inspirations_single_keeps_face(
    client, create_blogger, upload, monkeypatch
):
    """单张解绑：解除归属 + 回退该素材人脸记录，但人脸特征保留。"""
    blogger, insp_id = _setup_blogger_with_matched_insp(
        client, create_blogger, upload, monkeypatch, "单解绑博"
    )
    bid = blogger["id"]

    r = client.post(
        f"/api/bloggers/{bid}/unbind-inspirations",
        json={"inspiration_ids": [insp_id]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["inspirations_unlinked"] == 1
    assert body["face_detections_cleared"] == 1

    async with async_session() as db:
        # 人脸特征保留（与注销人脸的关键区别）
        emb = (
            await db.execute(
                select(BloggerFaceEmbedding).where(BloggerFaceEmbedding.blogger_id == bid)
            )
        ).scalar_one_or_none()
        assert emb is not None
        # 该素材人脸记录回退为未匹配
        det = (
            await db.execute(
                select(InspirationFaceDetection).where(
                    InspirationFaceDetection.inspiration_id == insp_id
                )
            )
        ).scalar_one()
        assert det.matched_blogger_id is None

    # 人脸仍注册
    assert client.get(f"/api/bloggers/{bid}/face").json()["registered"] is True


def test_unbind_inspirations_clear_all(client, create_blogger, upload, monkeypatch):
    """清空全部：不传 inspiration_ids，解除该博主所有素材归属（人脸特征保留）。"""
    blogger, insp1 = _setup_blogger_with_matched_insp(
        client, create_blogger, upload, monkeypatch, "清空博"
    )
    bid = blogger["id"]
    # 再关联第二张素材（只建归属，不检测人脸）
    insp2 = upload().json()["id"]
    _link_blogger(client, insp2, bid)

    r = client.post(f"/api/bloggers/{bid}/unbind-inspirations", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["inspirations_unlinked"] == 2
    # 仅 insp1 有人脸检测记录
    assert body["face_detections_cleared"] == 1

    lst = client.get(f"/api/bloggers/{bid}/inspirations").json()
    assert lst["total"] == 0
    # 人脸特征保留
    assert client.get(f"/api/bloggers/{bid}/face").json()["registered"] is True


def test_unregister_face_blogger_not_found(client):
    """注销不存在的博主 → 404。"""
    r = client.delete("/api/bloggers/999999/face")
    assert r.status_code == 404


def test_unbind_inspirations_blogger_not_found(client):
    """解绑不存在的博主 → 404。"""
    r = client.post("/api/bloggers/999999/unbind-inspirations", json={})
    assert r.status_code == 404


# ═══════════════════════════════════════════════════════════════
#  上传绑定博主 → 后台主脸绑定（F2 批量下载场景）
# ═══════════════════════════════════════════════════════════════


def _patch_multi_face(monkeypatch, faces: list[dict]):
    """把 face_client.embed 替换为固定返回多张人脸的假实现。"""

    async def fake_embed(image_bytes: bytes, filename: str = "image.jpg") -> dict:
        return {"face_count": len(faces), "faces": faces}

    monkeypatch.setattr("app.services.blogger_face.face_client.embed", fake_embed)


def _face(seed: int, det_score: float = 0.95) -> dict:
    """构造一张人脸（512 维单位向量 + bbox + det_score）。"""
    return {
        "bbox": [0, 0, 10, 10],
        "det_score": det_score,
        "embedding": _unit_embedding(seed),
    }


async def _query_detections(inspiration_id: str) -> list[dict]:
    """读取素材人脸检测记录（排序 face_index）。"""
    async with async_session() as db:
        rows = (
            await db.execute(
                select(InspirationFaceDetection)
                .where(InspirationFaceDetection.inspiration_id == inspiration_id)
                .order_by(InspirationFaceDetection.face_index)
            )
        ).scalars().all()
        return [
            {
                "face_index": d.face_index,
                "matched_blogger_id": d.matched_blogger_id,
                "match_status": d.match_status,
                "det_score": d.det_score,
            }
            for d in rows
        ]


async def test_upload_bind_face_single_main_confirmed(client, upload, create_blogger, monkeypatch):
    """单脸素材：主脸直接绑定选定博主并锁定（confirmed）。"""
    from app.services.blogger_face import bind_uploaded_inspiration_face

    blogger = create_blogger(name="绑定博主")
    insp = upload().json()
    _patch_multi_face(monkeypatch, [_face(1, det_score=0.95)])

    async with async_session() as db:
        r = await bind_uploaded_inspiration_face(db, insp["id"], blogger["id"])
    assert r["bound"] is True
    assert r["face_count"] == 1

    dets = await _query_detections(insp["id"])
    assert len(dets) == 1
    assert dets[0]["matched_blogger_id"] == blogger["id"]
    assert dets[0]["match_status"] == "confirmed"


async def test_upload_bind_face_group_only_main_bound(client, upload, create_blogger, monkeypatch):
    """合照（多脸）：仅主脸绑定该博主，其余人脸保持未匹配（不绑路人）。"""
    from app.services.blogger_face import bind_uploaded_inspiration_face

    blogger = create_blogger(name="合照博主")
    insp = upload().json()
    # 主脸 det_score 最高（0.98），次脸低（0.70）
    _patch_multi_face(
        monkeypatch,
        [_face(1, 0.70), _face(2, 0.98), _face(3, 0.72)],
    )

    async with async_session() as db:
        r = await bind_uploaded_inspiration_face(db, insp["id"], blogger["id"])
    assert r["bound"] is True
    assert r["face_count"] == 3

    dets = await _query_detections(insp["id"])
    assert len(dets) == 3
    main = next(d for d in dets if d["face_index"] == 0)
    assert main["matched_blogger_id"] == blogger["id"]
    assert main["match_status"] == "confirmed"
    # 其余脸不绑定（matched_blogger_id None、非 confirmed）
    others = [d for d in dets if d["face_index"] != 0]
    assert all(d["matched_blogger_id"] is None for d in others)
    assert all(d["match_status"] is None for d in others)


async def test_upload_bind_face_no_face_skips(client, upload, create_blogger, monkeypatch):
    """无人脸素材：不写绑定（保持无检测记录），归属由上传链路负责。"""
    from app.services.blogger_face import bind_uploaded_inspiration_face

    blogger = create_blogger(name="无脸博主")
    insp = upload().json()
    _patch_no_face(monkeypatch)

    async with async_session() as db:
        r = await bind_uploaded_inspiration_face(db, insp["id"], blogger["id"])
    assert r["bound"] is False
    assert r["reason"] == "未检测到人脸"
    dets = await _query_detections(insp["id"])
    assert dets == []


async def test_upload_bind_face_low_confidence_not_locked(client, upload, create_blogger, monkeypatch):
    """低置信主脸不锁定绑定（交人工），不被误确认。"""
    from app.services.blogger_face import bind_uploaded_inspiration_face

    blogger = create_blogger(name="低质博主")
    insp = upload().json()
    # 主脸 det_score=0.60（低于 0.65 门槛）
    _patch_multi_face(monkeypatch, [_face(1, det_score=0.60)])

    async with async_session() as db:
        r = await bind_uploaded_inspiration_face(db, insp["id"], blogger["id"])
    assert r["bound"] is False

    dets = await _query_detections(insp["id"])
    assert len(dets) == 1
    assert dets[0]["matched_blogger_id"] is None
    assert dets[0]["match_status"] is None


def test_bind_face_endpoint_accepts(client, create_blogger, upload, monkeypatch):
    """接口触发：POST /bloggers/{id}/bind-face/{inspiration_id} 返回 200（后台异步）。"""
    blogger = create_blogger(name="接口博主")
    insp_id = upload().json()["id"]
    client.post(f"/api/inspirations/{insp_id}/bloggers", json={"person_ids": [blogger["id"]]})
    # 路由内 from app.services.blogger_face import run_upload_face_bind；
    # patch 模块属性，避免后台真实调用人脸服务
    async def _noop(insp_id: str, bid: int) -> None:
        return None

    monkeypatch.setattr(
        "app.services.blogger_face.run_upload_face_bind", _noop
    )
    r = client.post(f"/api/bloggers/{blogger['id']}/bind-face/{insp_id}")
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "已提交人脸绑定任务（后台异步执行）"


# ═══════════════════════════════════════════════════════════════
#  送检图片准备：视频素材取首帧缩略图 / 单张解码失败不再整次失败
#  （回归：「人脸识别子服务错误 400: 无法解析图片，请上传有效的 JPG/PNG 文件」）
# ═══════════════════════════════════════════════════════════════


async def _make_video_material(client, upload) -> str:
    """把一张上传素材改造成「视频素材」：主文件内容不可解码（模拟 mp4），缩略图是真实 JPEG。

    f2 下载的抖音素材约 8% 是 mp4；此前这些素材被原样送检，子服务 cv2 解不了直接
    400，而注册流程把它当成整次失败——这就是报错原文的来源。
    """
    from app.config import settings
    from app.models.inspiration import Inspiration

    insp = upload().json()
    async with async_session() as db:
        row = await db.get(Inspiration, insp["id"])
        rel = f"videos/{insp['id']}.mp4"
        path = settings.storage_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
        row.media_type = "video"
        row.file_path = rel
        await db.commit()
    return insp["id"]


def _capture_embed(monkeypatch, embedding: list[float]) -> list[bytes]:
    """替换 embed：记录每张送检图片的字节，返回单张人脸。"""
    sent: list[bytes] = []

    async def fake_embed(image_bytes: bytes, filename: str = "image.jpg") -> dict:
        sent.append(image_bytes)
        return {
            "face_count": 1,
            "faces": [{"bbox": [0, 0, 10, 10], "det_score": 0.9, "embedding": embedding}],
        }

    monkeypatch.setattr("app.services.blogger_face.face_client.embed", fake_embed)
    return sent


async def test_register_blogger_face_video_material_uses_thumbnail(
    client, create_blogger, upload, monkeypatch
):
    """视频素材注册：送检的是首帧缩略图（JPEG），mp4 字节不会被子服务看到。"""
    blogger = create_blogger(name="视频素材博")
    insp_id = await _make_video_material(client, upload)
    _link_inspiration(client, insp_id, blogger["id"])
    sent = _capture_embed(monkeypatch, _unit_embedding(9))

    r = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        data={"inspiration_ids": f'["{insp_id}"]'},
    )

    assert r.status_code == 200, r.text
    assert r.json()["photos_used"] == 1
    assert len(sent) == 1
    assert sent[0][:2] == b"\xff\xd8"  # JPEG：视频文件没有被直接送检
    assert b"ftypmp42" not in sent[0]


def test_register_blogger_face_subservice_400_skips_that_photo(
    client, create_blogger, upload, monkeypatch
):
    """子服务对某张图返回 400（解不了）：只跳过该张，其余照片照常注册。"""
    from app.services.face_client import FaceServiceHttpError

    blogger = create_blogger(name="坏图博")
    insp_id = upload().json()["id"]
    _link_inspiration(client, insp_id, blogger["id"])
    calls = {"n": 0}

    async def fake_embed(image_bytes: bytes, filename: str = "image.jpg") -> dict:
        calls["n"] += 1
        if calls["n"] == 1:
            raise FaceServiceHttpError(400, "无法解析图片，请上传有效的 JPG/PNG 文件")
        return {
            "face_count": 1,
            "faces": [{"bbox": [0, 0, 10, 10], "det_score": 0.9, "embedding": _unit_embedding(4)}],
        }

    monkeypatch.setattr("app.services.blogger_face.face_client.embed", fake_embed)

    r = client.post(
        f"/api/bloggers/{blogger['id']}/face",
        data={"inspiration_ids": f'["{insp_id}"]'},
        files=[("files", ("up.jpg", b"upload-photo", "image/jpeg"))],
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["registered"] is True
    assert body["photos_used"] == 1
    skipped = [p for p in body["photo_results"] if p["status"] == "skipped"]
    assert skipped and skipped[0]["reason"] == "decode_failed"
    assert "无法解析" in skipped[0]["message"]


async def test_detect_inspiration_faces_video_material_uses_thumbnail(
    client, create_blogger, upload, monkeypatch
):
    """素材人脸检测同样走首帧缩略图：视频素材不再换回「无法解析图片」。"""
    create_blogger(name="检测视频博")
    insp_id = await _make_video_material(client, upload)
    sent = _capture_embed(monkeypatch, _unit_embedding(3))

    r = client.post(f"/api/inspirations/{insp_id}/face-detect")

    assert r.status_code == 200, r.text
    assert sent and sent[0][:2] == b"\xff\xd8"
