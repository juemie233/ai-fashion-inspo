"""组合分析结果对比/推荐/预览/批量应用/回滚的单元与集成测试。

对应规格：``docs/features/组合分析结果推荐与批量应用.md``。

覆盖范围：
- 纯函数：指标聚合、Jaccard 一致性、权重/归一化/排序/推荐、组合标签解析、
  combo_key 解析与请求模型校验（不碰数据库）；
- ``get_task_comparison``：分组指标、material_count、推荐、latest_apply 状态归一
  与 can_rollback；
- ``get_apply_preview``：applicable / skipped_no_log / skipped_deleted /
  existing AI tags / sample（≤20）与错误态；
- ``create_apply_for_task``：建批次 + apply_analysis 任务、重复提交 409、无成功
  日志 400、失败回滚；
- ``create_rollback_for_batch``：建回滚任务、无快照/已回滚/回滚中 409、失败后可重试。
"""

import json

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.database import async_session
from app.models.inspiration import (
    AIAnalysisLog,
    AIAnalysisTag,
    AnalysisApplyBatch,
    Inspiration,
)
from app.models.tag import InspirationTag, Tag
from app.models.task import TaskQueue
from app.schemas.ai_analysis import (
    ApplyPreviewOut,
    ApplyTaskCreatedOut,
    RollbackTaskCreatedOut,
    TaskCompareApplyIn,
    TaskComparisonOut,
)
from app.services import ai_analysis_review as review
from app.services import ai_analysis_review_metrics as review_metrics
from app.services.ai_service.analyze import _prompt_version
from app.utils.time import utcnow

MODEL_A = "qwen3-vl:8b"
MODEL_B = "qwen3-vl:4b"
PROMPT_A = "提示词 A：提取穿搭标签"
PROMPT_B = "提示词 B：提取穿搭标签"
VERSION_A = _prompt_version(PROMPT_A)
VERSION_B = _prompt_version(PROMPT_B)
COMBO_A_KEY = f"{MODEL_A}|{VERSION_A}"
COMBO_B_KEY = f"{MODEL_B}|{VERSION_B}"

# 任务固化的组合：A = 显式保存版本（Prompt 文本固化），B = 默认提示词（prompt=None）
TASK_COMBOS = [
    {"model": MODEL_A, "prompt": PROMPT_A, "prompt_label": "版本 #1", "prompt_id": 1},
    {"model": MODEL_B, "prompt": None, "prompt_label": "当前默认提示词", "prompt_id": 0},
]

SNAPSHOT_JSON = json.dumps(
    [
        {
            "inspiration_id": "mat-1",
            "log_id": 1,
            "tags": [{"tag_id": 1, "confidence": 0.9}],
            "dominant_colors": "[]",
        },
        {
            "inspiration_id": "mat-2",
            "log_id": 2,
            "tags": [],
            "dominant_colors": None,
        },
    ],
    ensure_ascii=False,
)


@pytest.fixture(autouse=True)
def _patch_current_prompt(monkeypatch):
    """固定「模型当前 Prompt」，避免测试依赖本机 prompt_configs.json。"""
    prompts = {MODEL_A: PROMPT_A, MODEL_B: PROMPT_B}
    monkeypatch.setattr(
        review_metrics,
        "get_model_prompt",
        lambda model: prompts.get(model, PROMPT_A),
    )


# ── 数据库造数辅助 ──


async def _add_material(
    db,
    inspiration_id: str,
    *,
    deleted: bool = False,
    thumbnail_path: str | None = None,
    source_author: str | None = None,
) -> str:
    """插入一条素材（deleted=True 时三字段同真：垃圾桶）。"""
    now = utcnow()
    db.add(
        Inspiration(
            id=inspiration_id,
            source_type="douyin",
            file_path=f"images/x/{inspiration_id}.jpg",
            media_type="image",
            quality_status="approved",
            thumbnail_path=thumbnail_path,
            source_author=source_author,
            deleted_at=now if deleted else None,
            trash_reason="其他" if deleted else None,
            trash_source="manual" if deleted else None,
        )
    )
    await db.flush()
    return inspiration_id


async def _get_or_create_tag(db, name: str, category: str = "item_type") -> Tag:
    """按名称取标签，不存在则创建（source=ai_generated）。"""
    tag = (await db.execute(select(Tag).where(Tag.name == name))).scalar_one_or_none()
    if tag is None:
        tag = Tag(name=name, category=category, source="ai_generated")
        db.add(tag)
        await db.flush()
    return tag


async def _add_log(
    db,
    *,
    inspiration_id: str,
    model_name: str,
    prompt_version: str,
    task_id: int | None = None,
    error: str | None = None,
    processing_time_ms: int | None = 1000,
    tags: list[tuple[str, str, float]] | None = None,
) -> int:
    """插入一条分析日志（可带标签快照），返回日志 id。"""
    log = AIAnalysisLog(
        inspiration_id=inspiration_id,
        task_id=task_id,
        model_name=model_name,
        log_type="analysis",
        prompt_version=prompt_version,
        processing_time_ms=processing_time_ms,
        error=error,
        apply_tags=False,
    )
    db.add(log)
    await db.flush()
    for name, category, confidence in tags or []:
        tag = await _get_or_create_tag(db, name, category)
        db.add(AIAnalysisTag(log_id=log.id, tag_id=tag.id, confidence=confidence))
    await db.flush()
    return log.id


async def _add_multi_task(
    db,
    *,
    status: str = "success",
    total: int = 8,
    combos: list[dict] | None = None,
    task_type: str = "multi_analyze",
) -> TaskQueue:
    """插入一条组合分析任务。"""
    task = TaskQueue(
        type=task_type,
        status=status,
        priority=0,
        progress=100 if status in review.TERMINAL_TASK_STATUSES else 50,
        total=total,
        done=total if status in review.TERMINAL_TASK_STATUSES else 0,
        result={
            "mode": "multi",
            "inspiration_ids": [],
            "apply_tags": False,
            "combinations": TASK_COMBOS if combos is None else combos,
        },
    )
    db.add(task)
    await db.flush()
    return task


async def _add_apply_task(
    db,
    *,
    status: str = "pending",
    total: int = 2,
    mode: str = "apply",
    batch_id: int = 0,
) -> TaskQueue:
    """插入一条 apply_analysis 任务（用于 latest_apply / 回滚校验）。"""
    task = TaskQueue(
        type="apply_analysis",
        status=status,
        priority=0,
        progress=100 if status in review.TERMINAL_TASK_STATUSES else 0,
        total=total,
        done=total if status in review.TERMINAL_TASK_STATUSES else 0,
        result={"batch_id": batch_id, "mode": mode},
        max_retries=0,
    )
    db.add(task)
    await db.flush()
    return task


async def _add_batch(
    db,
    *,
    source_task_id: int,
    status: str = "success",
    applied_count: int = 2,
    failed_count: int = 0,
    skipped_count: int = 2,
    snapshot: str | None = SNAPSHOT_JSON,
    apply_task_id: int | None = None,
    rollback_task_id: int | None = None,
    rolled_back_at=None,
    finished_at=None,
) -> AnalysisApplyBatch:
    """插入一条应用批次记录。"""
    batch = AnalysisApplyBatch(
        source_task_id=source_task_id,
        apply_task_id=apply_task_id,
        rollback_task_id=rollback_task_id,
        combo_key=COMBO_A_KEY,
        model_name=MODEL_A,
        prompt_label="版本 #1",
        status=status,
        applied_count=applied_count,
        failed_count=failed_count,
        skipped_count=skipped_count,
        snapshot=snapshot,
        created_at=utcnow(),
        finished_at=finished_at,
        rolled_back_at=rolled_back_at,
    )
    db.add(batch)
    await db.flush()
    # 让关联的 apply/rollback 任务 payload 归属到真实批次（模拟 create_apply_analysis_task
    # 的落库行为；服务层按 type + payload.batch_id/mode 校验任务归属，防 id 复用误关联）
    for task_id, mode in ((apply_task_id, "apply"), (rollback_task_id, "rollback")):
        if task_id is None:
            continue
        task = await db.get(TaskQueue, task_id)
        if task is not None and task.type == "apply_analysis":
            task.result = {**(task.result or {}), "batch_id": batch.id, "mode": mode}
    await db.flush()
    return batch


async def _link_tag(
    db,
    inspiration_id: str,
    tag_id: int,
    *,
    source: str = "ai_generated",
    confidence: float = 0.8,
) -> None:
    """给素材关联标签（source 区分 AI / 手动）。"""
    db.add(
        InspirationTag(
            inspiration_id=inspiration_id,
            tag_id=tag_id,
            confidence=confidence,
            source=source,
        )
    )
    await db.flush()


def _assert_preview_balance(preview: dict) -> None:
    """预览计数应满足：applicable + 无日志 + 失败 + 已删除 + 无标签 = material_count。"""
    total = (
        preview["applicable_count"]
        + preview["skipped_no_log_count"]
        + preview["skipped_failed_count"]
        + preview["skipped_deleted_count"]
        + preview["skipped_no_tags_count"]
    )
    assert total == preview["material_count"], preview


async def _seed_world() -> int:
    """种一个 2 组合 × 4 素材的已完成组合任务，返回 task id。

    组合 A：mat-1 成功（2 标签）、mat-2 成功（1 标签）、mat-3 失败、mat-4 无日志；
    组合 B：mat-1 成功（2 标签）、mat-2 成功（2 标签）、mat-3 失败、mat-4 无日志。
    total=8、组合数=2 → material_count=4。
    """
    async with async_session() as db:
        for iid in ("mat-1", "mat-2", "mat-3", "mat-4"):
            await _add_material(
                db,
                iid,
                thumbnail_path=f"thumbs/{iid}.jpg",
                source_author=f"作者{iid[-1]}",
            )
        task = await _add_multi_task(db)
        # 组合 A
        await _add_log(
            db,
            inspiration_id="mat-1",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            processing_time_ms=1000,
            tags=[("黑色连衣裙", "item_type", 0.9), ("通勤风", "style", 0.8)],
        )
        await _add_log(
            db,
            inspiration_id="mat-2",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            processing_time_ms=3000,
            tags=[("黑色连衣裙", "item_type", 0.7)],
        )
        await _add_log(
            db,
            inspiration_id="mat-3",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            error="Ollama 超时",
            processing_time_ms=0,
        )
        # 组合 B
        await _add_log(
            db,
            inspiration_id="mat-1",
            model_name=MODEL_B,
            prompt_version=VERSION_B,
            task_id=task.id,
            processing_time_ms=2000,
            tags=[("黑色连衣裙", "item_type", 0.6), ("通勤风", "style", 0.6)],
        )
        await _add_log(
            db,
            inspiration_id="mat-2",
            model_name=MODEL_B,
            prompt_version=VERSION_B,
            task_id=task.id,
            processing_time_ms=4000,
            tags=[("通勤风", "style", 0.5), ("高腰", "fit", 0.5)],
        )
        await _add_log(
            db,
            inspiration_id="mat-3",
            model_name=MODEL_B,
            prompt_version=VERSION_B,
            task_id=task.id,
            error="模型未安装",
        )
        await db.commit()
        return task.id


# ══════════════════════════════════════════════════════════════════════
# 一、纯函数：指标 / 一致性 / 评分 / 排序 / 标签解析 / combo_key 校验
# ══════════════════════════════════════════════════════════════════════


def _log(
    log_id: int,
    inspiration_id: str,
    *,
    error: str | None = None,
    processing_time_ms: int | None = 1000,
) -> review.ReviewLog:
    return review.ReviewLog(
        id=log_id,
        inspiration_id=inspiration_id,
        model_name=MODEL_A,
        prompt_version=VERSION_A,
        error=error,
        processing_time_ms=processing_time_ms,
    )


def test_compute_combo_metrics_counts_and_averages():
    """success/failed 按素材去重；avg_tags/avg_confidence/avg_time_ms 按成功日志平均。"""
    logs = [
        _log(1, "m1", processing_time_ms=1000),  # 成功：2 标签 0.9/0.8
        _log(2, "m2", error="超时", processing_time_ms=0),  # 失败（重试前的旧日志）
        _log(3, "m2", processing_time_ms=3000),  # 重试成功：1 标签 0.7
        _log(4, "m3", processing_time_ms=None),  # 成功但无标签、无耗时
        _log(5, "m4", error="模型错误", processing_time_ms=0),  # 失败
    ]
    tags_map = {
        1: [(11, 0.9), (12, 0.8)],
        3: [(11, 0.7)],
        4: [],
    }

    metrics = review.compute_combo_metrics(logs, tags_map, material_count=4, consistency=0.5)

    assert metrics == {
        "success_count": 3,  # m1/m2/m3（m2 失败+成功都出现，分别计数）
        "failed_count": 2,  # m2/m4
        "not_attempted_count": 0,  # max(0, 4-3-2)
        "success_rate": 0.75,
        "avg_tags": round((2 + 1 + 0) / 3, 2),  # 1.0
        "avg_confidence": round((0.9 + 0.8 + 0.7) / 3, 4),  # 0.8
        "avg_time_ms": 2000.0,  # (1000+3000)/2，无耗时的成功日志不参与
        "consistency": 0.5,
    }


