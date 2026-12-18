"""批量分析执行器（batch_analyze / multi_analyze）的测试。

这是「打标」的批处理入口，两个最贵的坑都在这里：

1. **重复分析**：崩溃恢复要跳过已成功素材；并发任务之间也要互相豁免对方认领的素材。
   漏了就会对同一张图反复调 Ollama（12.5 秒/张），日志也会重复堆积。
2. **暂停/取消的响应点**：只在批次边界检查状态，所以检查条件必须覆盖
   `paused` / `cancelled` / `pending`（pause→resume 竞态会变回 pending）。
   只认 paused 会让「暂停后立刻恢复」的任务卡死——界面显示 pending、没有暂停按钮、
   执行器却还在跑。

AI 分析本身（`analyze_image`/`analyze_video`）在单测里用替身，这里只验编排与状态机。
"""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.database import async_session
from app.config import settings
from app.models.inspiration import AIAnalysisLog, Inspiration
from app.models.task import TaskQueue
from app.services.task_runners import batch_analyze as ba
from app.services.task_runners.common import PermanentTaskError, RecoverableTaskError


# ── 造数据 ──


async def _insp(insp_id: str, *, media_type: str = "image") -> str:
    async with async_session() as db:
        db.add(
            Inspiration(
                id=insp_id,
                source_type="douyin",
                file_path=f"images/x/{insp_id}.jpg" if media_type == "image" else f"videos/{insp_id}.mp4",
                media_type=media_type,
                quality_status="approved",
            )
        )
        await db.commit()
    return insp_id


async def _log(insp_id: str, *, error: str | None = None, model: str = "m1") -> int:
    async with async_session() as db:
        log = AIAnalysisLog(
            inspiration_id=insp_id, model_name=model, log_type="analysis", error=error
        )
        db.add(log)
        await db.commit()
        return log.id


async def _task(
    *,
    type_: str = "batch_analyze",
    status: str = "running",
    ids: list[str] | None = None,
    extra_result: dict | None = None,
) -> int:
    """只返回任务 id：执行时必须用「执行会话」重新加载对象，否则 commit/refresh 不生效。"""
    async with async_session() as db:
        result = {"inspiration_ids": ids or []}
        if extra_result:
            result.update(extra_result)
        task = TaskQueue(
            type=type_,
            status=status,
            progress=0,
            total=len(ids or []),
            done=0,
            result=result,
        )
        db.add(task)
        await db.commit()
        return task.id


@pytest.fixture(autouse=True)
def _fast_runner(monkeypatch):
    """并发 1、广播静默、日志不动真格地刷屏。"""

    async def _noop_broadcast(task, event, **kwargs):
        return None

    monkeypatch.setattr(ba, "_broadcast_task_event", _noop_broadcast)
    monkeypatch.setattr(ba, "_analyze_concurrency", lambda: 1)
    return None


# ── 建任务 ──


async def test_create_batch_task_payload_and_retry_flag():
    async with async_session() as db:
        task = await ba.create_batch_analyze_task(
            db, ["a", "b"], skipped=3, force_retry=True
        )

    assert task.type == "batch_analyze"
    assert task.status == "pending"
    assert task.total == 2
    assert task.max_retries == 2
    assert task.result["inspiration_ids"] == ["a", "b"]
    assert task.result["skipped"] == 3
    assert task.result["retry"] is True
    # P0：默认不授权自动删图，只有显式批量入口传 True
    assert task.result["auto_delete_no_content"] is False


async def test_create_batch_task_auto_delete_flag_persisted():
    async with async_session() as db:
        task = await ba.create_batch_analyze_task(
            db, ["a"], auto_delete_no_content=True
        )
    assert task.result["auto_delete_no_content"] is True


async def test_create_multi_task_total_is_product_of_items_and_combos():
    """组合分析的总量 = 素材数 × 组合数（进度分母不能只算素材数）。"""
    combos = [{"model": "m1", "prompt": None}, {"model": "m2", "prompt": "p"}]
    async with async_session() as db:
        task = await ba.create_multi_analyze_task(db, ["a", "b", "c"], combos)

    assert task.type == "multi_analyze"
    assert task.total == 6
    assert task.result["mode"] == "multi"
    assert task.result["apply_tags"] is False  # 组合分析默认不动素材标签
    assert task.result["auto_delete_no_content"] is False  # 组合分析从不自动删图


# ── 加载待分析素材 ──


async def test_load_pending_skips_analyzed_and_marks_video_lazy():
    await _insp("i1")
    await _insp("i2")
    await _insp("v1", media_type="video")
    await _log("i1")  # 已有成功日志 → 跳过

    async with async_session() as db:
        items, already, unavailable = await ba._load_pending_items(db, ["i1", "i2", "v1"])

    ids = [iid for iid, _ in items]
    assert ids == ["i2", "v1"]
    assert already == 1
    assert unavailable == 0
    # 视频在加载阶段只登记（frames=None），帧在进入批次时才抽
    assert dict(items)["v1"] is None
    assert dict(items)["i2"] == ["images/x/i2.jpg"]


async def test_load_pending_keeps_analyzed_when_retry():
    """失败重试任务：用户显式要求重跑，不能跳过已成功的素材。"""
    await _insp("r1")
    await _log("r1")

    async with async_session() as db:
        items, already, _ = await ba._load_pending_items(
            db, ["r1"], skip_analyzed=False
        )

    assert [iid for iid, _ in items] == ["r1"]
    assert already == 0


