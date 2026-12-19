"""抖音关注同步的补充边界用例：在线拉取分支、博主 ID 解析与任务执行器错误分类。"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from app.config import settings
from app.database import async_session
from app.models.person import Blogger
from app.models.task import TaskQueue
from app.services.f2 import following as following_mod
from app.services.person.douyin_follow import blogger_sec_user_id, sync_douyin_follows
from app.services.task_runners import douyin_follow_sync as runner
from app.services.task_runners.common import PermanentTaskError


async def test_sync_without_following_list_calls_f2_and_marks_cookie_source(client, monkeypatch):
    calls: list[str] = []

    async def fake_fetch(raw_user, **_kwargs):
        calls.append(raw_user)
        return {
            "items": [
                {"sec_user_id": "sec-online-1", "nickname": "在线关注"},
                {"sec_user_id": "", "nickname": "坏条目"},
                "not-a-dict",
                {"nickname": "缺ID"},
            ],
            "total": 4,
            "cookie_source": "chrome",
        }

    monkeypatch.setattr(following_mod, "fetch_douyin_following", fake_fetch)
    monkeypatch.setattr(settings, "f2_like_user", "  https://www.douyin.com/user/me  ")

    async with async_session() as db:
        db.add(
            Blogger(
                name="在线关注博主",
                platform="douyin",
                platform_user_id="sec-online-1",
            )
        )
        db.add(Blogger(name="未关注博主", platform="douyin", platform_user_id="sec-other"))
        await db.commit()
        stats = await sync_douyin_follows(db)

    assert calls == ["https://www.douyin.com/user/me"]
    assert stats["following_total"] == 4
    assert stats["followed"] == 1
    assert stats["not_followed"] == 1
    assert stats["unknown"] == 0
    assert stats["cookie_source"] == "chrome"
    assert stats["synced_at"].endswith("Z")


async def test_sync_explicit_user_overrides_settings(client, monkeypatch):
    captured: list[str] = []

    async def fake_fetch(raw_user, **_kwargs):
        captured.append(raw_user)
        return {"items": [], "total": 0, "cookie_source": ""}

    monkeypatch.setattr(following_mod, "fetch_douyin_following", fake_fetch)
    monkeypatch.setattr(settings, "f2_like_user", "settings-user")

    async with async_session() as db:
        stats = await sync_douyin_follows(db, user="explicit-user")

    assert captured == ["explicit-user"]
    # total=0 时回退为条目数 0；空关注列表全部按未关注处理
    assert stats["following_total"] == 0
    assert stats["followed"] == 0
    assert stats["not_followed"] == 0


async def test_sync_empty_following_list_marks_existing_blogger_unfollowed(client):
    async with async_session() as db:
        db.add(
            Blogger(
                name="曾关注博主",
                platform="douyin",
                platform_user_id="sec-was-followed",
            )
        )
        await db.commit()
        stats = await sync_douyin_follows(db, following=[])

    assert stats["following_total"] == 0
    assert stats["not_followed"] == 1
    assert stats["unknown"] == 0

    async with async_session() as db:
        rows = (await db.execute(select(Blogger))).scalars().all()
        target = next(row for row in rows if row.name == "曾关注博主")
        assert target.douyin_followed is False
        assert target.douyin_follow_synced_at is not None


def test_blogger_sec_user_id_handles_whitespace_and_malformed_url():
    assert blogger_sec_user_id(Blogger(name="空白ID", platform="douyin", platform_user_id="   ")) is None
    assert (
        blogger_sec_user_id(
            Blogger(
                name="坏链接",
                platform="douyin",
                profile_url="https://www.douyin.com/not-a-user-link",
            )
        )
        is None
    )
    assert (
        blogger_sec_user_id(
            Blogger(
                name="带空格ID",
                platform="douyin",
                platform_user_id="  sec-trimmed  ",
            )
        )
        == "sec-trimmed"
    )


async def test_create_douyin_follow_sync_task_defaults():
    async with async_session() as db:
        task = await runner.create_douyin_follow_sync_task(db)
        assert task.id is not None
        assert task.type == "douyin_follow_sync"
        assert task.status == "pending"
        assert task.progress == 0
        assert task.total == 0
        assert task.done == 0
        assert task.result == {}
        assert task.max_retries == 1


@pytest.mark.parametrize(
    "message",
    [
        "未配置「我的抖音主页链接」",
        "f2 Cookie 缺失",
        "读取抖音关注列表失败：风控",
    ],
)
async def test_execute_follow_sync_maps_known_errors_to_permanent(message, monkeypatch):
    async def fake_sync(_db):
        raise RuntimeError(message)

    monkeypatch.setattr(runner, "sync_douyin_follows", fake_sync)
    async with async_session() as db:
        task = await runner.create_douyin_follow_sync_task(db)
        with pytest.raises(PermanentTaskError, match=re.escape(message)):
            await runner.execute_douyin_follow_sync(db, task)


async def test_execute_follow_sync_reraises_unknown_error(monkeypatch):
    async def fake_sync(_db):
        raise ValueError("数据库连接失败")

    monkeypatch.setattr(runner, "sync_douyin_follows", fake_sync)
    async with async_session() as db:
        task = await runner.create_douyin_follow_sync_task(db)
        with pytest.raises(ValueError, match="数据库连接失败"):
            await runner.execute_douyin_follow_sync(db, task)


async def test_execute_follow_sync_merges_existing_result_and_handles_zero_total(
    monkeypatch,
):
    async def fake_sync(_db):
        return {
            "following_total": 0,
            "followed": 0,
            "not_followed": 0,
            "unknown": 0,
            "synced_at": "2026-12-19T00:00:00Z",
        }

    monkeypatch.setattr(runner, "sync_douyin_follows", fake_sync)
    async with async_session() as db:
        task = TaskQueue(
            type="douyin_follow_sync",
            status="running",
            progress=10,
            total=9,
            done=4,
            result={"keep": True},
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)
        await runner.execute_douyin_follow_sync(db, task)
        await db.refresh(task)
        assert task.total == 0
        assert task.done == 0
        assert task.progress == 100
        assert task.result["keep"] is True
        assert task.result["following_total"] == 0