def test_compute_combo_metrics_no_success():
    """全失败/无成功日志：均值为 0，avg_time_ms 为 None，一致性透传 None。"""
    logs = [_log(1, "m1", error="EOF"), _log(2, "m2", error="EOF")]
    metrics = review.compute_combo_metrics(logs, {}, material_count=3)
    assert metrics == {
        "success_count": 0,
        "failed_count": 2,
        "not_attempted_count": 1,
        "success_rate": 0.0,
        "avg_tags": 0.0,
        "avg_confidence": 0.0,
        "avg_time_ms": None,
        "consistency": None,
    }


def test_compute_combo_metrics_material_count_zero():
    """material_count 为 0（空任务）：success_rate 记 0，不除零。"""
    metrics = review.compute_combo_metrics([], {}, material_count=0)
    assert metrics["success_rate"] == 0.0
    assert metrics["not_attempted_count"] == 0


def test_jaccard_edge_cases():
    """Jaccard：完全相同 1、部分重叠按交并比、两者皆空视为一致 1、无交集 0。"""
    assert review._jaccard(frozenset({1, 2}), frozenset({1, 2})) == 1.0
    assert review._jaccard(frozenset({1, 2}), frozenset({2, 3})) == 1 / 3
    assert review._jaccard(frozenset(), frozenset()) == 1.0
    assert review._jaccard(frozenset({1}), frozenset()) == 0.0


def test_compute_consistency_averages_over_materials_and_peers():
    """consistency = 同素材与其它成功组合 Jaccard 的平均；无共同素材的组合为 None。"""
    combo_tag_sets = {
        "A": {"m1": frozenset({1, 2}), "m2": frozenset({1})},
        "B": {"m1": frozenset({1, 2}), "m2": frozenset({2, 3})},
        "C": {"m3": frozenset({9})},  # 与 A/B 没有共同成功素材
    }
    result = review.compute_consistency(combo_tag_sets)
    assert result == {"A": 0.5, "B": 0.5, "C": None}


def test_compute_consistency_single_combo_is_none():
    result = review.compute_consistency({"A": {"m1": frozenset({1})}})
    assert result == {"A": None}


def _combo(
    combo_key: str,
    model_name: str,
    prompt_version: str,
    *,
    success_rate: float,
    avg_tags: float,
    avg_confidence: float,
    avg_time_ms: float | None,
    consistency: float | None,
) -> dict:
    """构造 rank_combinations 输入用的组合指标字典。"""
    return {
        "combo_key": combo_key,
        "model_name": model_name,
        "prompt_label": "标签",
        "prompt_version": prompt_version,
        "success_count": 0,
        "failed_count": 0,
        "not_attempted_count": 0,
        "success_rate": success_rate,
        "avg_tags": avg_tags,
        "avg_confidence": avg_confidence,
        "avg_time_ms": avg_time_ms,
        "consistency": consistency,
    }


def test_rank_combinations_scores_formula_and_recommendation():
    """综合分严格按 §4 公式计算，可由返回的 scores/weights 复算；第一名推荐。"""
    combos = [
        _combo(
            "m-a|aaaa",
            "m-a",
            "aaaa",
            success_rate=0.75,
            avg_tags=2.0,
            avg_confidence=0.8,
            avg_time_ms=10000.0,
            consistency=0.5,
        ),
        _combo(
            "m-b|bbbb",
            "m-b",
            "bbbb",
            success_rate=0.5,
            avg_tags=1.0,
            avg_confidence=0.9,
            avg_time_ms=20000.0,
            consistency=0.5,
        ),
    ]
    ranked, formula, recommendation = review.rank_combinations(combos)

    assert [c["combo_key"] for c in ranked] == ["m-a|aaaa", "m-b|bbbb"]
    a, b = ranked
    assert a["scores"] == {
        "success": 75.0,
        "confidence": 80.0,
        "tag_coverage": 100.0,
        "consistency": 50.0,
        "speed": 100.0,
    }
    assert a["score"] == 78.5
    assert a["rank"] == 1
    assert a["recommended"] is True

    assert b["scores"] == {
        "success": 50.0,
        "confidence": 90.0,
        "tag_coverage": 50.0,
        "consistency": 50.0,
        "speed": 50.0,
    }
    assert b["score"] == 58.0
    assert b["rank"] == 2
    assert b["recommended"] is False

    assert formula["weights"] == {
        "success": 0.4,
        "confidence": 0.2,
        "tag_coverage": 0.15,
        "consistency": 0.15,
        "speed": 0.1,
    }
    assert formula["consistency_available"] is True
    assert "Jaccard" in formula["notes"]
    # 公式可复算：用返回的 weights 与 scores 重算综合分（四舍五入到 2 位）
    for combo in ranked:
        recomputed = round(
            sum(formula["weights"][k] * combo["scores"][k] for k in formula["weights"]),
            2,
        )
        assert recomputed == combo["score"]

    assert recommendation == {
        "combo_key": "m-a|aaaa",
        "score": 78.5,
        "reason": "成功率 75.0% · 平均置信度 0.80 · 一致性 0.50 · 平均耗时 10.0s",
    }


def test_rank_combinations_consistency_unavailable_renormalizes():
    """唯一组合 / 无一致性：权重按 0.85 归一化，formula.consistency_available=false。"""
    combos = [
        _combo(
            "m-a|aaaa",
            "m-a",
            "aaaa",
            success_rate=1.0,
            avg_tags=3.0,
            avg_confidence=0.9,
            avg_time_ms=0.0,
            consistency=None,
        )
    ]
    ranked, formula, recommendation = review.rank_combinations(combos)

    assert formula["consistency_available"] is False
    assert formula["weights"] == {
        "success": 0.4706,
        "confidence": 0.2353,
        "tag_coverage": 0.1765,
        "consistency": 0.0,
        "speed": 0.1176,
    }
    assert round(sum(formula["weights"].values()), 4) == 1.0
    combo = ranked[0]
    # avg_time_ms=0 → speed 100（规格：avg_time=0 时 100）
    assert combo["scores"] == {
        "success": 100.0,
        "confidence": 90.0,
        "tag_coverage": 100.0,
        "consistency": 0.0,
        "speed": 100.0,
    }
    assert combo["score"] == 97.65
    assert combo["rank"] == 1
    assert combo["recommended"] is True
    # 单个组合仍推荐该组合（recommendation 非空），理由不含一致性项
    assert recommendation is not None
    assert recommendation["combo_key"] == "m-a|aaaa"
    assert recommendation["reason"] == "成功率 100.0% · 平均置信度 0.90 · 平均耗时 0.0s"


def test_rank_combinations_all_failed_no_recommendation():
    """全部组合 0 分：仍排序展示、不推荐、recommendation=None，recomputed score=0。"""
    combos = [
        _combo(
            "m-b|bbbb",
            "m-b",
            "bbbb",
            success_rate=0.0,
            avg_tags=0.0,
            avg_confidence=0.0,
            avg_time_ms=None,
            consistency=None,
        ),
        _combo(
            "m-a|aaaa",
            "m-a",
            "aaaa",
            success_rate=0.0,
            avg_tags=0.0,
            avg_confidence=0.0,
            avg_time_ms=None,
            consistency=None,
        ),
    ]
    ranked, formula, recommendation = review.rank_combinations(combos)

    # 分数相同时按 model_name 升序 → m-a 在前
    assert [c["combo_key"] for c in ranked] == ["m-a|aaaa", "m-b|bbbb"]
    assert [c["rank"] for c in ranked] == [1, 2]
    assert all(c["score"] == 0.0 for c in ranked)
    assert all(c["recommended"] is False for c in ranked)
    assert all(
        c["scores"]
        == {
            "success": 0.0,
            "confidence": 0.0,
            "tag_coverage": 0.0,
            "consistency": 0.0,
            "speed": 0.0,
        }
        for c in ranked
    )
    assert recommendation is None
    assert formula["consistency_available"] is False


def test_rank_combinations_zero_tag_combo_not_recommended():
    """零标签成功组合即使分数更高，也不能被推荐为最佳标签方案。"""
    combos = [
        _combo(
            "m-zero|zzzz",
            "m-zero",
            "zzzz",
            success_rate=1.0,
            avg_tags=0.0,
            avg_confidence=0.0,
            avg_time_ms=1000,
            consistency=None,
        ),
        _combo(
            "m-tags|aaaa",
            "m-tags",
            "aaaa",
            success_rate=0.5,
            avg_tags=1.0,
            avg_confidence=0.8,
            avg_time_ms=2000,
            consistency=None,
        ),
    ]
    ranked, _formula, recommendation = review.rank_combinations(combos)
    zero = next(c for c in ranked if c["combo_key"] == "m-zero|zzzz")
    assert zero["score"] > 0
    assert zero["recommended"] is False
    assert recommendation is not None
    assert recommendation["combo_key"] == "m-tags|aaaa"


def test_rank_combinations_tie_breaks():
    """tie-break：score 同 → success_rate 降序 → avg_confidence 降序 →
    avg_time_ms 升序（null 最后）→ model_name/prompt_version 升序。"""
    base = {
        "score": 80.0,
        "success_rate": 0.8,
        "avg_confidence": 0.9,
        "avg_time_ms": 1000.0,
        "model_name": "m",
        "prompt_version": "v",
    }
    # success_rate 高者靠前
    assert review._ranking_key({**base, "success_rate": 0.9}) < review._ranking_key(base)
    # avg_confidence 高者靠前
    assert review._ranking_key({**base, "avg_confidence": 0.95}) < review._ranking_key(base)
    # avg_time_ms 小者靠前；null 最后
    assert review._ranking_key({**base, "avg_time_ms": 500.0}) < review._ranking_key(base)
    assert review._ranking_key({**base, "avg_time_ms": None}) > review._ranking_key(base)
    # model_name / prompt_version 升序
    assert review._ranking_key({**base, "model_name": "m-a"}) < review._ranking_key(
        {**base, "model_name": "m-b"}
    )
    assert review._ranking_key({**base, "prompt_version": "aaaa"}) < review._ranking_key(
        {**base, "prompt_version": "bbbb"}
    )

    # 同模型同指标、仅 prompt_version 不同 → 版本升序稳定排序
    combos = [
        _combo(
            "m|bbbb",
            "m",
            "bbbb",
            success_rate=1.0,
            avg_tags=1.0,
            avg_confidence=0.8,
            avg_time_ms=1000.0,
            consistency=None,
        ),
        _combo(
            "m|aaaa",
            "m",
            "aaaa",
            success_rate=1.0,
            avg_tags=1.0,
            avg_confidence=0.8,
            avg_time_ms=1000.0,
            consistency=None,
        ),
    ]
    ranked, _formula, recommendation = review.rank_combinations(combos)
    assert [c["prompt_version"] for c in ranked] == ["aaaa", "bbbb"]
    assert ranked[0]["recommended"] is True
    assert ranked[1]["recommended"] is False
    assert recommendation is not None
    assert recommendation["combo_key"] == "m|aaaa"


def test_rank_combinations_empty():
    """空组合列表不抛异常：返回空列表 / 无推荐 / 一致性不可用。"""
    ranked, formula, recommendation = review.rank_combinations([])
    assert ranked == []
    assert recommendation is None
    assert formula["consistency_available"] is False


def test_compute_combo_metrics_success_rate_clamped_when_material_count_shrinks():
    """暂停恢复后 total 缩小：9 条成功日志 / material_count=8 → success_rate 夹取 1.0。"""
    logs = [_log(index, f"m-{index}") for index in range(1, 10)]
    tags_map = {log.id: [(1, 0.9)] for log in logs}
    metrics = review.compute_combo_metrics(logs, tags_map, material_count=8)
    assert metrics["success_count"] == 9
    assert metrics["success_rate"] == 1.0  # 不出现 9/8=1.125
    assert metrics["not_attempted_count"] == 0


