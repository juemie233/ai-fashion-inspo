"""AI 分析路由的测试（单张 / 批量 / 组合 / 重试 / 历史导出 / 按标签重打）。

**为什么直调 handler**：本项目 TestClient 的请求跑在 anyio portal 线程，不被 coverage
追踪；HTTP 测 router 永远只有「模块级 def 被覆盖」。直接 `await handler(...)` 才是真覆盖。

重点覆盖「不重复调度」与「离线不阻断入队」两条主链路：
- 同一素材被多个入口（单张 / 批量 / 一键重试）反复提交时，必须有去重口径，
  否则同一张图会被并发分析多次、白烧 GPU、日志也互相覆盖；
- Ollama 离线属**可恢复**错误：任务照常入队、由 worker 退避重试，
  不能像早期那样直接拒绝（用户点了按钮却什么都没发生）。
"""

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.database import async_session
from app.config import settings
from app.models.inspiration import AIAnalysisLog, Inspiration
from app.models.task import TaskQueue
from app.routers import ai_analysis as router
from app.schemas.ai_analysis import BatchAnalyzeRequest, TaskCompareApplyIn


# 最近一次 create_batch_analyze_task 的入参（单图分析断言用；每个用例前清空）
CAPTURED: dict[str, object] = {}
# 最近一次 create_multi_analyze_task 的入参（组合重试断言用；每个用例前清空）
MULTI_CAPTURED: dict[str, object] = {}


@pytest.fixture(autouse=True)
def _patch_env(monkeypatch):
    """默认：无进行中素材、Ollama 在线、任务创建走替身（不真正建 worker 任务）。"""

    async def _no_inflight(db):
        return set()

    monkeypatch.setattr(router.ai_svc, "get_inflight_analysis_ids", _no_inflight)

    async def _ollama_ok():
        return True, None

    monkeypatch.setattr(router, "_check_ollama_before_analysis", _ollama_ok)

    class _Task:
        id = 777

    CAPTURED.clear()
    MULTI_CAPTURED.clear()

    async def _create_batch(db, ids, *args, **kwargs):
        CAPTURED["ids"] = ids
        CAPTURED["args"] = args
        CAPTURED["kwargs"] = kwargs
        return _Task()

    class _MultiTask:
        id = 778

    async def _create_multi(db, ids, combos, *args, **kwargs):
        MULTI_CAPTURED["ids"] = ids
        MULTI_CAPTURED["combos"] = combos
        MULTI_CAPTURED["kwargs"] = kwargs
        return _MultiTask()

    monkeypatch.setattr(router, "create_batch_analyze_task", _create_batch)
    monkeypatch.setattr(router, "create_multi_analyze_task", _create_multi)


async def _insp(
    insp_id: str,
    *,
    media_type: str = "image",
    deleted: bool = False,
    file_path: str | None = None,
) -> str:
    from datetime import UTC, datetime

    async with async_session() as db:
        db.add(
            Inspiration(
                id=insp_id,
                source_type="douyin",
                file_path=file_path or f"images/x/{insp_id}.jpg",
                media_type=media_type,
                quality_status="approved",
                deleted_at=datetime.now(UTC) if deleted else None,
            )
        )
        await db.commit()
    return insp_id


# ── 单张分析（task-9 / R2：改为创建 worker 任务，不再 API 进程内直接跑）──


async def test_analyze_single_creates_worker_task(client):
    """单图分析必须创建 batch_analyze 任务（priority=10、force_retry=True）。"""
    await _insp("a1")
    async with async_session() as db:
        result = await router.analyze_inspiration("a1", db=db)

    assert result["status"] == "pending"
    assert result["task_id"] == 777
    assert result["inspiration_id"] == "a1"
    assert CAPTURED["ids"] == ["a1"]
    # P0：单图分析不自动删图
    assert CAPTURED["kwargs"] == {
        "priority": 10,
        "force_retry": True,
        "auto_delete_no_content": False,
    }
    # 旧响应字段保留（上传后 fire-and-forget 的调用方不读它）
    assert result["ollama_will_start"] is False


async def test_analyze_single_persists_real_task(client, monkeypatch):
    """不 mock 建任务函数：落库的任务必须是 batch_analyze / priority=10 / force_retry。"""
    from app.services.task_runner import create_batch_analyze_task as real_create

    monkeypatch.setattr(router, "create_batch_analyze_task", real_create)
    await _insp("a6")

    async with async_session() as db:
        result = await router.analyze_inspiration("a6", db=db)
        task = await db.get(TaskQueue, result["task_id"])

    assert task is not None
    assert task.type == "batch_analyze"
    assert task.priority == 10
    assert task.status == "pending"
    assert (task.result or {}).get("inspiration_ids") == ["a6"]
    assert (task.result or {}).get("retry") is True
    assert (task.result or {}).get("auto_delete_no_content") is False


async def test_analyze_single_404_and_400(client):
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await router.analyze_inspiration("不存在", db=db)
        assert exc.value.status_code == 404

        await _insp("a2", media_type="document")
        with pytest.raises(HTTPException) as exc:
            await router.analyze_inspiration("a2", db=db)
        assert exc.value.status_code == 400


async def test_analyze_single_rejects_trashed(client):
    """垃圾桶素材不参与分析（与批量入口的 NOT_DELETED 口径一致）。"""
    await _insp("a2t", deleted=True)
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await router.analyze_inspiration("a2t", db=db)
    assert exc.value.status_code == 404


