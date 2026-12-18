"""任务队列路由：查询任务状态、任务列表、取消任务与删除任务。"""

import json
import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BeforeValidator
from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models.scraper import ScraperTask
from app.models.task import TaskQueue, TaskStatus
from app.models.task_run_log import TaskRunLog
from app.schemas.task import (
    TaskCancelOut,
    TaskListOut,
    TaskOut,
    TaskResultOut,
    TaskRunOut,
    TaskTypesOut,
    UnifiedQueueTaskOut,
    UnifiedScraperTaskOut,
    UnifiedTaskListOut,
)
from app.services.task_runners.common import _broadcast_task_event
from app.services.task_runners.apply_analysis import (
    sync_apply_batch_on_task_cancel_or_delete,
)
from app.utils.time import utcnow

router = APIRouter(prefix="/api/tasks", tags=["tasks"])
logger = logging.getLogger(__name__)


def _empty_query_to_none(value: Any) -> Any:
    """空字符串查询参数视为未传：``?status=`` 等价于不筛选（前端拼接空参数不报 422）。"""
    if value is None or value == "":
        return None
    return value


# status 查询参数：空串→None；其余交给 TaskStatus 枚举校验（非法值仍 422）。
TaskStatusQuery = Annotated[TaskStatus | None, BeforeValidator(_empty_query_to_none)]

"""列表接口回退用的 result 前缀长度（字符）。

优先使用 ``task_queue.result_summary``（写入时生成的 8KB 内小 JSON，见
``app/utils/task_summary.py``）；仅当历史行摘要尚未回填（启动回填失败等）时，
才退回旧策略读取 result 前缀——超长 JSON 被截断时解析失败按 None 返回。

为什么不能只截前缀：单条 ``tag_health_scan`` 的 result 可达 2.9 MB，147 条历史
任务的 result > 8KB，被截断后 ``json.loads`` 必然失败，标题/摘要整条变空
（2026-11-03 评审 P1-2）。完整 result 仍由详情接口 ``GET /api/tasks/{id}`` 提供。
"""
RESULT_PREVIEW_CHARS = 8192

# 列表/详情共用的轻量列集合：排除大 JSON（result）和仅恢复用的 stage_state。
# 详情轮询也必须走这里，否则 db.get 仍会把 2.9MB 的 result 读出来。
_LIGHT_COLUMNS = [
    column
    for column in TaskQueue.__table__.columns
    if column.key not in ("result", "stage_state")
]


def _parse_result_preview(prefix: str | None) -> dict | None:
    """解析 result 的 JSON 前缀；被截断的超长结果解析失败时按 None 返回。"""
    if not prefix:
        return None
    try:
        value = json.loads(prefix)
    except (TypeError, ValueError) as exc:
        # 超长 result 被 substr 截断：解析失败是预期情况（列表不展示完整结果）
        logger.debug("_parse_result_preview: 忽略异常（预期降级）：%s", exc)
        return None
    return value if isinstance(value, dict) else None


def _task_list_item(row: Any, result: dict | None) -> TaskOut:
    """把「不含 result 的列集合」组装成 TaskOut（result 用前缀解析结果填入）。"""
    payload = dict(row._mapping)
    payload["result"] = result
    return TaskOut.model_validate(payload)


async def _resolve_result_summaries(
    db: AsyncSession, rows: Sequence[Any]
) -> dict[int, dict | None]:
    """解析列表页各行的 result：优先 result_summary，历史空摘要行回退 result 前缀。

    仅当 ``result_summary`` 为 NULL（启动回填尚未跑完/失败的历史行）才查询
    ``result`` 的 8KB 前缀；返回 ``{task_id: result_or_None}``，没有需要回退的行
    时返回空字典（不额外查库）。
    """
    missing_ids = [
        row.id
        for row in rows
        if row._mapping["result_summary"] is None
    ]
    if not missing_ids:
        return {}
    # 只有 result 非空的历史行才需要前缀回退；pending/running 本来就没有结果
    with_result = (
        await db.execute(
            select(TaskQueue.id).where(
                TaskQueue.id.in_(missing_ids), TaskQueue.result.isnot(None)
            )
        )
    ).scalars().all()
    missing_ids = list(with_result)
    if not missing_ids:
        return {}
    preview_rows = await db.execute(
        select(
            TaskQueue.id,
            func.substr(TaskQueue.result, 1, RESULT_PREVIEW_CHARS),
        ).where(TaskQueue.id.in_(missing_ids))
    )
    return {row_id: _parse_result_preview(prefix) for row_id, prefix in preview_rows}


