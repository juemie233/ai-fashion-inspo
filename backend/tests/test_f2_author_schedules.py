"""f2 按博主独立排期（f2_author_schedules）调度与接口测试。"""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.database import async_session
from app.models.person import Blogger
from app.models.scraper import F2AuthorSchedule
from app.models.task import TaskQueue
from app.services.scraper.f2_schedules import run_due_f2_schedules
from app.services.task_runner import maybe_schedule_auto_import
from app.utils.time import utcnow
from f2_import_fixtures import _make_f2_author_db
from f2_patch import patch_f2

SEC_A = "sec-a"
SEC_B = "sec-b"
NAME_A = "里香1√"
NORMALIZED_A = "里香"  # f2.normalize_author 去掉尾部数字与 √
NAME_B = "另一博主"


@pytest.fixture
def f2_ready(tmp_path, monkeypatch):
    """两个 f2 账号 + f2 可执行；每个用例的临时目录/临时库。"""
    f2_dir = tmp_path / "f2proj"
    root = f2_dir / "Download" / "douyin" / "post"
    root.mkdir(parents=True)
    patch_f2(monkeypatch, "DEFAULT_F2_DIR", f2_dir)
    patch_f2(monkeypatch, "DEFAULT_F2_ROOT", root)
    _make_f2_author_db(
        f2_dir,
        [
            (SEC_A, NAME_A, 171),
            (SEC_B, NAME_B, 20),
        ],
    )
    patch_f2(monkeypatch, "f2_available", lambda: True)
    return f2_dir


@pytest.fixture
def auto_settings(monkeypatch):
    """隔离 f2 自动获取相关配置，避免依赖开发机 .env。"""
    from app.config import settings

    for name, value in {
        "f2_import_auto_enabled": False,
        "f2_import_interval_hours": 24,
        "f2_import_auto_skip_live": False,
        "f2_import_auto_mode": "post",
        "f2_import_auto_collect_ids": "",
        "f2_fetch_since_days": 14,
        "f2_like_user": "",
    }.items():
        monkeypatch.setattr(settings, name, value)
    return settings


async def _add_blogger(name: str, sec: str, *, source: str = "manual") -> None:
    async with async_session() as db:
        db.add(
            Blogger(
                name=name,
                platform="douyin",
                platform_user_id=sec,
                source=source,
            )
        )
        await db.commit()


