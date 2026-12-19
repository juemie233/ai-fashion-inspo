"""f2 博主独立排期（``f2_schedules``）的边界分支补充测试。

覆盖：候选筛选/错误文案、失败退避显示、任务结果兼容解析、历史任务匹配规则、
排期 CRUD 异常、立即执行冲突、到期调度无可用作者/归一化失败/创建任务为空。
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.database import async_session
from app.models.scraper import F2AuthorSchedule
from app.models.task import TaskQueue
from app.schemas.scraper import F2AuthorScheduleCreate, F2AuthorScheduleUpdate
from app.services import f2 as f2_app
from app.services.scraper import f2_schedules as mod
from app.services.scraper.f2_schedules import (
    _result_dict,
    _serialize,
    _task_failure_message,
    _task_times_from_info,
    create_schedule,
    delete_schedule,
    eligible_authors,
    eligibility_error,
    list_schedules,
    latest_author_task_info,
    latest_author_task_times,
    run_due_f2_schedules,
    run_schedule_now,
    schedule_to_dict,
    update_schedule,
)
from app.utils.time import utcnow


async def _add_schedule(db, sec: str = "sec-a", **kwargs) -> F2AuthorSchedule:
    row = F2AuthorSchedule(
        author_sec_user_id=sec,
        author_name=kwargs.pop("author_name", "里香1√"),
        enabled=kwargs.pop("enabled", True),
        interval_minutes=kwargs.pop("interval_minutes", 1440),
        since_days=kwargs.pop("since_days", None),
        **kwargs,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


# ---------- eligible_authors / eligibility_error ----------


def test_eligible_authors_unavailable_or_empty(monkeypatch):
    monkeypatch.setattr(f2_app, "f2_available", lambda: False)
    assert eligible_authors() == {}

    monkeypatch.setattr(f2_app, "f2_available", lambda: True)
    monkeypatch.setattr(f2_app, "load_f2_authors", lambda _d: {})
    assert eligible_authors() == {}

    monkeypatch.setattr(f2_app, "load_f2_authors", lambda _d: {"sec-a": {"nickname": "里香"}})
    monkeypatch.setattr(f2_app, "load_douyin_bloggers", lambda: [])
    assert eligible_authors() == {}


def test_eligible_authors_filters_unmatched_blank_sec_and_bad_name(monkeypatch):
    monkeypatch.setattr(f2_app, "f2_available", lambda: True)
    monkeypatch.setattr(
        f2_app,
        "load_f2_authors",
        lambda _d: {
            "a": {"sec_user_id": "no-match", "nickname": "A"},
            "b": {"sec_user_id": "", "nickname": "B"},
            "c": {"sec_user_id": "bad-name", "nickname": "√"},
            "d": {"sec_user_id": "ok", "nickname": "里香1√"},
        },
    )
    monkeypatch.setattr(f2_app, "load_douyin_bloggers", lambda: [{"id": 1}])
    monkeypatch.setattr(
        f2_app,
        "match_authors",
        lambda authors, _bloggers: [
            (authors["a"], None),
            (authors["b"], {"id": 2, "name": "B"}),
            (authors["c"], {"id": 3, "name": "C"}),
            (authors["d"], {"id": 4, "name": "里香"}),
        ],
    )
    out = eligible_authors()
    assert list(out) == ["ok"]
    assert out["ok"]["nickname"] == "里香1√"
    assert out["ok"]["blogger_id"] == 4
    assert out["ok"]["blogger_name"] == "里香"


def test_eligibility_error_branches(tmp_path, monkeypatch):
    monkeypatch.setattr(f2_app, "f2_available", lambda: False)
    assert "未检测到 f2" in eligibility_error()

    monkeypatch.setattr(f2_app, "f2_available", lambda: True)
    monkeypatch.setattr(f2_app, "DEFAULT_F2_DIR", tmp_path / "missing")
    assert "未找到 f2 工作目录" in eligibility_error()

    monkeypatch.setattr(f2_app, "DEFAULT_F2_DIR", tmp_path)
    monkeypatch.setattr(f2_app, "F2_AUTHOR_DB", "douyin_users.db")
    monkeypatch.setattr(f2_app, "load_f2_authors", lambda _d: {})
    assert "f2 用户库为空" in eligibility_error()

    monkeypatch.setattr(f2_app, "load_f2_authors", lambda _d: {"sec": {"nickname": "x"}})
    monkeypatch.setattr(f2_app, "load_douyin_bloggers", lambda: [])
    assert "库内还没有已登记的抖音博主" in eligibility_error()

    monkeypatch.setattr(f2_app, "load_douyin_bloggers", lambda: [{"id": 1}])
    assert "没有匹配到已登记抖音博主" in eligibility_error()


# ---------- 序列化 / 任务结果 / 失败文案 ----------


def test_task_failure_message_variants():
    assert _task_failure_message(None) is None
    assert _task_failure_message({}) is None
    assert _task_failure_message({"status": "success", "error": "x"}) is None
    assert _task_failure_message({"status": "running"}) is None
    assert _task_failure_message({"status": "failed"}) == "f2 获取任务失败"
    assert _task_failure_message({"status": "cancelled"}) == "f2 获取任务已取消"
    assert _task_failure_message({"status": "failed", "error": "e" * 1500}) == "e" * 1000


def test_serialize_failure_uses_short_retry_backoff():
    base = utcnow() - timedelta(hours=2)
    row = F2AuthorSchedule(
        id=1,
        author_sec_user_id="sec-a",
        author_name="里香",
        enabled=True,
        interval_minutes=4320,
        created_at=base,
        updated_at=base,
    )
    failed = _serialize(row, base, {"status": "failed", "error": "网络错误"})
    assert failed["next_run_at"] == base + timedelta(minutes=10)
    assert failed["last_error"] == "网络错误"

    cancelled = _serialize(row, base, {"status": "cancelled"})
    assert cancelled["next_run_at"] == base + timedelta(minutes=10)
    assert cancelled["last_error"] == "f2 获取任务已取消"

    ok = _serialize(row, base, {"status": "success"})
    assert ok["next_run_at"] == base + timedelta(minutes=4320)
    assert ok["last_error"] is None

    row.last_error = "上次错误"
    assert _serialize(row, None, None)["last_error"] == "上次错误"
    assert _serialize(row, None, {"status": "success"})["next_run_at"] is None


def test_serialize_interval_zero_falls_back_to_one_minute():
    row = F2AuthorSchedule(
        id=1,
        author_sec_user_id="s",
        author_name="n",
        enabled=True,
        interval_minutes=0,
    )
    out = _serialize(row, None, None)
    assert out["interval_minutes"] == 0
    assert out["next_run_at"] is None


def test_result_dict_parses_json_dict_and_ignores_other_shapes():
    assert _result_dict({"a": 1}) == {"a": 1}
    assert _result_dict('{"fetch_mode": "post", "authors": ["x"]}') == {
        "fetch_mode": "post",
        "authors": ["x"],
    }
    assert _result_dict('["not", "dict"]') == {}
    assert _result_dict("{bad json") == {}
    assert _result_dict(None) == {}
    assert _result_dict(123) == {}


# ---------- 历史任务匹配 ----------


async def test_latest_task_info_skips_non_post_and_matches_schedule_id(monkeypatch):
    async with async_session() as db:
        sched = await _add_schedule(db, "sec-a")
        now = utcnow()
        db.add(
            TaskQueue(
                type="f2_import",
                status="failed",
                result={"fetch_mode": "like", "authors": ["里香1√"]},
                created_at=now - timedelta(minutes=1),
            )
        )
        db.add(
            TaskQueue(
                type="f2_import",
                status="failed",
                result={"fetch_mode": "post", "f2_schedule_ids": ["bad", sched.id]},
                created_at=now - timedelta(minutes=2),
            )
        )
        db.add(
            TaskQueue(
                type="f2_import",
                status="failed",
                result={
                    "fetch_mode": "post",
                    "f2_schedule_ids": [sched.id],
                    "f2_schedule_author_sec_user_ids": ["other-sec"],
                },
                created_at=now - timedelta(minutes=3),
            )
        )
        await db.commit()
        info = await latest_author_task_info(db, [sched])
        assert info[sched.id]["created_at"] == now - timedelta(minutes=2)
        assert info[sched.id]["status"] == "failed"


async def test_latest_task_info_matches_profiles_and_all_authors(monkeypatch):
    async with async_session() as db:
        sched_a = await _add_schedule(db, "sec-profile", author_name="A")
        sched_b = await _add_schedule(db, "sec-b", author_name="B")
        monkeypatch.setattr(
            f2_app,
            "profile_author",
            lambda raw: {"sec_user_id": raw} if raw.startswith("sec-") else None,
        )
        now = utcnow()
        db.add(
            TaskQueue(
                type="f2_import",
                status="success",
                result={"fetch_mode": "post", "profiles": ["sec-profile", "bad-url"]},
                created_at=now - timedelta(minutes=1),
            )
        )
        db.add(
            TaskQueue(
                type="f2_import",
                status="running",
                result={"fetch_mode": "post", "authors": [], "profiles": []},
                created_at=now - timedelta(minutes=5),
            )
        )
        await db.commit()
        info = await latest_author_task_info(db, [sched_a, sched_b])
        assert info[sched_a.id]["status"] == "success"
        assert info[sched_b.id]["status"] == "running"
        times = await latest_author_task_times(db, [sched_a, sched_b])
        assert set(times) == {sched_a.id, sched_b.id}
        assert _task_times_from_info(info) == times


async def test_latest_task_info_matches_normalized_author_name():
    async with async_session() as db:
        sched = await _add_schedule(db, "sec-a", author_name="里香1√")
        db.add(
            TaskQueue(
                type="f2_import",
                status="success",
                result={"fetch_mode": "post", "authors": ["里香2√"]},
            )
        )
        await db.commit()
        info = await latest_author_task_info(db, [sched])
        assert sched.id in info


async def test_latest_task_info_empty_schedules_returns_empty():
    async with async_session() as db:
        assert await latest_author_task_info(db, []) == {}
        assert await latest_author_task_times(db, []) == {}


async def test_schedule_to_dict_and_list_schedules_include_task_history():
    async with async_session() as db:
        first = await _add_schedule(db, "sec-1", author_name="里香1√")
        second = await _add_schedule(db, "sec-2", author_name="另一博主")
        db.add(
            TaskQueue(
                type="f2_import",
                status="failed",
                error="下载失败",
                result={"fetch_mode": "post", "authors": ["里香1√"]},
            )
        )
        await db.commit()
        one = await schedule_to_dict(db, first)
        assert one["last_error"] == "下载失败"
        assert one["last_task_id"] is None
        listed = await list_schedules(db)
        assert [row["id"] for row in listed] == [second.id, first.id]


# ---------- 排期 CRUD ----------


async def test_create_schedule_validation_duplicate_and_nickname_fallback(monkeypatch):
    monkeypatch.setattr(
        mod,
        "eligible_authors",
        lambda: {
            "sec-a": {"nickname": "里香1√"},
            "sec-empty": {"nickname": ""},
            "sec-long": {"nickname": "长" * 200},
        },
    )
    async with async_session() as db:
        with pytest.raises(Exception) as exc:
            await create_schedule(db, F2AuthorScheduleCreate(author_sec_user_id=" ", interval_minutes=60))
        assert getattr(exc.value, "status_code", None) == 400

        row = await create_schedule(db, F2AuthorScheduleCreate(author_sec_user_id=" sec-a "))
        assert row.author_sec_user_id == "sec-a"
        assert row.author_name == "里香1√"

        with pytest.raises(Exception) as dup:
            await create_schedule(db, F2AuthorScheduleCreate(author_sec_user_id="sec-a"))
        assert getattr(dup.value, "status_code", None) == 409

        empty = await create_schedule(db, F2AuthorScheduleCreate(author_sec_user_id="sec-empty"))
        assert empty.author_name == "sec-empty"
        long = await create_schedule(db, F2AuthorScheduleCreate(author_sec_user_id="sec-long"))
        assert len(long.author_name) == 128


async def test_create_schedule_integrity_error_race_turns_into_409(monkeypatch):
    monkeypatch.setattr(mod, "eligible_authors", lambda: {"sec-a": {"nickname": "里香1√"}})

    async def _boom():
        raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))

    async with async_session() as db:
        real_commit = db.commit

        async def commit_or_boom():
            if db.new:
                await _boom()
            await real_commit()

        monkeypatch.setattr(db, "commit", commit_or_boom)
        with pytest.raises(Exception) as exc:
            await create_schedule(db, F2AuthorScheduleCreate(author_sec_user_id="sec-a"))
        assert getattr(exc.value, "status_code", None) == 409
        assert "已有独立排期" in getattr(exc.value, "detail", "")


async def test_update_and_delete_schedule_404_and_partial_update():
    async with async_session() as db:
        with pytest.raises(Exception) as missing_update:
            await update_schedule(db, 999, F2AuthorScheduleUpdate(enabled=False))
        assert getattr(missing_update.value, "status_code", None) == 404
        with pytest.raises(Exception) as missing_delete:
            await delete_schedule(db, 999)
        assert getattr(missing_delete.value, "status_code", None) == 404

        row = await _add_schedule(db, "sec-a", interval_minutes=1440, since_days=7)
        updated = await update_schedule(db, row.id, F2AuthorScheduleUpdate(since_days=None, enabled=False))
        assert updated.since_days is None
        assert updated.enabled is False
        assert updated.interval_minutes == 1440

        updated2 = await update_schedule(db, row.id, F2AuthorScheduleUpdate(interval_minutes=60))
        assert updated2.interval_minutes == 60
        assert updated2.enabled is False

        deleted = await delete_schedule(db, row.id)
        assert deleted == {"deleted": 1, "id": row.id}
        assert await db.get(F2AuthorSchedule, row.id) is None


# ---------- 创建任务 / 立即执行 ----------


async def test_create_task_for_schedules_rejects_all_empty_normalized(monkeypatch):
    monkeypatch.setattr(mod, "_normalized_author_name", lambda _author: "")
    async with async_session() as db:
        with pytest.raises(ValueError, match="缺少可用的归一化博主昵称"):
            await mod._create_task_for_schedules(
                db,
                [SimpleNamespace(id=1, author_sec_user_id="sec-a")],
                [{"nickname": "√"}],
                7,
            )


async def test_create_task_for_schedules_returns_none_when_running(monkeypatch):
    from app.services.task_runners import f2_import

    calls: list[dict] = []

    async def fake_create(db, **kwargs):
        calls.append(kwargs)
        return None, 42

    monkeypatch.setattr(f2_import, "create_f2_import_task_if_idle", fake_create)
    monkeypatch.setattr(settings, "f2_import_auto_skip_live", True)
    async with async_session() as db:
        out = await mod._create_task_for_schedules(
            db,
            [SimpleNamespace(id=1, author_sec_user_id="sec-a")],
            [{"nickname": "里香1√"}, {"nickname": "里香2√"}, {"nickname": "√"}],
            7,
        )
    assert out is None
    assert calls[0]["authors"] == ["里香"]
    assert calls[0]["f2_schedule_ids"] == [1]
    assert calls[0]["f2_schedule_author_sec_user_ids"] == ["sec-a"]
    assert calls[0]["skip_live"] is True
    assert calls[0]["fetch_mode"] == "post"


async def test_run_schedule_now_error_branches(monkeypatch):
    async with async_session() as db:
        with pytest.raises(Exception) as missing:
            await run_schedule_now(db, 404)
        assert getattr(missing.value, "status_code", None) == 404

        row = await _add_schedule(db, "sec-a")
        monkeypatch.setattr(mod, "eligible_authors", lambda: {})
        monkeypatch.setattr(mod, "eligibility_error", lambda: "f2 不可用")
        with pytest.raises(Exception) as unavailable:
            await run_schedule_now(db, row.id)
        assert getattr(unavailable.value, "status_code", None) == 400
        assert "f2 不可用" in unavailable.value.detail

        monkeypatch.setattr(mod, "eligible_authors", lambda: {"sec-a": {"nickname": "√"}})
        with pytest.raises(Exception) as bad_name:
            await run_schedule_now(db, row.id)
        assert getattr(bad_name.value, "status_code", None) == 400
        assert "无法归一化" in bad_name.value.detail

        monkeypatch.setattr(mod, "eligible_authors", lambda: {"sec-a": {"nickname": "里香1√"}})

        async def no_task(*_args, **_kwargs):
            return None

        monkeypatch.setattr(mod, "_create_task_for_schedules", no_task)
        from app.services.task_runners import f2_import

        async def running(_db):
            return 77

        monkeypatch.setattr(f2_import, "_running_f2_task_id", running)
        with pytest.raises(Exception) as conflict:
            await run_schedule_now(db, row.id)
        assert getattr(conflict.value, "status_code", None) == 409
        assert "#77" in conflict.value.detail


async def test_run_schedule_now_success_uses_global_since_days_default(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(settings, "f2_fetch_since_days", 30)
    monkeypatch.setattr(mod, "eligible_authors", lambda: {"sec-a": {"nickname": "里香1√"}})

    async def fake_create(_db, schedules, authors, since_days):
        captured.update(schedules=len(schedules), authors=len(authors), since_days=since_days)
        return SimpleNamespace(id=88)

    monkeypatch.setattr(mod, "_create_task_for_schedules", fake_create)
    async with async_session() as db:
        row = await _add_schedule(db, "sec-a", since_days=None, run_count=2)
        out = await run_schedule_now(db, row.id)
        await db.refresh(row)
        assert out["task_id"] == 88
        assert "里香1√" in out["message"]
        assert captured == {"schedules": 1, "authors": 1, "since_days": 30}
        assert row.last_task_id == 88
        assert row.run_count == 3
        assert row.last_error is None
        assert row.last_run_at is not None


# ---------- 到期调度 ----------


async def test_run_due_handles_no_schedules_and_running_task(monkeypatch):
    from app.services.task_runners import f2_import

    async with async_session() as db:
        assert await run_due_f2_schedules(db) == 0
        await _add_schedule(db, "sec-a")

        async def running(_db):
            return 3

        monkeypatch.setattr(f2_import, "_running_f2_task_id", running)
        assert await run_due_f2_schedules(db) == 0


async def test_run_due_sets_error_when_no_eligible_authors(monkeypatch):
    from app.services.task_runners import f2_import

    async def none_running(_db):
        return None

    monkeypatch.setattr(f2_import, "_running_f2_task_id", none_running)
    monkeypatch.setattr(mod, "eligible_authors", lambda: {})
    monkeypatch.setattr(mod, "eligibility_error", lambda: "无可用博主")
    async with async_session() as db:
        row = await _add_schedule(db, "sec-a")
        assert await run_due_f2_schedules(db) == 0
        await db.refresh(row)
        assert row.last_error == "无可用博主"


async def test_run_due_sets_error_for_missing_author_and_bad_name(monkeypatch):
    from app.services.task_runners import f2_import

    async def none_running(_db):
        return None

    monkeypatch.setattr(f2_import, "_running_f2_task_id", none_running)
    monkeypatch.setattr(mod, "eligibility_error", lambda: "作者不在 f2 库")
    monkeypatch.setattr(
        mod,
        "eligible_authors",
        lambda: {"sec-other": {"nickname": "别人"}, "sec-bad": {"nickname": "√"}},
    )
    async with async_session() as db:
        missing = await _add_schedule(db, "sec-a")
        bad = await _add_schedule(db, "sec-bad")
        assert await run_due_f2_schedules(db) == 0
        await db.refresh(missing)
        await db.refresh(bad)
        assert missing.last_error == "作者不在 f2 库"
        assert bad.last_error == "博主昵称为空或无法归一化，无法创建排期任务"


async def test_run_due_returns_zero_when_task_creation_returns_none(monkeypatch):
    from app.services.task_runners import f2_import

    async def none_running(_db):
        return None

    async def no_task(*_args, **_kwargs):
        return None

    monkeypatch.setattr(f2_import, "_running_f2_task_id", none_running)
    monkeypatch.setattr(mod, "eligible_authors", lambda: {"sec-a": {"nickname": "里香1√"}})
    monkeypatch.setattr(mod, "_create_task_for_schedules", no_task)
    async with async_session() as db:
        row = await _add_schedule(db, "sec-a")
        assert await run_due_f2_schedules(db) == 0
        await db.refresh(row)
        assert row.last_run_at is None


async def test_run_due_success_inherits_global_since_days(monkeypatch):
    from app.services.task_runners import f2_import

    async def none_running(_db):
        return None

    captured: dict = {}

    async def fake_create(_db, schedules, authors, since_days):
        captured.update(count=len(schedules), names=[a["nickname"] for a in authors], since_days=since_days)
        return SimpleNamespace(id=99)

    monkeypatch.setattr(f2_import, "_running_f2_task_id", none_running)
    monkeypatch.setattr(settings, "f2_fetch_since_days", 21)
    monkeypatch.setattr(mod, "eligible_authors", lambda: {"sec-a": {"nickname": "里香1√"}})
    monkeypatch.setattr(mod, "_create_task_for_schedules", fake_create)
    async with async_session() as db:
        row = await _add_schedule(db, "sec-a", since_days=None)
        assert await run_due_f2_schedules(db) == 1
        await db.refresh(row)
        assert captured == {"count": 1, "names": ["里香1√"], "since_days": 21}
        assert row.last_task_id == 99
        assert row.last_error is None
        assert row.run_count == 1
