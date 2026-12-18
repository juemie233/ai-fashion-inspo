"""人脸库扫描任务：批量检测素材人脸（层 1 重活）与全库候选匹配（层 2 轻活）。

- ``face_scan``：批量检测素材人脸（增量/半增量/全量） → embed-batch 批量检测
  → 人脸明细写入 detections 表（每张人脸一条，含 embedding/bbox）。
  扫描范围覆盖图片与视频素材：图片检测原图，视频提取关键帧后均匀采样最多 N 帧
  （``settings.face_scan_video_max_frames``，首尾优先，避免只看到开头），检出人脸归属该视频素材。
  三种范围：
  - incremental：只扫无任何检测记录的素材（断点续跑：取消/失败后重跑自动
    跳过已扫部分）；
  - semi（半增量）：跳过已有已确认（锁定）或人工「不匹配」（match_excluded）
    记录的素材，其余素材（仅 pending 记录或无记录）重新检测；
  - all：全量，跳过含锁定记录的素材，其余清空重扫。
  已确认（match_status=confirmed）与人工「不匹配」（match_excluded=True）记录
  受保护：任何模式都不会删除或覆盖，且不再参与全库匹配。
  无脸素材写入一条空 embedding 的占位记录，保证「有记录即已扫」成立。
  任务执行期间每批检查 task.status，被取消（cancelled）则停止（已写不回滚）。
  扫描完成后按载荷 auto_match 自动创建 face_match 任务。
- ``face_match``：全库候选匹配（矩阵乘），产出 pending 候选待人工审核，
  不写人物关联表（确认由扫描审核接口完成）。

批处理约定：
- 每批 ≤64 个素材 且 ≤150MB（视频按所选帧计字节，超限自动封批），
  embed-batch 每 32 张一个请求、并发 4 路，均衡 GPU 吞吐与内存峰值；
- 素材文件缺失/损坏/无可用关键帧计入 failed_files 跳过，不阻塞整批；
- face-service 不可用抛 RecoverableTaskError 交由 worker 重试（增量语义下
  重跑成本 = 未扫部分）。
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import numpy as np
from sqlalchemy import Select, delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.face import InspirationFaceDetection
from app.models.inspiration import Inspiration, NOT_DELETED
from app.models.task import TaskQueue
from app.services import video_service
from app.services.face_client import (
    FaceServiceHttpError,
    FaceServiceUnavailableError,
    face_client,
)
from app.services.face_match import match_all_faces
from app.services.task_runners.common import (
    is_cancelled,
    PermanentTaskError,
    RecoverableTaskError,
    _chunked,
    utcnow,
)

logger = logging.getLogger(__name__)

# 每批素材数上限与字节上限（原图上传体积控制，超限自动封批）
SCAN_BATCH_SIZE = 64
SCAN_BATCH_BYTES = 150 * 1024 * 1024
# embed-batch 单请求张数与并发路数。
#
# 两者必须配套：一波扫描批 64 个素材，切出的请求数 = ceil(64 / EMBED_REQUEST_SIZE)，
# 而**只有并发的请求数超过子服务推理线程池（默认 8 线程）才能喂满它**。
# 32×4 的旧组合一波只有 2 个请求在飞 → 线程池只忙 2 个线程（实测瓶颈就在这里：
# 串行 16.8 张/秒，8 线程可达 60 张/秒）。8×8 让一波正好切出 8 个请求，
# 同时把在途图片数（内存）从 128 张降到 64 张。
EMBED_REQUEST_SIZE = 8
EMBED_CONCURRENCY = 8
# 连续失败批数阈值：超过视为系统性故障直接终止（交 worker 重试）
MAX_CONSECUTIVE_FAILED_BATCHES = 10


async def create_face_scan_task(
    db: AsyncSession, scope: str = "semi", auto_match: bool = False
) -> TaskQueue:
    """创建人脸库扫描任务（total = 待扫图片/视频素材数）。

    scope: ``incremental``（仅无记录素材）/ ``semi``（半增量，跳过含锁定
    记录的素材）/ ``all``（全量，跳过含锁定记录的素材）。
    """
    if scope not in ("incremental", "semi", "all"):
        raise ValueError(f"未知扫描范围: {scope}")
    total = await _count_scan_images(db, scope)
    task = TaskQueue(
        type="face_scan",
        status="pending",
        progress=0,
        total=total,
        done=0,
        result={"scope": scope, "auto_match": auto_match},
        max_retries=2,
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    logger.info(f"已创建人脸扫描任务: #{task.id}，范围 {scope}，待扫 {total} 个素材")
    return task


async def create_face_match_task(
    db: AsyncSession,
    scope: str = "all",
    person_ids: list[int] | None = None,
    threshold: float | None = None,
) -> TaskQueue:
    """创建全库候选匹配任务（层 2 轻活，秒级~分钟级）。"""
    task = TaskQueue(
        type="face_match",
        status="pending",
        progress=0,
        total=0,
        done=0,
        result={
            "scope": scope,
            "person_ids": person_ids,
            "threshold": threshold,
        },
        max_retries=2,
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    logger.info(f"已创建人脸匹配任务: #{task.id}（scope={scope}）")
    return task


async def _count_scan_images(db: AsyncSession, scope: str) -> int:
    """统计待扫素材数（图片 + 视频）。

    - incremental：无任何检测记录的素材；
    - semi：无已确认（锁定）记录的素材（仅 pending 或无记录）；
    - all：全部素材（含锁定素材，重写时保护锁定记录）。
    """
    stmt = select(func.count()).select_from(Inspiration).where(
        Inspiration.media_type.in_(("image", "video")), NOT_DELETED
    )
    stmt = _apply_scope_filter(stmt, scope)
    return (await db.execute(stmt)).scalar() or 0


async def _collect_scan_ids(db: AsyncSession, scope: str) -> list[str]:
    """收集待扫素材 ID（一次查询全部；几万 UUID 内存可控）。"""
    stmt = select(Inspiration.id).where(
        Inspiration.media_type.in_(("image", "video")), NOT_DELETED
    )
    stmt = _apply_scope_filter(stmt, scope)
    stmt = stmt.order_by(Inspiration.created_at, Inspiration.id)  # id 兜底保证同秒内顺序稳定
    return list((await db.execute(stmt)).scalars().all())


def _apply_scope_filter(stmt: Select, scope: str) -> Select:
    """按扫描范围追加素材过滤条件。

    - incremental：素材无任何人脸检测记录；
    - semi：素材无已确认（锁定）记录——已有确认归属的素材整张跳过，
      仅 pending 记录或无记录的素材参与扫描；
    - all：不过滤（全部素材，锁定记录在写入阶段保护）。
    """
    if scope == "incremental":
        return stmt.where(
            ~exists().where(InspirationFaceDetection.inspiration_id == Inspiration.id)
        )
    if scope == "semi":
        # 半增量：跳过已有 confirmed（人工确认）或 match_excluded（人工「不匹配」）
        # 记录的素材——两者都是人工判定过的人脸，重扫无意义且会重建被拒图。
        return stmt.where(
            ~exists().where(
                InspirationFaceDetection.inspiration_id == Inspiration.id,
                or_(
                    InspirationFaceDetection.match_status == "confirmed",
                    InspirationFaceDetection.match_excluded.is_(True),
                ),
            )
        )
    return stmt


async def execute_face_scan(db: AsyncSession, task: TaskQueue) -> None:
    """执行人脸库扫描任务：分批检测素材并写 detections（增量/全量）。"""
    payload = task.result or {}
    scope = payload.get("scope", "semi")
    auto_match = bool(payload.get("auto_match", False))
    ids = await _collect_scan_ids(db, scope)
    total = len(ids)
    task.total = total
    if total == 0:
        task.progress = 100
        task.done = 0
        task.result = {
            **payload,
            "scanned": 0,
            "faces": 0,
            "failed_files": 0,
            "match_task_id": None,
            "message": "无可扫描素材（增量/半增量场景下可能已全部扫描或已确认）",
        }
        await db.commit()
        return

    # 全量重扫不再整体清空检测表：锁定（已确认）记录必须保留，
    # 其余记录在 _write_detections 中按素材先清后写。

    # 一次查出全部素材的 file_path 与 media_type（IN 分片 500）
    info_map: dict[str, tuple[str, str]] = {}
    for chunk in _chunked(ids, 500):
        rows = await db.execute(
            select(Inspiration.id, Inspiration.file_path, Inspiration.media_type).where(
                Inspiration.id.in_(chunk)
            )
        )
        info_map.update({r[0]: (r[1], r[2] or "image") for r in rows.all()})

    scanned = 0
    faces_total = 0
    failed_files = 0
    cancelled = False
    consecutive_failures = 0
    start = 0
    # 注意：循环条件必须用实时 len(ids) 而非初始 total——缺失文件的素材会从
    # ids 中 pop 掉，列表长度随之缩小；若用固定 total 判断，末尾文件缺失时
    # 会越界访问 ids[start + len(batch_ids)]，抛 IndexError（list index out of range）
    # 整个扫描任务失败，且已扫过的素材无法续跑。
    while start < len(ids):
        if await is_cancelled(db, task):
            cancelled = True
            break

        # 组装一批（≤64 个素材 且 ≤150MB；视频按所选帧计字节。
        # 缺失文件/无可用关键帧的素材跳过并剔除出 id 列表，避免死循环）
        batch_ids: list[str] = []  # 每素材一条（视频素材对应多帧图片）
        batch_images: list[list[bytes]] = []  # 与 batch_ids 对齐的帧图片列表
        batch_size = 0
        while (
            start + len(batch_ids) < len(ids)
            and len(batch_ids) < SCAN_BATCH_SIZE
            and batch_size < SCAN_BATCH_BYTES
        ):
            insp_id = ids[start + len(batch_ids)]
            info = info_map.get(insp_id)
            if not info or not info[0]:
                failed_files += 1
                scanned += 1
                ids.pop(start + len(batch_ids))
                continue
            fpath, media_type = info
            try:
                if media_type == "video":
                    # 视频：懒提取/复用关键帧，均匀采样最多 N 帧参与检测（首尾优先），
                    # 避免只检测开头镜头漏掉后段人脸；检出人脸归属该视频素材
                    frames = await video_service.extract_keyframes_for_video(
                        insp_id, fpath
                    )
                    sampled = video_service.sample_frames(
                        frames, max(1, int(settings.face_scan_video_max_frames or 1))
                    )
                    images = [
                        await asyncio.to_thread(frame.read_bytes)
                        for frame in sampled
                    ]
                    if not images:
                        raise OSError("无可用人脸检测关键帧")
                else:
                    full_path = Path(settings.storage_root) / fpath
                    images = [await asyncio.to_thread(full_path.read_bytes)]
            except OSError:
                failed_files += 1
                scanned += 1
                ids.pop(start + len(batch_ids))
                continue
            batch_ids.append(insp_id)
            batch_images.append(images)
            batch_size += sum(len(data) for data in images)

        if not batch_ids:
            # 剩余全部文件缺失：避免死循环
            break

        try:
            faces_list = await _embed_and_merge(batch_images)
            await _write_detections(db, batch_ids, faces_list)
        except FaceServiceHttpError as e:
            # 子服务返回非 2xx：多为配置/协议错误，重试不会好转；按永久失败终止，
            # 避免 worker 连续重跑 3 次仍失败并浪费整库扫描时间。
            raise PermanentTaskError(
                f"人脸识别子服务返回错误 {e.status_code}，扫描终止: {e}"
            ) from e
        except FaceServiceUnavailableError as e:
            consecutive_failures += 1
            if consecutive_failures >= MAX_CONSECUTIVE_FAILED_BATCHES:
                raise RecoverableTaskError(
                    f"人脸识别子服务连续 {consecutive_failures} 批不可用，任务终止: {e}"
                ) from e
            # 不推进 start：下一轮重试同一批；连续失败达到阈值后交 worker 重试。
            task.error = f"人脸识别子服务不可用，第 {consecutive_failures} 次重试本批: {e}"
            task.updated_at = utcnow()
            await db.commit()
            await asyncio.sleep(1)
            continue
        consecutive_failures = 0
        scanned += len(batch_ids)
        faces_total += sum(len(faces) for faces in faces_list)
        task.done = scanned
        task.progress = round(scanned / total * 100)
        task.updated_at = utcnow()
        await db.commit()
        logger.info(f"人脸扫描进度: #{task.id} {task.progress}% ({scanned}/{total})")
        start += len(batch_ids)

    # 自动创建全库匹配任务（扫完才执行；worker 串行保证顺序）
    match_task_id: int | None = None
    if not cancelled and auto_match:
        match_task = await create_face_match_task(db, scope="all")
        match_task_id = match_task.id

    task.result = {
        **payload,
        "scanned": scanned,
        "faces": faces_total,
        "failed_files": failed_files,
        "match_task_id": match_task_id,
        "cancelled": cancelled,
    }
    if not cancelled:
        task.error = None
    if cancelled:
        task.status = "cancelled"  # worker 见 status != running 不会覆盖为 success
    task.updated_at = utcnow()
    await db.commit()
    logger.info(
        f"人脸扫描任务结束: #{task.id} scanned={scanned} faces={faces_total} "
        f"failed={failed_files} cancelled={cancelled}"
    )


async def _embed_and_merge(batch_images: list[list[bytes]]) -> list[list[dict]]:
    """批量提取特征并把多帧结果合并回素材维度。

    视频素材贡献多帧（batch_images 每项为该素材的帧图片列表），先拍平成
    单张图片序列走 embed-batch，再按帧数切分回各素材：各帧检出的人脸
    按帧顺序拼接为该素材的人脸列表（face_index 由 _write_detections 连续编号）。
    """
    flat: list[bytes] = [img for images in batch_images for img in images]
    flat_faces = await _embed_batch_concurrent(flat)
    merged: list[list[dict]] = []
    offset = 0
    for images in batch_images:
        count = len(images)
        combined: list[dict] = []
        for faces in flat_faces[offset : offset + count]:
            combined.extend(faces)
        merged.append(combined)
        offset += count
    return merged


async def _embed_batch_concurrent(batch_bytes: list[bytes]) -> list[list[dict]]:
    """批量提取特征（每 32 张一个请求、4 路并发），返回每张图的 faces 列表。

    单张解码失败按空列表处理（不落人脸记录，但素材仍算「已扫」）；
    服务不可用向上抛（可恢复重试）。
    """
    results: list[list[dict] | None] = [None] * len(batch_bytes)
    sem = asyncio.Semaphore(EMBED_CONCURRENCY)

    async def _one(start: int, chunk: list[bytes]) -> None:
        async with sem:
            result = await face_client.embed_batch(chunk)
        for item in result.get("items", []):
            idx = item.get("index")
            if idx is None or not 0 <= idx < len(chunk):
                continue
            if "error" in item:
                results[start + idx] = []
                continue
            results[start + idx] = item.get("faces", [])

    chunks = [
        (start, batch_bytes[start : start + EMBED_REQUEST_SIZE])
        for start in range(0, len(batch_bytes), EMBED_REQUEST_SIZE)
    ]
    await asyncio.gather(*(_one(start, chunk) for start, chunk in chunks))
    return [r if r is not None else [] for r in results]


async def _write_detections(
    db: AsyncSession, inspiration_ids: list[str], faces_list: list[list[dict]]
) -> None:
    """先清后写本批素材的检测记录（幂等），保护锁定（已确认）与人工「不匹配」记录。

    - 有锁定记录的素材：仅清除非锁定记录，确认记录原样保留；新检出人脸
      的 face_index 从锁定记录数起编（锁定记录重排为 0~N-1，保持序号连续）；
      重扫后未再检出人脸也不写占位记录（锁定记录本身即「已扫」标记）。
    - 人工「不匹配」（match_excluded=True）记录同样保护：不清除、重排序号
      并保留标记——用户「不匹配」决定在重扫/重匹配后依然生效，被拒人脸
      不会重新出现。
    - 无锁定记录的素材：整体清除后重写；无脸素材写一条空 embedding 的
      占位记录，保证「有记录即已扫」的增量语义（占位记录不参与矩阵匹配——
      match_all_faces 查询时过滤空 embedding）。
    """
    locked_rows = await db.execute(
        select(InspirationFaceDetection).where(
            InspirationFaceDetection.inspiration_id.in_(inspiration_ids),
            or_(
                InspirationFaceDetection.match_status == "confirmed",
                InspirationFaceDetection.match_status == "manual",
            ),
        )
    )
    locked_by_insp: dict[str, list[InspirationFaceDetection]] = {}
    for d in locked_rows.scalars().all():
        locked_by_insp.setdefault(d.inspiration_id, []).append(d)

    # 人工「不匹配」记录：与锁定记录同级保护（不清除、保留标记）
    excluded_rows = await db.execute(
        select(InspirationFaceDetection).where(
            InspirationFaceDetection.inspiration_id.in_(inspiration_ids),
            InspirationFaceDetection.match_excluded.is_(True),
        )
    )
    excluded_by_insp: dict[str, list[InspirationFaceDetection]] = {}
    for d in excluded_rows.scalars().all():
        excluded_by_insp.setdefault(d.inspiration_id, []).append(d)

    # 清除非锁定且非「不匹配」记录（match_status != confirmed 在 SQLite 下
    # 对 NULL 不为真，需显式补 NULL 分支，否则传统记录清不掉）
    await db.execute(
        delete(InspirationFaceDetection).where(
            InspirationFaceDetection.inspiration_id.in_(inspiration_ids),
            InspirationFaceDetection.match_excluded.is_(False),
            or_(
                InspirationFaceDetection.match_status.is_(None),
                InspirationFaceDetection.match_status.notin_(("confirmed", "manual")),
            ),
        )
    )
    for insp_id, faces in zip(inspiration_ids, faces_list, strict=False):
        locked = locked_by_insp.get(insp_id, [])
        excluded = excluded_by_insp.get(insp_id, [])
        # 锁定 + 不匹配记录一起重排序号（保持原相对顺序，锁在前、不匹配在后），
        # 新脸从其后起编
        kept = sorted(
            locked + excluded, key=lambda d: (d.match_status != "confirmed", d.face_index)
        )
        for new_idx, det in enumerate(kept):
            det.face_index = new_idx
        if not faces:
            if not locked and not excluded:
                db.add(
                    InspirationFaceDetection(
                        inspiration_id=insp_id,
                        face_index=0,
                        embedding=b"",
                        match_status=None,
                    )
                )
            continue
        offset = len(kept)
        # 已保留（锁定/不匹配）记录的 embedding：重扫跳过同脸，避免同一素材
        # 反复扫描+确认后累积多条相同人脸记录（同源检测 embedding 字节级一致）
        kept_embeddings = {d.embedding for d in kept if d.embedding}
        inserted = 0
        for _idx, face in enumerate(faces):
            emb_bytes = np.asarray(face["embedding"], dtype=np.float32).tobytes()
            if emb_bytes in kept_embeddings:
                continue
            db.add(
                InspirationFaceDetection(
                    inspiration_id=insp_id,
                    face_index=offset + inserted,
                    embedding=emb_bytes,
                    bbox=(
                        json.dumps(face["bbox"])
                        if isinstance(face.get("bbox"), list)
                        else None
                    ),
                    det_score=(
                        round(float(face["det_score"]), 4)
                        if face.get("det_score") is not None
                        else None
                    ),
                    match_status=None,
                )
            )
            inserted += 1


async def execute_face_match(db: AsyncSession, task: TaskQueue) -> None:
    """执行全库候选匹配任务：矩阵乘比对 → 写 pending 候选。"""
    payload = task.result or {}
    stats = await match_all_faces(
        db,
        scope=payload.get("scope", "all"),
        person_ids=payload.get("person_ids"),
        threshold=payload.get("threshold"),
        should_cancel=lambda: is_cancelled(db, task),
    )
    task.progress = 100
    task.done = stats["total_faces"]
    task.total = stats["total_faces"]
    task.result = {**payload, **stats}
    task.error = None
    task.updated_at = utcnow()
    await db.commit()
    logger.info(
        f"人脸匹配任务完成: #{task.id} total={stats['total_faces']} "
        f"matched={stats['matched']} unmatched={stats['unmatched']}"
    )
