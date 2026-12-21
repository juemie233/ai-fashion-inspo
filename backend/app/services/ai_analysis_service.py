"""AI 分析路由的业务逻辑层：分析触发校验、队列统计、历史记录、结果对比。

本模块只负责「数据访问 + 业务规则」，不包含任何 HTTP 层逻辑：
- 触发分析前的素材校验（是否存在 / 是否为图片）
- 分析队列、历史记录的查询与统计
- 历史详情 / 结果对比的数据组装（含多记录批量对比、应用到素材）

路由层（routers/ai_analysis.py）负责解析参数、捕获本模块异常并转为 HTTPException。
"""

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inspiration import (
    AIAnalysisLog,
    Inspiration,
    analysis_log_filter as _analysis_log_filter,
)
from app.services.analysis_history_service import (
    AIAnalysisNotFoundError as AIAnalysisNotFoundError,
    AnalysisRetryTarget as AnalysisRetryTarget,
    _applied_log_condition as _applied_log_condition,
    _build_analysis_item as _build_analysis_item,
    _chunk_ids as _chunk_ids,
    _failed_error_condition as _failed_error_condition,
    _log_status as _log_status,
    _normalize_apply_tags as _normalize_apply_tags,
    _parse_iso_dt as _parse_iso_dt,
    _retry_target_from_row as _retry_target_from_row,
    _success_error_condition as _success_error_condition,
    apply_analysis_to_material as apply_analysis_to_material,
    compare_logs_batch as compare_logs_batch,
    delete_analysis_log as delete_analysis_log,
    delete_analysis_logs_batch as delete_analysis_logs_batch,
    delete_failed_logs as delete_failed_logs,
    export_analysis_history as export_analysis_history,
    get_analysis_comparison as get_analysis_comparison,
    get_analysis_detail as get_analysis_detail,
    get_analysis_history as get_analysis_history,
    get_batch_retry_targets as get_batch_retry_targets,
    get_failed_analysis_targets as get_failed_analysis_targets,
    get_history_model_names as get_history_model_names,
    get_history_prompt_names as get_history_prompt_names,
    get_history_prompt_versions as get_history_prompt_versions,
    get_inspiration_preview_map as get_inspiration_preview_map,
    get_latest_analysis_retry_target as get_latest_analysis_retry_target,
    get_latest_video_frame_snapshot as get_latest_video_frame_snapshot,
    parse_frame_details as parse_frame_details,
    restore_previous_ai_state as restore_previous_ai_state,
    snapshot_previous_ai_state as snapshot_previous_ai_state,
)

logger = logging.getLogger(__name__)


async def get_analysis_queue_stats(db: AsyncSession) -> dict:
    """统计分析队列状态：总图片数 / 已分析 / 未分析 / 失败。"""
    # 已分析过（仅统计标签分析日志且素材仍存在，排除质量审核日志）
    analyzed = await db.execute(
        select(func.count(func.distinct(AIAnalysisLog.inspiration_id)))
        .select_from(AIAnalysisLog)
        .join(Inspiration, AIAnalysisLog.inspiration_id == Inspiration.id)
        .where(
            _analysis_log_filter(),
            Inspiration.media_type.in_(("image", "video")),
            Inspiration.deleted_at.is_(None),
        )
    )
    analyzed_count = analyzed.scalar() or 0

    # 总素材数（图片 + 视频——视频经首关键帧参与分析，排除垃圾桶）
    total = await db.execute(
        select(func.count())
        .select_from(Inspiration)
        .where(
            Inspiration.media_type.in_(("image", "video")),
            Inspiration.deleted_at.is_(None),
        )
    )
    total_count = total.scalar() or 0

    # 失败的 — 只看每个素材的最新分析日志（排除质量审核日志与垃圾桶素材）
    latest_log_sub = (
        select(
            AIAnalysisLog.inspiration_id,
            func.max(AIAnalysisLog.id).label("max_id"),
        )
        .join(Inspiration, AIAnalysisLog.inspiration_id == Inspiration.id)
        .where(
            _analysis_log_filter(),
            Inspiration.media_type.in_(("image", "video")),
            Inspiration.deleted_at.is_(None),
        )
        .group_by(AIAnalysisLog.inspiration_id)
        .subquery()
    )
    failed = await db.execute(
        select(func.count())
        .select_from(AIAnalysisLog)
        .join(
            latest_log_sub,
            AIAnalysisLog.id == latest_log_sub.c.max_id,
        )
        .where(_failed_error_condition())
    )
    failed_count = failed.scalar() or 0

    # 未分析 — 口径与 batch_analyze 的「已分析跳过」条件一致：没有任何
    # 成功日志（error IS NULL）的素材都算未分析，**含分析失败过的素材**
    # （失败素材可通过「分析全部未分析」被批量重跑，不必只走单条 retry）。
    # 注意：analyzed_count 为「有过日志」（attempted），二者可重叠（失败素材）。
    # 成功素材必须限定在现存图片素材内（join Inspiration 过滤），否则历史
    # 删除素材的日志会把计数抬高，导致 unanalyzed 恒为 0、批量分析按钮被误禁用。
    success_log_sub = (
        select(AIAnalysisLog.inspiration_id)
        .join(Inspiration, AIAnalysisLog.inspiration_id == Inspiration.id)
        .where(
            _analysis_log_filter(),
            _success_error_condition(),
            _applied_log_condition(),
            Inspiration.media_type.in_(("image", "video")),
            Inspiration.deleted_at.is_(None),
        )
        .distinct()
    )
    analyzed_success = (
        await db.execute(select(func.count()).select_from(success_log_sub.subquery()))
    ).scalar() or 0
    unanalyzed_count = max(0, total_count - analyzed_success)

    return {
        "total": total_count,
        "analyzed": analyzed_count,
        "unanalyzed": unanalyzed_count,
        "failed": failed_count,
    }


