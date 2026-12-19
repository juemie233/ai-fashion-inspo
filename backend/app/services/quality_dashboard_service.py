"""AI 质量审核数据服务：统计、灰区、Prompt A/B 与 CSV 导出。

从 ``app/routers/ai_quality.py`` 下沉查询/聚合实现；路由层保留参数解析和任务提交。
统计口径与历史实现一致。
"""

from __future__ import annotations

import csv
import io

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.inspiration import AIAnalysisLog, AIQualityReview, Inspiration


async def quality_stats_by_source(db: AsyncSession) -> dict[str, object]:
    """按素材来源统计审核通过率，用于发现「哪个采集源/平台质量差」。

    与 `/quality-stats` 同口径（图片 + 视频、排除垃圾桶），但按 `source_type` 分组，
    每组给出总数与三状态计数，`pass_rate` 只在「已判定的素材」上计算（pending 不进分母）。

    Returns:
        {"items": [{source_type, total, approved, rejected, pending, pass_rate}], ...}
    """
    result = await db.execute(
        select(
            Inspiration.source_type,
            func.coalesce(Inspiration.quality_status, "pending"),
            func.count(Inspiration.id),
        )
        .where(
            Inspiration.media_type.in_(("image", "video")),
            Inspiration.deleted_at.is_(None),
        )
        .group_by(Inspiration.source_type, func.coalesce(Inspiration.quality_status, "pending"))
    )

    grouped: dict[str, dict[str, int]] = {}
    for source_type, status, count in result.all():
        key = source_type or "unknown"
        bucket = grouped.setdefault(key, {"total": 0, "approved": 0, "rejected": 0, "pending": 0})
        bucket[status] = bucket.get(status, 0) + count
        bucket["total"] += count

    items = []
    for source_type, bucket in sorted(grouped.items(), key=lambda kv: -kv[1]["total"]):
        decided = bucket["approved"] + bucket["rejected"]
        items.append(
            {
                "source_type": source_type,
                "total": bucket["total"],
                "approved": bucket["approved"],
                "rejected": bucket["rejected"],
                "pending": bucket["pending"],
                # 只在已判定素材上算通过率：pending 混进分母会让「待审多」的来源显得质量差
                "pass_rate": round(bucket["approved"] / decided * 100, 1) if decided else 0,
            }
        )

    return {"items": items, "total": sum(i["total"] for i in items)}


async def quality_prompt_ab(db: AsyncSession) -> dict[str, object]:
    """按 prompt 指纹对比审核结果，回答「换 prompt 后通过率是不是变了」。

    分组依据是 `ai_quality_review.prompt_hash`（老 #5 落的指纹）：
    - 同一份 prompt → 同一组，可直接比较通过率；
    - 历史审核没有 hash（NULL），归到 `unknown` 组并标注，提醒「这组不可比」；
    - `pass_rate` 只在**已判定**样本上计算：失败/无法判定（pending）混进分母会让
      「模型不稳定的时期」看起来像是「prompt 变严了」。

    Returns:
        {"items": [{prompt_hash, total, approved, rejected, pending, pass_rate, known}], "count": n}
    """
    # 统计口径必须与 quality-stats-by-source 一样排除垃圾桶素材；否则已删除素材的
    # 历史审核仍会影响 prompt 通过率对比。
    prompt_key = func.coalesce(func.substr(AIQualityReview.prompt_hash, 1, 8), "unknown")
    result = await db.execute(
        select(
            prompt_key,
            AIQualityReview.result,
            func.count(AIQualityReview.id),
        )
        .join(AIAnalysisLog, AIQualityReview.log_id == AIAnalysisLog.id)
        .join(Inspiration, AIAnalysisLog.inspiration_id == Inspiration.id)
        .where(Inspiration.deleted_at.is_(None))
        .group_by(prompt_key, AIQualityReview.result)
    )

    grouped: dict[str, dict[str, int]] = {}
    for prompt_hash, status, count in result.all():
        key = prompt_hash or "unknown"
        bucket = grouped.setdefault(key, {"total": 0, "approved": 0, "rejected": 0, "pending": 0})
        bucket[status] = bucket.get(status, 0) + count
        bucket["total"] += count

    items = []
    for prompt_hash, bucket in sorted(grouped.items(), key=lambda kv: -kv[1]["total"]):
        decided = bucket["approved"] + bucket["rejected"]
        items.append(
            {
                # 分组时已按前 8 位聚合（与日志 prompt_version 写入口径一致）
                "prompt_hash": prompt_hash,
                "known": prompt_hash != "unknown",
                "total": bucket["total"],
                "approved": bucket["approved"],
                "rejected": bucket["rejected"],
                "pending": bucket["pending"],
                "pass_rate": round(bucket["approved"] / decided * 100, 1) if decided else 0,
            }
        )

    return {"items": items, "count": len(items)}


