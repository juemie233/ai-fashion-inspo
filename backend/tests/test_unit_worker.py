"""worker 主循环与任务生命周期（app/worker.py）的测试。

worker 决定「任务能不能被正确执行、卡住能不能被回收、失败该重试还是判死」。
它没有 HTTP 入口，坏了就是**全局**故障，所以下面每条都对应一次真实踩坑：

1. **认领的原子性与互斥**：多 worker 下同一任务不能被执行两次；重负载任务
   （GPU_EXCLUSIVE_TASK_TYPES）在组内已有 running 时不能被认领，但要允许先去干
   不吃 GPU 的活（否则整队列陪着等）。
2. **失败的两条路**：可恢复错误（Ollama 宕机/超时）→ 退避重试回 pending 且
   `retry_count+1`；永久错误（图片损坏/未知类型）→ 直接 failed。分错方向要么
   无限重试、要么一次抖动就判死。
3. **崩溃恢复**：心跳超时的遗留 running 任务要回 pending 并把这次崩溃计一次重试；
   重试已用尽的直接判 failed，否则「必崩的任务」会在每次重启时被重跑，永远跑不完。
4. **外部状态不被覆盖**：执行期间被改成 cancelled/paused 的任务，`_run_task`
   不能再改写成 success。
5. **失败处理前必须 rollback**：handle 中途 flush 的半成品（日志/复核记录）不能
   跟着「任务失败」一起落库，否则下游统计读到假数据。

任务执行器（TASK_HANDLERS）用替身，这里只验 worker 自己的状态机。
"""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.database import async_session
from app.models.service_heartbeat import ServiceHeartbeat
from app.models.task import TaskQueue
from app.models.task_run_log import TaskRunLog
from app.services.task_runners.common import PermanentTaskError, RecoverableTaskError
from app.worker import (
    _claim_next_task,
    _commit_with_retry,
    _shutdown_release_tasks,
    _reload_for_failure,
    _reset_stale_tasks,
    _run_task,
    _run_task_safe,
    _worker_loop,
    _write_heartbeat_sync,
)
from sqlalchemy.exc import OperationalError

from app.utils.time import utcnow


async def _task(
    *,
    type_: str = "batch_analyze",
    status: str = "pending",
    priority: int = 0,
    retry_count: int = 0,
    max_retries: int = 2,
    claimed_by: str | None = None,
    heartbeat_at=None,
    next_retry_at=None,
) -> int:
    async with async_session() as db:
        t = TaskQueue(
            type=type_,
            status=status,
            priority=priority,
            progress=0,
            total=1,
            done=0,
            retry_count=retry_count,
            max_retries=max_retries,
            claimed_by=claimed_by,
            heartbeat_at=heartbeat_at,
            next_retry_at=next_retry_at,
            result={},
        )
        db.add(t)
        await db.commit()
        return t.id


async def _get(task_id: int) -> TaskQueue:
    async with async_session() as db:
        return await db.get(TaskQueue, task_id)


@pytest.fixture(autouse=True)
def _no_broadcast(monkeypatch):
    """广播是安全入口，但测试里没必要真的碰 WS。"""
    import app.worker as w

    async def _noop(task, event, **kwargs):
        return None

    monkeypatch.setattr(w, "_broadcast_task_event", _noop)


# ── 认领 ──


async def test_claim_takes_pending_task_and_marks_running():
    tid = await _task()

    claimed = await _claim_next_task("w1")

    assert claimed == tid
    row = await _get(tid)
    assert row.status == "running"
    assert row.claimed_by == "w1"
    assert row.heartbeat_at is not None


async def test_claim_returns_none_when_empty():
    assert await _claim_next_task("w1") is None


async def test_claim_honours_priority_then_fifo():
    """priority 大的先跑，同优先级按 id 升序（FIFO）。

    这里用「不吃 GPU」的任务类型——batch_analyze 在互斥组里，连续认领会互相挡住
    （互斥行为由 test_claim_blocks_second_gpu_task_while_one_runs 单独验证）。
    """
    low = await _task(type_="deduplicate", priority=0)
    high = await _task(type_="deduplicate", priority=5)

    assert await _claim_next_task("w1") == high
    assert await _claim_next_task("w1") == low


async def test_claim_skips_task_waiting_for_retry_backoff():
    """退避中的任务（next_retry_at 未到）不能被提前认领，否则退避形同虚设。"""
    tid = await _task(next_retry_at=utcnow() + timedelta(seconds=60))

    assert await _claim_next_task("w1") is None
    row = await _get(tid)
    assert row.status == "pending"


