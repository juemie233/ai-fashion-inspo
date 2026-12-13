"""素材核心链路：上传、列表、详情、收藏、内容去重、软删除过滤。"""

import sqlite3

from app.config import settings


def test_upload_and_list(client, upload, monkeypatch):
    """上传素材后可在列表与详情中查询到。"""
    # 本用例断言「手动上传默认免审核」这条**默认**行为，所以显式固定它：该开关在界面上
    # 可改且会写进真实 .env，跟着环境走会让用例时红时绿（代码没坏）
    monkeypatch.setattr(settings, "manual_upload_auto_approve", True)
    r = upload(source_type="manual_upload")
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["id"]
    assert data["media_type"] == "image"
    assert data["quality_status"] == "approved"  # 手动上传默认免审核
    assert data["source_type"] == "manual_upload"

    # 列表
    lst = client.get("/api/inspirations").json()
    assert lst["total"] == 1
    assert lst["items"][0]["id"] == data["id"]

    # 详情
    detail = client.get(f"/api/inspirations/{data['id']}")
    assert detail.status_code == 200
    assert detail.json()["file_path"]


def test_patch_pornographic_flag(client, upload):
    """色情标记可单条标记/取消，列表响应同步返回，供前端模糊展示。"""
    insp = upload().json()
    r = client.patch(f"/api/inspirations/{insp['id']}", json={"is_pornographic": True})
    assert r.status_code == 200, r.text
    assert r.json()["is_pornographic"] is True

    listed = client.get("/api/inspirations").json()["items"]
    row = next(item for item in listed if item["id"] == insp["id"])
    assert row["is_pornographic"] is True

    r = client.patch(f"/api/inspirations/{insp['id']}", json={"is_pornographic": False})
    assert r.json()["is_pornographic"] is False


def test_upload_rejects_unsupported_type(client):
    """不支持的文件类型应 400。"""
    files = {"file": ("a.txt", b"hello", "text/plain")}
    r = client.post("/api/inspirations", files=files)
    assert r.status_code == 400


def test_content_deduplication(client, upload):
    """相同内容二次上传应 409（内容 SHA-256 去重，验收标准之一）。"""
    assert upload(color=(200, 100, 50)).status_code == 201
    r = upload(color=(200, 100, 50))
    assert r.status_code == 409
    assert "重复" in r.json()["detail"]


def test_platform_id_deduplication(client, upload):
    """相同平台 ID 二次上传应 409（内容不同，仅平台 ID 冲突）。"""
    assert upload(source_platform_id="xh_123").status_code == 201
    r = upload(color=(10, 20, 30), source_platform_id="xh_123")
    assert r.status_code == 409


def test_soft_delete_filtering(client, upload):
    """软删除过滤：素材移入垃圾桶后不再出现在正常列表（验收标准之一）。"""
    insp_id = upload().json()["id"]

    # 移入垃圾桶
    r = client.post(f"/api/inspirations/{insp_id}/trash", json={"reason": "不喜欢"})
    assert r.status_code == 200
    assert r.json()["deleted_at"] is not None
    assert r.json()["trash_reason"] == "不喜欢"

    # 正常列表不再包含（软删除过滤）
    lst = client.get("/api/inspirations").json()
    assert lst["total"] == 0

    # 垃圾桶列表包含
    trash = client.get("/api/inspirations/trash").json()
    assert trash["total"] == 1
    assert trash["items"][0]["id"] == insp_id


def test_favorite_toggle(client, upload):
    """收藏状态切换。"""
    insp_id = upload().json()["id"]
    r = client.patch(f"/api/inspirations/{insp_id}", json={"is_favorite": True})
    assert r.status_code == 200
    assert r.json()["is_favorite"] is True

    r = client.patch(f"/api/inspirations/{insp_id}", json={"is_favorite": False})
    assert r.json()["is_favorite"] is False


