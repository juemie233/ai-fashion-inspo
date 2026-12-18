"""小红书关注列表同步任务测试：创建、幂等登记、补全字段与失败分支。"""

import pytest
from sqlalchemy import select

from app.config import settings
from app.database import async_session
from app.models.person import Blogger
from app.models.task import TaskQueue
from app.services.task_runners import xhs_follow_sync as sync
from app.services.task_runners.common import PermanentTaskError


def _write_cookie(tmp_path):
    cookie_dir = tmp_path / "cookies"
    cookie_dir.mkdir(parents=True)
    (cookie_dir / "xiaohongshu_cookies.json").write_text("[]", encoding="utf-8")


class _FakeScraper:
    rows: list[dict] = []
    closed = 0

    def __init__(self, **_kw):
        pass

    def list_following_sync(self, max_pages=3):
        return list(self.rows)

    def close_sync(self):
        type(self).closed += 1


async def test_create_task_reuses_running_task(client):
    async with async_session() as db:
        task, running = await sync.create_xhs_follow_sync_task(db)
        assert task is not None and running is None
        again, running_id = await sync.create_xhs_follow_sync_task(db)
    assert again is None
    assert running_id == task.id


async def test_execute_registers_and_updates_bloggers(client, tmp_path, monkeypatch):
    _write_cookie(tmp_path)
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    monkeypatch.setattr(
        "app.scrapers.xiaohongshu.XiaohongshuScraper",
        _FakeScraper,
    )
    _FakeScraper.closed = 0
    _FakeScraper.rows = [
        {"uid": "u1", "nickname": "老关注"},
        {"uid": "u2", "nickname": "新关注"},
        {"uid": "u3", "nickname": "补全主页"},
        {"uid": "", "nickname": "坏数据"},
    ]
    async with async_session() as db:
        db.add(
            Blogger(
                name="手动昵称",
                platform="xiaohongshu",
                platform_user_id="u1",
            )
        )
        db.add(
            Blogger(
                name="已有主页",
                platform="xiaohongshu",
                profile_url="https://www.xiaohongshu.com/user/profile/u3",
            )
        )
        db.add(
            Blogger(
                name="已取关",
                platform="xiaohongshu",
                platform_user_id="u4",
            )
        )
        db.add(
            Blogger(
                name="抖音博主",
                platform="douyin",
                platform_user_id="d1",
            )
        )
        task = TaskQueue(
            type="xhs_follow_sync",
            status="pending",
            progress=0,
            total=0,
            done=0,
            result={},
            max_retries=2,
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)

        old_closed = _FakeScraper.closed
        await sync.execute_xhs_follow_sync(db, task)
        assert _FakeScraper.closed == old_closed + 1
        await db.refresh(task)
        assert task.progress == 100
        assert task.result["following_total"] == 4
        assert task.result["created"] == 1
        assert task.result["updated"] == 2
        assert task.result["unchanged"] == 0
        assert task.result["skipped"] == 1
        assert task.result["followed"] == 3
        assert task.result["not_followed"] == 1
        assert task.result["unknown"] == 0
        rows = (
            await db.execute(
                select(Blogger)
                .where(Blogger.platform == "xiaohongshu")
                .order_by(Blogger.platform_user_id)
            )
        ).scalars().all()
        assert len(rows) == 4
        by_uid = {row.platform_user_id: row for row in rows}
        assert by_uid["u1"].profile_url == "https://www.xiaohongshu.com/user/profile/u1"
        assert by_uid["u1"].name == "手动昵称"
        assert by_uid["u2"].profile_url == "https://www.xiaohongshu.com/user/profile/u2"
        assert by_uid["u3"].platform_user_id == "u3"
        assert by_uid["u3"].profile_url == "https://www.xiaohongshu.com/user/profile/u3"
        assert by_uid["u1"].xhs_followed is True
        assert by_uid["u2"].xhs_followed is True
        assert by_uid["u3"].xhs_followed is True
        assert by_uid["u4"].xhs_followed is False
        assert all(row.xhs_follow_synced_at is not None for row in rows)
        douyin = (
            await db.execute(
                select(Blogger).where(Blogger.platform == "douyin")
            )
        ).scalar_one()
        assert douyin.xhs_followed is None


async def test_execute_requires_cookie_and_non_empty_rows(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    async with async_session() as db:
        task = TaskQueue(
            type="xhs_follow_sync",
            status="pending",
            progress=0,
            total=0,
            done=0,
            result={},
            max_retries=2,
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)
        with pytest.raises(PermanentTaskError, match="小红书 Cookie"):
            await sync.execute_xhs_follow_sync(db, task)

    _write_cookie(tmp_path)
    monkeypatch.setattr(
        "app.scrapers.xiaohongshu.XiaohongshuScraper",
        _FakeScraper,
    )
    _FakeScraper.rows = []
    async with async_session() as db:
        with pytest.raises(PermanentTaskError, match="关注列表为空"):
            await sync.execute_xhs_follow_sync(db, task)