async def quality_gray(
    limit: int,
    db: AsyncSession,
) -> dict[str, object]:
    """列出「灰区」素材供**人工优先复审**：初筛器最没把握的那批。

    灰区定义：最近一次审核日志里初筛器给出的垃圾概率落在
    `0.5 <= confidence < quality_classifier_threshold` 区间 —— 模型差一点就判垃圾，
    这类样本人工看一眼的收益远高于随机抽样。

    Args:
        limit: 最多返回多少条（按置信度降序 = 越接近阈值越优先）

    Returns:
        {"items": [{id, confidence, quality_status, quality_reason_code}], "threshold": 0.9}
    """
    threshold = settings.quality_classifier_threshold
    # 同一素材可能有多条分析日志/多次复审：按素材取最新一条审核记录，
    # 不能按 log_id 各取最新，否则同一素材会重复出现并混入旧置信度。
    subq = (
        select(
            AIAnalysisLog.inspiration_id.label("inspiration_id"),
            func.max(AIQualityReview.id).label("latest_id"),
        )
        .join(AIQualityReview, AIQualityReview.log_id == AIAnalysisLog.id)
        .group_by(AIAnalysisLog.inspiration_id)
        .subquery()
    )
    result = await db.execute(
        select(
            Inspiration.id,
            AIQualityReview.confidence,
            Inspiration.quality_status,
            Inspiration.quality_reason_code,
        )
        .join(subq, subq.c.inspiration_id == Inspiration.id)
        .join(AIQualityReview, AIQualityReview.id == subq.c.latest_id)
        .where(
            Inspiration.deleted_at.is_(None),
            AIQualityReview.confidence.isnot(None),
            AIQualityReview.confidence >= 0.5,
            AIQualityReview.confidence < threshold,
        )
        .order_by(AIQualityReview.confidence.desc())
        .limit(limit)
    )
    items = [
        {
            "id": row[0],
            "confidence": row[1],
            "quality_status": row[2],
            "quality_reason_code": row[3],
        }
        for row in result.all()
    ]
    return {"items": items, "threshold": threshold, "count": len(items)}


