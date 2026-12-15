"""后台任务共用辅助：错误类型、重试策略、分片、时间戳、并发常量等。

本模块被各任务执行器（batch_analyze / quality_check / batch_delete / deduplicate）
及 worker 进程（app/worker.py）共用，避免跨模块重复定义。
"""

import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.task import TaskQueue
from app.utils.time import utcnow

logger = logging.getLogger(__name__)


def _analyze_concurrency() -> int:
    """读取批内分析并发度（settings.analyze_concurrency，最小 1）。

    批量分析/组合分析/质量审核任务内部同时分析的素材数，.env 用
    ANALYZE_CONCURRENCY 配置。运行时动态读取（而非导入期快照），
    便于测试与配置热调；值越大 Ollama 显存压力越大，建议 1~2。
    """
    return max(1, int(settings.analyze_concurrency))


# 兼容旧引用：task_runner / task_runners/__init__ 仍 re-export 该名字。
# 仅为导入期快照；执行器内部已改为调用 _analyze_concurrency() 动态读取。
_ANALYZE_CONCURRENCY = max(1, int(settings.analyze_concurrency))


async def _broadcast_task_event(
    task: TaskQueue, event: str, error: str | None = None
) -> None:
    """按事件契约构造任务事件并通过 task_events 安全广播（永不抛错）。

    事件契约见 app/services/task_events.py 模块 docstring
    （type="task_event"，event=running/progress/success/failed/cancelled）。
    广播失败由 task_events 内部静默降级（worker 进程无 WS 时自动跳过），
    绝不影响任务主流程。

    参数:
        task: 任务记录（字段已落库后调用，取当前 progress/done/total）
        event: 事件类型（running/progress/success/failed/cancelled）
        error: 失败原因（仅 failed 事件携带）
    """
    from app.services.task_events import broadcast_task_event

    await broadcast_task_event(
        {
            "type": "task_event",
            "event": event,
            "task_id": task.id,
            "task_type": task.type,
            "status": task.status,
            "progress": task.progress,
            "done": task.done,
            "total": task.total,
            "error": error,
        }
    )


class RecoverableTaskError(Exception):
    """可恢复错误：任务应自动重试（模型超时 / Ollama 连接失败 / SQLite 数据库锁）。"""


class PermanentTaskError(Exception):
    """永久错误：任务不应重试（图片损坏 / 文件不存在等）。"""


async def is_cancelled(db: AsyncSession, task: TaskQueue) -> bool:
    """任务是否被外部置为 ``cancelled``（各任务执行器统一的取消检查）。

    为什么收敛到一处：此前 enrich_blogger_profile / face_scan / phash_backfill 各写了一份
    同名同义的实现。口径只留一个来源——**只有显式 cancelled 才算取消**，``paused`` 不算
    （暂停要保留 stage_state 以便原处恢复，由执行器自己判定暂停时机）。
    """
    status = (
        await db.execute(select(TaskQueue.status).where(TaskQueue.id == task.id))
    ).scalar()
    return (status or "running") == "cancelled"


def _is_recoverable_error(message: str) -> bool:
    """判断错误消息是否属于「可恢复错误」。

    可恢复错误包括：模型响应超时、无法连接 Ollama、Ollama 服务不可用、
    Ollama 响应读取失败/连接被重置（httpx.ReadError / RemoteProtocolError 在
    analyze 层被包装成「读取 Ollama 响应失败」，quality 层退化为「调用失败」）、
    SQLite 数据库被锁（database is locked）。其余错误（图片损坏、文件不存在、
    模型未安装、请求被拒绝等）视为永久错误，不重试。

    为什么补「读取响应失败 / 调用失败 / 连接被重置」：Ollama 在长推理中途被
    OOM/重启掐断连接时，analyze 抛的是 httpx.ReadError/RemoteProtocolError，
    包装后的文案原先不在关键词表里，会被误判成永久错误直接 failed；而质量审核
    的 generic 兜底写的是「调用失败: ...」，同样会一次抖动就判死。这里只在
    文案层面补可恢复特征，不改变「模型未安装/图片损坏/文件不存在」等永久错误。

    参数:
        message: 错误消息

    返回:
        True 表示可恢复，False 表示永久错误
    """
    if not message:
        return False
    keywords = (
        "超时",
        "无法连接 Ollama",
        "无法连接",
        "Ollama 服务",
        "Ollama 返回",
        "返回空内容",
        "返回格式异常",
        "缺少 message",
        "暂时不可用",
        "请求过于频繁",
        "database is locked",
        "locked",
        # httpx 读响应/连接被对端重置：Ollama 中途重启、显存不足被杀等
        "读取 Ollama 响应失败",
        "读取响应失败",
        "调用失败",
        "连接被重置",
        "连接被关闭",
        "Connection reset",
        "connection reset",
        "ConnectionResetError",
        "ConnectionAbortedError",
        "RemoteProtocolError",
        "ReadError",
        "远程主机强迫关闭",
        "Server disconnected",
        "peer closed connection",
        "Remote end closed connection",
        "BrokenPipe",
        "broken pipe",
    )
    return any(k in message for k in keywords)