def test_patch_with_linked_blogger_ok(client, upload):
    """关联博主的素材 PATCH 返回 200 且响应含博主（回归 MissingGreenlet→500）。

    PATCH 路由同样经同步 _to_out 转换响应，博主/模特嵌套关联必须预加载；
    此前 update_inspiration 只预加载 tags（缺 bloggers/models），带关联素材
    更新（如评分/收藏）会触发异步懒加载 → 500。
    """
    insp_id = upload().json()["id"]
    db_path = settings.storage_root.parent / "fashion_inspo.db"
    conn = sqlite3.connect(str(db_path))
    cur = conn.execute(
        "INSERT INTO bloggers (name, platform, source, created_at, updated_at) "
        "VALUES ('测试博主', '小红书', 'manual', '2026-01-01T00:00:00', '2026-01-01T00:00:00')"
    )
    conn.execute(
        "INSERT INTO inspiration_bloggers (inspiration_id, blogger_id, confidence) "
        "VALUES (?, ?, 0.9)",
        (insp_id, cur.lastrowid),
    )
    conn.commit()
    conn.close()

    r = client.patch(f"/api/inspirations/{insp_id}", json={"rating": 4})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rating"] == 4
    assert body["bloggers"][0]["name"] == "测试博主"


# ═══════════════════════════════════════════════════════════════
#  用户评分（rating 0~5）
# ═══════════════════════════════════════════════════════════════


def test_rating_update(client, upload):
    """正常设置评分：PATCH 写入、详情与列表返回一致、刷新后保持不变。"""
    insp_id = upload().json()["id"]

    r = client.patch(f"/api/inspirations/{insp_id}", json={"rating": 4})
    assert r.status_code == 200
    assert r.json()["rating"] == 4

    # 详情返回评分
    assert client.get(f"/api/inspirations/{insp_id}").json()["rating"] == 4

    # 列表返回评分（默认 0 的素材也包含该字段）
    lst = client.get("/api/inspirations").json()
    assert lst["total"] == 1
    assert lst["items"][0]["rating"] == 4


def test_rating_boundaries(client, upload):
    """评分边界：0（未评分/清零）与 5（满分）合法；越界 422。"""
    insp_id = upload().json()["id"]

    # 5 满分
    assert client.patch(f"/api/inspirations/{insp_id}", json={"rating": 5}).json()["rating"] == 5
    # 0 清零（未评分）
    assert client.patch(f"/api/inspirations/{insp_id}", json={"rating": 0}).json()["rating"] == 0
    # 默认新建素材评分为 0
    new_id = upload(color=(10, 200, 100)).json()["id"]
    assert client.get(f"/api/inspirations/{new_id}").json()["rating"] == 0

    # 越界：6 与负数 → 422
    assert client.patch(f"/api/inspirations/{insp_id}", json={"rating": 6}).status_code == 422
    assert client.patch(f"/api/inspirations/{insp_id}", json={"rating": -1}).status_code == 422


def test_rating_and_favorite_independent(client, upload):
    """评分与收藏并列更新，互不干扰（同一次 PATCH 或分别 PATCH）。"""
    insp_id = upload().json()["id"]

    # 同一次 PATCH 同时设置
    r = client.patch(
        f"/api/inspirations/{insp_id}", json={"rating": 3, "is_favorite": True}
    )
    assert r.status_code == 200
    assert r.json()["rating"] == 3
    assert r.json()["is_favorite"] is True

    # 分别更新：改评分不影响收藏，改收藏不影响评分
    assert client.patch(f"/api/inspirations/{insp_id}", json={"rating": 1}).json()["is_favorite"] is True
    assert client.patch(f"/api/inspirations/{insp_id}", json={"is_favorite": False}).json()["rating"] == 1


