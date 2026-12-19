"""小红书关注同步与博主排期的补充边界用例。

关注同步：关闭浏览器异常、任务取消、关注行 UID 全空、旧博主 UID/昵称补全、
无 UID 记未知、每 50 行进度落库。
博主排期：关注状态校验、404、max_notes/间隔变更/启停的 next_run_at 计算、
批量补齐跳过规则与全量历史任务过滤。
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.config import settings
from app.database import async_session
from app.models.person import Blogger
from app.models.scraper import XhsAuthorSchedule
from app.models.task import TaskQueue
from app.schemas.scraper import XhsAuthorScheduleUpdate
from app.services.scraper import xhs_author_schedules as sched
from app.services.task_runners import xhs_follow_sync as sync
from app.services.task_runners.common import PermanentTaskError
from app.utils.time import utcnow


def _write_cookie(tmp_path):
    cookie_dir = tmp_path / "cookies"
    cookie_dir.mkdir(parents=True, exist_ok=True)
    (cookie_dir / "xiaohongshu_cookies.json").write_text("[]", encoding="utf-8")


class _FakeScraper:
    rows: list[dict] = []
    close_exc: Exception | None = None
    closed = 0

    def __init__(self, **_kw):
        pass

    def list_following_sync(self, **_kw):
        return list(type(self).rows)

    def close_sync(self):
        type(self).closed += 1
        if type(self).close_exc is not None:
            raise type(self).close_exc


def _make_task(**overrides) -> TaskQueue:
    payload = {
        "type": "xhs_follow_sync",
        "status": "pending",
        "progress": 0,
        "total": 0,
        "done": 0,
        "result": {},
        "max_retries": 2,
    }
    payload.update(overrides)
    return TaskQueue(**payload)


def test_profile_uid_helpers():
    assert sync._profile_url("uid1") == "https://www.xiaohongshu.com/user/profile/uid1"
    assert sync._profile_uid("https://www.xiaohongshu.com/user/profile/uid1/?x=1") == "uid1"
    assert sync._profile_uid("https://www.xiaohongshu.com/user/profile/") == ""
    assert sync._profile_uid("https://www.xiaohongshu.com/explore/abc") == ""
    assert sync._profile_uid(None) == ""


async def test_execute_close_browser_error_is_swallowed(client, tmp_path, monkeypatch):
    _write_cookie(tmp_path)
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    monkeypatch.setattr("app.scrapers.xiaohongshu.XiaohongshuScraper", _FakeScraper)
    _FakeScraper.rows = [{"uid": "u1", "nickname": "新博主"}]
    _FakeScraper.close_exc = RuntimeError("browser already closed")
    _FakeScraper.closed = 0

    async with async_session() as db:
        task = _make_task()
        db.add(task)
        await db.commit()
        await db.refresh(task)
        await sync.execute_xhs_follow_sync(db, task)
        await db.refresh(task)
    assert _FakeScraper.closed == 1
    assert task.progress == 100
    assert task.result["created"] == 1


async def test_execute_cancelled_after_fetch_marks_cancelled(client, tmp_path, monkeypatch):
    _write_cookie(tmp_path)
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    monkeypatch.setattr("app.scrapers.xiaohongshu.XiaohongshuScraper", _FakeScraper)
    _FakeScraper.close_exc = None
    _FakeScraper.rows = [{"uid": "u1", "nickname": "新博主"}]

    async def cancelled(_db, _task):
        return True

    monkeypatch.setattr(sync, "is_cancelled", cancelled)
    async with async_session() as db:
        task = _make_task()
        db.add(task)
        await db.commit()
        await db.refresh(task)
        await sync.execute_xhs_follow_sync(db, task)
        await db.refresh(task)
        assert task.status == "cancelled"
        assert task.updated_at is not None
        rows = (await db.execute(select(Blogger))).scalars().all()
        assert rows == []


async def test_execute_all_rows_missing_uid_raises(client, tmp_path, monkeypatch):
    _write_cookie(tmp_path)
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    monkeypatch.setattr("app.scrapers.xiaohongshu.XiaohongshuScraper", _FakeScraper)
    _FakeScraper.close_exc = None
    _FakeScraper.rows = [{"uid": "  ", "nickname": "坏数据"}]
    async with async_session() as db:
        task = _make_task()
        db.add(task)
        await db.commit()
        await db.refresh(task)
        with pytest.raises(PermanentTaskError, match="未解析到有效 UID"):
            await sync.execute_xhs_follow_sync(db, task)


async def test_execute_fills_old_blogger_fields_and_tracks_unknown(client, tmp_path, monkeypatch):
    _write_cookie(tmp_path)
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    monkeypatch.setattr("app.scrapers.xiaohongshu.XiaohongshuScraper", _FakeScraper)
    _FakeScraper.close_exc = None
    _FakeScraper.rows = [
        {"uid": "u1", "nickname": "新昵称1"},
        {"uid": "u2", "nickname": "新昵称2"},
        {"uid": "u3", "nickname": "   "},
        {"uid": "", "nickname": "坏数据"},
    ]
    async with async_session() as db:
        db.add(
            Blogger(
                name="已有昵称",
                platform="xiaohongshu",
                platform_user_id="u1",
                profile_url="https://www.xiaohongshu.com/user/profile/u1",
            )
        )
        # 旧数据只有主页链接（带 query），应被 uid 兜底匹配并补全平台 UID 与空昵称
        db.add(
            Blogger(
                name="",
                platform="xiaohongshu",
                platform_user_id="",
                profile_url="https://www.xiaohongshu.com/user/profile/u2?x=1",
            )
        )
        # 完全无身份：关注状态记为未知 NULL，不误判为未关注
        db.add(
            Blogger(
                name="无身份博主",
                platform="xiaohongshu",
                platform_user_id="",
                profile_url="",
            )
        )
        task = _make_task()
        db.add(task)
        await db.commit()
        await db.refresh(task)
        await sync.execute_xhs_follow_sync(db, task)
        await db.refresh(task)

        assert task.result["following_total"] == 4
        assert task.result["created"] == 1
        assert task.result["updated"] == 1
        assert task.result["unchanged"] == 1
        assert task.result["skipped"] == 1
        assert task.result["followed"] == 3
        assert task.result["not_followed"] == 0
        assert task.result["unknown"] == 1
        assert "跳过 1 位" in task.result["message"]

        rows = (await db.execute(select(Blogger))).scalars().all()
        by_uid = {row.platform_user_id: row for row in rows if row.platform_user_id}
        assert by_uid["u1"].name == "已有昵称"
        assert by_uid["u2"].name == "新昵称2"
        assert by_uid["u2"].profile_url.startswith("https://www.xiaohongshu.com/user/profile/u2")
        assert by_uid["u3"].name == "u3"
        unknown = next(row for row in rows if row.name == "无身份博主")
        assert unknown.xhs_followed is None
        assert unknown.xhs_follow_synced_at is not None


async def test_execute_progress_commits_at_every_fifty_rows(client, tmp_path, monkeypatch):
    _write_cookie(tmp_path)
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    monkeypatch.setattr("app.scrapers.xiaohongshu.XiaohongshuScraper", _FakeScraper)
    _FakeScraper.close_exc = None
    _FakeScraper.rows = [{"uid": f"uid-{i:03d}", "nickname": f"博主{i}"} for i in range(1, 52)]
    async with async_session() as db:
        task = _make_task()
        db.add(task)
        await db.commit()
        await db.refresh(task)
        await sync.execute_xhs_follow_sync(db, task)
        await db.refresh(task)
    assert task.total == 51
    assert task.done == 51
    assert task.progress == 100
    assert task.result["created"] == 51
    assert task.result["skipped"] == 0


# ---------- 小红书博主排期 ----------


async def _seed_blogger(**overrides) -> int:
    payload = {
        "name": "小红书博主",
        "platform": "xiaohongshu",
        "platform_user_id": "u1",
        "profile_url": "https://www.xiaohongshu.com/user/profile/u1",
        "xhs_followed": True,
    }
    payload.update(overrides)
    async with async_session() as db:
        row = Blogger(**payload)
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row.id


async def _seed_schedule(db, blogger_id: int, **overrides) -> XhsAuthorSchedule:
    payload = {
        "blogger_id": blogger_id,
        "enabled": True,
        "interval_minutes": 60,
        "max_notes": 30,
        "next_run_at": utcnow(),
    }
    payload.update(overrides)
    row = XhsAuthorSchedule(**payload)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


def test_validate_blogger_and_canonical_url():
    assert sched._canonical_profile_url("u1") == "https://www.xiaohongshu.com/user/profile/u1"
    with pytest.raises(HTTPException) as missing:
        sched._validate_blogger(None)
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException) as wrong_platform:
        sched._validate_blogger(Blogger(name="抖音", platform="douyin", platform_user_id="d1"))
    assert wrong_platform.value.status_code == 400
    unfollowed = Blogger(
        name="取关",
        platform="xiaohongshu",
        platform_user_id="u1",
        xhs_followed=False,
    )
    with pytest.raises(HTTPException) as followed:
        sched._validate_blogger(unfollowed)
    assert followed.value.status_code == 400
    with pytest.raises(HTTPException) as legacy_unfollowed:
        sched._validate_blogger(unfollowed, require_followed=False)
    assert legacy_unfollowed.value.status_code == 400
    # 升级前历史排期（关注状态 NULL）按旧行为允许执行
    legacy = Blogger(
        name="历史",
        platform="xiaohongshu",
        platform_user_id="u1",
        xhs_followed=None,
    )
    assert sched._validate_blogger(legacy, require_followed=False) is legacy
    no_identity = Blogger(
        name="无身份",
        platform="xiaohongshu",
        profile_url="",
        platform_user_id="",
        xhs_followed=True,
    )
    with pytest.raises(HTTPException) as identity:
        sched._validate_blogger(no_identity)
    assert identity.value.status_code == 400


async def test_update_schedule_404_and_next_run_transitions(client):
    async with async_session() as db:
        with pytest.raises(HTTPException) as missing_update:
            await sched.update_schedule(db, 123, XhsAuthorScheduleUpdate(enabled=False))
        assert missing_update.value.status_code == 404
        with pytest.raises(HTTPException) as missing_delete:
            await sched.delete_schedule(db, 123)
        assert missing_delete.value.status_code == 404
        with pytest.raises(HTTPException) as missing_run:
            await sched.run_schedule_now(db, 123)
        assert missing_run.value.status_code == 404

    blogger_id = await _seed_blogger()
    async with async_session() as db:
        row = await _seed_schedule(db, blogger_id)
        await db.commit()
        original_next = row.next_run_at

        # 只改 max_notes：不影响 next_run_at
        out = await sched.update_schedule(db, row.id, XhsAuthorScheduleUpdate(max_notes=12))
        assert out["max_notes"] == 12
        assert out["next_run_at"] == original_next

        # 启用状态下改间隔：从当前时间按新间隔重算
        out = await sched.update_schedule(db, row.id, XhsAuthorScheduleUpdate(interval_minutes=120))
        assert out["next_run_at"] > utcnow() + timedelta(minutes=110)

        # 启用状态下同时传 enabled=True 与间隔变更：走 enabled+interval_changed 分支
        out = await sched.update_schedule(
            db, row.id, XhsAuthorScheduleUpdate(enabled=True, interval_minutes=90)
        )
        assert out["next_run_at"] > utcnow() + timedelta(minutes=80)

        # 停用清空 next_run_at
        out = await sched.update_schedule(db, row.id, XhsAuthorScheduleUpdate(enabled=False))
        assert out["next_run_at"] is None

        # 停用态改间隔不应提前到期
        out = await sched.update_schedule(db, row.id, XhsAuthorScheduleUpdate(interval_minutes=45))
        assert out["next_run_at"] is None


async def test_ensure_schedules_skips_and_bulk_full_history(client, monkeypatch):
    b_enabled = await _seed_blogger(name="已有启用", platform_user_id="u1")
    b_disabled = await _seed_blogger(name="已有停用", platform_user_id="u2")
    b_new = await _seed_blogger(name="新建排期", platform_user_id="u3")
    b_no_identity = await _seed_blogger(name="缺身份", platform_user_id="", profile_url="")
    b_unfollowed = await _seed_blogger(name="已取关", platform_user_id="u4", xhs_followed=False)
    b_douyin = await _seed_blogger(name="抖音", platform="douyin", platform_user_id="d1")
    async with async_session() as db:
        await _seed_schedule(db, b_enabled, enabled=True)
        await _seed_schedule(db, b_disabled, enabled=False, next_run_at=None)
        await db.commit()

    async with async_session() as db:
        empty = await sched.ensure_schedules_for_bloggers(db, [], 60, 30)
        assert empty == {"created": 0, "enabled": 0, "skipped": 0}

        ids = [
            b_enabled,
            b_disabled,
            b_new,
            b_no_identity,
            b_unfollowed,
            b_douyin,
            99999,
        ]
        out = await sched.ensure_schedules_for_bloggers(db, ids, 60, 30, enable_existing=False)
        assert out == {"created": 1, "enabled": 0, "skipped": 6}

        out = await sched.ensure_schedules_for_bloggers(db, ids, 60, 30, enable_existing=True)
        assert out == {"created": 0, "enabled": 1, "skipped": 6}

    captured: list = []

    async def fake_create(_db, data):
        captured.append(data)
        return SimpleNamespace(id=7, status="pending")

    monkeypatch.setattr(sched, "create_scraper_task", fake_create)
    async with async_session() as db:
        out = await sched.create_full_history_task(db, blogger_ids=[b_new])
        assert out["task_id"] == 7
        assert out["blogger_count"] == 1
        data = captured[0]
        assert data.collect_mode == "user_batch"
        assert data.fetch_all_history is True
        assert data.blogger_ids == [b_new]

        with pytest.raises(HTTPException) as none_eligible:
            await sched.create_full_history_task(db, blogger_ids=[b_unfollowed])
        assert none_eligible.value.status_code == 400