async def test_claim_allows_task_whose_backoff_expired():
    tid = await _task(next_retry_at=utcnow() - timedelta(seconds=1))
    assert await _claim_next_task("w1") == tid


async def test_claim_blocks_second_gpu_task_while_one_runs():
    """GPU 互斥：组内已有 running 时不再认领同类任务（避免两个重负载抢显存）。"""
    await _task(type_="image_gen", status="running", claimed_by="other")

    blocked = await _task(type_="batch_analyze")
    light = await _task(type_="deduplicate")  # 不吃 GPU

    # 只应认领不吃 GPU 的那个
    assert await _claim_next_task("w1") == light
    assert (await _get(blocked)).status == "pending"


async def test_claim_takes_gpu_task_when_group_idle():
    tid = await _task(type_="image_gen")
    assert await _claim_next_task("w1") == tid


async def test_claim_is_atomic_against_concurrent_update():
    """查询到认领之间的竞争：状态已被别人改走时（rowcount=0）返回 None，不误报成功。"""
    tid = await _task()
    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        row.status = "running"  # 模拟另一个 worker 抢先
        row.claimed_by = "other"
        await db.commit()

    assert await _claim_next_task("w1") is None


# ── 执行：成功 / 重试 / 失败 ──


@pytest.fixture
def handlers(monkeypatch):
    """替换 TASK_HANDLERS：每个用例按需设定 handler 行为。"""
    import app.worker as w

    calls: list[str] = []
    store: dict = {}

    def _install(fn):
        store["fn"] = fn
        monkeypatch.setitem(w.TASK_HANDLERS, "batch_analyze", fn)

        async def _handler(db, task):
            calls.append(task.type)
            return await fn(db, task)

        monkeypatch.setitem(w.TASK_HANDLERS, "batch_analyze", _handler)
        return calls

    return _install


async def test_run_task_success_sets_progress_100(handlers):
    async def _ok(db, task):
        return None

    handlers(_ok)
    tid = await _task(status="running", claimed_by="w1")

    await _run_task(tid)

    row = await _get(tid)
    assert row.status == "success"
    assert row.progress == 100
    assert row.error is None


async def test_run_task_recoverable_error_schedules_retry(handlers):
    """可恢复错误 → 回 pending + retry_count+1 + 设置退避时间（不是失败终态）。"""
    async def _recoverable(db, task):
        raise RecoverableTaskError("Ollama 宕机")

    handlers(_recoverable)
    tid = await _task(status="running", claimed_by="w1", retry_count=0)

    await _run_task(tid)

    row = await _get(tid)
    assert row.status == "pending"
    assert row.retry_count == 1
    assert row.next_retry_at is not None
    assert "Ollama" in (row.error or "")


async def test_run_task_permanent_error_marks_failed(handlers):
    async def _permanent(db, task):
        raise PermanentTaskError("图片损坏")

    handlers(_permanent)
    tid = await _task(status="running", claimed_by="w1")

    await _run_task(tid)

    row = await _get(tid)
    assert row.status == "failed"
    assert row.next_retry_at is None
    assert "图片损坏" in (row.error or "")


async def test_run_task_unknown_type_is_permanent_failure():
    """未知任务类型属永久错误：重试也不会变好。"""
    tid = await _task(status="running", claimed_by="w1", type_="不存在的类型")

    await _run_task(tid)

    row = await _get(tid)
    assert row.status == "failed"
    assert "未知任务类型" in (row.error or "")


async def test_run_task_generic_error_classified_by_message(handlers):
    """非预期异常按消息判定：含「超时」这类可恢复特征 → 重试；否则判失败。"""
    async def _timeout(db, task):
        raise RuntimeError("AI 模型响应超时 (30 秒)")

    handlers(_timeout)
    tid = await _task(status="running", claimed_by="w1")

    await _run_task(tid)

    assert (await _get(tid)).status == "pending"


async def test_run_task_does_not_override_external_cancel(handlers):
    """执行期间被取消：不能改写成 success（否则用户取消完还是绿的）。"""
    async def _cancel_during(db, task):
        row = await db.get(TaskQueue, task.id)
        row.status = "cancelled"
        await db.commit()

    handlers(_cancel_during)
    tid = await _task(status="running", claimed_by="w1")

    await _run_task(tid)

    row = await _get(tid)
    assert row.status == "cancelled"
    assert row.progress != 100


