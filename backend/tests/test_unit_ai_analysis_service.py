"""分析历史服务的测试（队列统计 / 未分析口径 / 历史分页 / 日志删除）。

这些接口是「AI 分析」页面的数据源，最容易出的两类问题：

1. **口径不一致**：队列统计的「未分析」与批量任务的「已分析跳过」若口径不同，
   按钮会显示「还有 N 张未分析」但点了没有任何反应（或反过来误禁用）。
   这里的规则是「没有任何成功日志 = 未分析（含失败过的）」。
2. **把质量审核日志混进标签分析历史**：两类日志同表（`ai_analysis_log`），
   靠 `_analysis_log_filter()` 区分；漏一个统计就会虚高。
"""

import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.database import async_session
from app.models.inspiration import AIAnalysisLog, Inspiration
from app.services import ai_analysis_service as svc


async def _insp(
    insp_id: str,
    *,
    media_type: str = "image",
    deleted: bool = False,
    created_at: datetime | None = None,
) -> str:
    async with async_session() as db:
        db.add(
            Inspiration(
                id=insp_id,
                source_type="douyin",
                file_path=f"images/x/{insp_id}.jpg" if media_type == "image" else f"videos/{insp_id}.mp4",
                media_type=media_type,
                quality_status="approved",
                deleted_at=datetime.now(UTC) if deleted else None,
                created_at=created_at or datetime.now(UTC),
            )
        )
        await db.commit()
    return insp_id


async def _log(
    insp_id: str,
    *,
    error: str | None = None,
    model: str = "qwen3-vl:8b-instruct",
    prompt_hash: str | None = "hash-a",
    log_type: str | None = None,
    apply_tags: bool = True,
    raw: str | None = None,
    frame_details: str | None = None,
) -> int:
    async with async_session() as db:
        log = AIAnalysisLog(
            inspiration_id=insp_id,
            model_name=model,
            prompt_version=prompt_hash,
            error=error,
            raw_response=(
                raw
                if raw is not None
                else ('{"features": ["针织开衫"]}' if error is None else None)
            ),
            log_type=log_type or "analysis",
            apply_tags=apply_tags,
            frame_details=frame_details,
        )
        db.add(log)
        await db.commit()
        return log.id


# ── 队列统计 ──


async def test_queue_stats_counts_and_unanalyzed_rule(client):
    """未分析 = 没有成功日志（含失败过的素材），失败数只看每条素材的最新日志。"""
    await _insp("q1")
    await _insp("q2")
    await _insp("q3")
    await _log("q1")                      # 成功
    await _log("q2", error="超时")         # 失败（最新仍是失败）

    async with async_session() as db:
        stats = await svc.get_analysis_queue_stats(db)

    assert stats["total"] == 3
    assert stats["analyzed"] == 2   # 有过日志（attempted）
    assert stats["failed"] == 1     # 最新日志是失败
    assert stats["unanalyzed"] == 2  # q2（只有失败日志）+ q3（没日志）


async def test_queue_stats_failed_only_counts_latest(client):
    """先失败后成功：不算失败（否则「失败数」永远降不下来）。"""
    await _insp("f1")
    await _log("f1", error="第一次超时")
    await _log("f1")  # 重试成功

    async with async_session() as db:
        stats = await svc.get_analysis_queue_stats(db)

    assert stats["failed"] == 0
    assert stats["unanalyzed"] == 0


async def test_queue_stats_excludes_trash_and_excludes_quality_logs(client):
    """垃圾桶素材与质量审核日志都不进标签分析统计。"""
    await _insp("t1")
    await _log("t1")
    await _insp("t2", deleted=True)
    await _log("t2")
    await _insp("t3")
    await _log("t3", log_type="quality_check")  # 质量审核日志不算分析

    async with async_session() as db:
        stats = await svc.get_analysis_queue_stats(db)

    assert stats["total"] == 2      # t2 在垃圾桶
    assert stats["analyzed"] == 1   # 只有 t1 是标签分析
    assert stats["unanalyzed"] == 1  # t3 没有标签分析日志


# ── 未分析列表 ──


async def test_unanalyzed_ids_exclude_inflight(client, monkeypatch):
    """内存队列里的素材（正在分析）不能被再次列出，否则重复烧 GPU。"""
    await _insp("u1")
    await _insp("u2")

    async def _inflight(db):
        return {"u1"}

    monkeypatch.setattr(svc, "get_inflight_analysis_ids", _inflight)

    async with async_session() as db:
        ids = await svc.get_unanalyzed_ids(db)

    assert "u1" not in ids
    assert "u2" in ids


async def test_unanalyzed_ids_honours_skip_ids(client, monkeypatch):
    await _insp("s1")
    await _insp("s2")

    async def _none(db):
        return set()

    monkeypatch.setattr(svc, "get_inflight_analysis_ids", _none)

    async with async_session() as db:
        ids = await svc.get_unanalyzed_ids(db, skip_ids={"s1"})

    assert ids == ["s2"]


async def test_unanalyzed_ids_includes_video_and_skips_trash(client, monkeypatch):
    await _insp("v1", media_type="video")
    await _insp("v2", deleted=True)

    async def _none(db):
        return set()

    monkeypatch.setattr(svc, "get_inflight_analysis_ids", _none)

    async with async_session() as db:
        ids = await svc.get_unanalyzed_ids(db)

    assert "v1" in ids   # 视频也要参与分析（经首帧）
    assert "v2" not in ids


