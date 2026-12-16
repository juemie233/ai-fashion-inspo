"""抖音「我的关注」同步：状态落库、查询输出、任务创建与执行。"""

from __future__ import annotations

from app.config import settings
from app.database import async_session
from app.models.person import Blogger
from app.models.task import TaskQueue
from app.services.person.douyin_follow import (
    blogger_sec_user_id,
    sync_douyin_follows,
)


async def test_sync_douyin_follows_updates_blogger_status(client, create_blogger):
    followed = create_blogger(
        "已关注博主",
        platform="douyin",
        platform_user_id="MS4wLjABAAAAfollowed001",
    )
    by_url = create_blogger(
        "未关注博主",
        platform="douyin",
        profile_url="https://www.douyin.com/user/MS4wLjABAAAAnotfollowed02",
    )
    unknown = create_blogger("缺ID博主", platform="douyin")
    xhs = create_blogger("小红书博主", platform="xiaohongshu")

    async with async_session() as db:
        stats = await sync_douyin_follows(
            db,
            following=[
                {
                    "sec_user_id": "MS4wLjABAAAAfollowed001",
                    "nickname": "已关注博主",
                }
            ],
        )

    assert stats["following_total"] == 1
    assert stats["followed"] == 1
    assert stats["not_followed"] == 1
    assert stats["unknown"] == 1
    assert stats["synced_at"].endswith("Z")

    followed_detail = client.get(f"/api/bloggers/{followed['id']}").json()
    assert followed_detail["douyin_followed"] is True
    assert followed_detail["douyin_follow_synced_at"].endswith("Z")

    not_followed = client.get(f"/api/bloggers/{by_url['id']}").json()
    assert not_followed["douyin_followed"] is False
    unknown_detail = client.get(f"/api/bloggers/{unknown['id']}").json()
    assert unknown_detail["douyin_followed"] is None
    assert unknown_detail["douyin_follow_synced_at"].endswith("Z")
    xhs_detail = client.get(f"/api/bloggers/{xhs['id']}").json()
    assert xhs_detail["douyin_followed"] is None
    assert xhs_detail["douyin_follow_synced_at"] is None

    # 列表端点也必须返回这两个字段（前端列的数据源）
    items = client.get("/api/bloggers", params={"search": "已关注博主"}).json()["items"]
    assert items[0]["douyin_followed"] is True


async def test_blogger_sec_user_id_falls_back_to_profile_url():
    assert (
        blogger_sec_user_id(
            Blogger(
                name="链接博主",
                platform="douyin",
                profile_url="https://www.douyin.com/user/MS4wLjABAAAAprofile001",
            )
        )
        == "MS4wLjABAAAAprofile001"
    )
    assert (
        blogger_sec_user_id(
            Blogger(
                name="显式博主",
                platform="douyin",
                platform_user_id="MS4wLjABAAAAexplicit02",
            )
        )
        == "MS4wLjABAAAAexplicit02"
    )


def test_douyin_follow_sync_endpoint_creates_task(client, monkeypatch):
    monkeypatch.setattr(settings, "f2_like_user", "")
    resp = client.post("/api/bloggers/douyin-follow/sync")
    assert resp.status_code == 400, resp.text

    monkeypatch.setattr(settings, "f2_like_user", "MS4wLjABAAAAmyaccount001")
    resp = client.post("/api/bloggers/douyin-follow/sync")
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["task_id"] > 0
    assert "同步" in data["message"]

    # 已有 pending 任务时不重复创建
    resp2 = client.post("/api/bloggers/douyin-follow/sync")
    assert resp2.status_code == 201
    assert resp2.json()["task_id"] == data["task_id"]
    assert "正在运行" in resp2.json()["message"]


async def test_execute_douyin_follow_sync_task_updates_result(monkeypatch):
    from app.services.task_runners import douyin_follow_sync as runner

    async def fake_sync(_db):
        return {
            "following_total": 2,
            "followed": 1,
            "not_followed": 1,
            "unknown": 0,
            "synced_at": "2026-12-16T00:00:00Z",
        }

    monkeypatch.setattr(runner, "sync_douyin_follows", fake_sync)
    async with async_session() as db:
        task = TaskQueue(
            type="douyin_follow_sync",
            status="running",
            progress=0,
            total=0,
            done=0,
            result={},
        )
        db.add(task)
        await db.commit()
        await db.refresh(task)
        await runner.execute_douyin_follow_sync(db, task)
        await db.refresh(task)
        assert task.progress == 100
        assert task.total == 2
        assert task.done == 2
        assert task.result["followed"] == 1
        assert task.type == "douyin_follow_sync"
