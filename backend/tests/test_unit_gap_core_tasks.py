"""任务路由（`routers/tasks.py`）与应用更新路由（`routers/app_release.py`）的边界补测。

`test_unit_tasks_router.py` 已覆盖状态机主路径；这里补的是**只在并发/历史数据/异常
输入时才走**的分支——它们对应的都是线上事故形态：

- 列表摘要回退：历史行 `result_summary` 为空时退回读 `result` 前缀，超长截断的
  JSON 解析失败按 None（不能把列表整条打空或把 2.9MB 结果拖进列表）；
- 运行台账：`/runs` 的 404 与「取最近 N 条再翻升序」；
- 竞态：读取后状态被 worker/别的请求改掉（原子 DELETE/UPDATE rowcount=0）必须
  409 而不是误删/误改正在跑的任务；
- 暂停收尾中（`claimed_by` 非空）不允恢复/删除；恢复时必须回 pending；
- 应用更新：非对象 JSON / version_code 非数字 / APK 目录不存在 / 指定版本下载。

竞态分支用轻量假会话（只实现 handler 用到的 get/execute/commit/refresh），
其余用真实临时库。
"""

from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.database import async_session
from app.models.task import TaskQueue
from app.models.task_run_log import TaskRunLog
from app.routers import app_release
from app.routers import tasks as tasks_router
from app.utils.time import utcnow


async def _task(task_type: str, status: str, **extra) -> int:
    async with async_session() as db:
        task = TaskQueue(type=task_type, status=status, progress=0, total=1, done=0, **extra)
        db.add(task)
        await db.commit()
        return task.id


# ═══════════════════════════════════════════════════════════════
#  列表摘要回退 / 运行台账 / 完整结果
# ═══════════════════════════════════════════════════════════════


def test_parse_result_preview_handles_empty_bad_and_non_dict():
    assert tasks_router._parse_result_preview(None) is None
    assert tasks_router._parse_result_preview("") is None
    assert tasks_router._parse_result_preview("{bad json") is None
    assert tasks_router._parse_result_preview("[1, 2]") is None
    assert tasks_router._parse_result_preview('{"a": 1}') == {"a": 1}


async def _clear_result_summary(task_id: int) -> None:
    """把摘要列置 NULL（模拟历史未回填行）；raw SQL 绕过 before_update 监听器。"""
    async with async_session() as db:
        await db.execute(
            text("UPDATE task_queue SET result_summary = NULL WHERE id = :id"),
            {"id": task_id},
        )
        await db.commit()


async def test_list_tasks_falls_back_to_result_prefix_for_legacy_rows():
    """历史行摘要为空：小 result 前缀可解析 → 回填；超长截断解析失败 → None。"""
    small_id = await _task("batch_analyze", "success", result={"done": 3})
    big_id = await _task("tag_health_scan", "success", result={"blob": "x" * 9000})
    await _clear_result_summary(small_id)
    await _clear_result_summary(big_id)

    async with async_session() as db:
        page = await tasks_router.list_tasks(page=1, size=20, status=None, type=None, db=db)

    by_id = {item.id: item for item in page["items"]}
    assert by_id[small_id].result == {"done": 3}
    assert by_id[big_id].result is None  # 截断后不是合法 JSON，按无结果展示


async def test_list_tasks_ignores_empty_result_legacy_rows():
    """摘要为空且 result 也为空（pending/running）：不需要走前缀回退查询。"""
    tid = await _task("batch_analyze", "pending")
    await _clear_result_summary(tid)
    async with async_session() as db:
        page = await tasks_router.list_tasks(page=1, size=20, status="pending", type=None, db=db)
    assert page["items"][0].result is None


async def test_get_task_result_404_and_success():
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await tasks_router.get_task_result(999999, db=db)
        assert exc.value.status_code == 404

    tid = await _task("batch_analyze", "success", result={"ok": True, "n": 2})
    async with async_session() as db:
        out = await tasks_router.get_task_result(tid, db=db)
    assert out == {"id": tid, "result": {"ok": True, "n": 2}}