async def test_unanalyzed_ids_limit_pushed_to_sql(client, monkeypatch):
    """limit 必须出现在 SQL（LIMIT）里，不是 Python 先取全量再切片。"""
    await _insp("lim1")
    await _insp("lim2")
    await _insp("lim3")

    async def _none(db):
        return set()

    monkeypatch.setattr(svc, "get_inflight_analysis_ids", _none)

    async with async_session() as db:
        captured: dict[str, str] = {}
        original_execute = db.execute

        async def _capture(stmt, *args, **kwargs):
            captured["sql"] = str(stmt)
            return await original_execute(stmt, *args, **kwargs)

        monkeypatch.setattr(db, "execute", _capture)
        limited = await svc.get_unanalyzed_ids(db, limit=2)
        limited_sql = captured["sql"]

        captured.pop("sql", None)
        full = await svc.get_unanalyzed_ids(db)
        full_sql = captured["sql"]

    assert len(limited) == 2
    assert "LIMIT" in limited_sql.upper()
    assert "LIMIT" not in full_sql.upper()
    assert len(full) == 3


# ── 时间解析 ──


@pytest.mark.parametrize(
    "text,expected",
    [
        ("2026-10-21T12:00:00", datetime(2026, 10, 21, 12)),
        ("2026-10-21T12:00:00Z", datetime(2026, 10, 21, 12)),
        # 东八区 20:00 = UTC 12:00：必须换算后剥离时区，否则筛选窗口偏移 8 小时
        ("2026-10-21T20:00:00+08:00", datetime(2026, 10, 21, 12)),
    ],
)
def test_parse_iso_dt_normalizes_to_utc_naive(text, expected):
    assert svc._parse_iso_dt(text) == expected


def test_parse_iso_dt_strips_whitespace():
    assert svc._parse_iso_dt("  2026-10-21T00:00:00Z ") == datetime(2026, 10, 21)


# ── 历史查询 ──


async def test_history_pagination_and_filters(client):
    await _insp("h1")
    await _insp("h2")
    await _log("h1", model="model-a")
    await _log("h2", model="model-b", error="失败")

    async with async_session() as db:
        page = await svc.get_analysis_history(
            db, page=1, size=1, status=None, model_name=None, inspiration_id=None
        )
        failed = await svc.get_analysis_history(
            db, page=1, size=10, status="error", model_name=None, inspiration_id=None
        )
        by_model = await svc.get_analysis_history(
            db, page=1, size=10, status=None, model_name="model-a", inspiration_id=None
        )

    assert page["total"] >= 2
    assert len(page["items"]) == 1  # size 生效
    assert failed["total"] >= 1
    assert all(item["error"] for item in failed["items"])
    assert [item["model_name"] for item in by_model["items"]] == ["model-a"]


async def test_history_filters_by_inspiration_and_date_range(client):
    await _insp("hd1")
    await _log("hd1")

    async with async_session() as db:
        by_insp = await svc.get_analysis_history(
            db, page=1, size=10, status=None, model_name=None, inspiration_id="hd1"
        )
        out_of_range = await svc.get_analysis_history(
            db,
            page=1,
            size=10,
            status=None,
            model_name=None,
            inspiration_id="hd1",
            start_date="2030-01-01T00:00:00",
        )

    assert by_insp["total"] == 1
    assert out_of_range["total"] == 0


async def test_model_names_and_prompt_versions(client):
    await _insp("m1")
    await _log("m1", model="model-b")
    await _log("m1", model="model-a")

    async with async_session() as db:
        names = await svc.get_history_model_names(db)
        versions = await svc.get_history_prompt_versions(db)

    assert names == sorted(set(names))
    assert "model-a" in names
    assert isinstance(versions, list)


# ── 删除类 ──


async def test_delete_logs_batch(client):
    await _insp("d1")
    first = await _log("d1")
    second = await _log("d1")

    async with async_session() as db:
        deleted = await svc.delete_analysis_logs_batch(db, [first, second])

    assert deleted == 2


async def test_delete_single_log(client):
    await _insp("d2")
    log_id = await _log("d2")

    async with async_session() as db:
        assert await svc.delete_analysis_log(db, log_id) is True
        assert await svc.delete_analysis_log(db, log_id) is False


async def test_delete_failed_logs_only_failed(client):
    await _insp("d3")
    await _log("d3")
    await _log("d3", error="失败")

    async with async_session() as db:
        deleted = await svc.delete_failed_logs(db)

    assert deleted == 1
    async with async_session() as db:
        remaining = await svc.get_analysis_history(
            db, page=1, size=10, status=None, model_name=None, inspiration_id="d3"
        )
    assert remaining["total"] == 1  # 成功那条还在


async def test_batch_retry_targets_returns_path_only_for_images(client):
    """视频重试返回路径 None（由执行器懒解析首帧），图片给真实路径。"""
    await _insp("r1")
    await _insp("r2", media_type="video")
    l1 = await _log("r1", error="失败")
    l2 = await _log("r2", error="失败")

    async with async_session() as db:
        targets = await svc.get_batch_retry_targets(db, [l1, l2])

    mapping = {t.inspiration_id: t for t in targets}
    assert mapping["r1"].file_path == "images/x/r1.jpg"
    assert mapping["r2"].file_path is None
    # 扩展字段：保留原日志的模型/Prompt 版本/apply_tags 语义
    assert mapping["r1"].model_name == "qwen3-vl:8b-instruct"
    assert mapping["r1"].prompt_version == "hash-a"
    assert mapping["r1"].apply_tags is True


