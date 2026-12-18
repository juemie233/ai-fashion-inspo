"""服饰鞋履单品提取任务执行器（``garment_extract`` 类型，GPU 独占）。

一次任务对应一个 ``GarmentExtractionJob``：
1. 等显存（``wait_for_vram``，取消可穿透）；
2. 上传来源素材图到 ComfyUI；
3. 逐个目标单品构造 prompt → ``qwen_edit`` 工作流 → 轮询 → 取图落盘到
   ``storage/garment_jobs/<job_id>/``，每件完成后写 ``candidates.json`` 并 commit；
4. 收尾：至少 1 件成功 → ``job.status='done'``；全失败 → ``failed`` 并抛
   ``PermanentTaskError``（任务不重试，避免重复占显存）。

候选图绝不自动入库：必须由用户调用确认接口（``garment_service.confirm_candidates``）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.garment import GarmentExtractionJob
from app.models.inspiration import Inspiration
from app.models.task import TaskQueue
from app.services import garment_service
from app.services.comfyui import workflow as wf
from app.services.comfyui.client import ComfyUIClient, ComfyUIError
from app.services.comfyui.vram import wait_for_vram
from app.services.garment_redraw import (
    DEFAULT_SEED_BASE,
    GARMENT_MODEL_KEY,
    GARMENT_NEGATIVE_PROMPT,
    METHOD_REDRAW,
    build_garment_prompt,
    build_garment_workflow,
    candidate_filename,
    friendly_comfy_error,
    get_garment_model_spec,
    seed_for_item,
)
from app.services.task_runners.common import PermanentTaskError, is_cancelled

logger = logging.getLogger(__name__)


async def create_garment_extract_task(
    db: AsyncSession, job: GarmentExtractionJob, total_items: int
) -> TaskQueue:
    """创建 ``garment_extract`` 任务并回写 ``job.task_id``（commit）。"""
    task = TaskQueue(
        type="garment_extract",
        status="pending",
        priority=5,
        progress=0,
        total=max(1, int(total_items)),
        done=0,
        result={"job_id": job.id},
        max_retries=0,
    )
    db.add(task)
    await db.flush()
    job.task_id = task.id
    await db.commit()
    await db.refresh(task)
    return task


def _pick_image(entry: dict[str, Any]) -> dict[str, Any] | None:
    """从 ComfyUI history 的 outputs 里挑出第一张输出图。"""
    for output in (entry.get("outputs") or {}).values():
        images = output.get("images") or []
        if images:
            return images[0]
    return None


async def _fail_job(db: AsyncSession, job_id: int, message: str) -> None:
    """把 job 写成 failed（写终态失败时回滚重试一次）。"""
    safe = (message or "单品提取失败")[:2000]
    try:
        job = await db.get(GarmentExtractionJob, job_id)
        if job is not None:
            job.status = "failed"
            job.error = safe
            await db.commit()
        return
    except Exception:  # noqa: BLE001 —— 写终态失败时回滚重试
        logger.exception("写单品提取 job #%s 失败终态失败，回滚后重试", job_id)
        await db.rollback()
    try:
        fresh = await db.get(GarmentExtractionJob, job_id)
        if fresh is not None:
            fresh.status = "failed"
            fresh.error = safe
            await db.commit()
    except Exception:  # noqa: BLE001 —— 收尾尽力而为
        logger.exception("重试写单品提取 job #%s 失败终态仍失败", job_id)


async def _run_extraction(db: AsyncSession, task: TaskQueue, job: GarmentExtractionJob) -> None:
    """执行提取主流程；失败由调用方统一写 job 终态。"""
    spec = get_garment_model_spec()
    params: dict[str, Any]
    try:
        params = json.loads(job.params_json or "{}")
    except ValueError:
        params = {}
    items = params.get("items") or []
    if not isinstance(items, list) or not items:
        raise PermanentTaskError("提取任务缺少目标单品清单，请重新发起")
    seed_base = int(params.get("seed_base") or DEFAULT_SEED_BASE)
    negative = str(params.get("negative") or GARMENT_NEGATIVE_PROMPT)

    source: Inspiration | None = None
    if job.inspiration_id:
        source = await db.get(Inspiration, job.inspiration_id)
    if source is None or source.deleted_at is not None:
        raise PermanentTaskError("来源素材不存在或已删除，无法提取")
    if source.media_type != "image":
        raise PermanentTaskError("当前仅支持从图片素材提取服饰单品")
    source_path = settings.storage_root / source.file_path
    if not source_path.exists():
        raise PermanentTaskError(f"来源素材文件缺失：{source.file_path}")

    try:
        template, digest = wf.load_template(str(spec["workflow"]))
    except FileNotFoundError as exc:
        raise PermanentTaskError(f"工作流模板缺失：{spec['workflow']}") from exc

    folder = garment_service.job_dir(job.id)
    await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
    entries: list[dict[str, Any]] = []
    await asyncio.to_thread(garment_service.write_candidates_sync, job.id, entries)

    job.status = "running"
    job.error = None
    job.method = METHOD_REDRAW
    job.model_key = GARMENT_MODEL_KEY
    job.workflow_hash = digest
    await db.commit()

    client = ComfyUIClient(
        settings.comfyui_base_url,
        timeout=settings.comfyui_timeout,
        poll_interval=settings.image_gen_poll_interval,
    )
    try:
        # ── 1) 显存守门（取消可穿透）──
        cancel_flag = {"stop": False}

        async def _on_wait(_waited: int, _free: float) -> None:
            cancel_flag["stop"] = await is_cancelled(db, task)

        try:
            await wait_for_vram(
                client,
                float(spec.get("vram_gib") or 14.5),
                wait_seconds=settings.image_gen_wait_vram_seconds,
                on_wait=_on_wait,
                should_stop=lambda: cancel_flag["stop"],
            )
        except ComfyUIError as exc:
            if cancel_flag["stop"] or exc.kind == "cancelled":
                job.status = "cancelled"
                job.error = "已取消（等待显存期间）"
                await db.commit()
                return
            raise PermanentTaskError(friendly_comfy_error(exc)) from exc

        if await is_cancelled(db, task):
            job.status = "cancelled"
            job.error = "已取消"
            await db.commit()
            return

        # ── 2) 上传参考图（整张来源素材）──
        try:
            reference_name = await client.upload_image(
                await asyncio.to_thread(source_path.read_bytes),
                f"garment_src_{job.id}{source_path.suffix.lower() or '.png'}",
            )
        except ComfyUIError as exc:
            raise PermanentTaskError(friendly_comfy_error(exc)) from exc

        # ── 3) 逐件生成候选 ──
        success_count = 0
        first_error: str | None = None
        for idx, raw_item in enumerate(items, start=1):
            if await is_cancelled(db, task):
                job.status = "cancelled"
                job.error = "已取消"
                await db.commit()
                return
            data = raw_item if isinstance(raw_item, dict) else {}
            name = str(data.get("name") or "单品").strip()
            category = str(data.get("category") or "other")
            color = str(data.get("color") or "")
            features = [str(f) for f in (data.get("features") or [])]
            seed = seed_for_item(seed_base, idx)
            filename = candidate_filename(idx, seed)
            prompt = build_garment_prompt(name, color, features)
            entry: dict[str, Any] = {
                "filename": filename,
                "idx": idx,
                "name": name,
                "category": category,
                "color": color,
                "features": features,
                "prompt": prompt,
                "seed": seed,
                "status": "error",
                "error": None,
                "confirmed": False,
                "garment_id": None,
            }
            try:
                workflow = build_garment_workflow(
                    template,
                    reference_name=reference_name,
                    prompt=prompt,
                    seed=seed,
                    prefix=f"garment_{job.id}_{idx:02d}",
                    negative=negative,
                )
                prompt_id = await client.submit(workflow)

                async def _tick() -> bool:
                    return await is_cancelled(db, task)

                history_entry = await client.wait_for_prompt(
                    prompt_id,
                    timeout=settings.image_gen_timeout,
                    on_tick=_tick,
                )
                image_info = _pick_image(history_entry)
                if image_info is None:
                    raise ComfyUIError("ComfyUI 未返回生成结果", kind="invalid")
                image_bytes = await client.fetch_image(
                    str(image_info.get("filename") or ""),
                    str(image_info.get("subfolder") or ""),
                )
                target = folder / filename
                await asyncio.to_thread(target.write_bytes, image_bytes)
                entry["status"] = "ok"
                success_count += 1
            except ComfyUIError as exc:
                if exc.kind == "cancelled":
                    job.status = "cancelled"
                    job.error = "已取消"
                    await db.commit()
                    return
                message = friendly_comfy_error(exc)
                entry["error"] = message
                first_error = first_error or message
                logger.warning("单品生成失败 job #%s 第 %s 件：%s", job.id, idx, exc.detail)
            except Exception as exc:  # noqa: BLE001 —— 单件异常记录后继续收尾
                message = f"生成失败：{exc}"
                entry["error"] = message
                first_error = first_error or message
                logger.exception("单品生成异常 job #%s 第 %s 件", job.id, idx)

            entries.append(entry)
            job.done_items = len(entries)
            task.done = min(len(entries), int(task.total or len(entries)))
            task.progress = int(job.done_items * 100 / max(1, int(job.total_items or len(items))))
            await asyncio.to_thread(garment_service.write_candidates_sync, job.id, entries)
            await db.commit()
            if entry["status"] != "ok":
                # 服务级失败（ComfyUI 未启动 / OOM / 工作流不匹配 / 超时）：继续下一件意义不大
                break

        # ── 4) 收尾 ──
        if success_count == 0:
            message = first_error or "未生成任何单品候选"
            job.status = "failed"
            job.error = message
            await db.commit()
            raise PermanentTaskError(message)
        job.status = "done"
        job.done_items = success_count
        failed_count = len(entries) - success_count
        job.error = f"部分单品生成失败（{failed_count} 个）：{first_error}" if failed_count else None
        task.done = len(entries)
        await db.commit()
        logger.info("单品提取完成 job #%s：成功 %s / 计划 %s", job.id, success_count, len(items))
    finally:
        await client.aclose()


async def execute_garment_extract(db: AsyncSession, task: TaskQueue) -> None:
    """执行一次服饰单品提取任务（worker 通过 TASK_HANDLERS 调度）。"""
    result = task.result if isinstance(task.result, dict) else {}
    job_id = int(result.get("job_id") or 0)
    job = await db.get(GarmentExtractionJob, job_id) if job_id else None
    if job is None:
        raise PermanentTaskError("单品提取任务不存在（可能已被丢弃或清理）")
    try:
        await _run_extraction(db, task, job)
    except PermanentTaskError as exc:
        await _fail_job(db, job.id, str(exc) or "单品提取失败")
        raise
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 —— 未知异常统一写 job 终态并转永久失败
        logger.exception("单品提取任务异常 job #%s", job.id)
        message = f"单品提取失败：{exc}"
        await _fail_job(db, job.id, message)
        raise PermanentTaskError(message) from exc