async def test_analyze_single_skips_inflight(client, monkeypatch):
    """已进入未完成任务的素材不重复调度（否则同一张图会被分析两次）。"""
    await _insp("a3")

    async def _inflight(db):
        return {"a3"}

    monkeypatch.setattr(router.ai_svc, "get_inflight_analysis_ids", _inflight)

    async with async_session() as db:
        result = await router.analyze_inspiration("a3", db=db)

    assert "已在分析队列中" in result["message"]
    assert result["status"] == "analyzing"
    assert result["task_id"] is None


async def test_analyze_single_when_ollama_offline(client, monkeypatch):
    """Ollama 离线也照常入队（可恢复错误），但要提示用户会自动重试。"""
    await _insp("a4")

    async def _offline():
        return False, "Ollama 未启动，已尝试自动启动"

    monkeypatch.setattr(router, "_check_ollama_before_analysis", _offline)

    async with async_session() as db:
        result = await router.analyze_inspiration("a4", db=db)

    assert result["status"] == "pending"
    assert result["task_id"] == 777
    assert result["ollama_will_start"] is True
    assert "Ollama 未启动" in result["message"]


async def test_analyze_video_creates_task(client):
    """视频同样建任务（首帧解析由 worker 执行器懒做，不阻塞请求）。"""
    await _insp("a5", media_type="video")
    async with async_session() as db:
        result = await router.analyze_inspiration("a5", db=db)

    assert result["status"] == "pending"
    assert CAPTURED["ids"] == ["a5"]


# ── 批量 / 组合 ──


async def test_batch_analyze_legacy_list_format(client):
    await _insp("b1")
    await _insp("b2")

    async with async_session() as db:
        result = await router.batch_analyze(["b1", "b2"], db=db)

    assert result["count"] == 2
    assert result["task_id"] == 777
    assert "批量分析任务" in result["message"]
    assert CAPTURED["kwargs"]["auto_delete_no_content"] is True
    assert result["auto_delete_no_content"] is True


async def test_batch_analyze_filters_invalid_and_reports_skipped(client):
    await _insp("b3")
    await _insp("b4", deleted=True)   # 垃圾桶
    await _insp("b5", media_type="document")

    async with async_session() as db:
        result = await router.batch_analyze(["b3", "b4", "b5", "不存在"], db=db)

    assert result["count"] == 1
    assert result["skipped"] == 3
    assert "跳过 3 个素材（不存在或类型不支持）" in result["message"]


async def test_batch_analyze_message_distinguishes_inflight_skip(client, monkeypatch):
    await _insp("b7")
    await _insp("b8")

    async def _some_inflight(db):
        return {"b7"}

    monkeypatch.setattr(router.ai_svc, "get_inflight_analysis_ids", _some_inflight)

    async with async_session() as db:
        result = await router.batch_analyze(["b7", "b8"], db=db)

    assert result["skipped_by_inflight"] == 1
    assert "跳过 1 个素材（已在分析队列中）" in result["message"]
    assert "不存在或类型不支持" not in result["message"]


async def test_batch_analyze_rejects_when_all_inflight(client, monkeypatch):
    await _insp("b6")

    async def _all_inflight(db):
        return {"b6"}

    monkeypatch.setattr(router.ai_svc, "get_inflight_analysis_ids", _all_inflight)

    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await router.batch_analyze(["b6"], db=db)

    assert exc.value.status_code == 400
    assert "均已在分析队列中" in str(exc.value.detail)


async def test_batch_analyze_404_when_nothing_valid(client):
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await router.batch_analyze(["不存在"], db=db)
    assert exc.value.status_code == 404


async def test_batch_analyze_multi_model_combinations(client):
    """多模型 × 多提示词组合：任务里要带上组合数与 apply_tags 语义。"""
    await _insp("b7")

    async with async_session() as db:
        payload = BatchAnalyzeRequest(
            inspiration_ids=["b7"],
            models=["model-a", "model-b", "model-b"],  # 重复模型要能被去重
            prompt_ids=[0],                            # 0 = 当前默认提示词
            apply_tags=False,
        )
        result = await router.batch_analyze(payload, db=db)

    # 2 个模型（去重后）× 1 个提示词 = 2
    assert result["combinations"] == 2
    assert result["apply_tags"] is False
    assert result["auto_delete_no_content"] is False
    assert "组合分析任务" in result["message"]
    assert MULTI_CAPTURED["kwargs"]["apply_tags"] is False
    assert len(MULTI_CAPTURED["combos"]) == 2


async def test_batch_analyze_rejects_too_many_combinations(client, monkeypatch):
    await _insp("b8")
    monkeypatch.setattr(router, "MAX_MULTI_COMBINATIONS", 1)

    async with async_session() as db:
        payload = BatchAnalyzeRequest(
            inspiration_ids=["b8"],
            models=["m1", "m2"],
            prompt_ids=[0],
            apply_tags=False,
        )
        with pytest.raises(HTTPException) as exc:
            await router.batch_analyze(payload, db=db)

    assert exc.value.status_code == 400
    assert "组合数过多" in str(exc.value.detail)


async def test_batch_analyze_rejects_invalid_prompt_version(client):
    """无效的提示词版本 ID 要 400（不能让任务跑起来才发现选错了版本）。"""
    await _insp("b9")

    async with async_session() as db:
        payload = BatchAnalyzeRequest(
            inspiration_ids=["b9"],
            models=["m1"],
            prompt_ids=[99],
            apply_tags=False,
        )
        with pytest.raises(HTTPException) as exc:
            await router.batch_analyze(payload, db=db)

    assert exc.value.status_code == 400
    assert "无效的提示词 ID" in str(exc.value.detail)


def test_resolve_prompt_combinations_defaults():
    """不给模型/提示词时退化成「当前模型 × 当前提示词」一组，而不是空组合。"""
    combos = router._resolve_prompt_combinations(None, None)
    assert len(combos) == 1


