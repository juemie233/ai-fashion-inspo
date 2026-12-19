"""服务进程后台周期任务：垃圾桶回收、定时采集/排期、摘要回填与启动清理。

从 ``app/main.py`` 拆出，lifespan 只负责调度与生命周期；各任务自带异常兜底。
"""

from __future__ import annotations

import asyncio
import logging

from app.config import settings

logger = logging.getLogger(__name__)

# 垃圾桶自动清理周期（秒）：每 6 小时扫描一次超过保留期的软删除素材
_TRASH_SWEEP_INTERVAL = 6 * 3600

# 定时采集调度周期（秒）：每 30 秒检查一次到期计划
_SCHEDULE_TICK_SECONDS = 30


async def _sweep_expired_trash() -> None:
    """周期性地彻底删除超过保留期的垃圾桶素材（到期自动清理）。

    独立 asyncio 任务运行于服务进程内，无需额外 cron；进程重启时由
    lifespan 立即触发一次清理，之后按固定间隔轮询。
    当 trash_retention_days <= 0（禁用自动回收）时直接返回，不进入轮询。
    """
    if settings.trash_retention_days <= 0:
        logger.info("[垃圾桶] 自动回收已禁用（trash_retention_days=0）")
        return

    from app.database import async_session
    from app.services import inspiration_service

    while True:
        try:
            await asyncio.sleep(_TRASH_SWEEP_INTERVAL)
            async with async_session() as db:
                result = await inspiration_service.purge_trash(db, only_expired=True)
                if result.get("deleted"):
                    logger.info(f"[垃圾桶] 自动清理 {result['deleted']} 个过期素材")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"[垃圾桶] 自动清理失败: {e}")


async def _scraper_schedule_loop() -> None:
    """周期性检查定时采集计划、f2 博主独立排期与 f2 每日自动获取：到期则创建任务。

    独立 asyncio 任务运行于服务进程内；进程重启后由 lifespan 的
    僵尸任务清理逻辑兜底（未启动的计划保留 pending，等待下次到期重试）。
    f2 博主独立排期见 `services/scraper/f2_schedules.run_due_f2_schedules`
    （按博主到期判定，日期窗口相同的到期博主合并成一个任务；当前 f2 单任务串行）。
    f2 自动获取的到期判定见 `task_runners/f2_import.maybe_schedule_auto_import`
    （配置关闭 / 环境不可用 / 已有任务在跑 / 未到间隔 → 静默跳过）。
    """
    from app.database import async_session
    from app.services import scraper_service
    from app.services.scraper.f2_schedules import run_due_f2_schedules
    from app.services.scraper.xhs_author_schedules import (
        run_due_xhs_author_schedules,
    )
    from app.services.task_runner import maybe_schedule_auto_import

    while True:
        try:
            await asyncio.sleep(_SCHEDULE_TICK_SECONDS)
            async with async_session() as db:
                triggered = await scraper_service.run_due_schedules(db)
                if triggered:
                    logger.info(f"[定时采集] 本次触发 {triggered} 个计划")
                xhs_scheduled = await run_due_xhs_author_schedules(db)
                if xhs_scheduled:
                    logger.info(f"[小红书博主排期] 本次创建 {xhs_scheduled} 个任务")
                f2_scheduled = await run_due_f2_schedules(db)
                if f2_scheduled:
                    logger.info(f"[f2 独立排期] 本次创建 {f2_scheduled} 个任务")
                auto_id = await maybe_schedule_auto_import(db)
                if auto_id:
                    logger.info(f"[f2 自动获取] 本次创建任务 #{auto_id}")
                # 出图候选目录过期清理（终态批次 + 超过保留天数；幂等，无过期时几乎零开销）
                from app.services.generation_service import cleanup_expired_runs

                cleaned = await cleanup_expired_runs(db)
                if cleaned["removed"]:
                    logger.info(f"[出图清理] 删除 {cleaned['removed']} 个过期候选目录")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"[定时采集] 检查失败: {e}")


async def _backfill_task_result_summaries(batch_size: int = 50) -> int:
    """补齐历史任务的 result_summary（2026-11-03 评审 P1-2）。

    新写入由 ORM 事件自动生成；历史行（迁移前）为空时在启动阶段按 result 计算。
    分批 commit，避免一次性把几十 MB 的大 JSON 全读进内存。
    """
    from sqlalchemy import select, update

    from app.database import async_session
    from app.models.task import TaskQueue
    from app.utils.task_summary import summarize_result

    filled = 0
    while True:
        async with async_session() as db:
            rows = (
                await db.execute(
                    select(TaskQueue.id, TaskQueue.result)
                    .where(
                        TaskQueue.result_summary.is_(None),
                        TaskQueue.result.is_not(None),
                    )
                    .limit(batch_size)
                )
            ).all()
            if not rows:
                return filled
            for task_id, result in rows:
                await db.execute(
                    update(TaskQueue)
                    .where(TaskQueue.id == task_id)
                    .values(result_summary=summarize_result(result))
                )
            await db.commit()
            filled += len(rows)
            if len(rows) < batch_size:
                return filled


async def _cleanup_crop_temps_on_startup() -> None:
    """启动兜底清理裁剪临时文件（最多 5s，失败只 warning，不阻塞启动）。

    裁剪临时文件与源图同目录（``storage/images|thumbnails|videos/<YYYY-MM>/``），
    正常路径会立即替换/清理，只有崩溃/异常中断才会残留。这里遍历三个 media 根目录
    的月份子目录，清理 1 小时前的 ``*_crop_*``；扫描放线程池 + 总超时 5s。

    该函数自带异常/超时兜底，调用方无需再判断；只影响启动日志，不影响服务可用性。
    """
    from app.services.image_cropping import cleanup_stale_crop_temps_for_roots

    roots = (settings.images_dir, settings.thumbnails_dir, settings.videos_dir)
    try:
        stats = await asyncio.wait_for(
            asyncio.to_thread(
                cleanup_stale_crop_temps_for_roots,
                roots,
                older_than_seconds=3600.0,
                max_dirs=200,
                # 内部预算略小于外层 5s，给线程调度/日志留余量
                time_budget_seconds=4.5,
            ),
            timeout=5.0,
        )
    except TimeoutError:
        logger.warning("[启动清理] 裁剪临时文件清理超时（>5s），已跳过剩余目录")
        return
    except Exception as e:  # noqa: BLE001 —— 兜底清理失败不能阻断启动
        logger.warning("[启动清理] 裁剪临时文件清理失败: %s", e)
        return
    if stats.get("removed"):
        logger.info(
            "[启动清理] 已清理 %s 个裁剪临时文件（扫描 %s 个目录）",
            stats["removed"],
            stats["scanned_dirs"],
        )
    if stats.get("timed_out") or stats.get("errors"):
        logger.warning(
            "[启动清理] 裁剪临时文件清理未完成：超时=%s，错误目录=%s（已扫 %s 个）",
            stats.get("timed_out"),
            stats.get("errors"),
            stats.get("scanned_dirs"),
        )