async def test_batch_retry_targets_skips_trash(client):
    await _insp("r3", deleted=True)
    log_id = await _log("r3", error="失败")

    async with async_session() as db:
        assert await svc.get_batch_retry_targets(db, [log_id]) == []


async def test_failed_analysis_targets(client):
    await _insp("t1")
    await _log("t1", error="失败一")
    await _insp("t2")
    await _log("t2")

    async with async_session() as db:
        targets = await svc.get_failed_analysis_targets(db)

    ids = [t.inspiration_id for t in targets]
    assert "t1" in ids
    assert "t2" not in ids
    t1 = next(t for t in targets if t.inspiration_id == "t1")
    assert t1.model_name == "qwen3-vl:8b-instruct"
    assert t1.prompt_version == "hash-a"
    assert t1.apply_tags is True


async def test_detail_returns_none_for_unknown(client):
    async with async_session() as db:
        assert await svc.get_analysis_detail(db, 999999) is None


async def test_detail_includes_parsed_and_material(client):
    await _insp("dt1")
    log_id = await _log("dt1")

    async with async_session() as db:
        detail = await svc.get_analysis_detail(db, log_id)

    assert detail["id"] == log_id
    assert detail["inspiration_id"] == "dt1"
    assert detail["status"] == "success"
    assert detail["file_path"] == "images/x/dt1.jpg"
    assert detail["parsed_response"] is not None  # raw_response 会被解析给前端


# ── 多记录对比（多模型 × 多提示词）──


async def _structured_tag(log_id: int, name: str, category: str = "item", conf: float = 0.9) -> None:
    from app.models.inspiration import AIAnalysisTag
    from app.models.tag import Tag

    async with async_session() as db:
        tag = (await db.execute(select(Tag).where(Tag.name == name))).scalar_one_or_none()
        if tag is None:
            tag = Tag(name=name, category=category, source="ai_generated")
            db.add(tag)
            await db.flush()
        db.add(AIAnalysisTag(log_id=log_id, tag_id=tag.id, confidence=conf))
        await db.commit()


async def test_compare_requires_at_least_two(client):
    await _insp("cmp0")
    log_id = await _log("cmp0")

    async with async_session() as db:
        with pytest.raises(ValueError):
            await svc.compare_logs_batch(db, [])
        with pytest.raises(ValueError):
            await svc.compare_logs_batch(db, [log_id])


async def test_compare_rejects_cross_material(client):
    """跨素材对比没有意义（连构图都不同），必须拒绝而不是给出误导性差异。"""
    await _insp("cmp1")
    await _insp("cmp2")
    l1 = await _log("cmp1")
    l2 = await _log("cmp2")

    async with async_session() as db:
        with pytest.raises(ValueError) as exc:
            await svc.compare_logs_batch(db, [l1, l2])
    assert "同一素材" in str(exc.value)


async def test_compare_raises_when_log_missing(client):
    from app.services.ai_analysis_service import AIAnalysisNotFoundError

    await _insp("cmp3")
    log_id = await _log("cmp3")

    async with async_session() as db:
        with pytest.raises(AIAnalysisNotFoundError):
            await svc.compare_logs_batch(db, [log_id, 999999])


async def test_compare_reports_common_and_differing_tags(client):
    """共有标签与差异标签要分开：差异项还要标明出现在哪几条记录（供高亮）。"""
    await _insp("cmp4")
    l1 = await _log("cmp4", model="model-a")
    l2 = await _log("cmp4", model="model-b")
    await _structured_tag(l1, "针织开衫")
    await _structured_tag(l1, "米色")
    await _structured_tag(l2, "针织开衫")
    await _structured_tag(l2, "黑色")

    async with async_session() as db:
        result = await svc.compare_logs_batch(db, [l1, l2])

    assert result["inspiration_id"] == "cmp4"
    assert result["analyses_count"] == 2
    assert result["tag_diff"]["common"] == ["针织开衫"]
    differing = {d["name"]: d["log_ids"] for d in result["tag_diff"]["differing"]}
    assert differing["米色"] == [l1]
    assert differing["黑色"] == [l2]
    # 并排顺序与传入一致
    assert [a["id"] for a in result["analyses"]] == [l1, l2]
    assert len(result["time_comparison"]) == 2


async def test_compare_with_failed_log_has_no_tag_diff(client):
    """有一条失败时不算差异（成功记录不足 2 条 → tag_diff 为 None）。"""
    await _insp("cmp5")
    l1 = await _log("cmp5")
    l2 = await _log("cmp5", error="失败")
    await _structured_tag(l1, "针织开衫")

    async with async_session() as db:
        result = await svc.compare_logs_batch(db, [l1, l2])

    assert result["tag_diff"] is None
    assert {a["status"] for a in result["analyses"]} == {"success", "error"}


# ── 把历史标签应用到素材 ──


