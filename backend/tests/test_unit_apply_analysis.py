"""组合分析结果批量应用 / 回滚任务（apply_analysis）与 task_id 链路测试。

覆盖：
- ``create_apply_analysis_task``：payload/优先级/重试/默认 total/批次任务绑定；
- apply：真实应用（覆盖 AI 标签、保留手动标签、更新主色、登记向量回填）、
  快照先落库再应用、跳过校验失败项（日志不存在/失败/素材已删/无效 id）、
  部分失败移除该条快照、全部失败批次置 failed、取消保留已应用快照；
- rollback：恢复 AI 标签与主色、缺失标签跳过、已删除素材跳过、取消/失败不写
  ``rolled_back_at`` 且可重试、重复回滚/无快照/快照损坏永久失败；
- 批次状态流转与任务 result 字段；
- 任务注册、可取消白名单、/api/tasks/types 契约、task_summary 优先键；
- ``AIAnalysisLog.task_id``：直接调用保持 NULL、contextvar 写入、不可用日志带 id。

全部使用真实临时 DB（conftest 的临时库）与假分析日志/标签，不触碰真实库与 Ollama。
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from sqlalchemy import select, update

from app.database import async_session
from app.models.inspiration import (
    AIAnalysisLog,
    AIAnalysisTag,
    AnalysisApplyBatch,
    Inspiration,
)
from app.models.tag import InspirationTag, Tag
from app.models.task import PendingVectorBackfill, TaskQueue
from app.services.ai_analysis_service import (
    restore_previous_ai_state,
    snapshot_previous_ai_state,
)
from app.services.ai_service import analyze as az
from app.services.task_runners import apply_analysis as aa
from app.services.task_runners.common import PermanentTaskError
from app.utils.task_summary import PRIORITY_KEYS, summarize_result


# ── 造数据辅助 ──


async def _insp(
    insp_id: str,
    *,
    dominant_colors: str | None = None,
    deleted: bool = False,
) -> str:
    """创建素材（可指定主色 / 软删除进垃圾桶）。"""
    async with async_session() as db:
        db.add(
            Inspiration(
                id=insp_id,
                source_type="douyin",
                file_path=f"images/x/{insp_id}.jpg",
                thumbnail_path=f"thumbnails/{insp_id}.jpg",
                media_type="image",
                quality_status="approved",
                dominant_colors=dominant_colors,
                deleted_at=datetime(2026, 12, 15, 12, 0, 0) if deleted else None,
                trash_reason="其他" if deleted else None,
                trash_source="manual" if deleted else None,
            )
        )
        await db.commit()
    return insp_id


async def _new_tag(name: str, *, category: str = "style", source: str = "ai_generated") -> int:
    """创建标签，返回 tag_id。"""
    async with async_session() as db:
        tag = Tag(name=name, category=category, source=source)
        db.add(tag)
        await db.commit()
        return tag.id


async def _link(
    insp_id: str,
    tag_id: int,
    *,
    confidence: float = 0.8,
    source: str = "ai_generated",
) -> None:
    """给素材关联标签。"""
    async with async_session() as db:
        db.add(
            InspirationTag(
                inspiration_id=insp_id,
                tag_id=tag_id,
                confidence=confidence,
                source=source,
            )
        )
        await db.commit()


async def _log(
    insp_id: str,
    *,
    error: str | None = None,
    model: str = "m1",
    log_type: str = "analysis",
    raw: str | None = None,
    prompt: str = "p1",
    tags: list[tuple[int, float]] | None = None,
    task_id: int | None = None,
) -> int:
    """创建一条分析日志（可带结构化标签快照），返回 log_id。"""
    async with async_session() as db:
        log = AIAnalysisLog(
            inspiration_id=insp_id,
            model_name=model,
            log_type=log_type,
            prompt_version="abcd1234",
            processing_time_ms=100,
            error=error,
            raw_response=raw,
            apply_tags=False,
            task_id=task_id,
        )
        db.add(log)
        await db.flush()
        for tag_id, confidence in tags or []:
            db.add(AIAnalysisTag(log_id=log.id, tag_id=tag_id, confidence=confidence))
        await db.commit()
        return log.id


async def _batch(source_task_id: int = 1, **overrides: object) -> int:
    """创建应用批次，返回 batch_id。"""
    data: dict[str, object] = {
        "source_task_id": source_task_id,
        "combo_key": "qwen3-vl:8b|abcd1234",
        "model_name": "qwen3-vl:8b",
        "prompt_label": "当前默认提示词",
        "status": "pending",
        "applied_count": 0,
        "failed_count": 0,
        "skipped_count": 0,
    }
    data.update(overrides)
    async with async_session() as db:
        batch = AnalysisApplyBatch(**data)
        db.add(batch)
        await db.commit()
        return batch.id


async def _make_task(
    batch_id: int,
    log_ids: list[int | str] | None = None,
    *,
    mode: str = "apply",
    total: int | None = None,
    running: bool = True,
) -> int:
    """创建 apply_analysis 任务并（默认）置为运行中，返回 task_id。"""
    async with async_session() as db:
        task = await aa.create_apply_analysis_task(
            db, batch_id, log_ids or [], mode=mode, total=total
        )
        if running:
            task.status = "running"
            await db.commit()
        return task.id


async def _execute(task_id: int) -> None:
    """按 worker 的口径（传入执行会话里的任务对象）执行任务。"""
    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        await aa.execute_apply_analysis(db, task)


async def _task_row(task_id: int) -> TaskQueue:
    async with async_session() as db:
        return await db.get(TaskQueue, task_id)


async def _batch_row(batch_id: int) -> AnalysisApplyBatch:
    async with async_session() as db:
        return await db.get(AnalysisApplyBatch, batch_id)


async def _links(insp_id: str) -> dict[int, tuple[str, float]]:
    """素材当前标签关联：{tag_id: (source, confidence)}。"""
    async with async_session() as db:
        rows = (
            await db.execute(
                select(
                    InspirationTag.tag_id,
                    InspirationTag.source,
                    InspirationTag.confidence,
                ).where(InspirationTag.inspiration_id == insp_id)
            )
        ).all()
    return {row[0]: (row[1], row[2]) for row in rows}


async def _colors(insp_id: str) -> str | None:
    async with async_session() as db:
        return (
            await db.execute(
                select(Inspiration.dominant_colors).where(Inspiration.id == insp_id)
            )
        ).scalar_one_or_none()


async def _pending_backfill_ids() -> set[str]:
    async with async_session() as db:
        rows = (
            await db.execute(select(PendingVectorBackfill.inspiration_id))
        ).scalars().all()
    return set(rows)


# ── 任务创建 ──


async def test_create_apply_task_payload_priority_and_batch_binding():
    """apply 任务：payload 含 log_ids、priority=0、max_retries=0、写 apply_task_id。"""
    batch_id = await _batch(source_task_id=12)
    async with async_session() as db:
        task = await aa.create_apply_analysis_task(
            db, batch_id, [3, "4", 3], mode="apply"
        )
        task_id = task.id
        batch = await db.get(AnalysisApplyBatch, batch_id)
        assert batch.apply_task_id == task_id
        assert batch.rollback_task_id is None

    row = await _task_row(task_id)
    assert row.type == "apply_analysis"
    assert row.status == "pending"
    assert row.priority == 0
    assert row.max_retries == 0
    assert row.total == 2
    assert row.result == {"batch_id": batch_id, "mode": "apply", "log_ids": [3, 4]}


async def test_create_rollback_task_total_from_snapshot():
    """回滚任务：payload 不放 log_ids；total 缺省取快照条目数；写 rollback_task_id。"""
    snapshot = json.dumps(
        [
            {"inspiration_id": "s1", "log_id": 1, "tags": [], "dominant_colors": None},
            {"inspiration_id": "s2", "log_id": 2, "tags": [], "dominant_colors": None},
        ]
    )
    batch_id = await _batch(status="success", applied_count=2, snapshot=snapshot)
    async with async_session() as db:
        task = await aa.create_apply_analysis_task(db, batch_id, [], mode="rollback")
        task_id = task.id
        batch = await db.get(AnalysisApplyBatch, batch_id)
        assert batch.rollback_task_id == task_id
        assert batch.apply_task_id is None

    row = await _task_row(task_id)
    assert row.type == "apply_analysis"
    assert row.total == 2
    assert row.max_retries == 0
    assert row.result == {"batch_id": batch_id, "mode": "rollback"}


async def test_create_task_rejects_missing_batch_and_bad_mode():
    async with async_session() as db:
        with pytest.raises(ValueError, match="不存在"):
            await aa.create_apply_analysis_task(db, 987654, [1])
    batch_id = await _batch()
    async with async_session() as db:
        with pytest.raises(ValueError, match="不支持"):
            await aa.create_apply_analysis_task(db, batch_id, [1], mode="pause")


# ── 应用（真实链路） ──


async def test_apply_replaces_ai_tags_keeps_manual_and_rollback_restores(monkeypatch):
    """apply 真实链路：快照 → 覆盖 AI 标签/保留手动/更新主色/登记向量；rollback 恢复。

    同时验证快照在应用前落库（独立会话在 apply 内即可读到条目）、缺失标签跳过。
    """
    await _insp("a1", dominant_colors='["#AAAAAA"]')
    old_keep = await _new_tag("旧AI标签1")
    old_gone = await _new_tag("旧AI标签2")
    manual_tag = await _new_tag("手动标签", category="attribute", source="manual")
    new_a = await _new_tag("新标签A")
    new_b = await _new_tag("新标签B")
    await _link("a1", old_keep, confidence=0.9)
    await _link("a1", old_gone, confidence=0.75)
    await _link("a1", manual_tag, confidence=1.0, source="manual")

    raw = json.dumps({"dominant_colors": ["#112233"]}, ensure_ascii=False)
    log_id = await _log("a1", raw=raw, tags=[(new_a, 0.9), (new_b, 0.8)])
    batch_id = await _batch(source_task_id=12)
    task_id = await _make_task(batch_id, [log_id])

    # 快照落库时机：apply 被调用时批次快照里已经能读到本条应用前状态
    real_apply = aa.apply_analysis_to_material
    seen: dict[str, object] = {}

    async def _apply_spy(db, target_log_id):
        async with async_session() as other:
            row = await other.get(AnalysisApplyBatch, batch_id)
            seen["snapshot"] = json.loads(row.snapshot or "[]")
        return await real_apply(db, target_log_id)

    monkeypatch.setattr(aa, "apply_analysis_to_material", _apply_spy)
    await _execute(task_id)

    assert len(seen["snapshot"]) == 1  # type: ignore[arg-type]
    entry = seen["snapshot"][0]  # type: ignore[index]
    assert entry["inspiration_id"] == "a1"
    assert entry["log_id"] == log_id
    assert entry["log_apply_tags"] is False  # 应用前原日志 apply_tags，供回滚恢复
    assert entry["dominant_colors"] == '["#AAAAAA"]'
    assert {t["tag_id"] for t in entry["tags"]} == {old_keep, old_gone}

    task = await _task_row(task_id)
    assert task.status == "running"  # 终态由 worker 在 handler 返回后写 success
    assert task.done == 1
    assert task.progress == 100
    assert task.result == {
        "mode": "apply",
        "batch_id": batch_id,
        "source_task_id": 12,
        "combo_key": "qwen3-vl:8b|abcd1234",
        "model_name": "qwen3-vl:8b",
        "prompt_label": "当前默认提示词",
        "total_requested": 1,
        "applied_count": 1,
        "failed_count": 0,
        "skipped_count": 0,
        "failed": [],
        "failed_truncated": False,
    }
    assert "snapshot" not in task.result
    assert "log_ids" not in task.result

    batch = await _batch_row(batch_id)
    assert batch.status == "success"
    assert batch.applied_count == 1
    assert batch.failed_count == 0
    assert batch.skipped_count == 0
    assert batch.finished_at is not None
    apply_finished_at = batch.finished_at
    assert batch.apply_task_id == task_id
    assert json.loads(batch.snapshot or "[]") == seen["snapshot"]

    # 素材：AI 标签被替换为 {新标签A, 新标签B}，手动标签保留，主色更新
    links = await _links("a1")
    assert set(links) == {new_a, new_b, manual_tag}
    assert links[new_a][0] == "ai_generated"
    assert links[new_b][0] == "ai_generated"
    assert links[manual_tag] == ("manual", 1.0)
    assert await _colors("a1") == '["#112233"]'
    assert "a1" in await _pending_backfill_ids()
    async with async_session() as db:
        applied_log = await db.get(AIAnalysisLog, log_id)
        assert applied_log.apply_tags is True

    # 回滚前删掉一个旧标签：回滚应恢复仍存在的旧标签、跳过缺失标签
    async with async_session() as db:
        await db.execute(
            InspirationTag.__table__.delete().where(
                InspirationTag.inspiration_id == "a1",
                InspirationTag.tag_id == old_gone,
            )
        )
        await db.execute(Tag.__table__.delete().where(Tag.id == old_gone))
        await db.commit()

    rb_id = await _make_task(batch_id, mode="rollback")
    await _execute(rb_id)

    rb_task = await _task_row(rb_id)
    assert rb_task.result == {
        "mode": "rollback",
        "batch_id": batch_id,
        "source_apply_task_id": task_id,
        "total_requested": 1,
        "restored_count": 1,
        "failed_count": 0,
        "skipped_count": 0,
        "failed": [],
        "failed_truncated": False,
    }
    assert rb_task.done == 1
    assert rb_task.progress == 100

    # 回滚后：旧标签恢复（保留 confidence）、缺失标签跳过、新 AI 标签清除、手动标签保留、主色恢复
    links = await _links("a1")
    assert set(links) == {old_keep, manual_tag}
    assert links[old_keep] == ("ai_generated", 0.9)
    assert links[manual_tag] == ("manual", 1.0)
    assert await _colors("a1") == '["#AAAAAA"]'
    async with async_session() as db:
        restored_log = await db.get(AIAnalysisLog, log_id)
        assert restored_log.apply_tags is False

    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    # finished_at 是「应用任务结束时间」：回滚只写 rolled_back_at，不覆盖应用完成时间
    assert batch.finished_at == apply_finished_at
    assert batch.rollback_task_id == rb_id
    # 回滚不覆盖应用计数
    assert batch.applied_count == 1
    assert batch.error is None

    # 重复回滚：永久失败，不改已回滚批次
    rolled_back_at = batch.rolled_back_at
    dup_id = await _make_task(batch_id, mode="rollback")
    with pytest.raises(PermanentTaskError, match="已回滚"):
        await _execute(dup_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at == rolled_back_at
    dup_task = await _task_row(dup_id)
    assert dup_task.result["restored_count"] == 0
    assert dup_task.result["total_requested"] == 1


# ── 应用：失败/跳过/取消 ──


async def test_apply_partial_failure_removes_failed_snapshot_and_continues(monkeypatch):
    """单条 apply 抛错：计入 failed、移除该条快照、继续下一条；任务成功、可回滚成功项。"""
    await _insp("p1", dominant_colors='["#101010"]')
    await _insp("p2", dominant_colors='["#202020"]')
    old1 = await _new_tag("P旧1")
    old2 = await _new_tag("P旧2")
    new1 = await _new_tag("P新1")
    new2 = await _new_tag("P新2")
    await _link("p1", old1, confidence=0.8)
    await _link("p2", old2, confidence=0.8)
    raw = json.dumps({"dominant_colors": ["#303030"]})
    l1 = await _log("p1", raw=raw, tags=[(new1, 0.9)])
    l2 = await _log("p2", raw=raw, tags=[(new2, 0.9)])
    batch_id = await _batch(source_task_id=5)
    task_id = await _make_task(batch_id, [l1, l2])

    real_apply = aa.apply_analysis_to_material

    async def _flaky_apply(db, log_id):
        if log_id == l2:
            raise RuntimeError("模拟应用失败：数据库写入异常")
        return await real_apply(db, log_id)

    monkeypatch.setattr(aa, "apply_analysis_to_material", _flaky_apply)
    await _execute(task_id)

    task = await _task_row(task_id)
    assert task.result["applied_count"] == 1
    assert task.result["failed_count"] == 1
    assert task.result["skipped_count"] == 0
    assert task.result["total_requested"] == 2
    assert task.result["failed"] == [
        {"log_id": l2, "inspiration_id": "p2", "error": "模拟应用失败：数据库写入异常"}
    ]
    assert task.done == 2
    assert task.progress == 100

    batch = await _batch_row(batch_id)
    assert batch.status == "success"
    assert batch.applied_count == 1
    assert batch.failed_count == 1
    assert batch.finished_at is not None
    snapshot = json.loads(batch.snapshot or "[]")
    assert [e["inspiration_id"] for e in snapshot] == ["p1"]
    assert snapshot[0]["dominant_colors"] == '["#101010"]'

    # p1 已应用新标签；p2 未应用、保持原 AI 标签
    assert set((await _links("p1")).keys()) == {new1}
    assert set((await _links("p2")).keys()) == {old2}
    assert await _colors("p2") == '["#202020"]'

    # 回滚只恢复快照内的 p1，不碰 p2
    rb_id = await _make_task(batch_id, mode="rollback")
    await _execute(rb_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    assert set((await _links("p1")).keys()) == {old1}
    assert await _colors("p1") == '["#101010"]'
    assert set((await _links("p2")).keys()) == {old2}
    assert await _colors("p2") == '["#202020"]'
    rb_task = await _task_row(rb_id)
    assert rb_task.result["restored_count"] == 1
    assert rb_task.result["failed_count"] == 0


async def test_apply_skips_invalid_logs_and_accumulates_preset_skipped():
    """校验失败项计入 skipped：日志不存在/失败日志/素材已删/无效 id；保留批次预置初值。"""
    await _insp("s1")
    await _insp("s2", deleted=True)
    new_tag = await _new_tag("S新标签")
    raw = json.dumps({"dominant_colors": ["#445566"]})
    good_log = await _log("s1", raw=raw, tags=[(new_tag, 0.9)])
    failed_log = await _log("s1", error="模型调用失败")
    deleted_log = await _log("s2", raw=raw, tags=[(new_tag, 0.9)])

    # 批次预置 skipped_count=6（源任务中未纳入本次应用的无日志/失败素材）
    batch_id = await _batch(
        source_task_id=8, applied_count=0, failed_count=0, skipped_count=6
    )
    task_id = await _make_task(
        batch_id, [good_log, failed_log, deleted_log, 999999, "not-a-log"]
    )
    await _execute(task_id)

    task = await _task_row(task_id)
    assert task.result["total_requested"] == 5
    assert task.result["applied_count"] == 1
    assert task.result["failed_count"] == 0
    # 初值 6 + 运行期 4 个跳过（失败日志/已删素材/不存在 id/无效 id）
    assert task.result["skipped_count"] == 10
    assert task.result["failed"] == []
    assert task.done == 5
    assert task.progress == 100

    batch = await _batch_row(batch_id)
    assert batch.status == "success"
    assert batch.applied_count == 1
    assert batch.skipped_count == 10
    assert batch.failed_count == 0
    snapshot = json.loads(batch.snapshot or "[]")
    assert [e["inspiration_id"] for e in snapshot] == ["s1"]
    assert [e["log_id"] for e in snapshot] == [good_log]


async def test_apply_all_failed_marks_batch_failed_and_raises(monkeypatch):
    """全部日志校验失败/应用失败：task 永久失败、batch=failed、快照不残留。"""
    await _insp("f1")
    old_tag = await _new_tag("F旧")
    await _link("f1", old_tag, confidence=0.8)
    good_log = await _log("f1", raw=json.dumps({"dominant_colors": ["#000000"]}), tags=[])
    batch_id = await _batch(source_task_id=9, skipped_count=2)
    task_id = await _make_task(batch_id, [good_log])

    async def _boom(db, log_id):
        raise RuntimeError("标签写入失败")

    monkeypatch.setattr(aa, "apply_analysis_to_material", _boom)
    with pytest.raises(PermanentTaskError, match="应用分析结果失败"):
        await _execute(task_id)

    task = await _task_row(task_id)
    assert task.result["applied_count"] == 0
    assert task.result["failed_count"] == 1
    assert task.result["skipped_count"] == 2  # 预置初值保留
    assert task.result["failed"][0]["log_id"] == good_log
    assert "标签写入失败" in task.result["failed"][0]["error"]

    batch = await _batch_row(batch_id)
    assert batch.status == "failed"
    assert batch.finished_at is not None
    assert batch.error and "应用分析结果失败" in batch.error
    assert batch.applied_count == 0
    assert batch.failed_count == 1
    assert batch.skipped_count == 2
    assert json.loads(batch.snapshot or "[]") == []
    # 应用失败时素材保持原标签
    assert set((await _links("f1")).keys()) == {old_tag}


async def test_apply_all_skipped_marks_batch_failed_and_raises():
    """日志全部不存在（全跳过，0 失败）：不静默成功，批次置 failed。"""
    batch_id = await _batch(source_task_id=10)
    task_id = await _make_task(batch_id, [111111, 222222])
    with pytest.raises(PermanentTaskError, match="没有可应用的素材"):
        await _execute(task_id)

    batch = await _batch_row(batch_id)
    assert batch.status == "failed"
    assert batch.finished_at is not None
    assert "没有可应用的素材" in (batch.error or "")
    task = await _task_row(task_id)
    assert task.result["applied_count"] == 0
    assert task.result["skipped_count"] == 2
    assert task.result["failed_count"] == 0
    assert json.loads(batch.snapshot or "[]") == []


async def test_apply_empty_log_ids_marks_batch_failed():
    batch_id = await _batch(source_task_id=11)
    task_id = await _make_task(batch_id, [])
    with pytest.raises(PermanentTaskError, match="log_ids 为空"):
        await _execute(task_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "failed"
    assert batch.finished_at is not None


async def test_apply_cancel_midway_keeps_applied_snapshot_and_allows_rollback(monkeypatch):
    """取消：停止后续条目，已应用条目留在快照中；batch=cancelled 且可回滚。"""
    await _insp("c1", dominant_colors='["#111111"]')
    await _insp("c2", dominant_colors='["#222222"]')
    old1 = await _new_tag("C旧1")
    old2 = await _new_tag("C旧2")
    new1 = await _new_tag("C新1")
    new2 = await _new_tag("C新2")
    await _link("c1", old1, confidence=0.7)
    await _link("c2", old2, confidence=0.7)
    raw = json.dumps({"dominant_colors": ["#999999"]})
    l1 = await _log("c1", raw=raw, tags=[(new1, 0.9)])
    l2 = await _log("c2", raw=raw, tags=[(new2, 0.9)])
    batch_id = await _batch(source_task_id=13)
    task_id = await _make_task(batch_id, [l1, l2])

    real_apply = aa.apply_analysis_to_material
    calls: list[int] = []

    async def _apply_then_cancel(db, log_id):
        result = await real_apply(db, log_id)
        calls.append(log_id)
        if len(calls) == 1:
            # 模拟用户取消：外部把任务置 cancelled
            async with async_session() as other:
                await other.execute(
                    update(TaskQueue)
                    .where(TaskQueue.id == task_id)
                    .values(status="cancelled", error="用户手动取消")
                )
                await other.commit()
        return result

    monkeypatch.setattr(aa, "apply_analysis_to_material", _apply_then_cancel)
    await _execute(task_id)

    assert calls == [l1]  # 第二条未执行
    task = await _task_row(task_id)
    assert task.status == "cancelled"
    assert task.error == "用户手动取消"
    assert task.done == 1
    assert task.result["applied_count"] == 1
    assert task.result["total_requested"] == 2
    assert task.result["failed_count"] == 0

    batch = await _batch_row(batch_id)
    assert batch.status == "cancelled"
    assert batch.finished_at is not None
    cancel_finished_at = batch.finished_at
    assert batch.error == "用户手动取消"
    assert batch.applied_count == 1
    snapshot = json.loads(batch.snapshot or "[]")
    assert [e["inspiration_id"] for e in snapshot] == ["c1"]
    assert snapshot[0]["dominant_colors"] == '["#111111"]'

    # c1 已应用，c2 未应用
    assert set((await _links("c1")).keys()) == {new1}
    assert set((await _links("c2")).keys()) == {old2}
    assert await _colors("c2") == '["#222222"]'

    # 取消后仍可回滚已应用条目
    rb_id = await _make_task(batch_id, mode="rollback")
    await _execute(rb_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    # 回滚成功不覆盖取消时写入的应用结束时间
    assert batch.finished_at == cancel_finished_at
    assert set((await _links("c1")).keys()) == {old1}
    assert await _colors("c1") == '["#111111"]'
    # c2 未应用也未进入快照，回滚不触碰
    assert set((await _links("c2")).keys()) == {old2}


async def test_apply_pre_cancelled_task_marks_batch_cancelled():
    """任务在开始前已被取消：立即收尾，批次 cancelled、不应用任何条目。"""
    await _insp("pc1")
    tag = await _new_tag("PC新")
    log_id = await _log("pc1", raw=json.dumps({"dominant_colors": ["#777777"]}), tags=[(tag, 0.9)])
    batch_id = await _batch(source_task_id=14)
    task_id = await _make_task(batch_id, [log_id])
    async with async_session() as db:
        await db.execute(
            update(TaskQueue)
            .where(TaskQueue.id == task_id)
            .values(status="cancelled", error="用户手动取消")
        )
        await db.commit()

    await _execute(task_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "cancelled"
    assert batch.finished_at is not None
    assert batch.applied_count == 0
    assert batch.snapshot in (None, "")
    task = await _task_row(task_id)
    assert task.status == "cancelled"
    assert task.done == 0
    assert task.progress == 0
    assert task.result["applied_count"] == 0
    assert task.result["total_requested"] == 1
    assert await _links("pc1") == {}


# ── 回滚：取消/失败/缺快照 ──


async def test_rollback_cancel_keeps_rolled_back_at_null_and_allows_retry(monkeypatch):
    """回滚取消：不写 rolled_back_at、不改批次状态；可重新发起回滚成功。"""
    await _insp("rc1", dominant_colors='["#ABCDEF"]')
    old_tag = await _new_tag("RC旧")
    new_tag = await _new_tag("RC新")
    await _link("rc1", old_tag, confidence=0.8)
    raw = json.dumps({"dominant_colors": ["#123456"]})
    log_id = await _log("rc1", raw=raw, tags=[(new_tag, 0.9)])
    batch_id = await _batch(source_task_id=15)
    apply_task_id = await _make_task(batch_id, [log_id])
    await _execute(apply_task_id)
    applied_batch = await _batch_row(batch_id)
    assert applied_batch.status == "success"
    apply_finished_at = applied_batch.finished_at
    assert apply_finished_at is not None

    rb_id = await _make_task(batch_id, mode="rollback")
    real_restore = aa.restore_previous_ai_state
    calls: list[str] = []

    async def _restore_then_cancel(db, inspiration_id, previous):
        result = await real_restore(db, inspiration_id, previous)
        calls.append(inspiration_id)
        if len(calls) == 1:
            async with async_session() as other:
                await other.execute(
                    update(TaskQueue)
                    .where(TaskQueue.id == rb_id)
                    .values(status="cancelled", error="用户手动取消")
                )
                await other.commit()
        return result

    monkeypatch.setattr(aa, "restore_previous_ai_state", _restore_then_cancel)
    await _execute(rb_id)

    batch = await _batch_row(batch_id)
    assert batch.rolled_back_at is None  # 取消不写回滚时间
    assert batch.status == "success"  # 不改应用批次状态
    assert batch.error == "用户手动取消"
    assert batch.finished_at == apply_finished_at  # 回滚取消不覆盖应用结束时间
    assert batch.rollback_task_id is None  # 取消的回滚任务不再绑定批次
    rb_task = await _task_row(rb_id)
    assert rb_task.status == "cancelled"
    assert rb_task.result["restored_count"] == 1
    assert rb_task.result["failed_count"] == 0
    assert rb_task.result["source_apply_task_id"] == apply_task_id

    # 重新发起回滚（新任务）→ 成功；restore 幂等，重复恢复无副作用
    rb2_id = await _make_task(batch_id, mode="rollback")
    await _execute(rb2_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    assert batch.finished_at == apply_finished_at
    assert batch.error is None
    assert batch.rollback_task_id == rb2_id
    assert set((await _links("rc1")).keys()) == {old_tag}
    assert await _colors("rc1") == '["#ABCDEF"]'


async def test_rollback_failure_keeps_batch_rollbackable(monkeypatch):
    """回滚单条失败：不写 rolled_back_at/不改状态，记录失败明细，可重试。"""
    await _insp("rf1", dominant_colors='["#000000"]')
    old_tag = await _new_tag("RF旧")
    new_tag = await _new_tag("RF新")
    await _link("rf1", old_tag, confidence=0.8)
    raw = json.dumps({"dominant_colors": ["#FFFFFF"]})
    log_id = await _log("rf1", raw=raw, tags=[(new_tag, 0.9)])
    batch_id = await _batch(source_task_id=16)
    apply_task_id = await _make_task(batch_id, [log_id])
    await _execute(apply_task_id)
    apply_finished_at = (await _batch_row(batch_id)).finished_at
    assert apply_finished_at is not None

    real_restore = aa.restore_previous_ai_state

    async def _restore_fail(db, inspiration_id, previous):
        raise RuntimeError("模拟恢复失败：数据库写锁超时")

    monkeypatch.setattr(aa, "restore_previous_ai_state", _restore_fail)
    rb_id = await _make_task(batch_id, mode="rollback")
    with pytest.raises(PermanentTaskError, match="回滚分析结果失败"):
        await _execute(rb_id)

    batch = await _batch_row(batch_id)
    assert batch.status == "success"  # 应用批次状态不被回滚失败污染
    assert batch.rolled_back_at is None
    assert batch.finished_at == apply_finished_at  # 回滚失败不覆盖应用结束时间
    assert batch.error and "回滚分析结果失败" in batch.error
    rb_task = await _task_row(rb_id)
    assert rb_task.result["restored_count"] == 0
    assert rb_task.result["failed_count"] == 1
    assert rb_task.result["failed"][0]["inspiration_id"] == "rf1"
    assert "模拟恢复失败" in rb_task.result["failed"][0]["error"]
    assert rb_task.result["failed_truncated"] is False

    # 恢复正常后可重试成功
    monkeypatch.setattr(aa, "restore_previous_ai_state", real_restore)
    rb2_id = await _make_task(batch_id, mode="rollback")
    await _execute(rb2_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    assert batch.finished_at == apply_finished_at
    assert batch.error is None
    assert set((await _links("rf1")).keys()) == {old_tag}


async def test_rollback_skips_deleted_material():
    """回滚时素材已删除/进垃圾桶：跳过并计入 skipped，其余素材正常恢复。"""
    await _insp("rd1", dominant_colors='["#111111"]')
    await _insp("rd2", dominant_colors='["#222222"]')
    old1 = await _new_tag("RD旧1")
    old2 = await _new_tag("RD旧2")
    new1 = await _new_tag("RD新1")
    new2 = await _new_tag("RD新2")
    await _link("rd1", old1, confidence=0.8)
    await _link("rd2", old2, confidence=0.8)
    raw = json.dumps({"dominant_colors": ["#333333"]})
    l1 = await _log("rd1", raw=raw, tags=[(new1, 0.9)])
    l2 = await _log("rd2", raw=raw, tags=[(new2, 0.9)])
    batch_id = await _batch(source_task_id=17)
    apply_task_id = await _make_task(batch_id, [l1, l2])
    await _execute(apply_task_id)
    assert len(json.loads((await _batch_row(batch_id)).snapshot or "[]")) == 2
    apply_finished_at = (await _batch_row(batch_id)).finished_at
    assert apply_finished_at is not None

    # 应用后 rd2 被移入垃圾桶
    async with async_session() as db:
        await db.execute(
            update(Inspiration)
            .where(Inspiration.id == "rd2")
            .values(
                deleted_at=datetime(2026, 12, 15, 13, 0, 0),
                trash_reason="其他",
                trash_source="manual",
            )
        )
        await db.commit()

    rb_id = await _make_task(batch_id, mode="rollback")
    await _execute(rb_id)
    rb_task = await _task_row(rb_id)
    assert rb_task.result["restored_count"] == 1
    assert rb_task.result["skipped_count"] == 1
    assert rb_task.result["failed_count"] == 0
    assert rb_task.result["failed"] == []

    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    assert batch.finished_at == apply_finished_at
    assert set((await _links("rd1")).keys()) == {old1}
    assert await _colors("rd1") == '["#111111"]'
    # 已删除素材不做恢复（保持被删状态及其数据不变）
    assert set((await _links("rd2")).keys()) == {new2}


@pytest.mark.parametrize(
    ("snapshot", "expected"),
    [
        (None, "缺少可回滚的快照"),
        ("", "缺少可回滚的快照"),
        ("[]", "缺少可回滚的快照"),
        ("{not-json", "快照数据损坏"),
        ('{"a": 1}', "快照格式无效"),
        ('[{"inspiration_id": "x"}, "bad"]', "包含无效条目"),
    ],
)
async def test_rollback_without_valid_snapshot_fails_permanently(snapshot, expected):
    """无快照/快照损坏：永久失败（不重试），不写 rolled_back_at、不改批次状态。"""
    batch_id = await _batch(
        source_task_id=18, status="success", applied_count=1, snapshot=snapshot
    )
    task_id = await _make_task(batch_id, mode="rollback", total=1)
    with pytest.raises(PermanentTaskError, match=expected):
        await _execute(task_id)

    batch = await _batch_row(batch_id)
    assert batch.status == "success"  # 应用批次状态保持不变
    assert batch.rolled_back_at is None
    assert batch.finished_at is None
    assert expected in (batch.error or "")
    task = await _task_row(task_id)
    assert task.result["mode"] == "rollback"
    assert task.result["restored_count"] == 0
    assert task.result["failed_count"] == 0


async def test_execute_missing_batch_raises_permanently():
    """批次不存在：apply/rollback 均抛 PermanentTaskError，task.result 仍按规格字段。"""
    async with async_session() as db:
        apply_task = TaskQueue(
            type="apply_analysis",
            status="running",
            result={"batch_id": 987654, "mode": "apply", "log_ids": [1]},
        )
        rb_task = TaskQueue(
            type="apply_analysis",
            status="running",
            result={"batch_id": 987654, "mode": "rollback"},
        )
        db.add_all([apply_task, rb_task])
        await db.commit()
        apply_id, rb_id = apply_task.id, rb_task.id

    with pytest.raises(PermanentTaskError, match="不存在"):
        await _execute(apply_id)
    with pytest.raises(PermanentTaskError, match="不存在"):
        await _execute(rb_id)

    apply_row = await _task_row(apply_id)
    assert apply_row.result["mode"] == "apply"
    assert apply_row.result["batch_id"] == 987654
    assert apply_row.result["applied_count"] == 0
    assert apply_row.result["failed"] == []
    rb_row = await _task_row(rb_id)
    assert rb_row.result["mode"] == "rollback"
    assert rb_row.result["restored_count"] == 0
    assert rb_row.result["failed"] == []


# ── worker 集成（任务终态由 worker 统一写） ──


async def test_apply_runs_through_worker_marks_task_success(client):
    """经 worker._run_task 执行：任务终态 success、批次 success、快照与计数一致。"""
    from app import worker

    await _insp("w1", dominant_colors='["#111111"]')
    old_tag = await _new_tag("W旧")
    new_tag = await _new_tag("W新")
    await _link("w1", old_tag, confidence=0.8)
    log_id = await _log(
        "w1", raw=json.dumps({"dominant_colors": ["#222222"]}), tags=[(new_tag, 0.9)]
    )
    batch_id = await _batch(source_task_id=20)
    task_id = await _make_task(batch_id, [log_id])

    await worker._run_task(task_id)

    task = await _task_row(task_id)
    assert task.status == "success"
    assert task.progress == 100
    assert task.error is None
    assert task.result["applied_count"] == 1
    batch = await _batch_row(batch_id)
    assert batch.status == "success"
    assert batch.applied_count == 1
    assert batch.finished_at is not None
    assert set((await _links("w1")).keys()) == {new_tag}
    assert await _colors("w1") == '["#222222"]'


async def test_rollback_failure_through_worker_marks_task_failed_and_retryable(
    client, monkeypatch
):
    """回滚经 worker：失败时任务 failed/error 可读、批次仍可回滚；重试成功置 rolled_back。"""
    from app import worker

    await _insp("w2", dominant_colors='["#333333"]')
    old_tag = await _new_tag("W2旧")
    new_tag = await _new_tag("W2新")
    await _link("w2", old_tag, confidence=0.8)
    log_id = await _log(
        "w2", raw=json.dumps({"dominant_colors": ["#444444"]}), tags=[(new_tag, 0.9)]
    )
    batch_id = await _batch(source_task_id=21)
    apply_task_id = await _make_task(batch_id, [log_id])
    await worker._run_task(apply_task_id)
    assert (await _task_row(apply_task_id)).status == "success"

    real_restore = aa.restore_previous_ai_state

    async def _restore_fail(db, inspiration_id, previous):
        raise RuntimeError("模拟恢复失败")

    monkeypatch.setattr(aa, "restore_previous_ai_state", _restore_fail)
    rb_id = await _make_task(batch_id, mode="rollback")
    await worker._run_task(rb_id)

    rb_task = await _task_row(rb_id)
    assert rb_task.status == "failed"
    assert rb_task.error and "回滚分析结果失败" in rb_task.error
    assert rb_task.result["failed_count"] == 1
    batch = await _batch_row(batch_id)
    assert batch.status == "success"
    assert batch.rolled_back_at is None
    assert batch.error and "回滚分析结果失败" in batch.error

    # 重新发起回滚并经 worker 执行成功
    monkeypatch.setattr(aa, "restore_previous_ai_state", real_restore)
    rb2_id = await _make_task(batch_id, mode="rollback")
    await worker._run_task(rb2_id)
    assert (await _task_row(rb2_id)).status == "success"
    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    assert set((await _links("w2")).keys()) == {old_tag}
    assert await _colors("w2") == '["#333333"]'


# ── 快照/恢复函数单测 ──


async def test_snapshot_previous_ai_state_missing_deleted_and_normal():
    """快照只含 AI 标签（不含手动）与主色；不存在/垃圾桶素材返回 None。"""
    await _insp("sp1", dominant_colors='["#AABBCC"]')
    await _insp("sp2", deleted=True)
    ai_tag = await _new_tag("SP AI")
    manual_tag = await _new_tag("SP 手动", category="attribute", source="manual")
    await _link("sp1", ai_tag, confidence=0.66)
    await _link("sp1", manual_tag, confidence=1.0, source="manual")

    async with async_session() as db:
        assert await snapshot_previous_ai_state(db, "not-exist") is None
        assert await snapshot_previous_ai_state(db, "sp2") is None
        state = await snapshot_previous_ai_state(db, "sp1")
    assert state == {
        "tags": [{"tag_id": ai_tag, "confidence": 0.66}],
        "dominant_colors": '["#AABBCC"]',
    }


async def test_restore_previous_ai_state_manual_preserved_and_missing_tag_counted():
    """恢复：清当前 AI 标签、按快照重新关联（保留 confidence）、缺失标签计入返回值。"""
    await _insp("rp1", dominant_colors='["#FFFFFF"]')
    current_ai = await _new_tag("RP 当前AI")
    old_ai = await _new_tag("RP 旧AI")
    manual_tag = await _new_tag("RP 手动", category="attribute", source="manual")
    await _link("rp1", current_ai, confidence=0.9)
    await _link("rp1", manual_tag, confidence=1.0, source="manual")

    previous = {
        "tags": [
            {"tag_id": old_ai, "confidence": 0.7},
            {"tag_id": 999999, "confidence": 0.5},
        ],
        "dominant_colors": '["#010203"]',
    }
    async with async_session() as db:
        ok, missing = await restore_previous_ai_state(db, "rp1", previous)
    assert ok is True
    assert missing == 1

    links = await _links("rp1")
    assert set(links) == {old_ai, manual_tag}
    assert links[old_ai] == ("ai_generated", 0.7)
    assert links[manual_tag] == ("manual", 1.0)
    assert await _colors("rp1") == '["#010203"]'
    assert "rp1" in await _pending_backfill_ids()

    # 素材不存在/垃圾桶：返回 (False, 0)，不报错
    async with async_session() as db:
        assert await restore_previous_ai_state(db, "not-exist", previous) == (False, 0)
    # 快照格式无效：显式抛 ValueError，而不是静默清空/误恢复标签
    async with async_session() as db:
        with pytest.raises(ValueError):
            await restore_previous_ai_state(db, "rp1", "bad-snapshot")  # type: ignore[arg-type]


# ── 任务注册 / 契约 / 摘要 ──


async def test_apply_task_registered_cancelable_and_contract(client):
    """apply_analysis 注册为非 GPU 任务、可取消不可暂停、/api/tasks/types 契约含该类型。"""
    from app.routers.tasks import (
        _CANCELABLE_RUNNING_TYPES,
        _PAUSABLE_RUNNING_TYPES,
    )
    from app.services.task_runner import (
        GPU_EXCLUSIVE_TASK_TYPES,
        TASK_REGISTRY,
        TASK_TYPES,
    )

    assert "apply_analysis" in TASK_TYPES
    assert TASK_REGISTRY["apply_analysis"].gpu_exclusive is False
    assert "apply_analysis" not in GPU_EXCLUSIVE_TASK_TYPES
    assert "apply_analysis" in _CANCELABLE_RUNNING_TYPES
    assert "apply_analysis" not in _PAUSABLE_RUNNING_TYPES

    r = client.get("/api/tasks/types")
    assert r.status_code == 200, r.text
    data = r.json()
    assert "apply_analysis" in data["types"]
    assert "apply_analysis" in data["cancelable"]
    assert "apply_analysis" not in data["pausable"]
    assert "apply_analysis" not in data["gpu_exclusive"]


def test_apply_result_summary_priority_keys():
    """apply_analysis result 的统计字段在摘要裁剪时必须保留，摘要可读。"""
    required = {
        "applied_count",
        "restored_count",
        "skipped_count",
        "failed_count",
        "batch_id",
        "source_task_id",
        "source_apply_task_id",
        "combo_key",
        "model_name",
        "prompt_label",
        "mode",
        "failed_truncated",
    }
    assert required <= set(PRIORITY_KEYS)

    result = {
        "mode": "apply",
        "batch_id": 3,
        "source_task_id": 12,
        "combo_key": "qwen3-vl:8b|abcd1234",
        "model_name": "qwen3-vl:8b",
        "prompt_label": "当前默认提示词",
        "total_requested": 9,
        "applied_count": 8,
        "failed_count": 1,
        "skipped_count": 2,
        "failed": [
            {"log_id": idx, "inspiration_id": f"id{idx}", "error": "x" * 30}
            for idx in range(30)
        ],
        "failed_truncated": True,
        "huge_extra": "y" * 4000,
    }
    summary = summarize_result(result, limit=1300)
    assert summary is not None
    assert len(json.dumps(summary, ensure_ascii=False)) <= 1300
    for key in (
        "mode",
        "batch_id",
        "source_task_id",
        "combo_key",
        "model_name",
        "prompt_label",
        "applied_count",
        "failed_count",
        "skipped_count",
        "total_requested",
        "failed_truncated",
    ):
        assert summary[key] == result[key]  # type: ignore[index]
    assert "huge_extra" not in summary


def test_build_result_caps_failed_details_and_marks_truncated():
    """failed 明细最多保留 100 条并带 failed_truncated，避免大量失败时 result 无界。"""
    batch = AnalysisApplyBatch(
        id=1,
        source_task_id=2,
        combo_key="k|v",
        model_name="m",
        prompt_label="p",
    )
    many = [
        {"log_id": idx, "inspiration_id": f"i{idx}", "error": "e" * 10}
        for idx in range(105)
    ]
    apply_result = aa._build_apply_result(
        batch=batch,
        batch_id=1,
        total_requested=105,
        applied_count=0,
        failed_count=105,
        skipped_count=0,
        failed=many,
    )
    assert len(apply_result["failed"]) == 100
    assert apply_result["failed_truncated"] is True
    assert apply_result["failed"][0]["log_id"] == 0
    assert apply_result["failed"][-1]["log_id"] == 99

    small = aa._build_apply_result(
        batch=batch,
        batch_id=1,
        total_requested=3,
        applied_count=0,
        failed_count=3,
        skipped_count=0,
        failed=many[:3],
    )
    assert len(small["failed"]) == 3
    assert small["failed_truncated"] is False

    rb_many = aa._build_rollback_result(
        batch=batch,
        batch_id=1,
        total_requested=105,
        restored_count=0,
        failed_count=105,
        skipped_count=0,
        failed=many,
    )
    assert len(rb_many["failed"]) == 100
    assert rb_many["failed_truncated"] is True
    rb_small = aa._build_rollback_result(
        batch=batch,
        batch_id=1,
        total_requested=0,
        restored_count=0,
        failed_count=0,
        skipped_count=0,
        failed=[],
    )
    assert rb_small["failed"] == []
    assert rb_small["failed_truncated"] is False


# ── 任务取消/删除时同步应用批次（P1-1） ──


async def test_cancel_pending_apply_task_syncs_batch_and_snapshot_rollbackable(client):
    """pending apply 任务取消（物理删除）→ 批次 cancelled、保留计数/快照，仍可回滚。"""
    from app.services.ai_analysis_review import _load_apply_batch_items

    await _insp("pa1", dominant_colors='["#222222"]')
    old_tag = await _new_tag("PA旧")
    new_tag = await _new_tag("PA新")
    await _link("pa1", new_tag, confidence=0.9)  # 当前（已应用）状态
    log_id = await _log(
        "pa1", raw=json.dumps({"dominant_colors": ["#222222"]}), tags=[(new_tag, 0.9)]
    )
    snapshot_entries = [
        {
            "inspiration_id": "pa1",
            "log_id": log_id,
            "tags": [{"tag_id": old_tag, "confidence": 0.8}],
            "dominant_colors": '["#111111"]',
        }
    ]
    snapshot = json.dumps(snapshot_entries)
    batch_id = await _batch(
        source_task_id=30,
        status="pending",
        applied_count=1,
        skipped_count=2,
        snapshot=snapshot,
    )
    task_id = await _make_task(batch_id, [log_id], running=False)

    r = client.post(f"/api/tasks/{task_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] is True
    assert client.get(f"/api/tasks/{task_id}").status_code == 404

    batch = await _batch_row(batch_id)
    assert batch.status == "cancelled"
    assert batch.error == "用户手动取消"
    assert batch.finished_at is not None
    cancel_finished_at = batch.finished_at
    assert batch.applied_count == 1  # 不覆盖已有计数
    assert batch.skipped_count == 2
    assert batch.failed_count == 0
    assert json.loads(batch.snapshot or "[]") == snapshot_entries  # 快照保留

    async with async_session() as db:
        items = await _load_apply_batch_items(db, 30)
    assert items
    latest = items[0]
    assert latest["status"] == "cancelled"
    assert latest["can_rollback"] is True
    assert latest["skipped_count"] == 2

    # 已落快照仍可回滚；回滚成功不覆盖取消时写入的 finished_at
    rb_id = await _make_task(batch_id, mode="rollback")
    await _execute(rb_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    assert batch.finished_at == cancel_finished_at
    assert set((await _links("pa1")).keys()) == {old_tag}
    assert await _colors("pa1") == '["#111111"]'


async def test_cancel_pending_rollback_task_clears_binding_and_keeps_batch_retryable(
    client,
):
    """pending 回滚任务取消（物理删除）→ 不误标 rolled_back、清空绑定、快照可重试。"""
    from app import worker
    from app.services.ai_analysis_review import _load_apply_batch_items

    await _insp("pr1", dominant_colors='["#111111"]')
    old_tag = await _new_tag("PR旧")
    new_tag = await _new_tag("PR新")
    await _link("pr1", old_tag, confidence=0.8)
    log_id = await _log(
        "pr1", raw=json.dumps({"dominant_colors": ["#333333"]}), tags=[(new_tag, 0.9)]
    )
    batch_id = await _batch(source_task_id=31)
    apply_task_id = await _make_task(batch_id, [log_id])
    await worker._run_task(apply_task_id)
    applied_batch = await _batch_row(batch_id)
    assert applied_batch.status == "success"
    apply_finished_at = applied_batch.finished_at
    assert apply_finished_at is not None

    rb_id = await _make_task(batch_id, mode="rollback", running=False)
    assert (await _batch_row(batch_id)).rollback_task_id == rb_id

    r = client.post(f"/api/tasks/{rb_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] is True
    assert client.get(f"/api/tasks/{rb_id}").status_code == 404

    batch = await _batch_row(batch_id)
    assert batch.rollback_task_id is None  # 清空绑定 → rollback_task_status 归 null
    assert batch.status == "success"  # 不误标 rolled_back
    assert batch.rolled_back_at is None
    assert batch.finished_at == apply_finished_at
    assert len(json.loads(batch.snapshot or "[]")) == 1

    async with async_session() as db:
        items = await _load_apply_batch_items(db, 31)
    assert items
    latest = items[0]
    assert latest["rollback_task_id"] is None
    assert latest["rollback_task_status"] is None
    assert latest["status"] == "success"
    assert latest["can_rollback"] is True

    # 可重试回滚；成功只写 rolled_back_at，不覆盖应用 finished_at
    rb2_id = await _make_task(batch_id, mode="rollback")
    await worker._run_task(rb2_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    assert batch.finished_at == apply_finished_at
    assert batch.rollback_task_id == rb2_id
    assert set((await _links("pr1")).keys()) == {old_tag}
    assert await _colors("pr1") == '["#111111"]'


async def test_delete_zombie_running_apply_task_syncs_batch_cancelled(client):
    """删除崩溃遗留的 running apply 任务（僵尸）→ 批次 cancelled、保留快照可回滚。"""
    from app.services.ai_analysis_review import _load_apply_batch_items

    await _insp("za1", dominant_colors='["#222222"]')
    old_tag = await _new_tag("ZA旧")
    new_tag = await _new_tag("ZA新")
    await _link("za1", new_tag, confidence=0.9)
    log_id = await _log(
        "za1", raw=json.dumps({"dominant_colors": ["#222222"]}), tags=[(new_tag, 0.9)]
    )
    snapshot_entries = [
        {
            "inspiration_id": "za1",
            "log_id": log_id,
            "tags": [{"tag_id": old_tag, "confidence": 0.8}],
            "dominant_colors": '["#111111"]',
        }
    ]
    batch_id = await _batch(
        source_task_id=32,
        status="running",
        applied_count=1,
        skipped_count=1,
        snapshot=json.dumps(snapshot_entries),
    )
    task_id = await _make_task(batch_id, [log_id])  # running 且 heartbeat_at=None → 僵尸

    r = client.delete(f"/api/tasks/{task_id}")
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] is True

    batch = await _batch_row(batch_id)
    assert batch.status == "cancelled"
    assert batch.error == "用户手动取消"
    assert batch.finished_at is not None
    delete_finished_at = batch.finished_at
    assert batch.applied_count == 1
    assert batch.skipped_count == 1
    assert json.loads(batch.snapshot or "[]") == snapshot_entries

    async with async_session() as db:
        items = await _load_apply_batch_items(db, 32)
    assert items
    latest = items[0]
    assert latest["status"] == "cancelled"
    assert latest["can_rollback"] is True

    rb_id = await _make_task(batch_id, mode="rollback")
    await _execute(rb_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    assert batch.finished_at == delete_finished_at
    assert set((await _links("za1")).keys()) == {old_tag}
    assert await _colors("za1") == '["#111111"]'


async def test_delete_terminal_apply_task_does_not_rewrite_batch(client):
    """删除已成功的 apply 任务（历史清理）不得把成功批次改写成 cancelled。"""
    from app import worker

    await _insp("ta1", dominant_colors='["#111111"]')
    old_tag = await _new_tag("TA旧")
    new_tag = await _new_tag("TA新")
    await _link("ta1", old_tag, confidence=0.8)
    log_id = await _log(
        "ta1", raw=json.dumps({"dominant_colors": ["#222222"]}), tags=[(new_tag, 0.9)]
    )
    batch_id = await _batch(source_task_id=33)
    task_id = await _make_task(batch_id, [log_id])
    await worker._run_task(task_id)
    applied = await _batch_row(batch_id)
    assert applied.status == "success"
    finished_at = applied.finished_at
    assert finished_at is not None

    r = client.delete(f"/api/tasks/{task_id}")
    assert r.status_code == 200, r.text
    assert client.get(f"/api/tasks/{task_id}").status_code == 404

    batch = await _batch_row(batch_id)
    assert batch.status == "success"  # 历史任务删除不改写已终态批次
    assert batch.finished_at == finished_at
    assert batch.error is None
    assert batch.applied_count == 1
    assert len(json.loads(batch.snapshot or "[]")) == 1
    # 快照仍可回滚
    rb_id = await _make_task(batch_id, mode="rollback")
    await _execute(rb_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    assert batch.finished_at == finished_at
    assert set((await _links("ta1")).keys()) == {old_tag}


async def test_delete_zombie_running_rollback_task_clears_binding_without_rolled_back(
    client,
):
    """删除僵尸 running 回滚任务 → 仅清空绑定，不写 rolled_back_at/finished_at，可重试。"""
    from app import worker

    await _insp("zr1", dominant_colors='["#111111"]')
    old_tag = await _new_tag("ZR旧")
    new_tag = await _new_tag("ZR新")
    await _link("zr1", old_tag, confidence=0.8)
    log_id = await _log(
        "zr1", raw=json.dumps({"dominant_colors": ["#222222"]}), tags=[(new_tag, 0.9)]
    )
    batch_id = await _batch(source_task_id=34)
    apply_task_id = await _make_task(batch_id, [log_id])
    await worker._run_task(apply_task_id)
    applied = await _batch_row(batch_id)
    finished_at = applied.finished_at
    assert finished_at is not None

    rb_id = await _make_task(batch_id, mode="rollback")  # running 且 heartbeat None → 僵尸
    assert (await _batch_row(batch_id)).rollback_task_id == rb_id
    r = client.delete(f"/api/tasks/{rb_id}")
    assert r.status_code == 200, r.text

    batch = await _batch_row(batch_id)
    assert batch.rollback_task_id is None
    assert batch.status == "success"  # 不误标 rolled_back
    assert batch.rolled_back_at is None
    assert batch.finished_at == finished_at
    assert len(json.loads(batch.snapshot or "[]")) == 1

    # 之后仍可重试回滚成功
    rb2_id = await _make_task(batch_id, mode="rollback")
    await worker._run_task(rb2_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    assert batch.finished_at == finished_at
    assert set((await _links("zr1")).keys()) == {old_tag}
    assert await _colors("zr1") == '["#111111"]'


async def test_cancel_running_apply_task_syncs_batch_and_late_runner_is_noop(client):
    """运行中取消 apply 任务：API 侧即收尾批次；runner 晚到也只按取消收尾、不再应用。"""
    await _insp("ra1", dominant_colors='["#222222"]')
    old_tag = await _new_tag("RA旧")
    new_tag = await _new_tag("RA新")
    await _link("ra1", new_tag, confidence=0.9)
    log_id = await _log(
        "ra1", raw=json.dumps({"dominant_colors": ["#222222"]}), tags=[(new_tag, 0.9)]
    )
    snapshot_entries = [
        {
            "inspiration_id": "ra1",
            "log_id": log_id,
            "tags": [{"tag_id": old_tag, "confidence": 0.8}],
            "dominant_colors": '["#111111"]',
        }
    ]
    batch_id = await _batch(
        source_task_id=35,
        status="running",
        applied_count=0,
        skipped_count=1,
        snapshot=json.dumps(snapshot_entries),
    )
    task_id = await _make_task(batch_id, [log_id])  # running

    r = client.post(f"/api/tasks/{task_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "任务已取消"

    batch = await _batch_row(batch_id)
    assert batch.status == "cancelled"
    assert batch.error == "用户手动取消"
    assert batch.finished_at is not None
    cancel_finished_at = batch.finished_at
    assert batch.applied_count == 0
    assert batch.skipped_count == 1
    assert json.loads(batch.snapshot or "[]") == snapshot_entries

    # runner 若在取消后才进入执行：只做取消收尾，不得再应用日志/覆盖快照/改写结束时间
    await _execute(task_id)
    task = await _task_row(task_id)
    assert task.status == "cancelled"
    assert task.result["applied_count"] == 0
    batch = await _batch_row(batch_id)
    assert batch.status == "cancelled"
    assert batch.finished_at == cancel_finished_at
    assert batch.applied_count == 0
    assert json.loads(batch.snapshot or "[]") == snapshot_entries
    assert set((await _links("ra1")).keys()) == {new_tag}

    # 已落快照仍可回滚
    rb_id = await _make_task(batch_id, mode="rollback")
    await _execute(rb_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    assert batch.finished_at == cancel_finished_at
    assert set((await _links("ra1")).keys()) == {old_tag}
    assert await _colors("ra1") == '["#111111"]'


async def test_cancel_running_rollback_task_clears_binding_and_allows_retry(client):
    """运行中取消回滚任务：API 侧清空绑定、不误标 rolled_back；runner 晚到不恢复；可重试。"""
    from app import worker

    await _insp("rr1", dominant_colors='["#111111"]')
    old_tag = await _new_tag("RR旧")
    new_tag = await _new_tag("RR新")
    await _link("rr1", old_tag, confidence=0.8)
    log_id = await _log(
        "rr1", raw=json.dumps({"dominant_colors": ["#222222"]}), tags=[(new_tag, 0.9)]
    )
    batch_id = await _batch(source_task_id=36)
    apply_task_id = await _make_task(batch_id, [log_id])
    await worker._run_task(apply_task_id)
    applied = await _batch_row(batch_id)
    assert applied.status == "success"
    apply_finished_at = applied.finished_at
    assert apply_finished_at is not None

    rb_id = await _make_task(batch_id, mode="rollback")  # running
    assert (await _batch_row(batch_id)).rollback_task_id == rb_id
    r = client.post(f"/api/tasks/{rb_id}/cancel")
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "任务已取消"

    batch = await _batch_row(batch_id)
    assert batch.rollback_task_id is None
    assert batch.status == "success"  # 不误标 rolled_back
    assert batch.rolled_back_at is None
    assert batch.finished_at == apply_finished_at

    # runner 若晚到：只做取消收尾，不恢复素材
    await _execute(rb_id)
    task = await _task_row(rb_id)
    assert task.status == "cancelled"
    assert task.result["restored_count"] == 0
    batch = await _batch_row(batch_id)
    assert batch.status == "success"
    assert batch.rolled_back_at is None
    assert batch.finished_at == apply_finished_at
    assert batch.rollback_task_id is None
    assert set((await _links("rr1")).keys()) == {new_tag}

    # 重试回滚成功；仍不覆盖应用 finished_at
    rb2_id = await _make_task(batch_id, mode="rollback")
    await worker._run_task(rb2_id)
    batch = await _batch_row(batch_id)
    assert batch.status == "rolled_back"
    assert batch.rolled_back_at is not None
    assert batch.finished_at == apply_finished_at
    assert batch.rollback_task_id == rb2_id
    assert set((await _links("rr1")).keys()) == {old_tag}
    assert await _colors("rr1") == '["#111111"]'


# ── AIAnalysisLog.task_id 链路 ──


async def test_analysis_log_task_id_contextvar_direct_and_unavailable():
    """contextvar：直接调用日志 task_id=NULL；设置上下文后成功/不可用日志都带任务 id。"""
    await _insp("tl1")
    raw = json.dumps({"items": [{"type": "阔腿裤"}]}, ensure_ascii=False)

    # 1) 直接调用（无上下文）→ NULL
    async with async_session() as db:
        ok = await az._write_analysis_log(
            db, "tl1", "p", raw, None, 10, [], model_name="m1"
        )
        assert ok is True
    assert await az.write_unavailable_log("tl1", "无上下文不可用日志", model_name="m1") is True
    async with async_session() as db:
        logs = (
            await db.execute(
                select(AIAnalysisLog)
                .where(AIAnalysisLog.inspiration_id == "tl1")
                .order_by(AIAnalysisLog.id)
            )
        ).scalars().all()
    assert [log.task_id for log in logs] == [None, None]

    # 2) 设置上下文 → 成功日志与不可用日志都带任务 id
    token = az.set_analysis_task_id(4321)
    try:
        async with async_session() as db:
            ok = await az._write_analysis_log(
                db, "tl1", "p", raw, None, 10, [], model_name="m1"
            )
            assert ok is True
        assert (
            await az.write_unavailable_log("tl1", "有上下文不可用日志", model_name="m1")
            is True
        )
    finally:
        az.reset_analysis_task_id(token)

    async with async_session() as db:
        logs = (
            await db.execute(
                select(AIAnalysisLog)
                .where(AIAnalysisLog.inspiration_id == "tl1")
                .order_by(AIAnalysisLog.id)
            )
        ).scalars().all()
    assert [log.task_id for log in logs] == [None, None, 4321, 4321]

    # 3) reset 之后恢复 NULL
    async with async_session() as db:
        ok = await az._write_analysis_log(
            db, "tl1", "p", raw, None, 10, [], model_name="m1"
        )
        assert ok is True
    async with async_session() as db:
        last = (
            await db.execute(
                select(AIAnalysisLog)
                .where(AIAnalysisLog.inspiration_id == "tl1")
                .order_by(AIAnalysisLog.id.desc())
                .limit(1)
            )
        ).scalar_one()
    assert last.task_id is None