def test_score_components_and_rank_clamped_to_0_100():
    """异常口径（total 缩小 / 脏数据）下各分项与综合分都夹取到 0~100。"""
    scores = review._score_components(
        {
            "success_rate": 1.125,
            "avg_confidence": -0.2,
            "avg_tags": 99.0,
            "avg_time_ms": 10.0,
            "consistency": 1.4,
        },
        max_avg_tags=10.0,
        fastest_avg_time=20.0,
        consistency_available=True,
    )
    assert scores == {
        "success": 100.0,
        "confidence": 0.0,
        "tag_coverage": 100.0,
        "consistency": 100.0,
        "speed": 100.0,  # 20/10*100=200 → 夹取 100
    }

    # 直接向 rank_combinations 传入越界指标：分项、综合分、推荐理由都不越界
    combos = [
        _combo(
            "m-a|aaaa",
            "m-a",
            "aaaa",
            success_rate=1.125,
            avg_tags=5.0,
            avg_confidence=1.2,
            avg_time_ms=1000.0,
            consistency=1.5,
        ),
        _combo(
            "m-b|bbbb",
            "m-b",
            "bbbb",
            success_rate=0.5,
            avg_tags=1.0,
            avg_confidence=0.8,
            avg_time_ms=500.0,
            consistency=0.5,
        ),
    ]
    ranked, _formula, recommendation = review.rank_combinations(combos)
    for combo in ranked:
        assert all(0.0 <= value <= 100.0 for value in combo["scores"].values())
        assert 0.0 <= combo["score"] <= 100.0
    assert ranked[0]["combo_key"] == "m-a|aaaa"
    # m-a 各项均夹取到 100；仅耗时项因 m-b 更快（500ms）为 50 → 95.0（≤ 100）
    assert ranked[0]["score"] == 95.0
    assert recommendation is not None
    assert recommendation["reason"].startswith("成功率 100.0% · 平均置信度 1.00")


def test_resolve_combo_label_matches_explicit_and_default():
    """标签解析：显式固化 Prompt 按文本哈希匹配；默认提示词按模型当前 Prompt 匹配。"""
    # 显式保存版本：Prompt 文本固化在任务里
    assert review.resolve_combo_label(MODEL_A, VERSION_A, TASK_COMBOS) == "版本 #1"
    # 默认提示词：当前 Prompt 哈希等于日志版本
    assert review.resolve_combo_label(MODEL_B, VERSION_B, TASK_COMBOS) == "当前默认提示词"


def test_resolve_combo_label_prompt_changed_marks_executed_version(monkeypatch):
    """默认提示词执行后 Prompt 变化：标注「执行时版本 <hash>」，不误标成当前版本。"""
    monkeypatch.setattr(review_metrics, "get_model_prompt", lambda model: PROMPT_B)
    # 日志实际用的是旧 Prompt（VERSION_A），当前默认提示词已是 PROMPT_B
    label = review.resolve_combo_label(MODEL_B, VERSION_A, TASK_COMBOS)
    assert label == f"当前默认提示词（执行时版本 {VERSION_A}）"


def test_resolve_combo_label_fallback_when_unmatched():
    """匹配不到任务组合：回退 ``model × 版本 <hash>``（无版本标「未知」）。"""
    combos = [{"model": "other-model", "prompt": PROMPT_A, "prompt_label": "版本 #1"}]
    assert review.resolve_combo_label("mystery", "deadbeef", combos) == "mystery × 版本 deadbeef"
    assert review.resolve_combo_label("mystery", "", combos) == "mystery × 版本 未知"
    # 显式版本组合哈希不匹配且模型没有默认组合 → 同样回退
    explicit_only = [{"model": MODEL_A, "prompt": PROMPT_A, "prompt_label": "版本 #1"}]
    assert review.resolve_combo_label(MODEL_A, VERSION_B, explicit_only) == f"{MODEL_A} × 版本 {VERSION_B}"


def test_parse_combo_key_variants():
    """combo_key = model|version，按最后一个 | 分割；空/非法输入抛 400 异常。"""
    assert review.parse_combo_key(f"{MODEL_A}|{VERSION_A}") == (MODEL_A, VERSION_A)
    assert review.parse_combo_key("  m-a|abc  ") == ("m-a", "abc")
    # 模型名里含 | 时按最后一个 | 切分
    assert review.parse_combo_key("a|b|deadbeef") == ("a|b", "deadbeef")
    # 缺版本（旧日志 prompt_version 为空）允许解析
    assert review.parse_combo_key("m-a|") == ("m-a", "")

    for bad in ("", "   ", "no-separator", "|abc", "m" * 260 + "|a"):
        with pytest.raises(review.AnalysisReviewError) as exc:
            review.parse_combo_key(bad)
        assert exc.value.status_code == 400
        assert exc.value.message


def test_task_compare_apply_in_validation():
    """应用请求体：combo_key 非空/长度/字符校验（422 中文）。"""
    ok = TaskCompareApplyIn(combo_key=f"  {MODEL_A}|{VERSION_A}  ")
    assert ok.combo_key == f"{MODEL_A}|{VERSION_A}"
    # 缺版本允许（与 parse_combo_key 一致）
    assert TaskCompareApplyIn(combo_key="m-a|").combo_key == "m-a|"
    # 中文模型名同样允许（\w 含 Unicode）
    assert TaskCompareApplyIn(combo_key="视觉模型|abcd1234").combo_key == "视觉模型|abcd1234"

    bad_values = [
        "",
        "   ",
        "no-pipe",
        "m|a|b",
        "m|a b",
        "m |a",
        "bad model|abc",
        "m|" + "a" * 300,
        123,
        None,
    ]
    for bad in bad_values:
        with pytest.raises(ValidationError) as exc:
            TaskCompareApplyIn(combo_key=bad)
        assert "combo_key" in str(exc.value)


# ══════════════════════════════════════════════════════════════════════
# 二、get_task_comparison：指标端到端、错误态、latest_apply
# ══════════════════════════════════════════════════════════════════════


async def test_comparison_metrics_end_to_end(client):
    """2 组合 × 4 素材（成功/失败/无日志）：指标、一致性、综合分与推荐按 §4 复算。"""
    task_id = await _seed_world()
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)

    # 响应模型校验：确保字段类型/结构与 FastAPI response_model 契约一致
    TaskComparisonOut.model_validate(data)

    assert data["comparable"] is True
    assert data["material_count"] == 4
    assert data["combination_count"] == 2
    assert data["latest_apply"] is None
    assert data["generated_at"].endswith("Z")
    task_info = data["task"]
    assert task_info["id"] == task_id
    assert task_info["type"] == "multi_analyze"
    assert task_info["status"] == "success"
    assert task_info["total"] == 8
    assert task_info["done"] == 8
    assert task_info["error"] is None
    assert task_info["created_at"].endswith("Z")
    assert task_info["updated_at"].endswith("Z")

    by_key = {c["combo_key"]: c for c in data["combinations"]}
    assert set(by_key) == {COMBO_A_KEY, COMBO_B_KEY}
    assert [c["rank"] for c in data["combinations"]] == [1, 2]
    assert [c["recommended"] for c in data["combinations"]] == [True, False]

    a = by_key[COMBO_A_KEY]
    assert a["model_name"] == MODEL_A
    assert a["prompt_version"] == VERSION_A
    assert a["prompt_label"] == "版本 #1"
    assert a["success_count"] == 2
    assert a["failed_count"] == 1
    assert a["not_attempted_count"] == 1  # mat-4 无日志
    assert a["success_rate"] == 0.5
    assert a["avg_tags"] == 1.5
    assert a["avg_confidence"] == 0.8
    assert a["avg_time_ms"] == 2000.0
    assert a["consistency"] == 0.5
    assert a["scores"] == {
        "success": 50.0,
        "confidence": 80.0,
        "tag_coverage": 75.0,
        "consistency": 50.0,
        "speed": 100.0,
    }
    assert a["score"] == 64.75

    b = by_key[COMBO_B_KEY]
    assert b["model_name"] == MODEL_B
    assert b["prompt_version"] == VERSION_B
    assert b["prompt_label"] == "当前默认提示词"
    assert b["success_count"] == 2
    assert b["failed_count"] == 1
    assert b["not_attempted_count"] == 1
    assert b["success_rate"] == 0.5
    assert b["avg_tags"] == 2.0
    assert b["avg_confidence"] == 0.55
    assert b["avg_time_ms"] == 3000.0
    assert b["consistency"] == 0.5
    assert b["scores"] == {
        "success": 50.0,
        "confidence": 55.0,
        "tag_coverage": 100.0,
        "consistency": 50.0,
        "speed": 66.67,
    }
    assert b["score"] == 60.17

    formula = data["formula"]
    assert formula["consistency_available"] is True
    assert formula["weights"] == {
        "success": 0.4,
        "confidence": 0.2,
        "tag_coverage": 0.15,
        "consistency": 0.15,
        "speed": 0.1,
    }
    # 公式可复算
    for combo in data["combinations"]:
        recomputed = round(
            sum(formula["weights"][k] * combo["scores"][k] for k in formula["weights"]),
            2,
        )
        assert recomputed == combo["score"]

    assert data["recommendation"] == {
        "combo_key": COMBO_A_KEY,
        "score": 64.75,
        "reason": "成功率 50.0% · 平均置信度 0.80 · 一致性 0.50 · 平均耗时 2.0s",
    }


async def test_comparison_errors_not_found_not_multi_not_terminal_old_task(client):
    """错误态：不存在 404；非 multi_analyze 400；未终态 409；旧任务无 task_id 日志 400。"""
    async with async_session() as db:
        with pytest.raises(review.AnalysisTaskNotFoundError) as exc:
            await review.get_task_comparison(db, 999999)
        assert exc.value.status_code == 404
        assert "不存在" in exc.value.message

        batch_task = await _add_multi_task(db, task_type="batch_analyze", total=2)
        await db.commit()
        batch_task_id = batch_task.id

        pending_task = await _add_multi_task(db, status="pending")
        running_task = await _add_multi_task(db, status="running")
        paused_task = await _add_multi_task(db, status="paused")
        await db.commit()
        pending_id, running_id, paused_id = (pending_task.id, running_task.id, paused_task.id)

        # 旧任务：日志没有 task_id（历史数据）
        old_task = await _add_multi_task(db)
        await _add_material(db, "old-mat")
        await _add_log(
            db,
            inspiration_id="old-mat",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=None,
            tags=[("黑色连衣裙", "item_type", 0.9)],
        )
        await db.commit()
        old_task_id = old_task.id

        # 非 multi_analyze
        with pytest.raises(review.AnalysisReviewError) as exc:
            await review.get_task_comparison(db, batch_task_id)
        assert exc.value.status_code == 400
        assert "不是多模型组合分析任务" in exc.value.message

        # 未终态（pending / running / paused）
        for tid in (pending_id, running_id, paused_id):
            with pytest.raises(review.AnalysisTaskNotFinishedError) as exc:
                await review.get_task_comparison(db, tid)
            assert exc.value.status_code == 409
            assert "尚未结束" in exc.value.message

        # 旧任务无 task_id 日志 → 400 明确提示，不返回空数据
        with pytest.raises(review.AnalysisReviewError) as exc:
            await review.get_task_comparison(db, old_task_id)
        assert exc.value.status_code == 400
        assert "旧任务" in exc.value.message


async def test_comparison_single_combo_recommends_without_consistency(client):
    """单组合任务：consistency=null、权重按 0.85 归一、仍推荐该组合、comparable=false。"""
    combos = [{"model": MODEL_B, "prompt": None, "prompt_label": "当前默认提示词", "prompt_id": 0}]
    async with async_session() as db:
        for iid in ("s-1", "s-2", "s-3", "s-4"):
            await _add_material(db, iid)
        task = await _add_multi_task(db, total=4, combos=combos)
        # 成功 2、失败 1、无日志 1
        await _add_log(
            db,
            inspiration_id="s-1",
            model_name=MODEL_B,
            prompt_version=VERSION_B,
            task_id=task.id,
            processing_time_ms=1000,
            tags=[("黑色连衣裙", "item_type", 0.9), ("通勤风", "style", 0.8)],
        )
        await _add_log(
            db,
            inspiration_id="s-2",
            model_name=MODEL_B,
            prompt_version=VERSION_B,
            task_id=task.id,
            processing_time_ms=3000,
            tags=[("黑色连衣裙", "item_type", 0.7), ("通勤风", "style", 0.8)],
        )
        await _add_log(
            db,
            inspiration_id="s-3",
            model_name=MODEL_B,
            prompt_version=VERSION_B,
            task_id=task.id,
            error="超时",
            processing_time_ms=0,
        )
        await db.commit()
        task_id = task.id

    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)

    assert data["comparable"] is False
    assert data["combination_count"] == 1
    assert data["material_count"] == 4
    combo = data["combinations"][0]
    assert combo["combo_key"] == COMBO_B_KEY
    assert combo["prompt_label"] == "当前默认提示词"
    assert combo["consistency"] is None
    assert combo["success_count"] == 2
    assert combo["failed_count"] == 1
    assert combo["not_attempted_count"] == 1

    formula = data["formula"]
    assert formula["consistency_available"] is False
    assert formula["weights"] == {
        "success": 0.4706,
        "confidence": 0.2353,
        "tag_coverage": 0.1765,
        "consistency": 0.0,
        "speed": 0.1176,
    }
    assert combo["scores"] == {
        "success": 50.0,
        "confidence": 80.0,
        "tag_coverage": 100.0,
        "consistency": 0.0,
        "speed": 100.0,
    }
    assert combo["score"] == 71.76
    assert combo["rank"] == 1
    assert combo["recommended"] is True
    assert data["recommendation"] == {
        "combo_key": COMBO_B_KEY,
        "score": 71.76,
        "reason": "成功率 50.0% · 平均置信度 0.80 · 平均耗时 2.0s",
    }