async def test_batch_analyze_object_batch_passes_auto_delete_flag(client):
    """对象格式的显式批量分析：auto_delete_no_content 默认 True 并透传到任务。"""
    await _insp("b10")
    async with async_session() as db:
        result = await router.batch_analyze(
            BatchAnalyzeRequest(inspiration_ids=["b10"]), db=db
        )
    assert result["auto_delete_no_content"] is True
    assert CAPTURED["kwargs"]["auto_delete_no_content"] is True

    await _insp("b11")
    CAPTURED.clear()
    async with async_session() as db:
        result2 = await router.batch_analyze(
            BatchAnalyzeRequest(
                inspiration_ids=["b11"], auto_delete_no_content=False
            ),
            db=db,
        )
    assert result2["auto_delete_no_content"] is False
    assert CAPTURED["kwargs"]["auto_delete_no_content"] is False


async def test_batch_analyze_rejects_multi_with_apply_tags_true(client):
    """P2：组合分析不支持自动合并标签，前端须传 apply_tags=false，否则 400。"""
    await _insp("b12")
    async with async_session() as db:
        payload = BatchAnalyzeRequest(
            inspiration_ids=["b12"],
            models=["m1"],
            prompt_ids=[0],
            apply_tags=True,
        )
        with pytest.raises(HTTPException) as exc:
            await router.batch_analyze(payload, db=db)
    assert exc.value.status_code == 400
    assert "不支持自动合并标签" in str(exc.value.detail)
    assert CAPTURED == {}
    assert MULTI_CAPTURED == {}


def test_batch_analyze_schema_rejects_too_many_ids_and_invalid_models():
    """输入上限：素材数组（去重后）> 30000、模型名明显非法 → 校验失败（422）。"""
    from app.schemas.ai_analysis import MAX_BATCH_ANALYZE_IDS

    too_many = [f"id-{i}" for i in range(MAX_BATCH_ANALYZE_IDS + 1)]
    with pytest.raises(ValidationError):
        BatchAnalyzeRequest(inspiration_ids=too_many)
    # 去重后不超限则通过
    ok = BatchAnalyzeRequest(inspiration_ids=too_many[:-1] + ["id-0"])
    assert len(ok.inspiration_ids) == MAX_BATCH_ANALYZE_IDS

    with pytest.raises(ValidationError):
        BatchAnalyzeRequest(inspiration_ids=["x"], models=["bad model!"])
    with pytest.raises(ValidationError):
        BatchAnalyzeRequest(inspiration_ids=["x"], models=["a" * 129])
    with pytest.raises(ValidationError):
        BatchAnalyzeRequest(inspiration_ids=["x"], prompt_ids=[True])
    with pytest.raises(ValidationError):
        BatchAnalyzeRequest(inspiration_ids=["x"], prompt_ids=[-1])


async def test_batch_analyze_legacy_list_rejects_too_many_ids(client):
    """旧版数组格式绕过 Pydantic → 路由层同样拦截超限（400）。"""
    from app.schemas.ai_analysis import MAX_BATCH_ANALYZE_IDS

    too_many = [f"id-{i}" for i in range(MAX_BATCH_ANALYZE_IDS + 1)]
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await router.batch_analyze(too_many, db=db)
    assert exc.value.status_code == 400
    assert "素材数量过多" in str(exc.value.detail)


async def test_batch_analyze_rejects_total_analysis_limit(client, monkeypatch):
    """总分析数（素材数 × 组合数）超上限 → 400，避免单任务无限膨胀。"""
    await _insp("b13")
    await _insp("b14")
    monkeypatch.setattr(router, "MAX_MULTI_ANALYSIS_ITEMS", 1)
    async with async_session() as db:
        payload = BatchAnalyzeRequest(
            inspiration_ids=["b13", "b14"],
            models=["m1"],
            prompt_ids=[0],
            apply_tags=False,
        )
        with pytest.raises(HTTPException) as exc:
            await router.batch_analyze(payload, db=db)
    assert exc.value.status_code == 400
    assert "总分析数过多" in str(exc.value.detail)
    assert MULTI_CAPTURED == {}


# ── 队列 / 未分析 / 历史 ──


async def test_queue_and_unanalyzed_endpoints(client):
    await _insp("q1")
    async with async_session() as db:
        queue = await router.analysis_queue(db=db)
        unanalyzed = await router.unanalyzed_ids(db=db)

    assert set(queue) >= {"total", "analyzed", "unanalyzed", "failed"}
    assert "q1" in unanalyzed["ids"]
    assert unanalyzed["count"] == len(unanalyzed["ids"])


async def test_history_endpoint_and_bad_date(client):
    await _insp("h1")
    async with async_session() as db:
        data = await router.analysis_history(
            page=1,
            size=20,
            status=None,
            model_name=None,
            prompt_version=None,
            inspiration_id="h1",
            start_date=None,
            end_date=None,
            sort_by=None,
            db=db,
        )
        assert "items" in data and "total" in data

        with pytest.raises(HTTPException) as exc:
            await router.analysis_history(
                page=1,
                size=20,
                status=None,
                model_name=None,
                prompt_version=None,
                inspiration_id=None,
                start_date="不是日期",
                end_date=None,
                sort_by=None,
                db=db,
            )
        assert exc.value.status_code == 400
        assert "时间参数" in str(exc.value.detail)


async def test_history_model_names_and_prompt_versions(client):
    await _insp("h2")
    async with async_session() as db:
        db.add(AIAnalysisLog(inspiration_id="h2", model_name="m-x", log_type="analysis"))
        await db.commit()

        names = await router.get_history_model_names(db=db)
        versions = await router.get_history_prompt_versions(db=db)

    assert "m-x" in names["models"]
    assert "versions" in versions