async def test_run_task_missing_task_is_noop():
    await _run_task(999999)  # 不应抛错


async def test_run_task_rolls_back_partial_writes_on_failure(handlers):
    """失败前 handler 已 flush 的半成品必须回滚——否则「任务失败但日志显示处理过」。"""
    from app.models.inspiration import AIAnalysisLog

    async def _write_then_fail(db, task):
        db.add(
            AIAnalysisLog(
                inspiration_id="半成品", model_name="m", log_type="analysis", error=None
            )
        )
        await db.flush()  # 已写入事务但未提交
        raise PermanentTaskError("崩了")

    handlers(_write_then_fail)
    tid = await _task(status="running", claimed_by="w1")

    await _run_task(tid)

    async with async_session() as db:
        rows = (
            await db.execute(
                select(AIAnalysisLog).where(AIAnalysisLog.inspiration_id == "半成品")
            )
        ).scalars().all()
    assert rows == []
    assert (await _get(tid)).status == "failed"


async def test_reload_for_failure_returns_none_when_task_deleted(handlers):
    """任务在失败处理前被删除（404 清理）：返回 None，调用方安全跳过终态写入。"""
    async with async_session() as db:
        db.add(TaskQueue(id=424242, type="batch_analyze", status="running", total=1, done=0))
        await db.commit()
        await db.delete(await db.get(TaskQueue, 424242))
        await db.commit()

        assert await _reload_for_failure(db, 424242) is None


async def test_run_task_safe_swallows_exceptions():
    """并发槽位里的执行协程异常不能冒泡（否则主循环崩、worker 退出）。"""
    import app.worker as w

    async def _boom(_tid):
        raise RuntimeError("handler 炸了")

    original = w._run_task
    w._run_task = _boom
    try:
        await _run_task_safe(1)  # 不应抛出
    finally:
        w._run_task = original


async def test_run_task_safe_reraises_cancelled():
    import app.worker as w

    async def _cancelled(_tid):
        raise asyncio.CancelledError()

    original = w._run_task
    w._run_task = _cancelled
    try:
        with pytest.raises(asyncio.CancelledError):
            await _run_task_safe(1)
    finally:
        w._run_task = original


# ── 崩溃恢复（心跳租约）──


async def test_reset_stale_requeues_task_and_counts_retry():
    old = utcnow() - timedelta(seconds=600)
    tid = await _task(status="running", claimed_by="dead", heartbeat_at=old, retry_count=0)

    await _reset_stale_tasks()

    row = await _get(tid)
    assert row.status == "pending"
    assert row.retry_count == 1  # 崩溃也算一次尝试
    assert row.claimed_by is None
    assert "心跳超时" in (row.error or "")


async def test_reset_stale_marks_failed_when_retries_exhausted():
    """重试已用尽的遗留任务直接判失败——否则每次重启都重跑，永远跑不完。"""
    old = utcnow() - timedelta(seconds=600)
    tid = await _task(
        status="running",
        claimed_by="dead",
        heartbeat_at=old,
        retry_count=2,
        max_retries=2,
    )

    await _reset_stale_tasks()

    row = await _get(tid)
    assert row.status == "failed"
    assert "重试次数已用尽" in (row.error or "")


async def test_reset_stale_keeps_live_worker_tasks():
    """存活 worker 正在跑（心跳新鲜）的任务不能被重置，否则多 worker 部署会互相打断。"""
    tid = await _task(status="running", claimed_by="alive", heartbeat_at=utcnow())

    await _reset_stale_tasks()

    row = await _get(tid)
    assert row.status == "running"
    assert row.claimed_by == "alive"


async def test_reset_stale_cleans_zombie_worker_heartbeats():
    """已死实例的心跳行要清掉，否则表无限膨胀、健康检查也可能误判。"""
    old = utcnow() - timedelta(seconds=600)
    async with async_session() as db:
        db.add(
            ServiceHeartbeat(
                service_id="dead-worker",
                service_type="worker",
                pid=1,
                started_at=old,
                last_heartbeat_at=old,
            )
        )
        await db.commit()

    await _reset_stale_tasks()

    async with async_session() as db:
        assert await db.get(ServiceHeartbeat, "dead-worker") is None


# ── 心跳 ──


