"""scraper 路由补测：f2 自动获取修复、收藏夹诊断重试、Cookie 刷新、统计与任务删除。

覆盖 ``app/routers/scraper.py`` 中与 2026-12 新功能相关的分支：
- ``POST /f2-collects/repair`` 的瞬时错误重试一次与「问题仍在」；
- ``PUT /f2-auto`` 的模式/收藏夹持久化与文案；
- ``POST /f2-auto/repair`` 的非法模式回退、不可用关闭、运行中告警、落盘修复；
- ``GET /stats`` 的越界天数回退、Chrome 委托、任务日志、任务删除与清空；
- ``POST /f2-import`` 并发复用已有进行中任务。

不触网、不启动真实 Chrome / 采集子进程。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from app.config import settings
from app.database import async_session
from app.models.scraper import ScraperTask
from app.models.task import TaskQueue
from app.routers import scraper as scraper_router
from app.services import f2 as f2_app
from app.services import task_runner
from app.services.scraper import process as scraper_process


@pytest.fixture(autouse=True)
def _no_scraper_subprocess(monkeypatch):
    """禁止测试真的拉起采集子进程（否则会启动 Playwright / 浏览器）。"""
    monkeypatch.setattr(scraper_process, "_launch_scraper_process", lambda _task_id: None)


def _auto_status(**overrides: Any) -> dict[str, Any]:
    """``get_f2_auto_status`` 的默认返回结构；按用例覆盖字段。"""
    base: dict[str, Any] = {
        "enabled": True,
        "mode": "post",
        "interval_hours": 24,
        "skip_live": False,
        "available": True,
        "reason": "可增量下载 1 个已登记博主的新作品",
        "like_available": True,
        "like_reason": "已配置「我的主页链接」",
        "collection_unsupported": False,
        "collect_ids": [],
        "authors": 1,
        "last_task_at": None,
        "next_due_at": None,
        "running_task_id": None,
        "running": None,
    }
    base.update(overrides)
    return base


def _patch_auto_status(
    monkeypatch: pytest.MonkeyPatch,
    first: dict[str, Any],
    second: dict[str, Any] | None = None,
) -> list[int]:
    """按调用次序返回状态（路由会调两次：判定与返回体）。"""
    responses = [first, second if second is not None else first]
    calls: list[int] = []

    async def _fake(_db: Any) -> dict[str, Any]:
        calls.append(1)
        return responses[min(len(calls) - 1, len(responses) - 1)]

    monkeypatch.setattr(task_runner, "get_f2_auto_status", _fake)
    return calls


def _capture_env_update(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    saved: dict[str, str] = {}

    async def _fake(updates: dict[str, str]) -> None:
        saved.update(updates)

    monkeypatch.setattr("app.routers.ai_shared._update_env_file", _fake)
    return saved


# ═══════════════════════════════════════════════════════════════
#  POST /f2-collects/repair：诊断重试
# ═══════════════════════════════════════════════════════════════


def _diagnosis(state: str, ok: bool = False, **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "state": state,
        "ok": ok,
        "cookie_source": "conf/app.yaml",
        "cookie_len": 1200,
        "cookie_fields": 30,
        "has_sessionid": True,
        "folders_count": 0,
        "issues": [],
        "next_steps": [],
    }
    base.update(extra)
    return base


def test_f2_collects_repair_returns_ok_without_retry(client, monkeypatch):
    """首次诊断即成功：不再重复打接口，repairs 明确「收藏夹接口可用」。"""
    calls = {"n": 0}

    def _diag():
        calls["n"] += 1
        return _diagnosis("ok", True, folders_count=2, issues=[], next_steps=[])

    monkeypatch.setattr(f2_app, "diagnose_collect_folders", _diag)
    body = client.post("/api/scraper/f2-collects/repair").json()

    assert calls["n"] == 1
    assert body["ok"] is True
    assert body["repairs"] == ["收藏夹接口可用"]
    assert body["folders_count"] == 2


@pytest.mark.parametrize("first_state", ["api_error", "unknown"])
def test_f2_collects_repair_retries_transient_error_then_recovers(client, monkeypatch, first_state):
    """瞬时错误（api_error/unknown）重试一次；第二次成功则报「已恢复」。"""
    calls = {"n": 0}
    responses = [_diagnosis(first_state), _diagnosis("ok", True, folders_count=1)]

    def _diag():
        calls["n"] += 1
        return responses.pop(0)

    monkeypatch.setattr(f2_app, "diagnose_collect_folders", _diag)
    body = client.post("/api/scraper/f2-collects/repair").json()

    assert calls["n"] == 2
    assert body["ok"] is True
    assert body["state"] == "ok"
    assert body["repairs"] == ["收藏夹接口已恢复（重试成功）"]


@pytest.mark.parametrize("first_state", ["api_error", "unknown"])
def test_f2_collects_repair_reports_problem_remaining_after_retry(client, monkeypatch, first_state):
    """重试后仍失败：返回第二次诊断，并明确「已重试一次，问题仍在」。"""
    calls = {"n": 0}
    responses = [
        _diagnosis(first_state, issues=["第一次失败"]),
        _diagnosis("api_error", issues=["第二次仍失败"]),
    ]

    def _diag():
        calls["n"] += 1
        return responses.pop(0)

    monkeypatch.setattr(f2_app, "diagnose_collect_folders", _diag)
    body = client.post("/api/scraper/f2-collects/repair").json()

    assert calls["n"] == 2
    assert body["ok"] is False
    assert body["issues"] == ["第二次仍失败"]
    assert body["repairs"] == ["已重试一次，问题仍在"]


@pytest.mark.parametrize("state", ["cookie_expired", "cookie_missing", "no_folders", "config_error"])
def test_f2_collects_repair_does_not_retry_definitive_states(client, monkeypatch, state):
    """确定性状态（Cookie 过期/缺失、确实无夹、配置错误）：不重复打接口。"""
    calls = {"n": 0}

    def _diag():
        calls["n"] += 1
        return _diagnosis(state, issues=["确定性问题"])

    monkeypatch.setattr(f2_app, "diagnose_collect_folders", _diag)
    body = client.post("/api/scraper/f2-collects/repair").json()

    assert calls["n"] == 1
    assert body["state"] == state
    assert body["repairs"] == []
    assert body["issues"] == ["确定性问题"]


# ═══════════════════════════════════════════════════════════════
#  PUT /f2-auto：模式/收藏夹持久化与文案
# ═══════════════════════════════════════════════════════════════


def test_f2_auto_put_persists_mode_and_collect_ids(client, monkeypatch):
    """PUT 带 mode + collect_ids：settings 与 .env 同步更新，ID 去重保序。"""
    saved = _capture_env_update(monkeypatch)
    status_calls = _patch_auto_status(
        monkeypatch,
        _auto_status(mode="collection", interval_hours=6, skip_live=True, collect_ids=["333", "444"]),
    )

    resp = client.put(
        "/api/scraper/f2-auto",
        params={
            "enabled": "true",
            "interval_hours": 6,
            "skip_live": "true",
            "mode": "collection",
            "collect_ids": "333,444,333",
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["auto"]["mode"] == "collection"
    assert body["auto"]["collect_ids"] == ["333", "444"]
    assert "我的收藏" in body["message"]
    assert "6 小时" in body["message"]
    assert saved == {
        "F2_IMPORT_AUTO_ENABLED": "true",
        "F2_IMPORT_INTERVAL_HOURS": "6",
        "F2_IMPORT_AUTO_SKIP_LIVE": "true",
        "F2_IMPORT_AUTO_MODE": "collection",
        "F2_IMPORT_AUTO_COLLECT_IDS": "333,444",
    }
    assert settings.f2_import_auto_mode == "collection"
    assert settings.f2_import_auto_collect_ids == "333,444"
    assert status_calls  # 返回体里的 auto 来自统一状态查询


def test_f2_auto_put_like_label_and_missing_fields_unchanged(client, monkeypatch):
    """只改开关/模式：未传的字段不被覆盖；like 模式文案显示「我的喜欢」。"""
    saved = _capture_env_update(monkeypatch)
    monkeypatch.setattr(settings, "f2_import_interval_hours", 12)
    monkeypatch.setattr(settings, "f2_import_auto_mode", "post")
    monkeypatch.setattr(settings, "f2_import_auto_collect_ids", "111")
    _patch_auto_status(monkeypatch, _auto_status(mode="like", interval_hours=12, enabled=False))

    body = client.put(
        "/api/scraper/f2-auto", params={"enabled": "false", "mode": "like"}
    ).json()

    assert "我的喜欢" in body["message"]
    # 没传 interval_hours/skip_live/collect_ids：settings 与 .env 键保持原样
    assert settings.f2_import_interval_hours == 12
    assert settings.f2_import_auto_collect_ids == "111"
    assert saved == {"F2_IMPORT_AUTO_ENABLED": "false", "F2_IMPORT_AUTO_MODE": "like"}


def test_f2_auto_put_empty_collect_ids_clears_selection(client, monkeypatch):
    """显式传空 collect_ids：清空已选收藏夹（不是忽略参数）。"""
    saved = _capture_env_update(monkeypatch)
    monkeypatch.setattr(settings, "f2_import_auto_collect_ids", "111,222")
    _patch_auto_status(monkeypatch, _auto_status(mode="collection", collect_ids=[]))

    body = client.put(
        "/api/scraper/f2-auto",
        params={"enabled": "true", "mode": "collection", "collect_ids": ""},
    ).json()

    assert settings.f2_import_auto_collect_ids == ""
    assert saved["F2_IMPORT_AUTO_COLLECT_IDS"] == ""
    assert body["auto"]["collect_ids"] == []


def test_f2_auto_put_unknown_mode_falls_back_to_raw_label(client, monkeypatch):
    """状态里的 mode 不在已知三种时，文案直接显示原值（便于排查脏配置）。"""
    monkeypatch.setattr(settings, "f2_import_auto_mode", "weird")
    _patch_auto_status(
        monkeypatch, {"mode": "weird", "interval_hours": 48, "enabled": True}
    )

    body = client.put("/api/scraper/f2-auto", params={"enabled": "true", "persist": "false"}).json()

    assert "weird" in body["message"]
    assert "48 小时" in body["message"]


# ═══════════════════════════════════════════════════════════════
#  POST /f2-auto/repair：自检与保守修复
# ═══════════════════════════════════════════════════════════════


def test_f2_auto_repair_resets_invalid_mode(client, monkeypatch):
    """非法模式回退 post，并在 issues / repairs 里说清楚；不自动开启自动获取。"""
    monkeypatch.setattr(settings, "f2_import_auto_enabled", False)
    monkeypatch.setattr(settings, "f2_import_auto_mode", "nonsense")
    _patch_auto_status(monkeypatch, _auto_status(enabled=False, mode="post"))

    body = client.post("/api/scraper/f2-auto/repair", params={"persist": "false"}).json()

    assert body["ok"] is False
    assert any("自动获取模式非法：nonsense" in issue for issue in body["issues"])
    assert "已将自动获取模式回退为「博主主页作品」" in body["repairs"]
    assert settings.f2_import_auto_mode == "post"
    assert settings.f2_import_auto_enabled is False  # 保守修复：不自动开启


def test_f2_auto_repair_disables_when_post_mode_unavailable(client, monkeypatch):
    """post 模式不可用（f2 未装/作者库为空）：关闭自动获取并说明原因。"""
    monkeypatch.setattr(settings, "f2_import_auto_enabled", True)
    monkeypatch.setattr(settings, "f2_import_auto_mode", "post")
    _patch_auto_status(
        monkeypatch,
        _auto_status(enabled=True, mode="post", available=False, reason="f2 用户库为空"),
        _auto_status(enabled=False, mode="post", available=False, reason="f2 用户库为空"),
    )

    body = client.post("/api/scraper/f2-auto/repair", params={"persist": "false"}).json()

    assert body["ok"] is False
    assert any("自动获取当前模式不可用：f2 用户库为空" in issue for issue in body["issues"])
    assert "已关闭自动获取（当前模式不可用）" in body["repairs"]
    assert settings.f2_import_auto_enabled is False
    assert body["auto"]["enabled"] is False


def test_f2_auto_repair_disables_when_like_mode_unavailable(client, monkeypatch):
    """like 模式缺「我的主页链接」：不能假装可用，关闭自动获取。"""
    monkeypatch.setattr(settings, "f2_import_auto_enabled", True)
    monkeypatch.setattr(settings, "f2_import_auto_mode", "like")
    _patch_auto_status(
        monkeypatch,
        _auto_status(
            enabled=True,
            mode="like",
            like_available=False,
            like_reason="未配置「我的主页链接」",
        ),
        _auto_status(enabled=False, mode="like", like_available=False),
    )

    body = client.post("/api/scraper/f2-auto/repair", params={"persist": "false"}).json()

    assert body["ok"] is False
    assert any("未配置「我的主页链接」" in issue for issue in body["issues"])
    assert "已关闭自动获取（当前模式不可用）" in body["repairs"]
    assert settings.f2_import_auto_enabled is False


def test_f2_auto_repair_disables_collection_without_folders(client, monkeypatch):
    """收藏模式已开启但没选自动收藏夹：先关闭自动获取，提示选夹后再开（避免调度空转）。"""
    monkeypatch.setattr(settings, "f2_import_auto_enabled", True)
    monkeypatch.setattr(settings, "f2_import_auto_mode", "collection")
    monkeypatch.setattr(settings, "f2_import_auto_collect_ids", "")
    _patch_auto_status(
        monkeypatch,
        _auto_status(enabled=True, mode="collection", collect_ids=[]),
        _auto_status(enabled=False, mode="collection", collect_ids=[]),
    )

    body = client.post("/api/scraper/f2-auto/repair", params={"persist": "false"}).json()

    assert body["ok"] is False
    assert any("还没有选择自动收藏夹" in issue for issue in body["issues"])
    assert any("请选择自动收藏夹后再重新开启" in repair for repair in body["repairs"])
    assert settings.f2_import_auto_enabled is False
    assert body["auto"]["enabled"] is False


def test_f2_auto_repair_warns_running_task_but_keeps_enabled(client, monkeypatch):
    """已有任务在跑：只给 warning，不关闭自动获取（任务结束后调度会继续）。"""
    monkeypatch.setattr(settings, "f2_import_auto_enabled", True)
    monkeypatch.setattr(settings, "f2_import_auto_mode", "post")
    _patch_auto_status(
        monkeypatch, _auto_status(enabled=True, mode="post", running_task_id=42)
    )

    body = client.post("/api/scraper/f2-auto/repair", params={"persist": "false"}).json()

    assert body["ok"] is True
    assert body["issues"] == []
    assert body["warnings"] == ["当前已有采集任务 #42 在执行"]
    assert body["repairs"] == []
    assert settings.f2_import_auto_enabled is True


def test_f2_auto_repair_persists_fixed_config_to_env(client, monkeypatch):
    """persist=true：把修复后的开关/模式/间隔写入 .env，修复三者漂移。"""
    saved = _capture_env_update(monkeypatch)
    monkeypatch.setattr(settings, "f2_import_auto_enabled", True)
    monkeypatch.setattr(settings, "f2_import_auto_mode", "bogus")
    monkeypatch.setattr(settings, "f2_import_interval_hours", 12)
    monkeypatch.setattr(settings, "f2_import_auto_skip_live", True)
    monkeypatch.setattr(settings, "f2_import_auto_collect_ids", "111")
    _patch_auto_status(
        monkeypatch, _auto_status(enabled=True, mode="post", interval_hours=12, skip_live=True)
    )

    body = client.post("/api/scraper/f2-auto/repair").json()

    assert body["ok"] is False  # 有非法模式 issue
    assert "已把生效配置同步写入 .env" in body["repairs"]
    assert saved == {
        "F2_IMPORT_AUTO_ENABLED": "true",
        "F2_IMPORT_INTERVAL_HOURS": "12",
        "F2_IMPORT_AUTO_SKIP_LIVE": "true",
        "F2_IMPORT_AUTO_MODE": "post",
        "F2_IMPORT_AUTO_COLLECT_IDS": "111",
    }
    assert settings.f2_import_auto_mode == "post"


def test_f2_auto_repair_healthy_disabled_is_noop(client, monkeypatch):
    """关闭状态且配置合法：ok=True、无 issue/repair，不擅自开启。"""
    monkeypatch.setattr(settings, "f2_import_auto_enabled", False)
    monkeypatch.setattr(settings, "f2_import_auto_mode", "post")
    _patch_auto_status(monkeypatch, _auto_status(enabled=False, mode="post"))

    body = client.post("/api/scraper/f2-auto/repair", params={"persist": "false"}).json()

    assert body == {
        "ok": True,
        "issues": [],
        "warnings": [],
        "repairs": [],
        "auto": _auto_status(enabled=False, mode="post"),
    }


# ═══════════════════════════════════════════════════════════════
#  /f2-cookie/refresh、/stats、/cdp-check、Chrome 生命周期
# ═══════════════════════════════════════════════════════════════


def test_f2_cookie_refresh_rejects_too_short_browser(client):
    """browser 参数长度不足 2：由 FastAPI 校验直接 422，不进入服务层。"""
    resp = client.post("/api/scraper/f2-cookie/refresh", params={"browser": "a"})
    assert resp.status_code == 422


def test_scraper_stats_clamps_out_of_range_days(client, monkeypatch):
    """days 越界（<1 或 >365）回退 30 天；合法值原样传入服务层。"""
    seen: list[int] = []

    async def _fake(days: int) -> dict[str, Any]:
        seen.append(days)
        return {"days": days}

    monkeypatch.setattr(scraper_router.scraper_service, "get_scraper_stats", _fake)

    assert client.get("/api/scraper/stats", params={"days": 0}).json()["days"] == 30
    assert client.get("/api/scraper/stats", params={"days": 400}).json()["days"] == 30
    assert client.get("/api/scraper/stats", params={"days": 7}).json()["days"] == 7
    assert seen == [30, 30, 7]


def test_cdp_check_delegates_to_service(client, monkeypatch):
    """CDP 检测接口把端口透传给服务层，并原样返回结果。"""
    seen: list[int] = []

    async def _fake(port: int) -> dict[str, Any]:
        seen.append(port)
        return {"port": port, "ready": True}

    monkeypatch.setattr(scraper_router.scraper_service, "check_cdp", _fake)
    body = client.get("/api/scraper/cdp-check/9333").json()

    assert seen == [9333]
    assert body == {"port": 9333, "ready": True}


@pytest.mark.parametrize("force", ["true", "false"])
def test_f2_rollback_preview_route_forwards_force(client, monkeypatch, force):
    """回滚预览路由：把 force 透传给服务层并原样返回预览结果（只读，不删数据）。"""
    from app.services.scraper import f2_results

    seen: list[tuple[int, bool]] = []

    async def _fake_preview(_db: Any, task_id: int, *, force: bool = False) -> dict[str, Any]:
        seen.append((task_id, force))
        return {"task_id": task_id, "force": force, "deletable": 2, "kept": 1}

    monkeypatch.setattr(f2_results, "preview_f2_task_rollback", _fake_preview)
    body = client.get(
        "/api/scraper/f2-tasks/123/rollback/preview", params={"force": force}
    ).json()

    expected = force == "true"
    assert seen == [(123, expected)]
    assert body == {"task_id": 123, "force": expected, "deletable": 2, "kept": 1}


def test_chrome_lifecycle_routes_delegate_without_side_effects(client, monkeypatch):
    """Chrome 启停/状态接口走线程池委托给 chrome_manager；这里打桩确认接线与返回值。"""
    calls: list[str] = []

    class _FakeChrome:
        def start(self) -> dict[str, Any]:
            calls.append("start")
            return {"started": True}

        def stop(self) -> dict[str, Any]:
            calls.append("stop")
            return {"stopped": True}

        def status(self) -> dict[str, Any]:
            calls.append("status")
            return {"running": False}

    monkeypatch.setattr(scraper_router, "chrome_manager", _FakeChrome())

    assert client.post("/api/scraper/chrome/start").json() == {"started": True}
    assert client.post("/api/scraper/chrome/stop").json() == {"stopped": True}
    assert client.get("/api/scraper/chrome/status").json() == {"running": False}
    assert calls == ["start", "stop", "status"]


def test_task_log_returns_last_200_lines_and_404_when_missing(client):
    """任务日志：大文件只返回最后 200 行；文件不存在给 404。"""
    log_dir = Path(settings.storage_root) / "logs" / "scraper"
    log_dir.mkdir(parents=True, exist_ok=True)
    task_id = 987801
    log_file = log_dir / f"task_{task_id}.log"
    log_file.write_text("\n".join(f"line-{i}" for i in range(205)), encoding="utf-8")
    try:
        body = client.get(f"/api/scraper/tasks/{task_id}/log").json()
        assert body["task_id"] == task_id
        assert body["total_lines"] == 205
        assert body["content"].splitlines()[0] == "line-5"
        assert body["content"].splitlines()[-1] == "line-204"
        assert body["size_bytes"] == log_file.stat().st_size

        missing = client.get("/api/scraper/tasks/987802/log")
        assert missing.status_code == 404
        assert "日志文件不存在" in missing.json()["detail"]
    finally:
        log_file.unlink(missing_ok=True)


# ═══════════════════════════════════════════════════════════════
#  任务删除 / 清空 / f2-import 复用
# ═══════════════════════════════════════════════════════════════


def _create_scraper_task(client, keyword: str = "穿搭") -> int:
    resp = client.post(
        "/api/scraper/tasks",
        json={"platform": "douyin", "keywords": [keyword], "max_count": 5},
    )
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


async def _set_scraper_status(task_id: int, status: str) -> None:
    async with async_session() as db:
        row = await db.get(ScraperTask, task_id)
        assert row is not None
        row.status = status
        await db.commit()


def test_delete_single_task_requires_terminal_state(client):
    """单条删除：运行中/等待中拒绝（400）；终态可删并返回 id。"""
    task_id = _create_scraper_task(client)

    blocked = client.delete(f"/api/scraper/tasks/{task_id}")
    assert blocked.status_code == 400
    assert "先取消再删除" in blocked.json()["detail"]

    # 终态（completed）才允许删除
    asyncio.run(_set_scraper_status(task_id, "completed"))

    deleted = client.delete(f"/api/scraper/tasks/{task_id}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": 1, "id": task_id}
    assert client.delete(f"/api/scraper/tasks/{task_id}").status_code == 404


def test_clear_all_tasks_keeps_running_records(client):
    """清空历史：只删终态，pending/running 记录必须保留（否则不可见但仍在跑）。"""
    done_id = _create_scraper_task(client, "已完成")
    running_id = _create_scraper_task(client, "进行中")
    asyncio.run(_set_scraper_status(done_id, "failed"))

    cleared = client.delete("/api/scraper/tasks")
    assert cleared.status_code == 200
    assert cleared.json() == {"deleted": 1}

    listing = client.get("/api/scraper/tasks").json()
    remaining_ids = {item["id"] for item in listing["items"]}
    assert running_id in remaining_ids
    assert done_id not in remaining_ids


def test_f2_import_endpoint_reuses_existing_running_task(client):
    """连点「一键获取素材」：第二次复用进行中的任务，不新建第二个任务。"""
    first = client.post("/api/scraper/f2-import", params={"fetch": "false"})
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["task_id"] is not None
    assert "reused" not in first_body

    second = client.post("/api/scraper/f2-import", params={"fetch": "false"})
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert second_body["task_id"] == first_body["task_id"]
    assert second_body["reused"] is True
    assert "已有进行中" in second_body["message"]
    assert f"#{first_body['task_id']}" in second_body["message"]


async def test_f2_import_route_function_returns_reused_branch_directly(client):
    """直接调用路由函数（绕过 TestClient 线程）：锁内复用分支返回 reused 且只建 1 条任务。"""
    from sqlalchemy import func, select

    from app.routers.scraper import create_f2_import

    route_kwargs: dict[str, Any] = {
        "fetch": False,
        "authors": None,
        "limit": None,
        "skip_live": False,
        "fetch_limit": None,
        "make_thumbnails": True,
        "prune_downloads": False,
        "since_days": None,
        "include_unknown_authors": False,
        "mode": "post",
        "like_user": None,
        "register_bloggers": True,
        "like_max_counts": None,
        "profiles": None,
        "profiles_array": None,
        "collect_ids": None,
        "collect_ids_array": None,
        "allow_all_collect": False,
        "body": None,
    }
    async with async_session() as db:
        first = await create_f2_import(db=db, **route_kwargs)
        second = await create_f2_import(db=db, **route_kwargs)
        count = (
            await db.execute(
                select(func.count())
                .select_from(TaskQueue)
                .where(TaskQueue.type == "f2_import")
            )
        ).scalar()

    assert first["task_id"] is not None and "reused" not in first
    assert second == {
        "message": f"已有进行中的一键获取素材任务（#{first['task_id']}），请等待完成或先取消",
        "task_id": first["task_id"],
        "reused": True,
    }
    assert count == 1