def test_rating_filter_and_sort(client, upload):
    """评分筛选（rating_min）与评分排序（rating / rating_asc）。"""
    a = upload(color=(200, 100, 50)).json()["id"]  # 默认 0 分
    b = upload(color=(30, 40, 50)).json()["id"]
    c = upload(color=(90, 10, 200)).json()["id"]
    client.patch(f"/api/inspirations/{b}", json={"rating": 5})
    client.patch(f"/api/inspirations/{c}", json={"rating": 2})

    # rating_min 筛选：>= 2 → b(5)、c(2)；a(0) 排除
    r = client.get("/api/inspirations", params={"rating_min": 2}).json()
    assert r["total"] == 2
    assert {i["id"] for i in r["items"]} == {b, c}

    # rating_min=1 → 仅 a(0) 排除，其余全含
    assert client.get("/api/inspirations", params={"rating_min": 1}).json()["total"] == 2

    # 评分降序：b(5) → c(2) → a(0)
    ids = [i["id"] for i in client.get("/api/inspirations", params={"sort": "rating"}).json()["items"]]
    assert ids == [b, c, a]

    # 评分升序（仅已评分）：c(2) → b(5)，未评分的 a 不出现
    asc = client.get("/api/inspirations", params={"sort": "rating_asc"}).json()
    assert asc["total"] == 2
    assert [i["id"] for i in asc["items"]] == [c, b]

    # 未评分优先：a 排最前，其余按创建时间倒序
    unrated = client.get(
        "/api/inspirations", params={"sort": "unrated_first"}
    ).json()["items"]
    assert unrated[0]["id"] == a
    assert {i["id"] for i in unrated} == {a, b, c}


def test_unrated_filter(client, upload):
    """unrated=True 只返回未评分素材（rating=0），供随机评分页优先抽题。"""
    a = upload(color=(200, 100, 50)).json()["id"]  # 默认 0 分
    b = upload(color=(30, 40, 50)).json()["id"]
    c = upload(color=(90, 10, 200)).json()["id"]
    client.patch(f"/api/inspirations/{b}", json={"rating": 5})
    client.patch(f"/api/inspirations/{c}", json={"rating": 1})

    r = client.get("/api/inspirations", params={"unrated": True}).json()
    assert r["total"] == 1
    assert {i["id"] for i in r["items"]} == {a}
    assert r["items"][0]["rating"] == 0

    # 与 media_type 等其他筛选叠加，且 unrated=False 不改变原列表
    assert (
        client.get(
            "/api/inspirations", params={"unrated": True, "media_type": "image"}
        ).json()["total"]
        == 1
    )
    assert client.get("/api/inspirations", params={"unrated": False}).json()["total"] == 3


def test_physical_delete(client, upload):
    """物理删除后列表与垃圾桶均不再包含。"""
    insp_id = upload().json()["id"]
    client.post(f"/api/inspirations/{insp_id}/trash")
    r = client.delete(f"/api/inspirations/{insp_id}")
    assert r.status_code == 204

    assert client.get("/api/inspirations").json()["total"] == 0
    assert client.get("/api/inspirations/trash").json()["total"] == 0


def test_detail_not_found(client):
    assert client.get("/api/inspirations/no-such-id").status_code == 404


def test_tag_filter_include(client, upload):
    """按标签筛选（AND 语义）：只返回包含指定标签的素材。"""
    a = upload().json()["id"]
    b = upload().json()["id"]
    client.post(f"/api/inspirations/{a}/tags", json={"names": ["黑色"], "category": "color"})
    client.post(f"/api/inspirations/{b}/tags", json={"names": ["白色"], "category": "color"})

    r = client.get("/api/inspirations", params={"include_tags": "黑色"})
    assert r.json()["total"] == 1
    assert r.json()["items"][0]["id"] == a


def test_tag_count_sort(client, upload):
    """按标签数量降序排序：标签丰富者在前。"""
    a = upload().json()["id"]
    upload()  # b 无标签
    client.post(f"/api/inspirations/{a}/tags", json={"names": ["黑色", "白色"], "category": "color"})

    ids = [i["id"] for i in client.get("/api/inspirations", params={"sort": "tag_count"}).json()["items"]]
    assert ids[0] == a