async def test_write_heartbeat_sync_upserts_and_refreshes_claimed_tasks():
    import sqlite3

    from app.config import settings

    tid = await _task(status="running", claimed_by="w1", heartbeat_at=None)
    conn = sqlite3.connect(str(settings.db_file_path))
    try:
        _write_heartbeat_sync("w1", conn)
    finally:
        conn.close()

    async with async_session() as db:
        hb = await db.get(ServiceHeartbeat, "w1")
    assert hb is not None and hb.service_type == "worker"
    assert hb.last_heartbeat_at is not None
    assert (await _get(tid)).heartbeat_at is not None


async def test_write_heartbeat_sync_leaves_other_workers_tasks_alone():
    import sqlite3

    from app.config import settings

    tid = await _task(status="running", claimed_by="other", heartbeat_at=None)
    conn = sqlite3.connect(str(settings.db_file_path))
    try:
        _write_heartbeat_sync("w1", conn)
    finally:
        conn.close()

    assert (await _get(tid)).heartbeat_at is None


# ── 主循环 ──


async def test_worker_loop_claims_until_empty_then_sleeps(monkeypatch):
    """主循环：认领并派生执行协程；队列空时不再认领（不会空转打满 CPU）。"""
    import app.worker as w

    claims = {"n": 0}

    async def _claim(_worker_id):
        claims["n"] += 1
        return claims["n"] if claims["n"] <= 2 else None

    ran: list[int] = []

    async def _run(tid, worker_id=None):
        ran.append(tid)

    real_sleep = asyncio.sleep
    rounds = {"n": 0}

    async def _fast_sleep(_s):
        rounds["n"] += 1
        if rounds["n"] > 2:
            raise asyncio.CancelledError()  # 跑完两轮后退出循环
        await real_sleep(0)

    monkeypatch.setattr(w, "_claim_next_task", _claim)
    monkeypatch.setattr(w, "_run_task_safe", _run)
    monkeypatch.setattr(w, "_reset_stale_tasks", _claim_none)
    monkeypatch.setattr(
        w,
        "settings",
        type("S", (), {"worker_concurrency": 4, "task_stall_timeout_seconds": 0})(),
    )
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)
    try:
        with pytest.raises(asyncio.CancelledError):
            await _worker_loop("w1")
    finally:
        monkeypatch.setattr(asyncio, "sleep", real_sleep)

    await real_sleep(0.01)  # 让派生的执行协程跑完
    assert sorted(ran) == [1, 2]


async def _claim_none(*_args, **_kwargs):
    return None


# ── 剩余边界：并发写锁、回滚失败、任务被删、心跳循环、启动兜底 ──


async def test_claim_silently_skips_when_database_locked(monkeypatch):
    """多 worker 竞争写锁时 SQLite 报 database is locked：静默跳过本轮，不记错误噪音。"""
    from sqlalchemy.exc import OperationalError

    import app.worker as w

    await _task()  # 有可认领任务，才会走到 UPDATE

    state = {"n": 0}

    async with async_session() as db:
        original = db.execute

        async def _locked(*args, **kwargs):
            state["n"] += 1
            if state["n"] >= 2:  # 第 1 次是 SELECT，第 2 次是原子认领 UPDATE
                raise OperationalError("UPDATE", {}, Exception("database is locked"))
            return await original(*args, **kwargs)

        db.execute = _locked  # type: ignore[method-assign]
        try:
            monkeypatch.setattr(w, "async_session", lambda: _Ctx(db))
            assert await _claim_next_task("w1") is None
        finally:
            db.execute = original  # type: ignore[method-assign]


class _Ctx:
    """把已打开的会话包成 async context manager。"""

    def __init__(self, db):
        self._db = db

    async def __aenter__(self):
        return self._db

    async def __aexit__(self, *args):
        return False


async def test_reload_for_failure_survives_rollback_error(handlers):
    """rollback 本身失败也不能掩盖原始异常：仍要能拿到任务行去写终态。"""
    tid = await _task(status="running", claimed_by="w1")

    async with async_session() as db:
        async def _boom():
            raise RuntimeError("连接已断")

        db.rollback = _boom  # type: ignore[method-assign]
        fresh = await _reload_for_failure(db, tid)

    assert fresh is not None and fresh.id == tid


async def test_run_task_skips_terminal_write_when_task_vanished(handlers, monkeypatch):
    """任务在失败处理前被删除：不能抛错（否则执行协程崩、槽位丢失）。"""
    import app.worker as w

    async def _fail(db, task):
        raise PermanentTaskError("崩了")

    handlers(_fail)
    tid = await _task(status="running", claimed_by="w1")

    async def _gone(db, task_id):
        return None

    monkeypatch.setattr(w, "_reload_for_failure", _gone)
    await _run_task(tid)  # 不应抛错


