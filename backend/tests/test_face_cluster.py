"""人脸聚合聚类测试：算法正确性 + 任务/接口集成（模拟不依赖真实 GPU）。

覆盖：
- 纯算法：构造已知相似向量组，验证聚类分组正确（hnsw / o2 双路径）
- 阈值边界：低于阈值的脸不进组（孤脸）
- 脏数据过滤：非 512 维 embedding 被跳过
- 集成：POST /api/face-scan/cluster/run 创建任务 → 执行 → groups 接口返回
- 接口：未执行聚类时 groups/detections 的 404/空态
"""

import numpy as np
import pytest

from app.services.face_cluster import cluster_faces_from_embeddings


# ═══════════════════════════════════════════════════════════════
#  纯算法（不经 DB，直接调用同步入口）
# ═══════════════════════════════════════════════════════════════


def test_cluster_groups_similar_faces():
    """构造 3 组两两相似的向量，验证分组正确（三组互不混入）。"""
    ids = [1, 2, 3, 4, 5, 6]
    embs = np.array(
        [
            [1.0, 0, 0, 0],
            [0.99, 0.01, 0, 0],
            [0, 1.0, 0, 0],
            [0, 0.98, 0.02, 0],
            [0, 0, 1.0, 0],
            [0, 0, 0.97, 0.03],
        ],
        dtype=np.float32,
    )
    result = cluster_faces_from_embeddings(ids, embs, threshold=0.8)
    assert result["group_count"] == 3
    assert result["clustered_faces"] == 6
    assert result["singletons"] == 0
    groups = {tuple(sorted(g["detection_ids"])) for g in result["groups"]}
    assert groups == {(1, 2), (3, 4), (5, 6)}
    assert result["method"] in ("hnsw", "o2")


def test_cluster_threshold_isolates_singletons():
    """低于阈值的人脸不进任何组（孤脸），clustered_faces 只含成组脸。"""
    ids = [1, 2, 3]
    embs = np.array(
        [
            [1.0, 0, 0, 0],
            [0.99, 0.01, 0, 0],
            [0, 0, 1.0, 0],  # 与前两张正交，相似度 ~0
        ],
        dtype=np.float32,
    )
    result = cluster_faces_from_embeddings(ids, embs, threshold=0.8)
    assert result["group_count"] == 1
    assert result["groups"][0]["detection_ids"] == [1, 2]
    assert result["clustered_faces"] == 2
    assert result["singletons"] == 1


def test_cluster_min_group_size():
    """min_group_size=3 时 2 人组被过滤。"""
    ids = [1, 2, 3, 4]
    embs = np.array(
        [
            [1.0, 0, 0, 0],
            [0.99, 0.01, 0, 0],
            [0.95, 0.05, 0, 0],
            [0, 0, 1.0, 0],
        ],
        dtype=np.float32,
    )
    result = cluster_faces_from_embeddings(ids, embs, threshold=0.8, min_group_size=3)
    assert result["group_count"] == 1
    assert result["groups"][0]["size"] == 3


def test_cluster_empty_input():
    """空输入返回空结果（不报错）。"""
    result = cluster_faces_from_embeddings([], np.empty((0, 4), dtype=np.float32))
    assert result["total_faces"] == 0
    assert result["groups"] == []
    assert result["group_count"] == 0


# ── 链式合并回归（真实案例：0.5 并查集曾聚出 2446 张巨组）──


def _bridge_fixture():
    """构造「两组人 + 桥脸」：桥脸与两组各 ≈0.65 相似（超过 0.6 建边阈值）。

    u/v 为 512 维正交基；w = normalize(0.65u + 0.65v + c·e)，与 u/v 各 0.65
    相似（0.65² + 0.65² + c² = 1）。旧并查集算法会把两组链成一个组；
    平均链接应在跨组平均相似度 ≈0.2 处拒绝合并。
    """
    rng = np.random.default_rng(7)
    u = np.zeros(512, dtype=np.float32)
    u[0] = 1.0
    v = np.zeros(512, dtype=np.float32)
    v[1] = 1.0
    e = np.zeros(512, dtype=np.float32)
    e[2] = 1.0
    c = float(np.sqrt(1 - 2 * 0.65**2))
    w = (0.65 * u + 0.65 * v + c * e).astype(np.float32)
    w /= np.linalg.norm(w)

    def _face(base: np.ndarray) -> np.ndarray:
        f = base + rng.standard_normal(512).astype(np.float32) * 0.01
        return (f / np.linalg.norm(f)).astype(np.float32)

    return u, v, w, _face