def test_list_filter_by_ids(client, upload):
    """列表 ids 过滤：仅返回指定 ID 的素材（裁剪跳过素材「定位跳转」依赖）。"""
    a = upload(color=(200, 100, 50)).json()["id"]
    b = upload(color=(30, 40, 50)).json()["id"]
    c = upload(color=(90, 10, 200)).json()["id"]

    r = client.get("/api/inspirations", params={"ids": f"{a},{c}"})
    assert r.status_code == 200
    assert r.json()["total"] == 2
    assert {i["id"] for i in r.json()["items"]} == {a, c}

    # 不存在的 ID：返回空列表而非报错
    empty = client.get("/api/inspirations", params={"ids": "no-such-id"}).json()
    assert empty["total"] == 0

    # 已删除素材始终排除（不受 ids 影响）
    client.post(f"/api/inspirations/{b}/trash", json={"reason": "不喜欢"})
    trashed = client.get("/api/inspirations", params={"ids": b}).json()
    assert trashed["total"] == 0


def test_batch_favorite(client, upload):
    """批量收藏素材。"""
    a = upload().json()["id"]
    b = upload().json()["id"]
    r = client.post("/api/inspirations/batch-favorite", json={"ids": [a, b], "is_favorite": True})
    assert r.status_code == 200
    assert r.json()["updated"] == 2

    favs = {i["id"]: i["is_favorite"] for i in client.get("/api/inspirations").json()["items"]}
    assert favs[a] is True and favs[b] is True


def test_batch_trash(client, upload):
    """批量移入垃圾桶：正常列表清空、垃圾桶包含全部。"""
    a = upload().json()["id"]
    b = upload().json()["id"]
    r = client.post("/api/inspirations/batch-trash", json={"ids": [a, b]})
    assert r.status_code == 200
    assert r.json()["trashed"] == 2

    assert client.get("/api/inspirations").json()["total"] == 0
    assert client.get("/api/inspirations/trash").json()["total"] == 2


def test_batch_update(client, upload):
    """批量编辑元数据（来源/审核状态/疑似 AI 标记）。"""
    a = upload().json()["id"]
    b = upload().json()["id"]
    r = client.post(
        "/api/inspirations/batch-update",
        json={"ids": [a, b], "source_type": "douyin", "quality_status": "rejected", "is_ai_generated": True},
    )
    assert r.status_code == 200
    assert r.json()["updated"] == 2

    for i in client.get("/api/inspirations").json()["items"]:
        assert i["source_type"] == "douyin"
        assert i["quality_status"] == "rejected"
        assert i["is_ai_generated"] is True


def test_batch_update_rating(client, upload):
    """P0：batch-update 的 rating 必须真正写库（此前 router 漏传）。"""
    a = upload().json()["id"]
    b = upload().json()["id"]

    r = client.post(
        "/api/inspirations/batch-update",
        json={"ids": [a, b], "rating": 4},
    )
    assert r.status_code == 200
    assert r.json()["updated"] == 2
    assert client.get(f"/api/inspirations/{a}").json()["rating"] == 4
    assert client.get(f"/api/inspirations/{b}").json()["rating"] == 4

    # 0 = 清除评分
    r = client.post(
        "/api/inspirations/batch-update",
        json={"ids": [a], "rating": 0},
    )
    assert r.json()["updated"] == 1
    assert client.get(f"/api/inspirations/{a}").json()["rating"] == 0
    assert client.get(f"/api/inspirations/{b}").json()["rating"] == 4