async def test_comparison_prompt_changed_marks_executed_version(client, monkeypatch):
    """默认提示词组合在任务排队/执行期间 Prompt 变化：label 标注执行时版本。"""
    # 当前默认 Prompt 已是 PROMPT_B，但日志实际用的旧 Prompt（VERSION_A）
    monkeypatch.setattr(review_metrics, "get_model_prompt", lambda model: PROMPT_B)
    combos = [{"model": MODEL_B, "prompt": None, "prompt_label": "当前默认提示词", "prompt_id": 0}]
    async with async_session() as db:
        await _add_material(db, "chg-1")
        await _add_material(db, "chg-2")
        task = await _add_multi_task(db, total=2, combos=combos)
        for iid in ("chg-1", "chg-2"):
            await _add_log(
                db,
                inspiration_id=iid,
                model_name=MODEL_B,
                prompt_version=VERSION_A,
                task_id=task.id,
                tags=[("通勤风", "style", 0.8)],
            )
        await db.commit()
        task_id = task.id

    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)

    combo = data["combinations"][0]
    assert combo["prompt_version"] == VERSION_A
    assert combo["combo_key"] == f"{MODEL_B}|{VERSION_A}"
    assert combo["prompt_label"] == f"当前默认提示词（执行时版本 {VERSION_A}）"


async def test_comparison_all_failed_returns_metrics_without_recommendation(client):
    """全部组合失败：仍返回指标与排序，score=0、recommended=false、recommendation=null。"""
    async with async_session() as db:
        await _add_material(db, "f-1")
        await _add_material(db, "f-2")
        task = await _add_multi_task(db, total=4)  # 2 组合 × 2 素材
        for model, version in ((MODEL_A, VERSION_A), (MODEL_B, VERSION_B)):
            for iid in ("f-1", "f-2"):
                await _add_log(
                    db,
                    inspiration_id=iid,
                    model_name=model,
                    prompt_version=version,
                    task_id=task.id,
                    error="模型调用失败",
                    processing_time_ms=0,
                )
        await db.commit()
        task_id = task.id

    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)

    assert data["comparable"] is True
    assert data["combination_count"] == 2
    assert data["recommendation"] is None
    assert data["formula"]["consistency_available"] is False
    for combo in data["combinations"]:
        assert combo["success_count"] == 0
        assert combo["failed_count"] == 2
        assert combo["not_attempted_count"] == 0
        assert combo["success_rate"] == 0.0
        assert combo["score"] == 0.0
        assert combo["recommended"] is False
        assert combo["consistency"] is None
    assert [c["rank"] for c in data["combinations"]] == [1, 2]
    # 同分按 model_name 升序：MODEL_B(qwen3-vl:4b) < MODEL_A(qwen3-vl:8b)
    assert [c["model_name"] for c in data["combinations"]] == [MODEL_B, MODEL_A]


async def test_comparison_material_count_falls_back_to_distinct_logs(client):
    """task.total 不可用（0 或小于组合数）时，material_count 回退为日志不同素材数。"""
    async with async_session() as db:
        await _add_material(db, "fb-1")
        await _add_material(db, "fb-2")
        task = await _add_multi_task(db, total=0)
        await _add_log(
            db,
            inspiration_id="fb-1",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            tags=[("通勤风", "style", 0.8)],
        )
        await _add_log(
            db,
            inspiration_id="fb-2",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            tags=[("通勤风", "style", 0.8)],
        )
        await _add_log(
            db,
            inspiration_id="fb-1",
            model_name=MODEL_B,
            prompt_version=VERSION_B,
            task_id=task.id,
            tags=[("通勤风", "style", 0.8)],
        )
        await db.commit()
        task_id = task.id

    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)

    assert data["material_count"] == 2  # 日志里不同素材数
    assert data["combination_count"] == 2
    by_key = {c["combo_key"]: c for c in data["combinations"]}
    assert by_key[COMBO_A_KEY]["success_rate"] == 1.0
    assert by_key[COMBO_B_KEY]["success_rate"] == 0.5
    # 同素材 m1 标签集相同 → Jaccard 1.0；B 只有 m1 成功 → 双方一致性均 1.0
    assert by_key[COMBO_A_KEY]["consistency"] == 1.0
    assert by_key[COMBO_B_KEY]["consistency"] == 1.0


async def test_comparison_pause_resume_total_shrink_does_not_exceed_100(client):
    """暂停恢复后素材被删、task.total 缩小：material_count 取 max，成功率/得分不越界。

    场景：10 素材（单组合）首轮 9 个成功；暂停期间删 2 个素材，恢复后 task.total=8，
    但首轮 9 条成功日志仍在 → 只用 total//组合数=8 会得到成功率 9/8=1.125。
    """
    async with async_session() as db:
        for index in range(1, 11):
            await _add_material(db, f"pr-{index:02d}")
        combos = [
            {
                "model": MODEL_B,
                "prompt": None,
                "prompt_label": "当前默认提示词",
                "prompt_id": 0,
            }
        ]
        task = await _add_multi_task(db, total=8, combos=combos)
        for index in range(1, 10):
            await _add_log(
                db,
                inspiration_id=f"pr-{index:02d}",
                model_name=MODEL_B,
                prompt_version=VERSION_B,
                task_id=task.id,
                tags=[("黑色连衣裙", "item_type", 0.9)],
            )
        # 删 2 个素材（垃圾桶；日志保留）→ 恢复后 total=8
        for iid in ("pr-09", "pr-10"):
            mat = await db.get(Inspiration, iid)
            mat.deleted_at = utcnow()
            mat.trash_reason = "其他"
            mat.trash_source = "manual"
        await db.commit()
        task_id = task.id

    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)

    assert data["material_count"] == 9  # max(total//1=8, 日志不同素材数=9)
    combo = data["combinations"][0]
    assert combo["success_count"] == 9
    assert combo["success_rate"] == 1.0  # 不出现 1.125
    assert combo["not_attempted_count"] == 0
    assert combo["scores"]["success"] == 100.0
    assert all(0.0 <= value <= 100.0 for value in combo["scores"].values())
    assert 0.0 <= combo["score"] <= 100.0
    # 单组合一致性不可用 → 归一权重；分数可由返回的 weights/scores 复算
    formula = data["formula"]
    assert formula["consistency_available"] is False
    recomputed = round(
        sum(formula["weights"][k] * combo["scores"][k] for k in formula["weights"]),
        2,
    )
    assert recomputed == combo["score"] == 97.65

    # 预览同口径：material_count=9；pr-09 已删除 → skipped_deleted=1，可应用 8；计数平衡
    async with async_session() as db:
        preview = await review.get_apply_preview(db, task_id, f"{MODEL_B}|{VERSION_B}")
    assert preview["material_count"] == 9
    assert preview["applicable_count"] == 8
    assert preview["skipped_deleted_count"] == 1
    assert preview["skipped_no_log_count"] == 0
    assert preview["skipped_failed_count"] == 0
    assert preview["skipped_no_tags_count"] == 0
    _assert_preview_balance(preview)


async def test_comparison_latest_apply_and_can_rollback_transitions(client):
    """latest_apply：状态/计数/回滚任务状态与 can_rollback 的完整流转。"""
    task_id = await _seed_world()
    async with async_session() as db:
        apply_task = await _add_apply_task(db, status="success", total=2)
        batch = await _add_batch(
            db,
            source_task_id=task_id,
            status="success",
            applied_count=2,
            failed_count=0,
            skipped_count=2,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=apply_task.id,
            finished_at=utcnow(),
        )
        await db.commit()
        batch_id = batch.id

    # 1) 应用成功且无回滚任务：可回滚
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    latest = data["latest_apply"]
    assert latest is not None
    assert latest["id"] == batch_id
    assert latest["apply_task_id"] == apply_task.id
    assert latest["rollback_task_id"] is None
    assert latest["combo_key"] == COMBO_A_KEY
    assert latest["model_name"] == MODEL_A
    assert latest["prompt_label"] == "版本 #1"
    assert latest["status"] == "success"
    assert latest["applied_count"] == 2
    assert latest["failed_count"] == 0
    assert latest["skipped_count"] == 2
    assert latest["created_at"].endswith("Z")
    assert latest["finished_at"].endswith("Z")
    assert latest["rolled_back_at"] is None
    assert latest["can_rollback"] is True
    assert latest["rollback_task_status"] is None

    # 2) 回滚任务 pending：不可回滚，UI 可显示「回滚中」
    async with async_session() as db:
        rb_task = await _add_apply_task(db, status="pending", mode="rollback")
        batch = await db.get(AnalysisApplyBatch, batch_id)
        batch.rollback_task_id = rb_task.id
        await db.commit()
        rb_task_id = rb_task.id
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    latest = data["latest_apply"]
    assert latest["status"] == "success"  # 回滚不改批次应用状态
    assert latest["rollback_task_id"] == rb_task_id
    assert latest["rollback_task_status"] == "pending"
    assert latest["can_rollback"] is False

    # 3) 回滚失败：可重试（can_rollback 恢复 true，rollback_task_status=failed）
    async with async_session() as db:
        rb_task = await db.get(TaskQueue, rb_task_id)
        rb_task.status = "failed"
        await db.commit()
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    latest = data["latest_apply"]
    assert latest["rollback_task_status"] == "failed"
    assert latest["can_rollback"] is True

    # 4) 回滚成功：批次置 rolled_back + rolled_back_at → 不可再回滚
    async with async_session() as db:
        rb_task = await db.get(TaskQueue, rb_task_id)
        rb_task.status = "success"
        batch = await db.get(AnalysisApplyBatch, batch_id)
        batch.status = "rolled_back"
        batch.rolled_back_at = utcnow()
        await db.commit()
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    latest = data["latest_apply"]
    assert latest["status"] == "rolled_back"
    assert latest["rolled_back_at"].endswith("Z")
    assert latest["rollback_task_status"] == "success"
    assert latest["can_rollback"] is False


async def test_comparison_latest_apply_picks_newest_batch(client):
    """latest_apply 取 source_task_id 匹配的最新批次（id 倒序），不受其它任务批次干扰。"""
    task_id = await _seed_world()
    async with async_session() as db:
        other_task = await _add_multi_task(db)
        await _add_batch(db, source_task_id=other_task.id, applied_count=1, snapshot=SNAPSHOT_JSON)
        first = await _add_batch(db, source_task_id=task_id, applied_count=1, snapshot=SNAPSHOT_JSON)
        second = await _add_batch(db, source_task_id=task_id, applied_count=2, snapshot=SNAPSHOT_JSON)
        await db.commit()
        first_id, second_id = first.id, second.id

    assert second_id > first_id
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    assert data["latest_apply"]["id"] == second_id


async def test_comparison_latest_apply_can_rollback_requires_snapshot(client):
    """can_rollback 要求快照非空且未回滚（非法 JSON 按空处理）；不要求 applied_count>0。

    2026-12-15 对齐：worker 可能崩溃在「快照已落库、applied_count 尚未落库」之间，
    此时快照内素材仍应可回滚，故 applied_count=0 但有快照也允许回滚。
    """
    task_id = await _seed_world()
    cases = [
        # (snapshot, applied_count, 期望 can_rollback)
        (None, 2, False),
        ("[]", 2, False),
        ("not-json", 2, False),
        ('{"a": 1}', 2, False),
        (SNAPSHOT_JSON, 0, True),  # 快照已落库、计数未落库的崩溃场景
        (SNAPSHOT_JSON, 1, True),
    ]
    for index, (snapshot, applied_count, expected) in enumerate(cases):
        async with async_session() as db:
            apply_task = await _add_apply_task(db, status="success", total=2)
            batch = await _add_batch(
                db,
                source_task_id=task_id,
                applied_count=applied_count,
                snapshot=snapshot,
                apply_task_id=apply_task.id,
            )
            await db.commit()
            batch_id = batch.id
        async with async_session() as db:
            data = await review.get_task_comparison(db, task_id)
        latest = data["latest_apply"]
        assert latest["id"] == batch_id, f"case {index}"
        assert latest["can_rollback"] is expected, f"case {index}: {snapshot!r}"


