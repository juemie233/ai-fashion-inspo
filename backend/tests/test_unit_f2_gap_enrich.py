"""博主资料补全任务中与 f2 作者补全相关的分支测试。

针对 ``app/services/task_runners/enrich_blogger_profile.py``：
- 空任务/无可补全博主的收尾；
- 目标博主已被删除时的失败明细；
- 取消检查点在循环开始前命中 → 保留 cancelled；
- 抖音深度补全（f2 -M one / 浏览器兜底）的三条分支：
  成功但字段没变、失败原因追加、单次任务名额用尽；
- 小红书补全失败计数，以及浏览器关闭异常不能覆盖任务结果。

外部依赖全部打桩：不读真实 f2 用户库、不启浏览器、不发网络请求。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.config import settings
from app.database import async_session
from app.models.person import Blogger
from app.models.task import TaskQueue
from app.services.task_runners import enrich_blogger_profile as ebp


async def _new_blogger(name: str, platform: str = "douyin", **fields: Any) -> int:
    """直接建博主行（避免 API 自动补主页链接等副作用，精确控制缺口字段）。"""
    async with async_session() as db:
        blogger = Blogger(name=name, platform=platform, **fields)
        db.add(blogger)
        await db.commit()
        await db.refresh(blogger)
        return int(blogger.id)


async def _run_task(blogger_ids: list[int], *, deep: bool = False) -> TaskQueue:
    """建一条补全任务并执行，返回执行后的任务行（会话内快照）。"""
    async with async_session() as db:
        task = TaskQueue(
            type="enrich_blogger_profile",
            status="running",
            progress=0,
            total=len(blogger_ids),
            done=0,
            result={"blogger_ids": list(blogger_ids), "deep": deep},
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)
        task_id = task.id
        await ebp.execute_enrich_blogger_profile(db, task)
    async with async_session() as db:
        stored = await db.get(TaskQueue, task_id)
        assert stored is not None
        return stored


def _patch_douyin_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    """让抖音离线回填保持空操作（专测后续深度补全/取消分支）。"""
    monkeypatch.setattr(ebp, "load_f2_profile_map", lambda: {})

    async def _no_ids(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"filled": 0, "details": []}

    async def _no_profile(_db: Any, blogger: Any, _profiles: Any = None) -> dict[str, Any]:
        return {
            "blogger_id": blogger.id,
            "name": blogger.name,
            "status": "skipped",
            "reason": "没有可回填的资料",
            "updated_fields": [],
        }

    monkeypatch.setattr(ebp, "backfill_douyin_ids_from_f2", _no_ids)
    monkeypatch.setattr(ebp, "backfill_douyin_profile_from_f2", _no_profile)


# ═══════════════════════════════════════════════════════════════
#  收尾 / 缺失博主 / 取消检查点
# ═══════════════════════════════════════════════════════════════


async def test_create_enrich_task_returns_none_when_no_bloggers_missing(client):
    """库里没有缺口博主：不创建空任务（返回 (None, 0)）。"""
    async with async_session() as db:
        task, total = await ebp.create_enrich_blogger_profile_task(db, None)
    assert task is None
    assert total == 0


async def test_execute_enrich_with_empty_ids_finishes_without_work(client):
    """任务里没有目标 id：直接标 100% 并写「无可补全的博主」，不查 f2/浏览器。"""
    stored = await _run_task([])

    assert stored.progress == 100
    assert stored.result["results"] == []
    assert stored.result["message"] == "无可补全的博主"


async def test_execute_enrich_records_deleted_blogger_as_failed(client):
    """目标博主已被删除：记一条失败明细，不中断其余博主/不抛异常。"""
    stored = await _run_task([999999])

    assert stored.done == 1
    assert stored.progress == 100
    assert stored.result["failed"] == 1
    assert stored.result["updated"] == 0
    item = stored.result["results"][0]
    assert item["blogger_id"] == 999999
    assert item["name"] == "# 999999"
    assert item["status"] == "failed"
    assert "博主不存在" in item["reason"]


async def test_execute_enrich_cancelled_before_loop_stops_with_cancelled_status(
    client, monkeypatch
):
    """循环开始前任务已被取消：一条都不处理，状态保留 cancelled。"""
    blogger_id = await _new_blogger("取消检查博", platform_user_id="MS4x_cancel")
    _patch_douyin_noop(monkeypatch)

    async def _always_cancelled(_db: Any, _task: Any) -> bool:
        return True

    monkeypatch.setattr(ebp, "is_cancelled", _always_cancelled)

    stored = await _run_task([blogger_id])

    assert stored.status == "cancelled"
    assert stored.result["cancelled"] is True
    assert stored.result["results"] == []
    assert stored.result["updated"] == 0
    assert stored.result["failed"] == 0
    assert stored.done == 0


# ═══════════════════════════════════════════════════════════════
#  抖音深度补全（f2 / 浏览器兜底）
# ═══════════════════════════════════════════════════════════════


async def test_execute_enrich_deep_ok_without_changes_keeps_skipped(client, monkeypatch):
    """深度解析返回 ok 但字段没变化：记录 deep_source，状态仍是 skipped（不虚报 updated）。"""
    blogger_id = await _new_blogger(
        "深度无变化博", platform_user_id="MS4x_deep_same"
    )
    _patch_douyin_noop(monkeypatch)

    async def _resolve_ok(_db: Any, _blogger: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "source": "f2_aweme", "reason": ""}

    monkeypatch.setattr(ebp, "resolve_douyin_profile", _resolve_ok)

    stored = await _run_task([blogger_id], deep=True)

    assert stored.result["deep_enabled"] is True
    assert stored.result["deep_attempted"] == 1
    assert stored.result["deep_updated"] == 0
    assert stored.result["updated"] == 0
    assert stored.result["skipped"] == 1
    item = stored.result["results"][0]
    assert item["status"] == "skipped"
    assert item["deep_source"] == "f2_aweme"


async def test_execute_enrich_deep_failure_appends_reason(client, monkeypatch):
    """深度解析失败：把失败原因追加进跳过原因里，不改变跳过状态。"""
    blogger_id = await _new_blogger(
        "深度失败博", platform_user_id="MS4x_deep_fail"
    )
    _patch_douyin_noop(monkeypatch)

    async def _resolve_fail(_db: Any, _blogger: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"ok": False, "source": "browser", "reason": "浏览器兜底失败"}

    monkeypatch.setattr(ebp, "resolve_douyin_profile", _resolve_fail)

    stored = await _run_task([blogger_id], deep=True)

    assert stored.result["deep_attempted"] == 1
    assert stored.result["deep_updated"] == 0
    assert stored.result["updated"] == 0
    assert stored.result["skipped"] == 1
    item = stored.result["results"][0]
    assert item["status"] == "skipped"
    assert "深度解析失败：浏览器兜底失败" in item["reason"]
    assert item["reason"].startswith("没有可回填的资料")


async def test_execute_enrich_deep_quota_exhausted_marks_remaining(client, monkeypatch):
    """单次任务深度补全名额用尽：第一位补上，第二位只记「名额已用完」并等待下次点击。"""
    first_id = await _new_blogger("名额博A", platform_user_id="MS4x_quota_a")
    second_id = await _new_blogger("名额博B", platform_user_id="MS4x_quota_b")
    _patch_douyin_noop(monkeypatch)
    monkeypatch.setattr(ebp, "DEEP_ENRICH_MAX_PER_TASK", 1)
    calls: list[int] = []

    async def _resolve_fill(db: Any, blogger: Any, **_kwargs: Any) -> dict[str, Any]:
        calls.append(int(blogger.id))
        blogger.profile_url = f"https://www.douyin.com/user/{blogger.platform_user_id}"
        blogger.ip_location = "浙江"
        await db.commit()
        return {"ok": True, "source": "f2_aweme", "reason": ""}

    monkeypatch.setattr(ebp, "resolve_douyin_profile", _resolve_fill)

    stored = await _run_task([first_id, second_id], deep=True)

    assert calls == [first_id]  # 第二位没有触发联网解析
    assert stored.result["deep_attempted"] == 1
    assert stored.result["deep_updated"] == 1
    assert stored.result["deep_remaining"] == 1
    assert stored.result["updated"] == 1
    assert stored.result["skipped"] == 1
    by_id = {item["blogger_id"]: item for item in stored.result["results"]}
    assert by_id[first_id]["status"] == "updated"
    assert set(by_id[first_id]["updated_fields"]) == {"profile_url", "ip_location"}
    assert by_id[first_id]["deep_source"] == "f2_aweme"
    assert by_id[second_id]["status"] == "skipped"
    assert "本轮深度补全名额已用完（1 位/次）" in by_id[second_id]["reason"]


# ═══════════════════════════════════════════════════════════════
#  小红书分支：失败计数与浏览器关闭异常
# ═══════════════════════════════════════════════════════════════


async def test_execute_enrich_xhs_failed_counts_and_close_error_tolerated(
    client, monkeypatch
):
    """小红书补全失败计入 failed；关闭浏览器抛异常只记日志，不影响任务结果。"""
    blogger_id = await _new_blogger("小红书失败博", platform="xiaohongshu")
    cookie_dir = Path(settings.storage_root) / "cookies"
    cookie_dir.mkdir(parents=True, exist_ok=True)
    (cookie_dir / "xiaohongshu_cookies.json").write_text("[]", encoding="utf-8")

    import app.scrapers.xiaohongshu as xhs_mod

    class _FakeScraper:
        def __init__(self, headless: bool = True, cookie_file: str | None = None) -> None:
            self.headless = headless
            self.cookie_file = cookie_file

        def list_following_sync(self) -> list[dict[str, Any]]:
            return []

        def close_sync(self) -> None:
            raise RuntimeError("close boom")

    monkeypatch.setattr(xhs_mod, "XiaohongshuScraper", _FakeScraper)

    async def _enrich_fail(_db: Any, blogger: Any, following: Any = None) -> dict[str, Any]:
        return {
            "blogger_id": blogger.id,
            "name": blogger.name,
            "status": "failed",
            "reason": "关注列表里找不到该博主",
        }

    monkeypatch.setattr(ebp, "enrich_one", _enrich_fail)

    stored = await _run_task([blogger_id])

    assert stored.result["failed"] == 1
    assert stored.result["updated"] == 0
    assert stored.result["skipped"] == 0
    assert stored.result["cancelled"] is False
    assert stored.done == 1
    assert stored.progress == 100
    item = stored.result["results"][0]
    assert item["status"] == "failed"
    assert "找不到该博主" in item["reason"]