# 统一列表状态筛选映射：前端传归一化状态（采集任务 completed 归一化为 success），
# scraper 侧按此映射到库内真实状态；未列出的值按原值匹配（防御未知脏状态）。
_SCRAPER_STATUS_BY_NORMALIZED: dict[str, tuple[str, ...]] = {
    "pending": ("pending",),
    "running": ("running",),
    "paused": ("paused",),
    "success": ("completed", "success"),
    "failed": ("failed",),
    "cancelled": ("cancelled",),
}


def _status_filter_value(status: TaskStatus | str | None) -> str | None:
    """把状态筛选参数归一化为字符串（兼容直接调用 handler 时传 str）。"""
    if status is None:
        return None
    return status.value if isinstance(status, TaskStatus) else str(status)


def _unified_queue_conditions(
    status: TaskStatus | str | None, task_type: str | None
) -> list[Any]:
    """统一列表的队列任务筛选条件。"""
    conditions: list[Any] = []
    status_value = _status_filter_value(status)
    if status_value:
        conditions.append(TaskQueue.status == status_value)
    if task_type and task_type != "scraper":
        conditions.append(TaskQueue.type == task_type)
    return conditions


def _unified_scraper_conditions(status: TaskStatus | str | None) -> list[Any]:
    """统一列表的采集任务筛选条件（completed ↔ success 归一化口径）。"""
    conditions: list[Any] = []
    status_value = _status_filter_value(status)
    if status_value:
        conditions.append(
            ScraperTask.status.in_(
                _SCRAPER_STATUS_BY_NORMALIZED.get(status_value, (status_value,))
            )
        )
    return conditions


async def _fetch_unified_queue_rows(
    db: AsyncSession, conditions: list[Any], limit: int
) -> list[Any]:
    """取统一列表窗口内（前 limit 条）的队列任务行，轻量列不读大 result。"""
    rows = (
        await db.execute(
            select(*_LIGHT_COLUMNS)
            .where(*conditions)
            .order_by(
                case((TaskQueue.status == "paused", 0), else_=1),
                TaskQueue.created_at.desc(),
                TaskQueue.id.desc(),
            )
            .limit(limit)
        )
    ).all()
    return list(rows)


async def _fetch_unified_scraper_rows(
    db: AsyncSession, conditions: list[Any], limit: int
) -> list[ScraperTask]:
    """取统一列表窗口内（前 limit 条）的采集任务行（暂停优先同前端排序口径）。"""
    rows = (
        await db.execute(
            select(ScraperTask)
            .where(*conditions)
            .order_by(
                case((ScraperTask.status == "paused", 0), else_=1),
                ScraperTask.created_at.desc(),
                ScraperTask.id.desc(),
            )
            .limit(limit)
        )
    ).scalars().all()
    return list(rows)


def _created_at_or_min(value: datetime | None) -> datetime:
    """排序用 created_at 兜底：异常空值排到最旧，避免排序时 None 比较报错。"""
    return value or datetime.min


