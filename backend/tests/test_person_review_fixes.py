"""人物管理代码审查修复回归测试。

覆盖：模特批量删除不误伤博主、模特详情接口与筛选补齐、人物组迁移/删除清理、
详情聚合时间字段、创建阈值、人工人脸匹配联动、上传边界、模板异常与原子写入。
"""

from __future__ import annotations

import pytest

from app.database import async_session
from app.models.face import InspirationFaceDetection
from app.models.inspiration import Inspiration
from app.models.person import InspirationBlogger
from app.services import person_bio
from app.services.person_bio import BioGenerationError, PersonBioInputs


def _link(client, inspiration_id: str, kind: str, person_id: int) -> None:
    resp = client.post(
        f"/api/inspirations/{inspiration_id}/{kind}", json={"person_ids": [person_id]}
    )
    assert resp.status_code == 200, resp.text


def test_model_batch_delete_only_deletes_models(
    client, create_blogger, create_model, upload
):
    """模特批量删除只操作 models，不能误伤同 ID 博主；有关联素材的模特被挡下。"""
    blogger = create_blogger("保留博主")
    model = create_model("待删模特")
    linked = create_model("有素材模特")
    insp_id = upload().json()["id"]
    _link(client, insp_id, "models", linked["id"])

    resp = client.post(
        "/api/models/batch/delete", json={"ids": [model["id"], linked["id"]]}
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["deleted"] == 1
    assert [item["id"] for item in data["blocked"]] == [linked["id"]]
    assert client.get(f"/api/models/{model['id']}").status_code == 404
    assert client.get(f"/api/bloggers/{blogger['id']}").status_code == 200
    assert client.get(f"/api/models/{linked['id']}").status_code == 200


def _jpeg_bytes() -> bytes:
    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (64, 64), (120, 90, 60)).save(buf, format="JPEG")
    return buf.getvalue()


