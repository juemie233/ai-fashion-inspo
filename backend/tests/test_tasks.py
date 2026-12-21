"""任务队列路由测试：列表/筛选/详情/取消/删除。"""

from datetime import datetime, timedelta

from sqlalchemy import update

from app.database import async_session
from app.models.scraper import ScraperTask
from app.models.task import PendingVectorBackfill, TaskQueue
from app.utils.time import utcnow


async def _add_task(
    status: str = "pending",
    type_: str = "batch_analyze",
    heartbeat_at: datetime | None = None,
    claimed_by: str | None = None,
    created_at: datetime | None = None,
) -> int:
    """直接插入一条任务记录，返回任务 ID。"""
    async with async_session() as db:
        task = TaskQueue(
            type=type_, status=status, progress=0, total=1, done=0,
            result={}, max_retries=2, heartbeat_at=heartbeat_at,
            claimed_by=claimed_by,
            created_at=created_at or utcnow(),
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)
        return task.id


async def _add_scraper_task(
    status: str = "pending",
    platform: str = "douyin",
    created_at: datetime | None = None,
    items_found: int = 0,
    items_added: int = 0,
) -> int:
    """直接插入一条采集任务记录，返回任务 ID（用于统一列表聚合测试）。"""
    async with async_session() as db:
        task = ScraperTask(
            platform=platform,
            status=status,
            items_found=items_found,
            items_added=items_added,
            created_at=created_at or utcnow(),
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)
        return task.id


async def test_list_tasks(client):
    """任务列表：返回全部任务。"""
    await _add_task(status="pending", type_="batch_analyze")
    await _add_task(status="success", type_="deduplicate")

    data = client.get("/api/tasks").json()
    assert data["total"] == 2
    assert len(data["items"]) == 2


async def test_list_tasks_result_returns_summary_not_huge_result(client):
    """列表回传 result 摘要（2026-11-03 评审 P1-2），详情仍给完整 result。

    历史实现取 8KB 前缀，超长 JSON 被截断后解析失败 → 整条摘要为 None；现在
    写入时生成 result_summary，列表始终能拿到可解析的小 JSON。
    """
    big = {"tags": [{"index": index} for index in range(200_000)]}  # 远超 8KB
    small = {"done": 3, "notices": ["有一条提示"]}
    async with async_session() as db:
        big_task = TaskQueue(
            type="tag_health_scan", status="success", progress=100, total=1, done=1, result=big
        )
        small_task = TaskQueue(
            type="batch_analyze", status="success", progress=100, total=1, done=1, result=small
        )
        db.add_all([big_task, small_task])
        await db.commit()
        await db.refresh(big_task)
        await db.refresh(small_task)
        big_id, small_id = big_task.id, small_task.id

    data = client.get("/api/tasks").json()
    by_type = {item["type"]: item for item in data["items"]}
    # 超长结果的列表摘要不再是 None（P1-2 核心回归）：可解析、且不含大数组
    big_summary = by_type["tag_health_scan"]["result"]
    assert isinstance(big_summary, dict)
    assert "tags" not in big_summary or len(big_summary["tags"]) <= 10
    assert by_type["batch_analyze"]["result"] == small  # 小结果原样保留

    # 详情默认摘要；完整 result 走显式 /result（2026-11-06 P1-2）
    detail = client.get(f"/api/tasks/{big_id}").json()
    assert detail["result"] is not None
    assert "tags" not in detail["result"] or len(detail["result"]["tags"]) <= 10
    full = client.get(f"/api/tasks/{big_id}/result").json()
    assert full["result"]["tags"][0] == {"index": 0}
    assert client.get(f"/api/tasks/{small_id}").json()["result"] == small


async def test_list_tasks_running_first_then_paused_and_terminal(client):
    """任务队列排序：运行中最前，其次已暂停，其余终态最新在前。"""
    paused_old = await _add_task(status="paused", type_="batch_analyze")
    running_new = await _add_task(status="running", type_="batch_analyze")
    success_newest = await _add_task(status="success", type_="deduplicate")

    data = client.get("/api/tasks").json()
    assert data["total"] == 3
    assert [t["id"] for t in data["items"]] == [running_new, paused_old, success_newest]
    assert data["items"][0]["status"] == "running"

    # 排序发生在 SQL 里，分页不重不漏
    second = client.get("/api/tasks", params={"page": 2, "size": 1}).json()
    assert second["items"][0]["id"] == paused_old


async def test_list_tasks_pending_sorted_chronologically(client):
    """排队中任务按创建时间正序展示（先入队先展示），运行中仍排最前。"""
    base = utcnow()
    pending_new = await _add_task(
        status="pending", created_at=base - timedelta(minutes=1)
    )
    pending_old = await _add_task(
        status="pending", created_at=base - timedelta(minutes=5)
    )
    running_oldest = await _add_task(
        status="running", created_at=base - timedelta(minutes=10)
    )

    data = client.get("/api/tasks").json()
    assert [t["id"] for t in data["items"]] == [
        running_oldest,
        pending_old,
        pending_new,
    ]


async def test_list_tasks_filter_by_status(client):
    """按状态筛选任务。"""
    await _add_task(status="pending", type_="batch_analyze")
    await _add_task(status="success", type_="deduplicate")

    data = client.get("/api/tasks", params={"status": "pending"}).json()
    assert data["total"] == 1
    assert data["items"][0]["status"] == "pending"


