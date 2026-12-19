"""批量/组合分析公共加载与上下文辅助。

从 ``task_runners/batch_analyze.py`` 抽出：素材加载（含懒抽帧登记、幂等跳过、
跨任务认领隔离）、上下文判定与全失败错误分类。
"""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.inspiration import AIAnalysisLog, Inspiration, analysis_log_filter
from app.services.model_prompt import get_model_prompt, prompt_version as _prompt_version
from app.services.task_runners.common import (
    PermanentTaskError,
    RecoverableTaskError,
    _chunked,
)

logger = logging.getLogger(__name__)

AnalysisContext = tuple[str, str, bool]


async def _resolve_analysis_frames(
    db: AsyncSession, inspiration_id: str, file_path: str, media_type: str
) -> list[str]:
    """解析素材的多帧分析源（相对 storage_root 的帧路径列表）。

    图片素材 → [原图相对路径]；视频素材 → 按配置采样关键帧
    （video_service.resolve_analysis_frames，懒提取；失败返回空列表）；
    其余类型空列表。空列表 = 分析源不可用，调用方跳过该素材。
    """
    if media_type == "image":
        return [file_path]
    if media_type == "video":
        from app.services import video_service

        insp = await db.get(Inspiration, inspiration_id)
        if insp is None:
            return []
        return await video_service.resolve_analysis_frames(insp)
    return []


async def _load_pending_items(
    db: AsyncSession,
    inspiration_ids: list[str],
    skip_analyzed: bool = True,
    exclude_inflight: set[str] | None = None,
) -> tuple[list[tuple[str, list[str] | None]], int, int]:
    """加载仍存在的图片/视频素材，并跳过已有成功分析日志的（崩溃恢复幂等）。

    **视频素材这里只登记、不抽帧**（帧列表返回 None，由执行器在进入分析批次时
    按需抽取，见 _resolve_frames_for）。原先在加载阶段对全部视频逐个跑 ffmpeg，
    实测 1753 个视频要一小时上下，期间：进度恒为 0%、一条分析日志都不写、
    取消与暂停都要等这段跑完——用户看到的就是「跑了十几分钟没有任何产出且停不掉」。
    改为按需抽取后，第一个素材（尤其是图片）几秒内就开始出标签与进度。

    skip_analyzed=False（失败重试任务）：不跳过已有成功日志的素材——用户
    显式对历史失败记录重试，期望重新分析该素材（可能历史上成功过但最近失败）。

    exclude_inflight：已被其它未完成 batch/multi 任务认领的素材 ID 集合，
    从本任务剔除，避免并发批处理重复分析同一素材。

    返回 (待分析 (id, 帧路径列表或 None) 列表, 已分析跳过数量, 关键帧不可用数量)。
    第三个返回值恒为 0：不可用素材改为在分析阶段统计（见 execute_batch_analyze），
    保留三元组形状以免调用方解包处连锁改动。
    """
    # 分片查 IN：长 IN 子句（数千变量）在 SQLite/连接复用时可能触发变量上限或
    # 异常返回，按 _chunked 分片稳妥。
    row_map: dict[str, tuple[str, str]] = {}
    for chunk in _chunked(list(inspiration_ids)):
        result = await db.execute(
            select(Inspiration.id, Inspiration.file_path, Inspiration.media_type).where(
                Inspiration.id.in_(chunk),
                # 垃圾桶素材不参与打标：任务创建后才被删的素材没必要再花 Ollama 时间，
                # 且把分析结果写回垃圾桶素材会与其删除状态自相矛盾
                Inspiration.deleted_at.is_(None),
                Inspiration.media_type.in_(("image", "video")),
            )
        )
        for r in result.all():
            row_map[r[0]] = (r[1], r[2])
    items: list[tuple[str, list[str] | None]] = []
    unavailable = 0
    for iid in inspiration_ids:
        if iid not in row_map:
            continue
        # 被其它未完成任务认领的素材：豁免，交由其所属任务处理
        if exclude_inflight and iid in exclude_inflight:
            continue
        fp, mt = row_map[iid]
        if mt == "video":
            # 视频：只登记，抽帧推迟到该素材进入分析批次时（懒抽帧）
            items.append((iid, None))
        else:
            # 图片：分析源就是原图本身，无需任何预处理
            items.append((iid, [fp]))

    # 跳过「已有成功标签分析日志」的素材，避免重跑时对前 N 张再次调用 Ollama
    # （崩溃恢复/暂停续算的幂等基础）。失败重试任务（skip_analyzed=False）不跳过。
    analyzed_ids: set[str] = set()
    already_analyzed = 0
    if skip_analyzed:
        candidate_ids = [iid for iid, _ in items]
        for chunk in _chunked(candidate_ids):
            analyzed_result = await db.execute(
                select(AIAnalysisLog.inspiration_id)
                .where(
                    analysis_log_filter(),
                    AIAnalysisLog.inspiration_id.in_(chunk),
                    (AIAnalysisLog.error.is_(None)) | (AIAnalysisLog.error == ""),
                    # 组合分析（apply_tags=False）只写日志与快照、不改素材标签，
                    # 不能算作「素材已分析」；旧数据 NULL 按已应用兼容处理。
                    or_(
                        AIAnalysisLog.apply_tags.is_(None),
                        AIAnalysisLog.apply_tags.is_(True),
                    ),
                )
                .distinct()
            )
            analyzed_ids.update(r[0] for r in analyzed_result.all())
        already_analyzed = sum(1 for iid in candidate_ids if iid in analyzed_ids)
        items = [(iid, fr) for iid, fr in items if iid not in analyzed_ids]
    return items, already_analyzed, unavailable