async def test_model_detail_parity_filters_and_timestamps(client, upload, create_model):
    """模特详情补齐作品/随机/洞察/相似/统计/候选与筛选；时间输出带时区后缀。"""
    model = create_model("全能模特")
    first = upload().json()["id"]
    second = upload().json()["id"]
    _link(client, first, "models", model["id"])
    _link(client, second, "models", model["id"])

    async with async_session() as db:
        insp = await db.get(Inspiration, first)
        assert insp is not None
        insp.rating = 5
        insp.quality_status = "approved"
        insp.is_favorite = True
        await db.commit()

    filtered = client.get(
        f"/api/models/{model['id']}/inspirations",
        params={"quality_status": "approved", "favorite": True, "rating_min": 4},
    )
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["total"] == 1
    assert filtered.json()["items"][0]["inspiration_id"] == first

    random_resp = client.get(
        f"/api/models/{model['id']}/random",
        params={"quality_status": "approved", "size": 1},
    )
    assert random_resp.status_code == 200, random_resp.text
    assert random_resp.json()["items"][0]["created_at"].endswith("Z")

    works = client.get(f"/api/models/{model['id']}/works")
    assert works.status_code == 200, works.text
    assert works.json()["works"][0]["created_at"].endswith("Z")

    insights = client.get(f"/api/models/{model['id']}/insights")
    assert insights.status_code == 200, insights.text
    assert insights.json()["total"] == 2
    assert insights.json()["last_added"].endswith("Z")

    similar = client.get(f"/api/models/{model['id']}/similar")
    assert similar.status_code == 200, similar.text
    assert "similar" in similar.json()

    stats = client.get("/api/models/stats")
    assert stats.status_code == 200, stats.text
    assert stats.json()["total"] >= 1

    candidates = client.get(f"/api/models/{model['id']}/face-candidates")
    assert candidates.status_code == 200, candidates.text

    detail = client.get(f"/api/models/{model['id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["last_inspiration_at"].endswith("Z")
    assert detail.json()["inspiration_count"] == 2


def test_person_create_accepts_face_match_threshold(client, create_blogger, create_model):
    blogger = create_blogger("阈值博主", face_match_threshold=0.72)
    model = create_model("阈值模特", face_match_threshold=0.68)
    assert blogger["face_match_threshold"] == 0.72
    assert model["face_match_threshold"] == 0.68
    assert client.get(f"/api/models/{model['id']}").json()["face_match_threshold"] == 0.68


def test_duplicate_names_timestamps_have_timezone(client, create_blogger):
    create_blogger("抖音同名")
    create_blogger("抖音同名")
    groups = client.get("/api/bloggers/duplicate-names").json()["groups"]
    assert groups
    assert all(item["created_at"].endswith("Z") for item in groups[0]["items"])


def test_group_move_and_delete_cleanup(client, create_blogger):
    a = create_blogger("迁组甲")
    b = create_blogger("迁组乙")
    c = create_blogger("目标甲")
    d = create_blogger("目标乙")
    old_group = client.post(
        "/api/bloggers/groups/link",
        json={"blogger_id": a["id"], "target_blogger_id": b["id"]},
    ).json()["group_id"]
    target_group = client.post(
        "/api/bloggers/groups/link",
        json={"blogger_id": c["id"], "target_blogger_id": d["id"]},
    ).json()["group_id"]

    moved = client.post(
        "/api/bloggers/groups/link",
        json={"blogger_id": a["id"], "group_id": target_group},
    )
    assert moved.status_code == 200, moved.text
    assert client.get(f"/api/bloggers/groups/{old_group}").status_code == 404
    assert client.get(f"/api/bloggers/{b['id']}").json()["person_group_id"] is None
    target_members = {
        item["id"]
        for item in client.get(f"/api/bloggers/groups/{target_group}").json()["members"]
    }
    assert target_members == {a["id"], c["id"], d["id"]}

    # 删除组内成员后，只剩一个账号的组应自动清理，剩余账号回退独立。
    client.post(
        f"/api/bloggers/groups/{target_group}/set-primary", json={"blogger_id": a["id"]}
    )
    deleted = client.delete(f"/api/bloggers/{a['id']}")
    assert deleted.status_code == 204, deleted.text
    # 组内仍有 c、d 两个账号，组保留；如果把成员删到只剩一个，组应删除
    group_after = client.get(f"/api/bloggers/groups/{target_group}")
    assert group_after.status_code == 200
    assert group_after.json()["primary_blogger_id"] in {c["id"], d["id"]}


def test_delete_last_member_removes_group(client, create_blogger):
    a = create_blogger("独立甲")
    b = create_blogger("独立乙")
    group_id = client.post(
        "/api/bloggers/groups/link",
        json={"blogger_id": a["id"], "target_blogger_id": b["id"]},
    ).json()["group_id"]

    assert client.delete(f"/api/bloggers/{a['id']}").status_code == 204
    assert client.get(f"/api/bloggers/groups/{group_id}").status_code == 404
    assert client.get(f"/api/bloggers/{b['id']}").json()["person_group_id"] is None


async def test_manual_face_match_links_material_and_filter_includes_it(
    client, create_blogger, upload
):
    blogger = create_blogger("人工人脸博主")
    insp_id = upload().json()["id"]

    async with async_session() as db:
        det = InspirationFaceDetection(
            inspiration_id=insp_id,
            face_index=0,
            embedding=b"\x00" * 2048,
            det_score=0.9,
            match_excluded=True,
        )
        db.add(det)
        await db.commit()
        det_id = det.id
    resp = client.put(
        f"/api/inspirations/{insp_id}/face-detections/{det_id}",
        json={"person_type": "blogger", "person_id": blogger["id"]},
    )
    assert resp.status_code == 200, resp.text

    face_list = client.get(
        f"/api/bloggers/{blogger['id']}/inspirations",
        params={"face_matched": True},
    ).json()
    assert [item["inspiration_id"] for item in face_list["items"]] == [insp_id]
    all_list = client.get(f"/api/bloggers/{blogger['id']}/inspirations").json()
    assert all_list["total"] == 1

    async with async_session() as db:
        det = await db.get(InspirationFaceDetection, det_id)
        assert det is not None
        link = await db.get(InspirationBlogger, (insp_id, blogger["id"]))
        assert bool(det.match_excluded) is False
        assert link is not None


def test_bind_face_rejects_unowned_material(client, create_blogger, upload):
    blogger = create_blogger("绑定校验博主")
    insp_id = upload().json()["id"]

    resp = client.post(f"/api/bloggers/{blogger['id']}/bind-face/{insp_id}")
    assert resp.status_code == 400, resp.text


def test_avatar_upload_respects_size_limit(client, create_blogger, monkeypatch):
    from app.config import settings

    blogger = create_blogger("头像限制博主")
    monkeypatch.setattr(settings, "max_image_upload_mb", 0)
    resp = client.post(
        f"/api/bloggers/{blogger['id']}/avatar",
        files={"file": ("avatar.jpg", _jpeg_bytes(), "image/jpeg")},
    )
    assert resp.status_code == 400, resp.text


async def test_person_bio_malformed_template_raises_generation_error(monkeypatch):
    monkeypatch.setattr(person_bio, "get_person_bio_prompt", lambda: "{name")
    inputs = PersonBioInputs(
        kind_label="穿搭博主",
        name="模板测试",
        platform_label="小红书",
        top_tags=[{"name": "白色", "count": 2}],
    )
    with pytest.raises(BioGenerationError, match="Prompt 模板格式错误"):
        await person_bio.generate_person_bio(inputs)


async def test_person_bio_prompt_atomic_write_leaves_no_tmp(tmp_path, monkeypatch):
    from app.services import person_bio_prompt

    target = tmp_path / "person_bio_prompt.json"
    monkeypatch.setattr(person_bio_prompt, "_PROMPT_FILE", target)

    await person_bio_prompt.set_person_bio_prompt("模板 {name}")
    assert target.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == [target.name]
    assert person_bio_prompt.get_person_bio_prompt() == "模板 {name}"

    person_bio_prompt.reset_person_bio_prompt()
    assert target.exists() is False
