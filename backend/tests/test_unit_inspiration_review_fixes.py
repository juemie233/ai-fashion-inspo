"""素材库页面深度审查修复的回归测试。

覆盖：详情标签 source 保留、垃圾桶素材不可打标、批量更新来源枚举校验、
带种子的随机排序分页稳定。
"""

import pytest
from fastapi import HTTPException

from app.database import async_session
from app.services import inspiration_update


def test_detail_preserves_tag_source(client, upload):
    """详情接口必须返回标签关联的真实 source（手动标签不能被默认成 ai_generated）。"""
    insp_id = upload().json()["id"]
    r = client.post(
        f"/api/inspirations/{insp_id}/tags",
        json={"names": ["手动词条"], "category": "free", "source": "manual"},
    )
    assert r.status_code == 200

    detail = client.get(f"/api/inspirations/{insp_id}").json()
    tag = next(t for t in detail["tags"] if t["tag"]["name"] == "手动词条")
    assert tag["source"] == "manual"


def test_tags_reject_trashed_material(client, upload):
    """批量/单条加标签均不得作用到垃圾桶素材（与收藏等写操作口径一致）。"""
    keep_id = upload().json()["id"]
    trashed_id = upload().json()["id"]
    assert client.post(f"/api/inspirations/{trashed_id}/trash", json={}).status_code == 200

    batch = client.post(
        "/api/inspirations/batch-tags",
        json={"inspiration_ids": [keep_id, trashed_id], "names": ["法式"], "category": "style"},
    )
    assert batch.status_code == 200
    body = batch.json()
    assert body["affected"] == 1
    assert body["not_found"] == 1
    assert body["missing_ids"] == [trashed_id]

    trashed_detail = client.get(f"/api/inspirations/{trashed_id}").json()
    assert all(t["tag"]["name"] != "法式" for t in trashed_detail["tags"])

    single = client.post(
        f"/api/inspirations/{trashed_id}/tags",
        json={"names": ["另一个标签"], "category": "free"},
    )
    assert single.status_code == 400


def test_batch_update_rejects_invalid_source_type(client, upload):
    """批量更新接口对未知来源类型返回 422，不把脏值写入 source_type。"""
    insp_id = upload().json()["id"]
    r = client.post(
        "/api/inspirations/batch-update",
        json={"ids": [insp_id], "source_type": "not-a-source"},
    )
    assert r.status_code == 422


async def test_batch_update_service_rejects_invalid_source_type(client, upload):
    """服务层直调同样校验来源枚举（防止绕过路由层写入脏值）。"""
    insp_id = upload().json()["id"]
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await inspiration_update.batch_update_inspirations(
                db, [insp_id], source_type="not-a-source"
            )
    assert exc.value.status_code == 400


def test_random_sort_seeded_pagination_is_stable(client, upload):
    """sort=random 带 random_seed 时：同一 seed 翻页稳定、不重复不遗漏。"""
    ids = [upload().json()["id"] for _ in range(6)]

    params = {"sort": "random", "random_seed": "seed-a", "size": 3}
    page1 = client.get("/api/inspirations", params={**params, "page": 1})
    assert page1.status_code == 200
    page1_ids = [item["id"] for item in page1.json()["items"]]
    assert len(page1_ids) == 3

    page1_again = client.get("/api/inspirations", params={**params, "page": 1})
    assert [item["id"] for item in page1_again.json()["items"]] == page1_ids

    page2 = client.get("/api/inspirations", params={**params, "page": 2})
    assert page2.status_code == 200
    page2_ids = [item["id"] for item in page2.json()["items"]]
    assert len(page2_ids) == 3

    assert set(page1_ids).isdisjoint(page2_ids)
    assert set(page1_ids) | set(page2_ids) == set(ids)

    # 换一个 seed 仍覆盖全量；不带 seed 的随机排序保持兼容
    other = client.get(
        "/api/inspirations", params={"sort": "random", "random_seed": "seed-b", "size": 10}
    )
    assert {item["id"] for item in other.json()["items"]} == set(ids)
    assert client.get("/api/inspirations", params={"sort": "random", "size": 3}).status_code == 200
