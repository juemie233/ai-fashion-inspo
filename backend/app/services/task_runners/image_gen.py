"""出图任务执行器（``image_gen`` 类型，由 worker 通过 TASK_HANDLERS 调度）。

一次任务 = 一个 ``GenerationRun``（同参数、多张图）。执行顺序：

1. **显存守门**：等 ComfyUI 的 ``vram_free`` 够用（决策 3，见 ``comfyui/vram.py``）；
2. 逐张：注入模板 → ``/prompt`` → 轮询 → 取图 → 落盘 → 更新进度并 commit；
3. 收尾：``run.status`` 置终态，失败时写入**人话**错误（前端直接展示）。

三个必须守住的约定：

- **每张落盘后立刻 commit**：中途崩溃/取消时已出的图仍在候选区可用（用户不会白等）；
- **候选图绝不自动入库**：入库必须由用户点「确认入库」（``generation_service.confirm_import``）；
- **失败要给可操作的原因**：ComfyUI 未启动 / 模型缺失 / 显存不足 / 超时，四类文案分开。
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.generation import GenerationRun
from app.models.inspiration import Inspiration
from app.models.task import TaskQueue
from app.services.comfyui import workflow as wf
from app.services.comfyui.client import ComfyUIClient, ComfyUIError
from app.services.comfyui.probe import MODEL_SPECS
from app.services.comfyui.vram import wait_for_vram
from app.services import pose_gallery
from app.services.seedream_client import SeedreamClient, SeedreamError
from app.services.task_runners.common import PermanentTaskError, RecoverableTaskError

logger = logging.getLogger(__name__)

"""单张图的文件名模板：序号 + seed（seed 编进文件名 = 无需 per-image 表也能复现）。"""
_CANDIDATE_NAME = "{idx:02d}_seed-{seed}.png"


def _candidate_dir(run: GenerationRun) -> Path:
    """候选图目录（``storage/generated/<run_id>``）。"""
    return settings.storage_root / run.batch_dir


def _friendly_error(exc: ComfyUIError) -> str:
    """把客户端异常翻译成用户能照做的一句话。"""
    if exc.kind == "cancelled":
        return "已取消"
    if exc.kind == "http_timeout":
        return f"ComfyUI 响应超时（连接正常，但接口没在超时时间内返回）：{exc}"
    if exc.kind == "not_running":
        return "ComfyUI 未启动：请先启动 ComfyUI（运行 run_nvidia_gpu.bat）后重试"
    if exc.kind == "oom":
        return "显存不足：请关闭浏览器标签/其它占显存的程序，或先执行 ollama stop <模型>"
    if exc.kind == "vram_timeout":
        return str(exc)
    if exc.kind == "timeout":
        return f"生成超时：{exc}（可降低分辨率或张数后重试）"
    if exc.kind == "invalid":
        return f"工作流与当前 ComfyUI/模型不匹配：{exc}"
    return f"生成失败：{exc}"


async def _load_run(db: AsyncSession, task: TaskQueue) -> GenerationRun:
    """取任务关联的批次；缺失说明数据被外部清理，任务直接判永久失败。"""
    result = task.result if isinstance(task.result, dict) else {}
    run_id = int(result.get("run_id") or 0)
    run = await db.get(GenerationRun, run_id) if run_id else None
    if run is None:
        raise PermanentTaskError("出图批次不存在（可能已被清理），请重新提交")
    return run


def _params_of(run: GenerationRun) -> dict:
    try:
        return json.loads(run.params_json or "{}")
    except json.JSONDecodeError as exc:
        logger.debug("_params_of: 忽略异常（预期降级）：%s", exc)
        return {}


def _reference_ids_of(run: GenerationRun) -> list[str]:
    """解析参考素材 ID 列表（容错：脏 JSON / 非数组按「无有效参考图」处理）。

    与 ``generation_service.confirm_import`` 对坏 ``reference_ids`` 的容错口径一致：
    历史/外部数据可能是非法 JSON、数字或对象，不能让执行器抛裸 ``JSONDecodeError``
    或 ``AttributeError``；None/空串也不算有效参考图。
    """
    try:
        raw = json.loads(run.reference_ids or "[]")
    except (TypeError, ValueError) as exc:
        logger.debug("_reference_ids_of: reference_ids 不是合法 JSON，按无参考图处理：%s", exc)
        return []
    if not isinstance(raw, list):
        return []
    ref_ids: list[str] = []
    for item in raw:
        if item is None:
            continue
        value = str(item).strip()
        if value:
            ref_ids.append(value)
    return ref_ids


async def _mark_stage(db: AsyncSession, task: TaskQueue, run: GenerationRun, stage: str, **extra) -> None:
    """把阶段写进 ``task.result``（前端据此显示「等待显存」等），并同步 run 状态。"""
    result = dict(task.result or {})
    result["stage"] = stage
    result.update(extra)
    task.result = result
    if stage == "waiting_vram":
        run.status = "waiting_vram"
    await db.commit()


async def _fail_local_run(
    db: AsyncSession, run_id: int, run: GenerationRun, message: str
) -> None:
    """把本地出图批次写成 failed（准备阶段失败也必须离开 queued/running）。

    对照云端 :func:`_fail_ark_run`：写终态 + 可读原因 + 至少 1 张失败计数，
    避免批次永久停在 queued/running、生成历史里一直显示「生成中」。
    提交失败时回滚后按主键重试一次，避免会话停在待回滚事务里让批次继续卡住。
    """
    safe_message = (message or "出图失败")[:2000]
    try:
        run.status = "failed"
        run.error = safe_message
        run.failed = max(1, int(run.failed or 0))
        await db.commit()
        return
    except Exception:  # noqa: BLE001 —— 写终态失败时回滚重试，不能让批次继续卡住
        logger.exception("写本地出图批次失败终态失败 run #%s，回滚后重试", run_id)
        await db.rollback()
    fresh = await db.get(GenerationRun, run_id)
    if fresh is None:
        return
    fresh.status = "failed"
    fresh.error = safe_message
    fresh.failed = max(1, int(fresh.failed or 0))
    await db.commit()


async def _is_cancelled(db: AsyncSession, task: TaskQueue) -> bool:
    """轮询期间复查任务状态（取消/暂停）。

    只读 ``status``：暂停在「当前这张图结束后」生效（中断半张图没有意义，
    反而会浪费已经跑掉的步数）。
    """
    await db.refresh(task)
    return task.status in ("cancelled", "paused")


def _pick_image(entry: dict) -> dict | None:
    """从 history 的 outputs 里挑出第一张生成图。"""
    for output in (entry.get("outputs") or {}).values():
        images = output.get("images") or []
        if images:
            return images[0]
    return None


async def execute_image_gen(db: AsyncSession, task: TaskQueue) -> None:
    """执行一次出图任务（worker 调用）。

    本地与云端链路统一在这里收尾失败：准备/执行阶段的任何失败（未知档位、缺 seed、
    模板缺失/档位不符、参考素材缺失、姿势库异常等）都必须把批次写成 failed + 可读
    原因，否则批次会永久停在 queued/running，生成历史里只能看到「生成中」不结束。
    取消照旧不做失败收尾；可恢复错误仍抛 ``RecoverableTaskError`` 交给 worker 重试。
    """
    run = await _load_run(db, task)
    run_id = run.id
    try:
        spec = MODEL_SPECS.get(run.model_key)
        if spec is None:
            raise PermanentTaskError(f"未知出图模型档位: {run.model_key}")

        # 云端档位（豆包 Seedream）：不加载 ComfyUI 模板、不占本机显存，走独立执行体
        if str(spec.get("provider") or "comfyui") == "ark":
            await _execute_seedream(db, task, run)
            return

        params = _params_of(run)
        seeds = list(params.get("seeds") or [])
        if not seeds:
            raise PermanentTaskError("出图参数缺少 seed 列表，请重新提交")

        try:
            template, _digest = wf.load_template(run.workflow_name)
        except FileNotFoundError as exc:
            raise PermanentTaskError(f"工作流模板缺失: {run.workflow_name}") from exc

        # 同一份模板可能服务多个档位（标准版 / 未审查版）：权重文件名由档位覆盖，
        # 覆盖失败按永久错误处理 —— 绝不能退回模板默认权重继续跑，那会静默出「另一版」的图
        try:
            template = wf.apply_file_overrides(template, spec.get("files"))
        except KeyError as exc:
            raise PermanentTaskError(f"档位 {run.model_key} 与模板 {run.workflow_name} 不符：{exc}") from exc

        out_dir = _candidate_dir(run)
        out_dir.mkdir(parents=True, exist_ok=True)

        client = ComfyUIClient(
            settings.comfyui_base_url,
            timeout=settings.comfyui_timeout,
            poll_interval=settings.image_gen_poll_interval,
        )
        try:
            await _execute_with_client(db, task, run, spec, params, seeds, template, client, out_dir)
        finally:
            await client.aclose()
    except asyncio.CancelledError:
        raise
    except (RecoverableTaskError, PermanentTaskError) as exc:
        # 云端 _execute_seedream 内部已写过终态，这里幂等重写；本地准备/执行期失败
        # 在此统一收尾，保证任何漏网的永久失败都不会让批次停在 queued/running
        await _fail_local_run(db, run_id, run, str(exc))
        raise
    except HTTPException as exc:
        # 姿势库的 HTTPException 可能从 t2i 的 get_pose 等兜底路径直接逃逸：
        # 收口到永久错误，避免 worker 走「靠文案关键词猜重试」的通道
        message = str(exc.detail)
        await _fail_local_run(db, run_id, run, message)
        raise PermanentTaskError(message) from exc
    except ComfyUIError as exc:
        # 生成/显存守门期的 ComfyUIError 已在 _execute_with_client 内收尾；
        # 这里兜住准备期（上传参考图/姿势图）逃逸出来的客户端错误
        message = _friendly_error(exc)
        await _fail_local_run(db, run_id, run, message)
        raise PermanentTaskError(message) from exc
    except Exception as exc:
        logger.exception("本地出图异常 run #%s", run_id)
        message = f"出图失败：{type(exc).__name__}: {exc}"
        await _fail_local_run(db, run_id, run, message)
        raise PermanentTaskError(message) from exc


async def _execute_with_client(
    db: AsyncSession,
    task: TaskQueue,
    run: GenerationRun,
    spec: dict,
    params: dict,
    seeds: list[int],
    template: dict,
    client: ComfyUIClient,
    out_dir: Path,
) -> None:
    """真正的执行体（拆出来只为让 :func:`execute_image_gen` 能 finally 关连接池）。"""
    run.status = "running"
    run.error = None
    await _mark_stage(db, task, run, "checking_vram")

    # ── 1) 显存守门 ──
    # 取消必须能穿透「等待显存」：默认最长等 15 分钟，期间若无人检查状态，
    # 用户点了取消却要等满 15 分钟才有反应。vram.wait_for_vram 提供 should_stop，
    # 但它是同步回调 —— 用 on_wait（异步）更新的标志位喂给它。
    stop_requested = False

    async def _on_wait(waited: int, free: float) -> None:
        nonlocal stop_requested
        stop_requested = await _is_cancelled(db, task)
        await _mark_stage(db, task, run, "waiting_vram", waited_seconds=waited, vram_free_gib=free)

    try:
        await wait_for_vram(
            client,
            spec["vram_gib"],
            wait_seconds=settings.image_gen_wait_vram_seconds,
            on_wait=_on_wait,
            should_stop=lambda: stop_requested,
        )
    except ComfyUIError as exc:
        # 「等待期间被取消」不是失败：记成 cancelled，历史里才不会显示一条 failed
        if stop_requested or "已取消" in str(exc):
            run.status = "cancelled"
            run.error = "已取消（等待显存期间）"
            await db.commit()
            return
        run.status = "failed"
        run.error = _friendly_error(exc)
        await db.commit()
        raise PermanentTaskError(run.error) from exc

    # ── 1.5) 图生图：把参考图先上传到 ComfyUI（每批只传一次）──
    reference_names: list[str] = []
    if run.kind == "i2i":
        ref_ids = _reference_ids_of(run)
        if not ref_ids:
            raise PermanentTaskError("图生图缺少参考素材，请重新提交")
        for idx, insp_id in enumerate(ref_ids, start=1):
            insp = await db.get(Inspiration, insp_id)
            if insp is None or insp.deleted_at is not None:
                raise PermanentTaskError(f"参考素材已不存在或被删除：{insp_id}")
            source = settings.storage_root / insp.file_path
            if not source.exists():
                raise PermanentTaskError(f"参考素材文件缺失：{insp.file_path}")
            data = await asyncio.to_thread(source.read_bytes)
            uploaded = await client.upload_image(
                data, f"gen_ref_{run.id}_{idx}{source.suffix.lower() or '.png'}"
            )
            reference_names.append(uploaded)
        logger.info(f"参考图已上传 {len(reference_names)} 张（run #{run.id}）")

    # ── 1.6) 换姿势 ──
    # 默认文生图：姿势名/角度已由提交层拼进 prompt（这里只兜底补一次，兼容直接造 run 的场景）；
    # 可选线稿参考（i2i）：姿势图作为**最后一张**参考图上传（提示词约定「第 1 张主体、最后一张姿势」）。
    # 姿势图不属于素材库（不是 Inspiration），按需从姿势图库下载到 storage 缓存再上传；
    # 下载失败按永久错误处理（源站不可用重试也不会好），并给用户可执行的原因。
    pose_id = str(params.get("pose_id") or "").strip()
    if pose_id and run.kind == "t2i":
        pose = await pose_gallery.get_pose(pose_id)
        name = str(pose.get("name") or "").strip()
        if name and name not in (run.prompt or ""):
            angle = str(pose.get("angle") or "").strip()
            framing = (
                "上半身构图（半身照）"
                if "上半身" in str(pose.get("system") or "")
                else ("双人合照" if "双人" in str(pose.get("system") or "") else "全身照")
            )
            angle_part = f"（{angle}）" if angle else ""
            run.prompt = f"{(run.prompt or '').strip()}，人物姿势：{name}{angle_part}，{framing}。"
            logger.info(f"文生图姿势描述已补进 prompt（run #{run.id}，pose={pose_id}）")
    if pose_id and run.kind == "i2i":
        try:
            pose_path = await pose_gallery.ensure_pose_image(pose_id)
        except HTTPException as exc:
            # 503 = 源站临时不可用/超时：显式抛**可恢复错误**交给任务重试一次。
            # 不能用裸 HTTPException 透传：worker 只有 RecoverableTaskError/PermanentTaskError
            # 两条明确通道，其它异常要靠错误文案关键词猜，姿势库超时文案一旦不含关键词
            # 就会被误判成永久失败（这类「靠字符串判重试」的隐患必须收口）。
            # 400/404/502 = id 非法、姿势不存在、拿到非 PNG，重试也不会好 → 永久失败。
            if exc.status_code == 503:
                raise RecoverableTaskError(str(exc.detail)) from exc
            raise PermanentTaskError(str(exc.detail)) from exc
        pose_data = await asyncio.to_thread(pose_path.read_bytes)
        uploaded_pose = await client.upload_image(pose_data, f"gen_pose_{run.id}.png")
        reference_names.append(uploaded_pose)
        logger.info(f"姿势参考已上传（run #{run.id}，pose={pose_id}）")

    # ── 2) 逐张生成 ──
    # 任务允许重试一次（max_retries=1）。若重试时从头重跑全部 seed，`run.done` 会继续累加、
    # 最终超过 `total`（进度 >100%），已成功的图也会被再生成一遍（纯浪费）。
    # 这里按「候选目录里已有第 N 张」判断：跳过已出的，计数器据实重建。
    done_before = 0
    for idx in range(1, len(seeds) + 1):
        if (out_dir / _CANDIDATE_NAME.format(idx=idx, seed=seeds[idx - 1])).exists():
            done_before += 1
    run.done = done_before
    run.failed = 0

    for idx, seed in enumerate(seeds, start=1):
        if idx <= done_before:
            logger.info(f"跳过已出的第 {idx} 张（run #{run.id}，重试续跑）")
            continue
        if await _is_cancelled(db, task):
            run.status = "cancelled"
            run.error = "已取消"
            await db.commit()
            return

        await _mark_stage(db, task, run, "generating", current_index=idx, current_seed=seed)
        try:
            common = dict(
                PROMPT=run.prompt,
                SEED=seed,
                WIDTH=int(params.get("width") or 1024),
                HEIGHT=int(params.get("height") or 1024),
                STEPS=int(params.get("steps") or 8),
                CFG=float(params.get("cfg") or 1.0),
                SAMPLER=str(params.get("sampler") or "res_multistep"),
                SCHEDULER=str(params.get("scheduler") or "simple"),
                SHIFT=float(params.get("shift") or 3.0),
                PREFIX=f"gen_{run.id}_{idx:02d}",
            )
            if run.kind == "i2i":
                workflow = wf.build_edit_workflow(
                    template,
                    reference_names=reference_names,
                    NEGATIVE=run.negative or "",
                    RESOLUTION=int(params.get("width") or 1024),
                    **{k: v for k, v in common.items() if k not in ("WIDTH", "HEIGHT")},
                )
            else:
                workflow = wf.inject(template, **common)
            prompt_id = await client.submit(workflow)

            async def _tick() -> bool:
                return await _is_cancelled(db, task)

            entry = await client.wait_for_prompt(
                prompt_id,
                timeout=settings.image_gen_timeout,
                on_tick=_tick,
            )
            image = _pick_image(entry)
            if image is None:
                raise ComfyUIError("ComfyUI 未返回生成结果", kind="invalid")
            data = await client.fetch_image(image.get("filename") or "", image.get("subfolder") or "")
            target = out_dir / _CANDIDATE_NAME.format(idx=idx, seed=seed)
            try:
                target.write_bytes(data)
            except OSError as exc:
                # 目录可能在生成期间被「丢弃」删掉 → 给出可操作的原因，
                # 而不是让 worker 记一条看不出所以然的未知异常
                raise ComfyUIError(f"写入候选图失败（候选目录可能已被丢弃）：{exc}", kind="http") from exc
        except ComfyUIError as exc:
            # 用户取消 ≠ 失败：记成 cancelled，生成历史里才不会出现一条假的 failed
            if exc.kind == "cancelled":
                run.status = "cancelled"
                run.error = "已取消"
                await db.commit()
                return
            run.failed += 1
            run.error = _friendly_error(exc)
            logger.warning(f"出图失败（第 {idx} 张）: {run.error} / {exc.detail}")
            # 已出的图保留，任务判失败（用户可只重试失败的这张）
            run.status = "failed"
            await db.commit()
            raise PermanentTaskError(run.error) from exc

        run.done += 1
        task.done = run.done
        task.progress = int(run.done * 100 / max(1, run.total))
        await _mark_stage(db, task, run, "generating", current_index=idx)

    run.status = "done"
    task.progress = 100
    await _mark_stage(db, task, run, "done", batch_dir=run.batch_dir)
    logger.info(f"出图完成: run #{run.id}，{run.done}/{run.total} 张")


# ── 云端 Seedream 执行体（provider=ark）────────────────────────────


def _prepare_ark_image(data: bytes, *, output_format: str, max_side: int = 2048) -> bytes:
    """把素材/姿态图压到长边 ≤ max_side，并做两项修正（2026-11-03 评审 P2-6）：

    - **EXIF 方向校正**：手机竖拍照片常带 Orientation 标记，直接 ``convert("RGB")``
      会把画面转 90°（云端出图后人物是横的）；
    - **透明背景贴白底**：RGBA/LA 的透明区域直接 ``convert("RGB")`` 会变黑
      （线稿/抠图很常见），先合成到白色画布再送云端。
    """
    import io

    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data)) as image:
        image.load()
        image = ImageOps.exif_transpose(image)
        has_alpha = image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info)
        if has_alpha:
            rgba = image.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.getchannel("A"))
            rgb = background
        else:
            rgb = image.convert("RGB")
        width, height = rgb.size
        longest = max(width, height)
        if longest > max_side:
            scale = max_side / float(longest)
            rgb = rgb.resize(
                (max(1, int(width * scale)), max(1, int(height * scale))),
                Image.Resampling.LANCZOS,
            )
        buf = io.BytesIO()
        if output_format == "png":
            rgb.save(buf, format="PNG", optimize=True)
        else:
            rgb.save(buf, format="JPEG", quality=90, optimize=True)
        return buf.getvalue()


async def _fail_ark_run(db: AsyncSession, run: GenerationRun, message: str) -> None:
    """把云端批次写成 failed（P0-2：准备阶段失败也必须离开 running/queued）。"""
    run.status = "failed"
    run.error = message[:2000]
    run.failed = max(1, int(run.failed or 0))
    await db.commit()


async def _execute_seedream(db: AsyncSession, task: TaskQueue, run: GenerationRun) -> None:
    """云端 Seedream 单张出图：多张素材图 + 姿态图 → 1 张候选图。

    失败语义（2026-11-03 评审 P0-2）：准备阶段的任何异常（素材缺失 / 姿势 503 /
    坏图 / 预处理失败 / 预算超限）都必须把 ``run`` 写成 failed 再抛出去；否则批次
    永久停在 running，用户在生成历史上只能看到「生成中」不结束。
    """
    # 局部导入：generation_service 顶层不依赖 task_runners，这里用它做预算二次检查
    from app.services import generation_service

    params = _params_of(run)
    run.status = "running"
    run.error = None
    await _mark_stage(db, task, run, "preparing_images")

    try:
        pose_id = str(params.get("pose_id") or "").strip()
        if not pose_id:
            raise PermanentTaskError("云端出图缺少 pose_id，请重新提交")
        ref_ids = _reference_ids_of(run)
        max_refs = max(1, int(params.get("max_refs") or 9))
        if not 1 <= len(ref_ids) <= max_refs:
            raise PermanentTaskError(
                f"云端出图需要 1~{max_refs} 张素材图，当前 {len(ref_ids)} 张，请重新提交"
            )

        # 1) 素材图：全部参考图按提交顺序逐张读取并预处理；最后再追加姿态图。
        # 不一次性读入/并发解码全部图片：最多 9 张、单张 20MB 时峰值会放大 9 倍。
        prepared_refs: list[bytes] = []
        for ref_id in ref_ids:
            if await _is_cancelled(db, task):
                run.status = "cancelled"
                run.error = "已取消"
                await db.commit()
                return
            insp = await db.get(Inspiration, ref_id)
            if insp is None or insp.deleted_at is not None:
                raise PermanentTaskError(f"素材不存在或被删除：{ref_id}")
            source = settings.storage_root / insp.file_path
            if not source.exists():
                raise PermanentTaskError(f"素材文件缺失：{insp.file_path}")
            material_bytes = await asyncio.to_thread(source.read_bytes)
            prepared_refs.append(
                await asyncio.to_thread(_prepare_ark_image, material_bytes, output_format="jpeg")
            )

        # 2) 姿态图（姿势图库缓存；503 视为可恢复，与本地链路一致）
        try:
            pose_path = await pose_gallery.ensure_pose_image(pose_id)
        except HTTPException as exc:
            if exc.status_code == 503:
                raise RecoverableTaskError(str(exc.detail)) from exc
            raise PermanentTaskError(str(exc.detail)) from exc
        pose_bytes = await asyncio.to_thread(pose_path.read_bytes)

        # 3) 姿态图预处理（EXIF 转正、透明贴白底、长边 ≤2048；线稿 PNG）
        prepared_pose = await asyncio.to_thread(_prepare_ark_image, pose_bytes, output_format="png")

        if await _is_cancelled(db, task):
            run.status = "cancelled"
            run.error = "已取消"
            await db.commit()
            return

        # P2-2：执行前二次预算检查（排队期间可能被其它批次用满当日额度）。
        # 用提交时落库的一次请求估算费用（输入图 + 输出图）；排除当前批次，避免
        # 把已经在当天合计里的自己重复计算。
        cost = float(
            params.get("estimated_cost_cny")
            or params.get("cost_per_image_cny")
            or 0.12
        )
        budget_message = await generation_service.ark_budget_exceeded(
            db,
            run.model_key,
            cost,
            exclude_run_id=run.id,
        )
        if budget_message:
            raise PermanentTaskError(budget_message)

        await _mark_stage(db, task, run, "calling_seedream")

        # P2-4：用批次参数里的 model_id，而不是执行时的全局配置——
        # 提交后改 SEEDREAM_MODEL 不应该改变在跑/重试批次的模型
        model_id = str(params.get("model_id") or settings.seedream_model)
        client = SeedreamClient(
            settings.ark_api_key,
            base_url=settings.ark_base_url,
            model=model_id,
            timeout=settings.seedream_timeout,
        )
        try:
            result = await client.generate(
                prompt=run.prompt,
                images=[*prepared_refs, prepared_pose],
                size=str(params.get("size") or "1536x2048"),
                output_format="png",
                watermark=bool(params.get("watermark") or False),
                max_attempts=int(settings.seedream_max_attempts or 3),
                # P1-6：请求期间每 0.5s 轮询一次任务状态，取消后尽快终止
                should_cancel=lambda: _is_cancelled(db, task),
            )
        finally:
            await client.aclose()
    except SeedreamError as exc:
        if exc.code == "cancelled":
            run.status = "cancelled"
            run.error = "已取消"
            await db.commit()
            return
        await _fail_ark_run(db, run, str(exc))
        if exc.retryable:
            raise RecoverableTaskError(str(exc)) from exc
        raise PermanentTaskError(str(exc)) from exc
    except (RecoverableTaskError, PermanentTaskError) as exc:
        await _fail_ark_run(db, run, str(exc))
        raise
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 —— 预调用阶段任何异常都要让批次离开 running
        logger.exception("云端出图准备阶段异常 run #%s", run.id)
        message = f"云端出图准备失败：{type(exc).__name__}: {exc}"
        await _fail_ark_run(db, run, message)
        raise PermanentTaskError(message) from exc

    # 4) 落盘候选图；拿到响应后若已取消则不再写文件
    if await _is_cancelled(db, task):
        run.status = "cancelled"
        run.error = "已取消"
        await db.commit()
        return
    out_dir = _candidate_dir(run)
    target = out_dir / _CANDIDATE_NAME.format(idx=1, seed=0)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(target.write_bytes, result.image)
    except Exception as exc:  # noqa: BLE001 —— 磁盘/权限错误不能让批次卡在 running
        message = f"候选图落盘失败：{type(exc).__name__}: {exc}"
        await _fail_ark_run(db, run, message)
        raise PermanentTaskError(message) from exc

    # P2-3：响应里的实际尺寸回写参数快照（1K/1.5K/2K 档位名与真实像素不一定一致）
    actual_size = str(getattr(result, "size", "") or "")
    if actual_size:
        params["size"] = actual_size
        try:
            width_s, height_s = actual_size.lower().split("x", 1)
            params["width"], params["height"] = int(width_s), int(height_s)
        except (TypeError, ValueError):
            # 响应 size 可能是 1K/2K 档位名而不是宽x高：保留字符串，宽高维持提交值
            logger.debug("云端响应 size 不是「宽x高」，宽高不回写：%r", actual_size)
    # P2-5：对账信息写回参数快照（不记录图片/base64/key，只留 request_id/耗时/usage）
    params["ark_request_id"] = getattr(result, "request_id", None)
    params["ark_elapsed_s"] = getattr(result, "elapsed_s", 0.0)
    params["ark_usage"] = getattr(result, "usage", None) or {}
    params["ark_model_id"] = model_id
    run.params_json = json.dumps(params, ensure_ascii=False)

    run.done = 1
    run.failed = 0
    task.done = 1
    task.progress = 100
    run.status = "done"
    await _mark_stage(db, task, run, "done", batch_dir=run.batch_dir)
    logger.info(
        "云端出图完成 run #%s model=%s size=%s request_id=%s elapsed=%.2fs",
        run.id,
        model_id,
        params.get("size"),
        getattr(result, "request_id", None) or "-",
        getattr(result, "elapsed_s", 0.0),
    )