async def test_load_pending_excludes_inflight_and_unknown():
    await _insp("x1")
    async with async_session() as db:
        items, _, _ = await ba._load_pending_items(
            db, ["x1", "不存在"], exclude_inflight={"x1"}
        )
    assert items == []


async def test_load_items_does_not_skip_analyzed():
    """组合分析允许对已分析素材重跑（对比不同模型/提示词正是诉求）。"""
    await _insp("m1")
    await _log("m1")

    async with async_session() as db:
        items = await ba._load_items(db, ["m1"])
    assert [iid for iid, _ in items] == ["m1"]


async def test_load_done_ids_matches_model_and_prompt_version():
    await _insp("d1")
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id="d1",
                model_name="m1",
                prompt_version="abc12345",
                log_type="analysis",
            )
        )
        await db.commit()

    async with async_session() as db:
        hit = await ba._load_done_ids(db, ["d1"], "m1", "abc12345")
        other_model = await ba._load_done_ids(db, ["d1"], "m2", "abc12345")
        other_prompt = await ba._load_done_ids(db, ["d1"], "m1", "ffffffff")

    assert hit == {"d1"}
    assert other_model == set()
    assert other_prompt == set()


async def test_load_done_ids_respects_since_task_boundary():
    """任务级隔离：只统计 since（任务 created_at）之后写入的成功日志。

    否则默认提示词/默认模型的历史成功日志会让新任务把所有素材判成已完成、
    直接空跑成功（P1-2 回归）。
    """
    await _insp("old1")
    await _insp("new1")
    now = ba.utcnow()
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id="old1",
                model_name="m1",
                prompt_version="abc12345",
                log_type="analysis",
                created_at=now - timedelta(hours=1),
            )
        )
        db.add(
            AIAnalysisLog(
                inspiration_id="new1",
                model_name="m1",
                prompt_version="abc12345",
                log_type="analysis",
                created_at=now,
            )
        )
        await db.commit()

    cutoff = now - timedelta(minutes=1)
    async with async_session() as db:
        all_hits = await ba._load_done_ids(db, ["old1", "new1"], "m1", "abc12345")
        since_hits = await ba._load_done_ids(
            db, ["old1", "new1"], "m1", "abc12345", since=cutoff
        )

    assert all_hits == {"old1", "new1"}
    assert since_hits == {"new1"}  # 历史成功日志不再让新任务空跑


async def test_inflight_excluding_only_yields_to_earlier_tasks():
    """并发任务互斥是**单向**的：只豁免「更早创建（id 更小）」的任务。

    若双向豁免，两个任务覆盖同一批素材时会互相让位，双方都变成待分析 0 条
    （任务显示成功、素材一张都没分析，实测可复现）——所以这里锁住 id 顺序语义。
    """
    earlier = await _task(ids=["b", "c"])
    mine_id = await _task(ids=["a"])
    await _task(status="success", ids=["d"])  # 已完成的不管

    async with async_session() as db:
        inflight = await ba._inflight_excluding(db, mine_id)

    assert inflight == {"b", "c"}  # 只让位给更早的那个任务
    assert "a" not in inflight  # 自己认领的不算
    assert "d" not in inflight  # 已完成的不管
    assert earlier < mine_id

    # 反向：更早的任务不会让位给后来者（否则又变成互锁）
    async with async_session() as db:
        assert await ba._inflight_excluding(db, earlier) == set()


async def test_inflight_excluding_includes_paused():
    """暂停中的任务仍认领素材：新任务不得抢跑（否则恢复后重复分析）。"""
    paused = await _task(status="paused", ids=["p1"])
    mine_id = await _task(ids=["p1", "p2"])
    assert paused < mine_id
    async with async_session() as db:
        inflight = await ba._inflight_excluding(db, mine_id)
    assert inflight == {"p1"}


async def test_inflight_excluding_context_aware_for_different_combinations():
    """不同组合上下文的较早任务不屏蔽素材；相同上下文仍屏蔽。"""
    earlier = await _task(
        type_="multi_analyze",
        ids=["x"],
        extra_result={
            "mode": "multi",
            "apply_tags": False,
            "combinations": [{"model": "m1", "prompt": "p1"}],
        },
    )
    current = await _task(ids=["x"])
    assert earlier < current
    async with async_session() as db:
        different = await ba._inflight_excluding(
            db,
            current,
            contexts=ba._analysis_contexts(
                {"apply_tags": False, "combinations": [{"model": "m2", "prompt": "p2"}]}
            ),
        )
        same = await ba._inflight_excluding(
            db,
            current,
            contexts=ba._analysis_contexts(
                {"apply_tags": False, "combinations": [{"model": "m1", "prompt": "p1"}]}
            ),
        )
    assert different == set()
    assert same == {"x"}


