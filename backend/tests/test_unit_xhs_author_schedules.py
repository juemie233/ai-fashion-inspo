"""小红书博主自动采集排期服务测试：CRUD、批量启用、立即执行与到期串行。"""

from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.database import async_session
from app.models.person import Blogger
from app.models.scraper import ScraperTask, XhsAuthorSchedule
from app.schemas.scraper import (
    XhsAuthorScheduleBulkCreate,
    XhsAuthorScheduleCreate,
    XhsAuthorScheduleUpdate,
)
from app.services.scraper import xhs_author_schedules as svc
from app.utils.time import utcnow


async def _blogger(
    name="小红书博主",
    *,
    platform="xiaohongshu",
    uid="uid1",
    profile_url=None,
    source=None,
    followed=True,
) -> int:
    async with async_session() as db:
        blogger = Blogger(
            name=name,
            platform=platform,
            platform_user_id=uid,
            profile_url=profile_url,
            source=source,
            xhs_followed=followed,
        )
        db.add(blogger)
        await db.commit()
        await db.refresh(blogger)
        return blogger.id


@pytest.fixture
def task_state(monkeypatch):
    """拦截任务创建与活动任务查询，避免测试拉起 CDP/子进程。"""
    state = {"active": False, "calls": []}

    async def fake_active(_db, _platform):
        return state["active"]

    async def fake_create(db, data):
        state["calls"].append(data)
        task = ScraperTask(platform=data.platform, status="pending", config="{}")
        db.add(task)
        await db.commit()
        await db.refresh(task)
        state["active"] = True
        return task

    monkeypatch.setattr(svc, "has_active_platform_scraper_task", fake_active)
    monkeypatch.setattr(svc, "create_scraper_task", fake_create)
    return state


async def test_create_list_update_delete_schedule(client):
    blogger_id = await _blogger()
    async with async_session() as db:
        created = await svc.create_schedule(
            db,
            XhsAuthorScheduleCreate(
                blogger_id=blogger_id,
                interval_minutes=60,
                max_notes=10,
            ),
        )
        assert created["blogger_id"] == blogger_id
        assert created["blogger_name"] == "小红书博主"
        assert created["interval_minutes"] == 60
        assert created["max_notes"] == 10
        assert created["next_run_at"] is not None

        listed = await svc.list_schedules(db)
        assert [item["id"] for item in listed] == [created["id"]]

        updated = await svc.update_schedule(
            db,
            created["id"],
            XhsAuthorScheduleUpdate(enabled=False),
        )
        assert updated["enabled"] is False
        assert updated["next_run_at"] is None

        updated = await svc.update_schedule(
            db,
            created["id"],
            XhsAuthorScheduleUpdate(enabled=True, interval_minutes=120),
        )
        assert updated["enabled"] is True
        assert updated["interval_minutes"] == 120
        assert updated["next_run_at"] is not None
        # 从停用重新启用应立即到期，而不是再等一个完整间隔
        assert updated["next_run_at"] <= utcnow() + timedelta(seconds=5)

        deleted = await svc.delete_schedule(db, created["id"])
        assert deleted["deleted"] == 1
        assert await db.get(XhsAuthorSchedule, created["id"]) is None


async def test_create_schedule_validations(client):
    xhs_id = await _blogger(uid="u1")
    douyin_id = await _blogger("抖音博主", platform="douyin", uid="d1")
    no_identity_id = await _blogger("缺身份", uid=None)
    unfollowed_id = await _blogger("未关注", uid="u2", followed=False)

    async with async_session() as db:
        await svc.create_schedule(db, XhsAuthorScheduleCreate(blogger_id=xhs_id))
        with pytest.raises(HTTPException) as exc:
            await svc.create_schedule(db, XhsAuthorScheduleCreate(blogger_id=xhs_id))
        assert exc.value.status_code == 409

        with pytest.raises(HTTPException) as exc:
            await svc.create_schedule(db, XhsAuthorScheduleCreate(blogger_id=douyin_id))
        assert exc.value.status_code == 400

        with pytest.raises(HTTPException) as exc:
            await svc.create_schedule(
                db, XhsAuthorScheduleCreate(blogger_id=no_identity_id)
            )
        assert exc.value.status_code == 400

        with pytest.raises(HTTPException) as exc:
            await svc.create_schedule(
                db, XhsAuthorScheduleCreate(blogger_id=unfollowed_id)
            )
        assert exc.value.status_code == 400
        assert "关注列表" in exc.value.detail

        with pytest.raises(HTTPException) as exc:
            await svc.create_schedule(db, XhsAuthorScheduleCreate(blogger_id=999999))
        assert exc.value.status_code == 404


