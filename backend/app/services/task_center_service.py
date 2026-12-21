"""任务中心数据服务：任务列表/统一列表、详情、取消/暂停/恢复/删除与运行台账。

从 ``app/routers/tasks.py`` 下沉；路由层只保留参数解析与 service 调用。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, case, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.scraper import ScraperTask
from app.models.task import TaskQueue, TaskStatus
from app.models.task_run_log import TaskRunLog
from app.schemas.task import (
    TaskOut,
    UnifiedQueueTaskOut,
    UnifiedScraperTaskOut,
)
from app.services.task_constants import (
    CANCELABLE_RUNNING_TYPES as _CANCELABLE_RUNNING_TYPES,
    PAUSABLE_RUNNING_TYPES as _PAUSABLE_RUNNING_TYPES,
)
from app.services.task_runners.apply_analysis import (
    sync_apply_batch_on_task_cancel_or_delete,
)
from app.services.task_runners.common import _broadcast_task_event
from app.utils.time import utcnow

logger = logging.getLogger(__name__)

RESULT_PREVIEW_CHARS = 8192


_LIGHT_COLUMNS = [
    column for column in TaskQueue.__table__.columns if column.key not in ("result", "stage_state")
]


_SCRAPER_STATUS_BY_NORMALIZED: dict[str, tuple[str, ...]] = {
    "pending": ("pending",),
    "running": ("running",),
    "paused": ("paused",),
    "success": ("completed", "success"),
    "failed": ("failed",),
    "cancelled": ("cancelled",),
}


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


async def _resolve_result_summaries(db: AsyncSession, rows: Sequence[Any]) -> dict[int, dict | None]:
    """解析列表页各行的 result：优先 result_summary，历史空摘要行回退 result 前缀。

    仅当 ``result_summary`` 为 NULL（启动回填尚未跑完/失败的历史行）才查询
    ``result`` 的 8KB 前缀；返回 ``{task_id: result_or_None}``，没有需要回退的行
    时返回空字典（不额外查库）。
    """
    missing_ids = [row.id for row in rows if row._mapping["result_summary"] is None]
    if not missing_ids:
        return {}
    # 只有 result 非空的历史行才需要前缀回退；pending/running 本来就没有结果
    with_result = (
        (
            await db.execute(
                select(TaskQueue.id).where(TaskQueue.id.in_(missing_ids), TaskQueue.result.isnot(None))
            )
        )
        .scalars()
        .all()
    )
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


def _status_filter_value(status: TaskStatus | str | None) -> str | None:
    """把状态筛选参数归一化为字符串（兼容直接调用 handler 时传 str）。"""
    if status is None:
        return None
    return status.value if isinstance(status, TaskStatus) else str(status)


def _unified_queue_conditions(status: TaskStatus | str | None, task_type: str | None) -> list[Any]:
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
            ScraperTask.status.in_(_SCRAPER_STATUS_BY_NORMALIZED.get(status_value, (status_value,)))
        )
    return conditions


async def _fetch_unified_queue_rows(db: AsyncSession, conditions: list[Any], limit: int) -> list[Any]:
    """取统一列表窗口内（前 limit 条）的队列任务行，轻量列不读大 result。

    排序口径：running 最前，其次 pending（按创建时间正序排队），再次 paused，
    其余终态按创建时间倒序。与前端 ``compareUnifiedTasks`` 保持一致。
    """
    rows = (
        await db.execute(
            select(*_LIGHT_COLUMNS)
            .where(*conditions)
            .order_by(*_task_order_by(TaskQueue.status, TaskQueue.created_at, TaskQueue.id))
            .limit(limit)
        )
    ).all()
    return list(rows)


async def _fetch_unified_scraper_rows(
    db: AsyncSession, conditions: list[Any], limit: int
) -> list[ScraperTask]:
    """取统一列表窗口内（前 limit 条）的采集任务行（与队列任务同一排序口径）。"""
    rows = (
        (
            await db.execute(
                select(ScraperTask)
                .where(*conditions)
                .order_by(
                    *_task_order_by(
                        ScraperTask.status, ScraperTask.created_at, ScraperTask.id
                    )
                )
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


def _created_at_or_min(value: datetime | None) -> datetime:
    """排序用 created_at 兜底：异常空值排到最旧，避免排序时 None 比较报错。"""
    return value or datetime.min


def _task_status_rank(status: str | None) -> int:
    """任务展示优先级：运行中 → 排队中（按时间先后）→ 已暂停 → 终态。"""
    if status == "running":
        return 0
    if status == "pending":
        return 1
    if status == "paused":
        return 2
    return 3


def _task_order_by(status_col: Any, created_col: Any, id_col: Any) -> list[Any]:
    """SQL 任务排序：running 最前，pending 创建时间正序，其余组按创建时间倒序。

    pending 与其它组方向相反，用两组 CASE 键分别排序；状态优先级在前，
    不同状态之间不会受 NULL/占位值影响。id 在同一秒创建时兜底保证分页稳定。
    """
    sentinel_id = 2**31 - 1
    return [
        case(
            (status_col == "running", 0),
            (status_col == "pending", 1),
            (status_col == "paused", 2),
            else_=3,
        ),
        case((status_col == "pending", created_col), else_=datetime.max).asc(),
        case((status_col != "pending", created_col), else_=datetime.min).desc(),
        case((status_col == "pending", id_col), else_=sentinel_id).asc(),
        case((status_col != "pending", id_col), else_=0).desc(),
    ]


def _task_sort_key(
    status: str | None,
    created_at: datetime | None,
    task_id: int,
    source: str,
) -> tuple[int, float, int, int]:
    """统一列表跨表合并排序键：与 ``_task_order_by`` 同口径。

    pending 用正序时间、id；其它状态用负序时间、id，让 running 内的较新任务
    排在前面、终态内较新任务也排在前面。source 仅作同时间同 id 的稳定兜底。
    """
    rank = _task_status_rank(status)
    created = _created_at_or_min(created_at)
    age_seconds = (created - datetime.min).total_seconds()
    if status == "pending":
        time_key = age_seconds
        id_key = task_id
    else:
        time_key = -age_seconds
        id_key = -task_id
    return (rank, time_key, id_key, 0 if source == "queue" else 1)


def _type_names(types: tuple[str, ...]) -> str:
    """把任务类型白名单格式化为中文提示，避免直接把 Python tuple 塞给用户。"""
    return "、".join(types)


async def list_tasks(
    page: int,
    size: int,
    status: TaskStatus | str | None,
    task_type: str | None,
    db: AsyncSession,
) -> dict:
    """分页查询任务列表，可按状态 / 类型筛选。

    排序：**运行中排最前，其次是待排队任务（按创建时间正序，即先入队先展示）**，
    再次是已暂停任务，其余终态按创建时间倒序。同一时间用 id 稳定兜底；
    与前端 `compareUnifiedTasks` 保持同一口径。

    性能：分页只取「除 result 外的所有列」，再按 8KB 前缀单独查 result——避免把
    单条 2.9MB 的重型结果整列读出来（历史数据 200 行会到 30MB/次，前端还每 5 秒
    轮询）。超长结果的列表里 ``result=None``，完整结果走详情接口。
    """
    conditions = []
    if status:
        conditions.append(TaskQueue.status == status)
    if task_type:
        conditions.append(TaskQueue.type == task_type)

    total = (await db.execute(select(func.count()).select_from(TaskQueue).where(*conditions))).scalar() or 0

    page_rows = (
        await db.execute(
            select(*_LIGHT_COLUMNS)
            .where(*conditions)
            .order_by(*_task_order_by(TaskQueue.status, TaskQueue.created_at, TaskQueue.id))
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


async def list_unified_tasks(
    page: int,
    size: int,
    status: TaskStatus | str | None,
    task_type: str | None,
    db: AsyncSession,
) -> dict:
    """任务中心统一列表：服务端聚合任务队列与采集任务，并完成筛选/排序/分页。

    **为什么要有这个接口**：前端原先分别拉 ``/api/tasks?size=200`` 与
    ``/api/scraper/tasks?size=200`` 后在浏览器里合并、筛选、分页——两张表各自
    只取前 200 条，合并后分页必然漏任务（历史任务被截断、翻页顺序漂移）。
    这里把两表合并排序后切页：各自最多取前 ``page * size`` 条（有界，不整表
    load），合并后再切出当前页，跨表分页精确。

    **排序**：``running`` 最前，随后 ``pending`` 按 ``created_at`` 正序（排队先后），
    再次 ``paused``，其余终态按 ``created_at`` 倒序；同时间用 id 兜底保证
    翻页顺序稳定（同前端 ``compareUnifiedTasks`` 口径）。

    **筛选**：
    - ``status``：空=全部；``success`` 同时匹配采集任务的 ``completed``
      （归一化口径）；``pending/running/paused/failed/cancelled`` 匹配各自归一化
      状态；非法状态由 FastAPI 按 ``TaskStatus`` 枚举返回 422。
    - ``task_type``：空=全部；``scraper`` 只匹配采集任务；其它值只匹配队列任务类型。

    **条目字段**：队列条目 = ``TaskOut`` 全部字段（含 ``claimed_by``，供前端在
    paused 收尾窗口禁用恢复/删除）+ ``source="queue"``；采集条目 =
    ``ScraperTaskOut`` 全部字段 + ``source="scraper"``。两表 id 各自自增可能
    重复，前端必须按 ``source + id`` 区分。

    **全局标记**（不受筛选/分页影响，与前端 ``useTaskCenter`` 的 computed 一致）：
    - ``has_active``：任一表存在 pending/running（非终态且非 paused）；
    - ``has_failed_scraper``：采集任务存在 failed（驱动「重试失败采集任务」按钮）。
    """
    include_queue = task_type != "scraper"
    include_scraper = not task_type or task_type == "scraper"
    queue_conditions = _unified_queue_conditions(status, task_type)
    scraper_conditions = _unified_scraper_conditions(status)
    window = page * size

    queue_total = 0
    scraper_total = 0
    queue_rows: list[Any] = []
    scraper_rows: list[ScraperTask] = []
    if include_queue:
        queue_total = int(
            (await db.execute(select(func.count()).select_from(TaskQueue).where(*queue_conditions))).scalar()
            or 0
        )
        queue_rows = await _fetch_unified_queue_rows(db, queue_conditions, window)
    if include_scraper:
        scraper_total = int(
            (
                await db.execute(select(func.count()).select_from(ScraperTask).where(*scraper_conditions))
            ).scalar()
            or 0
        )
        scraper_rows = await _fetch_unified_scraper_rows(db, scraper_conditions, window)

    # 两表各自已按运行中优先、排队中正序、其他倒序取出前 window 条；
    # 合并排序后切出当前页（同时间戳时队列条目在前，稳定且可复现）。
    records: list[tuple[str, Any]] = []
    for row in queue_rows:
        records.append(("queue", row))
    for row in scraper_rows:
        records.append(("scraper", row))
    records.sort(
        key=lambda rec: _task_sort_key(
            rec[1].status, rec[1].created_at, rec[1].id, rec[0]
        )
    )
    start = (page - 1) * size
    page_records = records[start : start + size]

    # 只对当前页的队列行解析 result（历史空摘要才回退 result 前缀），不在窗口期读大字段
    page_queue_rows = [rec[1] for rec in page_records if rec[0] == "queue"]
    fallback = await _resolve_result_summaries(db, page_queue_rows)
    items: list[UnifiedQueueTaskOut | UnifiedScraperTaskOut] = []
    for source, row in page_records:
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
            .where(TaskQueue.status.not_in(("paused", "success", "failed", "cancelled")))
            .limit(1)
        )
    ).first() is not None
    has_active_scraper = (
        await db.execute(
            select(ScraperTask.id)
            .where(ScraperTask.status.not_in(("paused", "completed", "success", "failed", "cancelled")))
            .limit(1)
        )
    ).first() is not None
    has_failed_scraper = (
        await db.execute(select(ScraperTask.id).where(ScraperTask.status == "failed").limit(1))
    ).first() is not None

    return {
        "items": items,
        "total": queue_total + scraper_total,
        "page": page,
        "size": size,
        "has_active": has_active_queue or has_active_scraper,
        "has_failed_scraper": has_failed_scraper,
    }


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


async def get_task_result(
    task_id: int,
    db: AsyncSession,
) -> dict:
    """返回任务完整 result（大字段按需加载；列表/详情默认不再返回）。"""
    row = (await db.execute(select(TaskQueue.id, TaskQueue.result).where(TaskQueue.id == task_id))).first()
    if not row:
        raise HTTPException(status_code=404, detail="任务未找到")
    return {"id": row[0], "result": row[1]}


async def get_task(
    task_id: int,
    db: AsyncSession,
) -> TaskOut:
    """查询单个任务状态（供前端轮询进度）。

    只读取轻量列 + result_summary，不读 result / stage_state；完整结果走
    ``GET /api/tasks/{id}/result``，避免轮询时反复读取 2.9MB JSON。
    """
    row = (await db.execute(select(*_LIGHT_COLUMNS).where(TaskQueue.id == task_id))).first()
    if not row:
        raise HTTPException(status_code=404, detail="任务未找到")
    payload = dict(row._mapping)
    payload["result"] = payload.get("result_summary")
    return TaskOut.model_validate(payload)


async def list_task_runs(
    task_id: int,
    limit: int,
    db: AsyncSession,
) -> list[TaskRunLog]:
    """查询任务的运行台账：每次执行尝试一行（含重试），按开始时间升序。

    对应 ``task_run_logs`` 表（worker 写入，worker 启动时按保留期清理）。
    此前只有表、没有读接口，排障只能手写 SQL；任务详情页「运行记录」用它。
    """
    exists = (await db.execute(select(TaskQueue.id).where(TaskQueue.id == task_id))).scalar_one_or_none()
    if exists is None:
        raise HTTPException(status_code=404, detail="任务未找到")
    # 先取最近 N 条，再翻转为升序返回：重试很多的任务不能只看到最早几次
    rows = (
        (
            await db.execute(
                select(TaskRunLog)
                .where(TaskRunLog.task_id == task_id)
                .order_by(TaskRunLog.id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return list(reversed(rows))


async def cancel_task(
    task_id: int,
    db: AsyncSession,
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
        await sync_apply_batch_on_task_cancel_or_delete(db, task_type=task_type, task_id=task_id)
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
                TaskQueue.type.in_(tuple(set(_CANCELABLE_RUNNING_TYPES) | set(_PAUSABLE_RUNNING_TYPES))),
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
        await sync_apply_batch_on_task_cancel_or_delete(db, task_type=task.type, task_id=task.id)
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


async def pause_task(
    task_id: int,
    db: AsyncSession,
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
                f"仅运行中的 {_type_names(_PAUSABLE_RUNNING_TYPES)} 任务可暂停（当前状态 {task.status}）"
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


async def resume_task(
    task_id: int,
    db: AsyncSession,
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
                f"仅已暂停的 {_type_names(_PAUSABLE_RUNNING_TYPES)} 任务可恢复（当前状态 {task.status}）"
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


async def delete_task(
    task_id: int,
    db: AsyncSession,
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
    stale_before = utcnow() - timedelta(seconds=settings.worker_stale_heartbeat_threshold_seconds)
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
    await sync_apply_batch_on_task_cancel_or_delete(db, task_type=task_type, task_id=task_id)
    await db.commit()
    return {"message": "任务已删除", "task_id": task_id, "deleted": True}