async def test_load_done_ids_prefers_task_id_isolates_other_task_logs():
    """同一 Prompt 版本下，其它任务在创建后写入的成功日志不应算当前任务已完成。"""
    await _insp("iso1")
    await _insp("iso2")
    task_id = await _task(ids=["iso1"])
    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        db.add(
            AIAnalysisLog(
                inspiration_id="iso2",
                model_name="m1",
                prompt_version="abcd1234",
                log_type="analysis",
                task_id=task_id + 999,  # 其它任务
                created_at=task.created_at + timedelta(seconds=1),
            )
        )
        db.add(
            AIAnalysisLog(
                inspiration_id="iso1",
                model_name="m1",
                prompt_version="abcd1234",
                log_type="analysis",
                task_id=task_id,
                created_at=task.created_at + timedelta(seconds=2),
            )
        )
        await db.commit()

    async with async_session() as db:
        done = await ba._load_done_ids(
            db,
            ["iso1", "iso2"],
            "m1",
            "abcd1234",
            since=task.created_at,
            task_id=task_id,
        )
    assert done == {"iso1"}


# ── 全失败判定 ──


def test_all_failed_noop_when_any_success_or_empty():
    ba._raise_if_all_failed(3, 1, [("a", "err")], ["a"])  # 有成功 → 不抛
    ba._raise_if_all_failed(0, 0, [], [])  # 空批次 → 不抛
    ba._raise_if_all_failed(2, 0, [], [])  # 没有失败样本（如视频帧不可用）→ 不抛


def test_all_failed_recoverable_raises_recoverable():
    """Ollama 宕机这类可恢复错误要让 worker 自动重试，不能判永久失败。"""
    with pytest.raises(RecoverableTaskError) as exc:
        ba._raise_if_all_failed(2, 0, [("a", "无法连接 Ollama 服务")], ["a"])
    assert "可恢复" in str(exc.value)


def test_all_failed_permanent_raises_permanent():
    with pytest.raises(PermanentTaskError) as exc:
        ba._raise_if_all_failed(2, 0, [("a", "图片不存在")], [])
    assert "永久错误" in str(exc.value)


def test_all_failed_message_uses_real_failure_count():
    """回归（2026-10）：文案曾用 task_total 当失败数，把「跳过」说成「失败」。

    实测现场：144 个素材里 134 个是视频抽帧不可用（跳过）、10 个真失败，任务却报
    「批量分析全部失败（144 张）：图片损坏/文件不存在」，纯属误导。
    """
    failed = [(f"i{i}", "AI 未提取到任何有效标签") for i in range(10)]
    with pytest.raises(PermanentTaskError) as exc:
        ba._raise_if_all_failed(144, 0, failed, [], unavailable=134)
    msg = str(exc.value)
    assert "失败 10 张" in msg
    assert "另有 134 张分析源不可用被跳过" in msg
    assert "144 张" not in msg


async def test_execute_deletes_no_content_image_and_counts(monkeypatch):
    """模型判定「无穿搭内容」的图片：批量分析顺手物理删除，并在任务结果里计数。

    视频不删（同批放一个视频做对照），只删图片。
    """
    await _insp("nc-img")
    await _insp("nc-vid", media_type="video")
    # P0：只有显式批量入口（payload auto_delete_no_content=True）才授权删图
    task_id = await _task(
        ids=["nc-img", "nc-vid"], extra_result={"auto_delete_no_content": True}
    )

    async def _empty(sem, iid, frames):
        return iid, True, None, True  # 成功但「无穿搭内容」

    async def _frames(db, iid):
        return ["kf/1.jpg"]  # 都有分析源，避免走 unavailable 分支

    monkeypatch.setattr(ba, "_analyze_one", _empty)
    monkeypatch.setattr(ba, "_resolve_frames_for", _frames)
    monkeypatch.setattr(settings, "auto_delete_no_content_images", True)

    async with async_session() as db:
        await ba.execute_batch_analyze(db, await db.get(TaskQueue, task_id))

    async with async_session() as db:
        assert await db.get(Inspiration, "nc-img") is None  # 图片被物理删除
        assert await db.get(Inspiration, "nc-vid") is not None  # 视频保留
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)
    assert refreshed.result["auto_deleted"] == 1
    assert refreshed.result["auto_deleted_ids"] == ["nc-img"]


async def test_execute_skips_deletion_when_flag_off(monkeypatch):
    """开关关闭时不删（留给用户自己决定这些素材去留）。"""
    await _insp("nc2")
    task_id = await _task(
        ids=["nc2"], extra_result={"auto_delete_no_content": True}
    )

    async def _empty(sem, iid, frames):
        return iid, True, None, True

    async def _frames(db, iid):
        return ["kf/1.jpg"]

    monkeypatch.setattr(ba, "_analyze_one", _empty)
    monkeypatch.setattr(ba, "_resolve_frames_for", _frames)
    monkeypatch.setattr(settings, "auto_delete_no_content_images", False)

    async with async_session() as db:
        await ba.execute_batch_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        assert await db.get(Inspiration, "nc2") is not None
        refreshed = await db.get(TaskQueue, task_id)
    assert refreshed.result["auto_deleted"] == 0


async def test_execute_old_payload_without_flag_never_deletes(monkeypatch):
    """P0 回归：旧队列任务 payload 无 auto_delete_no_content 字段 → 不得自动删图。"""
    await _insp("nc-old")
    task_id = await _task(ids=["nc-old"])  # 模拟旧 payload（无该字段）

    async def _empty(sem, iid, frames):
        return iid, True, None, True

    async def _frames(db, iid):
        return ["kf/1.jpg"]

    monkeypatch.setattr(ba, "_analyze_one", _empty)
    monkeypatch.setattr(ba, "_resolve_frames_for", _frames)
    monkeypatch.setattr(settings, "auto_delete_no_content_images", True)

    async with async_session() as db:
        await ba.execute_batch_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        assert await db.get(Inspiration, "nc-old") is not None  # 未被删
        refreshed = await db.get(TaskQueue, task_id)
    assert refreshed.result["auto_deleted"] == 0
    assert refreshed.result["auto_delete_no_content"] is False