async def test_apply_analysis_overwrites_ai_tags_keeps_manual(client):
    """应用 = 覆盖 AI 标签、保留手动标签（手动是人的判断，不能被模型结果冲掉）。"""
    from app.models.tag import InspirationTag, Tag

    await _insp("ap1")
    log_id = await _log("ap1")
    await _structured_tag(log_id, "旧AI标签")
    await _structured_tag(log_id, "针织开衫")

    async with async_session() as db:
        manual = Tag(name="人工标签", category="item", source="manual")
        db.add(manual)
        await db.flush()
        db.add(
            InspirationTag(
                inspiration_id="ap1", tag_id=manual.id, confidence=1.0, source="manual"
            )
        )
        stale = Tag(name="陈旧AI标签", category="item", source="ai_generated")
        db.add(stale)
        await db.flush()
        db.add(
            InspirationTag(
                inspiration_id="ap1", tag_id=stale.id, confidence=0.9, source="ai_generated"
            )
        )
        await db.commit()

    async with async_session() as db:
        result = await svc.apply_analysis_to_material(db, log_id)

    assert result["applied"] == 2
    async with async_session() as db:
        rows = (
            await db.execute(
                select(InspirationTag.source, Tag.name)
                .join(Tag, Tag.id == InspirationTag.tag_id)
                .where(InspirationTag.inspiration_id == "ap1")
            )
        ).all()
    names = {name for _src, name in rows}
    assert "人工标签" in names          # 手动保留
    assert "针织开衫" in names          # 快照写入
    assert "陈旧AI标签" not in names     # 旧 AI 标签被清掉


async def test_apply_analysis_rejects_failed_log(client):
    await _insp("ap2")
    log_id = await _log("ap2", error="失败")

    async with async_session() as db:
        with pytest.raises(ValueError) as exc:
            await svc.apply_analysis_to_material(db, log_id)
    assert "失败" in str(exc.value)


async def test_apply_analysis_rejects_quality_log(client):
    await _insp("ap3")
    log_id = await _log("ap3", log_type="quality_check")

    async with async_session() as db:
        with pytest.raises(ValueError) as exc:
            await svc.apply_analysis_to_material(db, log_id)
    assert "标签分析" in str(exc.value)


async def test_apply_analysis_rejects_trashed_material(client):
    await _insp("ap4", deleted=True)
    log_id = await _log("ap4")
    await _structured_tag(log_id, "标签X")

    async with async_session() as db:
        with pytest.raises(ValueError) as exc:
            await svc.apply_analysis_to_material(db, log_id)
    assert "垃圾桶" in str(exc.value)


async def test_apply_analysis_rejects_empty_tags(client):
    await _insp("ap5")
    async with async_session() as db:
        log = AIAnalysisLog(
            inspiration_id="ap5", model_name="m", log_type="analysis", raw_response=None
        )
        db.add(log)
        await db.commit()
        log_id = log.id

    async with async_session() as db:
        with pytest.raises(ValueError) as exc:
            await svc.apply_analysis_to_material(db, log_id)
    assert "没有提取到" in str(exc.value)


async def test_apply_analysis_missing_log(client):
    from app.services.ai_analysis_service import AIAnalysisNotFoundError

    async with async_session() as db:
        with pytest.raises(AIAnalysisNotFoundError):
            await svc.apply_analysis_to_material(db, 999999)


async def test_preview_map_batch(client):
    await _insp("pm1")
    async with async_session() as db:
        mapping = await svc.get_inspiration_preview_map(db, ["pm1", "不存在"])
    assert mapping["pm1"]["file_path"] == "images/x/pm1.jpg"
    assert "不存在" not in mapping
    async with async_session() as db:
        assert await svc.get_inspiration_preview_map(db, []) == {}


# ── P1/P2 回归：apply_tags 口径 / 取消/暂停 inflight / 重试上下文 / 对比 / 应用 ──


async def test_apply_tags_false_log_not_counted_as_analyzed(client):
    """组合分析 apply_tags=False 的日志不能算「素材已分析」（P1-2 回归）。"""
    await _insp("at1")
    await _log("at1", apply_tags=False)

    async with async_session() as db:
        stats = await svc.get_analysis_queue_stats(db)
    assert stats["total"] == 1
    assert stats["analyzed"] == 1  # 有过日志（attempted）
    assert stats["unanalyzed"] == 1  # 但未正式应用标签 → 仍算未分析

    async with async_session() as db:
        assert "at1" in await svc.get_unanalyzed_ids(db)

    # 再有一条 apply_tags=True（默认）的成功日志才算已分析
    await _log("at1")
    async with async_session() as db:
        stats2 = await svc.get_analysis_queue_stats(db)
        assert stats2["unanalyzed"] == 0
    assert await svc.get_unanalyzed_ids(db) == []


def test_analysis_status_ignores_comparison_only_logs():
    """序列化 analysis_status 与列表筛选/队列口径一致：只看已应用日志。"""
    from types import SimpleNamespace

    from app.schemas.inspiration import analysis_status_from_logs

    comparison_ok = SimpleNamespace(
        id=1, log_type="analysis", apply_tags=False, error=None
    )
    comparison_err = SimpleNamespace(
        id=2, log_type="analysis", apply_tags=False, error="模型超时"
    )
    applied_ok = SimpleNamespace(
        id=3, log_type="analysis", apply_tags=True, error=None
    )
    applied_err = SimpleNamespace(
        id=4, log_type="analysis", apply_tags=True, error="模型超时"
    )

    assert analysis_status_from_logs([]) == "none"
    assert analysis_status_from_logs([comparison_ok]) == "none"
    assert analysis_status_from_logs([comparison_err]) == "none"
    assert analysis_status_from_logs([applied_err]) == "error"
    # 已有任意一次已应用成功，后续失败重试不回退成 error（与列表 done 筛选一致）
    assert analysis_status_from_logs([applied_ok, applied_err]) == "done"