async def test_comparison_latest_apply_status_normalization(client):
    """批次状态归一：任务终态/缺失时覆盖批次状态，避免前端永久「应用中」。"""
    task_id = await _seed_world()

    # 场景 1：批次卡 running，apply 任务已 failed（worker 崩溃）→ 展示 failed，可回滚
    async with async_session() as db:
        failed_task = await _add_apply_task(db, status="failed", total=2)
        crashed = await _add_batch(
            db,
            source_task_id=task_id,
            status="running",
            applied_count=2,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=failed_task.id,
        )
        await db.commit()
        crashed_id = crashed.id
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    latest = data["latest_apply"]
    assert latest["id"] == crashed_id
    assert latest["status"] == "failed"
    assert latest["can_rollback"] is True

    # 场景 2：批次 pending，apply 任务 cancelled → 展示 cancelled，不可回滚
    async with async_session() as db:
        cancelled_task = await _add_apply_task(db, status="cancelled", total=2)
        cancelled = await _add_batch(
            db,
            source_task_id=task_id,
            status="pending",
            applied_count=0,
            snapshot=None,
            apply_task_id=cancelled_task.id,
        )
        await db.commit()
        cancelled_id = cancelled.id
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    latest = data["latest_apply"]
    assert latest["id"] == cancelled_id
    assert latest["status"] == "cancelled"
    assert latest["can_rollback"] is False

    # 场景 3：批次 pending + apply 任务仍 running → 以任务实际状态 running 展示，
    # 且源任务存在活跃应用任务时不可回滚
    async with async_session() as db:
        running_task = await _add_apply_task(db, status="running", total=2)
        running_task_id = running_task.id
        running_batch = await _add_batch(
            db,
            source_task_id=task_id,
            status="pending",
            applied_count=1,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=running_task.id,
        )
        await db.commit()
        running_batch_id = running_batch.id
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    latest = data["latest_apply"]
    assert latest["id"] == running_batch_id
    assert latest["status"] == "running"
    assert latest["can_rollback"] is False

    # 模拟场景 3 的应用任务结束，避免其持续占用源任务级「活跃」判定
    async with async_session() as db:
        running_task = await db.get(TaskQueue, running_task_id)
        running_task.status = "success"
        await db.commit()

    # 场景 4：批次卡 running 且 apply 任务缺失（pending 取消被物理删除等）→ 归一为
    # cancelled（不再永久 pending/running）；回滚任务 failed → 快照非空仍可回滚
    async with async_session() as db:
        rb_task = await _add_apply_task(db, status="failed", mode="rollback")
        stuck = await _add_batch(
            db,
            source_task_id=task_id,
            status="running",
            applied_count=2,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=999999,  # 任务已被删除/缺失
            rollback_task_id=rb_task.id,
        )
        await db.commit()
        stuck_id = stuck.id
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    latest = data["latest_apply"]
    assert latest["id"] == stuck_id
    assert latest["status"] == "cancelled"
    assert latest["rollback_task_status"] == "failed"
    assert latest["can_rollback"] is True

    # 场景 5：rollback 任务缺失（被物理删除）→ rollback_task_status=null，视为非进行中；
    # 批次 status=success、快照非空 → 可回滚
    async with async_session() as db:
        ok_task = await _add_apply_task(db, status="success", total=2)
        missing_rb = await _add_batch(
            db,
            source_task_id=task_id,
            status="success",
            applied_count=2,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=ok_task.id,
            rollback_task_id=999999,  # 回滚任务已被删除/缺失
        )
        await db.commit()
        missing_rb_id = missing_rb.id
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    latest = data["latest_apply"]
    assert latest["id"] == missing_rb_id
    assert latest["status"] == "success"
    assert latest["rollback_task_status"] is None
    assert latest["can_rollback"] is True

    # 场景 6：批次 pending 但 apply_task_id 为空（任务未绑定/创建中断）+ 快照非空
    # → 归一为 cancelled，快照内素材仍可回滚
    async with async_session() as db:
        unbound = await _add_batch(
            db,
            source_task_id=task_id,
            status="pending",
            applied_count=0,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=None,
        )
        await db.commit()
        unbound_id = unbound.id
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    latest = data["latest_apply"]
    assert latest["id"] == unbound_id
    assert latest["status"] == "cancelled"
    assert latest["can_rollback"] is True

    # apply_batches 与 latest_apply 同口径：id 倒序、每项字段相同
    by_id = {item["id"]: item for item in data["apply_batches"]}
    assert [item["id"] for item in data["apply_batches"]] == sorted(by_id, reverse=True)
    assert data["latest_apply"]["id"] == data["apply_batches"][0]["id"]
    assert by_id[stuck_id]["status"] == "cancelled"
    assert by_id[stuck_id]["rollback_task_status"] == "failed"
    assert by_id[missing_rb_id]["rollback_task_status"] is None
    assert by_id[unbound_id]["status"] == "cancelled"


async def test_comparison_apply_batches_history_and_source_level_can_rollback(client):
    """apply_batches 历史（id 倒序）+ 源任务级 can_rollback：失败新批次不遮蔽旧批次回滚。"""
    task_id = await _seed_world()

    # 批次 A：应用成功（有快照，可回滚）
    async with async_session() as db:
        a_task = await _add_apply_task(db, status="success", total=2)
        a = await _add_batch(
            db,
            source_task_id=task_id,
            status="success",
            applied_count=2,
            failed_count=0,
            skipped_count=2,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=a_task.id,
            finished_at=utcnow(),
        )
        await db.commit()
        a_id = a.id

    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    assert data["latest_apply"]["id"] == a_id
    assert [item["id"] for item in data["apply_batches"]] == [a_id]
    assert data["apply_batches"][0]["can_rollback"] is True

    # 批次 B：应用失败（无快照）→ 成为最新批次，但旧批次 A 仍可回滚
    async with async_session() as db:
        b_task = await _add_apply_task(db, status="failed", total=2)
        b = await _add_batch(
            db,
            source_task_id=task_id,
            status="failed",
            applied_count=0,
            failed_count=2,
            skipped_count=2,
            snapshot=None,
            apply_task_id=b_task.id,
            finished_at=utcnow(),
        )
        await db.commit()
        b_id = b.id

    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    assert data["latest_apply"]["id"] == b_id
    assert data["latest_apply"]["status"] == "failed"
    assert data["latest_apply"]["can_rollback"] is False
    by_id = {item["id"]: item for item in data["apply_batches"]}
    assert [item["id"] for item in data["apply_batches"]] == [b_id, a_id]
    assert by_id[a_id]["can_rollback"] is True  # 新失败批次不遮蔽旧批次回滚
    assert by_id[b_id]["can_rollback"] is False

    # 批次 C：再次应用成功（有快照）→ 无活跃任务时 A 与 C 均可回滚
    async with async_session() as db:
        c_task = await _add_apply_task(db, status="success", total=1)
        c = await _add_batch(
            db,
            source_task_id=task_id,
            status="success",
            applied_count=1,
            failed_count=0,
            skipped_count=0,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=c_task.id,
            finished_at=utcnow(),
        )
        await db.commit()
        c_id = c.id

    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    assert data["latest_apply"]["id"] == c_id
    by_id = {item["id"]: item for item in data["apply_batches"]}
    assert [item["id"] for item in data["apply_batches"]] == [c_id, b_id, a_id]
    assert by_id[c_id]["can_rollback"] is True
    assert by_id[a_id]["can_rollback"] is True
    assert by_id[b_id]["can_rollback"] is False

    # 对旧批次 A 发起回滚（无活跃任务 → 允许）；回滚 pending 期间源任务下所有批次
    # 都 can_rollback=false；对 C 发起回滚被跨批次 409 拦截（含批次号提示）
    async with async_session() as db:
        rollback_a = await review.create_rollback_for_batch(db, a_id)
    assert rollback_a["count"] == 2
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    by_id = {item["id"]: item for item in data["apply_batches"]}
    assert by_id[a_id]["rollback_task_id"] == rollback_a["task_id"]
    assert by_id[a_id]["rollback_task_status"] == "pending"
    assert by_id[a_id]["can_rollback"] is False
    assert by_id[c_id]["can_rollback"] is False  # 跨批次：A 的回滚任务进行中
    assert by_id[c_id]["status"] == "success"
    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewConflictError) as exc:
            await review.create_rollback_for_batch(db, c_id)
        assert exc.value.status_code == 409
        assert "回滚任务" in exc.value.message
        assert f"批次 #{a_id}" in exc.value.message

    # A 回滚成功：A=rolled_back 不可再回滚；C 恢复可回滚
    async with async_session() as db:
        rb_task = await db.get(TaskQueue, rollback_a["task_id"])
        rb_task.status = "success"
        batch_a = await db.get(AnalysisApplyBatch, a_id)
        batch_a.status = "rolled_back"
        batch_a.rolled_back_at = utcnow()
        await db.commit()
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    by_id = {item["id"]: item for item in data["apply_batches"]}
    assert by_id[a_id]["status"] == "rolled_back"
    assert by_id[a_id]["rollback_task_status"] == "success"
    assert by_id[a_id]["rolled_back_at"] is not None
    assert by_id[a_id]["can_rollback"] is False
    assert by_id[c_id]["can_rollback"] is True


async def test_comparison_apply_batches_limit_20(client):
    """apply_batches 最多返回 20 条（id 倒序）；latest_apply 始终为最新批次。"""
    task_id = await _seed_world()
    async with async_session() as db:
        for _ in range(22):
            await _add_batch(
                db,
                source_task_id=task_id,
                status="failed",
                applied_count=0,
                failed_count=1,
                skipped_count=0,
                snapshot=None,
            )
        await db.commit()

    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)

    ids = [item["id"] for item in data["apply_batches"]]
    assert len(ids) == review.APPLY_BATCH_HISTORY_LIMIT == 20
    assert ids == sorted(ids, reverse=True)
    assert data["latest_apply"]["id"] == ids[0] == max(ids)
    assert all(item["can_rollback"] is False for item in data["apply_batches"])


# ══════════════════════════════════════════════════════════════════════
# 三、get_apply_preview
# ══════════════════════════════════════════════════════════════════════


async def test_apply_preview_counts_existing_tags_and_sample(client):
    """预览：可应用数/无日志跳过/已删除/已有 AI 标签/样例（含标签名与类别）。"""
    task_id = await _seed_world()
    async with async_session() as db:
        t1 = await _get_or_create_tag(db, "黑色连衣裙", "item_type")
        t2 = await _get_or_create_tag(db, "通勤风", "style")
        t3 = await _get_or_create_tag(db, "高腰", "fit")
        # 可应用素材 mat-1 已有 2 个 AI 标签 + 1 个手动标签；mat-2 只有手动标签
        await _link_tag(db, "mat-1", t1.id, source="ai_generated", confidence=0.9)
        await _link_tag(db, "mat-1", t2.id, source="ai_generated", confidence=0.8)
        await _link_tag(db, "mat-1", t3.id, source="manual", confidence=1.0)
        await _link_tag(db, "mat-2", t3.id, source="manual", confidence=1.0)
        # mat-3 不可应用（失败）→ 其 AI 标签不计入 existing 统计
        await _link_tag(db, "mat-3", t1.id, source="ai_generated", confidence=0.5)
        await db.commit()

    async with async_session() as db:
        preview = await review.get_apply_preview(db, task_id, COMBO_A_KEY)

    ApplyPreviewOut.model_validate(preview)

    assert preview["task_id"] == task_id
    assert preview["combo_key"] == COMBO_A_KEY
    assert preview["model_name"] == MODEL_A
    assert preview["prompt_label"] == "版本 #1"
    assert preview["material_count"] == 4
    assert preview["applicable_count"] == 2  # mat-1/mat-2 成功且未删除
    assert preview["skipped_no_log_count"] == 1  # mat-4 该组合无日志（mat-3 有失败记录）
    assert preview["skipped_failed_count"] == 1  # mat-3 仅失败
    assert preview["skipped_deleted_count"] == 0
    assert preview["skipped_no_tags_count"] == 0
    _assert_preview_balance(preview)
    assert preview["existing_ai_tagged_count"] == 1  # 仅 mat-1
    assert preview["existing_ai_tag_count"] == 2  # mat-1 的 2 个 AI 关联
    assert preview["sample"] == [
        {
            "inspiration_id": "mat-1",
            "thumbnail_path": "thumbs/mat-1.jpg",
            "source_author": "作者1",
            "tags": [
                {"name": "黑色连衣裙", "category": "item_type"},
                {"name": "通勤风", "category": "style"},
            ],
        },
        {
            "inspiration_id": "mat-2",
            "thumbnail_path": "thumbs/mat-2.jpg",
            "source_author": "作者2",
            "tags": [{"name": "黑色连衣裙", "category": "item_type"}],
        },
    ]