async def test_history_export_csv_returns_streaming_response(client):
    await _insp("h3")
    async with async_session() as db:
        log = AIAnalysisLog(
            inspiration_id="h3",
            model_name="m-y",
            log_type="analysis",
            raw_response='{"features": ["针织开衫"]}',
            error=None,
        )
        db.add(log)
        await db.flush()
        # CSV 的标签列取「结构化快照」，不是实时解析 raw_response
        from app.models.inspiration import AIAnalysisTag
        from app.models.tag import Tag

        tag = Tag(name="针织开衫", category="item", source="ai_generated")
        db.add(tag)
        await db.flush()
        db.add(AIAnalysisTag(log_id=log.id, tag_id=tag.id, confidence=0.9))
        await db.commit()

    async with async_session() as db:
        response = await router.export_analysis_history_csv(
            status=None,
            model_name=None,
            inspiration_id=None,
            start_date=None,
            end_date=None,
            prompt_version=None,
            db=db,
        )

    text = response.body.decode("utf-8-sig")  # 同步 Response，直接拿 content
    assert "h3" in text
    assert "模型" in text  # 表头（中文列名）
    assert "针织开衫" in text  # 标签列拼进 CSV


# ── 重试 ──


async def test_retry_single_queues_task(client):
    await _insp("r1")
    async with async_session() as db:
        result = await router.retry_analysis("r1", db=db)

    assert result["task_id"] == 777
    assert result["task_type"] == "batch_analyze"
    assert "已重新加入分析队列" in result["message"]
    # P0：重试入口一律不自动删图
    assert CAPTURED["kwargs"]["force_retry"] is True
    assert CAPTURED["kwargs"]["auto_delete_no_content"] is False


async def test_retry_single_404_and_400(client):
    await _insp("r2t", deleted=True)
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await router.retry_analysis("不存在", db=db)
        assert exc.value.status_code == 404

        # 垃圾桶素材不可重试
        with pytest.raises(HTTPException) as exc:
            await router.retry_analysis("r2t", db=db)
        assert exc.value.status_code == 404

        await _insp("r2", media_type="document")
        with pytest.raises(HTTPException) as exc:
            await router.retry_analysis("r2", db=db)
        assert exc.value.status_code == 400


async def test_retry_single_when_inflight(client, monkeypatch):
    await _insp("r3")

    async def _exclude(db, ids):
        return [], {"r3"}

    monkeypatch.setattr(router, "_exclude_inflight_ids", _exclude)

    async with async_session() as db:
        result = await router.retry_analysis("r3", db=db)

    assert result["task_id"] is None
    assert "已在分析队列中" in result["message"]


async def test_retry_all_failed_creates_task(client):
    await _insp("rf1")
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id="rf1",
                model_name=settings.ollama_vision_model,
                log_type="analysis",
                error="超时",
            )
        )
        await db.commit()

    async with async_session() as db:
        result = await router.retry_all_failed(db=db)

    assert result["count"] >= 1
    assert result["task_id"] == 777
    assert result["task_type"] == "batch_analyze"
    assert CAPTURED["kwargs"]["auto_delete_no_content"] is False


async def test_retry_all_failed_when_none(client):
    async with async_session() as db:
        result = await router.retry_all_failed(db=db)
    assert result["count"] == 0
    assert "没有失败" in result["message"]


async def test_retry_all_failed_when_all_inflight(client, monkeypatch):
    await _insp("rf2")
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id="rf2", model_name="m", log_type="analysis", error="超时"
            )
        )
        await db.commit()

    async def _exclude(db, ids):
        return [], set(ids)

    monkeypatch.setattr(router, "_exclude_inflight_ids", _exclude)

    async with async_session() as db:
        result = await router.retry_all_failed(db=db)

    assert result["count"] == 0
    assert "均已在分析队列中" in result["message"]


# ── 历史批量操作 ──


async def test_batch_delete_logs(client):
    await _insp("bd1")
    async with async_session() as db:
        log = AIAnalysisLog(inspiration_id="bd1", model_name="m", log_type="analysis")
        db.add(log)
        await db.commit()
        log_id = log.id

    async with async_session() as db:
        result = await router.batch_delete_logs({"ids": [log_id]}, db=db)
        assert result["deleted"] == 1

        with pytest.raises(HTTPException) as exc:
            await router.batch_delete_logs({"ids": []}, db=db)
        assert exc.value.status_code == 400


async def test_batch_retry_logs(client):
    await _insp("br1")
    async with async_session() as db:
        log = AIAnalysisLog(
            inspiration_id="br1",
            model_name=settings.ollama_vision_model,
            log_type="analysis",
            error="超时",
        )
        db.add(log)
        await db.commit()
        log_id = log.id

    async with async_session() as db:
        result = await router.batch_retry_logs({"ids": [log_id]}, db=db)
        assert result["count"] == 1
        assert result["task_id"] == 777
        assert CAPTURED["kwargs"]["auto_delete_no_content"] is False

        empty = await router.batch_retry_logs({"ids": [999999]}, db=db)
        assert empty["count"] == 0

        with pytest.raises(HTTPException) as exc:
            await router.batch_retry_logs({"ids": "不是列表"}, db=db)
        assert exc.value.status_code == 400

        with pytest.raises(HTTPException) as exc:
            await router.batch_retry_logs({"ids": [True]}, db=db)
        assert exc.value.status_code == 400


# ── 重试上下文保持（P1-3）──