async def test_list_task_runs_404_and_returns_ascending_recent_window():
    """台账：缺任务 404；取最近 N 条后反转成开始时间升序。"""
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await tasks_router.list_task_runs(999999, limit=50, db=db)
        assert exc.value.status_code == 404

    tid = await _task("batch_analyze", "success")
    async with async_session() as db:
        for attempt in range(3):
            db.add(
                TaskRunLog(
                    task_id=tid,
                    task_type="batch_analyze",
                    attempt=attempt,
                    started_at=datetime(2026, 12, 1, 10, attempt),
                    status="success",
                )
            )
        await db.commit()

    async with async_session() as db:
        rows = await tasks_router.list_task_runs(tid, limit=2, db=db)
    # 只取最近 2 次（attempt=1,2），返回按 attempt 升序
    assert [r.attempt for r in rows] == [1, 2]


# ═══════════════════════════════════════════════════════════════
#  竞态：原子操作落空 → 409
# ═══════════════════════════════════════════════════════════════


class _RaceDb:
    """竞态用假会话：读取后状态被别处改掉，原子 DELETE/UPDATE 命中 0 行。"""

    def __init__(self, task, *, after_state: str | None = "running"):
        self.task = task
        self.after_state = after_state
        self.get_calls = 0

    async def get(self, _model, _pk, populate_existing: bool = False):
        self.get_calls += 1
        if populate_existing:
            if self.after_state is None:
                return None
            return SimpleNamespace(id=self.task.id, status=self.after_state)
        return self.task

    async def execute(self, _stmt):
        return SimpleNamespace(rowcount=0)

    async def commit(self) -> None:
        return None

    async def refresh(self, _obj) -> None:
        return None


def _fake_task(status: str, task_type: str = "batch_analyze") -> SimpleNamespace:
    return SimpleNamespace(
        id=7,
        status=status,
        type=task_type,
        claimed_by=None,
        heartbeat_at=None,
        progress=0,
        done=0,
        total=1,
        paused_at=None,
        error=None,
    )


async def test_cancel_pending_race_reports_current_running_state():
    """读取 pending 后任务已被 worker 认领：DELETE 落空 → 409，不能误删在跑任务。"""
    db = _RaceDb(_fake_task("pending"), after_state="running")
    with pytest.raises(HTTPException) as exc:
        await tasks_router.cancel_task(7, db=db)
    assert exc.value.status_code == 409
    assert "任务已开始执行（当前状态 running）" in exc.value.detail


async def test_cancel_running_update_race_returns_409():
    """运行中取消时状态被改掉（UPDATE 0 行）：刷新后 409。"""
    db = _RaceDb(_fake_task("running", "face_scan"), after_state="success")
    with pytest.raises(HTTPException) as exc:
        await tasks_router.cancel_task(7, db=db)
    assert exc.value.status_code == 409
    assert "任务状态已变化" in exc.value.detail


async def test_pause_update_race_returns_409():
    db = _RaceDb(_fake_task("running", "batch_analyze"), after_state="success")
    with pytest.raises(HTTPException) as exc:
        await tasks_router.pause_task(7, db=db)
    assert exc.value.status_code == 409
    assert "无法暂停" in exc.value.detail


async def test_resume_update_race_returns_409():
    db = _RaceDb(_fake_task("paused", "batch_analyze"), after_state="pending")
    with pytest.raises(HTTPException) as exc:
        await tasks_router.resume_task(7, db=db)
    assert exc.value.status_code == 409
    assert "无法恢复" in exc.value.detail


async def test_delete_update_race_reports_deleted_state():
    """删除瞬间任务已被并发删掉：get 返回 None，提示当前状态「已删除」。"""
    db = _RaceDb(_fake_task("success", "batch_analyze"), after_state=None)
    with pytest.raises(HTTPException) as exc:
        await tasks_router.delete_task(7, db=db)
    assert exc.value.status_code == 409
    assert "当前状态 已删除" in exc.value.detail


# ═══════════════════════════════════════════════════════════════
#  暂停收尾（claimed_by 非空）：禁止恢复 / 删除
# ═══════════════════════════════════════════════════════════════