async def test_apply_preview_skips_deleted_material(client):
    """有成功日志但素材已进垃圾桶：计入 skipped_deleted，不进入可应用与样例。"""
    task_id = await _seed_world()
    async with async_session() as db:
        t3 = await _get_or_create_tag(db, "高腰", "fit")
        # mat-2 已有 1 个 AI 标签，但它是垃圾桶素材 → 不应计入 existing 统计
        await _link_tag(db, "mat-2", t3.id, source="ai_generated", confidence=0.8)
        mat2 = await db.get(Inspiration, "mat-2")
        mat2.deleted_at = utcnow()
        mat2.trash_reason = "其他"
        mat2.trash_source = "manual"
        await db.commit()

    async with async_session() as db:
        preview = await review.get_apply_preview(db, task_id, COMBO_A_KEY)

    assert preview["material_count"] == 4
    assert preview["applicable_count"] == 1  # 仅 mat-1
    assert preview["skipped_no_log_count"] == 1  # mat-4 无日志
    assert preview["skipped_failed_count"] == 1  # mat-3 仅失败
    assert preview["skipped_deleted_count"] == 1  # mat-2 已删除
    assert preview["skipped_no_tags_count"] == 0
    _assert_preview_balance(preview)
    assert preview["existing_ai_tagged_count"] == 0
    assert preview["existing_ai_tag_count"] == 0
    assert [s["inspiration_id"] for s in preview["sample"]] == ["mat-1"]


async def test_apply_preview_all_failed_combo(client):
    """该组合只有失败日志：applicable=0、样例为空、无 AI 标签可覆盖。"""
    async with async_session() as db:
        await _add_material(db, "pf-1")
        await _add_material(db, "pf-2")
        task = await _add_multi_task(db, total=4)  # 2 组合 × 2 素材
        await _add_log(
            db,
            inspiration_id="pf-1",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            error="超时",
        )
        await db.commit()
        task_id = task.id

    async with async_session() as db:
        preview = await review.get_apply_preview(db, task_id, COMBO_A_KEY)

    assert preview["material_count"] == 2
    assert preview["applicable_count"] == 0
    assert preview["skipped_no_log_count"] == 1  # pf-2 该组合无日志
    assert preview["skipped_failed_count"] == 1  # pf-1 仅失败
    assert preview["skipped_deleted_count"] == 0
    assert preview["skipped_no_tags_count"] == 0
    _assert_preview_balance(preview)
    assert preview["existing_ai_tagged_count"] == 0
    assert preview["existing_ai_tag_count"] == 0
    assert preview["sample"] == []


async def test_apply_preview_sample_limit_20(client):
    """样例最多 20 条；跳过无日志数按 material_count - 有记录素材数计算。"""
    async with async_session() as db:
        task = await _add_multi_task(db, total=50)  # 2 组合 × 25 素材
        for index in range(1, 26):
            iid = f"sp-{index:02d}"
            await _add_material(db, iid, thumbnail_path=f"thumbs/{iid}.jpg")
        # 22 个成功 + 1 个失败 = 23 个有记录；剩余 2 个未跑到该组合
        for index in range(1, 23):
            await _add_log(
                db,
                inspiration_id=f"sp-{index:02d}",
                model_name=MODEL_A,
                prompt_version=VERSION_A,
                task_id=task.id,
                tags=[("通勤风", "style", 0.8)],
            )
        await _add_log(
            db,
            inspiration_id="sp-23",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            error="超时",
        )
        await db.commit()
        task_id = task.id

    async with async_session() as db:
        preview = await review.get_apply_preview(db, task_id, COMBO_A_KEY)

    assert preview["material_count"] == 25
    assert preview["applicable_count"] == 22
    assert preview["skipped_no_log_count"] == 2
    assert preview["skipped_failed_count"] == 1
    assert preview["skipped_deleted_count"] == 0
    assert preview["skipped_no_tags_count"] == 0
    _assert_preview_balance(preview)
    assert len(preview["sample"]) == review.PREVIEW_SAMPLE_LIMIT == 20
    assert [s["inspiration_id"] for s in preview["sample"]] == [f"sp-{index:02d}" for index in range(1, 21)]


async def test_apply_preview_zero_tag_success_logs(client):
    """零标签成功日志（全空 JSON）不算可应用：计入 skipped_no_tags，应用同样排除。"""
    async with async_session() as db:
        for iid in ("zt-1", "zt-2", "zt-3", "zt-4"):
            await _add_material(db, iid)
        task = await _add_multi_task(db, total=8)  # 2 组合 × 4 素材
        # 组合 A：zt-1 成功且有标签；zt-2 成功但 0 标签；zt-3 失败；zt-4 无日志
        tagged_log_id = await _add_log(
            db,
            inspiration_id="zt-1",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            tags=[("黑色连衣裙", "item_type", 0.9)],
        )
        zero_tag_log_id = await _add_log(
            db,
            inspiration_id="zt-2",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
        )
        await _add_log(
            db,
            inspiration_id="zt-3",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            error="超时",
        )
        await db.commit()
        task_id = task.id

    async with async_session() as db:
        preview = await review.get_apply_preview(db, task_id, COMBO_A_KEY)
    ApplyPreviewOut.model_validate(preview)
    assert preview["material_count"] == 4
    assert preview["applicable_count"] == 1  # 仅 zt-1
    assert preview["skipped_no_tags_count"] == 1  # zt-2 成功但 0 标签
    assert preview["skipped_failed_count"] == 1  # zt-3 仅失败
    assert preview["skipped_no_log_count"] == 1  # zt-4 无日志
    assert preview["skipped_deleted_count"] == 0
    _assert_preview_balance(preview)
    assert [s["inspiration_id"] for s in preview["sample"]] == ["zt-1"]

    async with async_session() as db:
        applied = await review.create_apply_for_task(db, task_id, COMBO_A_KEY)
    assert applied["count"] == 1
    assert applied["skipped_count"] == 3  # 4 - 1（含零标签/失败/无日志）
    async with async_session() as db:
        apply_task = await db.get(TaskQueue, applied["task_id"])
    assert apply_task.result["log_ids"] == [tagged_log_id]
    assert zero_tag_log_id not in apply_task.result["log_ids"]


async def test_create_apply_rejects_combo_with_only_zero_tag_logs(client):
    """组合只有零标签成功日志：无可应用素材 → 400，不建批次/任务。"""
    async with async_session() as db:
        await _add_material(db, "zonly-1")
        task = await _add_multi_task(db, total=2)  # 2 组合 × 1 素材
        await _add_log(
            db,
            inspiration_id="zonly-1",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,  # 成功但 0 标签
        )
        await db.commit()
        task_id = task.id

    async with async_session() as db:
        preview = await review.get_apply_preview(db, task_id, COMBO_A_KEY)
    assert preview["material_count"] == 1
    assert preview["applicable_count"] == 0
    assert preview["skipped_no_tags_count"] == 1
    _assert_preview_balance(preview)

    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewError) as exc:
            await review.create_apply_for_task(db, task_id, COMBO_A_KEY)
        assert exc.value.status_code == 400
        assert "没有可应用的成功日志" in exc.value.message
    async with async_session() as db:
        batches = (await db.execute(select(AnalysisApplyBatch))).scalars().all()
    assert batches == []


async def test_apply_preview_errors(client):
    """预览错误态：任务不存在 404；未终态 409；非法/不存在组合 400；旧任务 400。"""
    task_id = await _seed_world()
    async with async_session() as db:
        with pytest.raises(review.AnalysisTaskNotFoundError):
            await review.get_apply_preview(db, 999999, COMBO_A_KEY)

        with pytest.raises(review.AnalysisReviewError) as exc:
            await review.get_apply_preview(db, task_id, "bad-format")
        assert exc.value.status_code == 400
        assert "格式错误" in exc.value.message

        with pytest.raises(review.AnalysisReviewError) as exc:
            await review.get_apply_preview(db, task_id, f"unknown-model|{VERSION_A}")
        assert exc.value.status_code == 400
        assert "不存在组合" in exc.value.message

        pending = await _add_multi_task(db, status="running")
        await db.commit()
        pending_id = pending.id

    async with async_session() as db:
        with pytest.raises(review.AnalysisTaskNotFinishedError) as exc:
            await review.get_apply_preview(db, pending_id, COMBO_A_KEY)
        assert exc.value.status_code == 409

    # 旧任务（日志 task_id=NULL）→ 400 旧任务提示
    async with async_session() as db:
        old_task = await _add_multi_task(db)
        await _add_material(db, "old-prev")
        await _add_log(
            db,
            inspiration_id="old-prev",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=None,
        )
        await db.commit()
        old_id = old_task.id
    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewError) as exc:
            await review.get_apply_preview(db, old_id, COMBO_A_KEY)
        assert exc.value.status_code == 400
        assert "旧任务" in exc.value.message


# ══════════════════════════════════════════════════════════════════════
# 四、create_apply_for_task
# ══════════════════════════════════════════════════════════════════════


async def test_create_apply_creates_batch_and_task(client):
    """应用成功日志 → 建批次（预置 skipped_count）+ apply_analysis 任务并互相关联。"""
    task_id = await _seed_world()
    async with async_session() as db:
        result = await review.create_apply_for_task(db, task_id, COMBO_A_KEY)

    ApplyTaskCreatedOut.model_validate(result)

    assert result["count"] == 2  # mat-1/mat-2
    assert result["skipped_count"] == 2  # material_count 4 - count 2（mat-3 失败、mat-4 无日志）
    assert result["message"] == f"已创建应用任务 #{result['task_id']}（2 个素材）"
    batch_id = result["batch_id"]
    apply_task_id = result["task_id"]

    async with async_session() as db:
        batch = await db.get(AnalysisApplyBatch, batch_id)
        apply_task = await db.get(TaskQueue, apply_task_id)
        logs = (
            (
                await db.execute(
                    select(AIAnalysisLog.id)
                    .where(
                        AIAnalysisLog.task_id == task_id,
                        AIAnalysisLog.model_name == MODEL_A,
                        AIAnalysisLog.prompt_version == VERSION_A,
                        AIAnalysisLog.error.is_(None),
                    )
                    .order_by(AIAnalysisLog.id.asc())
                )
            )
            .scalars()
            .all()
        )

    assert batch is not None
    assert batch.source_task_id == task_id
    assert batch.combo_key == COMBO_A_KEY
    assert batch.model_name == MODEL_A
    assert batch.prompt_label == "版本 #1"
    assert batch.status == "pending"
    assert batch.applied_count == 0
    assert batch.failed_count == 0
    assert batch.skipped_count == 2
    assert batch.apply_task_id == apply_task_id
    assert batch.rollback_task_id is None
    assert batch.snapshot is None

    assert apply_task is not None
    assert apply_task.type == "apply_analysis"
    assert apply_task.status == "pending"
    assert apply_task.priority == 0
    assert apply_task.max_retries == 0
    assert apply_task.total == 2
    assert apply_task.result == {
        "batch_id": batch_id,
        "mode": "apply",
        "log_ids": list(logs),
    }

    # 刚创建：latest_apply 返回 pending 批次，应用进行中不可回滚
    async with async_session() as db:
        comparison = await review.get_task_comparison(db, task_id)
    latest = comparison["latest_apply"]
    assert latest["id"] == batch_id
    assert latest["apply_task_id"] == apply_task_id
    assert latest["status"] == "pending"
    assert latest["can_rollback"] is False


async def test_create_apply_uses_latest_success_log_and_skips_deleted(client):
    """每素材取最新成功日志；已删除素材不计入应用（log_ids 不含其旧日志）。"""
    async with async_session() as db:
        await _add_material(db, "ul-1")
        await _add_material(db, "ul-2", deleted=True)
        task = await _add_multi_task(db, total=4)  # 2 组合 × 2 素材
        # ul-1 同组合有两条成功日志（旧/新），应取最新一条
        old_log_id = await _add_log(
            db,
            inspiration_id="ul-1",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            tags=[("旧标签", "style", 0.5)],
        )
        new_log_id = await _add_log(
            db,
            inspiration_id="ul-1",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            tags=[("黑色连衣裙", "item_type", 0.9)],
        )
        # ul-2 成功但素材已删除 → 跳过
        await _add_log(
            db,
            inspiration_id="ul-2",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            tags=[("通勤风", "style", 0.8)],
        )
        await db.commit()
        task_id = task.id

    async with async_session() as db:
        result = await review.create_apply_for_task(db, task_id, COMBO_A_KEY)

    assert result["count"] == 1
    assert result["skipped_count"] == 1  # material_count 2 - count 1
    async with async_session() as db:
        apply_task = await db.get(TaskQueue, result["task_id"])
        batch = await db.get(AnalysisApplyBatch, result["batch_id"])
    assert apply_task.result["log_ids"] == [new_log_id]
    assert old_log_id not in apply_task.result["log_ids"]
    assert batch.skipped_count == 1