async def test_flush_pending_backfills_on_startup_enqueues(monkeypatch):
    """启动兜底：把攒批队列里的遗留待回填素材一次性入队。"""
    import app.services.task_runners.vector_backfill as vb
    import app.worker as w

    purged: list[bool] = []

    async def _purge(db):
        purged.append(True)

    class _Task:
        id = 7
        total = 3

    async def _flush(db, force=False):
        assert force is True
        return _Task()

    monkeypatch.setattr(vb, "purge_small_backfill_tasks", _purge)
    monkeypatch.setattr(vb, "flush_pending_vector_backfills", _flush)

    await w._flush_pending_backfills_on_startup()

    assert purged == [True]


async def test_flush_pending_backfills_errors_do_not_block_startup(monkeypatch):
    """清理/回填失败只记日志，不能拦住 worker 启动。"""
    import app.services.task_runners.vector_backfill as vb
    import app.worker as w

    async def _boom(db):
        raise RuntimeError("表被锁")

    monkeypatch.setattr(vb, "purge_small_backfill_tasks", _boom)

    await w._flush_pending_backfills_on_startup()  # 不应抛错


async def test_worker_id_is_unique_per_instance():
    from app.worker import _build_worker_id

    a, b = _build_worker_id(), _build_worker_id()
    assert a.startswith("worker-")
    assert a != b  # 多实例必须能区分（心跳租约按 id 判定）