async def test_resume_blocked_while_pause_is_finalizing():
    """paused 但 claimed_by 还没清（执行器尚未退出）：恢复会被旧执行器并发，409。"""
    tid = await _task("batch_analyze", "paused", claimed_by="worker-1")
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await tasks_router.resume_task(tid, db=db)
    assert exc.value.status_code == 409
    assert "暂停收尾" in exc.value.detail
    async with async_session() as db:
        assert (await db.get(TaskQueue, tid)).status == "paused"


async def test_delete_blocked_while_pause_is_finalizing():
    tid = await _task("batch_analyze", "paused", claimed_by="worker-1")
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await tasks_router.delete_task(tid, db=db)
    assert exc.value.status_code == 409
    assert "暂停收尾" in exc.value.detail
    async with async_session() as db:
        assert (await db.get(TaskQueue, tid)) is not None


async def test_resume_clears_claim_and_retry_fields():
    """恢复成功后：claimed_by/heartbeat/paused_at 清空、状态回 pending、paused_at 置空。"""
    tid = await _task(
        "vector_backfill",
        "paused",
        claimed_by=None,
        paused_at=utcnow(),
    )
    async with async_session() as db:
        out = await tasks_router.resume_task(tid, db=db)
    assert out["message"] == "任务已恢复"

    async with async_session() as db:
        row = await db.get(TaskQueue, tid)
        assert row.status == "pending"
        assert row.claimed_by is None
        assert row.paused_at is None
        assert row.next_retry_at is None


# ═══════════════════════════════════════════════════════════════
#  app_release 边界
# ═══════════════════════════════════════════════════════════════


@pytest.fixture
def release_env(tmp_path, monkeypatch):
    release_file = tmp_path / "app_release.json"
    apk_dir = tmp_path / "app_release"
    apk_dir.mkdir()
    monkeypatch.setattr(app_release, "RELEASE_FILE", release_file)
    monkeypatch.setattr(app_release, "APK_DIR", apk_dir)
    return release_file, apk_dir


def _write_release(path, data) -> None:
    import json as _json

    path.write_text(_json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_load_release_non_object_json_returns_404(release_env):
    """清单内容是数组/字符串而非对象：404「格式不正确」。"""
    release_file, _ = release_env
    release_file.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(HTTPException) as exc:
        app_release._load_release()
    assert exc.value.status_code == 404
    assert "格式不正确" in exc.value.detail


def test_load_release_non_numeric_version_code_returns_404(release_env):
    """version_code 非数字：按 0 处理 → 缺有效版本号 → 404（不让 int() 抛 500）。"""
    release_file, _ = release_env
    _write_release(release_file, {"version": "0.10.0", "version_code": "abc"})
    with pytest.raises(HTTPException) as exc:
        app_release._load_release()
    assert exc.value.status_code == 404
    assert "缺少 version / version_code" in exc.value.detail

    _write_release(release_file, {"version": "  ", "version_code": 5})
    with pytest.raises(HTTPException) as exc2:
        app_release._load_release()
    assert exc2.value.status_code == 404


def test_apk_lookup_returns_none_when_dir_missing(tmp_path, monkeypatch):
    """APK 目录整体不存在（尚未发过版）：查版本/取最新都返回 None，不抛异常。"""
    monkeypatch.setattr(app_release, "APK_DIR", tmp_path / "no-such-dir")
    assert app_release._apk_for("0.10.0") is None
    assert app_release._latest_apk() is None


async def test_download_explicit_version_returns_matching_file(release_env):
    """显式指定版本：命中同名 APK 时返回该文件（附 attachment 文件名）。"""
    _, apk_dir = release_env
    apk = apk_dir / "fashion-inspo-0.10.0.apk"
    apk.write_bytes(b"apk-bytes")

    resp = await app_release.download_apk(version="0.10.0")

    assert resp.path == apk
    assert resp.media_type == "application/vnd.android.package-archive"
    assert "fashion-inspo-0.10.0.apk" in resp.headers["content-disposition"]