async def test_legacy_null_apply_tags_counts_as_applied(client):
    """旧数据 apply_tags 为 NULL 时按已应用兼容（不能把历史素材全变未分析）。"""
    from sqlalchemy import update

    await _insp("at-null")
    log_id = await _log("at-null")
    async with async_session() as db:
        await db.execute(
            update(AIAnalysisLog)
            .where(AIAnalysisLog.id == log_id)
            .values(apply_tags=None)
        )
        await db.commit()
    async with async_session() as db:
        stats = await svc.get_analysis_queue_stats(db)
    assert stats["unanalyzed"] == 0


async def test_inflight_analysis_ids_includes_paused(client):
    """暂停中的任务仍占用素材（重试/批量调度不得重复认领）。"""
    from app.models.task import TaskQueue

    await _insp("pi1")
    async with async_session() as db:
        db.add(
            TaskQueue(
                type="batch_analyze",
                status="paused",
                progress=0,
                total=1,
                done=0,
                result={"inspiration_ids": ["pi1"]},
            )
        )
        await db.commit()
    async with async_session() as db:
        assert "pi1" in await svc.get_inflight_analysis_ids(db)
        assert "pi1" not in await svc.get_unanalyzed_ids(db)


async def test_empty_error_is_not_failure(client):
    """error="" 不算失败（统一 error 空串规范后的历史数据兼容）。"""
    await _insp("ee1")
    log_id = await _log("ee1", error="")

    async with async_session() as db:
        assert await svc.get_failed_analysis_targets(db) == []
        stats = await svc.get_analysis_queue_stats(db)
        assert stats["failed"] == 0
        failed_page = await svc.get_analysis_history(
            db, page=1, size=10, status="error", model_name=None, inspiration_id=None
        )
        success_page = await svc.get_analysis_history(
            db, page=1, size=10, status="success", model_name=None, inspiration_id=None
        )
    assert failed_page["total"] == 0
    assert success_page["total"] == 1
    assert success_page["items"][0]["id"] == log_id


async def test_failed_targets_carry_combination_context(client):
    """失败重试目标保留原日志的模型 / Prompt 版本 / apply_tags 语义。"""
    await _insp("ct1")
    await _log(
        "ct1",
        error="组合失败",
        model="model-a",
        prompt_hash="deadbeef",
        apply_tags=False,
    )
    async with async_session() as db:
        targets = await svc.get_failed_analysis_targets(db)
    assert len(targets) == 1
    t = targets[0]
    assert t.inspiration_id == "ct1"
    assert t.model_name == "model-a"
    assert t.prompt_version == "deadbeef"
    assert t.apply_tags is False


async def test_batch_retry_targets_exclude_quality_logs(client):
    await _insp("rq1")
    log_id = await _log("rq1", error="审核失败", log_type="quality_check")
    async with async_session() as db:
        assert await svc.get_batch_retry_targets(db, [log_id]) == []


async def test_delete_logs_limited_to_analysis_logs(client):
    """删除日志接口不得误删质量审核日志。"""
    await _insp("dl1")
    analysis_id = await _log("dl1")
    quality_id = await _log("dl1", log_type="quality_check")

    async with async_session() as db:
        deleted = await svc.delete_analysis_logs_batch(db, [analysis_id, quality_id])
        assert deleted == 1
        assert await svc.delete_analysis_log(db, quality_id) is False
        assert await svc.delete_analysis_log(db, analysis_id) is False
    async with async_session() as db:
        remaining = (
            await db.execute(
                select(AIAnalysisLog.id).where(AIAnalysisLog.id == quality_id)
            )
        ).scalar_one_or_none()
    assert remaining == quality_id


async def test_history_ordering_has_id_tie_breaker(client):
    """同一时间/同一耗时的多条日志按 id 做稳定 tie-breaker，翻页不重复/不漏。"""
    await _insp("ord1")
    same_time = datetime(2026, 1, 1, 12, 0, 0)
    ids: list[int] = []
    async with async_session() as db:
        for _ in range(3):
            log = AIAnalysisLog(
                inspiration_id="ord1",
                model_name="m",
                log_type="analysis",
                processing_time_ms=100,
                created_at=same_time,
            )
            db.add(log)
            await db.flush()
            ids.append(log.id)
        await db.commit()

    async with async_session() as db:
        default_page = await svc.get_analysis_history(
            db, page=1, size=10, status=None, model_name=None, inspiration_id="ord1"
        )
        asc_page = await svc.get_analysis_history(
            db,
            page=1,
            size=10,
            status=None,
            model_name=None,
            inspiration_id="ord1",
            sort_by="time_asc",
        )
        desc_page = await svc.get_analysis_history(
            db,
            page=1,
            size=10,
            status=None,
            model_name=None,
            inspiration_id="ord1",
            sort_by="time_desc",
        )

    assert [it["id"] for it in default_page["items"]] == sorted(ids, reverse=True)
    assert [it["id"] for it in asc_page["items"]] == sorted(ids)
    assert [it["id"] for it in desc_page["items"]] == sorted(ids, reverse=True)


