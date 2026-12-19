"""Worker 独立心跳线程与心跳写入。

从 ``app/worker.py`` 抽出：心跳不依赖 worker 主事件循环，独立线程持有 sqlite 连接，
每 ``_HEARTBEAT_INTERVAL`` 秒刷新服务心跳与已认领任务心跳。
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import threading

from app.config import settings
from app.utils.time import utcnow

logger = logging.getLogger(__name__)

# 心跳间隔（秒）：可由 WORKER_HEARTBEAT_INTERVAL_SECONDS 覆盖。
_HEARTBEAT_INTERVAL = float(getattr(settings, "worker_heartbeat_interval_seconds", 10.0))


def _write_heartbeat_sync(worker_id: str, conn: sqlite3.Connection) -> None:
    """同步写一次服务心跳与已认领任务心跳。

    由独立线程调用；不回滚/提交错误由线程循环处理。``updated_at`` 显式保留原值，
    避免心跳掩盖执行器进度（看门狗依赖它判断卡死）。

    心跳覆盖 ``running`` 以及 **paused/cancelled 但 claimed_by 未清** 的任务：
    暂停/取消接口只改状态，旧执行协程可能还在当前 chunk 里跑 Ollama；继续续租
    才能让「心跳未过期 = 执行者仍存活」成立（GPU 互斥与僵尸回收都依赖它）。
    旧协程退出并清掉 claimed_by 后不再命中；worker 崩溃后心跳停止、过期回收。
    """
    now = utcnow()
    stamp = now.strftime("%Y-%m-%d %H:%M:%S.%f")
    conn.execute(
        """
        INSERT INTO service_heartbeats
            (service_id, service_type, pid, started_at, last_heartbeat_at)
        VALUES (?, 'worker', ?, ?, ?)
        ON CONFLICT(service_id) DO UPDATE SET
            last_heartbeat_at = excluded.last_heartbeat_at,
            pid = excluded.pid
        """,
        (worker_id, os.getpid(), stamp, stamp),
    )
    conn.execute(
        "UPDATE task_queue SET heartbeat_at = ?, updated_at = updated_at "
        "WHERE status IN ('running', 'paused', 'cancelled') AND claimed_by = ?",
        (stamp, worker_id),
    )
    conn.commit()


def _heartbeat_thread_worker(worker_id: str, stop_event: threading.Event) -> None:
    """独立线程的心跳循环：不依赖 worker 主事件循环是否被 GPU 任务阻塞。"""
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(settings.db_file_path), timeout=30)
        conn.execute("PRAGMA busy_timeout=30000")
        while not stop_event.is_set():
            try:
                _write_heartbeat_sync(worker_id, conn)
            except Exception as exc:  # noqa: BLE001 —— 单次失败不能杀死心跳线程
                logger.warning("worker 心跳写入失败: %s", exc)
                try:
                    conn.rollback()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("心跳写失败后 rollback 也失败（忽略）：%s", exc)
            if stop_event.wait(_HEARTBEAT_INTERVAL):
                break
    except Exception:  # noqa: BLE001 —— 线程退出只记录，不影响主进程
        logger.exception("worker 心跳线程异常退出")
    finally:
        if conn is not None:
            conn.close()


async def _heartbeat_loop(worker_id: str) -> None:
    """心跳生命周期协程：启动独立线程，取消时停止并回收线程。"""
    stop_event = threading.Event()
    thread = threading.Thread(
        target=_heartbeat_thread_worker,
        args=(worker_id, stop_event),
        name=f"worker-heartbeat-{worker_id}",
        daemon=True,
    )
    thread.start()
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        stop_event.set()
        await asyncio.to_thread(thread.join, 5.0)