async def test_create_apply_rejects_duplicate_and_allows_after_terminal(client):
    """同任务同组合已有进行中应用 → 409；任务终态后可再次应用（新批次、新快照）。"""
    task_id = await _seed_world()
    async with async_session() as db:
        first = await review.create_apply_for_task(db, task_id, COMBO_A_KEY)
        first_batch_id = first["batch_id"]
        first_task_id = first["task_id"]

    # 进行中重复提交 → 409 中文「已有应用任务进行中」
    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewConflictError) as exc:
            await review.create_apply_for_task(db, task_id, COMBO_A_KEY)
        assert exc.value.status_code == 409
        assert "已有应用任务进行中" in exc.value.message

    # 模拟首次应用完成（任务 success、批次 success、有快照）
    async with async_session() as db:
        apply_task = await db.get(TaskQueue, first_task_id)
        apply_task.status = "success"
        batch = await db.get(AnalysisApplyBatch, first_batch_id)
        batch.status = "success"
        batch.applied_count = 2
        batch.snapshot = SNAPSHOT_JSON
        batch.finished_at = utcnow()
        await db.commit()

    # 已有成功批次允许再次应用 → 新批次
    async with async_session() as db:
        second = await review.create_apply_for_task(db, task_id, COMBO_A_KEY)
    assert second["batch_id"] != first_batch_id
    assert second["batch_id"] > first_batch_id
    assert second["count"] == 2

    async with async_session() as db:
        comparison = await review.get_task_comparison(db, task_id)
    assert comparison["latest_apply"]["id"] == second["batch_id"]
    assert comparison["latest_apply"]["status"] == "pending"


async def test_create_apply_allows_retry_when_batch_stuck_but_task_failed(client):
    """批次卡 pending/running 但 apply 任务已 failed（worker 崩溃）→ 允许重新应用。"""
    task_id = await _seed_world()
    async with async_session() as db:
        crashed_task = await _add_apply_task(db, status="failed", total=2)
        await _add_batch(
            db,
            source_task_id=task_id,
            status="running",
            applied_count=1,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=crashed_task.id,
        )
        await db.commit()

    async with async_session() as db:
        result = await review.create_apply_for_task(db, task_id, COMBO_A_KEY)
    assert result["count"] == 2
    assert result["batch_id"] > 0


async def test_create_apply_allows_retry_when_pending_task_deleted(client):
    """同组合 pending 批次的 apply 任务被取消（物理删除）→ 非活跃，允许重新应用。"""
    task_id = await _seed_world()
    async with async_session() as db:
        pending_task = await _add_apply_task(db, status="pending", total=2)
        stale = await _add_batch(
            db,
            source_task_id=task_id,
            status="pending",
            applied_count=0,
            failed_count=0,
            skipped_count=2,
            snapshot=None,
            apply_task_id=pending_task.id,
        )
        await db.commit()
        stale_id, pending_task_id = stale.id, pending_task.id

    # 任务仍 pending：进行中 → 重复提交 409
    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewConflictError) as exc:
            await review.create_apply_for_task(db, task_id, COMBO_A_KEY)
        assert exc.value.status_code == 409
        assert "已有应用任务进行中" in exc.value.message

    # 物理删除任务（等价于 pending 取消）：批次不再卡「应用中」，允许重新提交
    async with async_session() as db:
        task_row = await db.get(TaskQueue, pending_task_id)
        await db.delete(task_row)
        await db.commit()

    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    assert data["latest_apply"]["id"] == stale_id
    assert data["latest_apply"]["status"] == "cancelled"
    assert data["latest_apply"]["can_rollback"] is False

    async with async_session() as db:
        retry = await review.create_apply_for_task(db, task_id, COMBO_A_KEY)
    assert retry["count"] == 2
    assert retry["batch_id"] > stale_id

    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    assert data["latest_apply"]["id"] == retry["batch_id"]
    assert data["latest_apply"]["status"] == "pending"
    by_id = {item["id"]: item for item in data["apply_batches"]}
    assert by_id[stale_id]["status"] == "cancelled"  # 旧批次不再卡 pending
    assert by_id[stale_id]["can_rollback"] is False
    assert by_id[retry["batch_id"]]["status"] == "pending"
    assert by_id[retry["batch_id"]]["can_rollback"] is False


async def test_create_rollback_rejects_when_other_batch_apply_active(client):
    """跨批次：另一批次的应用任务仍活跃时，本批次回滚被 409（含任务号/批次号）。"""
    task_id = await _seed_world()
    async with async_session() as db:
        a_task = await _add_apply_task(db, status="success", total=2)
        a = await _add_batch(
            db,
            source_task_id=task_id,
            status="success",
            applied_count=2,
            failed_count=0,
            skipped_count=2,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=a_task.id,
            finished_at=utcnow(),
        )
        await db.commit()
        a_id = a.id

    # 另一个组合的新批次 B：apply 任务 pending（活跃）
    async with async_session() as db:
        b_task = await _add_apply_task(db, status="pending", total=1)
        b = await _add_batch(
            db,
            source_task_id=task_id,
            status="pending",
            applied_count=0,
            failed_count=0,
            skipped_count=0,
            snapshot=None,
            apply_task_id=b_task.id,
        )
        await db.commit()
        b_id, b_task_id = b.id, b_task.id

    # 源任务下存在活跃 apply 任务 → 所有批次 can_rollback=false
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    by_id = {item["id"]: item for item in data["apply_batches"]}
    assert by_id[a_id]["can_rollback"] is False
    assert by_id[b_id]["can_rollback"] is False

    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewConflictError) as exc:
            await review.create_rollback_for_batch(db, a_id)
        assert exc.value.status_code == 409
        assert "尚未结束" in exc.value.message
        assert f"#{b_task_id}" in exc.value.message
        assert f"批次 #{b_id}" in exc.value.message

    # B 的 pending 任务被取消（物理删除）→ 非活跃；A 恢复可回滚；B 归一为 cancelled
    async with async_session() as db:
        task_row = await db.get(TaskQueue, b_task_id)
        await db.delete(task_row)
        await db.commit()
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    by_id = {item["id"]: item for item in data["apply_batches"]}
    assert by_id[a_id]["can_rollback"] is True
    assert by_id[b_id]["status"] == "cancelled"
    assert by_id[b_id]["can_rollback"] is False  # 无快照
    async with async_session() as db:
        rollback_a = await review.create_rollback_for_batch(db, a_id)
    assert rollback_a["count"] == 2


async def test_create_apply_rejects_while_rollback_in_progress(client):
    """该任务有回滚任务 pending/running 时，应用提交 → 409（避免并发覆盖标签）。"""
    task_id = await _seed_world()
    async with async_session() as db:
        apply_task = await _add_apply_task(db, status="success", total=2)
        rb_task = await _add_apply_task(db, status="pending", mode="rollback")
        await _add_batch(
            db,
            source_task_id=task_id,
            status="success",
            applied_count=2,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=apply_task.id,
            rollback_task_id=rb_task.id,
        )
        await db.commit()

    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewConflictError) as exc:
            await review.create_apply_for_task(db, task_id, COMBO_A_KEY)
        assert exc.value.status_code == 409
        assert "回滚任务" in exc.value.message
        assert "进行中" in exc.value.message


async def test_create_apply_rejects_no_usable_logs(client):
    """组合只有失败日志 / 成功素材已删除 / 组合不存在 → 400 中文，不建批次。"""
    async with async_session() as db:
        await _add_material(db, "nl-1")
        await _add_material(db, "nl-2", deleted=True)
        task = await _add_multi_task(db, total=4)
        # 组合 A：nl-1 失败；nl-2 成功但已删除
        await _add_log(
            db,
            inspiration_id="nl-1",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            error="超时",
        )
        await _add_log(
            db,
            inspiration_id="nl-2",
            model_name=MODEL_A,
            prompt_version=VERSION_A,
            task_id=task.id,
            tags=[("通勤风", "style", 0.8)],
        )
        # 组合 B：无任何日志
        await db.commit()
        task_id = task.id

    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewError) as exc:
            await review.create_apply_for_task(db, task_id, COMBO_A_KEY)
        assert exc.value.status_code == 400
        assert "没有可应用的成功日志" in exc.value.message

        with pytest.raises(review.AnalysisReviewError) as exc:
            await review.create_apply_for_task(db, task_id, COMBO_B_KEY)
        assert exc.value.status_code == 400
        assert "不存在组合" in exc.value.message

        with pytest.raises(review.AnalysisReviewError) as exc:
            await review.create_apply_for_task(db, task_id, "oops")
        assert exc.value.status_code == 400
        assert "格式错误" in exc.value.message

    async with async_session() as db:
        batches = (await db.execute(select(AnalysisApplyBatch))).scalars().all()
    assert batches == []


async def test_create_apply_blocks_other_combo_apply_while_active(client):
    """源任务已有进行中的应用任务时，不允许再提交另一个组合（避免快照/标签竞态）。"""
    task_id = await _seed_world()
    async with async_session() as db:
        first = await review.create_apply_for_task(db, task_id, COMBO_A_KEY)

    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewConflictError) as exc:
            await review.create_apply_for_task(db, task_id, COMBO_B_KEY)
    assert exc.value.status_code == 409
    assert "应用任务" in exc.value.message
    assert first["batch_id"] > 0


async def test_create_apply_rolls_back_batch_when_task_creation_fails(client, monkeypatch):
    """建任务抛异常：回滚事务，不残留批次/任务，返回 500 中文错误。"""
    task_id = await _seed_world()

    async def _boom(db, batch_id, log_ids, mode="apply", total=None):
        raise RuntimeError("模拟任务创建失败")

    monkeypatch.setattr(review, "create_apply_analysis_task", _boom)

    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewError) as exc:
            await review.create_apply_for_task(db, task_id, COMBO_A_KEY)
        assert exc.value.status_code == 500
        assert "创建应用任务失败" in exc.value.message

    async with async_session() as db:
        batches = (await db.execute(select(AnalysisApplyBatch))).scalars().all()
        apply_tasks = (
            (await db.execute(select(TaskQueue).where(TaskQueue.type == "apply_analysis"))).scalars().all()
        )
    assert batches == []
    assert apply_tasks == []


# ══════════════════════════════════════════════════════════════════════
# 五、create_rollback_for_batch
# ══════════════════════════════════════════════════════════════════════


async def _seed_success_batch(task_id: int) -> dict:
    """种一个「应用成功、可回滚」的批次（apply 任务 success、快照 2 条）。"""
    async with async_session() as db:
        apply_task = await _add_apply_task(db, status="success", total=2)
        batch = await _add_batch(
            db,
            source_task_id=task_id,
            status="success",
            applied_count=2,
            failed_count=0,
            skipped_count=2,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=apply_task.id,
            finished_at=utcnow(),
        )
        await db.commit()
        return {
            "batch_id": batch.id,
            "apply_task_id": apply_task.id,
            "source_task_id": task_id,
        }