async def test_execute_retry_payload_never_deletes(monkeypatch):
    """单图/重试入口传 auto_delete_no_content=False：即使模型判无内容也不删图。"""
    await _insp("nc-retry")
    task_id = await _task(
        ids=["nc-retry"],
        extra_result={"retry": True, "auto_delete_no_content": False},
    )

    async def _empty(sem, iid, frames):
        return iid, True, None, True

    async def _frames(db, iid):
        return ["kf/1.jpg"]

    monkeypatch.setattr(ba, "_analyze_one", _empty)
    monkeypatch.setattr(ba, "_resolve_frames_for", _frames)
    monkeypatch.setattr(settings, "auto_delete_no_content_images", True)

    async with async_session() as db:
        await ba.execute_batch_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        assert await db.get(Inspiration, "nc-retry") is not None
        refreshed = await db.get(TaskQueue, task_id)
    assert refreshed.result["auto_deleted"] == 0


# ── 执行 ──


async def test_execute_empty_task_marks_done(monkeypatch):
    task_id = await _task(ids=[])
    async with async_session() as db:
        await ba.execute_batch_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert refreshed.progress == 100
    assert refreshed.total == 0


async def test_execute_happy_path_records_counts(monkeypatch):
    await _insp("e1")
    await _insp("e2")
    task_id = await _task(ids=["e1", "e2"])

    async def _ok(sem, iid, frames):
        return iid, True, None, False

    monkeypatch.setattr(ba, "_analyze_one", _ok)

    async with async_session() as db:
        await ba.execute_batch_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert refreshed.total == 2
    assert refreshed.done == 2
    assert refreshed.progress == 100
    assert refreshed.result["success_count"] == 2
    assert refreshed.result["failed_count"] == 0
    assert refreshed.result["already_analyzed"] == 0


async def test_execute_partial_failure_keeps_task_successful(monkeypatch):
    """部分失败不算任务失败（失败详情写进 result，供前端列出）。"""
    await _insp("p1")
    await _insp("p2")
    task_id = await _task(ids=["p1", "p2"])

    async def _mixed(sem, iid, frames):
        if iid == "p1":
            return iid, False, "图片损坏", False
        return iid, True, None, False

    monkeypatch.setattr(ba, "_analyze_one", _mixed)

    async with async_session() as db:
        await ba.execute_batch_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert refreshed.result["success_count"] == 1
    assert refreshed.result["failed_count"] == 1
    assert refreshed.result["failed_ids"] == ["p1"]
    assert refreshed.result["failed_errors"]["p1"] == "图片损坏"


async def test_execute_all_recoverable_failure_raises(monkeypatch):
    await _insp("f1")
    task_id = await _task(ids=["f1"])

    async def _fail(sem, iid, frames):
        return iid, False, "无法连接 Ollama 服务", False

    monkeypatch.setattr(ba, "_analyze_one", _fail)

    async with async_session() as db:
        with pytest.raises(RecoverableTaskError):
            await ba.execute_batch_analyze(db, await db.get(TaskQueue, task_id))


async def test_analyze_one_uses_outcome_error_when_log_missing(monkeypatch):
    """日志写入失败时没有新日志可读：必须使用 AnalysisOutcome.error 作为失败原因。"""
    from app.services.ai_service.analyze import AnalysisOutcome

    await _insp("lo1")

    async def _detail(db, insp_id, path, **kwargs):
        return AnalysisOutcome(
            success=False, error="分析日志写入失败（数据库写入异常，任务可重试）"
        )

    monkeypatch.setattr(ba, "analyze_image_detail", _detail)
    sem = asyncio.Semaphore(1)
    iid, ok, err, empty = await ba._analyze_one(sem, "lo1", ["images/x/lo1.jpg"])
    assert iid == "lo1"
    assert ok is False
    assert "日志写入失败" in (err or "")
    assert empty is False


async def test_execute_video_frame_failure_counts_unavailable(monkeypatch):
    """视频抽帧失败算「分析源不可用」，不算分析失败（ffmpeg 故障不该整体重试）。"""
    await _insp("v1", media_type="video")
    task_id = await _task(ids=["v1"])

    async def _no_frames(db, iid):
        return []

    async def _never(sem, iid, frames):  # pragma: no cover - 不该被调用
        raise AssertionError("帧不可用的素材不应进入分析")

    monkeypatch.setattr(ba, "_resolve_frames_for", _no_frames)
    monkeypatch.setattr(ba, "_analyze_one", _never)

    async with async_session() as db:
        await ba.execute_batch_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert refreshed.result["unavailable"] == 1
    assert refreshed.total == 1  # 仍计入总量（否则进度条分母不对）
    # 抽帧失败日志同样带当前任务 id（contextvar 覆盖懒抽帧分支）
    async with async_session() as db:
        log = (
            await db.execute(
                select(AIAnalysisLog).where(AIAnalysisLog.inspiration_id == "v1")
            )
        ).scalars().one()
    assert log.task_id == task_id


