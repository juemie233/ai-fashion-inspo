"""批量分析任务：逐张调用 AI 标签分析并维护进度。

本模块包含「批量分析」（batch_analyze）与「多模型 × 多提示词组合分析」
（multi_analyze）任务的创建与执行逻辑，
由 worker 进程（app/worker.py）通过 TASK_HANDLERS 分发表调度。
"""

import asyncio
import hashlib
import logging
from datetime import datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import async_session
from app.models.inspiration import AIAnalysisLog, Inspiration, analysis_log_filter
from app.models.task import TaskQueue
from app.services.ai_service import analyze_image, analyze_video
from app.services.ai_service.analyze import (
    analyze_image_detail,
    analyze_video_detail,
    reset_analysis_task_id,
    set_analysis_task_id,
    write_unavailable_log,
)
from app.services.task_runners.common import (
    PermanentTaskError,
    RecoverableTaskError,
    _analyze_concurrency,
    _broadcast_task_event,
    _chunked,
    _is_recoverable_error,
    utcnow,
)
from app.services.model_prompt import get_model_prompt

logger = logging.getLogger(__name__)

# 多模型 × 多提示词组合分析允许的最大组合数（防止一次任务产生过多分析）
MAX_MULTI_COMBINATIONS = 10
# 单个组合分析任务允许的最大分析总数（素材数 × 组合数），防止单任务无限膨胀
MAX_MULTI_ANALYSIS_ITEMS = 100_000