def test_get_task_not_found(client):
    """查询不存在的任务 → 404。"""
    assert client.get("/api/tasks/99999").status_code == 404


async def test_cancel_pending_task_physically_deletes(client):
    """取消排队中的任务：pending 直接物理删除，记录从表与列表中消失。"""
    tid = await _add_task(status="pending")
    # 关联数据检查：pending_vector_backfills 与 task_queue 无外键依赖，不应被误删
    async with async_session() as db:
        backfill = PendingVectorBackfill(inspiration_id="insp-1")
        db.add(backfill)
        await db.commit()
        backfill_id = backfill.id

    r = client.post(f"/api/tasks/{tid}/cancel")
    assert r.status_code == 200
    body = r.json()
    assert body["deleted"] is True
    assert body["message"] == "任务已删除"
    # 详情 404、列表不再包含
    assert client.get(f"/api/tasks/{tid}").status_code == 404
    task_ids = [t["id"] for t in client.get("/api/tasks").json()["items"]]
    assert tid not in task_ids
    # 关联待回填记录保留
    async with async_session() as db:
        assert await db.get(PendingVectorBackfill, backfill_id) is not None


async def test_task_types_contract_endpoint(client):
    """任务类型契约端点：状态/类型/动作白名单一次返回，前端不再手写清单。"""
    r = client.get("/api/tasks/types")
    assert r.status_code == 200, r.text
    data = r.json()
    assert "pending" in data["statuses"] and "paused" in data["statuses"]
    assert "batch_analyze" in data["types"]
    assert "batch_analyze" in data["cancelable"]
    assert "batch_analyze" in data["pausable"]
    assert "face_scan" in data["gpu_exclusive"]
    assert "deduplicate" not in data["gpu_exclusive"]


async def test_list_tasks_rejects_unknown_status(client):
    """status 是枚举：拼错的状态返回 422，而不是静默查空列表。"""
    r = client.get("/api/tasks", params={"status": "pinding"})
    assert r.status_code == 422, r.text


async def test_cancel_non_pending_task_rejected(client):
    """取消非 pending 任务（success）→ 400，记录保留。"""
    tid = await _add_task(status="success")

    r = client.post(f"/api/tasks/{tid}/cancel")
    assert r.status_code == 409, r.text
    assert "仅等待中的任务" in r.json()["detail"]
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "success"


async def test_cancel_running_task_rejected(client):
    """取消执行中的普通任务 → 400（不硬打断、不删除）。

    用 deduplicate（不在运行中可取消白名单内）验证拒绝分支——批量/组合分析
    已纳入白名单，见下方两个用例。
    """
    tid = await _add_task(status="running", type_="deduplicate")

    r = client.post(f"/api/tasks/{tid}/cancel")
    assert r.status_code == 409, r.text
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "running"


async def test_cancel_running_face_scan_still_cancelled(client):
    """运行中的人脸扫描任务仍走「标记 cancelled」（记录保留，既有能力不受影响）。"""
    tid = await _add_task(status="running", type_="face_scan")

    r = client.post(f"/api/tasks/{tid}/cancel")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["deleted"] is False
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "cancelled"


async def test_cancel_running_batch_analyze_cancelled(client):
    """运行中的批量分析可取消 → 标记 cancelled（记录保留，执行器下个批次边界停止）。

    全库级批量分析动辄跑数十小时，没有取消入口时用户只能干等；已产出的
    分析日志与标签保留，重新「分析未分析」即可幂等续算。
    """
    for task_type in ("batch_analyze", "multi_analyze"):
        tid = await _add_task(status="running", type_=task_type)

        r = client.post(f"/api/tasks/{tid}/cancel")
        assert r.status_code == 200, r.text
        assert r.json()["deleted"] is False
        assert client.get(f"/api/tasks/{tid}").json()["status"] == "cancelled"


async def test_cancel_again_after_delete_returns_404(client):
    """已删除的任务再次取消 → 404。"""
    tid = await _add_task(status="pending")
    assert client.post(f"/api/tasks/{tid}/cancel").status_code == 200
    assert client.post(f"/api/tasks/{tid}/cancel").status_code == 404


def test_cancel_missing_task_404(client):
    """取消不存在的任务 → 404。"""
    assert client.post("/api/tasks/99999/cancel").status_code == 404


async def test_delete_terminal_task_physically_deletes(client):
    """删除终态任务（cancelled/success/failed）：物理删除，记录从表与列表中消失。"""
    for status in ("cancelled", "success", "failed"):
        tid = await _add_task(status=status)

        r = client.delete(f"/api/tasks/{tid}")
        assert r.status_code == 200, r.text
        assert r.json()["deleted"] is True
        assert client.get(f"/api/tasks/{tid}").status_code == 404


async def test_delete_paused_task_physically_deletes(client):
    """删除已暂停的任务：物理删除（暂停任务不会被 worker 认领、无心跳、不再执行）。"""
    tid = await _add_task(status="paused")

    r = client.delete(f"/api/tasks/{tid}")
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] is True
    assert client.get(f"/api/tasks/{tid}").status_code == 404