def test_cluster_rejects_chained_bridge_merge():
    """桥脸直连边（0.65）不再把两组人链成一个组（平均链接拒绝跨组合并）。

    桥脸并入其中一组后，两组间平均相似度 ≈0.2（大量 u-v 正交对稀释），
    低于合并门槛 0.45——旧并查集算法此处会产出 5 张混合组。
    """
    u, v, w, _face = _bridge_fixture()
    ids = [1, 2, 3, 4, 5]
    embs = np.stack([_face(u), _face(u), _face(v), _face(v), w])

    result = cluster_faces_from_embeddings(ids, embs)  # 默认建边阈值 0.6

    assert result["group_count"] >= 2
    assert max(g["size"] for g in result["groups"]) <= 3
    # 每个组内只含同一「人」的脸（轴 1/轴 2），桥脸(5)不构成跨组桥接
    for g in result["groups"]:
        axes = {1 if i in (1, 2) else 2 for i in g["detection_ids"] if i != 5}
        assert len(axes) <= 1
    assert result["rejected_merges"] >= 1


def test_cluster_split_oversized_group():
    """巨型组保底拆分：合并结果超上限时按递进阈值在组内重聚类。"""
    u, v, w, _face = _bridge_fixture()
    # 4 张 u 轴脸 + 4 张 v 轴脸 + 桥脸：合并阶段产出 {u×4+w} 5 张组，
    # 超 cap=4 → 拆分阈值 0.65/0.70 逐级重聚类 → 桥边断开 → 两个 4 人组
    ids = list(range(1, 10))
    embs = np.stack([_face(u) for _ in range(4)] + [_face(v) for _ in range(4)] + [w])

    result = cluster_faces_from_embeddings(ids, embs, max_group_size=4)

    assert result["split_groups"] == 1
    assert result["group_count"] == 2
    assert sorted(g["size"] for g in result["groups"]) == [4, 4]
    for g in result["groups"]:
        axes = {1 if i in (1, 2, 3, 4) else 2 for i in g["detection_ids"] if i != 9}
        assert len(axes) <= 1


def test_cluster_split_maps_non_contiguous_ids_back_to_global():
    """拆分组必须把局部下标映射回原组成员，非连续检测 ID 不得错位/重复。"""
    u, v, w, _face = _bridge_fixture()
    ids = [101, 102, 103, 104, 201, 202, 203, 204, 999]
    embs = np.stack([_face(u) for _ in range(4)] + [_face(v) for _ in range(4)] + [w])

    result = cluster_faces_from_embeddings(ids, embs, max_group_size=4)

    groups = {tuple(sorted(g["detection_ids"])) for g in result["groups"]}
    assert groups == {
        (101, 102, 103, 104),
        (201, 202, 203, 204),
    }
    flat = [i for g in result["groups"] for i in g["detection_ids"]]
    assert len(flat) == len(set(flat))  # 无重复成员