async def test_execute_single_exception_counts_failed_without_aborting_batch(monkeypatch):
    """P1：gather 单条异常计为失败项，不打断整批（return_exceptions=True）。"""
    await _insp("ge1")
    await _insp("ge2")
    task_id = await _task(ids=["ge1", "ge2"])

    async def _mixed(sem, iid, frames):
        if iid == "ge1":
            raise RuntimeError("意外解析崩溃")
        return iid, True, None, False

    monkeypatch.setattr(ba, "_analyze_one", _mixed)

    async with async_session() as db:
        await ba.execute_batch_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert refreshed.result["success_count"] == 1
    assert refreshed.result["failed_count"] == 1
    assert refreshed.result["failed_ids"] == ["ge1"]
    assert "分析异常" in refreshed.result["failed_errors"]["ge1"]


async def test_execute_skipped_by_inflight_and_empty_reason(monkeypatch):
    """因 inflight 被跳过导致 total=0 时不静默成功：result 带 skipped_by_inflight 与说明。"""
    await _insp("si1")
    await _task(ids=["si1"])  # 更早的任务认领 si1
    mine_id = await _task(ids=["si1"])

    async def _never(sem, iid, frames):  # pragma: no cover - 不应被调用
        raise AssertionError("inflight 素材不应进入分析")

    monkeypatch.setattr(ba, "_analyze_one", _never)

    async with async_session() as db:
        await ba.execute_batch_analyze(db, await db.get(TaskQueue, mine_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, mine_id)

    assert refreshed.total == 0
    assert refreshed.progress == 100
    assert refreshed.result["skipped_by_inflight"] == 1
    assert "进行中跳过 1 个" in refreshed.result["empty_reason"]
    assert refreshed.result["message"]


async def test_execute_already_analyzed_empty_reason(monkeypatch):
    """全部素材已有成功日志：total=0 时 result 说明「已分析跳过」，不静默成功。"""
    await _insp("aa1")
    await _log("aa1")
    task_id = await _task(ids=["aa1"])

    async def _never(sem, iid, frames):  # pragma: no cover
        raise AssertionError("已分析素材不应进入分析")

    monkeypatch.setattr(ba, "_analyze_one", _never)

    async with async_session() as db:
        await ba.execute_batch_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert refreshed.total == 0
    assert refreshed.result["already_analyzed"] == 1
    assert "已分析跳过 1 个" in refreshed.result["empty_reason"]


@pytest.mark.parametrize("new_status", ["paused", "cancelled", "pending"])
async def test_execute_stops_when_status_changes(monkeypatch, new_status):
    """批次边界检查：只要不再是 running 就保存进度退出。

    pending 也要停——pause→resume 竞态会把状态改回 pending，若继续跑就会出现
    「任务在跑但界面显示 pending、没有暂停按钮」的卡死。
    """
    await _insp("s1")
    await _insp("s2")
    task_id = await _task(ids=["s1", "s2"])
    calls: list[str] = []

    async def _analyze(sem, iid, frames):
        calls.append(iid)
        # 第一个素材分析完后把任务状态改掉，模拟用户操作
        async with async_session() as db:
            row = await db.get(TaskQueue, task_id)
            row.status = new_status
            await db.commit()
        return iid, True, None, False

    monkeypatch.setattr(ba, "_analyze_one", _analyze)

    async with async_session() as db:
        await ba.execute_batch_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert calls == ["s1"]  # 第二批没跑
    assert refreshed.status == new_status  # 执行器没有覆盖外部状态
    assert refreshed.done == 1


# ── 多模型 × 多提示词组合分析（execute_multi_analyze）──


async def _multi_task(ids: list[str], combos: list[dict], *, apply_tags: bool = False) -> int:
    async with async_session() as db:
        task = TaskQueue(
            type="multi_analyze",
            status="running",
            progress=0,
            total=len(ids) * len(combos),
            done=0,
            result={
                "mode": "multi",
                "inspiration_ids": ids,
                "apply_tags": apply_tags,
                "combinations": combos,
                "skipped": 0,
            },
        )
        db.add(task)
        await db.commit()
        return task.id


async def test_multi_empty_task_marks_done():
    task_id = await _multi_task([], [{"model": "m1", "prompt": None}])
    async with async_session() as db:
        await ba.execute_multi_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)
    assert refreshed.progress == 100
    assert refreshed.total == 0


async def test_multi_runs_every_combination(monkeypatch):
    """组合数是进度分母：2 素材 × 2 组合 = 4 项。"""
    await _insp("mm1")
    await _insp("mm2")
    combos = [
        {"model": "m1", "prompt": None, "prompt_label": "当前默认提示词"},
        {"model": "m2", "prompt": "自定义提示词", "prompt_label": "版本 #1"},
    ]
    task_id = await _multi_task(["mm1", "mm2"], combos)
    seen: list[tuple[str, str]] = []

    async def _ok(sem, iid, frames, model_name, prompt, apply_tags):
        seen.append((iid, model_name))
        return iid, model_name, True, None

    monkeypatch.setattr(ba, "_analyze_one_multi", _ok)

    async with async_session() as db:
        await ba.execute_multi_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert len(seen) == 4
    assert {m for _, m in seen} == {"m1", "m2"}
    assert refreshed.total == 4
    assert refreshed.progress == 100
    assert refreshed.result["success_count"] == 4
    assert refreshed.result["mode"] == "multi"