async def test_list_eligible_bloggers_only_returns_followed(client):
    followed = await _blogger("已关注", uid="u1", followed=True)
    await _blogger("未关注", uid="u2", followed=False)
    await _blogger("未同步", uid="u3", followed=None)

    async with async_session() as db:
        items = await svc.list_eligible_bloggers(db)

    assert [item["id"] for item in items] == [followed]
    assert items[0]["xhs_followed"] is True
    assert "xhs_follow_synced_at" in items[0]


async def test_bulk_create_schedules_creates_missing_and_enables_existing(client):
    no_schedule = await _blogger("新博主", uid="u2")
    re_enable = await _blogger("重新启用", uid="u3", profile_url="https://www.xiaohongshu.com/user/profile/u3")
    no_identity = await _blogger("缺身份", uid=None)
    await _blogger("未关注", uid="u4", followed=False)
    await _blogger("抖音", platform="douyin", uid="d1")
    async with async_session() as db:
        schedule = XhsAuthorSchedule(
            blogger_id=re_enable,
            enabled=False,
            interval_minutes=60,
            max_notes=10,
            next_run_at=None,
        )
        db.add(schedule)
        await db.commit()

        result = await svc.bulk_create_schedules(
            db,
            XhsAuthorScheduleBulkCreate(
                interval_minutes=1440,
                max_notes=20,
                enable_existing=True,
            ),
        )
        await db.refresh(schedule)

    assert result["created"] == 1
    assert result["enabled"] == 1
    assert result["skipped"] >= 1
    assert schedule.enabled is True
    assert schedule.next_run_at is not None
    # 已有排期的自定义间隔/篇数不被批量操作覆盖
    assert schedule.interval_minutes == 60
    assert schedule.max_notes == 10
    async with async_session() as db:
        created = (
            await db.execute(
                select(XhsAuthorSchedule).where(
                    XhsAuthorSchedule.blogger_id == no_schedule
                )
            )
        ).scalar_one()
    assert created.enabled is True
    assert created.interval_minutes == 1440
    assert created.max_notes == 20
    async with async_session() as db:
        assert (
            await db.execute(
                select(XhsAuthorSchedule).where(
                    XhsAuthorSchedule.blogger_id
                    == (await db.get(Blogger, no_identity)).id
                )
            )
        ).scalar_one_or_none() is None


async def test_run_schedule_now_creates_blogger_task(client, task_state):
    blogger_id = await _blogger()
    async with async_session() as db:
        created = await svc.create_schedule(
            db,
            XhsAuthorScheduleCreate(blogger_id=blogger_id, max_notes=7),
        )
        result = await svc.run_schedule_now(db, created["id"])
        schedule = await db.get(XhsAuthorSchedule, created["id"])

    assert result["message"].startswith("已为博主")
    assert result["task_id"] > 0
    assert len(task_state["calls"]) == 1
    payload = task_state["calls"][0]
    assert payload.platform == "xiaohongshu"
    assert payload.collect_mode == "user"
    assert payload.blogger_id == blogger_id
    assert payload.max_notes == 7
    assert schedule.last_task_id == result["task_id"]
    assert schedule.run_count == 1


async def test_due_schedule_claims_one_task_and_advances(client, task_state):
    first = await _blogger("第一位", uid="u1")
    second = await _blogger("第二位", uid="u2")
    async with async_session() as db:
        due = utcnow() - timedelta(minutes=5)
        s1 = await svc.create_schedule(
            db, XhsAuthorScheduleCreate(blogger_id=first, interval_minutes=60)
        )
        s2 = await svc.create_schedule(
            db, XhsAuthorScheduleCreate(blogger_id=second, interval_minutes=60)
        )
        for schedule_id in (s1["id"], s2["id"]):
            row = await db.get(XhsAuthorSchedule, schedule_id)
            row.next_run_at = due
        await db.commit()

        assert await svc.run_due_xhs_author_schedules(db) == 1
        # 任务创建后同一 tick 再跑：活动任务互斥，保留另一条到期排期
        assert await svc.run_due_xhs_author_schedules(db) == 0

    assert len(task_state["calls"]) == 1
    async with async_session() as db:
        rows = (
            await db.execute(select(XhsAuthorSchedule))
        ).scalars().all()
        assert sorted(row.run_count for row in rows) == [0, 1]
        assert any(row.next_run_at > utcnow() for row in rows)


async def test_due_schedule_creation_failure_records_error_and_advances(
    client, task_state, monkeypatch
):
    blogger_id = await _blogger()

    async def _boom(_db, _data):
        raise HTTPException(status_code=400, detail="Chrome 调试端口不可用")

    monkeypatch.setattr(svc, "create_scraper_task", _boom)
    async with async_session() as db:
        created = await svc.create_schedule(db, XhsAuthorScheduleCreate(blogger_id=blogger_id))
        row = await db.get(XhsAuthorSchedule, created["id"])
        row.next_run_at = utcnow() - timedelta(minutes=5)
        await db.commit()

        assert await svc.run_due_xhs_author_schedules(db) == 0
        refreshed = await db.get(XhsAuthorSchedule, created["id"])

    assert "Chrome 调试端口不可用" in (refreshed.last_error or "")
    assert refreshed.next_run_at > utcnow()