def test_cluster_o2_fallback_path(monkeypatch):
    """强制 o2 降级路径（CI 无 hnswlib）：分组结果与主路径一致。

    CI 为规避 hnswlib wheel 的 SIGILL 问题不安装该包，聚类走 o2 降级路径；
    本地有 hnswlib，用 monkeypatch 强制走 o2 保证两条路径都被测试覆盖。
    同时覆盖 n=6 < k+1=31 的 argpartition kth 截断场景（降级路径首个
    真实 bug：kth 越界 ValueError）。
    """
    from app.services import face_cluster as fc

    monkeypatch.setattr(fc, "_is_hnswlib_available", lambda: False)
    ids = [1, 2, 3, 4, 5, 6]
    embs = np.array(
        [
            [1.0, 0, 0, 0],
            [0.99, 0.01, 0, 0],
            [0, 1.0, 0, 0],
            [0, 0.98, 0.02, 0],
            [0, 0, 1.0, 0],
            [0, 0, 0.97, 0.03],
        ],
        dtype=np.float32,
    )
    result = fc.cluster_faces_from_embeddings(ids, embs, threshold=0.8)
    assert result["method"] == "o2"
    assert result["group_count"] == 3
    groups = {tuple(sorted(g["detection_ids"])) for g in result["groups"]}
    assert groups == {(1, 2), (3, 4), (5, 6)}


def test_load_unmatched_dedupes_same_inspiration(client, upload):
    """同一素材的多张相似脸只保留一张参与聚类（按素材去重）。

    复现线上问题：一张素材内同一人的多张检测框（高相似度）被聚进同一组，
    导致组内出现同一素材重复。修复后同一素材只取一张代表脸参与聚类。
    """
    from app.database import async_session
    from app.models.face import InspirationFaceDetection
    from app.services.face_cluster import _load_unmatched_faces

    insp_id = upload().json()["id"]

    def _vec(main_axis: int) -> np.ndarray:
        v = np.zeros(512, dtype=np.float32)
        v[main_axis] = 1.0
        return v

    # 同一素材 4 张脸（前 3 张同一人高相似、第 4 张不同人）：
    # 修复前全部参与聚类 → 同素材重复脸会聚进同一组；
    # 修复后按素材去重 → 只保留 det_score 最高的一张参与聚类。
    async def _seed():
        async with async_session() as db:
            for i, vec in enumerate([_vec(0), _vec(0), _vec(0), _vec(1)]):
                db.add(
                    InspirationFaceDetection(
                        inspiration_id=insp_id,
                        face_index=i,
                        embedding=vec.tobytes(),
                        det_score=0.9 - i * 0.1,
                        match_status=None,
                    )
                )
            await db.commit()

    import asyncio

    asyncio.run(_seed())

    async def _load():
        async with async_session() as db:
            return await _load_unmatched_faces(db)

    ids, embs = asyncio.run(_load())
    # 同一素材去重后只剩 1 张（保留 det_score 最高 0.9 的那张）
    assert len(ids) == 1

    async def _check():
        async with async_session() as db:
            row = (
                await db.execute(
                    InspirationFaceDetection.__table__.select().where(
                        InspirationFaceDetection.id.in_(ids)
                    )
                )
            ).first()
            assert row.det_score == 0.9

    asyncio.run(_check())


# ═══════════════════════════════════════════════════════════════
#  集成（TestClient：任务创建 → 执行 → 结果查询）
# ═══════════════════════════════════════════════════════════════


def test_cluster_run_task_and_groups(client, upload, fake_face_db):
    """创建聚类任务 → 手动执行 → groups 接口返回分组与汇总。"""
    # 先造 4 张未匹配人脸（两两相似），跳过真实扫描（fake_face_db 注入）
    _seed_unmatched_detections(client, upload)

    r = client.post("/api/face-scan/cluster/run", json={})
    assert r.status_code == 201
    task_id = r.json()["task_id"]

    # 手动执行任务（模拟 worker 分发）
    from app.database import async_session
    from app.models.task import TaskQueue
    from app.services.task_runners.face_cluster import execute_face_cluster

    async def _run():
        async with async_session() as db:
            task = await db.get(TaskQueue, task_id)
            task.status = "running"
            await db.commit()
            await execute_face_cluster(db, task)
            # 模拟 worker 收尾：执行器只写结果，status 由 worker 统一置 success
            await db.refresh(task)
            task.status = "success"
            task.progress = 100
            await db.commit()

    import asyncio

    asyncio.run(_run())

    # groups 接口返回分组
    r = client.get("/api/face-scan/cluster/groups")
    assert r.status_code == 200
    data = r.json()
    assert data["total"] >= 1
    assert data["summary"]["total_faces"] >= 4
    first = data["items"][0]
    assert first["size"] >= 2
    assert first["detection_ids"]
    assert first["rep_file_path"] or first["rep_thumbnail_path"]