async def test_delete_paused_waits_for_executor_ack(client):
    """执行器尚未确认暂停时不能物理删除，否则会让它变成查不到任务行的隐形长跑。"""
    tid = await _add_task(status="paused")
    async with async_session() as db:
        await db.execute(
            update(TaskQueue)
            .where(TaskQueue.id == tid)
            .values(claimed_by="worker-x", heartbeat_at=utcnow())
        )
        await db.commit()

    r = client.delete(f"/api/tasks/{tid}")
    assert r.status_code == 409, r.text
    assert "暂停收尾" in r.json()["detail"]


async def test_delete_pending_running_rejected(client):
    """删除 pending 任务 → 400，记录保留（待执行任务请走取消接口移除）。"""
    tid = await _add_task(status="pending")

    r = client.delete(f"/api/tasks/{tid}")
    assert r.status_code == 409, r.text
    assert "不能删除" in r.json()["detail"]
    assert client.get(f"/api/tasks/{tid}").status_code == 200
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "pending"


async def test_delete_live_running_rejected(client):
    """心跳新鲜（worker 正在执行）的 running 任务 → 400，记录保留。"""
    tid = await _add_task(status="running", heartbeat_at=utcnow())

    r = client.delete(f"/api/tasks/{tid}")
    assert r.status_code == 409, r.text
    assert "不能删除" in r.json()["detail"]
    assert client.get(f"/api/tasks/{tid}").status_code == 200


async def test_delete_zombie_running_task_allowed(client):
    """僵尸 running（心跳缺失 / 心跳超时，如停电、进程崩溃遗留）可删除。"""
    # 心跳缺失：视为僵尸（与 worker 僵尸重置判定一致）
    tid = await _add_task(status="running", heartbeat_at=None)
    r = client.delete(f"/api/tasks/{tid}")
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] is True
    assert client.get(f"/api/tasks/{tid}").status_code == 404

    # 心跳过期：超过 90s 阈值（如停电后任务卡在 running 一直无人刷新）
    stale = utcnow() - timedelta(seconds=120)
    tid = await _add_task(status="running", heartbeat_at=stale)
    r = client.delete(f"/api/tasks/{tid}")
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] is True
    assert client.get(f"/api/tasks/{tid}").status_code == 404


def test_delete_missing_task_404(client):
    """删除不存在的任务 → 404。"""
    assert client.delete("/api/tasks/99999").status_code == 404


# ============ 暂停 / 恢复（batch_analyze / multi_analyze / tag_network_analyze） ============


async def test_pause_batch_analyze_running(client):
    """运行中的批量分析任务可暂停（AI 标签分析核心批量路径）。"""
    tid = await _add_task(status="running", type_="batch_analyze")

    r = client.post(f"/api/tasks/{tid}/pause")
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "任务已暂停"
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "paused"
    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        assert row.status == "paused"
        assert row.paused_at is not None


async def test_pause_multi_analyze_running(client):
    """运行中的组合分析任务可暂停。"""
    tid = await _add_task(status="running", type_="multi_analyze")

    r = client.post(f"/api/tasks/{tid}/pause")
    assert r.status_code == 200, r.text
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "paused"


async def test_pause_quality_check_running(client):
    """运行中的质量审核任务可暂停（与标签分析同一套「批次边界停」语义）。"""
    tid = await _add_task(status="running", type_="quality_check")

    r = client.post(f"/api/tasks/{tid}/pause")
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "任务已暂停"
    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        assert row.status == "paused"
        assert row.paused_at is not None


async def test_resume_quality_check_back_to_pending(client):
    """恢复质量审核：放回 pending 由 worker 重新认领（执行器只查剩下的 pending 素材）。"""
    tid = await _add_task(status="paused", type_="quality_check")

    r = client.post(f"/api/tasks/{tid}/resume")
    assert r.status_code == 200, r.text
    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        assert row.status == "pending"
        assert row.claimed_by is None
        assert row.paused_at is None


async def test_pause_non_pausable_type_rejected(client):
    """暂停非可暂停类型（face_scan）→ 400，记录保持 running。"""
    tid = await _add_task(status="running", type_="face_scan")

    r = client.post(f"/api/tasks/{tid}/pause")
    assert r.status_code == 409, r.text
    assert "可暂停" in r.json()["detail"]
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "running"


def test_whitelists_match_frontend_contract():
    """锁定暂停/取消白名单内容：改这里必须同步前端（前端用例同样锁定这份清单）。

    跨语言无法共用常量，靠两侧用例把「人工对齐」变成会红的事实——否则会出现
    「界面有按钮、后端 400」或反过来的静默错位。
    """
    from app.routers.tasks import (
        _CANCELABLE_RUNNING_TYPES,
        _PAUSABLE_RUNNING_TYPES,
    )

    assert set(_PAUSABLE_RUNNING_TYPES) == {
        "tag_network_analyze",
        "batch_analyze",
        "multi_analyze",
        "quality_check",
        "f2_import",
        "vector_backfill",
    }
    assert set(_CANCELABLE_RUNNING_TYPES) == {
        "face_scan",
        "face_match",
        "tag_network_analyze",
        "f2_import",
        "batch_analyze",
        "multi_analyze",
        "quality_check",
        "vector_backfill",
        "image_gen",
        "apply_analysis",
        "garment_extract",
    }