async def test_create_rollback_creates_task_and_can_retry_after_failure(client):
    """回滚成功创建 apply_analysis(mode=rollback) 任务；失败后可重试（新 rollback 任务）。"""
    task_id = await _seed_world()
    seeded = await _seed_success_batch(task_id)
    batch_id = seeded["batch_id"]

    async with async_session() as db:
        result = await review.create_rollback_for_batch(db, batch_id)

    RollbackTaskCreatedOut.model_validate(result)

    assert result["batch_id"] == batch_id
    assert result["count"] == 2  # 快照条目数
    assert result["message"] == f"已创建回滚任务 #{result['task_id']}（2 个素材）"
    first_rb_task_id = result["task_id"]

    async with async_session() as db:
        rb_task = await db.get(TaskQueue, first_rb_task_id)
        batch = await db.get(AnalysisApplyBatch, batch_id)
    assert rb_task.type == "apply_analysis"
    assert rb_task.status == "pending"
    assert rb_task.priority == 0
    assert rb_task.max_retries == 0
    assert rb_task.total == 2
    # rollback payload 不含 log_ids（规格 §6）
    assert rb_task.result == {"batch_id": batch_id, "mode": "rollback"}
    assert batch.rollback_task_id == first_rb_task_id
    assert batch.status == "success"  # 回滚尚未成功，不改批次应用状态

    # 回滚进行中：latest_apply 显示 pending，can_rollback=false
    async with async_session() as db:
        comparison = await review.get_task_comparison(db, task_id)
    latest = comparison["latest_apply"]
    assert latest["rollback_task_id"] == first_rb_task_id
    assert latest["rollback_task_status"] == "pending"
    assert latest["can_rollback"] is False
    assert latest["status"] == "success"

    # 回滚进行中再次提交 → 409
    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewConflictError) as exc:
            await review.create_rollback_for_batch(db, batch_id)
        assert exc.value.status_code == 409
        assert "回滚任务" in exc.value.message

    # 模拟回滚任务失败：可重新发起回滚（新任务）
    async with async_session() as db:
        rb_task = await db.get(TaskQueue, first_rb_task_id)
        rb_task.status = "failed"
        await db.commit()

    async with async_session() as db:
        retry = await review.create_rollback_for_batch(db, batch_id)
    assert retry["task_id"] != first_rb_task_id
    assert retry["count"] == 2

    async with async_session() as db:
        batch = await db.get(AnalysisApplyBatch, batch_id)
        comparison = await review.get_task_comparison(db, task_id)
    assert batch.rollback_task_id == retry["task_id"]
    assert comparison["latest_apply"]["rollback_task_status"] == "pending"
    assert comparison["latest_apply"]["can_rollback"] is False


async def test_create_rollback_rejections(client):
    """回滚拒绝：批次不存在 404；无快照/已回滚 400；回滚中/应用未结束 409。"""
    task_id = await _seed_world()
    async with async_session() as db:
        with pytest.raises(review.AnalysisTaskNotFoundError) as exc:
            await review.create_rollback_for_batch(db, 999999)
        assert exc.value.status_code == 404
        assert "不存在" in exc.value.message

        # 无快照（None）
        no_snapshot = await _add_batch(db, source_task_id=task_id, applied_count=2, snapshot=None)
        # 空快照（"[]"）
        empty_snapshot = await _add_batch(db, source_task_id=task_id, applied_count=2, snapshot="[]")
        # 已回滚
        rolled_back = await _add_batch(
            db,
            source_task_id=task_id,
            status="rolled_back",
            applied_count=2,
            snapshot=SNAPSHOT_JSON,
            rolled_back_at=utcnow(),
        )
        # 回滚任务 pending/running
        rb_pending = await _add_apply_task(db, status="pending", mode="rollback")
        rb_running = await _add_apply_task(db, status="running", mode="rollback")
        rollback_pending = await _add_batch(
            db,
            source_task_id=task_id,
            applied_count=2,
            snapshot=SNAPSHOT_JSON,
            rollback_task_id=rb_pending.id,
        )
        rollback_running = await _add_batch(
            db,
            source_task_id=task_id,
            applied_count=2,
            snapshot=SNAPSHOT_JSON,
            rollback_task_id=rb_running.id,
        )
        # 应用任务仍在 running（用独立源任务隔离，避免被上面的回滚任务先行拦截）
        applying_source = await _add_multi_task(db)
        apply_running = await _add_apply_task(db, status="running", total=2)
        applying = await _add_batch(
            db,
            source_task_id=applying_source.id,
            status="running",
            applied_count=1,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=apply_running.id,
        )
        await db.commit()
        ids = {
            "no_snapshot": no_snapshot.id,
            "empty_snapshot": empty_snapshot.id,
            "rolled_back": rolled_back.id,
            "rollback_pending": rollback_pending.id,
            "rollback_running": rollback_running.id,
            "applying": applying.id,
        }

    for key in ("no_snapshot", "empty_snapshot"):
        async with async_session() as db:
            with pytest.raises(review.AnalysisReviewError) as exc:
                await review.create_rollback_for_batch(db, ids[key])
            assert exc.value.status_code == 400, key
            assert "快照" in exc.value.message

    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewError) as exc:
            await review.create_rollback_for_batch(db, ids["rolled_back"])
        assert exc.value.status_code == 400
        assert "已回滚" in exc.value.message

    for key in ("rollback_pending", "rollback_running"):
        async with async_session() as db:
            with pytest.raises(review.AnalysisReviewConflictError) as exc:
                await review.create_rollback_for_batch(db, ids[key])
            assert exc.value.status_code == 409, key
            assert "回滚任务" in exc.value.message

    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewConflictError) as exc:
            await review.create_rollback_for_batch(db, ids["applying"])
        assert exc.value.status_code == 409
        assert "尚未结束" in exc.value.message

    # 以上拒绝都不应创建任何 apply_analysis 任务或改动 rollback_task_id
    async with async_session() as db:
        rollback_pending = await db.get(AnalysisApplyBatch, ids["rollback_pending"])
        applying = await db.get(AnalysisApplyBatch, ids["applying"])
    assert rollback_pending.rollback_task_id is not None  # 仍是原来的 pending 任务
    assert applying.rollback_task_id is None


async def test_create_rollback_allows_crash_batch_with_snapshot_but_zero_applied(client):
    """崩溃恢复：快照已落库但 applied_count 仍为 0（apply 任务 failed）→ 仍可回滚。"""
    task_id = await _seed_world()
    async with async_session() as db:
        crashed_task = await _add_apply_task(db, status="failed", total=2)
        batch = await _add_batch(
            db,
            source_task_id=task_id,
            status="running",
            applied_count=0,
            snapshot=SNAPSHOT_JSON,
            apply_task_id=crashed_task.id,
        )
        await db.commit()
        batch_id = batch.id

    # 对比接口：批次状态归一为 failed，快照非空 → 可回滚（不要求 applied_count>0）
    async with async_session() as db:
        data = await review.get_task_comparison(db, task_id)
    latest = data["latest_apply"]
    assert latest["id"] == batch_id
    assert latest["status"] == "failed"
    assert latest["applied_count"] == 0
    assert latest["can_rollback"] is True

    # 回滚创建成功：total 取快照条目数
    async with async_session() as db:
        result = await review.create_rollback_for_batch(db, batch_id)
    assert result["count"] == 2
    async with async_session() as db:
        rb_task = await db.get(TaskQueue, result["task_id"])
        batch = await db.get(AnalysisApplyBatch, batch_id)
    assert rb_task.result == {"batch_id": batch_id, "mode": "rollback"}
    assert rb_task.total == 2
    assert batch.rollback_task_id == result["task_id"]


async def test_create_rollback_rolls_back_when_task_creation_fails(client, monkeypatch):
    """回滚任务创建失败：事务回滚，批次 rollback_task_id 保持原值，返回 500 中文错误。"""
    task_id = await _seed_world()
    seeded = await _seed_success_batch(task_id)
    batch_id = seeded["batch_id"]

    async def _boom(db, batch_id, log_ids, mode="apply", total=None):
        raise RuntimeError("模拟回滚任务创建失败")

    monkeypatch.setattr(review, "create_apply_analysis_task", _boom)

    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewError) as exc:
            await review.create_rollback_for_batch(db, batch_id)
        assert exc.value.status_code == 500
        assert "创建回滚任务失败" in exc.value.message

    async with async_session() as db:
        batch = await db.get(AnalysisApplyBatch, batch_id)
        rollback_tasks = (
            (await db.execute(select(TaskQueue).where(TaskQueue.type == "apply_analysis"))).scalars().all()
        )
    assert batch.rollback_task_id is None
    assert [t.id for t in rollback_tasks] == [seeded["apply_task_id"]]


# ══════════════════════════════════════════════════════════════════════
# 六、端到端：真实 apply_analysis 执行器 + 对比接口 latest_apply
# ══════════════════════════════════════════════════════════════════════


async def _tag_names(inspiration_id: str, *, source: str | None = None) -> set[str]:
    """读取素材当前关联的标签名集合（可按 source 过滤）。"""
    async with async_session() as db:
        stmt = (
            select(Tag.name)
            .join(InspirationTag, InspirationTag.tag_id == Tag.id)
            .where(InspirationTag.inspiration_id == inspiration_id)
        )
        if source is not None:
            stmt = stmt.where(InspirationTag.source == source)
        return set((await db.execute(stmt)).scalars().all())


async def test_apply_and_rollback_end_to_end_with_runner(client):
    """端到端：应用批次 → 执行 apply_analysis → latest_apply 可回滚 → 回滚完成。

    验证对比接口与真实执行器（feat-review-apply）的衔接：预置 skipped_count 累加、
    批次计数/状态、快照、can_rollback 与素材 AI 标签的实际替换/恢复。
    """
    from app.services.task_runners.apply_analysis import execute_apply_analysis

    task_id = await _seed_world()
    # 应用前：mat-1 有 1 个旧 AI 标签 + 1 个手动标签；mat-2 无标签
    async with async_session() as db:
        old_tag = await _get_or_create_tag(db, "旧AI标签", "style")
        manual_tag = await _get_or_create_tag(db, "手动标签", "style")
        await _link_tag(db, "mat-1", old_tag.id, source="ai_generated", confidence=0.66)
        await _link_tag(db, "mat-1", manual_tag.id, source="manual", confidence=1.0)
        await db.commit()

    # 1) 创建应用任务
    async with async_session() as db:
        applied = await review.create_apply_for_task(db, task_id, COMBO_A_KEY)
    batch_id = applied["batch_id"]
    apply_task_id = applied["task_id"]
    assert applied["count"] == 2
    assert applied["skipped_count"] == 2

    # 2) 执行 apply_analysis（worker 会负责置任务终态，这里手工模拟）
    async with async_session() as db:
        apply_task = await db.get(TaskQueue, apply_task_id)
        await execute_apply_analysis(db, apply_task)
        apply_task = await db.get(TaskQueue, apply_task_id)
        apply_task.status = "success"
        await db.commit()

    # 3) 素材标签已替换：旧 AI 标签被清、新 AI 标签写入、手动标签保留
    # 注：应用走 get_or_create_tag，会做同义词归一（「通勤风」→「通勤」），故断言归一后名称
    assert await _tag_names("mat-1", source="ai_generated") == {"黑色连衣裙", "通勤"}
    assert await _tag_names("mat-1", source="manual") == {"手动标签"}
    assert await _tag_names("mat-2", source="ai_generated") == {"黑色连衣裙"}

    # 4) 对比接口：latest_apply 为 success，计数正确（预置 skipped 2 + 运行期 0），可回滚
    async with async_session() as db:
        comparison = await review.get_task_comparison(db, task_id)
    latest = comparison["latest_apply"]
    assert latest["id"] == batch_id
    assert latest["apply_task_id"] == apply_task_id
    assert latest["status"] == "success"
    assert latest["applied_count"] == 2
    assert latest["failed_count"] == 0
    assert latest["skipped_count"] == 2
    assert latest["finished_at"] is not None
    assert latest["rolled_back_at"] is None
    assert latest["can_rollback"] is True
    assert latest["rollback_task_status"] is None

    async with async_session() as db:
        batch = await db.get(AnalysisApplyBatch, batch_id)
    snapshot = json.loads(batch.snapshot)
    assert {entry["inspiration_id"] for entry in snapshot} == {"mat-1", "mat-2"}

    # 5) 创建并执行回滚任务
    async with async_session() as db:
        rolled = await review.create_rollback_for_batch(db, batch_id)
    assert rolled["count"] == 2
    async with async_session() as db:
        rb_task = await db.get(TaskQueue, rolled["task_id"])
        await execute_apply_analysis(db, rb_task)
        rb_task = await db.get(TaskQueue, rolled["task_id"])
        rb_task.status = "success"
        await db.commit()

    # 6) 回滚后：AI 标签恢复应用前状态、手动标签保留
    assert await _tag_names("mat-1", source="ai_generated") == {"旧AI标签"}
    assert await _tag_names("mat-1", source="manual") == {"手动标签"}
    assert await _tag_names("mat-2", source="ai_generated") == set()

    # 7) 对比接口：批次 rolled_back，不可再回滚，再次回滚被拒绝（400）
    async with async_session() as db:
        comparison = await review.get_task_comparison(db, task_id)
    latest = comparison["latest_apply"]
    assert latest["status"] == "rolled_back"
    assert latest["rolled_back_at"] is not None
    assert latest["rollback_task_id"] == rolled["task_id"]
    assert latest["rollback_task_status"] == "success"
    assert latest["can_rollback"] is False

    async with async_session() as db:
        with pytest.raises(review.AnalysisReviewError) as exc:
            await review.create_rollback_for_batch(db, batch_id)
        assert exc.value.status_code == 400
        assert "已回滚" in exc.value.message