def test_cluster_groups_before_run(client):
    """未执行过聚类：groups 返回空态而非报错。"""
    r = client.get("/api/face-scan/cluster/groups")
    assert r.status_code == 200
    data = r.json()
    assert data["items"] == []
    assert data["total"] == 0
    assert data["summary"] is None


def test_cluster_group_detections_404_before_run(client):
    """未执行过聚类：组明细返回 404。"""
    r = client.get("/api/face-scan/cluster/groups/0/detections")
    assert r.status_code == 404
    assert "尚未执行" in r.json()["detail"]


def test_cluster_assign_confirms_unmatched_and_ids_stable(
    client, upload, fake_face_db, create_blogger
):
    """整组指派回归：①聚合组内未匹配人脸（match_status 为空）可被 confirm 确认，
    整组指派后该组从列表消失；②其余组保留原始 group_id，明细分页不串组。

    线上现象（用户反馈「该组所有图片消失」）：
    - confirm 仅认 pending，聚合组人脸（match_status 为空）整组指派 0 条 → 组不消失；
    - groups 接口把「过滤后序号」当 group_id 返回，而 detections 接口按「原始
      任务结果下标」解析——一组消失后其余组 group_id 前移，展开时取到已确认
      （变空）的组 → 该组图片全部消失。
    """
    _seed_unmatched_detections(client, upload)  # 4 张脸 → 2 组（[0,1] 相似、[2,3] 相似）

    r = client.post("/api/face-scan/cluster/run", json={})
    task_id = r.json()["task_id"]

    from app.database import async_session
    from app.models.task import TaskQueue
    from app.services.task_runners.face_cluster import execute_face_cluster

    async def _run():
        async with async_session() as db:
            task = await db.get(TaskQueue, task_id)
            task.status = "running"
            await db.commit()
            await execute_face_cluster(db, task)
            await db.refresh(task)
            task.status = "success"
            task.progress = 100
            await db.commit()

    import asyncio

    asyncio.run(_run())

    groups = client.get("/api/face-scan/cluster/groups").json()["items"]
    assert len(groups) == 2
    gid_a, gid_b = groups[0]["group_id"], groups[1]["group_id"]
    assert sorted([gid_a, gid_b]) == [0, 1]

    # 整组指派第一组：confirm 应能确认未匹配人脸（此前全部 skipped）
    blogger = create_blogger(name="聚合指派博主")
    first = groups[0]
    r = client.post(
        "/api/face-scan/confirm",
        json={
            "action": "confirm",
            "items": [
                {"detection_id": did, "person_type": "blogger", "person_id": blogger["id"]}
                for did in first["detection_ids"]
            ],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["confirmed"] == first["size"]
    assert r.json()["skipped"] == 0

    # 整组消失：列表只剩另一组，且保留原始 group_id（明细分页能正确解析）
    groups2 = client.get("/api/face-scan/cluster/groups").json()["items"]
    assert len(groups2) == 1
    remain = groups2[0]
    assert remain["group_id"] == gid_b
    assert remain["size"] == 2
    detail = client.get(
        f"/api/face-scan/cluster/groups/{remain['group_id']}/detections"
    ).json()
    assert detail["total"] == remain["size"]
    assert len(detail["items"]) == remain["size"]


# ═══════════════════════════════════════════════════════════════
#  工具
# ═══════════════════════════════════════════════════════════════


def _seed_unmatched_detections(client, upload, count: int = 4):
    """上传 count 个素材，写入两两相似的未匹配人脸检测记录（embedding 直接落库）。

    向量设计：0/1 相似、2/3 相似、其余正交 → 聚类应产出 ≥1 个 2 人组。
    注意：检测表过滤要求 512 维 embedding，构造 512 维向量。
    """
    from app.database import async_session
    from app.models.face import InspirationFaceDetection

    insp_ids = []
    for _ in range(count):
        insp_ids.append(upload().json()["id"])

    def _vec(main_axis: int, noise: float = 0.01) -> np.ndarray:
        """512 维单位向量：主轴上 1.0，其余加微小噪声（两两相似需主轴对齐）。"""
        v = np.zeros(512, dtype=np.float32)
        v[main_axis] = 1.0
        v = v + np.random.RandomState(main_axis).randn(512).astype(np.float32) * noise
        v /= np.linalg.norm(v)
        return v

    vectors = [
        _vec(0),  # 与 1 相似
        _vec(0),
        _vec(1),  # 与 3 相似
        _vec(1),
    ]

    async def _seed():
        async with async_session() as db:
            for insp_id, vec in zip(insp_ids, vectors):
                db.add(
                    InspirationFaceDetection(
                        inspiration_id=insp_id,
                        face_index=0,
                        embedding=vec.tobytes(),
                        match_status=None,
                    )
                )
            await db.commit()

    import asyncio

    asyncio.run(_seed())
    return insp_ids


@pytest.fixture
def fake_face_db():
    """占位 fixture：明确聚类集成测试不依赖真实人脸识别服务（无操作）。"""
    yield None


def test_cluster_group_detections_carry_media_type(client, upload, fake_face_db):
    """聚合分组明细必须回传 media_type（回归：悬停大图把视频的 mp4 当 <img> 加载）。

    前端 `largePreviewUrl` 以 file_path 作悬停大图，只在 `media_type == "video"` 时
    改走缩略图。聚合分组明细此前漏回传该字段，于是视频素材的悬停浮层空白——
    用户反馈为「悬停功能失效」；线上人脸检测约有 15% 落在视频素材上。
    """
    import asyncio

    from app.database import async_session
    from app.models.inspiration import Inspiration
    from app.models.task import TaskQueue
    from app.services.task_runners.face_cluster import execute_face_cluster

    insp_ids = _seed_unmatched_detections(client, upload)

    # 把第 1 条素材改成视频（file_path 为 mp4），对齐真实数据形态
    video_insp_id = insp_ids[0]

    async def _make_video():
        async with async_session() as db:
            insp = await db.get(Inspiration, video_insp_id)
            insp.media_type = "video"
            insp.file_path = "videos/2026/09/probe.mp4"
            await db.commit()

    asyncio.run(_make_video())

    r = client.post("/api/face-scan/cluster/run", json={})
    assert r.status_code == 201
    task_id = r.json()["task_id"]

    async def _run():
        async with async_session() as db:
            task = await db.get(TaskQueue, task_id)
            task.status = "running"
            await db.commit()
            await execute_face_cluster(db, task)
            await db.refresh(task)
            task.status = "success"
            task.progress = 100
            await db.commit()

    asyncio.run(_run())

    groups = client.get("/api/face-scan/cluster/groups").json()["items"]
    assert groups, "聚类应至少产出一个分组"

    # 逐组取明细（不依赖分组顺序），覆盖全部明细项
    items: list[dict] = []
    for group in groups:
        resp = client.get(f"/api/face-scan/cluster/groups/{group['group_id']}/detections")
        assert resp.status_code == 200
        items.extend(resp.json()["items"])
    assert items, "分组明细不应为空"

    # ① 每条明细都必须带 media_type（缺字段即回归）
    missing = [i["detection_id"] for i in items if "media_type" not in i]
    assert missing == [], f"明细缺 media_type：{missing}"
    # ② 视频素材那条必须是 video，前端据此改走缩略图
    video_item = next(i for i in items if i["inspiration_id"] == video_insp_id)
    assert video_item["media_type"] == "video"
    assert video_item["file_path"].endswith(".mp4")
    # ③ 图片素材不能被误判成视频
    for item in items:
        if item["inspiration_id"] != video_insp_id:
            assert item["media_type"] == "image"