async def _create_schedule(
    client, sec: str, *, interval: int = 1440, since_days: int | None = None
) -> dict:
    resp = client.post(
        "/api/scraper/f2-schedules",
        json={
            "author_sec_user_id": sec,
            "interval_minutes": interval,
            "since_days": since_days,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_f2_schedule_crud_and_eligibility(client, f2_ready):
    """只有已登记 f2 博主可创建；重复创建 409；日期窗口可显式清空。"""
    await _add_blogger("里香", SEC_A)

    resp = client.post(
        "/api/scraper/f2-schedules",
        json={"author_sec_user_id": SEC_A, "interval_minutes": 4320, "since_days": 7},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["author_name"] == NAME_A
    assert body["interval_minutes"] == 4320
    assert body["since_days"] == 7
    assert body["enabled"] is True
    schedule_id = body["id"]

    dup = client.post(
        "/api/scraper/f2-schedules", json={"author_sec_user_id": SEC_A}
    )
    assert dup.status_code == 409

    unknown = client.post(
        "/api/scraper/f2-schedules", json={"author_sec_user_id": "not-in-f2"}
    )
    assert unknown.status_code == 400
    assert "无法为该账号创建排期" in unknown.json()["detail"]

    patched = client.patch(
        f"/api/scraper/f2-schedules/{schedule_id}",
        json={"since_days": None, "enabled": False, "interval_minutes": 60},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["since_days"] is None
    assert patched.json()["enabled"] is False
    assert patched.json()["interval_minutes"] == 60

    listed = client.get("/api/scraper/f2-schedules")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [schedule_id]

    deleted = client.delete(f"/api/scraper/f2-schedules/{schedule_id}")
    assert deleted.status_code == 200
    assert client.get("/api/scraper/f2-schedules").json() == []


async def test_f2_schedule_rejects_auto_registered_blogger(client, f2_ready):
    """自动登记的博主不算已登记，不能进入独立排期候选。"""
    await _add_blogger("里香", SEC_A, source="auto_collect")
    resp = client.post(
        "/api/scraper/f2-schedules", json={"author_sec_user_id": SEC_A}
    )
    assert resp.status_code == 400


async def test_schedule_due_creates_one_task_and_skips_while_active(
    client, f2_ready, auto_settings
):
    await _add_blogger("里香", SEC_A)
    schedule = await _create_schedule(client, SEC_A, interval=4320, since_days=7)

    async with async_session() as db:
        assert await run_due_f2_schedules(db) == 1
        tasks = list(
            (
                await db.execute(
                    select(TaskQueue)
                    .where(TaskQueue.type == "f2_import")
                    .order_by(TaskQueue.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(tasks) == 1
        task = tasks[0]
        assert task.status == "pending"
        assert task.result["fetch_mode"] == "post"
        assert task.result["since_days"] == 7
        assert task.result["authors"] == [NORMALIZED_A]
        assert task.result["f2_schedule_ids"] == [schedule["id"]]
        assert task.result["f2_schedule_author_sec_user_ids"] == [SEC_A]

        sched_row = await db.get(F2AuthorSchedule, schedule["id"])
        assert sched_row.last_task_id == task.id
        assert sched_row.run_count == 1
        assert sched_row.last_error is None

        # 已有进行中任务：本轮不重复创建，也不推进排期
        assert await run_due_f2_schedules(db) == 0
        assert sched_row.run_count == 1

        # 标 success 并把最近任务改早，模拟一个间隔后再次到期
        task.status = "success"
        task.created_at = utcnow() - timedelta(minutes=4321)
        sched_row.last_run_at = task.created_at
        await db.commit()
        assert await run_due_f2_schedules(db) == 1


async def test_schedule_merges_due_authors_by_date_window(
    client, f2_ready, auto_settings
):
    await _add_blogger("里香", SEC_A)
    await _add_blogger("另一博主", SEC_B)
    sched_a = await _create_schedule(client, SEC_A, since_days=7)
    sched_b = await _create_schedule(client, SEC_B, since_days=7)

    async with async_session() as db:
        assert await run_due_f2_schedules(db) == 1
        task = (
            await db.execute(
                select(TaskQueue).where(TaskQueue.type == "f2_import").order_by(TaskQueue.id)
            )
        ).scalars().first()
        assert task is not None
        assert set(task.result["authors"]) == {NORMALIZED_A, NAME_B}
        assert set(task.result["f2_schedule_ids"]) == {sched_a["id"], sched_b["id"]}


async def test_schedule_date_windows_are_not_merged(
    client, f2_ready, auto_settings
):
    await _add_blogger("里香", SEC_A)
    await _add_blogger("另一博主", SEC_B)
    sched_a = await _create_schedule(client, SEC_A, since_days=7)
    sched_b = await _create_schedule(client, SEC_B, since_days=30)

    async with async_session() as db:
        assert await run_due_f2_schedules(db) == 1
        first = (
            await db.execute(
                select(TaskQueue).where(TaskQueue.type == "f2_import").order_by(TaskQueue.id)
            )
        ).scalars().first()
        assert first is not None
        # 只创建了一组，另一组留待后续 tick
        assert first.result["f2_schedule_ids"] in ([sched_a["id"]], [sched_b["id"]])
        first.status = "success"
        await db.commit()

        assert await run_due_f2_schedules(db) == 1
        tasks = list(
            (
                await db.execute(
                    select(TaskQueue)
                    .where(TaskQueue.type == "f2_import")
                    .order_by(TaskQueue.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(tasks) == 2
        assert {tuple(t.result["f2_schedule_ids"]) for t in tasks} == {
            (sched_a["id"],),
            (sched_b["id"],),
        }


async def test_schedule_history_and_global_exclusion(
    client, f2_ready, auto_settings
):
    """全局 post 排除所有已配置排期的博主（含停用）；删除后才回到全局。"""
    await _add_blogger("里香", SEC_A)
    await _add_blogger("另一博主", SEC_B)
    sched_a = await _create_schedule(client, SEC_A)
    auto_settings.f2_import_auto_enabled = True
    auto_settings.f2_import_auto_mode = "post"

    async with async_session() as db:
        # 先创建排期任务（模拟专属排期运行），它不应成为全局到期锚点
        assert await run_due_f2_schedules(db) == 1
        schedule_task = (
            await db.execute(
                select(TaskQueue).where(TaskQueue.type == "f2_import")
            )
        ).scalars().first()
        schedule_task.status = "success"
        await db.commit()

        task_id = await maybe_schedule_auto_import(db)
        assert task_id is not None
        global_task = await db.get(TaskQueue, task_id)
        assert global_task.result["authors"] == [NAME_B]

        # 停用排期后仍排除，不能回落到全局
        schedule_row = await db.get(F2AuthorSchedule, sched_a["id"])
        schedule_row.enabled = False
        await db.commit()
        global_task.status = "success"
        global_task.created_at = utcnow() - timedelta(hours=25)
        await db.commit()
        task_id2 = await maybe_schedule_auto_import(db)
        assert task_id2 is not None
        global_task2 = await db.get(TaskQueue, task_id2)
        assert global_task2.result["authors"] == [NAME_B]

        # 删除排期后才回到全局
        await db.delete(schedule_row)
        global_task2.status = "success"
        global_task2.created_at = utcnow() - timedelta(hours=25)
        await db.commit()
        task_id3 = await maybe_schedule_auto_import(db)
        assert task_id3 is not None
        global_task3 = await db.get(TaskQueue, task_id3)
        assert global_task3.result["authors"] == []


async def test_all_authors_scheduled_skips_global_task(
    client, f2_ready, auto_settings
):
    await _add_blogger("里香", SEC_A)
    await _create_schedule(client, SEC_A)
    auto_settings.f2_import_auto_enabled = True
    auto_settings.f2_import_auto_mode = "post"

    async with async_session() as db:
        assert await maybe_schedule_auto_import(db) is None
        count = (
            await db.execute(
                select(TaskQueue).where(TaskQueue.type == "f2_import")
            )
        ).scalars().all()
        assert count == []


async def test_manual_schedule_run_blocks_when_f2_task_active(
    client, f2_ready, auto_settings
):
    await _add_blogger("里香", SEC_A)
    schedule = await _create_schedule(client, SEC_A)
    async with async_session() as db:
        active = TaskQueue(
            type="f2_import", status="pending", result={"fetch_mode": "post"}
        )
        db.add(active)
        await db.commit()

    resp = client.post(f"/api/scraper/f2-schedules/{schedule['id']}/run")
    assert resp.status_code == 409
    assert "已有进行中的一键获取素材任务" in resp.json()["detail"]


async def test_manual_schedule_run_creates_task_and_updates_schedule(
    client, f2_ready, auto_settings
):
    await _add_blogger("里香", SEC_A)
    schedule = await _create_schedule(client, SEC_A)
    resp = client.post(f"/api/scraper/f2-schedules/{schedule['id']}/run")
    assert resp.status_code == 200, resp.text
    task_id = resp.json()["task_id"]

    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        assert task is not None
        assert task.result["fetch_mode"] == "post"
        assert task.result["authors"] == [NORMALIZED_A]
        assert task.result["since_days"] == 14
        assert task.result["f2_schedule_ids"] == [schedule["id"]]
        row = await db.get(F2AuthorSchedule, schedule["id"])
        assert row.last_task_id == task_id
        assert row.run_count == 1
        assert row.last_error is None


async def test_disabled_schedule_is_never_scheduled(client, f2_ready, auto_settings):
    await _add_blogger("里香", SEC_A)
    schedule = await _create_schedule(client, SEC_A)
    resp = client.patch(
        f"/api/scraper/f2-schedules/{schedule['id']}", json={"enabled": False}
    )
    assert resp.status_code == 200

    async with async_session() as db:
        assert await run_due_f2_schedules(db) == 0
        assert (
            await db.execute(select(TaskQueue).where(TaskQueue.type == "f2_import"))
        ).scalars().all() == []


async def test_schedule_missing_author_sets_error_and_does_not_run(
    client, f2_ready, auto_settings
):
    await _add_blogger("里香", SEC_A)
    schedule = await _create_schedule(client, SEC_A)
    # 从 f2 用户库删掉这个账号
    import sqlite3

    conn = sqlite3.connect(f2_ready / "douyin_users.db")
    conn.execute("DELETE FROM user_info_web WHERE sec_user_id = ?", (SEC_A,))
    conn.commit()
    conn.close()

    async with async_session() as db:
        assert await run_due_f2_schedules(db) == 0
        row = await db.get(F2AuthorSchedule, schedule["id"])
        assert row.last_error
        assert await db.get(TaskQueue, 1) is None


async def test_latest_author_task_times_ignores_reused_schedule_id_for_other_author(
    client, f2_ready
):
    """排期 id 被新排期复用时，旧任务（sec 标记不匹配）不能算作新排期的历史。"""
    await _add_blogger("里香", SEC_A)
    schedule = await _create_schedule(client, SEC_A)
    from app.services.scraper.f2_schedules import latest_author_task_times

    async with async_session() as db:
        db.add(
            TaskQueue(
                type="f2_import",
                status="success",
                result={
                    "fetch_mode": "post",
                    "authors": ["旧博主"],
                    "f2_schedule_ids": [schedule["id"]],
                    "f2_schedule_author_sec_user_ids": ["old-sec"],
                },
            )
        )
        await db.commit()
        row = await db.get(F2AuthorSchedule, schedule["id"])
        assert await latest_author_task_times(db, [row]) == {}


async def test_failed_schedule_task_records_error_and_retries_soon(
    client, f2_ready, auto_settings
):
    """任务失败要回写 last_error，并按 min(interval, 10 分钟) 退避重试而不是等满 30 天。"""
    await _add_blogger("里香", SEC_A)
    schedule = await _create_schedule(client, SEC_A, interval=4320)
    now = utcnow()
    async with async_session() as db:
        task = TaskQueue(
            type="f2_import",
            status="failed",
            error="f2 网络失败",
            result={
                "fetch_mode": "post",
                "authors": [NORMALIZED_A],
                "f2_schedule_ids": [schedule["id"]],
                "f2_schedule_author_sec_user_ids": [SEC_A],
            },
        )
        task.created_at = now - timedelta(minutes=5)
        db.add(task)
        await db.flush()
        row = await db.get(F2AuthorSchedule, schedule["id"])
        row.last_run_at = now - timedelta(minutes=5)
        row.last_task_id = task.id
        row.run_count = 1
        await db.commit()

    async with async_session() as db:
        # 5 分钟未到 10 分钟失败重试退避：不重试，但 last_error 要回写
        assert await run_due_f2_schedules(db) == 0
        row = await db.get(F2AuthorSchedule, schedule["id"])
        assert row.last_error == "f2 网络失败"

    async with async_session() as db:
        failed_task = (
            await db.execute(
                select(TaskQueue).where(TaskQueue.status == "failed")
            )
        ).scalars().first()
        assert failed_task is not None
        failed_task.created_at = utcnow() - timedelta(minutes=11)
        row = await db.get(F2AuthorSchedule, schedule["id"])
        row.last_run_at = utcnow() - timedelta(minutes=11)
        await db.commit()

        # 11 分钟已过重试退避：即使 interval=4320 分钟也会创建重试任务
        assert await run_due_f2_schedules(db) == 1
        tasks = list(
            (
                await db.execute(
                    select(TaskQueue)
                    .where(TaskQueue.type == "f2_import")
                    .order_by(TaskQueue.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(tasks) == 2
        row = await db.get(F2AuthorSchedule, schedule["id"])
        assert row.last_error is None
        assert row.run_count == 2


async def test_unnormalizable_author_nickname_cannot_create_or_run_task(
    client, f2_ready, auto_settings
):
    """昵称为空/归一化后为空的 f2 账号不能创建排期或执行，避免产生 authors=[] 的全量任务。"""
    await _add_blogger("里香", SEC_A)
    await _add_blogger("另一博主", SEC_B)
    schedule = await _create_schedule(client, SEC_A)
    import sqlite3

    conn = sqlite3.connect(f2_ready / "douyin_users.db")
    conn.execute(
        "UPDATE user_info_web SET nickname = ? WHERE sec_user_id IN (?, ?)",
        ("√", SEC_A, SEC_B),
    )
    conn.commit()
    conn.close()

    create_resp = client.post(
        "/api/scraper/f2-schedules", json={"author_sec_user_id": SEC_B}
    )
    assert create_resp.status_code == 400
    run_resp = client.post(f"/api/scraper/f2-schedules/{schedule['id']}/run")
    assert run_resp.status_code == 400
    async with async_session() as db:
        assert (
            await db.execute(select(TaskQueue).where(TaskQueue.type == "f2_import"))
        ).scalars().all() == []