def _raise_if_all_failed(
    task_total: int,
    success_count: int,
    failed_items: list[tuple[str, str | None]],
    recoverable_failed: list[str],
    unavailable: int = 0,
) -> None:
    """整个批次全部失败时按错误类型决定是否自动重试。

    采用宽松判定：只要存在可恢复错误的失败样本，就按可恢复处理（Ollama 瞬时故障时
    不同图片可能报不同错误，若要求「全部可恢复」才会被误判为永久失败、放弃重试）。

    ``failed_items`` 为空（无一例真正进入分析——例如本批全是关键帧提取失败、
    已在执行器内计入 unavailable 的视频）视为「没有失败样本」，直接返回，
    避免下面取 ``failed_items[0]`` 越界。

    文案口径：失败数用 ``len(failed_items)``（**不是** ``task_total``）——历史实现拿
    task_total 当失败数，于是「144 张里 134 张被跳过、10 张真失败」会被报成
    「144 张全部失败：图片损坏/文件不存在」，纯属误导。``unavailable``（分析源不可用
    被跳过的）单独列出，不再混进「失败」。
    """
    if task_total == 0 or success_count > 0 or not failed_items:
        return
    scope = f"失败 {len(failed_items)} 张"
    if unavailable:
        scope += f"，另有 {unavailable} 张分析源不可用被跳过"
    if recoverable_failed:
        sample = failed_items[0][1] or "未知错误"
        raise RecoverableTaskError(f"批量分析全部失败（{scope}），存在疑似可恢复的系统性错误：{sample}")
    sample = failed_items[0][1] or "未知错误"
    raise PermanentTaskError(f"批量分析全部失败（{scope}），均为永久错误（图片损坏/文件不存在等）：{sample}")