async def test_multi_skips_done_combinations_on_retry(monkeypatch):
    """崩溃重试幂等：某组合已成功的素材不再重复分析（避免日志重复堆积）。"""
    await _insp("md1")
    prompt = "固定提示词"
    version = ba._prompt_version(prompt)
    combos = [{"model": "m1", "prompt": prompt, "prompt_label": "版本 #1"}]
    task_id = await _multi_task(["md1"], combos)
    # 同一任务内写入的成功日志（带任务级隔离：时间晚于 task.created_at）
    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        db.add(
            AIAnalysisLog(
                inspiration_id="md1",
                model_name="m1",
                prompt_version=version,
                log_type="analysis",
                created_at=task.created_at + timedelta(seconds=1),
            )
        )
        await db.commit()
    called: list[str] = []

    async def _never(sem, iid, frames, model_name, prompt, apply_tags):  # pragma: no cover
        called.append(iid)
        return iid, model_name, True, None

    monkeypatch.setattr(ba, "_analyze_one_multi", _never)

    async with async_session() as db:
        await ba.execute_multi_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert called == []  # 已完成项被跳过
    assert refreshed.progress == 100
    assert refreshed.done == 1
    assert refreshed.result["already_analyzed"] == 1


async def test_multi_does_not_skip_historical_logs_before_task(monkeypatch):
    """P1-2 回归：任务创建之前的历史成功日志不能让新任务空跑（任务级隔离）。"""
    await _insp("mh1")
    prompt = "固定提示词"
    version = ba._prompt_version(prompt)
    # 历史成功日志（早于新任务创建）
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id="mh1",
                model_name="m1",
                prompt_version=version,
                log_type="analysis",
            )
        )
        await db.commit()

    combos = [{"model": "m1", "prompt": prompt, "prompt_label": "版本 #1"}]
    task_id = await _multi_task(["mh1"], combos)
    called: list[str] = []

    async def _ok(sem, iid, frames, model_name, prompt_, apply_tags):
        called.append(iid)
        return iid, model_name, True, None

    monkeypatch.setattr(ba, "_analyze_one_multi", _ok)

    async with async_session() as db:
        await ba.execute_multi_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert called == ["mh1"]  # 历史日志不算本次任务已完成
    assert refreshed.result["already_analyzed"] == 0
    assert refreshed.result["success_count"] == 1


async def test_multi_default_prompt_resolved_and_idempotent(monkeypatch):
    """默认提示词组合同样解析真实 Prompt、算 prompt_version 并参与幂等跳过。"""
    await _insp("mdp1")
    await _insp("mdp2")
    monkeypatch.setattr(ba, "get_model_prompt", lambda model: "默认提示词")
    default_version = ba._prompt_version("默认提示词")
    combos = [{"model": "m1", "prompt": None, "prompt_label": "当前默认提示词"}]
    task_id = await _multi_task(["mdp1", "mdp2"], combos)
    # mdp1 在本次任务内已完成（默认提示词版本）
    async with async_session() as db:
        task = await db.get(TaskQueue, task_id)
        db.add(
            AIAnalysisLog(
                inspiration_id="mdp1",
                model_name="m1",
                prompt_version=default_version,
                log_type="analysis",
                created_at=task.created_at + timedelta(seconds=1),
            )
        )
        await db.commit()

    seen: list[tuple[str, str]] = []

    async def _ok(sem, iid, frames, model_name, prompt_, apply_tags):
        seen.append((iid, prompt_))
        return iid, model_name, True, None

    monkeypatch.setattr(ba, "_analyze_one_multi", _ok)

    async with async_session() as db:
        await ba.execute_multi_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    # mdp1 跳过；mdp2 用解析出的真实默认 Prompt 执行（不是 None）
    assert seen == [("mdp2", "默认提示词")]
    assert refreshed.result["already_analyzed"] == 1
    # 已完成跳过项 + 本次新成功项都计入最终 success_count
    assert refreshed.result["success_count"] == 2
    assert refreshed.done == 2
    assert refreshed.progress == 100


async def test_multi_video_frame_failure_writes_log_and_counts_failed(monkeypatch):
    """P2：组合分析视频抽帧失败写失败日志（model/prompt/apply_tags），计失败+不可用；
    全部不可用不得报成功。"""
    await _insp("mv1", media_type="video")
    prompt = "组合提示词"
    combos = [{"model": "m1", "prompt": prompt, "prompt_label": "版本 #1"}]
    task_id = await _multi_task(["mv1"], combos)

    async def _no_frames(db, iid):
        return []

    async def _never(sem, iid, frames, model_name, prompt_, apply_tags):  # pragma: no cover
        raise AssertionError("帧不可用的素材不应进入分析")

    monkeypatch.setattr(ba, "_resolve_frames_for", _no_frames)
    monkeypatch.setattr(ba, "_analyze_one_multi", _never)

    async with async_session() as db:
        with pytest.raises(PermanentTaskError):
            await ba.execute_multi_analyze(db, await db.get(TaskQueue, task_id))

    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)
    assert refreshed.result["unavailable"] == 1
    assert refreshed.result["failed_count"] == 1
    assert refreshed.result["success_count"] == 0

    async with async_session() as db:
        logs = (
            await db.execute(
                select(AIAnalysisLog).where(
                    AIAnalysisLog.inspiration_id == "mv1"
                )
            )
        ).scalars().all()
    assert len(logs) == 1
    assert logs[0].model_name == "m1"
    assert logs[0].prompt_version == ba._prompt_version(prompt)
    assert logs[0].apply_tags is False
    assert "关键帧" in (logs[0].error or "")
    assert logs[0].task_id == task_id