async def test_analysis_comparison_skips_failed_logs_and_sorts(client):
    """tag_diff 只用成功日志（error 为空且至少 2 条）；失败日志夹在中间也不影响。"""
    await _insp("cmpf")
    l1 = await _log("cmpf", model="model-a")
    l2 = await _log("cmpf", model="model-b", error="失败")
    l3 = await _log("cmpf", model="model-c")
    await _structured_tag(l1, "针织开衫")
    await _structured_tag(l3, "针织开衫")
    await _structured_tag(l3, "黑色")
    # 失败日志即使带快照也不能进入差异计算
    await _structured_tag(l2, "错误标签")
    async with async_session() as db:
        result = await svc.get_analysis_comparison(db, "cmpf")

    assert result["analyses_count"] == 3
    assert result["tag_diff"]["first_analysis_id"] == l1
    assert result["tag_diff"]["last_analysis_id"] == l3
    assert result["tag_diff"]["added"] == ["黑色"]
    assert result["tag_diff"]["common"] == ["针织开衫"]
    assert "错误标签" not in result["tag_diff"]["added"]


async def test_analysis_comparison_needs_two_success_logs(client):
    await _insp("cmp1s")
    l1 = await _log("cmp1s")
    await _log("cmp1s", error="失败")
    await _structured_tag(l1, "针织开衫")
    async with async_session() as db:
        result = await svc.get_analysis_comparison(db, "cmp1s")
    assert result["tag_diff"] is None


async def test_analysis_log_records_prompt_id_and_name(client):
    """分析日志写入实际使用的提示词模板 id 与名称快照（旧日志可为 NULL）。"""
    from app.services import model_prompt
    from app.services.ai_service import analyze as az

    await _insp("plog1")
    record = await model_prompt.create_prompt("日志模板", content="模板正文")
    async with async_session() as db:
        ok = await az._write_analysis_log(
            db,
            "plog1",
            "模板正文",
            '{"style": ["法式"]}',
            None,
            10,
            [],
            model_name="m",
        )
        assert ok is True

    async with async_session() as db:
        log = (
            await db.execute(
                select(AIAnalysisLog)
                .where(AIAnalysisLog.inspiration_id == "plog1")
                .order_by(AIAnalysisLog.id.desc())
                .limit(1)
            )
        ).scalar_one()
    assert log.prompt_id == record["id"]
    assert log.prompt_name == "日志模板"
    assert log.prompt_version == model_prompt.prompt_version("模板正文")


async def test_analysis_log_uses_context_prompt_metadata(client):
    """组合分析执行器通过 contextvar 传入模板 id/名称时，离线查库也能准确落库。"""
    from app.services.ai_service import analyze as az

    await _insp("plog2")
    token = az.set_analysis_prompt_metadata(88, "组合模板")
    try:
        async with async_session() as db:
            ok = await az._write_analysis_log(
                db,
                "plog2",
                "任意上下文提示词",
                '{"style": ["法式"]}',
                None,
                10,
                [],
                model_name="m",
            )
            assert ok is True
    finally:
        az.reset_analysis_prompt_metadata(token)
    async with async_session() as db:
        log = (
            await db.execute(
                select(AIAnalysisLog)
                .where(AIAnalysisLog.inspiration_id == "plog2")
                .order_by(AIAnalysisLog.id.desc())
                .limit(1)
            )
        ).scalar_one()
    assert log.prompt_id == 88
    assert log.prompt_name == "组合模板"


async def test_history_prompt_name_fields_and_filter(client):
    """历史接口返回 prompt_id/prompt_name，并支持按名称筛选及名称下拉计数。"""
    await _insp("pname1")
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id="pname1",
                model_name="m",
                log_type="analysis",
                prompt_version="hash-a",
                prompt_id=3,
                prompt_name="模板 A",
                raw_response='{"style": ["法式"]}',
            )
        )
        await db.commit()

    async with async_session() as db:
        page = await svc.get_analysis_history(
            db,
            page=1,
            size=10,
            status=None,
            model_name=None,
            inspiration_id=None,
            prompt_name="模板 A",
        )
        names = await svc.get_history_prompt_names(db)
    assert page["total"] == 1
    item = page["items"][0]
    assert item["prompt_id"] == 3
    assert item["prompt_name"] == "模板 A"
    assert names == [{"prompt_name": "模板 A", "count": 1}]


async def test_history_prompt_names_includes_legacy_logs(client):
    """旧日志 prompt_name 为空时按 prompt_version 反查名称，下拉计数与列表一致。"""
    from app.services import model_prompt

    legacy_prompt = "旧模板正文"
    record = await model_prompt.create_prompt("旧模板", content=legacy_prompt)
    legacy_hash = model_prompt.prompt_version(legacy_prompt)
    await _insp("pold1")
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id="pold1",
                model_name="m",
                log_type="analysis",
                prompt_version=legacy_hash,
                prompt_name=None,
                raw_response='{"style": ["法式"]}',
            )
        )
        await db.commit()

    async with async_session() as db:
        page = await svc.get_analysis_history(
            db,
            page=1,
            size=10,
            status=None,
            model_name=None,
            inspiration_id=None,
            prompt_name="旧模板",
        )
        names = await svc.get_history_prompt_names(db)
    assert page["total"] == 1
    assert page["items"][0]["prompt_name"] == "旧模板"
    assert page["items"][0]["prompt_id"] is None
    assert names == [{"prompt_name": "旧模板", "count": 1}]
    assert record["id"] > 0