async def test_cancel_paused_task_marks_cancelled(client):
    """已暂停的可暂停任务可直接取消（终态 cancelled），不必先恢复再取消。

    用户视角：暂停中的任务不占资源，「取消」就是不想做了——原先只能先恢复
    （重新排队跑起来）再取消，等于逼用户把不想做的任务跑一段。
    """
    tid = await _add_task(status="paused", type_="vector_backfill")

    r = client.post(f"/api/tasks/{tid}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "任务已取消"
    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        assert row.status == "cancelled"
        assert row.error == "用户手动取消"


async def test_cancel_paused_task_of_non_pausable_type_rejected(client):
    """暂停态但类型不在可暂停白名单里（脏数据）→ 400，不改状态。"""
    tid = await _add_task(status="paused", type_="face_scan")

    r = client.post(f"/api/tasks/{tid}/cancel")
    assert r.status_code == 409, r.text
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "paused"


async def test_cancel_running_vector_backfill(client):
    """运行中的向量回填可取消（全库级任务，用户必须能随时中断）。"""
    tid = await _add_task(status="running", type_="vector_backfill")

    r = client.post(f"/api/tasks/{tid}/cancel")
    assert r.status_code == 200, r.text
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "cancelled"


async def test_pause_running_vector_backfill(client):
    """运行中的向量回填可暂停（执行器每个进度检查点感知后落盘并停下）。"""
    tid = await _add_task(status="running", type_="vector_backfill")

    r = client.post(f"/api/tasks/{tid}/pause")
    assert r.status_code == 200, r.text
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "paused"


async def test_resume_paused_vector_backfill_requeues_pending(client):
    """恢复向量回填：放回 pending 由 worker 重新认领，执行器从 task.done 断点续算。"""
    tid = await _add_task(status="paused", type_="vector_backfill")
    async with async_session() as db:
        await db.execute(
            update(TaskQueue)
            .where(TaskQueue.id == tid)
            .values(claimed_by=None, heartbeat_at=None, done=25)
        )
        await db.commit()

    r = client.post(f"/api/tasks/{tid}/resume")
    assert r.status_code == 200, r.text
    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        assert row.status == "pending"
        assert row.claimed_by is None and row.heartbeat_at is None
        # done 断点必须保留：清掉就等于恢复后从头重跑（图像向量要重跑 CLIP）
        assert row.done == 25


async def test_resume_paused_waits_for_executor_ack(client):
    """暂停请求刚落库、执行器还没退出（claimed_by 未清）时不允许恢复。"""
    tid = await _add_task(status="paused", type_="batch_analyze")
    async with async_session() as db:
        await db.execute(
            update(TaskQueue)
            .where(TaskQueue.id == tid)
            .values(claimed_by="worker-x", heartbeat_at=utcnow())
        )
        await db.commit()

    r = client.post(f"/api/tasks/{tid}/resume")
    assert r.status_code == 409, r.text
    assert "暂停收尾" in r.json()["detail"]


async def test_pause_non_running_rejected(client):
    """暂停非 running 状态（pending）→ 400。"""
    tid = await _add_task(status="pending", type_="batch_analyze")

    r = client.post(f"/api/tasks/{tid}/pause")
    assert r.status_code == 409, r.text
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "pending"


async def test_resume_batch_analyze_requeues_pending(client):
    """恢复批量分析：放回 pending 并清空认领信息，供 worker 重新认领续算。"""
    tid = await _add_task(status="paused", type_="batch_analyze")

    r = client.post(f"/api/tasks/{tid}/resume")
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "任务已恢复"
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "pending"
    # 认领/心跳/暂停标记已在数据库侧清空（API 响应模型不暴露这些字段）
    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        assert row.status == "pending"
        assert row.claimed_by is None
        assert row.paused_at is None
        assert row.heartbeat_at is None


async def test_resume_multi_analyze_requeues_pending(client):
    """恢复组合分析：同样放回 pending。"""
    tid = await _add_task(status="paused", type_="multi_analyze")

    r = client.post(f"/api/tasks/{tid}/resume")
    assert r.status_code == 200, r.text
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "pending"


async def test_resume_tag_network_requeues_pending(client):
    """恢复标签网络分析：统一回 pending，由 worker 重新认领；不能置成无人执行的 running。"""
    tid = await _add_task(status="paused", type_="tag_network_analyze")

    r = client.post(f"/api/tasks/{tid}/resume")
    assert r.status_code == 200, r.text
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "pending"


async def test_resume_non_paused_rejected(client):
    """恢复非 paused 状态（running）→ 400。"""
    tid = await _add_task(status="running", type_="batch_analyze")

    r = client.post(f"/api/tasks/{tid}/resume")
    assert r.status_code == 409, r.text
    assert "可恢复" in r.json()["detail"]


async def test_pause_resume_cycle(client):
    """批量分析任务暂停 → 恢复一轮完整流转。"""
    tid = await _add_task(status="running", type_="batch_analyze")

    assert client.post(f"/api/tasks/{tid}/pause").status_code == 200
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "paused"
    assert client.post(f"/api/tasks/{tid}/resume").status_code == 200
    assert client.get(f"/api/tasks/{tid}").json()["status"] == "pending"


async def test_execute_batch_analyze_paused_early_return(client, monkeypatch):
    """执行器每批边界感知 paused 后保存进度提前返回（不覆盖为 success）。"""
    from app.services.task_runners import batch_analyze as runner

    # 建 running 的批量分析任务（2 个素材，并发 1 → 两个批次）
    async with async_session() as db:
        task = TaskQueue(
            type="batch_analyze", status="running", progress=0, total=2, done=0,
            result={"inspiration_ids": ["insp-1", "insp-2"]}, max_retries=2,
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)
        tid = task.id

    # 固定并发为 1；跳过真实素材加载
    monkeypatch.setattr(runner, "_analyze_concurrency", lambda: 1)
    async def _fake_load(db, inspiration_ids, skip_analyzed=True, exclude_inflight=None):
        return [("insp-1", ["f1.jpg"]), ("insp-2", ["f2.jpg"])], 0, 0
    monkeypatch.setattr(runner, "_load_pending_items", _fake_load)

    # 首个素材分析期间把任务标记为 paused（模拟用户点了暂停）
    flipped = False

    async def _fake_analyze_one(sem, inspiration_id, frames):
        nonlocal flipped
        if not flipped:
            flipped = True
            async with async_session() as s:
                await s.execute(
                    update(TaskQueue).where(TaskQueue.id == tid).values(status="paused")
                )
                await s.commit()
        return inspiration_id, True, None, False

    monkeypatch.setattr(runner, "_analyze_one", _fake_analyze_one)

    async with async_session() as db:
        task = await db.get(TaskQueue, tid)
        await runner.execute_batch_analyze(db, task)

        # 提前返回：状态保持 paused、进度停留在第一批次边界（50）、
        # 未覆盖 success 完成态
        assert task.status == "paused"
        assert task.done == 1
        assert task.progress == 50
        # 执行器在批次前已把可观测字段并入 result（保留原始载荷，供暂停后查看跳过口径）
        assert task.result["inspiration_ids"] == ["insp-1", "insp-2"]
        assert task.result["total_requested"] == 2
        assert task.result["skipped_by_inflight"] == 0

    # 数据库侧同样保持 paused 与断点进度
    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        assert row.status == "paused"
        assert row.done == 1
        assert row.progress == 50


async def test_execute_batch_analyze_returns_when_status_changed_to_pending(client, monkeypatch):
    """暂停后快速恢复的竞态窗口（pause→resume 后状态为 pending）：执行器批边界
    发现状态不再是 running 也必须提前返回，不能继续跑完全部——否则出现「任务在跑
    但状态是 pending、UI 无暂停按钮、pause 接口又拒绝」的卡死表现。"""
    from app.services.task_runners import batch_analyze as runner

    # 建 running 的批量分析任务（2 个素材，并发 1 → 两个批次）
    async with async_session() as db:
        task = TaskQueue(
            type="batch_analyze", status="running", progress=0, total=2, done=0,
            result={"inspiration_ids": ["insp-1", "insp-2"]}, max_retries=2,
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)
        tid = task.id

    # 固定并发为 1；跳过真实素材加载
    monkeypatch.setattr(runner, "_analyze_concurrency", lambda: 1)
    async def _fake_load(db, inspiration_ids, skip_analyzed=True, exclude_inflight=None):
        return [("insp-1", ["f1.jpg"]), ("insp-2", ["f2.jpg"])], 0, 0
    monkeypatch.setattr(runner, "_load_pending_items", _fake_load)

    # 首个素材分析期间把任务状态改为 pending（模拟 pause 后 worker 尚未感知
    # paused 时用户就点了恢复 → resume 接口把状态放回 pending）
    flipped = False

    async def _fake_analyze_one(sem, inspiration_id, frames):
        nonlocal flipped
        if not flipped:
            flipped = True
            async with async_session() as s:
                await s.execute(
                    update(TaskQueue).where(TaskQueue.id == tid).values(
                        status="pending", claimed_by=None
                    )
                )
                await s.commit()
        return inspiration_id, True, None, False

    monkeypatch.setattr(runner, "_analyze_one", _fake_analyze_one)

    async with async_session() as db:
        task = await db.get(TaskQueue, tid)
        await runner.execute_batch_analyze(db, task)

        # 提前返回：状态保持 pending（由 worker 重新认领续算）、进度停留在
        # 第一批次边界（50）、未覆盖 success 完成态、result 保留原始载荷与观测字段
        assert task.status == "pending"
        assert task.done == 1
        assert task.progress == 50
        assert task.result["inspiration_ids"] == ["insp-1", "insp-2"]
        assert task.result["total_requested"] == 2
        assert task.result["skipped_by_inflight"] == 0

    # 数据库侧同样保持 pending 与断点进度
    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        assert row.status == "pending"
        assert row.done == 1
        assert row.progress == 50


async def test_load_pending_items_defers_video_keyframes(client, upload, monkeypatch):
    """加载阶段不为视频抽帧（懒抽帧）：帧列表返回 None，ffmpeg 留到分析批次再跑。

    回归背景：原先加载阶段对全部视频逐个抽关键帧，实测 1753 个视频要一小时上下，
    这段时间进度恒为 0%、一条分析日志都不写、取消与暂停都无从生效——用户看到的
    就是「跑了十几分钟没有任何产出且停不掉」。
    """
    from app.models.inspiration import Inspiration
    from app.services.task_runners import batch_analyze as runner

    img_id = upload().json()["id"]
    vid_id = upload().json()["id"]
    async with async_session() as db:
        await db.execute(
            update(Inspiration).where(Inspiration.id == vid_id).values(media_type="video")
        )
        await db.commit()

    extracted: list[str] = []

    async def _spy(db_, iid, fp, mt):
        extracted.append(iid)
        return ["keyframes/x/frame_001.jpg"]

    monkeypatch.setattr(runner, "_resolve_analysis_frames", _spy)

    async with async_session() as db:
        items, already, unavailable = await runner._load_pending_items(db, [img_id, vid_id])

    assert extracted == []  # 加载阶段一次抽帧都不做
    assert already == 0
    assert unavailable == 0
    frames_by_id = dict(items)
    assert len(frames_by_id[img_id] or []) == 1  # 图片：分析源就是原图
    assert frames_by_id[vid_id] is None  # 视频：登记为待抽帧


async def test_execute_batch_analyze_resolves_video_frames_lazily(client, monkeypatch):
    """执行器在视频进入分析批次时才抽帧，并把抽到的帧交给分析函数。"""
    from app.services.task_runners import batch_analyze as runner

    async with async_session() as db:
        task = TaskQueue(
            type="batch_analyze", status="running", progress=0, total=1, done=0,
            result={"inspiration_ids": ["vid-1"]}, max_retries=2,
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)
        tid = task.id

    monkeypatch.setattr(runner, "_analyze_concurrency", lambda: 1)

    async def _fake_load(db, inspiration_ids, skip_analyzed=True, exclude_inflight=None):
        return [("vid-1", None)], 0, 0  # 视频：加载阶段帧列表为 None

    monkeypatch.setattr(runner, "_load_pending_items", _fake_load)

    async def _fake_resolve(db, iid):
        assert iid == "vid-1"
        return ["keyframes/vid-1/frame_001.jpg"]

    monkeypatch.setattr(runner, "_resolve_frames_for", _fake_resolve)

    seen: list[list[str]] = []

    async def _fake_analyze_one(sem, iid, frames):
        seen.append(frames)
        return iid, True, None, False

    monkeypatch.setattr(runner, "_analyze_one", _fake_analyze_one)

    async with async_session() as db:
        task = await db.get(TaskQueue, tid)
        await runner.execute_batch_analyze(db, task)
        assert task.progress == 100
        assert task.result["success_count"] == 1
        assert task.result["unavailable"] == 0

    assert seen == [["keyframes/vid-1/frame_001.jpg"]]


async def test_execute_batch_analyze_counts_unavailable_video(client, monkeypatch):
    """抽帧失败的视频计入 unavailable 并跳过：不算分析失败，也不误报「全部失败」。"""
    from app.services.task_runners import batch_analyze as runner

    async with async_session() as db:
        task = TaskQueue(
            type="batch_analyze", status="running", progress=0, total=1, done=0,
            result={"inspiration_ids": ["vid-bad"]}, max_retries=2,
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)
        tid = task.id

    monkeypatch.setattr(runner, "_analyze_concurrency", lambda: 1)

    async def _fake_load(db, inspiration_ids, skip_analyzed=True, exclude_inflight=None):
        return [("vid-bad", None)], 0, 0

    monkeypatch.setattr(runner, "_load_pending_items", _fake_load)

    async def _fake_resolve(db, iid):
        return []  # ffmpeg 无帧产出

    monkeypatch.setattr(runner, "_resolve_frames_for", _fake_resolve)

    async def _fake_analyze_one(sem, iid, frames):  # pragma: no cover - 不应被调用
        raise AssertionError("分析源不可用的素材不应进入分析")

    monkeypatch.setattr(runner, "_analyze_one", _fake_analyze_one)

    async with async_session() as db:
        task = await db.get(TaskQueue, tid)
        await runner.execute_batch_analyze(db, task)
        # 全部素材都不可用时不再抛「全部失败」（failed_items 为空，此前会越界）
        assert task.progress == 100
        assert task.result["unavailable"] == 1
        assert task.result["success_count"] == 0
        assert task.result["failed_count"] == 0


# ============ 任务中心统一列表（服务端聚合 queue + scraper） ============


async def test_unified_merges_paginates_and_sorts_running_first(client):
    """跨两张表合并排序 + 分页：running 最前，其次 paused，其余终态最新在前；分页不重不漏。"""
    base = utcnow()
    paused_old = await _add_task(
        status="paused", type_="batch_analyze", created_at=base - timedelta(minutes=10)
    )
    queue_new = await _add_task(
        status="running", type_="quality_check", created_at=base
    )
    scraper_old = await _add_scraper_task(
        status="failed",
        created_at=base - timedelta(minutes=5),
        items_found=7,
        items_added=3,
    )
    scraper_new = await _add_scraper_task(
        status="completed",
        platform="xiaohongshu",
        created_at=base + timedelta(minutes=1),
    )

    page1 = client.get("/api/tasks/unified", params={"page": 1, "size": 2}).json()
    assert page1["total"] == 4
    assert page1["page"] == 1 and page1["size"] == 2
    assert page1["has_active"] is True
    assert page1["has_failed_scraper"] is True
    assert [(i["source"], i["id"]) for i in page1["items"]] == [
        ("queue", queue_new),
        ("queue", paused_old),
    ]
    assert page1["items"][0]["status"] == "running"
    assert page1["items"][1]["status"] == "paused"
    assert page1["items"][1]["claimed_by"] is None

    page2 = client.get("/api/tasks/unified", params={"page": 2, "size": 2}).json()
    assert page2["total"] == 4
    assert [(i["source"], i["id"]) for i in page2["items"]] == [
        ("scraper", scraper_new),
        ("scraper", scraper_old),
    ]
    assert page2["items"][0]["status"] == "completed"  # 采集任务保留原始状态值
    assert page2["items"][0]["platform"] == "xiaohongshu"
    assert page2["items"][1]["items_found"] == 7
    assert page2["items"][1]["items_added"] == 3
    all_items = page1["items"] + page2["items"]
    assert len({(i["source"], i["id"]) for i in all_items}) == 4


async def test_unified_pending_sorted_chronologically_across_sources(client):
    """跨队列/采集两表的排队中任务按创建时间正序，运行中仍在它们之前。"""
    base = utcnow()
    pending_queue = await _add_task(
        status="pending", created_at=base - timedelta(minutes=4)
    )
    pending_scraper = await _add_scraper_task(
        status="pending", created_at=base - timedelta(minutes=2)
    )
    pending_queue_new = await _add_task(
        status="pending", created_at=base - timedelta(minutes=3)
    )
    running_old = await _add_task(
        status="running", created_at=base - timedelta(minutes=9)
    )

    data = client.get("/api/tasks/unified", params={"page": 1, "size": 10}).json()
    assert [(i["source"], i["id"]) for i in data["items"]] == [
        ("queue", running_old),
        ("queue", pending_queue),
        ("queue", pending_queue_new),
        ("scraper", pending_scraper),
    ]


async def test_unified_status_filter_normalizes_scraper_completed(client):
    """status=success 同时匹配 scraper completed；failed 等按归一化口径匹配。"""
    q_success = await _add_task(status="success", type_="batch_analyze")
    q_failed = await _add_task(status="failed", type_="batch_analyze")
    s_completed = await _add_scraper_task(status="completed")
    s_failed = await _add_scraper_task(status="failed")

    success = client.get("/api/tasks/unified", params={"status": "success"}).json()
    assert success["total"] == 2
    assert {(i["source"], i["id"]) for i in success["items"]} == {
        ("queue", q_success),
        ("scraper", s_completed),
    }

    failed = client.get("/api/tasks/unified", params={"status": "failed"}).json()
    assert failed["total"] == 2
    assert {(i["source"], i["id"]) for i in failed["items"]} == {
        ("queue", q_failed),
        ("scraper", s_failed),
    }

    pending = client.get("/api/tasks/unified", params={"status": "pending"}).json()
    assert pending["total"] == 0
    assert pending["items"] == []


async def test_unified_type_filter_scraper_only_and_queue_type(client):
    """type=scraper 只匹配采集任务；其它 type 只匹配队列任务类型。"""
    q_batch = await _add_task(type_="batch_analyze", status="success")
    await _add_task(type_="deduplicate", status="success")
    s_completed = await _add_scraper_task(status="completed")

    scraper_only = client.get("/api/tasks/unified", params={"type": "scraper"}).json()
    assert scraper_only["total"] == 1
    assert [(i["source"], i["id"]) for i in scraper_only["items"]] == [
        ("scraper", s_completed)
    ]

    batch_only = client.get(
        "/api/tasks/unified", params={"type": "batch_analyze"}
    ).json()
    assert batch_only["total"] == 1
    assert [(i["source"], i["id"]) for i in batch_only["items"]] == [
        ("queue", q_batch)
    ]

    # 类型 + 状态组合：scraper 只有 completed，不匹配 failed
    combo = client.get(
        "/api/tasks/unified", params={"type": "scraper", "status": "failed"}
    ).json()
    assert combo["total"] == 0
    assert combo["items"] == []


async def test_unified_has_active_and_failed_scraper_are_global_flags(client):
    """has_active/has_failed_scraper 是全局标记：不随 status/type 筛选变化。"""
    await _add_task(status="success")
    failed_scraper = await _add_scraper_task(status="failed")

    data = client.get("/api/tasks/unified").json()
    assert data["total"] == 2
    assert data["has_active"] is False
    assert data["has_failed_scraper"] is True

    await _add_task(status="pending")
    filtered = client.get("/api/tasks/unified", params={"status": "failed"}).json()
    assert filtered["total"] == 1
    assert [(i["source"], i["id"]) for i in filtered["items"]] == [
        ("scraper", failed_scraper)
    ]
    assert filtered["has_active"] is True  # 排队中的队列任务仍让全局 active 为真
    assert filtered["has_failed_scraper"] is True


async def test_unified_has_active_includes_running_scraper(client):
    """采集任务 pending/running 同样让 has_active 为真（前端轮询依赖它）。"""
    await _add_scraper_task(status="running")
    data = client.get("/api/tasks/unified").json()
    assert data["has_active"] is True
    assert data["has_failed_scraper"] is False


async def test_unified_has_active_uses_nonterminal_nonpaused_semantics(client):
    """has_active 与前端 isActiveStatus 同口径：非终态且非 paused（含采集侧未来活动态）。"""
    await _add_scraper_task(status="queued")
    data = client.get("/api/tasks/unified").json()
    assert data["has_active"] is True

    # paused 不算活动；采集任务的 completed 归一化为 success（终态），同样不算活动
    async with async_session() as db:
        await db.execute(update(ScraperTask).values(status="paused"))
        await db.commit()
    assert client.get("/api/tasks/unified").json()["has_active"] is False

    async with async_session() as db:
        await db.execute(update(ScraperTask).values(status="completed"))
        await db.commit()
    assert client.get("/api/tasks/unified").json()["has_active"] is False


async def test_unified_items_expose_claimed_by_and_result_summary(client):
    """队列条目走轻量列 + result_summary，并暴露 claimed_by（paused 收尾禁用恢复/删除）。"""
    tid = await _add_task(
        status="paused",
        type_="batch_analyze",
        claimed_by="worker-x",
        heartbeat_at=utcnow(),
    )
    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        row.result = {"success_count": 3, "failed_count": 1}
        await db.commit()

    data = client.get("/api/tasks/unified").json()
    assert len(data["items"]) == 1
    item = data["items"][0]
    assert item["source"] == "queue"
    assert item["claimed_by"] == "worker-x"
    assert item["result"] == {"success_count": 3, "failed_count": 1}
    assert {
        "id",
        "type",
        "status",
        "progress",
        "total",
        "done",
        "result",
        "error",
        "retry_count",
        "max_retries",
        "next_retry_at",
        "created_at",
        "updated_at",
    } <= set(item)

    # /api/tasks 列表与详情同样暴露 claimed_by
    detail = client.get(f"/api/tasks/{tid}").json()
    assert detail["claimed_by"] == "worker-x"
    listed = client.get("/api/tasks").json()["items"]
    assert next(t for t in listed if t["id"] == tid)["claimed_by"] == "worker-x"


def test_unified_route_is_not_shadowed_by_task_id(client):
    """静态路径 /tasks/unified 必须注册在 /tasks/{task_id} 之前，否则会被当成 id 解析。"""
    r = client.get("/api/tasks/unified")
    assert r.status_code == 200, r.text
    assert "items" in r.json()


def test_unified_rejects_unknown_status(client):
    """status 走归一化枚举：completed 不是前端筛选值（应传 success），返回 422。"""
    r = client.get("/api/tasks/unified", params={"status": "completed"})
    assert r.status_code == 422, r.text


async def test_unified_and_list_treat_empty_status_type_as_no_filter(client):
    """/tasks/unified?status=&type= 的空串等价于不筛选（前端拼接空参数不会 422）。"""
    await _add_task(status="success")
    await _add_scraper_task(status="completed")

    unified = client.get(
        "/api/tasks/unified", params={"page": 1, "size": 20, "status": "", "type": ""}
    )
    assert unified.status_code == 200, unified.text
    assert unified.json()["total"] == 2
    assert len(unified.json()["items"]) == 2

    listed = client.get("/api/tasks", params={"status": "", "type": ""})
    assert listed.status_code == 200, listed.text
    assert listed.json()["total"] == 1


# ============ paused+claimed_by 僵尸：worker 回收后恢复/删除可用 ============


async def test_paused_claimed_zombie_recovered_then_resume_allowed(client):
    """worker 崩溃遗留 paused+claimed_by：清扫前 409，心跳超时回收后可恢复。"""
    from app.worker import _reset_stale_tasks

    stale = utcnow() - timedelta(seconds=600)
    tid = await _add_task(
        status="paused",
        type_="batch_analyze",
        claimed_by="worker-dead",
        heartbeat_at=stale,
    )

    assert client.post(f"/api/tasks/{tid}/resume").status_code == 409
    assert client.delete(f"/api/tasks/{tid}").status_code == 409

    await _reset_stale_tasks()

    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        assert row.status == "paused"  # 回收只清认领，不改状态
        assert row.claimed_by is None
        assert row.heartbeat_at is None

    r = client.post(f"/api/tasks/{tid}/resume")
    assert r.status_code == 200, r.text
    detail = client.get(f"/api/tasks/{tid}").json()
    assert detail["status"] == "pending"
    assert detail["claimed_by"] is None


async def test_paused_claimed_zombie_recovered_then_delete_allowed(client):
    """worker 崩溃遗留 paused+claimed_by：清扫前 409，心跳超时回收后可删除。"""
    from app.worker import _reset_stale_tasks

    stale = utcnow() - timedelta(seconds=600)
    tid = await _add_task(
        status="paused",
        type_="batch_analyze",
        claimed_by="worker-dead",
        heartbeat_at=stale,
    )

    assert client.delete(f"/api/tasks/{tid}").status_code == 409
    await _reset_stale_tasks()

    r = client.delete(f"/api/tasks/{tid}")
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] is True
    assert client.get(f"/api/tasks/{tid}").status_code == 404


async def test_paused_claim_with_fresh_heartbeat_survives_sweep_and_stays_409(client):
    """正常收尾窗口（心跳未过期）的 paused+claimed_by 不能被清扫误清，仍返回 409。"""
    from app.worker import _reset_stale_tasks

    tid = await _add_task(
        status="paused",
        type_="batch_analyze",
        claimed_by="worker-live",
        heartbeat_at=utcnow(),
    )

    await _reset_stale_tasks()

    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        assert row.claimed_by == "worker-live"
        assert row.heartbeat_at is not None
    assert client.post(f"/api/tasks/{tid}/resume").status_code == 409
    assert client.delete(f"/api/tasks/{tid}").status_code == 409