def test_rating_sort_pagination_stable(client, upload):
    """同分素材翻页不重不漏（tie-breaker created_at/id）。"""
    ids = [upload().json()["id"] for _ in range(7)]
    for insp_id in ids:
        client.patch(f"/api/inspirations/{insp_id}", json={"rating": 3})

    pages: list[list[str]] = []
    for page in (1, 2, 3):
        body = client.get(
            "/api/inspirations", params={"sort": "rating", "size": 3, "page": page}
        ).json()
        pages.append([item["id"] for item in body["items"]])

    flat = [insp_id for page in pages for insp_id in page]
    assert len(flat) == len(ids)
    assert set(flat) == set(ids)
    # 重复请求同一页顺序一致（SQLite 没有二级排序时这里会漂）
    again = client.get(
        "/api/inspirations", params={"sort": "rating", "size": 3, "page": 2}
    ).json()
    assert [item["id"] for item in again["items"]] == pages[1]


def test_dominant_colors_and_filter(client, upload):
    """主色调列表接口 + 颜色筛选（dominant_color 子串匹配）。"""
    import json
    import sqlite3

    from app.config import settings

    a = upload().json()["id"]
    b = upload().json()["id"]
    # 上传接口不产出主色调（AI 分析才写），这里直接写库模拟分析结果
    db_path = settings.storage_root.parent / "fashion_inspo.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE inspirations SET dominant_colors=? WHERE id=?", (json.dumps(["#ff0000"]), a))
    conn.execute("UPDATE inspirations SET dominant_colors=? WHERE id=?", (json.dumps(["#0000ff"]), b))
    conn.commit()
    conn.close()

    # 颜色列表接口：返回库内实际出现的 hex 及计数
    colors = client.get("/api/inspirations/dominant-colors").json()
    assert {"color": "#ff0000", "count": 1} in colors
    assert {"color": "#0000ff", "count": 1} in colors

    # 颜色筛选：只命中该颜色的素材
    r = client.get("/api/inspirations", params={"dominant_color": "#ff0000"})
    assert r.json()["total"] == 1
    assert r.json()["items"][0]["id"] == a


def test_trash_releases_platform_id_for_reimport(client, upload):
    """P1-1 回归：垃圾桶素材释放平台 ID，上传同一 ID 不应撞唯一索引 500。

    2026-11-06 数据库审查发现历史库索引仍是「全量唯一」；迁移/ensure_schema
    重建为部分唯一后，这条才成立。
    """
    old = upload(source_platform_id="platform-id-reuse").json()
    assert client.post(f"/api/inspirations/{old['id']}/trash").status_code == 200

    new = upload(source_platform_id="platform-id-reuse")
    assert new.status_code == 201, new.text
    assert new.json()["source_platform_id"] == "platform-id-reuse"


def test_trash_cannot_be_favorited(client, upload):
    """垃圾桶素材禁止收藏（2026-11-12 收藏审查：避免收藏成功但合集看不到）。"""
    insp_id = upload().json()["id"]
    assert client.post(f"/api/inspirations/{insp_id}/trash").status_code == 200

    r = client.patch(f"/api/inspirations/{insp_id}", json={"is_favorite": True})
    assert r.status_code == 400
    assert "垃圾桶" in r.json()["detail"]

    # 收藏筛选不会出现在结果里
    body = client.get("/api/inspirations", params={"is_favorite": True}).json()
    assert body["total"] == 0


async def test_list_accepts_random_sort(client, upload):
    """随机评分页依赖 sort=random；枚举化时曾漏掉该值导致 422（E2E 回归）。"""
    upload()
    r = client.get(
        "/api/inspirations",
        params={
            "page": 1,
            "size": 1,
            "sort": "random",
            "media_type": "image",
            "unrated": True,
        },
    )
    assert r.status_code == 200, r.text
    assert len(r.json()["items"]) <= 1


async def test_list_rejects_invalid_enum_params(client):
    """列表筛选/排序是枚举：非法值返回 422。"""
    assert client.get("/api/inspirations", params={"sort": "largest2"}).status_code == 422
    assert (
        client.get("/api/inspirations", params={"quality_status": "ok"}).status_code
        == 422
    )
    assert client.get("/api/inspirations", params={"media_type": "audio"}).status_code == 422
