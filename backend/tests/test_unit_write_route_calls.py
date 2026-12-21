"""写操作 / 破坏性接口的直接调用证据（2026-11-04 测试体系评测 P1-6）。

评测指出一批写路径只有服务层或间接覆盖。这里用 `client` 直接打到路由，并把
真正的副作用函数替换成探针：锁定「路由 → 服务层参数」这一层不被改坏。

不替代各服务自己的业务用例；只补「这个入口有没有人真的调过」。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services import generation_service, scraper_service


async def test_generate_confirm_route_passes_filenames(client, monkeypatch):
    seen: dict = {}

    async def fake_confirm(db, run_id, filenames, *, tag_ids=None, caption_from_prompt=True):
        seen.update(run_id=run_id, filenames=filenames, tag_ids=tag_ids, caption=caption_from_prompt)
        return {"imported": len(filenames)}

    monkeypatch.setattr(generation_service, "confirm_import", fake_confirm)
    resp = client.post(
        "/api/generate/runs/7/confirm",
        json={"filenames": ["01.png", "02.png"], "tag_ids": [3], "caption_from_prompt": False},
    )
    assert resp.status_code == 200
    assert resp.json() == {"imported": 2}
    assert seen == {
        "run_id": 7,
        "filenames": ["01.png", "02.png"],
        "tag_ids": [3],
        "caption": False,
    }


async def test_generate_retry_route_passes_seed(client, monkeypatch):
    seen: dict = {}

    async def fake_retry(db, run_id, seed=0):
        seen.update(run_id=run_id, seed=seed)
        return {"run_id": 9}

    monkeypatch.setattr(generation_service, "retry_run", fake_retry)
    resp = client.post("/api/generate/runs/5/retry?seed=123")
    assert resp.status_code == 200
    assert seen == {"run_id": 5, "seed": 123}


async def test_generate_regenerate_route_passes_filename_and_seed(client, monkeypatch):
    seen: dict = {}

    async def fake_regen(db, run_id, filename, seed=0, group_id=None):
        seen.update(run_id=run_id, filename=filename, seed=seed, group_id=group_id)
        return {"run_id": 10}

    monkeypatch.setattr(generation_service, "regenerate_candidate", fake_regen)
    resp = client.post("/api/generate/runs/5/regenerate?filename=02.png&seed=88")
    assert resp.status_code == 200
    assert seen == {
        "run_id": 5,
        "filename": "02.png",
        "seed": 88,
        "group_id": None,
    }


async def test_generate_regenerate_route_passes_group_id(client, monkeypatch):
    """regenerate 的 group_id 原样透传到 service；空串按「不传」处理。"""
    seen: list[dict] = []

    async def fake_regen(db, run_id, filename, seed=0, group_id=None):
        seen.append(
            {"run_id": run_id, "filename": filename, "seed": seed, "group_id": group_id}
        )
        return {"run_id": 11}

    monkeypatch.setattr(generation_service, "regenerate_candidate", fake_regen)
    group_id = "a1b2c3d4e5f60718293a4b5c6d7e8f90"

    resp = client.post(
        f"/api/generate/runs/5/regenerate?filename=02.png&seed=7&group_id={group_id}"
    )
    assert resp.status_code == 200, resp.text
    assert seen[-1]["group_id"] == group_id

    resp = client.post("/api/generate/runs/5/regenerate?filename=02.png&group_id=")
    assert resp.status_code == 200, resp.text
    assert seen[-1]["group_id"] is None


async def test_generate_regenerate_route_rejects_invalid_group_id(client, monkeypatch):
    """非 32 位小写十六进制 → 422 中文；service 不应被调用。"""
    called = False

    async def fake_regen(db, run_id, filename, seed=0, group_id=None):
        nonlocal called
        called = True
        return {"run_id": 11}

    monkeypatch.setattr(generation_service, "regenerate_candidate", fake_regen)
    for bad in ("not-a-group", "A1B2C3D4E5F60718293A4B5C6D7E8F90", "a" * 31, "a" * 33):
        resp = client.post(
            f"/api/generate/runs/5/regenerate?filename=02.png&group_id={bad}"
        )
        assert resp.status_code == 422, (bad, resp.text)
        assert "32 位小写十六进制" in resp.text
    assert called is False


async def test_generate_cleanup_route_passes_days(client, monkeypatch):
    seen: dict = {}

    async def fake_cleanup(db, days=None):
        seen["days"] = days
        return {"removed": 1}

    monkeypatch.setattr(generation_service, "cleanup_expired_runs", fake_cleanup)
    resp = client.post("/api/generate/runs/cleanup?days=3")
    assert resp.status_code == 200
    assert seen == {"days": 3}


async def test_generate_cancel_route_404_for_missing_run(client):
    resp = client.post("/api/generate/runs/999999/cancel")
    assert resp.status_code == 404
    assert "出图批次不存在" in resp.json()["detail"]


async def test_admin_cleanup_orphans_route_direct_call(client):
    """空临时存储下直接调用：应返回统计结构而不是 500。"""
    resp = client.post("/api/admin/cleanup-orphans")
    assert resp.status_code == 200
    body = resp.json()
    assert {"deleted_count", "freed_bytes"} <= set(body)


async def test_admin_deduplicate_route_creates_task(client, monkeypatch):
    from app.services import task_runner

    async def fake_create(db):
        return SimpleNamespace(id=42)

    monkeypatch.setattr(task_runner, "create_deduplicate_task", fake_create)
    # 路由内部是 `from app.services.task_runner import create_deduplicate_task`，
    # patch 模块属性对该导入同样生效（导入发生在调用时）。
    resp = client.post("/api/admin/deduplicate")
    assert resp.status_code == 200
    assert resp.json()["task_id"] == 42


async def test_admin_vector_backfill_route_direct_call(client, monkeypatch):
    from app.services.task_runners import vector_backfill
    from app.services.vector import store as vector_store

    async def fake_flush(db, force=False, extra_ids=None):
        return SimpleNamespace(id=9, total=3)

    monkeypatch.setattr(vector_store, "is_lancedb_available", lambda: True)
    monkeypatch.setattr(vector_backfill, "flush_pending_vector_backfills", fake_flush)
    resp = client.post("/api/admin/vector-backfill")
    assert resp.status_code == 200
    assert resp.json()["task_id"] == 9


@pytest.mark.parametrize(
    ("method", "path", "attr"),
    [
        ("post", "/api/scraper/tasks/77/cancel", "cancel_scraper_task"),
        ("post", "/api/scraper/tasks/77/retry", "retry_single_task"),
        ("post", "/api/scraper/tasks/retry-failed", "retry_failed_scraper_tasks"),
    ],
)
async def test_scraper_write_routes_direct_call(client, monkeypatch, method, path, attr):
    seen: dict = {}

    async def fake(db, *args, **kwargs):
        seen["called"] = (args, kwargs)
        return {"ok": True}

    monkeypatch.setattr(scraper_service, attr, fake)
    resp = getattr(client, method)(path)
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    assert "called" in seen


async def test_f2_rollback_route_direct_call(client, monkeypatch):
    from app.services.scraper import f2_results

    seen: dict = {}

    async def fake_rollback(db, task_id, force=False):
        seen.update(task_id=task_id, force=force)
        return {"deleted": 0}

    monkeypatch.setattr(f2_results, "rollback_f2_task", fake_rollback)
    resp = client.post("/api/scraper/f2-tasks/77/rollback?force=true")
    assert resp.status_code == 200
    assert seen == {"task_id": 77, "force": True}


async def test_bloggers_batch_delete_route_direct_call(client, monkeypatch):
    from app.services.person import batch as person_batch

    seen: dict = {}

    async def fake_batch_delete(db, ids):
        seen["ids"] = ids
        return {"deleted": 0, "blocked": []}

    monkeypatch.setattr(person_batch, "batch_delete", fake_batch_delete)
    resp = client.post("/api/bloggers/batch/delete", json={"ids": [1, 2]})
    assert resp.status_code == 200
    assert seen == {"ids": [1, 2]}


async def test_bloggers_batch_promote_route_direct_call(client, monkeypatch):
    from app.services.person import batch as person_batch

    seen: dict = {}

    async def fake_batch_promote(db, ids):
        seen["ids"] = ids
        return {"promoted": len(ids), "skipped": []}

    monkeypatch.setattr(person_batch, "batch_promote", fake_batch_promote)
    resp = client.post("/api/bloggers/batch/promote", json={"ids": [3]})
    assert resp.status_code == 200
    assert seen == {"ids": [3]}


async def test_admin_find_duplicates_and_backup_status_direct_call(client):
    assert client.get("/api/admin/find-duplicates").status_code == 200
    assert client.get("/api/admin/backup/status").status_code == 200


# ── 参数调优重构第一批（2026-12-15）：配置 / Prompt / 模型配置写路由 ──

_DEFAULT_AI_CONFIG = {
    "timeout": 300,
    "temperature": 0.7,
    "top_p": 0.9,
    "top_k": 40,
    "num_predict": 4096,
    "num_ctx": 16384,
    "think": False,
}


async def test_ai_config_put_route_passes_single_update(client, monkeypatch):
    """PUT /api/ai/config：所有参数一次性交给 update_model_config（单次写锁写入）。"""
    from app.routers import ai_settings

    seen: dict = {}

    async def fake_update(model, updates):
        seen.update(model=model, updates=updates)
        return {**_DEFAULT_AI_CONFIG, **updates}

    monkeypatch.setattr(ai_settings, "update_model_config", fake_update)
    monkeypatch.setattr(ai_settings, "get_default_config", lambda: dict(_DEFAULT_AI_CONFIG))
    monkeypatch.setattr(ai_settings, "get_model_config", lambda _m: dict(_DEFAULT_AI_CONFIG))
    monkeypatch.setattr(ai_settings, "get_all_model_configs", lambda: {})

    resp = client.put("/api/ai/config", json={"timeout": 180, "num_predict": 2048})

    assert resp.status_code == 200, resp.text
    assert seen == {
        "model": ai_settings.settings.ollama_vision_model,
        "updates": {"timeout": 180, "num_predict": 2048},
    }
    body = resp.json()
    assert body["model"] == ai_settings.settings.ollama_vision_model
    assert body["overrides"] == {}
    assert body["values"] == _DEFAULT_AI_CONFIG


async def test_ai_prompt_put_and_delete_routes_call_services(client, monkeypatch):
    """PUT/DELETE /api/ai/prompt：按目标模型调用提示词库绑定 / 解绑服务。"""
    from app.routers import ai_settings

    calls: list[tuple] = []
    state = {"bound": False}

    async def fake_bind(model, prompt_id):
        state["bound"] = prompt_id is not None
        calls.append(("bind", model, prompt_id))

    async def fake_resolve(model):
        return model or "active-model"

    monkeypatch.setattr(ai_settings.prompt_lib, "bind_model_prompt", fake_bind)
    monkeypatch.setattr(ai_settings, "_resolve_model", fake_resolve)
    monkeypatch.setattr(
        ai_settings.prompt_lib,
        "get_model_prompt_binding",
        lambda _m: {"id": 5, "name": "命名提示词", "content": "当前生效 Prompt"}
        if state["bound"]
        else None,
    )
    monkeypatch.setattr(ai_settings.settings, "ai_analysis_prompt", "系统默认 Prompt")

    active = "active-model"

    resp = client.put("/api/ai/prompt", params={"model": active}, json={"prompt_id": 5})
    assert resp.status_code == 200, resp.text
    assert calls[-1] == ("bind", active, 5)
    assert resp.json()["model"] == active
    assert resp.json()["is_custom"] is True
    assert resp.json()["prompt_id"] == 5
    assert resp.json()["prompt_name"] == "命名提示词"
    assert resp.json()["prompt"] == "当前生效 Prompt"
    assert resp.json()["prompt_version"]

    resp = client.delete("/api/ai/prompt", params={"model": active})
    assert resp.status_code == 200, resp.text
    assert calls[-1] == ("bind", active, None)
    body = resp.json()
    assert body["model"] == active
    assert body["prompt"] == "系统默认 Prompt"
    assert body["is_custom"] is False
    assert body["prompt_id"] is None
    assert body["prompt_name"] == "系统默认提示词"
    assert body["prompt_version"]


async def test_ai_model_config_delete_and_copy_routes_call_services(client, monkeypatch):
    """DELETE /model-config 与 POST /model-config/copy：路由 → 服务层参数透传。"""
    from app.routers import ai_settings

    calls: list[tuple] = []

    async def fake_reset(model):
        calls.append(("reset", model))
        return dict(_DEFAULT_AI_CONFIG)

    async def fake_copy_config(source, destination):
        calls.append(("copy_config", source, destination))

    async def fake_copy_prompt(source, destination):
        calls.append(("copy_prompt", source, destination))

    async def fake_resolve(model):
        return model or "active-model"

    monkeypatch.setattr(ai_settings, "reset_model_config", fake_reset)
    monkeypatch.setattr(ai_settings, "copy_model_config", fake_copy_config)
    monkeypatch.setattr(ai_settings, "copy_model_prompt", fake_copy_prompt)
    monkeypatch.setattr(ai_settings, "_resolve_model", fake_resolve)
    monkeypatch.setattr(ai_settings, "get_default_config", lambda: dict(_DEFAULT_AI_CONFIG))
    monkeypatch.setattr(ai_settings, "get_model_config", lambda _m: dict(_DEFAULT_AI_CONFIG))
    monkeypatch.setattr(
        ai_settings, "get_all_model_configs", lambda: {"src": {"timeout": 30}}
    )
    monkeypatch.setattr(ai_settings, "get_all_model_prompts", lambda: {"src": "源 Prompt"})

    resp = client.delete("/api/ai/model-config", params={"model": "dst"})
    assert resp.status_code == 200, resp.text
    assert calls[-1] == ("reset", "dst")
    body = resp.json()
    assert body["model"] == "dst"
    assert body["overrides"] == {}
    assert body["values"] == _DEFAULT_AI_CONFIG

    resp = client.post(
        "/api/ai/model-config/copy", json={"source": "src", "destination": "dst"}
    )
    assert resp.status_code == 200, resp.text
    assert ("copy_config", "src", "dst") in calls
    assert ("copy_prompt", "src", "dst") in calls
    body = resp.json()
    assert body["source"] == "src" and body["destination"] == "dst"
    assert body["copied_config"] is True
    assert body["copied_prompt"] is True