async def test_comparison_includes_prompt_text_for_current_and_versions(client):
    """对比接口按 prompt_version 还原提示词原文；找不到时返回 None，不冒充当前 Prompt。"""
    from app.services import model_prompt
    from app.services.model_prompt import prompt_version as pv

    current = "当前分析的提示词"
    old = "历史保存的提示词"
    await model_prompt.create_prompt("当前模板", content=current)
    await model_prompt.create_prompt("历史模板", content=old)

    await _insp("cmpp")
    l1 = await _log("cmpp", model="m", prompt_hash=pv(current))
    l2 = await _log("cmpp", model="m", prompt_hash=pv(old))
    l3 = await _log("cmpp", model="m", prompt_hash="deadbeef", error="失败")

    async with async_session() as db:
        single = await svc.get_analysis_comparison(db, "cmpp")
        batch = await svc.compare_logs_batch(db, [l1, l2])

    texts = {item["id"]: item["prompt_text"] for item in single["analyses"]}
    assert texts[l1] == current
    assert texts[l2] == old
    assert texts[l3] is None
    assert [item["prompt_text"] for item in batch["analyses"]] == [current, old]


async def test_comparison_caches_prompt_text_per_version(client, monkeypatch):
    """一次对比请求中相同 prompt_version 只解析一次，避免重复查提示词库。"""
    await _insp("cmpsame")
    l1 = await _log("cmpsame", model="m", prompt_hash="samehash")
    l2 = await _log("cmpsame", model="m", prompt_hash="samehash")

    from app.services import analysis_history_service as history_svc

    calls: list[str | None] = []
    original = history_svc._resolve_prompt_text

    def spy(version: str | None) -> str | None:
        calls.append(version)
        return original(version)

    monkeypatch.setattr(history_svc, "_resolve_prompt_text", spy)

    async with async_session() as db:
        single = await svc.get_analysis_comparison(db, "cmpsame")
        assert [item["prompt_text"] for item in single["analyses"]] == [None, None]
        assert calls == ["samehash"]
        calls.clear()
        batch = await svc.compare_logs_batch(db, [l1, l2])
        assert [item["prompt_text"] for item in batch["analyses"]] == [None, None]
        assert calls == ["samehash"]


async def test_compare_batch_dedupes_and_rejects_bool_deleted(client):
    """compare-batch 去重 log_ids、拒绝 bool，并拒绝已删除素材。"""
    await _insp("cmb1")
    l1 = await _log("cmb1")
    l2 = await _log("cmb1")
    await _structured_tag(l1, "A")
    await _structured_tag(l2, "A")

    async with async_session() as db:
        deduped = await svc.compare_logs_batch(db, [l1, l1, l2])
        assert deduped["analyses_count"] == 2
        with pytest.raises(ValueError) as exc:
            await svc.compare_logs_batch(db, [True, l2])
        assert "整数" in str(exc.value)
        with pytest.raises(ValueError) as exc2:
            await svc.compare_logs_batch(db, [l1, l1])
        assert "不同" in str(exc2.value)

    await _insp("cmb-trash", deleted=True)
    t1 = await _log("cmb-trash")
    t2 = await _log("cmb-trash")
    async with async_session() as db:
        with pytest.raises(ValueError) as exc3:
            await svc.compare_logs_batch(db, [t1, t2])
    assert "垃圾桶" in str(exc3.value)


async def test_apply_restores_dominant_colors_and_enqueues_vector(client, monkeypatch):
    """P2：apply 写标签后按 raw_response 恢复主色调，并登记文本向量重建。"""
    await _insp("apv1")
    from app.models.tag import Tag

    async with async_session() as db:
        db.add(Tag(name="针织开衫", category="item_type", source="ai_generated"))
        await db.commit()
    raw = json.dumps(
        {
            "items": [{"type": "针织开衫"}],
            "dominant_colors": ["#123456 // 主色", "（忽略）"],
        },
        ensure_ascii=False,
    )
    async with async_session() as db:
        log = AIAnalysisLog(
            inspiration_id="apv1",
            model_name="m",
            log_type="analysis",
            raw_response=raw,
            processing_time_ms=10,
        )
        db.add(log)
        await db.commit()
        log_id = log.id

    from app.services.task_runners import vector_backfill

    enqueued: list[list[str]] = []

    async def _fake_enqueue(db, ids):
        enqueued.append(list(ids))
        return None

    monkeypatch.setattr(vector_backfill, "enqueue_vector_backfills", _fake_enqueue)

    async with async_session() as db:
        result = await svc.apply_analysis_to_material(db, log_id)
    assert result["applied"] == 1
    assert enqueued == [["apv1"]]
    async with async_session() as db:
        insp = await db.get(Inspiration, "apv1")
    assert json.loads(insp.dominant_colors) == ["#123456"]


async def test_apply_vector_enqueue_failure_is_ignored(client, monkeypatch):
    """向量登记失败仅警告，不影响标签应用结果。"""
    await _insp("apv2")
    log_id = await _log("apv2")
    await _structured_tag(log_id, "针织开衫")

    from app.services.task_runners import vector_backfill

    async def _boom(db, ids):
        raise RuntimeError("vector queue down")

    monkeypatch.setattr(vector_backfill, "enqueue_vector_backfills", _boom)
    async with async_session() as db:
        result = await svc.apply_analysis_to_material(db, log_id)
    assert result["applied"] == 1
    async with async_session() as db:
        from app.models.tag import InspirationTag

        links = (
            await db.execute(
                select(InspirationTag).where(
                    InspirationTag.inspiration_id == "apv2"
                )
            )
        ).scalars().all()
    assert len(links) == 1


