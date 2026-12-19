"""AI 分析路由的业务逻辑层：分析触发校验、队列统计、历史记录、结果对比。

本模块只负责「数据访问 + 业务规则」，不包含任何 HTTP 层逻辑：
- 触发分析前的素材校验（是否存在 / 是否为图片）
- 分析队列、历史记录的查询与统计
- 历史详情 / 结果对比的数据组装（含多记录批量对比、应用到素材）

路由层（routers/ai_analysis.py）负责解析参数、捕获本模块异常并转为 HTTPException。
"""

import json
import logging
from datetime import datetime, UTC
from typing import Any, NamedTuple

from sqlalchemy import ColumnElement, and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.models.inspiration import (
    AIAnalysisLog,
    AIAnalysisTag,
    AIQualityReview,
    Inspiration,
    NOT_DELETED,
    analysis_log_filter as _analysis_log_filter,
)
from app.models.tag import InspirationTag, Tag
from app.services.ai_parser import parse_analysis_response
from app.services.ai_tag_saver import (
    clear_ai_tags,
    iter_extracted_tags,
    link_tag,
)
from app.services.tag_service import get_or_create_tag
from app.utils.time import format_utc

logger = logging.getLogger(__name__)


class AnalysisRetryTarget(NamedTuple):
    """失败重试目标：携带原失败日志的模型 / Prompt 版本 / apply_tags 语义。

    为什么不能只返回 (素材 ID, 文件路径)：重试组合分析失败项时若丢失模型与 Prompt
    上下文，会被静默改用默认模型 + 默认 Prompt + apply_tags=True 重跑（口径被悄悄
    改掉，且可能把组合结果写成正式标签）。这里保留原日志的可恢复上下文，由
    路由层按组合分组重建任务。
    """

    inspiration_id: str
    file_path: str | None
    model_name: str
    prompt_version: str | None
    apply_tags: bool


def _success_error_condition() -> ColumnElement[bool]:
    """成功日志条件：error 为空（NULL 或空串；空串为历史遗留口径）。"""
    return or_(AIAnalysisLog.error.is_(None), AIAnalysisLog.error == "")


def _failed_error_condition() -> ColumnElement[bool]:
    """失败日志条件：error 非空且非空串（error="" 不算失败）。"""
    return and_(AIAnalysisLog.error.isnot(None), AIAnalysisLog.error != "")


def _applied_log_condition() -> ColumnElement[bool]:
    """「真正应用到素材」的日志条件：apply_tags 为 True 或旧数据 NULL。

    apply_tags=False 的组合分析只写日志与快照、不改素材标签，不能算作
    「素材已分析」；旧数据没有该列时由迁移回填 True，这里同时兼容 NULL。
    """
    return or_(
        AIAnalysisLog.apply_tags.is_(None),
        AIAnalysisLog.apply_tags.is_(True),
    )


def _normalize_apply_tags(value: bool | None) -> bool:
    """把三态 apply_tags 归一为布尔：旧数据 NULL 视为 True（已应用）。"""
    return True if value is None else bool(value)


def _log_status(error: str | None) -> str:
    """日志状态：error 为空（NULL/空串）即成功，其余为失败。"""
    return "error" if (error is not None and error != "") else "success"


def _chunk_ids(ids: list[int], size: int = 500) -> list[list[int]]:
    """按 SQLite 变量上限分片 ID 列表（500/片，留足余量）。"""
    return [ids[i:i + size] for i in range(0, len(ids), size)]