async def test_multi_partial_video_unavailable_keeps_task_successful(monkeypatch):
    """部分组合项因视频抽帧不可用失败：任务仍完成，unavailable/failed 可观测。"""
    await _insp("mv2", media_type="video")
    await _insp("mi2")
    combos = [{"model": "m1", "prompt": None, "prompt_label": "当前默认提示词"}]
    task_id = await _multi_task(["mv2", "mi2"], combos)

    async def _no_frames(db, iid):
        return []

    async def _ok(sem, iid, frames, model_name, prompt_, apply_tags):
        return iid, model_name, True, None

    monkeypatch.setattr(ba, "_resolve_frames_for", _no_frames)
    monkeypatch.setattr(ba, "_analyze_one_multi", _ok)

    async with async_session() as db:
        await ba.execute_multi_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert refreshed.result["success_count"] == 1
    assert refreshed.result["failed_count"] == 1
    assert refreshed.result["unavailable"] == 1


async def test_multi_skipped_by_inflight_empty_reason(monkeypatch):
    """被 inflight 跳过导致 total=0 时不静默成功，result 带说明。"""
    await _insp("mif1")
    combos = [{"model": "m1", "prompt": "p", "prompt_label": "版本 #1"}]
    # 更早任务认领；使用相同分析上下文，才应让当前任务让位
    await _multi_task(["mif1"], combos)
    task_id = await _multi_task(["mif1"], combos)

    async def _never(sem, iid, frames, model_name, prompt_, apply_tags):  # pragma: no cover
        raise AssertionError("inflight 素材不应被分析")

    monkeypatch.setattr(ba, "_analyze_one_multi", _never)

    async with async_session() as db:
        await ba.execute_multi_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert refreshed.total == 0
    assert refreshed.result["skipped_by_inflight"] == 1
    assert "进行中跳过 1 个" in refreshed.result["empty_reason"]


async def test_multi_records_failures_without_failing_task(monkeypatch):
    await _insp("mf1")
    await _insp("mf2")
    combos = [{"model": "m1", "prompt": None, "prompt_label": "当前默认提示词"}]
    task_id = await _multi_task(["mf1", "mf2"], combos)

    async def _mixed(sem, iid, frames, model_name, prompt, apply_tags):
        if iid == "mf1":
            return iid, model_name, False, "模型未安装"
        return iid, model_name, True, None

    monkeypatch.setattr(ba, "_analyze_one_multi", _mixed)

    async with async_session() as db:
        await ba.execute_multi_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert refreshed.result["success_count"] == 1
    assert refreshed.result["failed_count"] == 1
    assert refreshed.result["failed"][0]["inspiration_id"] == "mf1"
    assert refreshed.result["failed"][0]["model_name"] == "m1"


async def test_multi_resume_counts_already_analyzed_in_success(monkeypatch):
    """暂停/恢复后已完成项计入成功数，剩余项失败不再误报「全部失败」。"""
    await _insp("mr1")
    await _insp("mr2")
    prompt = "固定提示词"
    version = ba._prompt_version(prompt)
    combos = [{"model": "m1", "prompt": prompt, "prompt_label": "版本 #1"}]
    task_id = await _multi_task(["mr1", "mr2"], combos)
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id="mr1",
                model_name="m1",
                prompt_version=version,
                log_type="analysis",
                task_id=task_id,
            )
        )
        await db.commit()

    async def _fail_remaining(sem, iid, frames, model_name, prompt_, apply_tags):
        return iid, model_name, False, "模型超时"

    monkeypatch.setattr(ba, "_analyze_one_multi", _fail_remaining)
    async with async_session() as db:
        await ba.execute_multi_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert refreshed.result["already_analyzed"] == 1
    assert refreshed.result["success_count"] == 1
    assert refreshed.result["failed_count"] == 1


async def test_multi_all_recoverable_raises():
    await _insp("mr1")
    combos = [{"model": "m1", "prompt": None, "prompt_label": "当前默认提示词"}]
    task_id = await _multi_task(["mr1"], combos)

    async def _fail(sem, iid, frames, model_name, prompt, apply_tags):
        return iid, model_name, False, "无法连接 Ollama 服务"

    ba_orig = ba._analyze_one_multi
    ba._analyze_one_multi = _fail
    try:
        async with async_session() as db:
            with pytest.raises(RecoverableTaskError):
                await ba.execute_multi_analyze(db, await db.get(TaskQueue, task_id))
    finally:
        ba._analyze_one_multi = ba_orig


