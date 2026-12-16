"""穿搭博主人脸特征库服务：人脸注册（平均池化）、素材人脸检测匹配、手动关联。

对接独立人脸识别子服务（face-service，face_client），数据落本地两张表：
- blogger_face_embeddings：一位博主一条平均池化特征（512 维 float32）
- inspiration_face_detections：素材图内每张人脸一条检测与匹配结果

注：人脸识别服务于穿搭博主（素材人脸自动匹配博主特征库）；职业模特无需人脸能力。
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
from datetime import datetime, UTC

import numpy as np
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.models.face import BloggerFaceEmbedding, InspirationFaceDetection
from app.models.person import Blogger, InspirationBlogger, Model
from app.services.audit_service import record_audit_log
from app.services.face_client import (
    FaceServiceHttpError,
    FaceServiceUnavailableError,
    face_client,
)
from app.services.face_match import load_person_library, matrix_match_faces
from app.utils.time import utcnow_iso, format_utc

logger = logging.getLogger(__name__)


def _safe_to_replace():
    """可被重新检测/绑定覆盖的检测记录条件。

    confirmed（扫描审核锁定）、manual（详情页人工指定）、match_excluded（人工驳回）
    都是人工决定，重检测/重绑定/全库匹配都不能删除或覆盖。
    """
    return and_(
        InspirationFaceDetection.match_excluded.is_(False),
        or_(
            InspirationFaceDetection.match_status.is_(None),
            InspirationFaceDetection.match_status.notin_(("confirmed", "manual")),
        ),
    )

# 注册照片张数限制（需求：1~5 张）
MAX_REGISTER_PHOTOS = 5
# 注册人脸质量阈值：face-service 已过滤置信度 < 0.5 的人脸，
# 0.5~0.65 区间视为「置信度偏低」；人脸 bbox 宽度占图宽低于 5% 视为「人脸过小」
# （用宽度占比而非面积占比：高清大图中正常半身照/全身照的面积占比普遍 < 3%，会误判）
LOW_CONFIDENCE_THRESHOLD = 0.65
MIN_FACE_WIDTH_RATIO = 0.05


def _image_size(data: bytes) -> tuple[int, int] | None:
    """从图片字节读取宽高（仅解析文件头，不完整解码）。"""
    try:
        with Image.open(io.BytesIO(data)) as img:
            return img.size  # (w, h)
    except Exception as exc:  # noqa: BLE001 图片损坏/格式不支持时无法计算占比
        logger.debug("_image_size: 忽略异常（预期降级）：%s", exc)
        return None


def _face_width_ratio(bbox: list, img_size: tuple[int, int] | None) -> float | None:
    """人脸 bbox 宽度占图片宽度的比例（bbox 为原图坐标）。

    用宽度占比而非面积占比：高清大图中正常半身照/全身照的面积占比
    普遍低于 3%，按面积判定会误伤；宽度占比更稳定。
    """
    if len(bbox) != 4 or img_size is None:
        return None
    width = float(img_size[0])
    if width <= 0:
        # 尺寸读不出来时按「无法判定」处理：宁可放过（不跳过低置信度以外的照片），
        # 也不能在这里除零把整次注册打成 500
        return None
    bw = float(bbox[2] - bbox[0])
    return round(bw / width, 4)


# ── 博主人脸注册 ──


async def register_blogger_face(
    db: AsyncSession,
    blogger_id: int,
    image_bytes_list: list[bytes],
    inspiration_ids: list[str] | None = None,
    *,
    commit: bool = True,
) -> dict:
    """注册/重新注册博主人脸：上传照片与已关联素材两种来源。

    逐张图片提取特征（取每张图置信度最高的人脸），平均池化为一条特征
    upsert 入库；同 blogger_id 唯一，重新注册即覆盖。

    来源说明:
        - ``image_bytes_list``: 上传的正脸照片（可选）
        - ``inspiration_ids``: 该博主已关联素材的 ID 列表（可选，从素材文件
          读取图片参与特征提取）；两种来源可同时提供，合计不超过
          MAX_REGISTER_PHOTOS 张

    素材文件不存在/读取失败时跳过该素材并记入 ``warnings``；所有来源均
    未检出清晰人脸时抛 400（与纯上传路径语义一致）。
    """
    inspiration_ids = [i for i in (inspiration_ids or []) if i]
    total_sources = len(image_bytes_list) + len(inspiration_ids)
    if total_sources == 0:
        raise HTTPException(
            status_code=400, detail="请至少提供一种来源：上传照片或选择已关联素材"
        )
    if total_sources > MAX_REGISTER_PHOTOS:
        raise HTTPException(
            status_code=422,
            detail=f"照片与素材合计最多 {MAX_REGISTER_PHOTOS} 张",
        )

    blogger = await db.get(Blogger, blogger_id)
    if not blogger:
        raise HTTPException(status_code=404, detail="博主未找到")

    # ── 从已关联素材读取图片（磁盘 I/O 放线程池；缺失/失败跳过并记警告）──
    warnings: list[str] = []
    upload_count = len(image_bytes_list)
    if inspiration_ids:
        from app.models.inspiration import Inspiration, NOT_DELETED
        from app.models.person import InspirationBlogger
        from app.services.face_image import load_inspiration_image

        rows = await db.execute(
            select(Inspiration)
            .join(
                InspirationBlogger,
                InspirationBlogger.inspiration_id == Inspiration.id,
            )
            .where(
                InspirationBlogger.blogger_id == blogger_id,
                Inspiration.id.in_(inspiration_ids),
                NOT_DELETED,
            )
        )
        insp_map = {row.id: row for row in rows.scalars().all()}
        for iid in inspiration_ids:
            row = insp_map.get(iid)
            if row is None:
                warnings.append(f"素材 {iid} 不存在或不属于该博主，已跳过")
                continue
            # 视频素材取首帧缩略图、其它格式统一转 JPEG：子服务只吃它能解码的图片，
            # 直接送 mp4/webp 会 400「无法解析图片」并让整次注册失败
            data, warning = await load_inspiration_image(row)
            if data is None:
                warnings.append(
                    f"素材 {iid} {warning}" if warning else f"素材 {iid} 无法读取，已跳过"
                )
                continue
            image_bytes_list.append(data)

    if not image_bytes_list:
        raise HTTPException(
            status_code=400,
            detail=(
                "所选素材均无法读取，请更换素材或上传照片"
                + (f"（{'；'.join(warnings)}）" if warnings else "")
            ),
        )

    embeddings: list[np.ndarray] = []
    # 每张照片的结果明细（供前端逐张提示跳过原因；含来源：upload/inspiration）
    photo_results: list[dict] = []
    for idx, data in enumerate(image_bytes_list, start=1):
        source = "upload" if idx <= upload_count else "inspiration"
        try:
            result = await face_client.embed(data)
        except FaceServiceHttpError as e:
            if e.status_code in (400, 404):
                # 子服务的**这张图**级业务结果，跳过它继续处理其余照片：
                #   404 = 未检测到人脸；400 = 子服务解不了这张图（归一化后理论上不会
                #   再出现，但用户上传 HEIC 等格式仍可能命中）
                # 关键：不要把单张的 400 当成整次注册失败——那正是「无法解析图片」报错的
                # 原始诱因（视频素材被直接送检）
                photo_results.append(
                    {
                        "index": idx,
                        "source": source,
                        "status": "skipped",
                        "reason": "no_face" if e.status_code == 404 else "decode_failed",
                        "message": (
                            "未检测到人脸"
                            if e.status_code == 404
                            else f"这张图无法解析（{e.detail}），建议换 JPG/PNG 照片"
                        ),
                        "det_score": None,
                        "face_ratio": None,
                    }
                )
                continue
            raise HTTPException(status_code=503, detail=str(e)) from e
        except FaceServiceUnavailableError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
        faces = result.get("faces", [])
        if not faces:
            # 子服务正常响应但未检出人脸（与 404 同语义）
            photo_results.append(
                {
                    "index": idx,
                    "source": source,
                    "status": "skipped",
                    "reason": "no_face",
                    "message": "未检测到人脸",
                    "det_score": None,
                    "face_ratio": None,
                }
            )
            continue
        # 取该图置信度最高的人脸（正脸照片通常只有一张脸）
        best = max(faces, key=lambda f: f.get("det_score", 0))
        det_score = float(best.get("det_score", 0))
        face_ratio = _face_width_ratio(best.get("bbox") or [], _image_size(data))
        # 质量判定：置信度偏低 → 人脸过小 → 合格
        if det_score < LOW_CONFIDENCE_THRESHOLD:
            photo_results.append(
                {
                    "index": idx,
                    "source": source,
                    "status": "skipped",
                    "reason": "low_confidence",
                    "message": f"人脸置信度偏低（{det_score:.2f}），建议换更清晰的正脸照片",
                    "det_score": round(det_score, 3),
                    "face_ratio": face_ratio,
                }
            )
            continue
        if face_ratio is not None and face_ratio < MIN_FACE_WIDTH_RATIO:
            photo_results.append(
                {
                    "index": idx,
                    "source": source,
                    "status": "skipped",
                    "reason": "small_face",
                    "message": f"人脸过小（宽占画面 {face_ratio * 100:.1f}%），建议裁剪放大后上传",
                    "det_score": round(det_score, 3),
                    "face_ratio": face_ratio,
                }
            )
            continue
        photo_results.append(
            {
                "index": idx,
                "source": source,
                "status": "used",
                "reason": None,
                "message": None,
                "det_score": round(det_score, 3),
                "face_ratio": face_ratio,
            }
        )
        embeddings.append(np.asarray(best["embedding"], dtype=np.float32))

    if not embeddings:
        reasons = "；".join(
            f"第{r['index']}张{r['message']}" for r in photo_results
        )
        # 全部是解码失败时不要套「未检出人脸」的说法：那会把「格式不支持 / 文件损坏」
        # 误报成「照片里没有人」，用户会一直换照片也修不好
        all_undecodable = bool(photo_results) and all(
            r["reason"] == "decode_failed" for r in photo_results
        )
        head = (
            "所有图片都无法被人脸服务解析"
            if all_undecodable
            else "所有图片均未检出清晰人脸"
        )
        raise HTTPException(
            status_code=400,
            detail=f"{head}（{reasons}），请上传正脸、光线充足的照片或更换素材",
        )

    avg = np.mean(np.stack(embeddings, axis=0), axis=0)
    norm = float(np.linalg.norm(avg))
    if norm < 1e-6:
        raise HTTPException(status_code=400, detail="特征提取异常（零向量）")
    avg = avg / norm  # 归一化，保证余弦匹配语义

    existing = await db.execute(
        select(BloggerFaceEmbedding).where(BloggerFaceEmbedding.blogger_id == blogger_id)
    )
    record = existing.scalar_one_or_none()
    if record is None:
        record = BloggerFaceEmbedding(blogger_id=blogger_id)
        db.add(record)
    record.embedding = avg.astype(np.float32).tobytes()
    record.updated_at = datetime.now(UTC)
    if commit:
        await db.commit()
    else:
        await db.flush()

    return {
        "registered": True,
        "blogger_id": blogger_id,
        "blogger_name": blogger.name,
        "photos_used": len(embeddings),
        "photos_total": len(image_bytes_list),
        "warnings": warnings,
        "updated_at": utcnow_iso(),
        "photo_results": photo_results,
    }


async def get_blogger_face_status(db: AsyncSession, blogger_id: int) -> dict:
    """查询博主人脸注册状态（博主不存在时 404，避免"未注册"被误当成可注册）。"""
    if await db.get(Blogger, blogger_id) is None:
        raise HTTPException(status_code=404, detail="博主未找到")
    record = await db.execute(
        select(BloggerFaceEmbedding).where(BloggerFaceEmbedding.blogger_id == blogger_id)
    )
    rec = record.scalar_one_or_none()
    if rec is None:
        return {"registered": False, "blogger_id": blogger_id}
    return {
        "registered": True,
        "blogger_id": blogger_id,
        "updated_at": format_utc(rec.updated_at),
    }


async def _clear_blogger_face_detections(
    db: AsyncSession, blogger_id: int, inspiration_ids: list[str] | None = None
) -> int:
    """把识别为指定博主的人脸检测记录回退为「未匹配」，返回受影响行数。

    - inspiration_ids 为 None 时清空该博主全部匹配记录，否则仅清这些素材的；
    - **绕过单条 confirmed 锁定**：这是博主维度的管理操作（整人/整批撤销），
      与单条人脸的 set_detection_person/delete_detection 的 409 锁不同；
    - 置空 matched_blogger_id 并把 match_status 回退为 None（未审核普通态），
      这些人脸随即作为「未知人脸」重新出现在扫描审核页，符合用户预期；
    - match_excluded 驳回标记保留不动（用户此前明确「这张脸不是 TA」仍有效）。
    """
    conds = [InspirationFaceDetection.matched_blogger_id == blogger_id]
    if inspiration_ids is not None:
        conds.append(InspirationFaceDetection.inspiration_id.in_(inspiration_ids))
    result = await db.execute(
        update(InspirationFaceDetection)
        .where(*conds)
        .values(matched_blogger_id=None, match_status=None, confidence=None)
    )
    return result.rowcount


async def unregister_blogger_face(db: AsyncSession, blogger_id: int) -> dict:
    """注销博主人脸：彻底撤销该博主的人脸绑定。

    全清三样数据（一个事务）：
    1. blogger_face_embeddings 人脸特征（删除后不再参与自动匹配）；
    2. 指向该博主的人脸检测记录回退为未匹配（含已确认锁定的 confirmed）；
    3. inspiration_bloggers 素材归属关联全部解除。

    博主账号本身、平台元数据、人物组均保留（手动设置的头像 avatar_path 也不动），
    可重新注册/重新关联。博主不存在抛 404。返回各项清理计数。
    """
    blogger = await db.get(Blogger, blogger_id)
    if not blogger:
        raise HTTPException(status_code=404, detail="博主未找到")
    name = blogger.name

    # 1) 删人脸特征记录（无则 0 行）
    emb_result = await db.execute(
        delete(BloggerFaceEmbedding).where(BloggerFaceEmbedding.blogger_id == blogger_id)
    )
    # 2) 指向该博主的人脸检测记录全部回退为未匹配
    cleared = await _clear_blogger_face_detections(db, blogger_id)
    # 3) 解除全部素材归属关联
    link_result = await db.execute(
        delete(InspirationBlogger).where(InspirationBlogger.blogger_id == blogger_id)
    )
    await db.commit()

    # 审计留痕（独立写操作，失败不影响主流程）
    try:
        await record_audit_log(
            action="unregister_blogger_face",
            target_type="博主",
            count=1,
            detail=(
                f"注销博主「{name}」(#%d) 人脸特征：删除特征 {emb_result.rowcount} 条、"
                f"回退人脸匹配记录 {cleared} 条、解除素材归属 {link_result.rowcount} 条"
                % blogger_id
            ),
        )
    except Exception as e:  # noqa: BLE001 审计失败不阻断
        logger.warning(f"注销人脸审计写入失败（忽略）: {e}")

    return {
        "blogger_id": blogger_id,
        "registered": False,
        "embedding_deleted": emb_result.rowcount,
        "face_detections_cleared": cleared,
        "inspirations_unlinked": link_result.rowcount,
    }


async def unbind_blogger_inspirations(
    db: AsyncSession, blogger_id: int, inspiration_ids: list[str] | None = None
) -> dict:
    """解除博主与素材的归属绑定（**保留人脸特征**，以后仍可自动匹配）。

    - inspiration_ids 为 None / 空：清空该博主与全部素材的归属；
    - 传 ID 列表：仅解绑这些素材（单张/多张）。
    同时把这些素材里识别为该博主的人脸检测记录回退为未匹配（含 confirmed
    锁定记录，博主维度操作绕过单条锁）——语义为「这些图不是 TA」。

    博主不存在抛 404；素材 ID 不在该博主名下时静默忽略（删除语句幂等）。
    返回解除的归属关联数与回退的人脸记录数。
    """
    blogger = await db.get(Blogger, blogger_id)
    if not blogger:
        raise HTTPException(status_code=404, detail="博主未找到")
    name = blogger.name

    ids = list(dict.fromkeys(inspiration_ids)) if inspiration_ids else None
    link_conds = [InspirationBlogger.blogger_id == blogger_id]
    if ids is not None:
        link_conds.append(InspirationBlogger.inspiration_id.in_(ids))
    link_result = await db.execute(delete(InspirationBlogger).where(*link_conds))
    cleared = await _clear_blogger_face_detections(db, blogger_id, ids)
    await db.commit()

    try:
        scope = "全部素材" if ids is None else f"{len(ids)} 个指定素材"
        await record_audit_log(
            action="unbind_blogger_inspirations",
            target_type="博主",
            count=link_result.rowcount,
            detail=(
                f"解除博主「{name}」(#%d) 与{scope}的归属：解除关联 {link_result.rowcount} 条、"
                f"回退人脸匹配记录 {cleared} 条（人脸特征保留）" % blogger_id
            ),
        )
    except Exception as e:  # noqa: BLE001 审计失败不阻断
        logger.warning(f"解绑素材审计写入失败（忽略）: {e}")

    return {
        "blogger_id": blogger_id,
        "inspirations_unlinked": link_result.rowcount,
        "face_detections_cleared": cleared,
    }


# ── 素材人脸检测与匹配 ──


async def detect_inspiration_faces(
    db: AsyncSession, inspiration_id: str, image_bytes: bytes | None = None
) -> dict:
    """检测素材中的人脸并与博主特征库匹配（余弦相似度，阈值 face_match_threshold）。

    - 多张人脸分别匹配；同一图中命中多个已知博主时全部关联
    - 低于阈值的人脸 matched_blogger_id 置空（疑似未知人脸，供用户手动选择）
    - 重新检测会覆盖旧记录（先清后写）
    """
    from app.models.inspiration import Inspiration

    insp = await db.execute(
        select(Inspiration).where(Inspiration.id == inspiration_id)
    )
    inspiration = insp.scalar_one_or_none()
    if not inspiration:
        raise HTTPException(status_code=404, detail="素材未找到")

    if image_bytes is None:
        # 视频素材取首帧缩略图、其它格式统一转 JPEG：子服务解不了 mp4，直接送会 400
        from app.services.face_image import load_inspiration_image

        image_bytes, warning = await load_inspiration_image(inspiration)
        if image_bytes is None:
            raise HTTPException(
                status_code=400, detail=f"该素材无法用于人脸检测：{warning}"
            )

    try:
        result = await face_client.embed(image_bytes)
    except FaceServiceHttpError as e:
        if e.status_code == 404:
            # 素材图中未检测到人脸（业务结果，非故障）：仅清除非锁定记录，
            # 已确认（锁定）记录保留，返回锁定记录本身
            await db.execute(
                delete(InspirationFaceDetection).where(
                    InspirationFaceDetection.inspiration_id == inspiration_id,
                    _safe_to_replace(),
                )
            )
            await db.commit()
            return await list_inspiration_detections_response(db, inspiration_id)
        if e.status_code == 400:
            # 子服务解不了图：改成可操作的提示，别把子服务原文丢给用户
            raise HTTPException(
                status_code=400,
                detail=f"人脸识别子服务无法解码该素材（{e.detail}），请换一张素材或改用 JPG/PNG 图片",
            ) from e
        raise HTTPException(status_code=503, detail=str(e)) from e
    except FaceServiceUnavailableError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    faces = result.get("faces", [])

    # 加载人物特征库（博主 + 模特合并矩阵：ArcFace 同一特征空间，余弦可比，
    # 一张人脸至多命中一种人物；与全库匹配服务 load_person_library 共用同一实现）
    library = await load_person_library(db)

    # 清旧记录（重新检测覆盖；锁定/已确认记录保留不动）
    await db.execute(
        delete(InspirationFaceDetection).where(
            InspirationFaceDetection.inspiration_id == inspiration_id,
            _safe_to_replace(),
        )
    )

    threshold = settings.face_match_threshold
    # 低置信度人脸（det_score < LOW_CONFIDENCE_THRESHOLD，模糊/侧脸/小脸）不参与
    # 自动匹配——低质量特征匹配出的结果易误判，交由用户手动指定；高置信度人脸
    # 统一矩阵匹配（与全库匹配服务一致）
    low_conf_face_indices = {
        idx
        for idx, face in enumerate(faces)
        if float(face.get("det_score", 1.0)) < LOW_CONFIDENCE_THRESHOLD
    }
    match_results: list[dict | None] = [None] * len(faces)
    if len(low_conf_face_indices) < len(faces):
        high_conf_indices = [i for i in range(len(faces)) if i not in low_conf_face_indices]
        high_embs = np.stack(
            [np.asarray(faces[i]["embedding"], dtype=np.float32) for i in high_conf_indices],
            axis=0,
        )
        high_results = matrix_match_faces(high_embs, library, threshold)
        for i, result in zip(high_conf_indices, high_results, strict=False):
            match_results[i] = result

    # 已锁定（confirmed）与人工「不匹配」（match_excluded）记录都要保护：
    # 新检出人脸的 face_index 从保护记录数起编，且同 embedding 不重复插入。
    protected_rows = await db.execute(
        select(InspirationFaceDetection).where(
            InspirationFaceDetection.inspiration_id == inspiration_id,
            or_(
                InspirationFaceDetection.match_status == "confirmed",
                InspirationFaceDetection.match_status == "manual",
                InspirationFaceDetection.match_excluded.is_(True),
            ),
        )
    )
    protected_detections = list(protected_rows.scalars().all())
    face_offset = len(protected_detections)
    # 保护记录的 embedding 集合：反复检测同一素材时跳过同脸，避免累积重复，
    # 也不把用户已驳回的脸重新插回成普通未匹配记录。
    protected_embeddings = {d.embedding for d in protected_detections if d.embedding}

    detections = []
    inserted = 0
    for _idx, face, match in zip(range(len(faces)), faces, match_results, strict=False):
        emb_bytes = np.asarray(face["embedding"], dtype=np.float32).tobytes()
        # 该人脸已确认或已人工驳回：跳过，不重复插入（同源检测 embedding 字节级一致）
        if emb_bytes in protected_embeddings:
            continue
        matched_blogger_id: int | None = None
        matched_model_id: int | None = None
        best_score: float | None = None
        if match is not None:
            if match["person_type"] == "blogger":
                matched_blogger_id = match["person_id"]
            else:
                matched_model_id = match["person_id"]
            best_score = round(match["score"], 4)
        det = InspirationFaceDetection(
            inspiration_id=inspiration_id,
            face_index=face_offset + inserted,
            embedding=emb_bytes,
            # 保留检测框坐标（原图 [x1,y1,x2,y2]）作为检测元数据（人物头像已改由
            # 用户手动设置，不再用它裁小图）；子服务偶发缺失时置空，不影响匹配主流程
            bbox=json.dumps(face["bbox"]) if isinstance(face.get("bbox"), list) else None,
            det_score=(
                round(float(face["det_score"]), 4)
                if face.get("det_score") is not None
                else None
            ),
            matched_blogger_id=matched_blogger_id,
            matched_model_id=matched_model_id,
            confidence=best_score,
        )
        db.add(det)
        detections.append(det)
        inserted += 1

    await db.commit()

    # 组装返回（保护记录一并返回；含人物名称：检测接口此前缺名称，前端回退显示「博主 #id」）
    all_detections = sorted(
        protected_detections + detections, key=lambda d: d.face_index
    )
    blogger_ids = {
        d.matched_blogger_id for d in all_detections if d.matched_blogger_id is not None
    }
    model_ids = {
        d.matched_model_id for d in all_detections if d.matched_model_id is not None
    }
    blogger_names: dict[int, str] = {}
    model_names: dict[int, str] = {}
    if blogger_ids:
        rows = await db.execute(
            select(Blogger.id, Blogger.name).where(Blogger.id.in_(blogger_ids))
        )
        blogger_names = dict(rows.all())
    if model_ids:
        rows = await db.execute(
            select(Model.id, Model.name).where(Model.id.in_(model_ids))
        )
        model_names = dict(rows.all())

    return {
        "inspiration_id": inspiration_id,
        "face_count": len(all_detections),
        "detections": [
            {
                "id": d.id,
                "face_index": d.face_index,
                "det_score": d.det_score,
                "matched_blogger_id": d.matched_blogger_id,
                "matched_blogger_name": (
                    blogger_names.get(d.matched_blogger_id)
                    if d.matched_blogger_id is not None
                    else None
                ),
                "matched_model_id": d.matched_model_id,
                "matched_model_name": (
                    model_names.get(d.matched_model_id)
                    if d.matched_model_id is not None
                    else None
                ),
                "confidence": d.confidence,
                # 状态：confirmed = 已确认（锁定）；其余为待确认/普通结果
                "match_status": d.match_status,
                "created_at": format_utc(d.created_at),
            }
            for d in all_detections
        ],
    }


async def list_inspiration_detections_response(
    db: AsyncSession, inspiration_id: str
) -> dict:
    """单素材人脸检测列表的标准响应（与 detect 接口返回结构一致）。"""
    items = await list_inspiration_detections(db, inspiration_id)
    return {"inspiration_id": inspiration_id, "face_count": len(items), "detections": items}


async def list_inspiration_detections(
    db: AsyncSession, inspiration_id: str
) -> list[dict]:
    """素材人脸检测列表（含匹配博主/模特信息）。

    - 过滤空 embedding 的占位记录（人脸库扫描为无脸素材写入的「已扫」标记）；
    - 过滤 match_status=pending 的批量扫描候选（未审核不在素材详情页展示，
      避免「没确认却显示已关联」；候选仅在扫描审核页可见）。
    """
    rows = await db.execute(
        select(InspirationFaceDetection)
        .where(
            InspirationFaceDetection.inspiration_id == inspiration_id,
            InspirationFaceDetection.embedding != b"",
        )
        .options(
            selectinload(InspirationFaceDetection.matched_blogger),
            selectinload(InspirationFaceDetection.matched_model),
        )
        .order_by(InspirationFaceDetection.face_index)
    )
    result = []
    for d in rows.scalars().all():
        if d.match_status == "pending":
            continue
        result.append(
            {
                "id": d.id,
                "face_index": d.face_index,
                "det_score": d.det_score,
                "matched_blogger_id": d.matched_blogger_id,
                "matched_blogger_name": (
                    d.matched_blogger.name if d.matched_blogger else None
                ),
                "matched_model_id": d.matched_model_id,
                "matched_model_name": (
                    d.matched_model.name if d.matched_model else None
                ),
                "confidence": d.confidence,
                # 状态：confirmed = 已确认（锁定）；其余为待确认/普通结果
                "match_status": d.match_status,
                "created_at": format_utc(d.created_at),
            }
        )
    return result


async def set_detection_person(
    db: AsyncSession,
    detection_id: int,
    person_type: str | None,
    person_id: int | None,
    inspiration_id: str | None = None,
) -> dict:
    """手动指定/解除人脸检测的人物关联（person_type: blogger|model）。

    - person_id 为 None 即解除（同时清两种人物字段）；
    - 指定时写对应字段并清另一类型字段（互斥）；
    - 手动指定写 match_status='manual'（素材详情页直接展示，重扫/全库匹配不覆盖；
      仍允许用户再次修改/解除）；解除时回退为 None；
    - 手动指定同时补建素材归属关联（与扫描审核确认同口径），保证人物素材列表与
      人脸匹配筛选看到同一份关系；解除检测匹配不自动撤销用户已有的素材归属；
    - 已确认（锁定）记录禁止修改与解除（返回 409），解锁无入口。
    """
    det = await db.get(InspirationFaceDetection, detection_id)
    if not det or (inspiration_id is not None and det.inspiration_id != inspiration_id):
        raise HTTPException(status_code=404, detail="人脸检测记录未找到")
    if det.match_status == "confirmed":
        raise HTTPException(
            status_code=409, detail="该人脸已在扫描审核中确认归属，已锁定，不可修改"
        )
    if person_id is not None:
        if person_type == "blogger":
            person = await db.get(Blogger, person_id)
        elif person_type == "model":
            from app.models.person import Model

            person = await db.get(Model, person_id)
        else:
            raise HTTPException(status_code=422, detail="person_type 必须为 blogger 或 model")
        if not person:
            raise HTTPException(status_code=404, detail="人物未找到")
        if person_type == "blogger":
            det.matched_blogger_id = person_id
            det.matched_model_id = None
        else:
            det.matched_model_id = person_id
            det.matched_blogger_id = None
        # 人工重新指定说明用户已确认这张脸属于新人物，撤销此前的“不匹配”标记
        det.match_excluded = False
    else:
        det.matched_blogger_id = None
        det.matched_model_id = None
    det.confidence = None if person_id is None else det.confidence
    # 手动指定/解除是人工决定：标记为 manual，重扫/全库匹配不得覆盖（与
    # confirmed 的扫描审核锁定区分；manual 仍允许用户在详情页再次修改/解除）。
    det.match_status = "manual" if person_id is not None else None
    if person_id is not None and inspiration_id is not None:
        # 与 face_scan 确认一致：人脸归属也应进入人物素材关联，避免出现
        # “检测已匹配但人物素材列表看不到”的分裂状态。
        from app.services.person.services import blogger_service, model_service

        service = blogger_service if person_type == "blogger" else model_service
        await service.link(db, inspiration_id, person_id)
    await db.commit()
    return {
        "updated": True,
        "detection_id": detection_id,
        "matched_blogger_id": det.matched_blogger_id,
        "matched_model_id": det.matched_model_id,
    }


async def delete_detection(
    db: AsyncSession, detection_id: int, inspiration_id: str | None = None
) -> None:
    """删除单条人脸检测记录（已确认锁定记录禁止删除，返回 409）。"""
    det = await db.get(InspirationFaceDetection, detection_id)
    if not det or (inspiration_id is not None and det.inspiration_id != inspiration_id):
        raise HTTPException(status_code=404, detail="人脸检测记录未找到")
    if det.match_status == "confirmed":
        raise HTTPException(
            status_code=409, detail="该人脸已在扫描审核中确认归属，已锁定，不可删除"
        )
    await db.delete(det)
    await db.commit()


# ── 上传绑定博主 → 后台自动绑定主脸（F2 批量下载场景） ──


# 上传绑定人脸后台任务并发上限：face-service 承接显存（GPU），并发过高
# 会挤爆识别服务；同时限流避免 F2 批量上传几百张时瞬时风暴。
_FACE_BIND_CONCURRENCY = 2
_bind_semaphore = asyncio.Semaphore(_FACE_BIND_CONCURRENCY)


async def bind_uploaded_inspiration_face(
    db: AsyncSession, inspiration_id: str, blogger_id: int
) -> dict:
    """上传时选了博主 → 检测素材人脸并把「主脸」直接绑定到该博主（后台调用）。

    来源可信场景（F2 直接下载目标博主的作品）：素材里的人脸默认就是博主本人，
    因此检测到人脸即认定归属，无需走「扫描候选 → 人工确认」链路。

    绑定策略（与用户确认的两点一致）：
    - 主脸（det_score 最高且过质量门槛）→ matched_blogger_id=选定博主、
      match_status='confirmed'（锁定，不再出现在人脸扫描候选区）；
    - 其余人脸（次脸/低质脸）→ 写普通记录（matched 置空、match_status=None），
      保留给后续人工指定或扫描处理——**不把合照中的路人脸绑死到博主**；
    - 无人脸/检测失败 → 不写任何绑定；素材归属（inspiration_bloggers）已由
      上传链路单独建立，不受影响。

    幂等：已确认/已「不匹配」的历史记录保护不清除（与 detect_inspiration_faces
    口径一致）；重复调用只会覆盖普通记录。
    """
    from app.models.inspiration import Inspiration

    insp = await db.execute(
        select(Inspiration).where(Inspiration.id == inspiration_id)
    )
    inspiration = insp.scalar_one_or_none()
    if not inspiration:
        return {"inspiration_id": inspiration_id, "bound": False, "reason": "素材不存在"}

    # face-service 检测：视频素材取首帧缩略图、其它格式统一转 JPEG（子服务解不了
    # mp4/webp 直传会 400）。无人脸/检测失败都不写绑定，素材归属已由上传链路单独建立。
    from app.services.face_image import load_inspiration_image

    image_bytes, warning = await load_inspiration_image(inspiration)
    if image_bytes is None:
        return {"inspiration_id": inspiration_id, "bound": False, "reason": warning}
    try:
        result = await face_client.embed(image_bytes)
    # ⚠ 顺序不能反：FaceServiceHttpError 是 FaceServiceUnavailableError 的子类，
    # 先捕获父类会让 404「无人脸」永远走不到下面的业务分支（被误报成「服务不可用」，
    # 且旧的非锁定检测记录不会被清理）。
    except FaceServiceHttpError as e:
        if e.status_code == 404:
            # 无人脸：仅清理非锁定普通记录，保证「有记录即已扫」语义
            await db.execute(
                delete(InspirationFaceDetection).where(
                    InspirationFaceDetection.inspiration_id == inspiration_id,
                    _safe_to_replace(),
                )
            )
            await db.commit()
            return {
                "inspiration_id": inspiration_id,
                "bound": False,
                "reason": "未检测到人脸",
            }
        logger.warning(f"上传绑定人脸：检测失败 {inspiration_id}: {e}")
        return {"inspiration_id": inspiration_id, "bound": False, "reason": str(e)}
    except FaceServiceUnavailableError:
        logger.warning(f"上传绑定人脸：人脸服务不可用，跳过 {inspiration_id}")
        return {"inspiration_id": inspiration_id, "bound": False, "reason": "人脸服务不可用"}

    faces = result.get("faces", [])
    if not faces:
        return {"inspiration_id": inspiration_id, "bound": False, "reason": "未检测到人脸"}

    # 主脸：det_score 最高（face-service 已过滤 <0.5 低质脸）；
    # 其余人脸按检测顺序保留为普通记录
    main_idx = max(
        range(len(faces)),
        key=lambda i: float(faces[i].get("det_score", 1.0)),
    )
    main_face = faces[main_idx]
    main_score = float(main_face.get("det_score", 1.0))
    # 主脸质量门槛（与 detect_inspiration_faces 对齐）：低置信度（0.5~0.65）
    # 人脸锁定绑定易误判（模糊/侧脸/小脸），此时不锁定、交人工后续处理
    main_confident = main_score >= LOW_CONFIDENCE_THRESHOLD

    # 清理非锁定/非「不匹配」旧记录（重新绑定覆盖普通结果）
    await db.execute(
        delete(InspirationFaceDetection).where(
            InspirationFaceDetection.inspiration_id == inspiration_id,
            _safe_to_replace(),
        )
    )

    # 保护记录（已确认/已驳回）不清除、不重复插入；重复调用同一素材时按
    # embedding 去重，避免每次上传绑定都累积一条同脸 confirmed 记录。
    protected_rows = (
        await db.execute(
            select(InspirationFaceDetection).where(
                InspirationFaceDetection.inspiration_id == inspiration_id,
                or_(
                    InspirationFaceDetection.match_status == "confirmed",
                    InspirationFaceDetection.match_status == "manual",
                    InspirationFaceDetection.match_excluded.is_(True),
                ),
            )
        )
    ).scalars().all()
    protected = list(protected_rows)
    protected_embeddings = {d.embedding for d in protected if d.embedding}
    bound = any(
        d.match_status in ("confirmed", "manual") and d.matched_blogger_id == blogger_id
        for d in protected
    )
    new_embeddings = set(protected_embeddings)
    inserted = 0

    def _add_face(face: dict, *, is_main: bool) -> None:
        nonlocal inserted, bound
        emb_bytes = np.asarray(face["embedding"], dtype=np.float32).tobytes()
        if emb_bytes in new_embeddings:
            return
        new_embeddings.add(emb_bytes)
        is_bound = is_main and main_confident
        db.add(
            InspirationFaceDetection(
                inspiration_id=inspiration_id,
                face_index=len(protected) + inserted,
                embedding=emb_bytes,
                bbox=json.dumps(face.get("bbox", [])),
                det_score=float(face.get("det_score", 1.0)),
                matched_blogger_id=blogger_id if is_bound else None,
                match_status="confirmed" if is_bound else None,
            )
        )
        inserted += 1
        if is_bound:
            bound = True

    # 主脸：合格则绑定选定博主并锁定（confirmed）；不合格写普通记录交人工。
    _add_face(main_face, is_main=True)
    # 其余人脸（次脸/路人）→ 普通记录，不绑定（避免合照路人脸污染）
    for idx, face in enumerate(faces):
        if idx == main_idx:
            continue
        _add_face(face, is_main=False)
    await db.commit()
    logger.info(
        f"上传绑定博主主脸: 素材 {inspiration_id} → 博主 #{blogger_id}，"
        f"共检出 {len(faces)} 张人脸，主脸置信度 {main_score:.2f}，绑定={bound}"
    )
    return {
        "inspiration_id": inspiration_id,
        "bound": bound,
        "blogger_id": blogger_id,
        "face_count": len(faces),
        "main_det_score": main_score,
    }


async def run_upload_face_bind(inspiration_id: str, blogger_id: int) -> None:
    """上传绑定博主后的人脸绑定后台任务（fire-and-forget，失败不致命）。

    信号量限流串行/小并发执行，避免 F2 批量上传时瞬时打爆 face-service；
    API 进程重启时未完成的任务由既有「人脸扫描」增量链路兜底（素材已有
    归属绑定，扫描时会自动匹配），不造成数据丢失。
    """
    from app.database import async_session

    async with _bind_semaphore:
        async with async_session() as db:
            try:
                await bind_uploaded_inspiration_face(db, inspiration_id, blogger_id)
            except Exception as e:  # noqa: BLE001 后台任务任何异常不向调用方抛出
                logger.warning(f"上传绑定人脸后台任务失败 {inspiration_id}: {e}")