async def test_retry_single_preserves_combination_context(client, monkeypatch):
    """组合失败记录重试：保留原模型/Prompt/apply_tags，走 multi 而不是默认 batch。"""
    await _insp("rc1")
    saved_prompt = "组合分析专用提示词"
    saved_hash = router._prompt_version(saved_prompt)
    monkeypatch.setattr(
        router.prompt_lib,
        "resolve_prompt_text_by_hash",
        lambda version: saved_prompt if version == saved_hash else None,
    )
    monkeypatch.setattr(
        router.prompt_lib,
        "resolve_prompt_metadata",
        lambda model, prompt: {"prompt_id": 7, "prompt_name": "组合分析专用提示词"},
    )
    monkeypatch.setattr(router, "get_model_prompt", lambda model: "当前模型提示词")
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id="rc1",
                model_name="custom-vision",
                log_type="analysis",
                prompt_version=router._prompt_version(saved_prompt),
                error="超时",
                apply_tags=False,
            )
        )
        await db.commit()

    async with async_session() as db:
        result = await router.retry_analysis("rc1", db=db)

    assert result["task_id"] == 778
    assert result["task_type"] == "multi_analyze"
    assert result["mode"] == "multi"
    assert result["apply_tags"] is False
    assert result["prompt_fallbacks"] == []
    assert "组合分析队列" in result["message"]
    assert CAPTURED == {}  # 没有落回默认单模型 batch
    combo = MULTI_CAPTURED["combos"][0]
    assert combo["model"] == "custom-vision"
    assert combo["prompt"] == saved_prompt
    assert combo["prompt_restored"] is True
    assert MULTI_CAPTURED["kwargs"]["apply_tags"] is False
    assert MULTI_CAPTURED["ids"] == ["rc1"]


async def test_retry_single_combo_missing_prompt_falls_back_explicitly(
    client, monkeypatch
):
    """原 Prompt 版本恢复不了：明确回退当前提示词并在响应/任务里注明，不静默改口径。"""
    await _insp("rc2")
    monkeypatch.setattr(router.prompt_lib, "resolve_prompt_text_by_hash", lambda version: None)
    monkeypatch.setattr(
        router.prompt_lib,
        "resolve_prompt_metadata",
        lambda model, prompt: {"prompt_id": None, "prompt_name": "当前提示词"},
    )
    monkeypatch.setattr(
        router, "get_model_prompt", lambda model: f"{model} 当前提示词"
    )
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id="rc2",
                model_name="custom-vision",
                log_type="analysis",
                prompt_version="deadbeef",
                error="超时",
                apply_tags=False,
            )
        )
        await db.commit()

    async with async_session() as db:
        result = await router.retry_analysis("rc2", db=db)

    assert result["task_type"] == "multi_analyze"
    assert result["prompt_fallbacks"]
    assert "回退" in result["message"]
    combo = MULTI_CAPTURED["combos"][0]
    assert combo["prompt"] == "custom-vision 当前提示词"
    assert combo["prompt_restored"] is False
    task_fallbacks = MULTI_CAPTURED["kwargs"]["prompt_fallbacks"]
    assert task_fallbacks and "未找到提示词版本" in task_fallbacks[0]["message"]
    assert MULTI_CAPTURED["kwargs"]["apply_tags"] is False


async def test_retry_all_failed_groups_combination_and_default(client, monkeypatch):
    """一键重试失败：默认单模型 → batch；组合失败 → 按组合分组 multi，互不混跑。"""
    await _insp("rg1")
    await _insp("rg2")
    await _insp("rg3")
    saved_prompt = "组合提示词"
    saved_hash = router._prompt_version(saved_prompt)
    monkeypatch.setattr(
        router.prompt_lib,
        "resolve_prompt_text_by_hash",
        lambda version: saved_prompt if version == saved_hash else None,
    )
    monkeypatch.setattr(
        router.prompt_lib,
        "resolve_prompt_metadata",
        lambda model, prompt: {"prompt_id": None, "prompt_name": "组合提示词"},
    )
    monkeypatch.setattr(router, "get_model_prompt", lambda model: "当前提示词")
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id="rg1",
                model_name=settings.ollama_vision_model,
                log_type="analysis",
                prompt_version=None,
                error="超时",
            )
        )
        for iid in ("rg2", "rg3"):
            db.add(
                AIAnalysisLog(
                    inspiration_id=iid,
                    model_name="combo-model",
                    log_type="analysis",
                    prompt_version=router._prompt_version(saved_prompt),
                    error="超时",
                    apply_tags=False,
                )
            )
        await db.commit()

    async with async_session() as db:
        result = await router.retry_all_failed(db=db)

    assert result["count"] == 3
    assert result["combo_count"] == 1
    assert result["task_ids"] == [777, 778]
    assert len(result["tasks"]) == 2
    assert "组合任务" in result["message"]
    # 默认单模型失败只进 batch（不自动删图）
    assert CAPTURED["ids"] == ["rg1"]
    assert CAPTURED["kwargs"]["force_retry"] is True
    assert CAPTURED["kwargs"]["auto_delete_no_content"] is False
    # 组合失败按原组合分组，apply_tags 保持 False、Prompt 已恢复
    assert MULTI_CAPTURED["ids"] == ["rg2", "rg3"]
    combo = MULTI_CAPTURED["combos"][0]
    assert combo["model"] == "combo-model"
    assert combo["prompt"] == saved_prompt
    assert combo["prompt_restored"] is True
    assert MULTI_CAPTURED["kwargs"]["apply_tags"] is False