async def test_run_task_safe_finalizes_zombie_when_failure_cleanup_raises(handlers, monkeypatch):
    """失败收尾自己撞 database is locked 时，任务必须被看门狗改成 failed，不能永久 running。"""
    import app.worker as w

    async def _boom(db, task):
        raise RuntimeError("Ollama 超时")

    async def _locked(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    handlers(_boom)
    monkeypatch.setattr(w, "_schedule_retry", _locked)
    tid = await _task(status="running", claimed_by="w-zombie")
    w._WATCHDOG_CANCELLED.discard(tid)

    await _run_task_safe(tid, "w-zombie")

    row = await _get(tid)
    assert row.status == "failed"
    assert "异常退出" in (row.error or "")


async def test_failure_does_not_override_cancel(handlers):
    """运行中被取消后，handler 再抛异常也不能把 cancelled 改回 failed。"""
    async def _cancel_then_fail(db, task):
        row = await db.get(TaskQueue, task.id)
        row.status = "cancelled"
        row.error = "用户取消"
        await db.commit()
        raise PermanentTaskError("取消后的尾部异常")

    handlers(_cancel_then_fail)
    tid = await _task(status="running", claimed_by="w-cancel")

    await _run_task(tid, "w-cancel")

    row = await _get(tid)
    assert row.status == "cancelled"
    assert row.error == "用户取消"


async def test_failure_after_pause_clears_claim_and_releases_gpu_mutex(handlers):
    """暂停后旧协程抛异常退出：也要清 claimed_by（否则暂停收尾信号丢失、GPU 互斥被占住）。"""
    async def _pause_then_fail(db, task):
        row = await db.get(TaskQueue, task.id)
        row.status = "paused"
        row.paused_at = utcnow()
        await db.commit()
        raise PermanentTaskError("暂停后的尾部异常")

    handlers(_pause_then_fail)
    tid = await _task(
        status="running", claimed_by="w-pause", heartbeat_at=utcnow()
    )
    gpu_pending = await _task(type_="image_gen")

    await _run_task(tid, "w-pause")

    row = await _get(tid)
    assert row.status == "paused"  # 保留外部暂停状态
    assert row.claimed_by is None  # 旧协程退出即清认领，恢复/删除不再 409
    assert row.heartbeat_at is None
    assert await _claim_next_task("w-new") == gpu_pending  # 互斥已释放


async def test_cancel_while_paused_clears_claim(handlers):
    """旧协程在 paused 状态被取消（看门狗/关闭）：退出前清 claimed_by，避免心跳续租永久占互斥。"""
    started = asyncio.Event()

    async def _pause_then_hang(db, task):
        row = await db.get(TaskQueue, task.id)
        row.status = "paused"
        await db.commit()
        started.set()
        await asyncio.Event().wait()

    handlers(_pause_then_hang)
    tid = await _task(status="running", claimed_by="w-pause", heartbeat_at=utcnow())
    runner = asyncio.create_task(_run_task(tid, "w-pause"))
    await started.wait()
    runner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await runner

    row = await _get(tid)
    assert row.status == "paused"
    assert row.claimed_by is None
    assert row.heartbeat_at is None


async def test_finish_log_failure_does_not_overwrite_success(handlers, monkeypatch):
    """台账收尾失败不能把已提交的 success 覆盖成 failed。"""
    import app.worker as w

    async def _ok(db, task):
        return None

    async def _broken_log(*_args, **_kwargs):
        raise RuntimeError("ledger locked")

    handlers(_ok)
    monkeypatch.setattr(w, "_finish_run_log", _broken_log)
    tid = await _task(status="running", claimed_by="w-ledger")

    await _run_task_safe(tid, "w-ledger")

    assert (await _get(tid)).status == "success"


async def test_reset_stale_excludes_current_worker():
    """本 worker 正在跑的任务不能被周期清扫重置。"""
    old = utcnow() - timedelta(seconds=600)
    tid = await _task(status="running", claimed_by="w-live", heartbeat_at=old)

    await _reset_stale_tasks(exclude_worker="w-live")
    assert (await _get(tid)).status == "running"

    await _reset_stale_tasks()
    assert (await _get(tid)).status == "pending"

async def test_commit_with_retry_retries_database_locked():
    """终态 commit 遇到瞬时 database is locked 要退避重试。"""
    class _DB:
        def __init__(self):
            self.calls = 0

        async def commit(self):
            self.calls += 1
            if self.calls < 3:
                raise OperationalError("UPDATE", {}, Exception("database is locked"))

    db = _DB()
    await _commit_with_retry(db, base_delay=0)
    assert db.calls == 3


async def test_shutdown_release_tasks_does_not_consume_retry():
    """正常退出释放 running 任务时不增加 retry_count，并清掉本 worker 心跳。"""
    task_id = await _task(
        status="running", claimed_by="w-shutdown", retry_count=1, heartbeat_at=utcnow()
    )
    async with async_session() as db:
        db.add(
            ServiceHeartbeat(
                service_id="w-shutdown",
                service_type="worker",
                started_at=utcnow(),
                last_heartbeat_at=utcnow(),
            )
        )
        await db.commit()

    await _shutdown_release_tasks("w-shutdown")

    row = await _get(task_id)
    assert row is not None
    assert row.status == "pending"
    assert row.retry_count == 1
    assert row.claimed_by is None
    assert row.heartbeat_at is None
    async with async_session() as db:
        hb = await db.get(ServiceHeartbeat, "w-shutdown")
        assert hb is None


async def test_shutdown_release_clears_paused_and_cancelled_claims():
    """正常退出时本 worker 名下的 paused/cancelled 认领也要清（协程已被取消回收）。"""
    paused = await _task(
        status="paused", claimed_by="w-shutdown", heartbeat_at=utcnow()
    )
    cancelled = await _task(
        status="cancelled", claimed_by="w-shutdown", heartbeat_at=utcnow()
    )
    other = await _task(
        status="paused", claimed_by="w-other", heartbeat_at=utcnow()
    )

    await _shutdown_release_tasks("w-shutdown")

    paused_row = await _get(paused)
    assert paused_row.status == "paused"  # 保持状态，仅解锁
    assert paused_row.claimed_by is None
    assert paused_row.heartbeat_at is None
    cancelled_row = await _get(cancelled)
    assert cancelled_row.status == "cancelled"
    assert cancelled_row.claimed_by is None
    other_row = await _get(other)
    assert other_row.claimed_by == "w-other"  # 不动别的 worker


# ── GPU 互斥：paused/cancelled 旧协程仍在当前 chunk 里跑 ──


async def test_claim_paused_gpu_task_with_fresh_claim_blocks_mutex():
    """暂停只改状态；旧协程仍可能卡在 Ollama 推理里，paused+claimed_by+心跳新鲜必须占 GPU 互斥。"""
    await _task(
        type_="batch_analyze", status="paused", claimed_by="w-old", heartbeat_at=utcnow()
    )
    gpu_pending = await _task(type_="image_gen")
    light = await _task(type_="deduplicate")

    assert await _claim_next_task("w-new") == light
    assert (await _get(gpu_pending)).status == "pending"


async def test_claim_cancelled_gpu_task_with_fresh_claim_blocks_mutex():
    """取消接口只改状态；旧协程尚未退出前 cancelled+claimed_by+心跳新鲜同样占互斥。"""
    await _task(
        type_="quality_check", status="cancelled", claimed_by="w-old", heartbeat_at=utcnow()
    )
    gpu_pending = await _task(type_="vector_backfill")

    assert await _claim_next_task("w-new") is None
    assert (await _get(gpu_pending)).status == "pending"


async def test_claim_expired_paused_gpu_claim_does_not_block_mutex():
    """心跳过期视为执行者已死：不再占互斥（随后由 _reset_stale_tasks 清认领信息）。"""
    old = utcnow() - timedelta(seconds=600)
    await _task(
        type_="batch_analyze", status="paused", claimed_by="w-dead", heartbeat_at=old
    )
    gpu_pending = await _task(type_="image_gen")

    assert await _claim_next_task("w-new") == gpu_pending


async def test_claim_paused_light_task_does_not_block_gpu():
    """非 GPU 任务的 paused+claimed_by 不应误占 GPU 互斥组。"""
    await _task(
        type_="f2_import", status="paused", claimed_by="w-old", heartbeat_at=utcnow()
    )
    gpu_pending = await _task(type_="face_scan")

    assert await _claim_next_task("w-new") == gpu_pending


async def test_claim_releases_mutex_after_paused_ack_clears_claim():
    """旧协程退出并清掉 claimed_by（暂停确认）后，GPU 互斥立即释放。"""
    paused_id = await _task(
        type_="batch_analyze", status="paused", claimed_by="w-old", heartbeat_at=utcnow()
    )
    gpu_pending = await _task(type_="image_gen")
    assert await _claim_next_task("w-new") is None

    async with async_session() as db:
        row = await db.get(TaskQueue, paused_id)
        row.claimed_by = None
        row.heartbeat_at = None
        await db.commit()

    assert await _claim_next_task("w-new") == gpu_pending


async def test_write_heartbeat_sync_refreshes_paused_claimed_tasks():
    """心跳覆盖 paused/cancelled+claimed_by：旧协程收尾期间保持「存活」证据。"""
    import sqlite3

    from app.config import settings

    paused = await _task(
        type_="batch_analyze", status="paused", claimed_by="w1", heartbeat_at=None
    )
    acked = await _task(
        type_="batch_analyze", status="paused", claimed_by=None, heartbeat_at=None
    )
    other = await _task(
        type_="batch_analyze", status="paused", claimed_by="w2", heartbeat_at=None
    )
    conn = sqlite3.connect(str(settings.db_file_path))
    try:
        _write_heartbeat_sync("w1", conn)
    finally:
        conn.close()

    assert (await _get(paused)).heartbeat_at is not None
    assert (await _get(acked)).heartbeat_at is None
    assert (await _get(other)).heartbeat_at is None


# ── 僵尸 paused/cancelled + claimed_by 回收 ──


async def test_reset_stale_clears_zombie_paused_claim_and_finalizes_log():
    """worker 崩溃遗留 paused+claimed_by：心跳超时后清认领（保持 paused）并收尾台账。"""
    old = utcnow() - timedelta(seconds=600)
    tid = await _task(
        type_="batch_analyze", status="paused", claimed_by="w-dead", heartbeat_at=old
    )
    fresh = await _task(
        type_="batch_analyze", status="paused", claimed_by="w-live", heartbeat_at=utcnow()
    )
    async with async_session() as db:
        db.add(
            TaskRunLog(
                task_id=tid,
                task_type="batch_analyze",
                attempt=0,
                started_at=old,
                status="running",
            )
        )
        await db.commit()

    await _reset_stale_tasks()

    row = await _get(tid)
    assert row.status == "paused"  # 保持暂停态，等待用户恢复/删除
    assert row.claimed_by is None
    assert row.heartbeat_at is None
    fresh_row = await _get(fresh)
    assert fresh_row.claimed_by == "w-live"  # 正常收尾窗口（心跳新鲜）不动
    assert fresh_row.heartbeat_at is not None

    async with async_session() as db:
        logs = (
            await db.execute(select(TaskRunLog).where(TaskRunLog.task_id == tid))
        ).scalars().all()
    assert len(logs) == 1
    assert logs[0].status == "failed"
    assert logs[0].finished_at is not None
    assert "心跳超时" in (logs[0].error or "")


async def test_reset_stale_clears_zombie_cancelled_claim():
    """worker 崩溃遗留 cancelled+claimed_by：清认领信息但保持 cancelled 终态。"""
    old = utcnow() - timedelta(seconds=600)
    tid = await _task(
        type_="face_scan", status="cancelled", claimed_by="w-dead", heartbeat_at=old
    )

    await _reset_stale_tasks()

    row = await _get(tid)
    assert row.status == "cancelled"
    assert row.claimed_by is None
    assert row.heartbeat_at is None


# ── 可恢复错误重试耗尽：台账 failed + failed 广播 ──


async def test_run_task_recoverable_exhausted_marks_failed_and_broadcasts(handlers, monkeypatch):
    """RecoverableTaskError 重试耗尽：任务 failed、台账 failed、广播 failed（不再固定 retry）。"""
    import app.worker as w

    events: list[tuple[str, str | None]] = []

    async def _capture(task, event, **kwargs):
        events.append((event, kwargs.get("error")))

    monkeypatch.setattr(w, "_broadcast_task_event", _capture)

    async def _recoverable(db, task):
        raise RecoverableTaskError("读取 Ollama 响应失败: connection reset by peer")

    handlers(_recoverable)
    tid = await _task(status="running", claimed_by="w1", retry_count=2, max_retries=2)

    await _run_task(tid)

    row = await _get(tid)
    assert row.status == "failed"
    assert row.next_retry_at is None
    assert "读取 Ollama 响应失败" in (row.error or "")
    assert [event for event, _ in events] == ["running", "failed"]
    assert events[-1][1] and "读取 Ollama 响应失败" in events[-1][1]

    async with async_session() as db:
        logs = (
            await db.execute(select(TaskRunLog).where(TaskRunLog.task_id == tid))
        ).scalars().all()
    assert len(logs) == 1
    assert logs[0].status == "failed"
    assert logs[0].finished_at is not None
    assert "读取 Ollama 响应失败" in (logs[0].error or "")


async def test_run_task_recoverable_not_exhausted_logs_retry_without_failed_event(
    handlers, monkeypatch
):
    """未耗尽：台账写 retry、任务回 pending，且不广播 failed（与成功/失败路径区分）。"""
    import app.worker as w

    events: list[str] = []

    async def _capture(task, event, **kwargs):
        events.append(event)

    monkeypatch.setattr(w, "_broadcast_task_event", _capture)

    async def _recoverable(db, task):
        raise RecoverableTaskError("Ollama 暂时不可用")

    handlers(_recoverable)
    tid = await _task(status="running", claimed_by="w1", retry_count=0, max_retries=2)

    await _run_task(tid)

    row = await _get(tid)
    assert row.status == "pending"
    assert row.retry_count == 1
    assert events == ["running"]  # 只广播 running；重试回 pending 不广播 failed
    async with async_session() as db:
        logs = (
            await db.execute(select(TaskRunLog).where(TaskRunLog.task_id == tid))
        ).scalars().all()
    assert len(logs) == 1
    assert logs[0].status == "retry"


async def test_run_task_generic_recoverable_exhausted_matches_recoverable_path(
    handlers, monkeypatch
):
    """通用异常按关键词判可恢复、重试耗尽：与 RecoverableTaskError 分支同样写 failed 并广播。"""
    import app.worker as w

    events: list[str] = []

    async def _capture(task, event, **kwargs):
        events.append(event)

    monkeypatch.setattr(w, "_broadcast_task_event", _capture)

    async def _read_error(db, task):
        raise RuntimeError("读取 Ollama 响应失败: remote protocol error")

    handlers(_read_error)
    tid = await _task(status="running", claimed_by="w1", retry_count=2, max_retries=2)

    await _run_task(tid)

    row = await _get(tid)
    assert row.status == "failed"
    assert events == ["running", "failed"]
    async with async_session() as db:
        logs = (
            await db.execute(select(TaskRunLog).where(TaskRunLog.task_id == tid))
        ).scalars().all()
    assert len(logs) == 1
    assert logs[0].status == "failed"


async def test_fail_stalled_task_clears_claim_when_task_already_paused():
    """看门狗收尾遇到已被外部暂停的任务：清认领解锁恢复/互斥，但保留暂停状态与错误。"""
    from app.worker import _fail_stalled_task

    tid = await _task(
        status="paused", type_="batch_analyze", claimed_by="w-test", heartbeat_at=utcnow()
    )
    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        row.error = "保留的外部错误信息"
        await db.commit()

    await _fail_stalled_task(tid)

    row = await _get(tid)
    assert row.status == "paused"  # 不改外部暂停状态
    assert row.error == "保留的外部错误信息"  # 不覆盖外部错误
    assert row.claimed_by is None
    assert row.heartbeat_at is None