async def test_multi_all_permanent_raises():
    await _insp("mp1")
    combos = [{"model": "m1", "prompt": None, "prompt_label": "当前默认提示词"}]
    task_id = await _multi_task(["mp1"], combos)

    async def _fail(sem, iid, frames, model_name, prompt, apply_tags):
        return iid, model_name, False, "图片不存在"

    ba_orig = ba._analyze_one_multi
    ba._analyze_one_multi = _fail
    try:
        async with async_session() as db:
            with pytest.raises(PermanentTaskError):
                await ba.execute_multi_analyze(db, await db.get(TaskQueue, task_id))
    finally:
        ba._analyze_one_multi = ba_orig


async def test_multi_stops_when_status_changes(monkeypatch):
    """组合分析的批次边界同样要能响应暂停/取消（否则停不下来）。"""
    await _insp("ms1")
    await _insp("ms2")
    combos = [{"model": "m1", "prompt": None, "prompt_label": "当前默认提示词"}]
    task_id = await _multi_task(["ms1", "ms2"], combos)
    calls: list[str] = []

    async def _analyze(sem, iid, frames, model_name, prompt, apply_tags):
        calls.append(iid)
        async with async_session() as db:
            row = await db.get(TaskQueue, task_id)
            row.status = "paused"
            await db.commit()
        return iid, model_name, True, None

    monkeypatch.setattr(ba, "_analyze_one_multi", _analyze)

    async with async_session() as db:
        await ba.execute_multi_analyze(db, await db.get(TaskQueue, task_id))
    async with async_session() as db:
        refreshed = await db.get(TaskQueue, task_id)

    assert calls == ["ms1"]
    assert refreshed.status == "paused"


async def test_analyze_one_multi_dispatches_by_frame_count(monkeypatch):
    """图片单帧走 analyze_image、多帧走 analyze_video（视频融合分析）。"""
    await _insp("df1")
    calls: list[str] = []

    async def _image(db, insp_id, path, **kwargs):
        calls.append("image")
        return True

    async def _video(db, insp_id, frames, **kwargs):
        calls.append("video")
        return True

    monkeypatch.setattr(ba, "analyze_image", _image)
    monkeypatch.setattr(ba, "analyze_video", _video)
    sem = asyncio.Semaphore(1)

    await ba._analyze_one_multi(sem, "df1", ["a.jpg"], "m1", None, False)
    await ba._analyze_one_multi(sem, "df1", ["a.jpg", "b.jpg"], "m1", None, False)

    assert calls == ["image", "video"]


async def test_analyze_one_multi_single_frame_video_uses_video_path(monkeypatch):
    """视频只采到 1 帧时仍走视频分析（保留视频专用 Prompt 与融合摘要）。"""
    await _insp("dfv", media_type="video")
    calls: list[str] = []

    async def _image(db, insp_id, path, **kwargs):
        calls.append("image")
        return True

    async def _video(db, insp_id, frames, **kwargs):
        calls.append("video")
        return True

    monkeypatch.setattr(ba, "analyze_image", _image)
    monkeypatch.setattr(ba, "analyze_video", _video)
    sem = asyncio.Semaphore(1)

    await ba._analyze_one_multi(sem, "dfv", ["a.jpg"], "m1", None, False)

    assert calls == ["video"]


async def test_analyze_one_single_frame_video_uses_video_detail(monkeypatch):
    """批量分析路径：视频单帧不走 analyze_image_detail。"""
    from app.services.ai_service.analyze import AnalysisOutcome

    await _insp("dfv2", media_type="video")
    calls: list[str] = []

    async def _image(db, insp_id, path, **kwargs):
        calls.append("image")
        return AnalysisOutcome(success=True)

    async def _video(db, insp_id, frames, **kwargs):
        calls.append("video")
        return AnalysisOutcome(success=True)

    monkeypatch.setattr(ba, "analyze_image_detail", _image)
    monkeypatch.setattr(ba, "analyze_video_detail", _video)
    sem = asyncio.Semaphore(1)

    iid, ok, err, empty = await ba._analyze_one(sem, "dfv2", ["a.jpg"])

    assert calls == ["video"]
    assert (iid, ok, err, empty) == ("dfv2", True, None, False)


async def test_execute_batch_analyze_logs_carry_task_id(monkeypatch):
    """task_id 链路（batch）：gather 前设置 contextvar，分析日志自动带当前任务 id。"""
    from app.services.ai_service.analyze import (
        AnalysisOutcome,
        _write_analysis_log,
        get_analysis_task_id,
    )

    await _insp("tid-b1")
    task_id = await _task(ids=["tid-b1"])
    assert get_analysis_task_id() is None

    async def _detail(db, insp_id, path, **kwargs):
        # 真实 _analyze_one → gather 子协程内执行，应继承 execute_batch_analyze 设置的上下文
        assert get_analysis_task_id() == task_id
        logged = await _write_analysis_log(
            db, insp_id, "p", '{"style": ["极简"]}', None, 10, [], model_name="m1"
        )
        assert logged is True
        return AnalysisOutcome(success=True)

    monkeypatch.setattr(ba, "analyze_image_detail", _detail)
    async with async_session() as db:
        await ba.execute_batch_analyze(db, await db.get(TaskQueue, task_id))

    async with async_session() as db:
        log = (
            await db.execute(
                select(AIAnalysisLog).where(AIAnalysisLog.inspiration_id == "tid-b1")
            )
        ).scalars().one()
    assert log.task_id == task_id
    # 批次结束 reset：上下文不泄漏到后续执行
    assert get_analysis_task_id() is None