async def get_inflight_analysis_ids(db: AsyncSession) -> set[str]:
    """收集所有「分析中/排队中」的素材 ID。

    判定口径：素材 ID 出现在任一**未完成**（pending/running/paused）的
    batch_analyze / multi_analyze 任务的 result.inspiration_ids 中。

    2026-11-16（task-9）起单图分析也创建 batch_analyze 任务（不再有 API 进程内存
    队列），本函数是「分析中」的**唯一真值来源**：单图/批量/重试各入口在调度前
    都用它排除已在进行中的素材，避免同一素材被多个任务重复分析。

    含 paused：暂停中的任务仍认领素材（恢复后继续），不能让新任务重复调度。
    """
    from app.models.task import TaskQueue

    rows = await db.execute(
        select(TaskQueue.result).where(
            TaskQueue.type.in_(("batch_analyze", "multi_analyze")),
            TaskQueue.status.in_(("pending", "running", "paused")),
        )
    )
    ids: set[str] = set()
    for (result,) in rows:
        if isinstance(result, dict):
            for iid in result.get("inspiration_ids") or []:
                ids.add(iid)
    return ids


async def get_unanalyzed_ids(
    db: AsyncSession,
    skip_ids: set[str] | None = None,
    limit: int | None = None,
) -> list[str]:
    """返回所有未分析的素材 ID 列表（图片 + 视频，视频经首关键帧分析）。

    口径：没有任何「成功」标签分析日志（error IS NULL）的素材，
    **含分析失败过的素材**（与批量任务执行时的已分析跳过条件一致，
    失败素材可被「分析全部未分析」重新纳入批量分析）。

    额外排除「进行中」的素材，避免重复分析：已进入任一未完成 batch_analyze /
    multi_analyze 任务（DB 任务队列）的素材。``skip_ids`` 保留为可选的额外排除集
    （调用方自定义），当前路由层不再传内存队列 ID。

    ``limit``（2026-11-27）用于「批量分析最多取 N 个」：直接下推到 SQL ``LIMIT``，
    调用方不再先取全量 ID 再在 Python 里截断；``None`` = 全部（兼容旧行为）。
    """
    analyzed_success_sub = (
        select(AIAnalysisLog.inspiration_id)
        .where(
            _analysis_log_filter(),
            _success_error_condition(),
            _applied_log_condition(),
        )
        .distinct()
    )
    inflight = await get_inflight_analysis_ids(db)
    excluded = inflight | (skip_ids or set())
    query = select(Inspiration.id).where(
        Inspiration.id.notin_(analyzed_success_sub),
        Inspiration.id.notin_(list(excluded)),
        Inspiration.media_type.in_(("image", "video")),
        Inspiration.deleted_at.is_(None),
    )
    # 下推到 SQL 层：limit 只在调用方明确要求时生效，None 保持旧行为（全量）
    if limit is not None:
        query = query.limit(limit)
    result = await db.execute(query)
    return [row[0] for row in result]