async def test_batch_retry_preserves_context_and_filters_inflight(client, monkeypatch):
    """历史批量重试：先做 inflight 过滤；组合日志保留上下文，不被默认参数重跑。"""
    await _insp("bc1")
    saved_prompt = "历史组合提示词"
    saved_hash = router._prompt_version(saved_prompt)
    monkeypatch.setattr(
        router.prompt_lib,
        "resolve_prompt_text_by_hash",
        lambda version: saved_prompt if version == saved_hash else None,
    )
    monkeypatch.setattr(
        router.prompt_lib,
        "resolve_prompt_metadata",
        lambda model, prompt: {"prompt_id": None, "prompt_name": "历史组合提示词"},
    )
    monkeypatch.setattr(router, "get_model_prompt", lambda model: "当前提示词")
    async with async_session() as db:
        log = AIAnalysisLog(
            inspiration_id="bc1",
            model_name="combo-model",
            log_type="analysis",
            prompt_version=router._prompt_version(saved_prompt),
            error="超时",
            apply_tags=False,
        )
        db.add(log)
        await db.commit()
        log_id = log.id

    # 先模拟 inflight 过滤命中 → 不建任务
    real_exclude = router._exclude_inflight_ids

    async def _all_inflight(db, ids):
        return [], set(ids)

    monkeypatch.setattr(router, "_exclude_inflight_ids", _all_inflight)
    async with async_session() as db:
        inflight_result = await router.batch_retry_logs({"ids": [log_id]}, db=db)
    assert inflight_result["count"] == 0
    assert "均已在分析队列中" in inflight_result["message"]
    assert MULTI_CAPTURED == {}

    # 恢复真实过滤（无 inflight）→ 按原组合上下文建 multi 任务
    monkeypatch.setattr(router, "_exclude_inflight_ids", real_exclude)
    async with async_session() as db:
        result = await router.batch_retry_logs({"ids": [log_id]}, db=db)
    assert result["count"] == 1
    assert result["task_id"] == 778
    assert CAPTURED == {}
    combo = MULTI_CAPTURED["combos"][0]
    assert combo["model"] == "combo-model"
    assert combo["prompt"] == saved_prompt
    assert MULTI_CAPTURED["kwargs"]["apply_tags"] is False


# ── 按标签重打（标签高级管理入口）──


async def _link_tag(insp_id: str, tag_name: str, *, source: str = "ai_generated") -> int:
    from app.models.tag import InspirationTag, Tag

    async with async_session() as db:
        tag = (
            await db.execute(__import__("sqlalchemy").select(Tag).where(Tag.name == tag_name))
        ).scalar_one_or_none()
        if tag is None:
            tag = Tag(name=tag_name, category="style", source="seed")
            db.add(tag)
            await db.flush()
        db.add(
            InspirationTag(
                inspiration_id=insp_id, tag_id=tag.id, confidence=0.9, source=source
            )
        )
        await db.commit()
        return tag.id


async def test_retag_only_touches_ai_tagged_material(client):
    """只重跑 AI 打过这个标签的素材：手动打标不受影响（重跑会清 AI 标签）。"""
    t1 = await _insp("rt1")
    t2 = await _insp("rt2")
    tag_id = await _link_tag("rt1", "学院风", source="ai_generated")
    await _link_tag("rt2", "学院风", source="manual")

    async with async_session() as db:
        result = await router.retag_analysis_by_tag(tag_id, exclude_tag_id=None, db=db)

    assert result["count"] == 1
    assert result["task_id"] == 777
    assert t1 != t2


async def test_retag_excludes_tagged_material(client):
    """带排除标签的素材不纳入（「有学院风但没有 JK 制服」这种组合条件）。"""
    await _insp("rt3")
    await _insp("rt4")
    tag_id = await _link_tag("rt3", "学院风")
    await _link_tag("rt4", "学院风")
    exclude_id = await _link_tag("rt4", "JK制服")

    async with async_session() as db:
        result = await router.retag_analysis_by_tag(tag_id, exclude_tag_id=exclude_id, db=db)

    assert result["count"] == 1


async def test_retag_returns_none_when_no_material(client):
    await _insp("rt5")
    # 手动来源的关联不算「AI 打过」，因此没有可重跑的素材
    tag_id = await _link_tag("rt5", "无人标签", source="manual")

    async with async_session() as db:
        result = await router.retag_analysis_by_tag(tag_id, exclude_tag_id=None, db=db)

    assert result["task_id"] is None
    assert result["status"] == "none"
    assert "没有由 AI 打标" in result["message"]


async def test_retag_404_for_unknown_tags(client):
    await _insp("rt6")
    tag_id = await _link_tag("rt6", "已知标签")

    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await router.retag_analysis_by_tag(999999, exclude_tag_id=None, db=db)
        assert exc.value.status_code == 404

        with pytest.raises(HTTPException) as exc:
            await router.retag_analysis_by_tag(tag_id, exclude_tag_id=999999, db=db)
        assert exc.value.status_code == 404


async def test_retag_when_all_inflight(client, monkeypatch):
    await _insp("rt7")
    tag_id = await _link_tag("rt7", "在跑标签")

    async def _exclude(db, ids):
        return [], set(ids)

    monkeypatch.setattr(router, "_exclude_inflight_ids", _exclude)

    async with async_session() as db:
        result = await router.retag_analysis_by_tag(tag_id, exclude_tag_id=None, db=db)

    assert result["task_id"] is None
    assert "均已在分析队列中" in result["message"]


async def test_prompt_options_shape(client):
    created = await router.prompt_lib.create_prompt("命名模板", note="备注", content="正文")
    data = await router.get_prompt_options()
    assert "options" in data
    assert data["options"][0]["id"] == 0
    assert data["options"][0]["label"] == "当前模型提示词"
    template = next(item for item in data["options"] if item["id"] == created["id"])
    assert template["label"] == "命名模板"
    assert template["name"] == "命名模板"
    assert template["source"] == "template"