async def quality_stats(
    include_trashed: bool,
    db: AsyncSession,
) -> dict[str, object]:
    """质量审核统计：待审核/已通过/已拒绝数量及通过率（图片 + 视频；视频按采样帧审核）。"""
    base_where = [Inspiration.media_type.in_(("image", "video"))]
    if not include_trashed:
        # 默认只看「活跃池」；自动入垃圾桶开启后 rejected 会被移出，数字骤降是预期，
        # 需要看历史全貌时传 include_trashed=true
        base_where.append(Inspiration.deleted_at.is_(None))

    result = await db.execute(
        select(
            func.coalesce(Inspiration.quality_status, "pending"),
            func.count(Inspiration.id),
        )
        .where(*base_where)
        .group_by(func.coalesce(Inspiration.quality_status, "pending"))
    )
    counts = {status: count for status, count in result.all()}

    pending = counts.get("pending", 0)
    approved = counts.get("approved", 0)
    rejected = counts.get("rejected", 0)
    total = pending + approved + rejected
    pass_rate = round(approved / (approved + rejected) * 100, 1) if (approved + rejected) > 0 else 0

    # 疑似 AI 生成素材数（与 quality_status 正交，独立统计）
    ai_result = await db.execute(
        select(func.count(Inspiration.id)).where(
            Inspiration.media_type.in_(("image", "video")),
            Inspiration.is_ai_generated.is_(True),
            Inspiration.deleted_at.is_(None),
        )
    )
    ai_generated = ai_result.scalar() or 0

    # 实测平均耗时（秒）：只统计成功的审核日志（失败项耗时无参考价值），
    # 供前端把「审核全部」的耗时从写死的 12.5 秒/张换成真实值
    avg_result = await db.execute(
        select(func.avg(AIAnalysisLog.processing_time_ms)).where(
            AIAnalysisLog.log_type == "quality_check",
            AIAnalysisLog.error.is_(None),
            AIAnalysisLog.processing_time_ms.isnot(None),
            # 只算**当前模型**的均值：换模型后混合平均会让 ETA 系统性失真
            AIAnalysisLog.model_version == settings.ollama_vision_model,
        )
    )
    avg_ms = avg_result.scalar()

    # 按结构化原因码分组（仅被拒素材）：驱动前端「按原因筛选」与质量看板
    reason_result = await db.execute(
        select(Inspiration.quality_reason_code, func.count(Inspiration.id))
        .where(
            Inspiration.media_type.in_(("image", "video")),
            Inspiration.deleted_at.is_(None),
            Inspiration.quality_status == "rejected",
        )
        .group_by(Inspiration.quality_reason_code)
    )
    reason_counts = {(code or "unknown"): count for code, count in reason_result.all()}

    return {
        "total": total,
        "pending": pending,
        "approved": approved,
        "rejected": rejected,
        "pass_rate": pass_rate,
        "ai_generated": ai_generated,
        "avg_seconds": round(float(avg_ms) / 1000, 1) if avg_ms else 0,
        # 被拒素材的原因分布：{not_outfit: 120, single_item: 33, ...}
        "reason_counts": reason_counts,
    }


async def export_quality_csv_content(db: AsyncSession) -> bytes:
    """导出质量审核结果 CSV（上限 10000 条，按审核时间倒序）。

    列：审核 ID / 素材 ID / 判定 / 原因码 / 原因 / 模型 / prompt 指纹（前 8 位）/ 初筛置信度 / 时间。
    带 BOM 让 Excel 正确识别中文；所有展示字段都过 `sanitize_csv_cell` 防公式注入
    （原因与备注来自模型输出，属不可信内容）。
    """

    from app.utils.csv_safety import sanitize_csv_cell

    rows = (
        await db.execute(
            select(
                AIQualityReview.id,
                AIAnalysisLog.inspiration_id,
                AIQualityReview.result,
                Inspiration.quality_reason_code,
                AIQualityReview.reason,
                AIQualityReview.model_name,
                AIQualityReview.prompt_hash,
                AIQualityReview.confidence,
                AIQualityReview.reviewed_at,
            )
            .join(AIAnalysisLog, AIQualityReview.log_id == AIAnalysisLog.id)
            .outerjoin(Inspiration, AIAnalysisLog.inspiration_id == Inspiration.id)
            .order_by(AIQualityReview.id.desc())
            .limit(10000)
        )
    ).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        ["审核ID", "素材ID", "判定", "原因码", "原因", "模型", "prompt指纹", "初筛置信度", "时间"]
    )
    for row in rows:
        writer.writerow(
            [
                sanitize_csv_cell(str(x)) if x is not None else ""
                for x in (
                    row[0],
                    row[1],
                    row[2],
                    row[3],
                    row[4],
                    row[5],
                    (row[6] or "")[:8],
                    row[7],
                    row[8].isoformat() if row[8] else "",
                )
            ]
        )
    csv_bytes = output.getvalue().encode("utf-8-sig")  # BOM 让 Excel 正确识别中文
    return csv_bytes