def _analysis_contexts(payload: object) -> set[AnalysisContext]:
    """从任务 payload 提取「模型 × Prompt 版本 × 是否应用标签」上下文集合。

    批量分析只有一个默认上下文；组合分析每个组合一个上下文。用于并发任务
    的素材认领判定：只有共享至少一个上下文的较早任务才与本任务真正重复，
    不同组合的失败重试任务（同一素材、不同模型/Prompt）不应互相屏蔽。
    """
    if not isinstance(payload, dict):
        return set()
    raw_combinations = payload.get("combinations")
    if isinstance(raw_combinations, list) and raw_combinations:
        apply_tags = bool(payload.get("apply_tags", False))
        contexts: set[AnalysisContext] = set()
        for combo in raw_combinations:
            if not isinstance(combo, dict):
                continue
            model = str(combo.get("model") or "")
            prompt = combo.get("prompt")
            effective_prompt = prompt if isinstance(prompt, str) else get_model_prompt(model)
            contexts.add((model, _prompt_version(effective_prompt or ""), apply_tags))
        return contexts
    # batch_analyze：默认模型 + 该模型当前 Prompt + apply_tags=True
    model = settings.ollama_vision_model
    return {(model, _prompt_version(get_model_prompt(model)), True)}


async def _inflight_excluding(
    db: AsyncSession,
    task_id: int,
    *,
    contexts: set[AnalysisContext] | None = None,
) -> set[str]:
    """收集**较早创建的**未完成（pending/running/paused）batch/multi 任务认领的素材 ID。

    并发批处理时，若两个任务都包含同一素材 ID，两个 worker 会各分析一次——
    这是跨任务重复分析的主因之一。本函数给出「已被其它任务认领」的集合，
    让当前任务在加载待分析素材时豁免这些 ID，交由所属任务处理。

    **只豁免 id 更小（更早创建）的任务**，不能「互相豁免」：两个任务覆盖同一批素材时，
    若双方都把对方的素材豁免掉，两边都会变成待分析 0 条——任务显示成功，素材却
    一张都没分析（实测复现：两个 batch_analyze 并发跑同一批 5 张图，`_analyze_one`
    调用 0 次）。按 id 排序做**单向**让位（老任务拥有素材、新任务跳过），既避免重复
    分析，也保证不会互锁：id 单调递增，让位关系无环。

    含 paused：暂停中的任务仍认领这些素材（恢复后继续算），新任务不能抢跑，
    否则恢复时会对同一素材重复分析。

    contexts 非空时只让「与当前任务有共同分析上下文」的较早任务屏蔽素材：
    例如批量重试同一素材的两条不同组合日志会创建两个 multi 任务，二者上下文
    不同时应都能执行；否则后创建的任务会把素材全部当作 inflight 跳过。
    """
    from app.models.task import TaskQueue

    rows = await db.execute(
        select(TaskQueue.result).where(
            TaskQueue.type.in_(("batch_analyze", "multi_analyze")),
            TaskQueue.status.in_(("pending", "running", "paused")),
            TaskQueue.id < task_id,
        )
    )
    ids: set[str] = set()
    for (result,) in rows:
        if not isinstance(result, dict):
            continue
        if contexts is not None:
            earlier_contexts = _analysis_contexts(result)
            if earlier_contexts and not (contexts & earlier_contexts):
                continue
        for iid in result.get("inspiration_ids") or []:
            ids.add(iid)
    return ids