# ── 任务级对比 / 预览 / 应用 / 回滚路由（组合分析结果推荐与批量应用） ──


async def _seed_review_task() -> tuple[int, str]:
    """种一个 2 组合 × 1 素材的已完成组合任务，返回 (task_id, combo_key)。

    组合 m-a 的日志带 1 个标签快照（可应用）；m-b 的日志无标签（只参与指标对比）。
    """
    from app.services.ai_service.analyze import _prompt_version
    from app.models.inspiration import AIAnalysisTag
    from app.models.tag import Tag

    prompt_a = "组合对比提示词甲"
    prompt_b = "组合对比提示词乙"
    ver_a = _prompt_version(prompt_a)
    ver_b = _prompt_version(prompt_b)
    async with async_session() as db:
        db.add(
            Inspiration(
                id="rv-1",
                source_type="douyin",
                file_path="images/x/rv-1.jpg",
                media_type="image",
                quality_status="approved",
                thumbnail_path="thumb/rv-1.jpg",
                source_author="作者甲",
            )
        )
        task = TaskQueue(
            type="multi_analyze",
            status="success",
            priority=0,
            progress=100,
            total=2,
            done=2,
            result={
                "mode": "multi",
                "inspiration_ids": ["rv-1"],
                "apply_tags": False,
                "combinations": [
                    {
                        "model": "m-a",
                        "prompt": prompt_a,
                        "prompt_label": "版本 #1",
                        "prompt_id": 1,
                    },
                    {
                        "model": "m-b",
                        "prompt": prompt_b,
                        "prompt_label": "版本 #2",
                        "prompt_id": 2,
                    },
                ],
            },
        )
        db.add(task)
        await db.flush()
        tag = Tag(name="黑色连衣裙", category="item_type", source="ai_generated")
        db.add(tag)
        await db.flush()
        for model, version, elapsed in (("m-a", ver_a, 1000), ("m-b", ver_b, 2000)):
            log = AIAnalysisLog(
                inspiration_id="rv-1",
                task_id=task.id,
                model_name=model,
                log_type="analysis",
                prompt_version=version,
                processing_time_ms=elapsed,
                error=None,
                apply_tags=False,
            )
            db.add(log)
            await db.flush()
            if model == "m-a":
                db.add(AIAnalysisTag(log_id=log.id, tag_id=tag.id, confidence=0.9))
        await db.commit()
        return task.id, f"m-a|{ver_a}"


async def test_task_compare_preview_apply_rollback_routes_direct(client):
    """四个路由直调：对比 → 预览 → 应用 → 重复应用 409 → 回滚建任务。"""
    import json

    from app.models.inspiration import AnalysisApplyBatch

    task_id, combo_key = await _seed_review_task()

    # 1) 对比 + 预览
    async with async_session() as db:
        data = await router.compare_task_analyses(task_id, db=db)
        preview = await router.preview_task_apply(task_id, combo_key=combo_key, db=db)

    assert data["comparable"] is True
    assert data["material_count"] == 1
    assert data["combination_count"] == 2
    assert data["recommendation"]["combo_key"] == combo_key  # 同分时 m-a 更快 → 推荐
    assert preview["applicable_count"] == 1
    assert preview["skipped_no_log_count"] == 0
    assert preview["sample"][0]["inspiration_id"] == "rv-1"

    # 2) 应用：建批次 + apply_analysis 任务
    async with async_session() as db:
        applied = await router.apply_task_combination(
            task_id, TaskCompareApplyIn(combo_key=combo_key), db=db
        )
    assert applied["count"] == 1
    assert applied["skipped_count"] == 0
    assert applied["message"] == f"已创建应用任务 #{applied['task_id']}（1 个素材）"

    # 3) 进行中重复提交 → 409 中文
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await router.apply_task_combination(
                task_id, TaskCompareApplyIn(combo_key=combo_key), db=db
            )
    assert exc.value.status_code == 409
    assert "已有应用任务进行中" in str(exc.value.detail)

    # 4) 模拟应用完成 → 回滚建任务
    async with async_session() as db:
        batch = await db.get(AnalysisApplyBatch, applied["batch_id"])
        apply_task = await db.get(TaskQueue, applied["task_id"])
        apply_task.status = "success"
        batch.status = "success"
        batch.applied_count = 1
        batch.snapshot = json.dumps(
            [
                {
                    "inspiration_id": "rv-1",
                    "log_id": 1,
                    "tags": [],
                    "dominant_colors": None,
                }
            ],
            ensure_ascii=False,
        )
        await db.commit()

    async with async_session() as db:
        rolled = await router.rollback_apply_batch(applied["batch_id"], db=db)
    assert rolled["batch_id"] == applied["batch_id"]
    assert rolled["count"] == 1
    assert rolled["message"] == f"已创建回滚任务 #{rolled['task_id']}（1 个素材）"

    async with async_session() as db:
        rb_task = await db.get(TaskQueue, rolled["task_id"])
        batch = await db.get(AnalysisApplyBatch, applied["batch_id"])
    assert rb_task.type == "apply_analysis"
    assert rb_task.result == {"batch_id": applied["batch_id"], "mode": "rollback"}
    assert batch.rollback_task_id == rolled["task_id"]