# 支持「运行中取消」的任务类型：执行器内部每批检查 cancelled 后自行停止。
# 人脸扫描/匹配任务耗时较长（分钟级），用户需要能随时中断（增量语义下
# 重跑自动跳过已扫部分，中断无副作用）；标签网络分析支持暂停/恢复（断点续算）；
# f2 一键获取素材同样可中断：下载阶段逐作者、入库阶段每文件都检查任务状态，
# 取消后已下载文件与已入库素材都保留（见 execute_f2_import）；
# 批量/组合分析（AI 标签分析）同样可中断：执行器每个批次边界检查任务状态，
# 已写入的分析日志与标签全部保留，取消后重新「分析未分析」即可续算
# （已有成功日志的素材会被跳过）。全库级批量动辄跑数十小时，没有取消入口
# 用户只能干等——「无法取消」与「暂停也要等当前批次跑完」是明确的产品缺陷。
# 质量审核同理可中断（每批检查一次，已判定的 quality_status 与审核日志保留）。
# 向量回填同理（每 _PROGRESS_EVERY 条一个检查点）：它是全库级任务（数千条素材要
# 逐条跑文本 embedding / CLIP 图像编码），已写入 LanceDB 的向量天然幂等，
# 取消后「一键向量化」或攒批重跑会自动补上没做的那些。
# 组合分析结果批量应用/回滚（apply_analysis）同理：每处理一条素材检查一次取消，
# 已应用条目已写入批次快照与素材，取消后可直接回滚（不适合暂停：无断点续算状态）。
#
# ⚠ 前端 `web/src/utils/taskPresentation.ts` 的 CANCELABLE_TASK_TYPES 必须与本表一致
# （否则界面上不显示取消按钮，或显示了后端却拒绝）；两侧都有用例锁内容，改一处会两处红。
_CANCELABLE_RUNNING_TYPES = (
    "face_scan",
    "face_match",
    "tag_network_analyze",
    "f2_import",
    "batch_analyze",
    "multi_analyze",
    "quality_check",
    "vector_backfill",
    "image_gen",
    "apply_analysis",
    # 服饰单品提取（2026-12-18）：执行器逐件与等显存期间检查取消，已出候选保留
    "garment_extract",
)

# 支持「运行中暂停」的任务类型：执行器每批检查 paused 后保存进度并返回。
# 标签网络分析（断点续算）；批量/组合分析（AI 标签分析的核心批量路径，由
# worker 进程执行，恢复时按「已成功素材跳过」幂等续算，不受 API 进程内存
# 暂停标志影响——暂停必须走任务级状态，见 execute_batch_analyze）；
# 质量审核（与批量分析同一套「查 status 即停」语义：每批（并发数张）检查一次，
# 已判定的素材已写 quality_status 与审核日志，恢复时只查剩下的 pending）；
# f2 一键获取素材恢复时按内容判重幂等续算（已下载/已入库的都会跳过）。
# 向量回填恢复时从 task.done 断点续算：只处理剩余素材，不重跑已编码的
# （图像向量要逐张跑 CLIP，「暂停等于白等」不可接受）。
#
# ⚠ 前端 `web/src/utils/taskPresentation.ts` 的 PAUSABLE_TASK_TYPES 必须与本表一致
# （否则界面不显示暂停/继续按钮，或显示了后端却拒绝）；两侧都有用例锁内容。
_PAUSABLE_RUNNING_TYPES = (
    "tag_network_analyze",
    "batch_analyze",
    "multi_analyze",
    "quality_check",
    "f2_import",
    "vector_backfill",
)


def _type_names(types: tuple[str, ...]) -> str:
    """把任务类型白名单格式化为中文提示，避免直接把 Python tuple 塞给用户。"""
    return "、".join(types)


