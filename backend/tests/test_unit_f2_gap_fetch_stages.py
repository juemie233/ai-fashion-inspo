"""f2 取数阶段（``app/services/task_runners/f2_fetch_stages.py``）边界测试。

覆盖：我的喜欢/我的收藏下载阶段的失败、取消、合并日志；按选中收藏夹下载的
进度 watcher（超时落库、落库失败降级、取消转停止标记）；发布模式逐作者下载的
异常隔离与全失败报错；目标选择（点名博主/白名单/收窄/上限/空库）。

全部打桩：不启动 f2 子进程、不联网、不读写真实下载目录。
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from app.models.task import TaskQueue
from app.services.task_runners import f2_fetch_stages as stages
from f2_patch import patch_f2


"""合法 sec_user_id（``MS4wLjABAAAA`` + 至少 8 位；太短会被 profile_author 拒绝）。"""
SEC = "MS4wLjABAAAACyG6qmWLGt5BbCvwkAfMpEf3nhGwlQqSG1MjwDIGokuUHJnIkwJzxDPu-1RRrfvk"


# ── 公共假对象 ───────────────────────────────────────────────────


class _FakeDb:
    """只记录 commit/rollback 次数；可配置某几次 commit 抛错。"""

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


def _task() -> TaskQueue:
    return TaskQueue(id=1, type="f2_import", status="running", result={})


def _status_of(value: Any, *, values: list[str] | None = None) -> Any:
    """返回一个 ``status_of(db, task_id)`` 假实现；``values`` 可按调用次序返回值。"""
    calls: list[int] = []
    seq = list(values) if values is not None else []

    async def _read(_db: Any, _task_id: Any) -> str:
        calls.append(1)
        if seq:
            return seq.pop(0)
        return value

    _read.calls = calls  # type: ignore[attr-defined]
    return _read


def _merge_zero() -> dict[str, Any]:
    return {"linked": 0, "conflict": 0, "failed": 0, "saved_bytes": 0, "samples": []}


# ── _fetch_personal_stage ────────────────────────────────────────


def _personal_args(tmp_path: Path, *, like_user: str = "MS4wLjABAAAAme", fetch_mode: str = "like"):
    opts = {"fetch_mode": fetch_mode}
    fetch_summary: dict[str, Any] = {}
    return opts, fetch_summary, like_user


def _patch_personal_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    outcome: dict[str, Any],
    baseline: dict[str, int] | None = None,
    final_stats: dict[str, int] | None = None,
    merge: dict[str, Any] | None = None,
    status: Any = None,
) -> tuple[_FakeDb, TaskQueue, dict[str, Any], list[tuple[str, str]]]:
    """打桩个人列表下载环境，返回 (db, task, fetch_summary, ensure_cookie_calls)。"""
    db = _FakeDb()
    task = _task()
    cookie_calls: list[tuple[str, str]] = []
    baseline = baseline or {"files": 2, "bytes": 100}
    final_stats = final_stats or {"files": 5, "bytes": 250}
    merge = merge or _merge_zero()

    patch_f2(monkeypatch, "DEFAULT_F2_LIKE_ROOT", tmp_path / "like")
    patch_f2(monkeypatch, "DEFAULT_F2_COLLECT_ROOT", tmp_path / "collection")
    patch_f2(monkeypatch, "DEFAULT_F2_DOWNLOAD_ROOT", tmp_path / "Download")
    patch_f2(monkeypatch, "download_tree_stats", lambda _root: baseline)
    patch_f2(monkeypatch, "merge_personal_duplicates", lambda: merge)
    patch_f2(monkeypatch, "run_fetch_likes", lambda *a, **k: {"total": 0, "ok": 0, "failed": 0, "results": []})
    patch_f2(monkeypatch, "run_fetch_collects", lambda *a, **k: {"total": 0, "ok": 0, "failed": 0, "results": []})
    monkeypatch.setattr(
        stages,
        "ensure_personal_cookie",
        lambda f2_dir, label: cookie_calls.append((str(f2_dir), label)),
    )

    async def _fake_watch(_db, _task, future, _root, _baseline, _opts):
        # 等后台线程收尾，避免测试结束时留下 pending task
        await future
        return outcome, final_stats

    monkeypatch.setattr(stages, "_watch_personal_download", _fake_watch)
    return db, task, {}, cookie_calls


def test_personal_stage_requires_like_user(monkeypatch, tmp_path):
    """没填「我的主页链接」：在启动下载前直接给出可操作错误。"""
    db, task, summary, cookie_calls = _patch_personal_env(
        monkeypatch, tmp_path, outcome={"total": 1, "ok": 1, "failed": 0, "results": []}
    )
    called = _status_of("running")
    opts, _summary, _user = _personal_args(tmp_path)

    with pytest.raises(RuntimeError, match="未配置「我的主页链接」") as ei:
        asyncio.run(
            stages._fetch_personal_stage(db, task, opts, tmp_path, "like", "", 0, summary, called)
        )

    assert "我的喜欢" in str(ei.value)
    assert cookie_calls == []  # 预检未执行
    assert called.calls == []  # 未进入下载阶段


def test_personal_stage_raises_when_fetch_outcome_has_error(monkeypatch, tmp_path):
    """下载线程返回 error：阶段直接失败，不写后续「下载完成」结果。"""
    db, task, summary, _ = _patch_personal_env(
        monkeypatch, tmp_path, outcome={"error": "下载器异常"}
    )
    opts, _summary, user = _personal_args(tmp_path)

    with pytest.raises(RuntimeError, match="下载器异常"):
        asyncio.run(
            stages._fetch_personal_stage(
                db, task, opts, tmp_path, "like", user, 0, summary, _status_of("running")
            )
        )

    assert task.result["stage"] == "download"
    assert task.done == 0  # 没有走到收尾赋值
    assert db.commits == 1


def test_personal_stage_returns_true_when_cancelled_after_download(monkeypatch, tmp_path):
    """下载结束前被取消/暂停：立即收尾（done=1、status 保留），不再进入扫描入库。"""
    outcome = {
        "total": 1,
        "ok": 1,
        "failed": 0,
        "results": [{"cmd": "f2 dy -M like -u u"}],
    }
    merge = {
        "linked": 2,
        "conflict": 1,
        "failed": 1,
        "saved_bytes": 1048576,
        "samples": ["a.jpg", "b.jpg"],
    }
    db, task, summary, cookie_calls = _patch_personal_env(
        monkeypatch,
        tmp_path,
        outcome=outcome,
        merge=merge,
        baseline={"files": 2, "bytes": 100},
        final_stats={"files": 5, "bytes": 250},
    )
    called = _status_of("cancelled")
    opts, _summary, user = _personal_args(tmp_path)

    interrupted = asyncio.run(
        stages._fetch_personal_stage(db, task, opts, tmp_path, "like", user, 50, summary, called)
    )

    assert interrupted is True
    assert task.status == "cancelled"
    assert task.done == 1 and task.total == 1
    assert task.progress == stages._PROGRESS_AFTER_DOWNLOAD
    fetched = task.result["fetch"]
    assert fetched["like_max_counts"] == 50
    assert fetched["cmd"] == "f2 dy -M like -u u"
    assert fetched["downloaded"] == {"files": 5, "bytes": 250, "added": 3, "added_bytes": 150}
    assert fetched["merge"] == merge
    assert task.result["download_progress"] == fetched["downloaded"]
    assert summary["ok"] == 1 and summary["failed"] == 0
    assert summary["like_user"] == "https://www.douyin.com/user/MS4wLjABAAAAme"
    # 预检用的标签与模式一致，且状态被读了两次（收尾时再确认一次）
    assert cookie_calls and cookie_calls[0][1] == "我的喜欢"
    assert len(called.calls) == 2
    assert task.result["stage"] == "download"


def test_personal_stage_returns_false_on_success(monkeypatch, tmp_path):
    """下载成功且任务仍 running：返回 False，由编排层继续扫描入库。"""
    outcome = {"total": 1, "ok": 1, "failed": 0, "results": [{"cmd": "f2 dy -M collection"}]}
    db, task, summary, cookie_calls = _patch_personal_env(
        monkeypatch, tmp_path, outcome=outcome
    )
    called = _status_of("running")
    opts, _summary, user = _personal_args(tmp_path, fetch_mode="collection")

    interrupted = asyncio.run(
        stages._fetch_personal_stage(
            db, task, opts, tmp_path, "collection", user, 0, summary, called
        )
    )

    assert interrupted is False
    assert task.done == 1 and task.total == 1
    assert task.result["stage"] == "download"
    assert summary["ok"] == 1
    assert cookie_calls and cookie_calls[0][1] == "我的收藏"
    assert task.status == "running"  # 未被改写


def test_personal_stage_fails_loudly_when_download_failed(monkeypatch, tmp_path):
    """退出码非 0（cookie 失效/风控）：明确失败并保留失败摘要，不能静默当成功。"""
    outcome = {"total": 1, "ok": 0, "failed": 1, "results": [{"cmd": "f2 dy -M like"}]}
    db, task, summary, _ = _patch_personal_env(monkeypatch, tmp_path, outcome=outcome)
    opts, _summary, user = _personal_args(tmp_path)

    with pytest.raises(RuntimeError, match="f2 拉取「我的喜欢」失败") as ei:
        asyncio.run(
            stages._fetch_personal_stage(
                db, task, opts, tmp_path, "like", user, 0, summary, _status_of("running")
            )
        )

    assert "cookie 失效或被风控" in str(ei.value)
    assert task.result["fetch"]["failed"] == 1
    assert task.result["stage"] == "download"


# ── _fetch_collects_by_folder_stage ──────────────────────────────


def _patch_collect_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    download_fn: Any,
    status: Any,
    merge: dict[str, Any] | None = None,
    stats_seq: list[dict[str, int]] | None = None,
) -> tuple[_FakeDb, TaskQueue, dict[str, Any], list[tuple[str, str]]]:
    db = _FakeDb()
    task = _task()
    cookie_calls: list[tuple[str, str]] = []
    merge = merge or _merge_zero()
    seq = list(stats_seq or [{"files": 0, "bytes": 0}, {"files": 2, "bytes": 20}])

    def _tree_stats(_root: Path) -> dict[str, int]:
        return seq.pop(0) if len(seq) > 1 else seq[0]

    patch_f2(monkeypatch, "DEFAULT_F2_LIKE_ROOT", tmp_path / "like")
    patch_f2(monkeypatch, "DEFAULT_F2_COLLECT_ROOT", tmp_path / "collection")
    patch_f2(monkeypatch, "download_tree_stats", _tree_stats)
    patch_f2(monkeypatch, "merge_personal_duplicates", lambda: merge)
    patch_f2(monkeypatch, "download_collect_folders", download_fn)
    monkeypatch.setattr(stages, "known_library_aweme_ids", _async_const(set()))
    monkeypatch.setattr(
        stages,
        "ensure_personal_cookie",
        lambda f2_dir, label: cookie_calls.append((str(f2_dir), label)),
    )
    monkeypatch.setattr(stages, "_WATCH_INTERVAL", 0.01)
    return db, task, {}, cookie_calls


def _async_const(value: Any) -> Any:
    async def _inner(*_args: Any, **_kwargs: Any) -> Any:
        return value

    return _inner


def test_collects_by_folder_stage_requires_like_user(monkeypatch, tmp_path):
    db, task, summary, cookie_calls = _patch_collect_env(
        monkeypatch,
        tmp_path,
        download_fn=lambda *a, **k: pytest.fail("缺主页链接时不该启动下载"),
        status=_status_of("running"),
    )

    with pytest.raises(RuntimeError, match="未配置「我的主页链接」") as ei:
        asyncio.run(
            stages._fetch_collects_by_folder_stage(
                db, task, {}, tmp_path, "", ["111"], 0, summary, _status_of("running")
            )
        )

    assert "收藏列表只有本人可见" in str(ei.value)
    assert cookie_calls == []


def test_collects_by_folder_stage_watcher_stops_on_external_cancel(monkeypatch, tmp_path):
    """外部取消：watcher 把状态转成停止标记，下载线程看到后收手，阶段返回 True。"""
    seen: dict[str, Any] = {}

    def _download(
        f2_dir,
        user,
        collect_ids,
        max_counts=0,
        should_stop=None,
        on_progress=None,
        existing_aweme_ids=None,
        link_from_root=None,
    ):
        seen.update(
            {
                "collect_ids": list(collect_ids),
                "max_counts": max_counts,
                "existing_aweme_ids": set(existing_aweme_ids or set()),
                "link_from_root": str(link_from_root or ""),
            }
        )
        # 模拟下载线程：等 watcher 把 holder["stop"] 置位（最多 2 秒，避免挂死）
        started = time.monotonic()
        while not should_stop() and time.monotonic() - started < 2:
            time.sleep(0.001)
        stats = {
            "folders": [{"id": "111", "name": "秘书OL", "total": 2, "works": 1, "skipped_existing": 0}],
            "works": 1,
            "total_works": 2,
            "stopped": should_stop(),
            "missing_folders": [],
            "skipped_existing": 0,
            "skipped_existing_ids": [],
            "skipped_ids_truncated": False,
            "prelinked": 0,
        }
        if on_progress is not None:
            on_progress(stats)
        seen["stop_requested"] = bool(should_stop())
        return stats

    status = _status_of("cancelled")
    db, task, summary, cookie_calls = _patch_collect_env(
        monkeypatch,
        tmp_path,
        download_fn=_download,
        status=status,
        merge=_merge_zero(),
    )

    interrupted = asyncio.run(
        stages._fetch_collects_by_folder_stage(
            db, task, {"fetch_mode": "collection"}, tmp_path, "MS4wLjABAAAAme", ["111", "222"], 10,
            summary, status,
        )
    )

    assert seen["stop_requested"] is True
    assert seen["collect_ids"] == ["111", "222"]
    assert seen["max_counts"] == 10
    assert seen["existing_aweme_ids"] == set()
    assert seen["link_from_root"] == str(tmp_path / "like")
    assert interrupted is True
    assert task.status == "cancelled"
    assert task.result["stage"] == "download"
    assert task.progress == stages._PROGRESS_AFTER_DOWNLOAD
    # holder 里记录到的夹数/作品数落到任务行
    assert task.done == 1
    assert task.total == 2
    fetched = task.result["fetch"]
    assert fetched["collect"]["works"] == 1
    assert fetched["collect"]["stopped"] is True
    assert fetched["collect"]["per_folder_max_counts"] == 10
    assert fetched["downloaded"]["added"] == 2
    assert cookie_calls and cookie_calls[0][1] == "我的收藏（2 个收藏夹）"
    assert db.commits >= 2
    assert db.rolled_back == 0


def test_collects_by_folder_stage_warns_on_truncated_ids_and_logs_merge(monkeypatch, tmp_path):
    """跳过 ID 被截断 / 跨模式合并有样本时：结果字段完整保留，流程正常继续。"""

    def _download(
        f2_dir,
        user,
        collect_ids,
        max_counts=0,
        should_stop=None,
        on_progress=None,
        existing_aweme_ids=None,
        link_from_root=None,
    ):
        stats = {
            "folders": [{"id": "111", "name": "秘书OL", "total": 2, "works": 2, "skipped_existing": 2}],
            "works": 2,
            "total_works": 2,
            "stopped": False,
            "missing_folders": ["999"],
            "skipped_existing": 2,
            "skipped_existing_ids": ["a1", "a2"],
            "skipped_ids_truncated": True,
            "prelinked": 1,
        }
        if on_progress is not None:
            on_progress(stats)
        return stats

    merge = {
        "linked": 2,
        "conflict": 1,
        "failed": 1,
        "saved_bytes": 1048576,
        "samples": ["x.jpg", "y.jpg"],
    }
    db, task, summary, _ = _patch_collect_env(
        monkeypatch,
        tmp_path,
        download_fn=_download,
        status=_status_of("running"),
        merge=merge,
    )

    interrupted = asyncio.run(
        stages._fetch_collects_by_folder_stage(
            db, task, {"fetch_mode": "collection"}, tmp_path, "MS4wLjABAAAAme", ["111"], 0,
            summary, _status_of("running"),
        )
    )

    assert interrupted is False
    assert task.status == "running"
    collected = task.result["fetch"]["collect"]
    assert collected["missing_folders"] == ["999"]
    assert collected["skipped_ids_truncated"] is True
    assert collected["skipped_existing_ids"] == ["a1", "a2"]
    assert collected["skipped_existing"] == 2
    assert collected["prelinked"] == 1
    assert task.result["fetch"]["merge"] == merge
    assert task.done == 1 and task.total == 1
    assert db.rolled_back == 0


def test_collects_by_folder_stage_watcher_commit_failure_is_tolerated(monkeypatch, tmp_path):
    """watcher 落库失败（SQLite 锁）：回滚后下一轮重试，不能拖垮下载阶段。"""
    db = _FakeDb(fail_commits={2})  # 第 1 次是阶段初始落库；第 2 次是首次 watcher 落库

    def _download(
        f2_dir,
        user,
        collect_ids,
        max_counts=0,
        should_stop=None,
        on_progress=None,
        existing_aweme_ids=None,
        link_from_root=None,
    ):
        # 等 watcher 至少成功落库一轮（第 3 次 commit）
        started = time.monotonic()
        while db.commits < 3 and time.monotonic() - started < 2:
            time.sleep(0.002)
        stats = {
            "folders": [],
            "works": 0,
            "total_works": 0,
            "stopped": False,
            "missing_folders": [],
            "skipped_existing": 0,
            "skipped_existing_ids": [],
            "skipped_ids_truncated": False,
            "prelinked": 0,
        }
        return stats

    # 复用环境打桩，但保留自定义 db（_patch_collect_env 会新建 db，这里手工接线）
    task = _task()
    summary: dict[str, Any] = {}
    patch_f2(monkeypatch, "DEFAULT_F2_LIKE_ROOT", tmp_path / "like")
    patch_f2(monkeypatch, "DEFAULT_F2_COLLECT_ROOT", tmp_path / "collection")
    patch_f2(
        monkeypatch,
        "download_tree_stats",
        lambda _root: {"files": 0, "bytes": 0},
    )
    patch_f2(monkeypatch, "merge_personal_duplicates", _merge_zero)
    patch_f2(monkeypatch, "download_collect_folders", _download)
    monkeypatch.setattr(stages, "known_library_aweme_ids", _async_const(set()))
    monkeypatch.setattr(stages, "ensure_personal_cookie", lambda _dir, _label: None)
    monkeypatch.setattr(stages, "_WATCH_INTERVAL", 0.01)

    interrupted = asyncio.run(
        stages._fetch_collects_by_folder_stage(
            db, task, {"fetch_mode": "collection"}, tmp_path, "MS4wLjABAAAAme", ["111"], 0,
            summary, _status_of("running"),
        )
    )

    assert interrupted is False
    assert db.rolled_back == 1  # 失败的那次 commit 被回滚
    assert db.commits >= 3
    assert task.result["stage"] == "download"


def test_collect_progress_and_pct_boundaries():
    """进度结构归一化与百分比边界（分母未知/完成/超额/非法值）。"""
    assert stages._collect_progress(
        {"works": "3", "total_works": None, "folders": None, "current": None}
    ) == {"works": 3, "total_works": 0, "folders": [], "current": ""}
    assert stages._collect_progress({}) == {"works": 0, "total_works": 0, "folders": [], "current": ""}

    # 分母未知：给 1% 起步，不能长时间停在 0%
    assert stages._collect_progress_pct({"total_works": 0, "works": 5}) == 1
    assert stages._collect_progress_pct({}) == 1
    # 分母已知：按比例落在 1~40% 之间，超额工作量按 100% 夹紧
    assert stages._collect_progress_pct({"total_works": 10, "works": 0}) == 1
    assert stages._collect_progress_pct({"total_works": 10, "works": 5}) == 20
    assert stages._collect_progress_pct({"total_works": 10, "works": 10}) == 40
    assert stages._collect_progress_pct({"total_works": 10, "works": 99}) == 40


# ── _fetch_posts_stage ───────────────────────────────────────────


def _patch_posts_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    watch: Any,
    profile_interval: str = "all",
    fetch_interval: str = "2026-01-01|2026-01-14",
) -> dict[str, Any]:
    """打桩发布模式下载环境，返回记录调用的字典。"""
    record: dict[str, Any] = {"intervals": [], "commands": [], "run_calls": 0}
    patch_f2(monkeypatch, "DEFAULT_F2_ROOT", tmp_path / "post")
    patch_f2(monkeypatch, "DEFAULT_F2_DOWNLOAD_ROOT", tmp_path / "Download")
    patch_f2(monkeypatch, "author_last_download", lambda _root: {})
    patch_f2(monkeypatch, "download_tree_stats", lambda _root: {"files": 0, "bytes": 0})
    patch_f2(monkeypatch, "profile_display", lambda author: author.get("nickname") or "作者")
    patch_f2(monkeypatch, "normalize_author", lambda name: str(name).strip())

    def _compute_fetch_interval(days: int, last_at: Any) -> str:
        record["intervals"].append(("fetch", days, last_at))
        return fetch_interval

    def _compute_profile_interval(days: int, last_at: Any) -> str:
        record["intervals"].append(("profile", days, last_at))
        return profile_interval

    def _build_cmd(author: dict, download_root: Any, interval: str) -> list[str]:
        record["commands"].append((author, str(download_root), interval))
        return ["python", "-m", "f2", "dy", "-u", author.get("sec_user_id", ""), "-i", interval]

    patch_f2(monkeypatch, "compute_fetch_interval", _compute_fetch_interval)
    patch_f2(monkeypatch, "compute_profile_interval", _compute_profile_interval)
    patch_f2(monkeypatch, "build_f2_command", _build_cmd)

    def _run_subprocess(cmd: list[str], cwd: Path) -> int:
        record["run_calls"] += 1
        return 0

    monkeypatch.setattr(stages, "_run_subprocess", _run_subprocess)
    monkeypatch.setattr(stages, "_watch_download", watch)
    return record


def _watch_ok(rc: int = 0, stats: dict[str, int] | None = None) -> Any:
    async def _watch(db, task, future, root, baseline, opts, progress_at=None, extra=None, result_extra=None):
        await future  # 等线程内假子进程收尾
        assert progress_at is not None
        assert progress_at(1.0) >= 1
        return rc, (stats or {"files": 0, "bytes": 0})

    return _watch


@pytest.mark.parametrize(
    ("profiles", "expected_kind"),
    [
        ([], "fetch"),
        ([f"https://www.douyin.com/user/{SEC}"], "profile"),
    ],
)
def test_posts_stage_uses_interval_by_download_mode(monkeypatch, tmp_path, profiles, expected_kind):
    """未点名博主用日期窗口；点名博主首次全量（compute_profile_interval）。"""
    record = _patch_posts_env(monkeypatch, tmp_path, watch=_watch_ok())
    db = _FakeDb()
    task = _task()
    summary: dict[str, Any] = {"total": 0, "ok": 0, "failed": 0, "aborted": False}
    targets = [{"sec_user_id": "sec1", "nickname": "里香1√"}]

    interrupted = asyncio.run(
        stages._fetch_posts_stage(
            db, task, {"fetch_mode": "post"}, targets, profiles, 7, tmp_path, summary, _status_of("running")
        )
    )

    assert interrupted is False
    assert record["intervals"][0][0] == expected_kind
    assert record["intervals"][0][1] == 7
    assert summary["ok"] == 1 and summary["failed"] == 0
    assert summary["total"] == 1
    assert task.done == 1 and task.total == 1
    assert task.progress == stages._PROGRESS_AFTER_DOWNLOAD
    # 命令带上解析出的窗口
    assert record["commands"][0][2] == ("all" if expected_kind == "profile" else "2026-01-01|2026-01-14")


def test_posts_stage_isolates_single_author_watch_exception(monkeypatch, tmp_path):
    """单作者下载期间抛异常：记一条失败继续下一位；全部失败才让任务显式失败。"""
    watch_calls: list[int] = []

    async def _watch(db, task, future, root, baseline, opts, progress_at=None, extra=None, result_extra=None):
        watch_calls.append(1)
        await future
        raise RuntimeError("子进程启动失败")

    _patch_posts_env(monkeypatch, tmp_path, watch=_watch)
    db = _FakeDb()
    task = _task()
    summary: dict[str, Any] = {"total": 0, "ok": 0, "failed": 0, "aborted": False}
    targets = [
        {"sec_user_id": "sec1", "nickname": "里香1√"},
    ]

    with pytest.raises(RuntimeError, match="f2 下载全部失败") as ei:
        asyncio.run(
            stages._fetch_posts_stage(
                db, task, {"fetch_mode": "post"}, targets, [], 7, tmp_path, summary, _status_of("running")
            )
        )

    assert len(watch_calls) == 1
    assert summary["failed"] == 1 and summary["ok"] == 0
    assert task.done == 1
    assert task.result["stage"] == "download"
    assert task.result["fetch"]["failed"] == 1
    assert "仅入库" in str(ei.value)


def test_posts_stage_partial_failure_succeeds(monkeypatch, tmp_path):
    """两个作者一成一败：不抛错，按成功数继续后续入库。"""
    watch_results = iter([0, 1])

    async def _watch(db, task, future, root, baseline, opts, progress_at=None, extra=None, result_extra=None):
        await future
        return next(watch_results), {"files": 0, "bytes": 0}

    _patch_posts_env(monkeypatch, tmp_path, watch=_watch)
    db = _FakeDb()
    task = _task()
    summary: dict[str, Any] = {"total": 0, "ok": 0, "failed": 0, "aborted": False}
    targets = [
        {"sec_user_id": "sec1", "nickname": "A"},
        {"sec_user_id": "sec2", "nickname": "B"},
    ]

    interrupted = asyncio.run(
        stages._fetch_posts_stage(
            db, task, {"fetch_mode": "post"}, targets, [], 7, tmp_path, summary, _status_of("running")
        )
    )

    assert interrupted is False
    assert summary["ok"] == 1 and summary["failed"] == 1
    assert summary["total"] == 2
    assert task.done == 2
    # 每个作者结束都会推进度（40 * 2 / 2）
    assert task.progress == stages._PROGRESS_AFTER_DOWNLOAD


def test_posts_stage_stops_before_next_author_when_cancelled(monkeypatch, tmp_path):
    """第 1 位作者下载完后任务被取消：不再下第 2 位，落库 cancelled 并返回 True。"""
    watch_calls: list[int] = []

    async def _watch(db, task, future, root, baseline, opts, progress_at=None, extra=None, result_extra=None):
        watch_calls.append(1)
        await future
        return 0, {"files": 0, "bytes": 0}

    _patch_posts_env(monkeypatch, tmp_path, watch=_watch)
    status = _status_of("running", values=["running", "cancelled", "cancelled"])
    db = _FakeDb()
    task = _task()
    summary: dict[str, Any] = {"total": 0, "ok": 0, "failed": 0, "aborted": False}
    targets = [
        {"sec_user_id": "sec1", "nickname": "A"},
        {"sec_user_id": "sec2", "nickname": "B"},
    ]

    interrupted = asyncio.run(
        stages._fetch_posts_stage(
            db, task, {"fetch_mode": "post"}, targets, [], 7, tmp_path, summary, status
        )
    )

    assert interrupted is True
    assert summary["aborted"] is True
    assert summary["ok"] == 1 and summary["total"] == 2
    assert len(watch_calls) == 1  # 第 2 位作者未启动
    assert task.status == "cancelled"
    assert task.result["stage"] == "download"
    assert task.result["fetch"]["aborted"] is True


# ── _select_post_targets ─────────────────────────────────────────


def test_select_post_targets_named_profiles_bypass_f2_whitelist():
    """点名博主（完整链接）直接成为下载目标，即使 f2 用户库为空。"""
    targets = stages._select_post_targets(
        [f"https://www.douyin.com/user/{SEC}"], [], None, None
    )
    assert [t["sec_user_id"] for t in targets] == [SEC]


def test_select_post_targets_rejects_all_invalid_profiles():
    """抖音号与短链都不支持：错误里列出所有无法识别的输入。"""
    with pytest.raises(RuntimeError, match="无法识别的博主") as ei:
        stages._select_post_targets(["72906514384", "https://v.douyin.com/abc"], [], None, None)
    msg = str(ei.value)
    assert "72906514384" in msg and "v.douyin.com/abc" in msg
    assert "完整主页链接" in msg


def test_select_post_targets_accepts_raw_sec_user_id():
    targets = stages._select_post_targets([SEC], [], None, None)
    assert targets[0]["sec_user_id"] == SEC
    assert targets[0]["nickname"] == ""


def test_select_post_targets_narrows_known_authors_and_applies_limit():
    """未点名时走白名单：authors 可再收窄；fetch_limit 截断到前 N 位。"""
    known = [
        {"sec_user_id": "s1", "nickname": "里香1√", "aweme_count": 1},
        {"sec_user_id": "s2", "nickname": "娜娜瑜√", "aweme_count": 1},
        {"sec_user_id": "s3", "nickname": "唐思瑶ya", "aweme_count": 1},
    ]
    assert [t["nickname"] for t in stages._select_post_targets([], known, None, 2)] == [
        "里香1√",
        "娜娜瑜√",
    ]
    assert [t["nickname"] for t in stages._select_post_targets([], known, {"里香"}, None)] == [
        "里香1√"
    ]


def test_select_post_targets_reports_empty_user_library():
    """点名的作者不在 f2 用户库且用户库为空：明确说「当前 f2 用户库为空」。"""
    with pytest.raises(RuntimeError, match="不在 f2 用户库里") as ei:
        stages._select_post_targets([], [], {"唐思瑶ya"}, None)
    assert "当前 f2 用户库为空" in str(ei.value)


def test_select_post_targets_truncates_available_account_list():
    """用户库账号超过 10 个时只列前 10 个并用省略号，避免错误消息过长。"""
    known = [
        {"sec_user_id": f"s{i}", "nickname": f"作者{i:02d}", "aweme_count": 1} for i in range(12)
    ]
    with pytest.raises(RuntimeError, match="不在 f2 用户库里") as ei:
        stages._select_post_targets([], known, {"查无此人"}, None)
    msg = str(ei.value)
    assert "当前 f2 认识 12 个账号" in msg
    assert "作者00" in msg and "作者10" not in msg
    assert "…" in msg