async def test_apply_color_failure_does_not_rollback_tags(client, monkeypatch):
    """主色调恢复失败（异常）只忽略，标签写入照常提交。"""
    await _insp("apv3")
    from app.models.tag import Tag

    async with async_session() as db:
        db.add(Tag(name="针织开衫", category="item_type", source="ai_generated"))
        await db.commit()
    raw = json.dumps(
        {
            "items": [{"type": "针织开衫"}],
            "dominant_colors": ["#123456"],
        },
        ensure_ascii=False,
    )
    async with async_session() as db:
        log = AIAnalysisLog(
            inspiration_id="apv3",
            model_name="m",
            log_type="analysis",
            raw_response=raw,
            processing_time_ms=10,
        )
        db.add(log)
        await db.commit()
        log_id = log.id

    from app.services.ai_service import analyze as az

    async def _color_boom(db, insp_id, tags_data):
        raise RuntimeError("主色调写入爆炸")

    monkeypatch.setattr(az, "_update_dominant_colors", _color_boom)
    async with async_session() as db:
        result = await svc.apply_analysis_to_material(db, log_id)
    assert result["applied"] == 1
    async with async_session() as db:
        from app.models.tag import InspirationTag

        links = (
            await db.execute(
                select(InspirationTag).where(
                    InspirationTag.inspiration_id == "apv3"
                )
            )
        ).scalars().all()
    assert len(links) == 1


async def test_apply_log_marks_comparison_log_as_applied(client):
    """手动应用组合分析日志后，该日志应记为已应用，素材离开未分析口径。"""
    await _insp("ap-mark")
    log_id = await _log("ap-mark", apply_tags=False)
    await _structured_tag(log_id, "AP Mark 标签")

    async with async_session() as db:
        result = await svc.apply_analysis_to_material(db, log_id)
    assert result["applied"] == 1

    async with async_session() as db:
        log = await db.get(AIAnalysisLog, log_id)
        assert log.apply_tags is True
        assert await svc.get_unanalyzed_ids(db) == []


async def test_apply_log_does_not_resurrect_deleted_tags(client):
    """历史日志引用的标签已删除时，应用不得把它重新创建出来。"""
    await _insp("ap-deleted")
    log_id = await _log(
        "ap-deleted",
        raw=json.dumps({"style": ["已删除的 AP 标签"]}, ensure_ascii=False),
    )
    await _structured_tag(log_id, "已删除的 AP 标签")

    from app.models.tag import Tag

    async with async_session() as db:
        tag = (
            await db.execute(select(Tag).where(Tag.name == "已删除的 AP 标签"))
        ).scalar_one()
        await db.delete(tag)
        await db.commit()

    async with async_session() as db:
        with pytest.raises(ValueError) as exc:
            await svc.apply_analysis_to_material(db, log_id)
        assert "没有提取到" in str(exc.value)

    async with async_session() as db:
        assert (
            await db.execute(select(Tag).where(Tag.name == "已删除的 AP 标签"))
        ).scalar_one_or_none() is None


def test_parse_frame_details_tolerates_dirty_payload():
    """帧级快照解析对损坏 JSON/脏帧/脏标签容错，不抛异常。"""
    assert svc.parse_frame_details(None) is None
    assert svc.parse_frame_details("not json") is None
    assert svc.parse_frame_details('{"frames": []}') is None
    parsed = svc.parse_frame_details(json.dumps({
        "version": 1,
        "duration_seconds": "bad",
        "frames": [
            {"frame_index": 1, "success": True, "tags": [{"name": "针织开衫", "category": "item_type", "confidence": 0.9234}]},
            {"frame_index": "bad"},
        ],
    }))
    assert parsed is not None
    assert parsed["duration_seconds"] is None
    assert len(parsed["frames"]) == 1
    assert parsed["frames"][0]["tags"][0]["confidence"] == 0.9234


async def test_latest_video_frame_snapshot_uses_latest_applied_success():
    """关键帧条带使用的快照取最近一次已应用的成功日志，排除失败与组合分析日志。"""
    await _insp("v-snap", media_type="video")
    snap1 = json.dumps({
        "version": 1,
        "duration_seconds": 10.0,
        "frames": [{"frame_index": 1, "frame_name": "frame_001.jpg", "success": True, "tags": []}],
    })
    snap2 = json.dumps({
        "version": 1,
        "duration_seconds": 12.0,
        "frames": [
            {"frame_index": 1, "frame_name": "frame_001.jpg", "success": True, "tags": [{"name": "极简", "category": "style", "confidence": 0.9}]},
            {"frame_index": 2, "frame_name": "frame_002.jpg", "success": False, "error": "超时", "tags": []},
        ],
    })
    async with async_session() as db:
        for raw in (snap1, snap2):
            db.add(AIAnalysisLog(
                inspiration_id="v-snap",
                model_name="m",
                log_type="analysis",
                apply_tags=True,
                frame_details=raw,
            ))
        await db.commit()
    # 更晚的失败日志 / 组合分析日志都不能覆盖已应用成功快照
    await _log("v-snap", error="最新失败", frame_details=snap1)
    await _log("v-snap", apply_tags=False, frame_details=snap1)

    async with async_session() as db:
        latest = await svc.get_latest_video_frame_snapshot(db, "v-snap")

    assert latest is not None
    assert latest["duration_seconds"] == 12.0
    assert latest["frame_count"] == 2
    assert latest["success_count"] == 1
    assert latest["failed_count"] == 1
    assert latest["frames"][0]["tags"][0]["name"] == "极简"
