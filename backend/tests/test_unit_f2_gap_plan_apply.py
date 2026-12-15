"""f2 计划/入库阶段与自动调度边界测试。

覆盖 ``app/services/task_runners/f2_plan_apply.py``：
- ``_apply_import_stage`` 进度 watcher 的超时落库、取消转停止标记、落库失败降级；
- ``_register_personal_bloggers_stage`` 登记失败不拖垮任务、显式关闭时不登记。

以及 ``app/services/task_runners/f2_import.py``：
- 自动调度在 like 模式下的参数（不传 collect_ids）；锁内复查发现并发任务时跳过；
- ``_running_task_brief`` 对 download_progress / 非 dict 结果的归一化。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from sqlalchemy import func, select

from app.config import settings
from app.database import async_session
from app.models.task import TaskQueue
from app.services.task_runners import f2_import as f2_runner
from app.services.task_runners import f2_plan_apply as pa
from f2_patch import patch_f2


# ── 公共假 db / 状态读取 ─────────────────────────────────────────


class _FakeDb:
    def __init__(self, *, fail_commits: set[int] | None = None) -> None:
        self.commits = 0
        self.rolled_back = 0
        self.fail_commits = fail_commits or set()

    async def commit(self) -> None:
        self.commits += 1
        if self.commits in self.fail_commits:
            raise RuntimeError("database is locked")

    async def rollback(self) -> None:
        self.rolled_back += 1


def _status(value: Any) -> Any:
    calls: list[int] = []

    async def _read(_db: Any, _task_id: Any) -> str:
        calls.append(1)
        return value

    _read.calls = calls  # type: ignore[attr-defined]
    return _read


def _task(result: dict[str, Any] | None = None) -> TaskQueue:
    return TaskQueue(id=1, type="f2_import", status="running", result=result or {})


# ═══════════════════════════════════════════════════════════════
#  _apply_import_stage：进度 watcher 与停止标记
# ═══════════════════════════════════════════════════════════════


def test_apply_import_stage_watcher_persists_progress_and_sets_stop(monkeypatch, tmp_path):
    """watcher 超时轮询：取消状态转成线程内 stop；进度/分母落库；入库结果照常返回。"""
    monkeypatch.setattr(pa, "_WATCH_INTERVAL", 0.01)
    record: dict[str, Any] = {}

    def _fake_apply(decisions, make_thumbnails=True, prune_downloads=False, on_progress=None, should_stop=None):
        record["make_thumbnails"] = make_thumbnails
        record["prune_downloads"] = prune_downloads
        record["count"] = len(decisions)
        on_progress(1, len(decisions))
        deadline = time.monotonic() + 2
        while not should_stop() and time.monotonic() < deadline:
            time.sleep(0.002)
        record["stopped"] = bool(should_stop())
        return {"imported": len(decisions), "failed": 0, "batch_file": "batch.json", "ids": ["i1"]}

    patch_f2(monkeypatch, "apply_import", _fake_apply)
    db = _FakeDb()
    task = _task({"prune_downloads": True, "fetch_mode": "like"})
    decisions = [object(), object()]
    status = _status("paused")

    result, holder = asyncio.run(
        pa._apply_import_stage(db, task, decisions, False, status)
    )

    assert result["imported"] == 2
    assert record["count"] == 2
    assert record["make_thumbnails"] is False
    assert record["prune_downloads"] is True
    assert record["stopped"] is True
    assert holder["stop"] is True
    assert holder["done"] == 1
    assert holder["total"] == 2
    # 入库阶段占 45~100%：1/2 完成 → 45 + int(55 * 0.5) = 72
    assert task.done == 1
    assert task.total == 2
    assert task.progress == 72
    assert db.commits >= 1
    assert db.rolled_back == 0
    assert status.calls, "watcher 应至少读取一次任务状态"


def test_apply_import_stage_watcher_commit_failure_does_not_break_import(monkeypatch, tmp_path):
    """watcher 落库失败：回滚后继续下一轮，不拖垮已经成功的入库。"""
    monkeypatch.setattr(pa, "_WATCH_INTERVAL", 0.01)
    record: dict[str, Any] = {}

    def _fake_apply(decisions, make_thumbnails=True, prune_downloads=False, on_progress=None, should_stop=None):
        record["prune_downloads"] = prune_downloads
        on_progress(1, 2)
        deadline = time.monotonic() + 2
        # 等 watcher 至少成功落库一次
        while db.commits < 2 and time.monotonic() < deadline:
            time.sleep(0.002)
        return {"imported": 2, "failed": 0, "batch_file": "b.json", "ids": ["i1", "i2"]}

    patch_f2(monkeypatch, "apply_import", _fake_apply)
    db = _FakeDb(fail_commits={1})
    task = _task({})  # 未显式设置 prune_downloads → 默认 False
    status = _status("running")

    result, holder = asyncio.run(pa._apply_import_stage(db, task, [object(), object()], True, status))

    assert result["imported"] == 2
    assert record["prune_downloads"] is False
    assert db.rolled_back == 1  # 首次 watcher 落库失败被回滚
    assert db.commits >= 2
    assert holder["stop"] is False
    assert task.done == 1
    assert task.progress == 72
    assert status.calls  # 正常轮询过状态


# ═══════════════════════════════════════════════════════════════
#  _register_personal_bloggers_stage：失败降级与开关
# ═══════════════════════════════════════════════════════════════


def test_register_personal_bloggers_failure_keeps_imported_materials(monkeypatch):
    """登记博主失败：素材已入库，任务结果保留，只把错误写进 task.error 供手工重试。"""
    patch_f2(monkeypatch, "load_batch_manifest", lambda _path: {"imported": [{"id": "i1"}]})

    async def _boom(_db, _entries):
        raise RuntimeError("bloggers table locked")

    monkeypatch.setattr(
        "app.services.scraper.f2_bloggers.register_batch_bloggers", _boom
    )
    db = _FakeDb()
    task = _task({"stage": "import", "import": {"imported": 1}})

    stats = asyncio.run(
        pa._register_personal_bloggers_stage(db, task, {"batch_file": "batch.json"}, True, True)
    )

    assert stats is None
    assert task.result["stage"] == "blogger"
    assert "来源作者博主自动登记失败" in (task.error or "")
    assert "bloggers table locked" in (task.error or "")
    assert db.rolled_back == 1
    # 入库结果仍在（登记失败不能抹掉已入库统计）
    assert task.result["import"] == {"imported": 1}


def test_register_personal_bloggers_success_returns_stats(monkeypatch):
    """登记成功：返回统计，结果阶段标为 blogger，无 error。"""
    patch_f2(monkeypatch, "load_batch_manifest", lambda _path: {"imported": [{"id": "i1"}]})
    expected = {"created": 1, "reused": 0, "linked": 1, "ambiguous": 0, "existing": 0}

    async def _ok(_db, _entries):
        return expected

    monkeypatch.setattr("app.services.scraper.f2_bloggers.register_batch_bloggers", _ok)
    db = _FakeDb()
    task = _task({"stage": "import"})
    task.error = "旧错误应被保留还是清掉由上层处理，这里只断言不新增"

    stats = asyncio.run(
        pa._register_personal_bloggers_stage(db, task, {"batch_file": "batch.json"}, True, True)
    )

    assert stats == expected
    assert task.result["stage"] == "blogger"
    assert task.error.startswith("旧错误")  # 成功路径不覆盖既有 error 字段
    assert db.rolled_back == 0
    assert db.commits == 1


@pytest.mark.parametrize(
    ("personal_mode", "register_bloggers", "batch_file"),
    [
        (False, True, "batch.json"),  # 发布模式：不补建博主
        (True, False, "batch.json"),  # 显式关闭登记
        (True, True, ""),  # 本批无产物：无清单可读
    ],
)
def test_register_personal_bloggers_skips_when_preconditions_not_met(
    monkeypatch, personal_mode, register_bloggers, batch_file
):
    """不满足前置条件时直接返回 None，不读清单、不写库、不调用登记服务。"""
    patch_f2(
        monkeypatch,
        "load_batch_manifest",
        lambda _path: pytest.fail("不满足前置条件时不该读批次清单"),
    )
    monkeypatch.setattr(
        "app.services.scraper.f2_bloggers.register_batch_bloggers",
        lambda *_a, **_k: pytest.fail("不满足前置条件时不该登记博主"),
    )
    db = _FakeDb()
    task = _task({"stage": "import"})

    stats = asyncio.run(
        pa._register_personal_bloggers_stage(
            db, task, {"batch_file": batch_file}, personal_mode, register_bloggers
        )
    )

    assert stats is None
    assert db.commits == 0
    assert task.result["stage"] == "import"


# ═══════════════════════════════════════════════════════════════
#  f2_import：自动调度（like 模式 / 锁内复查）与运行简报
# ═══════════════════════════════════════════════════════════════


def _patch_auto_env(monkeypatch, tmp_path):
    """最小可用环境：f2 可用、工作目录存在、用户库有 1 个账号、无已登记博主。"""
    f2_dir = tmp_path / "f2proj"
    f2_dir.mkdir(parents=True, exist_ok=True)
    patch_f2(monkeypatch, "f2_available", lambda: True)
    patch_f2(monkeypatch, "DEFAULT_F2_DIR", f2_dir)
    patch_f2(
        monkeypatch,
        "load_f2_authors",
        lambda _dir: [{"sec_user_id": "sec1", "nickname": "某作者", "aweme_count": 1}],
    )
    patch_f2(monkeypatch, "load_douyin_bloggers", lambda: {})
    return f2_dir


async def test_maybe_schedule_like_mode_creates_task_without_collect_ids(
    client, tmp_path, monkeypatch
):
    """自动获取切到 like：不传 collect_ids（收藏夹选择只对 collection 生效）。"""
    _patch_auto_env(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "f2_import_auto_enabled", True)
    monkeypatch.setattr(settings, "f2_import_auto_mode", "like")
    monkeypatch.setattr(settings, "f2_like_user", "https://www.douyin.com/user/MS4wLjABAAAAme")

    async with async_session() as db:
        task_id = await f2_runner.maybe_schedule_auto_import(db)
        assert task_id is not None
        task = await db.get(TaskQueue, task_id)
        assert task is not None
        assert task.result["fetch_mode"] == "like"
        assert task.result["collect_ids"] == []
        assert task.result["like_user"] == "https://www.douyin.com/user/MS4wLjABAAAAme"
        assert task.result["fetch"] is True


async def test_maybe_schedule_skips_when_lock_recheck_finds_running_task(
    client, tmp_path, monkeypatch
):
    """通过前置检查后，锁内复查发现已有进行中任务：静默跳过，不创建第二个任务。"""
    _patch_auto_env(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "f2_import_auto_enabled", True)
    monkeypatch.setattr(settings, "f2_import_auto_mode", "post")

    async def _busy(_db, **_kwargs):
        return None, 77

    monkeypatch.setattr(f2_runner, "create_f2_import_task_if_idle", _busy)

    async with async_session() as db:
        assert await f2_runner.maybe_schedule_auto_import(db) is None
        count = (
            await db.execute(
                select(func.count()).select_from(TaskQueue).where(TaskQueue.type == "f2_import")
            )
        ).scalar()
        assert count == 0


def test_running_task_brief_includes_download_progress_and_defaults():
    """运行中任务简报：把 download_progress 原样带出；脏/缺失结果不崩。"""
    brief = f2_runner._running_task_brief(
        (
            5,
            "running",
            40,
            1,
            3,
            {
                "stage": "download",
                "fetch_mode": "like",
                "like_max_counts": 50,
                "download_progress": {"files": 10, "bytes": 20, "added": 2},
            },
        )
    )
    assert brief == {
        "id": 5,
        "status": "running",
        "progress": 40,
        "done": 1,
        "total": 3,
        "stage": "download",
        "fetch_mode": "like",
        "like_max_counts": 50,
        "download_progress": {"files": 10, "bytes": 20, "added": 2},
    }

    # row 缺失 → None
    assert f2_runner._running_task_brief(None) is None
    # result 不是 dict / download_progress 不是 dict → 全用默认值
    empty = f2_runner._running_task_brief((6, "pending", 0, 0, 0, None))
    assert empty == {
        "id": 6,
        "status": "pending",
        "progress": 0,
        "done": 0,
        "total": 0,
        "stage": "",
        "fetch_mode": "",
        "like_max_counts": 0,
        "download_progress": None,
    }
    dirty = f2_runner._running_task_brief(
        (7, "running", None, None, None, {"download_progress": "not-a-dict"})
    )
    assert dirty["download_progress"] is None
    assert dirty["progress"] == 0 and dirty["done"] == 0 and dirty["total"] == 0


def test_auto_collect_ids_dedupes_and_preserves_order(monkeypatch):
    """收藏夹 ID 配置：去空白、去重、保序；脏值不会变成空 ID。"""
    monkeypatch.setattr(settings, "f2_import_auto_collect_ids", " 222 ,111,222, ,333 ")
    assert f2_runner.auto_collect_ids() == ["222", "111", "333"]
    monkeypatch.setattr(settings, "f2_import_auto_collect_ids", "")
    assert f2_runner.auto_collect_ids() == []