@router.get("", response_model=TaskListOut)
async def list_tasks(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    status: TaskStatusQuery = None,
    type: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """分页查询任务列表，可按状态 / 类型筛选。

    排序：**已暂停的排最前**（等着用户点「继续」或「取消」，不该被新任务挤到后面），
    同组内仍按 id 倒序（最新在前）。与前端 `compareUnifiedTasks` 同一口径——前端把
    队列任务与采集任务合并后才分页，两侧顺序一致才不会来回跳。

    性能：分页只取「除 result 外的所有列」，再按 8KB 前缀单独查 result——避免把
    单条 2.9MB 的重型结果整列读出来（历史数据 200 行会到 30MB/次，前端还每 5 秒
    轮询）。超长结果的列表里 ``result=None``，完整结果走详情接口。
    """
    conditions = []
    if status:
        conditions.append(TaskQueue.status == status)
    if type:
        conditions.append(TaskQueue.type == type)

    total = (
        await db.execute(select(func.count()).select_from(TaskQueue).where(*conditions))
    ).scalar() or 0

    page_rows = (
        await db.execute(
            select(*_LIGHT_COLUMNS)
            .where(*conditions)
            .order_by(
                case((TaskQueue.status == "paused", 0), else_=1),
                TaskQueue.id.desc(),
            )
            .offset((page - 1) * size)
            .limit(size)
        )
    ).all()

    # 正常情况直接读 result_summary；只有历史行摘要为空（启动回填尚未跑完/失败）
    # 才退回旧的前缀解析——避免 147 条大结果行摘要整条为空的老问题。
    fallback = await _resolve_result_summaries(db, page_rows)

    return {
        "items": [
            _task_list_item(
                row,
                row._mapping["result_summary"]
                if row._mapping["result_summary"] is not None
                else fallback.get(row.id),
            )
            for row in page_rows
        ],
        "total": total,
        "page": page,
        "size": size,
    }


@router.get("/unified", response_model=UnifiedTaskListOut)
async def list_unified_tasks(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    status: TaskStatusQuery = None,
    type: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """任务中心统一列表：服务端聚合任务队列与采集任务，并完成筛选/排序/分页。

    **为什么要有这个接口**：前端原先分别拉 ``/api/tasks?size=200`` 与
    ``/api/scraper/tasks?size=200`` 后在浏览器里合并、筛选、分页——两张表各自
    只取前 200 条，合并后分页必然漏任务（历史任务被截断、翻页顺序漂移）。
    这里把两表合并排序后切页：各自最多取前 ``page * size`` 条（有界，不整表
    load），合并后再切出当前页，跨表分页精确。

    **排序**：``paused`` 优先，其后 ``created_at`` 倒序（同前端
    ``compareUnifiedTasks`` 口径）；同时间用 id 倒序兜底保证翻页顺序稳定。

    **筛选**：
    - ``status``：空=全部；``success`` 同时匹配采集任务的 ``completed``
      （归一化口径）；``pending/running/paused/failed/cancelled`` 匹配各自归一化
      状态；非法状态由 FastAPI 按 ``TaskStatus`` 枚举返回 422。
    - ``type``：空=全部；``scraper`` 只匹配采集任务；其它值只匹配队列任务类型。

    **条目字段**：队列条目 = ``TaskOut`` 全部字段（含 ``claimed_by``，供前端在
    paused 收尾窗口禁用恢复/删除）+ ``source="queue"``；采集条目 =
    ``ScraperTaskOut`` 全部字段 + ``source="scraper"``。两表 id 各自自增可能
    重复，前端必须按 ``source + id`` 区分。

    **全局标记**（不受筛选/分页影响，与前端 ``useTaskCenter`` 的 computed 一致）：
    - ``has_active``：任一表存在 pending/running（非终态且非 paused）；
    - ``has_failed_scraper``：采集任务存在 failed（驱动「重试失败采集任务」按钮）。
    """
    include_queue = type != "scraper"
    include_scraper = not type or type == "scraper"
    queue_conditions = _unified_queue_conditions(status, type)
    scraper_conditions = _unified_scraper_conditions(status)
    window = page * size

    queue_total = 0
    scraper_total = 0
    queue_rows: list[Any] = []
    scraper_rows: list[ScraperTask] = []
    if include_queue:
        queue_total = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(TaskQueue)
                    .where(*queue_conditions)
                )
            ).scalar()
            or 0
        )
        queue_rows = await _fetch_unified_queue_rows(db, queue_conditions, window)
    if include_scraper:
        scraper_total = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(ScraperTask)
                    .where(*scraper_conditions)
                )
            ).scalar()
            or 0
        )
        scraper_rows = await _fetch_unified_scraper_rows(
            db, scraper_conditions, window
        )

    # 两表各自已按「paused 优先, created_at desc, id desc」取出前 window 条；
    # 合并排序后切出当前页（同时间戳时队列条目在前，稳定且可复现）。
    records: list[tuple[bool, datetime, int, str, Any]] = []
    for row in queue_rows:
        records.append(
            (
                row.status == "paused",
                _created_at_or_min(row.created_at),
                row.id,
                "queue",
                row,
            )
        )
    for row in scraper_rows:
        records.append(
            (
                row.status == "paused",
                _created_at_or_min(row.created_at),
                row.id,
                "scraper",
                row,
            )
        )
    records.sort(key=lambda rec: (rec[0], rec[1], rec[2]), reverse=True)
    start = (page - 1) * size
    page_records = records[start : start + size]

    # 只对当前页的队列行解析 result（历史空摘要才回退 result 前缀），不在窗口期读大字段
    page_queue_rows = [rec[4] for rec in page_records if rec[3] == "queue"]
    fallback = await _resolve_result_summaries(db, page_queue_rows)
    items: list[UnifiedQueueTaskOut | UnifiedScraperTaskOut] = []
    for _, _, _, source, row in page_records:
        if source == "queue":
            payload = dict(row._mapping)
            result = payload.get("result_summary")
            if result is None:
                result = fallback.get(row.id)
            payload["result"] = result
            items.append(UnifiedQueueTaskOut.model_validate(payload))
        else:
            items.append(UnifiedScraperTaskOut.model_validate(row))

    # 活动态与前端 isActiveStatus 同口径：非终态、非 paused。
    # 采集任务的 completed 归一化为 success（终态），这里显式排除。
    has_active_queue = (
        await db.execute(
            select(TaskQueue.id)
            .where(
                TaskQueue.status.not_in(("paused", "success", "failed", "cancelled"))
            )
            .limit(1)
        )
    ).first() is not None
    has_active_scraper = (
        await db.execute(
            select(ScraperTask.id)
            .where(
                ScraperTask.status.not_in(
                    ("paused", "completed", "success", "failed", "cancelled")
                )
            )
            .limit(1)
        )
    ).first() is not None
    has_failed_scraper = (
        await db.execute(
            select(ScraperTask.id).where(ScraperTask.status == "failed").limit(1)
        )
    ).first() is not None

    return {
        "items": items,
        "total": queue_total + scraper_total,
        "page": page,
        "size": size,
        "has_active": has_active_queue or has_active_scraper,
        "has_failed_scraper": has_failed_scraper,
    }