async def create_batch_analyze_task(
    db: AsyncSession,
    inspiration_ids: list[str],
    skipped: int = 0,
    priority: int = 0,
    force_retry: bool = False,
    auto_delete_no_content: bool = False,
) -> TaskQueue:
    """创建「批量分析」任务记录，返回任务对象（供 API 创建任务后返回 task_id）。

    参数:
        db: 数据库会话
        inspiration_ids: 待分析的素材 ID 列表（已过滤非图片/不存在）
        skipped: 被跳过的素材数量（不存在或非图片）
        priority: 队列优先级（越大越先执行）；批量分析为后台批任务，默认 0。
            未来单素材即时分析可传更高值插队
        force_retry: 是否为「失败重试」任务（历史记录重试/一键重试失败）。
            True 时执行器**不跳过**已有成功分析日志的素材——用户显式要求重跑，
            与崩溃恢复幂等（跳过已成功）语义区分。
        auto_delete_no_content: 是否允许执行器在模型判定「无穿搭内容」时物理删除
            图片。**默认 False（不删）**：只有用户显式发起的批量分析入口才传
            True，单图分析 / 重试 / 按标签重打等入口一律 False；旧队列任务
            （payload 无该字段）也不删除，避免升级后误删历史任务涉及的图片。

    返回:
        新建的任务记录
    """
    task = TaskQueue(
        type="batch_analyze",
        status="pending",
        priority=priority,
        progress=0,
        total=len(inspiration_ids),
        done=0,
        result={
            "inspiration_ids": inspiration_ids,
            "skipped": skipped,
            "retry": force_retry,
            "auto_delete_no_content": bool(auto_delete_no_content),
        },
        max_retries=2,
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    return task


async def _last_analysis_error(db: AsyncSession, inspiration_id: str) -> str | None:
    """读取指定素材最近一次分析日志的错误信息。

    analyze_image 失败时会在独立事务中写入 AIAnalysisLog（含 error），
    此处读取最新一条用于错误分类。
    """
    result = await db.execute(
        select(AIAnalysisLog.error)
        .where(
            analysis_log_filter(),
            AIAnalysisLog.inspiration_id == inspiration_id,
            AIAnalysisLog.error.isnot(None),
            AIAnalysisLog.error != "",
        )
        .order_by(AIAnalysisLog.id.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def _analyze_one(
    sem: asyncio.Semaphore, inspiration_id: str, frames: list[str]
) -> tuple[str, bool, str | None, bool]:
    """分析单个素材（使用独立数据库会话）。

    参数:
        sem: 批内并发信号量
        inspiration_id: 素材 ID
        frames: 分析源帧相对路径列表——图片为单元素，视频为采样关键帧
            （视频即使只采到 1 帧也走 analyze_video_detail 融合分析，图片走 analyze_image_detail）

    Returns:
        ``(素材 ID, 是否成功, 失败原因, 是否「无穿搭内容」)``。最后一项为 True 表示模型
        返回了合法但全空的 JSON——调用方据此把**图片**物理删除（见主循环）。
    """
    async with sem:
        async with async_session() as db:
            is_video = len(frames) > 1
            if len(frames) == 1:
                # 视频只抽到 1 帧（短视频/配置 max_frames=1）时也要按视频链路走：
                # 应用视频专用 Prompt 后缀、视频日志与融合摘要，不退化成图片分析。
                insp = await db.get(Inspiration, inspiration_id)
                is_video = bool(insp is not None and insp.media_type == "video")
            if is_video:
                outcome = await analyze_video_detail(db, inspiration_id, frames)
            else:
                outcome = await analyze_image_detail(db, inspiration_id, frames[0])
            if outcome is not None:
                if outcome.success:
                    return inspiration_id, True, None, outcome.empty_payload
                error = outcome.error
            else:
                error = None
            if not error:
                error = await _last_analysis_error(db, inspiration_id)
            if not error:
                # 日志未能读到失败原因（_write_analysis_log 内部吞异常时日志
                # 可能未写入）：给出可辨识的兜底文案，避免「可恢复错误被误判
                # 为永久错误」时连原因都查不到
                error = "分析失败（未能记录错误详情，可能日志写入异常）"
            return inspiration_id, False, error, False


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


async def _resolve_frames_for(
    db: AsyncSession, inspiration_id: str
) -> list[str]:
    """分析前按需解析某素材的分析帧（懒抽帧入口）。

    加载阶段只登记视频、不抽帧，真正进入分析批次时才调用本函数；返回空列表
    表示分析源不可用（素材已删/ffmpeg 提取失败），调用方计入 unavailable。
    """
    insp = await db.get(Inspiration, inspiration_id)
    if insp is None:
        return []
    return await _resolve_analysis_frames(
        db, inspiration_id, insp.file_path, insp.media_type
    )


async def _resolve_frames_safely(
    db: AsyncSession, inspiration_id: str
) -> list[str]:
    """懒抽帧的容错包装：抽帧异常视为「分析源不可用」返回空列表。

    ffmpeg/文件读取异常不应把整个批量/组合任务打断（否则其它素材也跑不完）；
    调用方拿到空列表后统一写失败日志并计入 unavailable。
    """
    try:
        return await _resolve_frames_for(db, inspiration_id)
    except asyncio.CancelledError:
        raise
    except Exception as resolve_err:
        logger.warning(
            f"素材分析帧解析异常（按分析源不可用处理）{inspiration_id}: {resolve_err}"
        )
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
        raise RecoverableTaskError(
            f"批量分析全部失败（{scope}），存在疑似可恢复的系统性错误：{sample}"
        )
    sample = failed_items[0][1] or "未知错误"
    raise PermanentTaskError(
        f"批量分析全部失败（{scope}），均为永久错误（图片损坏/文件不存在等）：{sample}"
    )


AnalysisContext = tuple[str, str, bool]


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
            effective_prompt = (
                prompt if isinstance(prompt, str) else get_model_prompt(model)
            )
            contexts.add(
                (model, _prompt_version(effective_prompt or ""), apply_tags)
            )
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


async def execute_batch_analyze(db: AsyncSession, task: TaskQueue) -> None:
    """执行批量分析任务：逐张调用 AI 分析并维护任务进度（由 worker 调用）。

    视频素材的关键帧在**该素材进入分析批次时**才抽取（懒抽帧），不做「先抽完
    全部视频再开始分析」的前置阶段——否则大任务会出现长时间 0% 且无任何标签、
    取消/暂停也要等抽帧跑完才能生效。

    参数:
        db: 任务生命周期会话（用于更新任务进度与状态）
        task: 任务记录

    抛出:
        RecoverableTaskError: 整个批次全部因可恢复错误失败（如 Ollama 宕机），
            由 worker 安排自动重试
        PermanentTaskError: 整个批次全部因永久错误失败（如图片损坏），直接失败不重试

    自动删图边界（P0）：仅当任务 payload 显式带 ``auto_delete_no_content=True``
    且全局开关 ``settings.auto_delete_no_content_images`` 开启时才删除「无穿搭
    内容」图片。单图分析 / 重试 / 旧队列任务（payload 无该字段）一律不删图。
    """
    payload = task.result or {}
    inspiration_ids = list(dict.fromkeys(payload.get("inspiration_ids") or []))
    if not inspiration_ids:
        # 空任务：无素材可分析，直接标记完成
        task.total = 0
        task.done = 0
        task.progress = 100
        task.error = None
        task.result = {
            **payload,
            "inspiration_ids": [],
            "empty_reason": "任务没有可分析的素材（inspiration_ids 为空）",
            "message": "任务没有可分析的素材",
        }
        await db.commit()
        return

    # 加载待分析素材（执行期间可能被删除，仅保留仍存在的图片/视频素材）
    # 失败重试任务（payload.retry=true）：不跳过已有成功日志的素材（强制重跑）
    inflight = await _inflight_excluding(
        db, task.id, contexts=_analysis_contexts(payload)
    )
    skipped_by_inflight = sum(1 for iid in inspiration_ids if iid in inflight)
    items, already_analyzed, unavailable = await _load_pending_items(
        db,
        inspiration_ids,
        skip_analyzed=not bool(payload.get("retry")),
        exclude_inflight=inflight,
    )

    task.total = len(items)
    task.done = 0
    task.progress = 0
    task.error = None
    # 提前把可观测字段并入任务 result（保留 inspiration_ids/retry/auto_delete 等
    # 载荷）：即使随后被暂停/取消，任务结果里也能看到 inflight/无效跳过情况。
    task.result = {
        **payload,
        "inspiration_ids": inspiration_ids,
        "total_requested": len(inspiration_ids),
        "skipped_by_inflight": skipped_by_inflight,
    }
    await db.commit()

    # 批内并发信号量：并发度从配置读取（analyze_concurrency，.env 可配）
    concurrency = _analyze_concurrency()
    sem = asyncio.Semaphore(concurrency)

    # 已分析跳过项也是本任务范围内的成功结果；恢复/续算时把它们计入成功数，
    # 避免「前面已成功、剩余项失败」被 _raise_if_all_failed 误判为全部失败。
    success_count = already_analyzed
    failed_items: list[tuple[str, str | None]] = []
    recoverable_failed: list[str] = []
    # 「模型判定无穿搭内容」的素材：图片会在循环结束后物理删除（视频只保留空的成功日志）
    no_content_ids: list[str] = []
    default_model = settings.ollama_vision_model
    default_prompt = get_model_prompt(default_model)
    # P0：只有显式批量入口才授权自动删图；旧 payload 无字段 / 重试任务不删
    auto_delete_enabled = (
        payload.get("auto_delete_no_content") is True
        and settings.auto_delete_no_content_images
    )

    for start in range(0, len(items), concurrency):
        chunk = items[start:start + concurrency]
        # 任务 id 上下文：本批次所有日志（含懒抽帧失败日志）统一带上当前任务 id。
        # 在 gather 前 set、finally reset——子协程创建时继承 contextvar；直接调用
        # _analyze_one 的单测没有任务上下文，日志 task_id 保持 NULL。
        task_id_token = set_analysis_task_id(task.id)
        try:
            # 懒抽帧：本批次里 frames 为 None 的视频此时才抽关键帧（加载阶段不抽）。
            # 抽帧失败（文件缺失/ffmpeg 报错）计入 unavailable 并跳过，不算分析失败
            # ——ffmpeg 系统性故障时任务不该整体重试。
            resolvable: list[tuple[str, list[str]]] = []
            for iid, frames in chunk:
                if frames is None:
                    frames = await _resolve_frames_safely(db, iid)
                    if not frames:
                        unavailable += 1
                        reason = "分析源不可用：视频关键帧提取失败（视频过短或 ffmpeg 异常）"
                        logger.warning(f"素材分析源不可用，跳过: {iid}")
                        # 落一条失败日志：否则素材既不算已分析、历史里也看不到原因，
                        # 用户只能看到一个永远清不掉的「未分析」计数
                        await write_unavailable_log(
                            iid,
                            reason,
                            model_name=default_model,
                            prompt=default_prompt,
                            apply_tags=True,
                        )
                        continue
                resolvable.append((iid, frames))
            # return_exceptions=True：单条分析抛异常（非取消）只计为失败项，
            # 不打断整批；取消（CancelledError）仍原样上抛。
            results = await asyncio.gather(
                *(_analyze_one(sem, iid, frames) for iid, frames in resolvable),
                return_exceptions=True,
            )
        finally:
            reset_analysis_task_id(task_id_token)
        for (iid, _frames), item_result in zip(resolvable, results, strict=True):
            if isinstance(item_result, asyncio.CancelledError):
                raise item_result
            if isinstance(item_result, BaseException):
                exc_msg = f"分析异常: {item_result or type(item_result).__name__}"
                failed_items.append((iid, exc_msg))
                if (
                    _is_recoverable_error(exc_msg)
                    or "日志写入失败" in exc_msg
                    or "未能记录错误详情" in exc_msg
                ):
                    recoverable_failed.append(iid)
                continue
            _, ok, err, empty_payload = item_result
            if ok:
                success_count += 1
                if empty_payload:
                    no_content_ids.append(iid)
            else:
                failed_items.append((iid, err))
                if (
                    _is_recoverable_error(err or "")
                    or "日志写入失败" in (err or "")
                    or "未能记录错误详情" in (err or "")
                ):
                    recoverable_failed.append(iid)

        task.done = min(start + len(chunk), task.total)
        task.progress = round(task.done / task.total * 100) if task.total else 100
        task.updated_at = utcnow()
        await db.commit()
        await _broadcast_task_event(task, "progress")
        logger.info(
            f"批量分析进度: #{task.id} {task.progress}% ({task.done}/{task.total})"
        )

        # 状态检查：外部可能把任务从 running 改成 paused（暂停）、cancelled（取消）
        # 或 pending（暂停后立即恢复的重置）。三者都意味着「本执行实例应停止」——
        # 只认 paused 会漏掉 pause→resume 竞态窗口：用户暂停后 worker 尚未
        # 感知前就恢复，任务已变回 pending，若执行器继续跑，会出现「任务在跑
        # 但状态是 pending、无暂停按钮且无法暂停」的卡死表现。故只要不再是
        # running 就保存进度返回，由 worker 按 DB 最新状态决定下一步
        # （paused 等待 / pending 重新认领，_load_pending_items 跳过已成功素材
        # 幂等续算）。
        await db.refresh(task)
        if task.status != "running":
            logger.info(
                f"批量分析任务执行被外部状态中断: #{task.id} "
                f"status={task.status}，进度 {task.done}/{task.total} 已保存"
            )
            return

    # 「模型判定无穿搭内容」→ 图片**物理删除**（不进垃圾桶）。
    # 为什么删：这类素材（蛋糕照/风景照/纯文字截图）留着只占空间，且会让「未分析」
    # 计数永远清不掉；只删图片，视频保留（见 inspiration_trash.hard_delete_no_content）。
    deleted_ids: list[str] = []

    if no_content_ids and auto_delete_enabled:
        from app.services.inspiration_trash import hard_delete_no_content

        for chunk in _chunked(no_content_ids):
            rows = await db.execute(
                select(Inspiration.id, Inspiration.media_type).where(
                    Inspiration.id.in_(chunk)
                )
            )
            for iid, media_type in rows.all():
                if media_type != "image":
                    continue
                try:
                    if await hard_delete_no_content(db, iid):
                        deleted_ids.append(iid)
                except Exception as e:  # 单张删除失败不该让整批任务崩
                    logger.warning(f"自动删除无穿搭内容素材失败 {iid}: {e}")
        if deleted_ids:
            logger.info(f"批量分析顺手物理删除无穿搭内容图片 {len(deleted_ids)} 张")

    total_requested = len(inspiration_ids)
    failed_summary = {
        "total_requested": total_requested,
        "skipped_by_inflight": skipped_by_inflight,
        "already_analyzed": already_analyzed,
        "unavailable": unavailable,
        "success_count": success_count,
        "failed_count": len(failed_items),
        "failed_ids": [iid for iid, _ in failed_items],
        "failed_errors": {iid: err for iid, err in failed_items if err},
    }
    try:
        _raise_if_all_failed(
            task.total,
            success_count,
            failed_items,
            recoverable_failed,
            unavailable=unavailable,
        )
    except (RecoverableTaskError, PermanentTaskError):
        # 全部失败时也把可观测计数并入结果（保留 inspiration_ids/retry 等载荷，
        # worker 自动重试/人工重试仍能沿用原载荷）；随后再抛给 worker 判定重试。
        task.result = {**payload, "inspiration_ids": inspiration_ids, **failed_summary}
        task.updated_at = utcnow()
        await db.commit()
        raise

    # 正常完成（部分图片失败也视为任务成功，失败详情写入结果）
    task.result = {
        "inspiration_ids": inspiration_ids,
        "skipped": payload.get("skipped", 0),
        "retry": bool(payload.get("retry")),
        "auto_delete_no_content": payload.get("auto_delete_no_content") is True,
        "total_requested": total_requested,
        "skipped_by_inflight": skipped_by_inflight,
        "already_analyzed": already_analyzed,
        "unavailable": unavailable,
        "success_count": success_count,
        "auto_deleted": len(deleted_ids),
        "auto_deleted_ids": deleted_ids[:50],
        "failed_count": len(failed_items),
        "failed_ids": [iid for iid, _ in failed_items],
        "failed_errors": {iid: err for iid, err in failed_items if err},
    }
    if task.total == 0:
        # total=0 不能静默成功：明确说明为什么没有可分析素材（已分析/进行中/无效）
        parts: list[str] = []
        if already_analyzed:
            parts.append(f"已分析跳过 {already_analyzed} 个")
        if skipped_by_inflight:
            parts.append(f"进行中跳过 {skipped_by_inflight} 个")
        remaining = max(0, total_requested - already_analyzed - skipped_by_inflight)
        if remaining:
            parts.append(f"不存在/已删除/类型不支持跳过 {remaining} 个")
        empty_reason = "没有可分析的素材" + ("：" + "，".join(parts) if parts else "")
        task.result["empty_reason"] = empty_reason
        task.result["message"] = empty_reason
    elif success_count == 0 and unavailable:
        # 没有成功项但有分析源不可用（如视频全部抽帧失败）：任务虽不重试，
        # 也不能静默成功——result 明确说明，前端可提示用户。
        note = f"没有成功分析的素材：{unavailable} 个分析源不可用被跳过"
        task.result["message"] = note
    task.done = task.total
    task.progress = 100
    task.updated_at = utcnow()
    await db.commit()
    logger.info(
        f"批量分析任务执行完毕: #{task.id} 成功 {success_count}，失败 {len(failed_items)}"
    )


# ============ 多模型 × 多提示词组合分析（multi_analyze） ============


def _prompt_version(prompt: str) -> str:
    """计算 Prompt 的内容版本（SHA-256 前 8 位），与分析日志写入口径一致。"""
    if not prompt:
        return ""
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:8]


async def create_multi_analyze_task(
    db: AsyncSession,
    inspiration_ids: list[str],
    combinations: list[dict],
    apply_tags: bool = False,
    skipped: int = 0,
    priority: int = 0,
    prompt_fallbacks: list[dict] | None = None,
) -> TaskQueue:
    """创建「多模型 × 多提示词组合分析」任务记录，返回任务对象。

    参数:
        db: 数据库会话
        inspiration_ids: 待分析的素材 ID 列表（已过滤非图片/不存在）
        combinations: 组合列表，每项 {"model": 模型名, "prompt": Prompt 文本或
            None（执行时按模型解析当前 Prompt）, "prompt_label": 展示用标签}
        apply_tags: 是否把标签合并到素材（组合分析默认 False：只写日志与快照）
        skipped: 被跳过的素材数量（不存在或非图片）
        priority: 队列优先级（越大越先执行）；组合分析为后台批任务，默认 0
        prompt_fallbacks: 重试任务中「原提示词版本无法恢复、已回退当前提示词」的
            说明列表（写到任务 result，响应/任务详情可追溯，不静默改口径）

    返回:
        新建的任务记录

    抛出:
        ValueError: 总分析数（素材数 × 组合数）超过 MAX_MULTI_ANALYSIS_ITEMS
    """
    total = len(inspiration_ids) * len(combinations)
    if total > MAX_MULTI_ANALYSIS_ITEMS:
        raise ValueError(
            f"组合分析总分析数过大（{total} 项），最多支持 {MAX_MULTI_ANALYSIS_ITEMS} 项"
        )
    result: dict = {
        "mode": "multi",
        "inspiration_ids": inspiration_ids,
        "apply_tags": apply_tags,
        "skipped": skipped,
        "combinations": combinations,
        "auto_delete_no_content": False,  # 组合分析从不自动删图（只写日志/快照）
    }
    if prompt_fallbacks:
        result["prompt_fallbacks"] = prompt_fallbacks
    task = TaskQueue(
        type="multi_analyze",
        status="pending",
        priority=priority,
        progress=0,
        total=total,
        done=0,
        result=result,
        max_retries=2,
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    return task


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


async def _last_analysis_error_for(
    db: AsyncSession, inspiration_id: str, model_name: str
) -> str | None:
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


async def _analyze_one_multi(
    sem: asyncio.Semaphore,
    inspiration_id: str,
    frames: list[str],
    model_name: str,
    prompt: str | None,
    apply_tags: bool,
) -> tuple[str, str, bool, str | None]:
    """按组合分析单个素材（独立数据库会话），返回 (素材 ID, 模型名, 是否成功, 失败原因)。

    视频素材（含仅采到 1 帧）走 analyze_video 融合分析，图片走 analyze_image。
    """
    async with sem:
        async with async_session() as db:
            is_video = len(frames) > 1
            if len(frames) == 1:
                # 同批量分析：视频仅 1 帧时仍走视频链路（应用视频专用 Prompt）
                insp = await db.get(Inspiration, inspiration_id)
                is_video = bool(insp is not None and insp.media_type == "video")
            if is_video:
                success = await analyze_video(
                    db,
                    inspiration_id,
                    frames,
                    model_name=model_name,
                    prompt=prompt,
                    apply_tags=apply_tags,
                )
            else:
                success = await analyze_image(
                    db,
                    inspiration_id,
                    frames[0],
                    model_name=model_name,
                    prompt=prompt,
                    apply_tags=apply_tags,
                )
            if success:
                return inspiration_id, model_name, True, None
            error = await _last_analysis_error_for(db, inspiration_id, model_name)
            if not error:
                error = "分析失败（未能记录错误详情，可能日志写入异常）"
            return inspiration_id, model_name, False, error


async def execute_multi_analyze(db: AsyncSession, task: TaskQueue) -> None:
    """执行多模型 × 多提示词组合分析任务（由 worker 调用）。

    按组合顺序逐个执行：每个组合 × 每个素材产生独立的
    ``ai_analysis_log`` + ``ai_extracted_tags`` 快照记录；
    apply_tags=False 时不修改素材的正式标签。
    单个组合项失败跳过并记录，不影响其他组合继续执行。

    幂等与进度（P1-2）：
    - 每个组合开始时解析 effective_prompt（显式 Prompt 或该模型当前 Prompt），
      用 effective_prompt 计算 prompt_version 并传给分析器，日志因此记录真实版本；
    - 已完成项（素材 × 模型 × Prompt 版本）按「本次任务创建之后写入的成功日志」
      判定（_load_done_ids since=task.created_at），历史成功日志不会再让新任务空跑；
    - 已跳过项计入 completed 与进度（task.done），最终仍以 total 收口；
    - 视频抽帧失败写入失败日志（保留 model/prompt/apply_tags），计入
      failed_items 与 unavailable；全部不可用时不报成功。

    抛出:
        RecoverableTaskError: 全部组合项均因可恢复错误失败（如 Ollama 宕机）
        PermanentTaskError: 全部组合项均为永久错误（如图片损坏/模型未安装）
    """
    payload = task.result or {}
    inspiration_ids = list(dict.fromkeys(payload.get("inspiration_ids") or []))
    combinations = payload.get("combinations") or []
    apply_tags = bool(payload.get("apply_tags", False))

    if not inspiration_ids or not combinations:
        # 空任务：无素材或无组合，直接标记完成
        task.total = 0
        task.done = 0
        task.progress = 100
        task.error = None
        task.result = {
            **payload,
            "inspiration_ids": inspiration_ids,
            "combinations": combinations,
            "empty_reason": "任务没有可分析的素材或组合",
            "message": "任务没有可分析的素材或组合",
        }
        await db.commit()
        return

    # 加载仍存在的图片素材（执行期间可能被删除）；排除其它未完成任务认领的素材
    inflight = await _inflight_excluding(
        db, task.id, contexts=_analysis_contexts(payload)
    )
    skipped_by_inflight = sum(1 for iid in inspiration_ids if iid in inflight)
    items = await _load_items(
        db, inspiration_ids, exclude_inflight=inflight
    )

    task.total = len(items) * len(combinations)
    task.done = 0
    task.progress = 0
    task.error = None
    # 提前并入可观测字段（保留 inspiration_ids/combinations/apply_tags 等载荷），
    # 暂停/取消时任务结果也能看到 inflight 跳过情况。
    task.result = {
        **payload,
        "inspiration_ids": inspiration_ids,
        "combinations": combinations,
        "apply_tags": apply_tags,
        "total_requested": len(inspiration_ids),
        "skipped_by_inflight": skipped_by_inflight,
    }
    await db.commit()

    # 批内并发信号量：同一组合内多张图片并发分析，与单模型批量分析保持一致
    concurrency = _analyze_concurrency()
    sem = asyncio.Semaphore(concurrency)

    success_count = 0
    failed_items: list[tuple[str, str, str | None]] = []  # (素材 ID, 模型名, 错误)
    recoverable_failed: list[str] = []
    unavailable = 0
    item_ids = [iid for iid, _ in items]

    # 预先解析每个组合的真实 Prompt 与已完成项：已完成项计入初始进度
    # （恢复进度不丢已做项），也让默认提示词组合同样享受幂等跳过。
    resolved_combos: list[dict] = []
    already_analyzed = 0
    for combo in combinations:
        model_name = combo.get("model") or ""
        prompt = combo.get("prompt")  # None = 执行时按模型解析当前 Prompt
        effective_prompt = prompt or get_model_prompt(model_name)
        prompt_label = combo.get("prompt_label") or "当前默认提示词"
        # Prompt 版本哈希：用于重试幂等判定（与日志 prompt_version 口径一致）
        prompt_version = _prompt_version(effective_prompt)
        done_ids: set[str] = set()
        if item_ids:
            done_ids = await _load_done_ids(
                db,
                item_ids,
                model_name,
                prompt_version,
                since=task.created_at,
                task_id=task.id,
            )
        already_analyzed += len(done_ids)
        resolved_combos.append({
            "model_name": model_name,
            "effective_prompt": effective_prompt,
            "prompt_label": prompt_label,
            "prompt_version": prompt_version,
            "done_ids": done_ids,
        })

    completed = min(already_analyzed, task.total)
    task.done = completed
    task.progress = round(task.done / task.total * 100) if task.total else 100
    task.updated_at = utcnow()
    await db.commit()
    await _broadcast_task_event(task, "progress")

    for resolved in resolved_combos:
        model_name = resolved["model_name"]
        effective_prompt = resolved["effective_prompt"]
        prompt_label = resolved["prompt_label"]
        done_ids = resolved["done_ids"]

        todo = [(iid, fp) for iid, fp in items if iid not in done_ids]
        if done_ids:
            logger.info(
                f"组合分析跳过已成功项: {model_name} × {prompt_label}，"
                f"{len(done_ids)}/{len(items)} 个素材已有本次任务成功记录"
            )

        for start in range(0, len(todo), concurrency):
            chunk = todo[start:start + concurrency]
            # 任务 id 上下文：本批次所有日志（含懒抽帧失败日志）带上当前任务 id；
            # gather 前 set、finally reset，子协程创建时继承。
            task_id_token = set_analysis_task_id(task.id)
            try:
                # 懒抽帧：视频素材在本批次才抽关键帧（加载阶段不抽）；抽帧失败的
                # 素材写失败日志（保留模型/Prompt/apply_tags 上下文）并计入
                # failed_items + unavailable，不阻断其它组合项。
                resolvable: list[tuple[str, list[str]]] = []
                for iid, frames in chunk:
                    if frames is None:
                        frames = await _resolve_frames_safely(db, iid)
                        if not frames:
                            unavailable += 1
                            reason = (
                                "分析源不可用：视频关键帧提取失败（视频过短或 ffmpeg 异常）"
                            )
                            logger.warning(
                                f"组合分析素材分析源不可用（视频关键帧提取失败），跳过: {iid}"
                            )
                            await write_unavailable_log(
                                iid,
                                reason,
                                model_name=model_name,
                                prompt=effective_prompt,
                                apply_tags=apply_tags,
                            )
                            failed_items.append((iid, model_name, reason))
                            continue
                    resolvable.append((iid, frames))
                results = await asyncio.gather(
                    *(
                        _analyze_one_multi(
                            sem,
                            iid,
                            frames,
                            model_name,
                            effective_prompt,
                            apply_tags,
                        )
                        for iid, frames in resolvable
                    ),
                    return_exceptions=True,
                )
            finally:
                reset_analysis_task_id(task_id_token)
            for (iid, _frames), item_result in zip(resolvable, results, strict=True):
                if isinstance(item_result, asyncio.CancelledError):
                    raise item_result
                if isinstance(item_result, BaseException):
                    exc_msg = f"分析异常: {item_result or type(item_result).__name__}"
                    failed_items.append((iid, model_name, exc_msg))
                    if (
                        _is_recoverable_error(exc_msg)
                        or "日志写入失败" in exc_msg
                        or "未能记录错误详情" in exc_msg
                    ):
                        recoverable_failed.append(iid)
                    continue
                combo_iid, combo_model, ok, err = item_result
                if ok:
                    success_count += 1
                else:
                    failed_items.append((combo_iid, combo_model, err))
                    if (
                        _is_recoverable_error(err or "")
                        or "日志写入失败" in (err or "")
                        or "未能记录错误详情" in (err or "")
                    ):
                        recoverable_failed.append(combo_iid)

            completed += len(chunk)
            task.done = min(completed, task.total)
            task.progress = round(task.done / task.total * 100) if task.total else 100
            task.updated_at = utcnow()
            await db.commit()
            await _broadcast_task_event(task, "progress")

            # 状态检查：只要不再是 running（paused 暂停 / 被 resume 重置为
            # pending 的竞态窗口）即保存进度返回，由 worker 按 DB 最新状态
            # 决定下一步——恢复时重新认领执行，已成功组合项（素材 × 模型 ×
            # Prompt 版本）自动跳过续算
            await db.refresh(task)
            if task.status != "running":
                logger.info(
                    f"组合分析任务执行被外部状态中断: #{task.id} "
                    f"status={task.status}，进度 {task.done}/{task.total} 已保存"
                )
                return

        logger.info(
            f"组合分析进度: #{task.id} {task.progress}% "
            f"({task.done}/{task.total})，当前组合 {model_name} × {prompt_label}"
        )

    # 已完成跳过项计入最终成功数（用于失败判定与前端完成提示），
    # 否则暂停/恢复后只剩失败项时会误报「组合分析全部失败」/「成功 0」。
    success_count = already_analyzed + success_count

    total_requested = len(inspiration_ids)
    failure_summary = {
        "total_requested": total_requested,
        "skipped_by_inflight": skipped_by_inflight,
        "already_analyzed": already_analyzed,
        "unavailable": unavailable,
        "success_count": success_count,
        "failed_count": len(failed_items),
        "failed": [
            {"inspiration_id": iid, "model_name": model, "error": err}
            for iid, model, err in failed_items
            if err
        ],
    }

    try:
        # 全部组合项都失败（含全部因分析源不可用被跳过）不得报成功。
        if task.total and success_count == 0 and failed_items:
            if recoverable_failed:
                sample = failed_items[0][2] or "未知错误"
                raise RecoverableTaskError(
                    f"组合分析全部失败（失败 {len(failed_items)} 项，共 {task.total} 项），"
                    f"存在疑似可恢复的系统性错误：{sample}"
                )
            sample = failed_items[0][2] or "未知错误"
            if unavailable and unavailable >= len(failed_items):
                raise PermanentTaskError(
                    f"组合分析全部失败（共 {task.total} 项）：分析源不可用"
                    f"（视频关键帧提取失败等），{sample}"
                )
            raise PermanentTaskError(
                f"组合分析全部失败（失败 {len(failed_items)} 项，共 {task.total} 项），"
                f"均为永久错误（模型未安装/图片损坏/文件不存在等）：{sample}"
            )
    except (RecoverableTaskError, PermanentTaskError):
        # 失败也落可观测计数（保留 inspiration_ids/combinations 等载荷，
        # 自动重试/人工重试仍可沿用原任务载荷）
        task.result = {
            **payload,
            "inspiration_ids": inspiration_ids,
            "combinations": combinations,
            "apply_tags": apply_tags,
            **failure_summary,
        }
        task.updated_at = utcnow()
        await db.commit()
        raise

    # 正常完成（部分组合项失败也视为任务成功，失败详情写入结果）
    result: dict = {
        "mode": "multi",
        "inspiration_ids": inspiration_ids,
        "apply_tags": apply_tags,
        "combinations": combinations,
        "skipped": payload.get("skipped", 0),
        "auto_delete_no_content": False,
        "total_requested": total_requested,
        "skipped_by_inflight": skipped_by_inflight,
        "already_analyzed": already_analyzed,
        "unavailable": unavailable,
        "success_count": success_count,
        "failed_count": len(failed_items),
        "failed": [
            {"inspiration_id": iid, "model_name": model, "error": err}
            for iid, model, err in failed_items
            if err
        ],
    }
    if payload.get("prompt_fallbacks"):
        result["prompt_fallbacks"] = payload["prompt_fallbacks"]
    if task.total == 0:
        # total=0 不能静默成功：说明是哪些原因导致没有可分析项
        parts: list[str] = []
        if already_analyzed:
            parts.append(f"已分析跳过 {already_analyzed} 个")
        if skipped_by_inflight:
            parts.append(f"进行中跳过 {skipped_by_inflight} 个")
        remaining = max(0, total_requested - already_analyzed - skipped_by_inflight)
        if remaining:
            parts.append(f"不存在/已删除/类型不支持跳过 {remaining} 个")
        empty_reason = "没有可分析的分析项" + ("：" + "，".join(parts) if parts else "")
        result["empty_reason"] = empty_reason
        result["message"] = empty_reason
    task.result = result
    task.done = task.total
    task.progress = 100
    task.updated_at = utcnow()
    await db.commit()
    logger.info(
        f"组合分析任务执行完毕: #{task.id} 成功 {success_count}，失败 {len(failed_items)}"
    )