async def test_task_compare_routes_error_mapping(client):
    """路由异常映射：404/409/400 与中文 detail；非组合任务 400。"""
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await router.compare_task_analyses(999999, db=db)
        assert exc.value.status_code == 404
        assert "组合分析任务" in str(exc.value.detail)

        running_task = TaskQueue(
            type="multi_analyze",
            status="running",
            priority=0,
            progress=0,
            total=2,
            done=0,
            result={"combinations": []},
        )
        batch_task = TaskQueue(
            type="batch_analyze",
            status="success",
            priority=0,
            progress=100,
            total=1,
            done=1,
            result={},
        )
        db.add(running_task)
        db.add(batch_task)
        await db.commit()
        running_id, batch_task_id = running_task.id, batch_task.id

    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await router.compare_task_analyses(running_id, db=db)
        assert exc.value.status_code == 409
        assert "尚未结束" in str(exc.value.detail)

        with pytest.raises(HTTPException) as exc:
            await router.preview_task_apply(running_id, combo_key=None, db=db)
        assert exc.value.status_code == 400
        assert "combo_key" in str(exc.value.detail)

        with pytest.raises(HTTPException) as exc:
            await router.preview_task_apply(running_id, combo_key="m-a|aaaa", db=db)
        assert exc.value.status_code == 409

        with pytest.raises(HTTPException) as exc:
            await router.apply_task_combination(
                running_id, TaskCompareApplyIn(combo_key="m-a|aaaa"), db=db
            )
        assert exc.value.status_code == 409

        with pytest.raises(HTTPException) as exc:
            await router.rollback_apply_batch(999999, db=db)
        assert exc.value.status_code == 404
        assert "不存在" in str(exc.value.detail)

        with pytest.raises(HTTPException) as exc:
            await router.compare_task_analyses(batch_task_id, db=db)
        assert exc.value.status_code == 400
        assert "不是多模型组合分析任务" in str(exc.value.detail)


def test_task_compare_routes_routing_smoke(client):
    """HTTP 路由冒烟：任务路由不被 /compare/{inspiration_id} 抢，旧对比路由仍可用。"""
    # 任务不存在 → 走任务对比接口自己的 404 文案（而非「素材暂无分析记录」）
    r = client.get("/api/ai/compare/task/999999")
    assert r.status_code == 404
    assert "组合分析任务" in r.json()["detail"]

    # 预览缺 combo_key → 400 中文；带 combo_key 但任务不存在 → 404
    r = client.get("/api/ai/compare/task/999999/apply-preview")
    assert r.status_code == 400
    assert "combo_key" in r.json()["detail"]
    r = client.get(
        "/api/ai/compare/task/999999/apply-preview",
        params={"combo_key": "m|a1b2c3d4"},
    )
    assert r.status_code == 404

    # 应用请求体校验（combo_key 为空 → 422 中文）
    r = client.post("/api/ai/compare/task/1/apply", json={"combo_key": ""})
    assert r.status_code == 422
    assert "combo_key" in r.text

    # 回滚不存在的批次 → 404 中文
    r = client.post("/api/ai/compare/apply-batches/999999/rollback")
    assert r.status_code == 404
    assert "不存在" in r.json()["detail"]

    # 旧的单素材对比路由仍然生效（/compare/{inspiration_id} 未被任务路由遮蔽）
    r = client.get("/api/ai/compare/no-such-material")
    assert r.status_code == 404
    assert "暂无分析记录" in r.json()["detail"]


async def test_task_compare_http_success_paths(client):
    """HTTP 成功路径（经 FastAPI response_model 序列化）：对比 → 预览 → 应用 → 回滚。"""
    import json

    from app.models.inspiration import AnalysisApplyBatch

    task_id, combo_key = await _seed_review_task()

    # 对比：response_model 序列化后的字段与数值
    r = client.get(f"/api/ai/compare/task/{task_id}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["comparable"] is True
    assert body["combination_count"] == 2
    assert body["material_count"] == 1
    assert body["recommendation"]["combo_key"] == combo_key
    assert set(body["combinations"][0]["scores"]) == {
        "success", "confidence", "tag_coverage", "consistency", "speed",
    }
    assert body["formula"]["consistency_available"] is True
    assert body["latest_apply"] is None
    assert body["generated_at"].endswith("Z")

    # 预览
    r = client.get(
        f"/api/ai/compare/task/{task_id}/apply-preview",
        params={"combo_key": combo_key},
    )
    assert r.status_code == 200, r.text
    preview = r.json()
    assert preview["applicable_count"] == 1
    assert preview["sample"][0]["inspiration_id"] == "rv-1"

    # 应用
    r = client.post(
        f"/api/ai/compare/task/{task_id}/apply", json={"combo_key": combo_key}
    )
    assert r.status_code == 200, r.text
    applied = r.json()
    assert applied["count"] == 1
    assert applied["skipped_count"] == 0
    assert applied["message"] == f"已创建应用任务 #{applied['task_id']}（1 个素材）"

    # 进行中重复提交 → 409 中文
    r = client.post(
        f"/api/ai/compare/task/{task_id}/apply", json={"combo_key": combo_key}
    )
    assert r.status_code == 409
    assert "已有应用任务进行中" in r.json()["detail"]

    # 模拟应用完成 → 回滚
    async with async_session() as db:
        batch = await db.get(AnalysisApplyBatch, applied["batch_id"])
        apply_task = await db.get(TaskQueue, applied["task_id"])
        apply_task.status = "success"
        batch.status = "success"
        batch.applied_count = 1
        batch.snapshot = json.dumps(
            [
                {
                    "inspiration_id": "rv-1",
                    "log_id": 1,
                    "tags": [],
                    "dominant_colors": None,
                }
            ],
            ensure_ascii=False,
        )
        await db.commit()

    r = client.post(f"/api/ai/compare/apply-batches/{applied['batch_id']}/rollback")
    assert r.status_code == 200, r.text
    rolled = r.json()
    assert rolled["batch_id"] == applied["batch_id"]
    assert rolled["count"] == 1
    assert rolled["message"] == f"已创建回滚任务 #{rolled['task_id']}（1 个素材）"