def _retry_delay(retry_count: int) -> int:
    """指数退避延迟（秒）：第 1 次约 30s，第 2 次约 2min。

    参数:
        retry_count: 当前已重试次数（1 表示第 1 次重试）
    """
    return min(120, 30 * (4 ** (retry_count - 1)))


def _chunked(values: list, size: int = 500) -> list[list]:
    """将列表按指定大小分片，避免 SQLite IN(...) 超过变量上限（SQLite 默认约 999 个变量）。

    参数:
        values: 待分片的列表
        size: 每片大小（默认 500，留足余量）

    返回:
        分片后的列表
    """
    return [values[i:i + size] for i in range(0, len(values), size)]


async def _delete_inspiration_vectors(inspiration_ids: list[str]) -> None:
    """批量删除素材在 LanceDB 中的向量（素材物理删除后调用）。

    删除函数由 app.services.vector_store 提供（并行 agent 实现），LanceDB 未安装时
    静默返回；此处额外兜底捕获异常并降级为警告，避免向量清理失败影响任务结果。
    """
    if not inspiration_ids:
        return
    try:
        from app.services.vector_store import delete_inspiration_vectors_batch
        await delete_inspiration_vectors_batch(inspiration_ids)
    except Exception as e:
        logger.warning(f"批量删除素材向量失败（忽略，不影响任务结果）: {e}")


async def _schedule_retry(db: AsyncSession, task: TaskQueue, error_msg: str) -> None:
    """安排任务自动重试（指数退避）；超过最大重试次数则标记失败。

    参数:
        db: 任务生命周期会话
        task: 任务记录
        error_msg: 本次失败原因
    """
    task.retry_count += 1
    task.error = error_msg
    # 重试前重置进度，避免重试任务显示 100% 却处于 pending
    task.progress = 0
    task.done = 0
    if task.retry_count <= task.max_retries:
        delay = _retry_delay(task.retry_count)
        task.status = "pending"
        task.next_retry_at = utcnow() + timedelta(seconds=delay)
        logger.warning(
            f"任务将自动重试 #{task.id}，第 {task.retry_count}/{task.max_retries} 次，{delay} 秒后"
        )
    else:
        task.status = "failed"
        task.next_retry_at = None
        logger.error(f"任务已超过最大重试次数，标记失败: #{task.id}")


async def current_status(db: AsyncSession, task_id: int) -> str:
    """重新读取任务当前状态（供取消 / 暂停判定）。

    为什么放在共用模块：几乎所有长任务执行器都要在循环里问「任务被取消了没」——
    f2 导入的三个取数阶段、入库阶段、质量审核任务都各有一份同样的实现（甚至
    转发壳），重复到「改一处漏两处」。这里定一处，各执行器按需引用。

    **测试约定（很重要）**：执行器要能在测试里被模拟取消/暂停，就必须让
    `monkeypatch.setattr(<执行器模块>, "_current_status", fake)` 生效——所以调用方
    应该在**自己的模块里**持有这个名字（`from ... import current_status as
    _current_status`，或由编排层把它作为参数注入阶段函数），不要在调用点写
    `common.current_status(...)`：那样 patch 不到，取消行为会**静默失效**。
    """
    result = await db.execute(select(TaskQueue.status).where(TaskQueue.id == task_id))
    return result.scalar() or "running"