@router.get("/types", response_model=TaskTypesOut)
async def get_task_types() -> dict:
    """返回任务类型与可暂停/可取消/GPU 互斥契约。

    前端不再手写三份类型清单；启动时拉取本接口并应用到展示层，
    接口不可用时前端回退内置默认值。
    """
    from app.services.task_runner import (
        GPU_EXCLUSIVE_TASK_TYPES,
        TASK_TYPES,
    )

    return {
        "statuses": [status.value for status in TaskStatus],
        "types": sorted(TASK_TYPES),
        "cancelable": sorted(set(_CANCELABLE_RUNNING_TYPES) & TASK_TYPES),
        "pausable": sorted(set(_PAUSABLE_RUNNING_TYPES) & TASK_TYPES),
        "gpu_exclusive": sorted(GPU_EXCLUSIVE_TASK_TYPES),
    }


@router.get("/{task_id}/result", response_model=TaskResultOut)
async def get_task_result(
    task_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """返回任务完整 result（大字段按需加载；列表/详情默认不再返回）。"""
    row = (
        await db.execute(
            select(TaskQueue.id, TaskQueue.result).where(TaskQueue.id == task_id)
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="任务未找到")
    return {"id": row[0], "result": row[1]}


@router.get("/{task_id}", response_model=TaskOut)
async def get_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
) -> TaskOut:
    """查询单个任务状态（供前端轮询进度）。

    只读取轻量列 + result_summary，不读 result / stage_state；完整结果走
    ``GET /api/tasks/{id}/result``，避免轮询时反复读取 2.9MB JSON。
    """
    row = (
        await db.execute(
            select(*_LIGHT_COLUMNS).where(TaskQueue.id == task_id)
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="任务未找到")
    payload = dict(row._mapping)
    payload["result"] = payload.get("result_summary")
    return TaskOut.model_validate(payload)


@router.get("/{task_id}/runs", response_model=list[TaskRunOut])
async def list_task_runs(
    task_id: int,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> list[TaskRunLog]:
    """查询任务的运行台账：每次执行尝试一行（含重试），按开始时间升序。

    对应 ``task_run_logs`` 表（worker 写入，worker 启动时按保留期清理）。
    此前只有表、没有读接口，排障只能手写 SQL；任务详情页「运行记录」用它。
    """
    exists = (
        await db.execute(select(TaskQueue.id).where(TaskQueue.id == task_id))
    ).scalar_one_or_none()
    if exists is None:
        raise HTTPException(status_code=404, detail="任务未找到")
    # 先取最近 N 条，再翻转为升序返回：重试很多的任务不能只看到最早几次
    rows = (
        await db.execute(
            select(TaskRunLog)
            .where(TaskRunLog.task_id == task_id)
            .order_by(TaskRunLog.id.desc())
            .limit(limit)
        )
    ).scalars().all()
    return list(reversed(rows))


@router.post("/{task_id}/cancel", response_model=TaskCancelOut)
async def cancel_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """取消任务：

    - ``pending``（等待运行）：物理删除该任务记录（需求：取消后从历史与
      ``task_queue`` 表中直接移除，不保留）。
    - ``running`` 且类型在 :data:`_CANCELABLE_RUNNING_TYPES` 内（人脸扫描/匹配、
      标签网络分析、f2 一键获取素材、批量/组合分析、质量审核、向量回填）：标记为
      cancelled（运行中取消的既有能力，记录保留；执行器每批/每文件检查后自行停止，
      已产出的分析日志、标签、审核结果与向量全部保留）。
    - ``paused`` 且类型在 :data:`_PAUSABLE_RUNNING_TYPES` 内：**直接标记 cancelled**
      （终态）——暂停中的任务不占资源，用户点「取消」就是不想做了，没必要先恢复再取消。
      暂停任务不会被 worker 认领（只认领 pending），所以这里没有竞态。
    - 其余状态（success/failed/cancelled 及不可运行中取消的 running 类型）：
      返回 400，记录保持不变。

    删除采用「带状态条件的原子 DELETE」：若与 worker 认领（pending→running）
    发生竞态，删除落空（rowcount=0），按非 pending 状态处理并返回 400，
    避免误删正在执行的任务。
    """
    # 先确认任务存在（404），后续按状态分支处理
    task = await db.get(TaskQueue, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务未找到")

    if task.status == "pending":
        # 先捕获普通值：物理删除后不再依赖 task ORM 对象状态
        task_type = task.type
        result = await db.execute(
            delete(TaskQueue).where(TaskQueue.id == task_id, TaskQueue.status == "pending")
        )
        # 台账已由 task_run_logs.task_id 的 ON DELETE CASCADE 自动清理
        if result.rowcount == 0:
            await db.commit()
            # 竞态：读取 pending 后任务已被 worker 认领为 running（或已被并发删除），
            # 按非 pending 处理，绝不误删正在执行的任务
            current = await db.get(TaskQueue, task_id, populate_existing=True)
            state = current.status if current else "已删除"
            raise HTTPException(
                status_code=409,
                detail=f"任务已开始执行（当前状态 {state}），不能删除",
            )
        # pending 任务「取消」= 物理删除，runner 永远不会执行：同步收尾 apply 批次，
        # 否则 AnalysisApplyBatch 会卡在 pending（latest_apply 卡 pending、无法回滚）。
        await sync_apply_batch_on_task_cancel_or_delete(
            db, task_type=task_type, task_id=task_id
        )
        await db.commit()
        return {"message": "任务已删除", "task_id": task_id, "deleted": True}

    # 运行中（白名单内）或已暂停（可暂停类型）都可取消：前者执行器感知后自行停止，
    # 后者本来就停着，直接置终态。两者都用带状态条件的原子 UPDATE 防并发改状态。
    cancelable_states: tuple[str, ...]
    if task.status == "running" and task.type in _CANCELABLE_RUNNING_TYPES:
        cancelable_states = ("running",)
    elif task.status == "paused" and task.type in _PAUSABLE_RUNNING_TYPES:
        cancelable_states = ("paused",)
    else:
        cancelable_states = ()

    if cancelable_states:
        result = await db.execute(
            update(TaskQueue)
            .where(
                TaskQueue.id == task_id,
                TaskQueue.status.in_(cancelable_states),
                TaskQueue.type.in_(
                    tuple(set(_CANCELABLE_RUNNING_TYPES) | set(_PAUSABLE_RUNNING_TYPES))
                ),
            )
            .values(status="cancelled", error="用户手动取消", updated_at=utcnow())
        )
        if result.rowcount == 0:
            await db.commit()
            await db.refresh(task)
            raise HTTPException(
                status_code=409,
                detail=f"任务状态已变化（当前状态 {task.status}），无法取消",
            )
        # 运行中取消同样同步 apply 批次（runner 存活时会在条目边界收尾，这里兜底
        # 覆盖「执行器已死/尚未进入循环」等不会经过 runner 收尾的情况；幂等）。
        await sync_apply_batch_on_task_cancel_or_delete(
            db, task_type=task.type, task_id=task.id
        )
        await db.commit()
        # 取消达到终态：广播 cancelled 事件（安全入口，失败静默降级为轮询）
        task.status = "cancelled"
        task.error = "用户手动取消"
        await _broadcast_task_event(task, "cancelled", error="用户手动取消")
        return {"message": "任务已取消", "task_id": task_id}
    raise HTTPException(
        status_code=409,
        detail=f"仅等待中的任务可以取消并删除（当前状态 {task.status}）",
    )


@router.post("/{task_id}/pause", response_model=TaskCancelOut)
async def pause_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """暂停任务（tag_network_analyze / batch_analyze / multi_analyze / quality_check /
    f2_import / vector_backfill 支持）：

    - 标记为 ``paused``，保存当前中间状态（last_stage + stage_state；
      batch/multi 的进度已由执行器逐批落库，quality_check 的已判定结果写在
      `quality_status` 与审核日志里，f2_import 的已下载文件与已入库素材天然保留，
      vector_backfill 的进度落在 ``done`` 且已算向量已批量写入 LanceDB，
      都无需额外状态）；
    - 执行器在下一个批次/进度检查点感知到 paused 后保存进度并返回。
    """
    task = await db.get(TaskQueue, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务未找到")

    if task.status != "running" or task.type not in _PAUSABLE_RUNNING_TYPES:
        raise HTTPException(
            status_code=409,
            detail=(
                f"仅运行中的 {_type_names(_PAUSABLE_RUNNING_TYPES)} 任务可暂停"
                f"（当前状态 {task.status}）"
            ),
        )

    # 标记为 paused，等待执行器保存状态并返回
    result = await db.execute(
        update(TaskQueue)
        .where(TaskQueue.id == task_id, TaskQueue.status == "running")
        .values(status="paused", paused_at=utcnow(), updated_at=utcnow())
    )
    await db.commit()
    if result.rowcount == 0:
        await db.refresh(task)
        raise HTTPException(
            status_code=409,
            detail=f"任务状态已变化（当前状态 {task.status}），无法暂停",
        )
    task.status = "paused"
    task.paused_at = utcnow()
    await _broadcast_task_event(task, "paused")
    return {"message": "任务已暂停", "task_id": task_id}


@router.post("/{task_id}/resume", response_model=TaskCancelOut)
async def resume_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """恢复任务（tag_network_analyze / batch_analyze / multi_analyze / quality_check /
    f2_import / vector_backfill 支持）：

    - 所有可暂停类型（含 ``tag_network_analyze``）恢复为 ``pending``，由 worker
      重新认领执行；``tag_network_analyze`` 目前没有可靠的阶段快照，按幂等重跑处理，
      不再置成没有执行者的 ``running``；
    - ``batch_analyze`` / ``multi_analyze``（批量/组合分析）：恢复为 ``pending``
      并清空认领信息，由 worker 重新认领执行；执行器按「已有成功分析日志的
      素材跳过」幂等续算，进度不丢失。
    - ``quality_check``（质量审核）：同样恢复为 ``pending`` 重新执行；执行器只查
      ``quality_status == 'pending'`` 的素材，已判定的（approved/rejected）自动跳过。
    - ``f2_import``（一键获取素材）：同样恢复为 ``pending`` 重新执行；增量下载
      与内容/平台 ID 判重保证已下载、已入库的部分自动跳过。
    - ``vector_backfill``（向量回填）：同样恢复为 ``pending``；执行器从 ``done``
      这个断点续算，**不重跑已编码的素材**（图像向量要逐张跑 CLIP，全量重来的
      代价不能接受），已写入 LanceDB 的向量保持幂等。
    """
    task = await db.get(TaskQueue, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务未找到")

    if task.status != "paused" or task.type not in _PAUSABLE_RUNNING_TYPES:
        raise HTTPException(
            status_code=409,
            detail=(
                f"仅已暂停的 {_type_names(_PAUSABLE_RUNNING_TYPES)} 任务可恢复"
                f"（当前状态 {task.status}）"
            ),
        )

    # paused 只是「暂停请求已落库」；执行器可能还在当前批次里。
    # 等执行器在批次边界返回并由 worker 清掉 claimed_by（暂停确认）后再恢复，
    # 避免旧执行器尚未退出就被重新认领，出现同一任务两代并发。
    if task.claimed_by is not None:
        raise HTTPException(
            status_code=409,
            detail="任务正在暂停收尾，请稍后重试恢复",
        )

    # 所有可暂停类型统一放回 pending：worker 只认领 pending；置 running 会
    # 形成无人执行的僵尸（tag_network 没有可靠阶段快照，按幂等重跑）。
    values = {
        "status": "pending",
        "claimed_by": None,
        "heartbeat_at": None,
        "paused_at": None,
        "next_retry_at": None,
        "updated_at": utcnow(),
    }
    result = await db.execute(
        update(TaskQueue)
        .where(
            TaskQueue.id == task_id,
            TaskQueue.status == "paused",
            TaskQueue.claimed_by.is_(None),
        )
        .values(**values)
    )
    await db.commit()
    if result.rowcount == 0:
        await db.refresh(task)
        raise HTTPException(
            status_code=409,
            detail=f"任务状态已变化（当前状态 {task.status}），无法恢复",
        )
    task.status = values["status"]
    task.paused_at = None
    await _broadcast_task_event(task, values["status"])
    return {"message": "任务已恢复", "task_id": task_id}


@router.delete("/{task_id}", response_model=TaskCancelOut)
async def delete_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """删除任务记录：终态（success/failed/cancelled）、暂停（paused）与「僵尸 running」可物理删除。

    - pending：拒绝删除（待执行任务会重新排队；如确需移除请走取消接口，
      其对 pending 即物理删除）
    - running：仅当心跳超时（认领它的 worker 已死，如停电/进程崩溃遗留的
      僵尸任务）可删除；worker 正在正常执行（心跳新鲜）的任务拒绝删除
    - paused：允许删除——暂停任务不会被 worker 认领（仅 pending 被认领）、
      无心跳、不会再自动执行，等同静止状态，可安全物理删除
    供任务管理页「删除任务」按钮清理历史记录（采集任务走采集专用删除接口）。
    """
    task = await db.get(TaskQueue, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务未找到")
    if task.status == "pending":
        raise HTTPException(
            status_code=409,
            detail="任务状态为 pending，不能删除（如需移除请使用取消操作）",
        )
    stale_before = utcnow() - timedelta(
        seconds=settings.worker_stale_heartbeat_threshold_seconds
    )
    if task.status == "running":
        # 心跳判定与 worker 启动时的僵尸重置（_reset_stale_tasks）一致
        zombie = task.heartbeat_at is None or task.heartbeat_at < stale_before
        if not zombie:
            raise HTTPException(
                status_code=409,
                detail="任务正在执行中（心跳正常），不能删除",
            )
    if task.status == "paused" and task.claimed_by is not None:
        raise HTTPException(
            status_code=409,
            detail="任务正在暂停收尾，请稍后重试或先取消",
        )
    # 删除后不再依赖 task ORM 对象状态
    task_type = task.type
    # 原子删除：二次确认状态仍落在可删范围（终态 / 僵尸 running / 暂停），
    # 防止删除瞬间正在执行 / 已被 worker 重置为 pending
    result = await db.execute(
        delete(TaskQueue).where(
            TaskQueue.id == task_id,
            or_(
                TaskQueue.status.in_(("success", "failed", "cancelled")),
                and_(
                    TaskQueue.status == "paused",
                    TaskQueue.claimed_by.is_(None),
                ),
                and_(
                    TaskQueue.status == "running",
                    or_(
                        TaskQueue.heartbeat_at.is_(None),
                        TaskQueue.heartbeat_at < stale_before,
                    ),
                ),
            ),
        )
    )
    # 台账已由 task_run_logs.task_id 的 ON DELETE CASCADE 自动清理
    if result.rowcount == 0:
        await db.commit()
        current = await db.get(TaskQueue, task_id, populate_existing=True)
        state = current.status if current else "已删除"
        raise HTTPException(
            status_code=409,
            detail=f"任务状态已变化（当前状态 {state}），不能删除",
        )
    # 删除的是 apply_analysis 任务：同步收尾绑定批次（pending/running 批次 → cancelled，
    # 保留已落快照可回滚；回滚任务 → 清空绑定、保留快照可重试）。
    await sync_apply_batch_on_task_cancel_or_delete(
        db, task_type=task_type, task_id=task_id
    )
    await db.commit()
    return {"message": "任务已删除", "task_id": task_id, "deleted": True}