async def test_full_history_task_uses_batch_all_history(client, task_state):
    first = await _blogger("第一位", uid="u1")
    second = await _blogger("第二位", uid="u2")
    await _blogger("自动登记", uid="u3", source="auto_collect")
    await _blogger("缺身份", uid=None)
    await _blogger("未关注", uid="u4", followed=False)

    async with async_session() as db:
        result = await svc.create_full_history_task(db)

    assert result["blogger_count"] == 2
    assert result["task_id"] > 0
    assert len(task_state["calls"]) == 1
    payload = task_state["calls"][0]
    assert payload.platform == "xiaohongshu"
    assert payload.collect_mode == "user_batch"
    assert payload.fetch_all_history is True
    assert set(payload.blogger_ids or []) == {first, second}


def test_schedule_routes_crud(client, monkeypatch):
    """HTTP 路由：创建/列表/批量/编辑/立即执行/删除表与响应字段可用。"""
    async def _seed() -> int:
        return await _blogger()

    import asyncio

    blogger_id = asyncio.run(_seed())
    r = client.post(
        "/api/scraper/xhs-author-schedules",
        json={"blogger_id": blogger_id, "interval_minutes": 60, "max_notes": 12},
    )
    assert r.status_code == 201, r.text
    schedule = r.json()
    assert schedule["blogger_name"] == "小红书博主"
    assert schedule["max_notes"] == 12

    listed = client.get("/api/scraper/xhs-author-schedules")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [schedule["id"]]

    eligible = client.get("/api/scraper/xhs-author-schedules/eligible-bloggers")
    assert eligible.status_code == 200
    assert eligible.json()[0]["has_schedule"] is True

    patched = client.patch(
        f"/api/scraper/xhs-author-schedules/{schedule['id']}",
        json={"max_notes": 20, "enabled": False},
    )
    assert patched.status_code == 200
    assert patched.json()["max_notes"] == 20
    assert patched.json()["next_run_at"] is None

    bulk = client.post(
        "/api/scraper/xhs-author-schedules/bulk",
        json={"interval_minutes": 1440, "max_notes": 30, "enable_existing": True},
    )
    assert bulk.status_code == 200
    assert bulk.json()["enabled"] == 1

    async def _fake_run(_db, _schedule_id):
        return {"message": "已创建任务", "task_id": 123}

    monkeypatch.setattr(svc, "run_schedule_now", _fake_run)
    run = client.post(f"/api/scraper/xhs-author-schedules/{schedule['id']}/run")
    assert run.status_code == 200
    assert run.json()["task_id"] == 123

    async def _fake_full_history(_db):
        return {"task_id": 321, "blogger_count": 2, "message": "已提交全量历史"}

    monkeypatch.setattr(svc, "create_full_history_task", _fake_full_history)
    full = client.post("/api/scraper/xhs-author-schedules/fetch-all-history")
    assert full.status_code == 200
    assert full.json()["task_id"] == 321

    deleted = client.delete(f"/api/scraper/xhs-author-schedules/{schedule['id']}")
    assert deleted.status_code == 200


def test_follow_sync_route_requires_cookie_and_creates_single_task(
    client, tmp_path, monkeypatch
):
    from app.config import settings

    monkeypatch.setattr(settings, "storage_root", tmp_path)
    missing = client.post("/api/scraper/xhs-follow-sync")
    assert missing.status_code == 400
    assert "小红书 Cookie" in missing.json()["detail"]

    cookie_dir = tmp_path / "cookies"
    cookie_dir.mkdir()
    (cookie_dir / "xiaohongshu_cookies.json").write_text("[]", encoding="utf-8")
    created = client.post("/api/scraper/xhs-follow-sync")
    assert created.status_code == 201, created.text
    task_id = created.json()["task_id"]
    duplicate = client.post("/api/scraper/xhs-follow-sync")
    assert duplicate.status_code == 409
    assert f"#{task_id}" in duplicate.json()["detail"]


def test_follow_sync_route_blocked_by_active_scraper(client, tmp_path, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "storage_root", tmp_path)
    cookie_dir = tmp_path / "cookies"
    cookie_dir.mkdir()
    (cookie_dir / "xiaohongshu_cookies.json").write_text("[]", encoding="utf-8")
    import asyncio

    async def _active() -> None:
        async with async_session() as db:
            db.add(
                ScraperTask(
                    platform="xiaohongshu",
                    status="running",
                    config="{}",
                )
            )
            await db.commit()

    asyncio.run(_active())
    r = client.post("/api/scraper/xhs-follow-sync")
    assert r.status_code == 409
    assert "已有小红书采集任务" in r.json()["detail"]