async def _load_items(
    db: AsyncSession,
    inspiration_ids: list[str],
    exclude_inflight: set[str] | None = None,
) -> list[tuple[str, list[str] | None]]:
    """加载仍存在的图片/视频素材，返回 (素材 ID, 分析源帧路径列表或 None)。

    与单模型批量分析不同：组合分析允许对已分析过的素材重复分析
    （对比不同模型/提示词正是核心诉求），因此不做「已分析跳过」；
    幂等恢复改为按「组合 × 素材」粒度判断（见 _load_done_ids）。
    与批量分析同样**不在加载阶段给视频抽帧**（帧列表为 None，进入分析批次时
    才按需抽取），避免分析开始前长时间 0% 无产出。

    exclude_inflight：已被其它未完成 batch/multi 任务认领的素材 ID，
    从本任务剔除，避免并发批处理重复分析。
    """
    row_map: dict[str, tuple[str, str]] = {}
    for chunk in _chunked(list(inspiration_ids)):
        result = await db.execute(
            select(Inspiration.id, Inspiration.file_path, Inspiration.media_type).where(
                Inspiration.id.in_(chunk),
                # 垃圾桶素材不参与打标：任务创建后才被删的素材没必要再花 Ollama 时间，
                # 且把分析结果写回垃圾桶素材会与其删除状态自相矛盾
                Inspiration.deleted_at.is_(None),
                Inspiration.media_type.in_(("image", "video")),
            )
        )
        for r in result.all():
            row_map[r[0]] = (r[1], r[2])
    items: list[tuple[str, list[str] | None]] = []
    for iid in inspiration_ids:
        if iid not in row_map:
            continue
        # 被其它未完成任务认领的素材：豁免，交由其所属任务处理
        if exclude_inflight and iid in exclude_inflight:
            continue
        fp, mt = row_map[iid]
        # 视频只登记不抽帧（懒抽帧）；图片的分析源就是原图本身
        items.append((iid, None if mt == "video" else [fp]))
    return items


async def _load_done_ids(
    db: AsyncSession,
    inspiration_ids: list[str],
    model_name: str,
    prompt_version: str,
    since: datetime | None = None,
    task_id: int | None = None,
) -> set[str]:
    """查询某组合下已有成功分析日志的素材 ID（崩溃重试幂等）。

    按 (素材, 模型名, Prompt 版本哈希) 三元组判定：任务重试时跳过
    已成功的组合项，避免重复产生分析日志。

    隔离优先级：优先按 ``AIAnalysisLog.task_id == 本次任务 id``（同一任务内重试/
    暂停恢复继续续算，其它任务日志不会混入）；旧日志 task_id 为 NULL 时才回退
    ``created_at >= since``（兼容历史数据/手工造数）。本次任务创建之后由其它
    任务写入的成功日志不再被误判为本任务已完成。

    注意：这里**不按 apply_tags 过滤**——同一任务内 apply_tags 固定，成功日志
    即代表本组合该项已完成；apply_tags 只用于「素材是否已正式分析」口径。
    """
    done: set[str] = set()
    for chunk in _chunked(list(inspiration_ids)):
        stmt = select(AIAnalysisLog.inspiration_id).where(
            analysis_log_filter(),
            AIAnalysisLog.inspiration_id.in_(chunk),
            AIAnalysisLog.model_name == model_name,
            AIAnalysisLog.prompt_version == prompt_version,
            or_(AIAnalysisLog.error.is_(None), AIAnalysisLog.error == ""),
        )
        if task_id is not None:
            if since is not None:
                stmt = stmt.where(
                    or_(
                        AIAnalysisLog.task_id == task_id,
                        and_(
                            AIAnalysisLog.task_id.is_(None),
                            AIAnalysisLog.created_at >= since,
                        ),
                    )
                )
            else:
                stmt = stmt.where(AIAnalysisLog.task_id == task_id)
        elif since is not None:
            stmt = stmt.where(AIAnalysisLog.created_at >= since)
        result = await db.execute(stmt.distinct())
        done.update(r[0] for r in result.all())
    return done


async def _last_analysis_error_for(db: AsyncSession, inspiration_id: str, model_name: str) -> str | None:
    """读取指定素材 + 模型最近一次分析日志的错误信息（组合失败原因定位用）。"""
    result = await db.execute(
        select(AIAnalysisLog.error)
        .where(
            analysis_log_filter(),
            AIAnalysisLog.inspiration_id == inspiration_id,
            AIAnalysisLog.model_name == model_name,
            AIAnalysisLog.error.isnot(None),
            AIAnalysisLog.error != "",
        )
        .order_by(AIAnalysisLog.id.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()