class AIAnalysisNotFoundError(Exception):
    """AI 分析相关记录不存在（路由层转为 404）。"""

    def __init__(self, message: str = "记录未找到") -> None:
        super().__init__(message)
        self.message = message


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
        select(func.count()).select_from(Inspiration).where(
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
        select(func.count()).select_from(AIAnalysisLog).join(
            latest_log_sub,
            AIAnalysisLog.id == latest_log_sub.c.max_id,
        ).where(_failed_error_condition())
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
        await db.execute(
            select(func.count()).select_from(success_log_sub.subquery())
        )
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


def _parse_iso_dt(value: str) -> datetime:
    """将 ISO 时间字符串解析为 naive UTC datetime（与 DB 存储口径一致）。

    带时区的时间会先换算到 UTC 再剥离时区，避免直接 replace 导致筛选窗口
    偏移（如东八区 23:59 被当作 UTC 23:59 提前 8 小时截断）。
    """
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt


async def get_analysis_history(
    db: AsyncSession,
    page: int,
    size: int,
    status: str | None,
    model_name: str | None,
    inspiration_id: str | None,
    start_date: str | None = None,
    end_date: str | None = None,
    sort_by: str | None = None,
    prompt_version: str | None = None,
) -> dict:
    """分页查询分析历史记录（仅标签分析，排除质量审核日志），返回 items + total。

    支持时间范围筛选（start_date / end_date，ISO 字符串）、耗时排序
    （sort_by=time_asc|time_desc）与提示词版本筛选（prompt_version，内容哈希）。
    """
    query = (
        select(AIAnalysisLog)
        .join(Inspiration, AIAnalysisLog.inspiration_id == Inspiration.id)
        .where(_analysis_log_filter(), NOT_DELETED)
    )
    if status == "success":
        query = query.where(_success_error_condition())
    elif status == "error":
        query = query.where(_failed_error_condition())
    if model_name:
        query = query.where(AIAnalysisLog.model_name == model_name)
    if prompt_version:
        query = query.where(AIAnalysisLog.prompt_version == prompt_version)
    if inspiration_id:
        query = query.where(AIAnalysisLog.inspiration_id.contains(inspiration_id))
    if start_date:
        query = query.where(AIAnalysisLog.created_at >= _parse_iso_dt(start_date))
    if end_date:
        end_dt = _parse_iso_dt(end_date)
        # 纯日期（YYYY-MM-DD）扩展到当天结束，避免丢失结束日当天的记录
        if len(end_date.strip()) == 10:
            end_dt = end_dt.replace(hour=23, minute=59, second=59)
        query = query.where(AIAnalysisLog.created_at <= end_dt)

    if sort_by == "time_asc":
        query = query.order_by(
            AIAnalysisLog.processing_time_ms.asc(), AIAnalysisLog.id.asc()
        )
    elif sort_by == "time_desc":
        query = query.order_by(
            AIAnalysisLog.processing_time_ms.desc(), AIAnalysisLog.id.desc()
        )
    else:
        # id tie-breaker：同一秒创建的多条日志（批量/组合分析高频发生）
        # 若无稳定次序，翻页会出现重复/漏记录。
        query = query.order_by(
            AIAnalysisLog.created_at.desc(), AIAnalysisLog.id.desc()
        )

    # 总数
    count_query = select(func.count()).select_from(query.subquery())
    total = (await db.execute(count_query)).scalar() or 0

    # 分页
    query = query.offset((page - 1) * size).limit(size)
    result = await db.execute(query)
    logs = result.scalars().all()

    # 批量预加载关联素材（避免 N+1）
    insp_ids = [log.inspiration_id for log in logs]
    insp_map: dict[str, Inspiration] = {}
    if insp_ids:
        insp_result = await db.execute(
            select(Inspiration).where(Inspiration.id.in_(insp_ids))
        )
        insp_map = {i.id: i for i in insp_result.scalars().all()}

    # 批量预加载各日志「本次提取的标签」结构化快照（而非素材当前全量标签），
    # 避免失败日志误展示历史成功分析留下的标签
    log_ids = [log.id for log in logs]
    snap_map: dict[int, list[dict]] = {}
    if log_ids:
        snap_result = await db.execute(
            select(AIAnalysisTag.log_id, Tag.name, Tag.category)
            .join(Tag, AIAnalysisTag.tag_id == Tag.id)
            .where(AIAnalysisTag.log_id.in_(log_ids))
        )
        for log_id, tag_name, tag_cat in snap_result:
            snap_map.setdefault(log_id, []).append(
                {"name": tag_name, "category": tag_cat}
            )

    # 只有「无结构化标签快照的成功旧日志」才需要 raw_response。按需批量二次取，
    # 正常分页/导出不加载整段模型原始输出，避免把万条日志全文塞进内存。
    fallback_ids = [
        log.id
        for log in logs
        if not snap_map.get(log.id) and not log.error
    ]
    raw_map: dict[int, str] = {}
    if fallback_ids:
        raw_result = await db.execute(
            select(AIAnalysisLog.id, AIAnalysisLog.raw_response).where(
                AIAnalysisLog.id.in_(fallback_ids)
            )
        )
        raw_map = {
            log_id: raw
            for log_id, raw in raw_result.all()
            if raw
        }

    items = []
    for log in logs:
        insp = insp_map.get(log.inspiration_id)
        # 标签列只展示「本条日志」提取的标签：结构化快照优先；
        # 无快照的成功日志回退到解析 raw_response（兼容结构化存储上线前的旧数据）
        log_tags = snap_map.get(log.id, [])
        raw_response = raw_map.get(log.id)
        if not log_tags and not log.error and raw_response:
            from app.services.ai_parser import parse_analysis_response

            parsed = parse_analysis_response(raw_response)
            seen: set[str] = set()
            for name, category, _conf in iter_extracted_tags(parsed):
                if name not in seen:
                    seen.add(name)
                    log_tags.append({"name": name, "category": category})
        items.append({
            "id": log.id,
            "inspiration_id": log.inspiration_id,
            "model_name": log.model_name,
            "prompt_version": log.prompt_version,
            "apply_tags": _normalize_apply_tags(log.apply_tags),
            "log_type": log.log_type or "analysis",
            "thumbnail_path": insp.thumbnail_path if insp else None,
            "file_path": insp.file_path if insp else None,
            "processing_time_ms": log.processing_time_ms,
            "error": log.error,
            "status": _log_status(log.error),
            "created_at": format_utc(log.created_at),
            "tags": log_tags,
        })

    return {"items": items, "total": total, "page": page, "size": size}


async def export_analysis_history(
    db: AsyncSession,
    status: str | None,
    model_name: str | None,
    inspiration_id: str | None,
    start_date: str | None,
    end_date: str | None,
    sort_by: str | None,
    prompt_version: str | None = None,
) -> list[dict]:
    """导出分析历史（不分页，上限 10000 条），复用列表过滤与排序逻辑。"""
    result = await get_analysis_history(
        db, 1, 10000, status, model_name, inspiration_id,
        start_date, end_date, sort_by, prompt_version,
    )
    return result["items"]


def _retry_target_from_row(row: Any) -> AnalysisRetryTarget:
    """由查询行（inspiration_id, file_path, media_type, model_name,
    prompt_version, apply_tags）组装重试目标。"""
    return AnalysisRetryTarget(
        inspiration_id=row[0],
        file_path=row[1] if row[2] == "image" else None,
        model_name=row[3] or "",
        prompt_version=row[4],
        apply_tags=_normalize_apply_tags(row[5]),
    )


async def get_failed_analysis_targets(db: AsyncSession) -> list[AnalysisRetryTarget]:
    """查询每个素材最新日志为失败的记录，返回携带原分析上下文的重试目标列表。

    子查询：每个素材的最新标签分析日志 ID（排除质量审核日志）；只把 error
    非空且非空串的日志当失败（统一 error 空串规范后，``error=""`` 不再算失败）。
    视频素材的文件路径返回 None（重试时由执行器懒解析关键帧）。

    返回的 :class:`AnalysisRetryTarget` 保留 model_name / prompt_version /
    apply_tags，供路由层按「默认单模型」与「组合」分组重试，避免组合失败被
    默认模型 + 默认 Prompt + apply_tags=True 重跑。
    """
    latest_log = (
        select(AIAnalysisLog.inspiration_id, func.max(AIAnalysisLog.id).label("max_id"))
        .where(_analysis_log_filter())
        .group_by(AIAnalysisLog.inspiration_id)
        .subquery()
    )
    result = await db.execute(
        select(
            AIAnalysisLog.inspiration_id,
            Inspiration.file_path,
            Inspiration.media_type,
            AIAnalysisLog.model_name,
            AIAnalysisLog.prompt_version,
            AIAnalysisLog.apply_tags,
        )
        .join(Inspiration, AIAnalysisLog.inspiration_id == Inspiration.id)
        .join(latest_log, (AIAnalysisLog.inspiration_id == latest_log.c.inspiration_id)
              & (AIAnalysisLog.id == latest_log.c.max_id))
        .where(_failed_error_condition())
        .where(Inspiration.media_type.in_(("image", "video")))
        .where(Inspiration.deleted_at.is_(None))
        .order_by(AIAnalysisLog.id.asc())
    )
    return [_retry_target_from_row(r) for r in result.all()]


async def get_latest_analysis_retry_target(
    db: AsyncSession, inspiration_id: str
) -> AnalysisRetryTarget | None:
    """读取素材某条标签分析日志的重试上下文（单素材重试入口用）。

    优先取**最近一条失败**的标签分析日志（保留原失败日志的模型/Prompt/apply_tags
    语义）；没有失败日志时退回最新一条标签分析日志（用户显式强制重跑）；仍没有
    则返回 None（按默认单模型 / 当前 Prompt / apply_tags=True 重跑即可）。
    不存在的素材/垃圾桶素材由路由层先行校验。
    """
    base = (
        select(
            AIAnalysisLog.inspiration_id,
            Inspiration.file_path,
            Inspiration.media_type,
            AIAnalysisLog.model_name,
            AIAnalysisLog.prompt_version,
            AIAnalysisLog.apply_tags,
        )
        .join(Inspiration, AIAnalysisLog.inspiration_id == Inspiration.id)
        .where(
            _analysis_log_filter(),
            AIAnalysisLog.inspiration_id == inspiration_id,
            Inspiration.deleted_at.is_(None),
            Inspiration.media_type.in_(("image", "video")),
        )
    )
    # 先找最近失败日志
    failed_result = await db.execute(
        base.where(_failed_error_condition())
        .order_by(AIAnalysisLog.created_at.desc(), AIAnalysisLog.id.desc())
        .limit(1)
    )
    row = failed_result.first()
    if row is None:
        latest_result = await db.execute(
            base.order_by(AIAnalysisLog.created_at.desc(), AIAnalysisLog.id.desc()).limit(1)
        )
        row = latest_result.first()
    return _retry_target_from_row(row) if row else None


async def delete_analysis_logs_batch(db: AsyncSession, log_ids: list[int]) -> int:
    """批量删除分析历史记录，返回删除数量（仅标签分析日志，不删质量审核日志）。"""
    if not log_ids:
        return 0
    deleted = 0
    for chunk in _chunk_ids(list(dict.fromkeys(log_ids))):
        result = await db.execute(
            delete(AIAnalysisLog).where(
                _analysis_log_filter(),
                AIAnalysisLog.id.in_(chunk),
            )
        )
        deleted += result.rowcount or 0
    await db.commit()
    return deleted


async def get_batch_retry_targets(
    db: AsyncSession, log_ids: list[int]
) -> list[AnalysisRetryTarget]:
    """根据日志 ID 查询可重试目标（图片 + 视频），返回带原日志上下文的目标列表。

    - 只接受标签分析日志（``_analysis_log_filter()``，排除质量审核日志）；
    - 排除垃圾桶素材；视频文件路径返回 None（重试时懒解析关键帧）；
    - 保留 model_name / prompt_version / apply_tags，供路由层按组合分组重试；
    - 同一素材的不同组合日志各返回一条（重试时各组合分别重跑），由路由层去重分组。
    """
    if not log_ids:
        return []
    targets: list[AnalysisRetryTarget] = []
    for chunk in _chunk_ids(list(dict.fromkeys(log_ids))):
        result = await db.execute(
            select(
                AIAnalysisLog.inspiration_id,
                Inspiration.file_path,
                Inspiration.media_type,
                AIAnalysisLog.model_name,
                AIAnalysisLog.prompt_version,
                AIAnalysisLog.apply_tags,
            )
            .join(Inspiration, AIAnalysisLog.inspiration_id == Inspiration.id)
            .where(
                _analysis_log_filter(),
                AIAnalysisLog.id.in_(chunk),
                Inspiration.media_type.in_(("image", "video")),
                Inspiration.deleted_at.is_(None),
            )
            .order_by(AIAnalysisLog.id.asc())
        )
        targets.extend(_retry_target_from_row(r) for r in result.all())
    return targets


async def get_history_model_names(db: AsyncSession) -> list[str]:
    """获取分析历史中出现过的所有模型名称（排除质量审核日志）。"""
    result = await db.execute(
        select(AIAnalysisLog.model_name)
        .where(_analysis_log_filter())
        .distinct()
        .order_by(AIAnalysisLog.model_name)
    )
    return [row[0] for row in result]


async def delete_failed_logs(db: AsyncSession) -> int:
    """删除所有失败的标签分析日志（排除质量审核日志），返回删除数量。"""
    result = await db.execute(
        delete(AIAnalysisLog).where(
            _analysis_log_filter(),
            _failed_error_condition(),
        )
    )
    count = result.rowcount
    if count:
        await db.commit()
    return count


def parse_frame_details(raw: str | None) -> dict[str, Any] | None:
    """解析/清洗视频帧级分析快照 JSON；损坏或非视频日志返回 None。

    返回结构：``{version, duration_seconds, frames: [...]}``，每帧包含
    frame_index/frame_path/frame_name/timestamp_seconds/success/error/tags。
    对脏数据逐项容错（丢弃非法帧/标签），保证前端与旧日志兼容。
    """
    if not raw or not isinstance(raw, str):
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        logger.debug("解析 frame_details 失败（按无快照处理）: %s", exc)
        return None
    if not isinstance(data, dict):
        return None
    raw_frames = data.get("frames")
    if not isinstance(raw_frames, list):
        return None
    frames: list[dict[str, Any]] = []
    for item in raw_frames:
        if not isinstance(item, dict):
            continue
        frame_index = item.get("frame_index")
        if not isinstance(frame_index, int) or isinstance(frame_index, bool):
            continue
        raw_tags = item.get("tags")
        tags: list[dict[str, Any]] = []
        if isinstance(raw_tags, list):
            for tag in raw_tags:
                if not isinstance(tag, dict):
                    continue
                name = tag.get("name")
                if not isinstance(name, str) or not name:
                    continue
                raw_conf = tag.get("confidence", 0.0)
                confidence = (
                    round(float(raw_conf), 4)
                    if isinstance(raw_conf, (int, float))
                    and not isinstance(raw_conf, bool)
                    else 0.0
                )
                tags.append({
                    "name": name,
                    "category": str(tag.get("category") or ""),
                    "confidence": confidence,
                })
        raw_ts = item.get("timestamp_seconds")
        timestamp = (
            round(float(raw_ts), 3)
            if isinstance(raw_ts, (int, float))
            and not isinstance(raw_ts, bool)
            else None
        )
        error = item.get("error")
        frames.append({
            "frame_index": frame_index,
            "frame_path": item.get("frame_path") if isinstance(item.get("frame_path"), str) else None,
            "frame_name": item.get("frame_name") if isinstance(item.get("frame_name"), str) else None,
            "timestamp_seconds": timestamp,
            "success": bool(item.get("success")),
            "error": error if isinstance(error, str) and error else None,
            "tags": tags,
        })
    if not frames:
        return None
    duration_raw = data.get("duration_seconds")
    duration = (
        round(float(duration_raw), 3)
        if isinstance(duration_raw, (int, float))
        and not isinstance(duration_raw, bool)
        and float(duration_raw) > 0
        else None
    )
    version_raw = data.get("version")
    version = version_raw if isinstance(version_raw, int) else 1
    raw_fp = data.get("keyframes_fingerprint")
    fingerprint = raw_fp if isinstance(raw_fp, dict) else None
    return {
        "version": version,
        "duration_seconds": duration,
        "keyframes_fingerprint": fingerprint,
        "frames": frames,
    }


async def get_latest_video_frame_snapshot(
    db: AsyncSession, inspiration_id: str
) -> dict[str, Any] | None:
    """取素材最近一次已应用的成功视频帧级快照（含日志元信息），无则返回 None。

    详情页关键帧条带用：只认已应用到素材的日志（排除组合分析 apply_tags=False），
    避免把只写快照的组合分析帧当作素材标签依据。
    """
    result = await db.execute(
        select(
            AIAnalysisLog.id,
            AIAnalysisLog.model_name,
            AIAnalysisLog.created_at,
            AIAnalysisLog.frame_details,
            AIAnalysisLog.apply_tags,
        )
        .where(
            AIAnalysisLog.inspiration_id == inspiration_id,
            _analysis_log_filter(),
            _applied_log_condition(),
            _success_error_condition(),
            AIAnalysisLog.frame_details.isnot(None),
        )
        .order_by(AIAnalysisLog.created_at.desc(), AIAnalysisLog.id.desc())
        .limit(1)
    )
    row = result.first()
    if not row:
        return None
    snapshot = parse_frame_details(row.frame_details)
    if not snapshot or not snapshot.get("frames"):
        return None
    frames = snapshot["frames"]
    return {
        "log_id": row.id,
        "model_name": row.model_name,
        "created_at": format_utc(row.created_at),
        "version": snapshot.get("version", 1),
        "duration_seconds": snapshot.get("duration_seconds"),
        "keyframes_fingerprint": snapshot.get("keyframes_fingerprint"),
        "frames": frames,
        "frame_count": len(frames),
        "success_count": sum(1 for frame in frames if frame["success"]),
        "failed_count": sum(1 for frame in frames if not frame["success"]),
    }


async def get_analysis_detail(db: AsyncSession, log_id: int) -> dict | None:
    """查询单条分析日志的详细信息（含关联标签、素材信息、解析结果与结构化快照），不存在返回 None。"""
    detail_result = await db.execute(
        select(AIAnalysisLog)
        .options(
            undefer(AIAnalysisLog.raw_response),
            undefer(AIAnalysisLog.frame_details),
        )
        .where(AIAnalysisLog.id == log_id)
    )
    log = detail_result.scalar_one_or_none()
    if not log:
        return None

    # 获取关联的标签（素材当前全量标签）
    tag_result = await db.execute(
        select(Tag.name, Tag.category, InspirationTag.confidence)
        .join(Tag, InspirationTag.tag_id == Tag.id)
        .where(InspirationTag.inspiration_id == log.inspiration_id)
    )
    tags = [
        {"name": row.name, "category": row.category, "confidence": round(row.confidence, 2)}
        for row in tag_result
    ]

    # 结构化快照：本次分析提取的标签（按日志追溯）
    snapshot_result = await db.execute(
        select(Tag.name, Tag.category, AIAnalysisTag.confidence)
        .join(Tag, AIAnalysisTag.tag_id == Tag.id)
        .where(AIAnalysisTag.log_id == log.id)
        .order_by(AIAnalysisTag.id)
    )
    structured_tags = [
        {"name": row.name, "category": row.category, "confidence": round(row.confidence, 2)}
        for row in snapshot_result
    ]
    # 结构化质量审核结果（quality_check 日志）
    review_result = await db.execute(
        select(AIQualityReview)
        .where(AIQualityReview.log_id == log.id)
        .order_by(AIQualityReview.id)
    )
    quality_reviews = [
        {
            "result": r.result,
            "reason": r.reason,
            "reviewed_at": format_utc(r.reviewed_at),
        }
        for r in review_result.scalars().all()
    ]

    # 获取素材信息
    insp = await db.get(Inspiration, log.inspiration_id)
    detail = {
        "id": log.id,
        "inspiration_id": log.inspiration_id,
        "model_name": log.model_name,
        "prompt_version": log.prompt_version,
        "apply_tags": _normalize_apply_tags(log.apply_tags),
        "model_version": log.model_version,
        "log_type": log.log_type or "analysis",
        "raw_response": log.raw_response,
        "processing_time_ms": log.processing_time_ms,
        "error": log.error,
        "status": _log_status(log.error),
        "created_at": format_utc(log.created_at),
        "thumbnail_path": insp.thumbnail_path if insp else None,
        "file_path": insp.file_path if insp else None,
        "media_type": insp.media_type if insp else None,
        "frame_details": parse_frame_details(log.frame_details),
        "tags": tags,
        "structured_tags": structured_tags,
        "quality_reviews": quality_reviews,
    }

    # 尝试解析 raw_response 中的 JSON 便于前端展示
    parsed = None
    if log.raw_response:
        from app.services.ai_parser import parse_analysis_response
        parsed = parse_analysis_response(log.raw_response) or None
    detail["parsed_response"] = parsed

    # 历史详情弹窗应展示「该次分析提取的标签」而非素材当前标签。旧日志没有
    # ai_extracted_tags 快照时，从解析后的 raw_response 恢复（仅成功日志）；
    # 失败日志不猜标签，避免把历史失败误显示成有标签。
    extracted_tags = list(structured_tags)
    if (
        not extracted_tags
        and not log.error
        and (log.log_type or "analysis") == "analysis"
    ):
        parsed_tags: dict[str, dict] = {}
        for name, category, confidence in iter_extracted_tags(parsed or {}):
            if name not in parsed_tags:
                parsed_tags[name] = {
                    "name": name,
                    "category": category,
                    "confidence": round(confidence, 2),
                }
        extracted_tags = list(parsed_tags.values())
    detail["extracted_tags"] = extracted_tags

    return detail


async def delete_analysis_log(db: AsyncSession, log_id: int) -> bool:
    """删除指定标签分析日志，返回是否删除成功（质量审核日志不在此接口删除）。"""
    result = await db.execute(
        select(AIAnalysisLog).where(
            AIAnalysisLog.id == log_id,
            _analysis_log_filter(),
        )
    )
    log = result.scalar_one_or_none()
    if not log:
        return False
    await db.delete(log)
    await db.commit()
    return True


async def get_inspiration_preview_map(
    db: AsyncSession, inspiration_ids: list[str]
) -> dict[str, dict]:
    """批量查询素材的缩略图/文件路径，返回 {素材 ID: {"thumbnail_path": ..., "file_path": ...}}。"""
    if not inspiration_ids:
        return {}
    result = await db.execute(
        select(Inspiration.id, Inspiration.thumbnail_path, Inspiration.file_path)
        .where(Inspiration.id.in_(inspiration_ids))
    )
    return {r[0]: {"thumbnail_path": r[1], "file_path": r[2]} for r in result}


def _build_analysis_item(log: AIAnalysisLog, structured_tags: list[str] | None) -> dict:
    """将单条分析日志转换为对比视图条目（结构化快照优先，否则实时解析）。"""
    from app.services.ai_parser import parse_analysis_response

    parsed = parse_analysis_response(log.raw_response) if log.raw_response else {}
    # 结构化快照优先（精确记录本次提取）；否则回退到实时解析
    tags = structured_tags
    if tags is None:
        tags = sorted({
            tag_name
            for tag_name, _cat, _conf in iter_extracted_tags(parsed)
        })
    return {
        "id": log.id,
        "model_name": log.model_name,
        "prompt_version": log.prompt_version,
        "apply_tags": _normalize_apply_tags(log.apply_tags),
        "model_version": log.model_version,
        "processing_time_ms": log.processing_time_ms,
        "error": log.error,
        "status": _log_status(log.error),
        "created_at": format_utc(log.created_at),
        "parsed_response": parsed,
        "structured_tags": tags,
        "tags_count": {
            "style": len(parsed.get("style") or []),
            "items": len(parsed.get("items") or []),
            "fit": len(parsed.get("fit") or []),
            "wear_style": len(parsed.get("wear_style") or []),
            "attributes": len(parsed.get("attributes") or []),
            "design_detail": len(parsed.get("design_detail") or []),
            "material": len(parsed.get("material") or []),
            "atmosphere": len(parsed.get("atmosphere") or []),
            "expression": len(parsed.get("expression") or []),
            "leg_posture": len(parsed.get("leg_posture") or []),
            "colors": len(parsed.get("dominant_colors") or []),
        },
    }


async def get_analysis_comparison(db: AsyncSession, inspiration_id: str) -> dict:
    """获取同一素材的所有历史分析结果，用于并排对比。

    返回：
    - analyses: 每次分析的详情列表（按时间排序）
    - tag_diff: 各次分析间的标签差异（新增/消失/共同）
    - time_comparison: 耗时对比数据

    无分析记录时抛 AIAnalysisNotFoundError。
    """
    # 获取该素材的所有分析日志（排除质量审核日志）
    result = await db.execute(
        select(AIAnalysisLog)
        .options(undefer(AIAnalysisLog.raw_response))
        .where(
            _analysis_log_filter(),
            AIAnalysisLog.inspiration_id == inspiration_id,
        )
        # (created_at, id) 稳定排序：组合分析同一素材会在极短时间写入多条日志，
        # 仅按 created_at 排序在时间相同/精度不足时顺序不确定，tag_diff 会漂移。
        .order_by(AIAnalysisLog.created_at.asc(), AIAnalysisLog.id.asc())
    )
    logs = result.scalars().all()

    if len(logs) < 1:
        raise AIAnalysisNotFoundError("该素材暂无分析记录")

    insp = await db.get(Inspiration, inspiration_id)

    # 批量加载各日志的结构化标签快照（若存在），优先用于对比
    log_ids = [log.id for log in logs]
    snapshot_map: dict[int, list[str]] = {}
    if log_ids:
        snap_result = await db.execute(
            select(AIAnalysisTag.log_id, Tag.name)
            .join(Tag, AIAnalysisTag.tag_id == Tag.id)
            .where(AIAnalysisTag.log_id.in_(log_ids))
        )
        for snap_log_id, tag_name in snap_result:
            snapshot_map.setdefault(snap_log_id, []).append(tag_name)

    analyses = [
        _build_analysis_item(log, snapshot_map.get(log.id)) for log in logs
    ]

    # 标签差异对比：只取**成功**日志（error 为空），且至少 2 条才计算。
    # 失败日志没有可信标签，混进 first/last 会把「历史失败」误算成标签差异。
    tag_diff = None
    success_analyses = [a for a in analyses if a["status"] == "success"]
    if len(success_analyses) >= 2:
        first_tags = set(success_analyses[0]["structured_tags"])
        last_tags = set(success_analyses[-1]["structured_tags"])
        tag_diff = {
            "first_analysis_id": success_analyses[0]["id"],
            "last_analysis_id": success_analyses[-1]["id"],
            "added": sorted(list(last_tags - first_tags)),
            "removed": sorted(list(first_tags - last_tags)),
            "common": sorted(list(first_tags & last_tags)),
        }

    # 耗时对比
    time_comparison = [
        {
            "analysis_id": a["id"],
            "model_name": a["model_name"],
            "processing_time_ms": a["processing_time_ms"],
            "created_at": a["created_at"],
        }
        for a in analyses
    ]

    return {
        "inspiration_id": inspiration_id,
        "thumbnail_path": insp.thumbnail_path if insp else None,
        "file_path": insp.file_path if insp else None,
        "analyses": analyses,
        "analyses_count": len(analyses),
        "tag_diff": tag_diff,
        "time_comparison": time_comparison,
    }


async def get_history_prompt_versions(db: AsyncSession) -> list[dict]:
    """获取分析历史中出现过的所有提示词版本（内容哈希）及记录数，供前端筛选。"""
    result = await db.execute(
        select(
            AIAnalysisLog.prompt_version,
            func.count().label("count"),
        )
        .where(
            _analysis_log_filter(),
            AIAnalysisLog.prompt_version.isnot(None),
        )
        .group_by(AIAnalysisLog.prompt_version)
        .order_by(func.max(AIAnalysisLog.id).desc())
    )
    return [
        {"prompt_version": row.prompt_version, "count": row.count}
        for row in result.all()
    ]


async def compare_logs_batch(db: AsyncSession, log_ids: list[int]) -> dict:
    """按日志 ID 批量对比多条分析记录（多模型 × 多提示词组合分析结果对比）。

    仅支持同一素材的记录（跨素材抛 ValueError）。返回每条记录的基本信息、
    结构化标签快照（含置信度）、标签差异（全部记录共有的标签 + 差异标签
    及其出现的记录）与耗时对比。

    抛出:
        AIAnalysisNotFoundError: 记录不存在
        ValueError: 非法 ID（bool/非整数）/ 重复 ID 去重后不足 2 条 / 跨素材 /
            已删除素材
    """
    if not log_ids:
        raise ValueError("请提供要对比的分析记录 ID")
    # 去重并拒绝 bool（bool 是 int 子类，True/False 会被误当成 1/0）与非整数
    normalized_ids: list[int] = []
    for raw_id in log_ids:
        if isinstance(raw_id, bool) or not isinstance(raw_id, int):
            raise ValueError("记录 ID 必须为整数")
        if raw_id not in normalized_ids:
            normalized_ids.append(raw_id)
    log_ids = normalized_ids
    if len(log_ids) < 2:
        raise ValueError("至少选择 2 条不同的分析记录才能对比")

    result = await db.execute(
        select(AIAnalysisLog)
        .options(undefer(AIAnalysisLog.raw_response))
        .where(
            _analysis_log_filter(),
            AIAnalysisLog.id.in_(log_ids),
        )
    )
    logs_by_id = {log.id: log for log in result.scalars().all()}
    missing = [lid for lid in log_ids if lid not in logs_by_id]
    if missing:
        raise AIAnalysisNotFoundError(f"分析记录未找到: {missing}")
    # 按传入顺序排列，保证前端并排展示顺序与用户勾选一致
    logs = [logs_by_id[lid] for lid in log_ids]

    inspiration_ids = {log.inspiration_id for log in logs}
    if len(inspiration_ids) > 1:
        raise ValueError("仅支持对比同一素材的分析记录，请重新勾选")
    inspiration_id = logs[0].inspiration_id

    insp = await db.get(Inspiration, inspiration_id)
    if insp is None or insp.deleted_at is not None:
        raise ValueError("素材不存在或已移入垃圾桶，无法对比")

    # 批量加载结构化标签快照（含类别与置信度）
    snap_result = await db.execute(
        select(AIAnalysisTag.log_id, Tag.name, Tag.category, AIAnalysisTag.confidence)
        .join(Tag, AIAnalysisTag.tag_id == Tag.id)
        .where(AIAnalysisTag.log_id.in_(log_ids))
        .order_by(AIAnalysisTag.id)
    )
    snap_map: dict[int, list[dict]] = {}
    for log_id, tag_name, tag_cat, conf in snap_result:
        snap_map.setdefault(log_id, []).append(
            {"name": tag_name, "category": tag_cat, "confidence": round(conf, 2)}
        )

    analyses: list[dict] = []
    for log in logs:
        tags = snap_map.get(log.id)
        if not tags and not log.error and log.raw_response:
            # 无快照的成功日志回退到实时解析（兼容结构化存储上线前的旧数据）
            parsed = parse_analysis_response(log.raw_response)
            seen: set[str] = set()
            tags = []
            for name, category, conf in iter_extracted_tags(parsed):
                if name not in seen:
                    seen.add(name)
                    tags.append(
                        {"name": name, "category": category, "confidence": round(conf, 2)}
                    )
        analyses.append({
            "id": log.id,
            "inspiration_id": log.inspiration_id,
            "model_name": log.model_name,
            "prompt_version": log.prompt_version,
            "apply_tags": _normalize_apply_tags(log.apply_tags),
            "processing_time_ms": log.processing_time_ms,
            "error": log.error,
            "status": _log_status(log.error),
            "created_at": format_utc(log.created_at),
            "tags": tags or [],
        })

    # 标签差异：common = 所有成功记录共有的标签；
    # differing = 只出现在部分记录中的标签（附出现该标签的记录 ID，供高亮）
    success_analyses = [a for a in analyses if a["status"] == "success"]
    tag_diff: dict | None = None
    if len(success_analyses) >= 2:
        tag_sets = [
            {t["name"] for t in a["tags"]} for a in success_analyses
        ]
        common = sorted(set.intersection(*tag_sets)) if tag_sets else []
        union = sorted(set.union(*tag_sets)) if tag_sets else []
        differing = []
        for name in union:
            if name in common:
                continue
            present_ids = [
                a["id"] for a in success_analyses
                if any(t["name"] == name for t in a["tags"])
            ]
            differing.append({"name": name, "log_ids": present_ids})
        tag_diff = {
            "common": common,
            "differing": differing,
            "common_analysis_ids": [a["id"] for a in success_analyses],
        }

    time_comparison = [
        {
            "analysis_id": a["id"],
            "model_name": a["model_name"],
            "prompt_version": a["prompt_version"],
            "processing_time_ms": a["processing_time_ms"],
            "created_at": a["created_at"],
        }
        for a in analyses
    ]

    return {
        "inspiration_id": inspiration_id,
        "thumbnail_path": insp.thumbnail_path if insp else None,
        "file_path": insp.file_path if insp else None,
        "analyses": analyses,
        "analyses_count": len(analyses),
        "tag_diff": tag_diff,
        "time_comparison": time_comparison,
    }


async def apply_analysis_to_material(db: AsyncSession, log_id: int) -> dict:
    """把某条分析记录的提取标签应用到素材（覆盖 AI 标签，保留手动标签）。

    业务规则：
    - 仅「成功」的标签分析记录可应用（失败记录 / 质量审核记录拒绝）；
    - 先清除素材既有 AI 标签关联（source=ai_generated），再写入本次快照标签，
      保证素材 AI 标签唯一；手动标签（manual）与种子标签关联不受影响；
    - 标签按名称取自结构化快照（无快照时回退解析 raw_response）。
    - 同时按 raw_response 恢复 dominant_colors（与 _update_dominant_colors 同口径，
      失败忽略，不阻断标签应用）；提交后登记文本向量重建（失败仅警告）。

    返回:
        {"inspiration_id": 素材 ID, "applied": 应用标签数}

    抛出:
        AIAnalysisNotFoundError: 记录不存在
        ValueError: 记录不可应用（失败记录 / 无标签 / 素材已删除等）
    """
    apply_result = await db.execute(
        select(AIAnalysisLog)
        .options(undefer(AIAnalysisLog.raw_response))
        .where(AIAnalysisLog.id == log_id)
    )
    log = apply_result.scalar_one_or_none()
    if not log:
        raise AIAnalysisNotFoundError("分析记录未找到")
    if (log.log_type or "analysis") != "analysis":
        raise ValueError("仅标签分析记录可应用到素材")
    if log.error:
        raise ValueError("失败的分析记录没有可应用的标签，请先重试分析")

    insp = await db.get(Inspiration, log.inspiration_id)
    if not insp or insp.deleted_at is not None:
        raise ValueError("素材不存在或已移入垃圾桶，无法应用标签")

    # 解析一次 raw_response：既用于无快照时回退取标签，也用于恢复主色调
    parsed: dict = {}
    if log.raw_response:
        parsed = parse_analysis_response(log.raw_response) or {}

    # 优先取结构化快照；无快照时回退解析原始响应（仅复用仍然存在的标签，
    # 不因应用历史日志而把已删除的标签重新创建出来）。
    snap_result = await db.execute(
        select(Tag.name, Tag.category, AIAnalysisTag.confidence)
        .join(Tag, AIAnalysisTag.tag_id == Tag.id)
        .where(AIAnalysisTag.log_id == log.id)
    )
    snapshot_tags = [(r.name, r.category, r.confidence) for r in snap_result.all()]
    if snapshot_tags:
        tags_to_apply = snapshot_tags
    elif parsed:
        raw_tags = list(iter_extracted_tags(parsed))
        raw_names = list({name for name, _category, _confidence in raw_tags})
        existing_tags: dict[str, str] = {}
        if raw_names:
            existing_result = await db.execute(
                select(Tag.name, Tag.category).where(Tag.name.in_(raw_names))
            )
            existing_tags = {row.name: row.category for row in existing_result.all()}
        tags_to_apply = [
            (name, existing_tags[name], confidence)
            for name, _category, confidence in raw_tags
            if name in existing_tags
        ]
    else:
        tags_to_apply = []

    if not tags_to_apply:
        raise ValueError("该记录没有提取到任何标签，无法应用")

    # 覆盖语义：清掉既有 AI 标签关联后写入本次结果（手动标签保留）
    await clear_ai_tags(db, log.inspiration_id)
    applied = 0
    seen: set[str] = set()
    for name, category, confidence in tags_to_apply:
        if name in seen:
            continue
        seen.add(name)
        tag = await get_or_create_tag(db, name, category, "ai_generated")
        await link_tag(db, log.inspiration_id, tag.id, confidence=confidence or 0.8)
        applied += 1

    # 这条日志的标签已经被人工应用到素材：把它记为「已应用」，否则
    # get_unanalyzed_ids / analysis_status 会把组合分析日志当成未应用，
    # 素材仍显示未分析、批量分析还会再次覆盖它。原值由批量应用快照保存，
    # 回滚时 restore_previous_ai_state 会恢复（见 log_apply_tags）。
    log.apply_tags = True

    # 主色调恢复：与标签写入在同一提交点落库，但用 savepoint 隔离——
    # 主色调解析/更新失败只警告，不能把已写入的标签一起回滚。
    if parsed:
        try:
            from app.services.ai_service.analyze import _update_dominant_colors

            async with db.begin_nested():
                await _update_dominant_colors(db, log.inspiration_id, parsed)
        except Exception as color_err:
            logger.warning(
                f"应用分析记录 #{log_id} 恢复主色调失败（忽略，不影响标签应用）: {color_err}"
            )

    await db.commit()

    # 标签已变化：登记文本向量重建（攒批队列；失败仅警告）。
    # 不用 rebuild_inspiration_vectors 同步重建：apply 是 HTTP 请求，
    # 同步跑 CLIP/嵌入会阻塞响应；enqueue 与标签变更链路（tag_crud 等）一致。
    try:
        from app.services.task_runners.vector_backfill import enqueue_vector_backfills

        await enqueue_vector_backfills(db, [log.inspiration_id])
        # 未达攒批阈值时登记行不自动提交，此处补一次提交，保证登记持久化
        await db.commit()
    except Exception as vec_err:
        logger.warning(
            f"应用分析记录 #{log_id} 后登记向量重建失败（忽略，不影响标签应用）: {vec_err}"
        )
        try:
            await db.rollback()
        except Exception as rollback_err:
            logger.debug(
                "apply_analysis_to_material 向量登记失败后回滚异常（预期降级）：%s",
                rollback_err,
            )
    logger.info(
        f"已把分析记录 #{log_id} 的 {applied} 个标签应用到素材 {log.inspiration_id}"
    )
    return {"inspiration_id": log.inspiration_id, "applied": applied}


async def snapshot_previous_ai_state(
    db: AsyncSession, inspiration_id: str
) -> dict | None:
    """记录素材当前的 AI 标签关联与主色调（批量应用前的回滚快照）。

    口径：
    - 只记录 ``source=ai_generated`` 的标签关联（手动/种子标签不受批量应用影响，
      也无需回滚）；
    - ``dominant_colors`` 原样记录字符串或 NULL；
    - 素材不存在或已移入垃圾桶返回 None（调用方计入 skipped，不写入快照）。

    返回:
        ``{"tags": [{"tag_id": int, "confidence": float}], "dominant_colors": str | None}``；
        素材不存在/已删除时返回 None。
    """
    insp_row = (
        await db.execute(
            select(Inspiration.deleted_at, Inspiration.dominant_colors).where(
                Inspiration.id == inspiration_id
            )
        )
    ).first()
    if insp_row is None or insp_row.deleted_at is not None:
        return None
    tag_rows = (
        await db.execute(
            select(InspirationTag.tag_id, InspirationTag.confidence)
            .where(
                InspirationTag.inspiration_id == inspiration_id,
                InspirationTag.source == "ai_generated",
            )
            .order_by(InspirationTag.tag_id)
        )
    ).all()
    return {
        "tags": [
            {
                "tag_id": int(tag_id),
                "confidence": float(confidence) if confidence is not None else 1.0,
            }
            for tag_id, confidence in tag_rows
        ],
        "dominant_colors": insp_row.dominant_colors,
    }


async def restore_previous_ai_state(
    db: AsyncSession, inspiration_id: str, previous: dict
) -> tuple[bool, int]:
    """按应用前快照恢复素材的 AI 标签关联与主色调（回滚用）。

    规则：
    - 素材不存在或已在垃圾桶：返回 ``(False, 0)``，不修改任何数据（调用方计入 skipped）；
    - 先清除当前 AI 标签关联（``source=ai_generated``），手动/种子标签保留；
    - 按快照 ``tag_id`` 查 ``tags`` 表：仍存在则重新关联并保留原 ``confidence``，
      已删除的标签跳过并计入缺失数；
    - 恢复 ``dominant_colors``（原样字符串或 NULL）；
    - 提交后登记文本向量回填（与 ``apply_analysis_to_material`` 同口径，失败仅警告）。

    返回:
        ``(是否已恢复, 缺失标签数)``。缺失标签不视为恢复失败——素材其余状态正常回滚。

    抛出:
        ValueError: 快照条目格式无效（无法安全恢复）。
    """
    if not isinstance(previous, dict):
        raise ValueError("应用前快照格式无效：应为对象")
    raw_tags = previous.get("tags", [])
    if raw_tags is None:
        raw_tags = []
    if not isinstance(raw_tags, list):
        raise ValueError("应用前快照格式无效：tags 应为列表")

    insp_row = (
        await db.execute(
            select(Inspiration.deleted_at, Inspiration.dominant_colors).where(
                Inspiration.id == inspiration_id
            )
        )
    ).first()
    if insp_row is None or insp_row.deleted_at is not None:
        return False, 0

    # 解析快照标签：同 tag_id 只恢复一次（取较高置信度），无效条目按缺失处理
    tag_conf: dict[int, float] = {}
    invalid_tag_entries = 0
    for entry in raw_tags:
        if not isinstance(entry, dict):
            invalid_tag_entries += 1
            continue
        raw_tag_id = entry.get("tag_id")
        if raw_tag_id is None:
            invalid_tag_entries += 1
            continue
        try:
            tag_id = int(raw_tag_id)
        except (TypeError, ValueError):
            invalid_tag_entries += 1
            continue
        raw_conf = entry.get("confidence", 1.0)
        try:
            confidence = float(raw_conf) if raw_conf is not None else 1.0
        except (TypeError, ValueError):
            confidence = 1.0
        tag_conf[tag_id] = max(confidence, tag_conf.get(tag_id, confidence))

    try:
        await clear_ai_tags(db, inspiration_id)
        existing_ids: set[int] = set()
        for chunk in _chunk_ids(list(tag_conf)):
            rows = await db.execute(select(Tag.id).where(Tag.id.in_(chunk)))
            existing_ids.update(row[0] for row in rows.all())
        missing = invalid_tag_entries
        restored_tags = 0
        for tag_id, confidence in tag_conf.items():
            if tag_id not in existing_ids:
                missing += 1
                continue
            await link_tag(db, inspiration_id, tag_id, confidence=confidence)
            restored_tags += 1
        await db.execute(
            update(Inspiration)
            .where(Inspiration.id == inspiration_id)
            .values(dominant_colors=previous.get("dominant_colors"))
        )
        # 批量应用时记录原日志是否已应用；回滚同步恢复，避免「回滚后仍显示已分析」
        # 或「应用后仍显示未分析」。老快照没有这些字段时保持兼容跳过。
        raw_log_id = previous.get("log_id")
        if raw_log_id is not None and "log_apply_tags" in previous:
            try:
                log_id_value = int(raw_log_id)
            except (TypeError, ValueError):
                log_id_value = None
            if log_id_value is not None:
                await db.execute(
                    update(AIAnalysisLog)
                    .where(
                        AIAnalysisLog.id == log_id_value,
                        AIAnalysisLog.inspiration_id == inspiration_id,
                    )
                    .values(apply_tags=previous.get("log_apply_tags"))
                )
        await db.commit()
    except Exception:
        # 回滚单条素材失败时清理半成品事务，避免脏会话影响后续条目
        try:
            await db.rollback()
        except Exception as rollback_err:
            logger.debug(
                "restore_previous_ai_state 失败后回滚异常（预期降级）：%s",
                rollback_err,
            )
        raise

    # 标签/主色调已恢复：登记文本向量重建（攒批队列；失败仅警告，不推翻回滚结果）
    try:
        from app.services.task_runners.vector_backfill import enqueue_vector_backfills

        await enqueue_vector_backfills(db, [inspiration_id])
        # 未达攒批阈值时登记行不自动提交，此处补一次提交，保证登记持久化
        await db.commit()
    except Exception as vec_err:
        logger.warning(
            f"回滚素材 {inspiration_id} 后登记向量重建失败（忽略，不影响回滚结果）: {vec_err}"
        )
        try:
            await db.rollback()
        except Exception as rollback_err:
            logger.debug(
                "restore_previous_ai_state 向量登记失败后回滚异常（预期降级）：%s",
                rollback_err,
            )
    logger.info(
        f"已恢复素材 {inspiration_id} 的应用前 AI 状态：{restored_tags} 个标签"
        + (f"，缺失 {missing} 个标签" if missing else "")
    )
    return True, missing
