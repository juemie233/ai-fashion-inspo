"""人脸库扫描 API：扫描/匹配任务、候选结果查询、人工审核确认。

流程（三层）：
1. 扫描任务（face_scan）：批量检测素材人脸落库（增量/全量）；
2. 候选匹配任务（face_match）：矩阵乘产出 pending 候选；
3. 审核确认（confirm/reject/undo）：唯一写人物关联表的入口。

结果查询按人物聚合（person_type/person_id/count/best_conf）分页，
明细按人物或「未匹配」过滤，均只含非占位记录（embedding 非空）。
"""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models.face import InspirationFaceDetection
from app.models.inspiration import Inspiration
from app.models.person import Blogger, Model
from app.models.task import TaskQueue
from app.schemas.face_scan import (
    FaceClusterCreatePersonIn,
    FaceClusterRunIn,
    FaceConfirmIn,
    FaceMatchRunIn,
    FaceRegisterBatchIn,
    FaceRegisterPlanIn,
    FaceScanStartIn,
)
from app.schemas.task import TaskOut
from app.services.face_cluster import EDGE_THRESHOLD, MIN_GROUP_SIZE, load_group_detections
from app.services.person_service import model_service, blogger_service
from app.services.task_runners.face_cluster import create_face_cluster_task
from app.services.task_runners.face_scan import (
    create_face_match_task,
    create_face_scan_task,
)
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/face-scan", tags=["face-scan"])
# 全库重匹配入口独立前缀（与设计文档 API 清单一致）
match_router = APIRouter(prefix="/api/face-match", tags=["face-match"])


# ── 任务创建与状态 ──


@router.post("/start", status_code=201)
async def start_scan(
    data: FaceScanStartIn,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """创建人脸库扫描任务（增量/全量），返回 task_id。"""
    task = await create_face_scan_task(
        db, scope=data.scope, auto_match=data.auto_match
    )
    return {"task_id": task.id, "total": task.total}


@match_router.post("/run", status_code=201)
async def run_match(
    data: FaceMatchRunIn,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """创建全库候选匹配任务（可限定人物范围），返回 task_id。"""
    person_ids: list[int] | None = None
    if data.person_id is not None:
        person_ids = [data.person_id]
    scope = data.scope
    if data.person_type == "blogger" and scope == "all":
        scope = "bloggers"
    elif data.person_type == "model" and scope == "all":
        scope = "models"
    task = await create_face_match_task(
        db, scope=scope, person_ids=person_ids, threshold=data.threshold
    )
    return {"task_id": task.id}


# 子服务探测超时：状态接口面向前端轮询，不能被子服务卡死拖满默认 30s
FACE_SERVICE_PROBE_TIMEOUT = 3.0


@router.get("/service-status")
async def face_service_status() -> dict:
    """人脸识别子服务可用性（供前端**事前**提示，而不是点了才报错）。

    始终返回 200：可用性本身就是查询结果，不是请求错误。三种状态：
    - ``enabled=false``：``FACE_SERVICE_URL`` 留空（未部署子服务）；
    - ``reachable=false``：已配置但探不通（子服务未启动 / 端口不通 / 超时）；
    - ``reachable=true``：正常，附子服务 ``/health`` 的模型与注册数详情。
    """
    from app.services.face_client import FaceServiceUnavailableError, face_client

    url = settings.face_service_url
    if not face_client.enabled:
        return {
            "enabled": False,
            "reachable": False,
            "url": url,
            "message": "未配置人脸识别子服务（FACE_SERVICE_URL），人脸相关功能不可用",
        }
    try:
        detail = await face_client.health(timeout=FACE_SERVICE_PROBE_TIMEOUT)
    except FaceServiceUnavailableError as e:
        logger.debug("face_service_status: 忽略异常（预期降级）：%s", e)
        return {
            "enabled": True,
            "reachable": False,
            "url": url,
            "message": f"人脸识别子服务未启动或不可达：{e}",
        }
    if detail.get("model_loaded") is False:
        # 子服务进程活着但模型没加载成功：后续 embed 会 503，事前按不可用提示
        return {
            "enabled": True,
            "reachable": False,
            "url": url,
            "message": "人脸识别子服务已启动，但人脸模型未加载（请检查 buffalo_l 模型文件）",
            "detail": detail,
        }
    return {
        "enabled": True,
        "reachable": True,
        "url": url,
        "message": "人脸识别子服务正常",
        "detail": detail,
    }


@router.get("/task")
async def scan_task(
    db: AsyncSession = Depends(get_db),
) -> dict:
    """最近一次扫描/匹配任务状态（供扫描页轮询）。"""
    scan = (
        await db.execute(
            select(TaskQueue)
            .where(TaskQueue.type == "face_scan")
            .order_by(TaskQueue.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    match = (
        await db.execute(
            select(TaskQueue)
            .where(TaskQueue.type == "face_match")
            .order_by(TaskQueue.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return {
        "scan_task": TaskOut.model_validate(scan) if scan else None,
        "match_task": TaskOut.model_validate(match) if match else None,
    }


# ── 候选结果查询 ──


@router.get("/results")
async def scan_results(
    status: str = Query("pending", pattern="^(pending|confirmed)$"),
    person_type: str | None = Query(None, pattern="^(blogger|model)$"),
    person_id: int | None = None,
    unmatched: bool = False,
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """查询候选/已确认结果。

    - 未指定 person_id：按人物聚合（person_type/person_id/名字/命中数/最高分），分页
    - 指定 person_id：该人物的命中素材明细分页
    - unmatched=true：未匹配人脸明细分页（忽略 person_type/person_id）
    """
    if unmatched:
        items, total = await _unmatched_page(db, status, page, size)
        return {"mode": "unmatched", "items": items, "total": total, "page": page, "size": size}
    if person_id is None:
        items, total = await _person_aggregate_page(db, status, person_type, page, size)
        return {"mode": "persons", "items": items, "total": total, "page": page, "size": size}
    resolved_type = person_type or await _person_type_of(db, person_id)
    items, total = await _person_detail_page(db, status, resolved_type, person_id, page, size)
    return {"mode": "detail", "items": items, "total": total, "page": page, "size": size}


async def _person_type_of(db: AsyncSession, person_id: int) -> str:
    """按 id 推断人物类型（博主/模特表分别查；都查不到抛 404）。"""
    if (await db.execute(select(Blogger.id).where(Blogger.id == person_id))).scalar_one_or_none():
        return "blogger"
    if (await db.execute(select(Model.id).where(Model.id == person_id))).scalar_one_or_none():
        return "model"
    raise HTTPException(status_code=404, detail="人物未找到")


async def _person_aggregate_page(
    db: AsyncSession, status: str, person_type: str | None, page: int, size: int
) -> tuple[list[dict], int]:
    """按人物聚合：命中数 + 最高置信度，分页（博主/模特混合，按 person_type 区分）。"""
    from sqlalchemy import case

    matched = InspirationFaceDetection.matched_blogger_id
    type_expr = case(
        (matched.is_not(None), "blogger"),
        else_="model",
    ).label("person_type")
    id_expr = func.coalesce(
        InspirationFaceDetection.matched_blogger_id,
        InspirationFaceDetection.matched_model_id,
    ).label("person_id")
    filters = [
        InspirationFaceDetection.match_status == status,
        InspirationFaceDetection.embedding != b"",
        # 人工「不匹配」的人脸不再显示在候选区
        InspirationFaceDetection.match_excluded.is_(False),
        InspirationFaceDetection.matched_blogger_id.is_not(None)
        | InspirationFaceDetection.matched_model_id.is_not(None),
    ]
    if person_type == "blogger":
        filters.append(InspirationFaceDetection.matched_blogger_id.is_not(None))
    elif person_type == "model":
        filters.append(InspirationFaceDetection.matched_model_id.is_not(None))

    base = (
        select(
            type_expr,
            id_expr,
            func.count().label("cnt"),
            func.max(InspirationFaceDetection.confidence).label("best_conf"),
            func.avg(InspirationFaceDetection.confidence).label("avg_conf"),
        )
        .join(Inspiration, Inspiration.id == InspirationFaceDetection.inspiration_id)
        .where(*filters, Inspiration.deleted_at.is_(None))
        .group_by("person_type", "person_id")
        .subquery()
    )
    total = (await db.execute(select(func.count()).select_from(base))).scalar() or 0
    rows = (
        await db.execute(
            select(
                base.c.person_type,
                base.c.person_id,
                base.c.cnt,
                base.c.best_conf,
                base.c.avg_conf,
            )
            .order_by(base.c.cnt.desc(), base.c.person_id)
            .offset((page - 1) * size)
            .limit(size)
        )
    ).all()
    blogger_ids = {pid for p_type, pid, *_ in rows if p_type == "blogger"}
    model_ids = {pid for p_type, pid, *_ in rows if p_type == "model"}
    bloggers = (
        {
            b.id: b
            for b in (
                await db.execute(select(Blogger).where(Blogger.id.in_(blogger_ids)))
            )
            .scalars()
            .all()
        }
        if blogger_ids
        else {}
    )
    models = (
        {
            m.id: m
            for m in (
                await db.execute(select(Model).where(Model.id.in_(model_ids)))
            )
            .scalars()
            .all()
        }
        if model_ids
        else {}
    )
    items = []
    for p_type, person_id, cnt, best_conf, avg_conf in rows:
        person = bloggers.get(person_id) if p_type == "blogger" else models.get(person_id)
        items.append(
            {
                "person_type": p_type,
                "person_id": person_id,
                "name": person.name if person else f"已删除人物 #{person_id}",
                # 头像只有手动设置这一条来源（上传/从 TA 的素材里选一张）
                "avatar_path": person.avatar_path if person else None,
                "count": cnt,
                "best_conf": round(best_conf, 4) if best_conf is not None else None,
                "avg_conf": round(avg_conf, 4) if avg_conf is not None else None,
            }
        )
    return items, total


async def _person_detail_page(
    db: AsyncSession, status: str, person_type: str, person_id: int, page: int, size: int
) -> tuple[list[dict], int]:
    """某人物命中素材明细分页（含缩略图路径）。"""
    col = (
        InspirationFaceDetection.matched_blogger_id
        if person_type == "blogger"
        else InspirationFaceDetection.matched_model_id
    )
    base = (
        select(
            InspirationFaceDetection.id.label("detection_id"),
            InspirationFaceDetection.inspiration_id,
            InspirationFaceDetection.confidence,
            Inspiration.file_path,
            Inspiration.thumbnail_path,
            Inspiration.media_type,
        )
        .join(Inspiration, Inspiration.id == InspirationFaceDetection.inspiration_id)
        .where(
            InspirationFaceDetection.match_status == status,
            InspirationFaceDetection.embedding != b"",
            # 人工「不匹配」的人脸不再显示在候选区
            InspirationFaceDetection.match_excluded.is_(False),
            col == person_id,
            Inspiration.deleted_at.is_(None),
        )
        .subquery()
    )
    total = (await db.execute(select(func.count()).select_from(base))).scalar() or 0
    rows = (
        await db.execute(
            select(base).order_by(base.c.confidence.desc()).offset((page - 1) * size).limit(size)
        )
    ).all()
    items = [
        {
            "detection_id": r.detection_id,
            "inspiration_id": r.inspiration_id,
            "confidence": round(r.confidence, 4) if r.confidence is not None else None,
            "file_path": r.file_path,
            "thumbnail_path": r.thumbnail_path,
            "media_type": r.media_type,
        }
        for r in rows
    ]
    return items, total


async def _unmatched_page(
    db: AsyncSession, status: str, page: int, size: int
) -> tuple[list[dict], int]:
    """未匹配人脸明细分页（按素材去重：同一素材多张人脸仅显示一条）。

    未匹配人脸的新写入状态是 ``match_status=NULL``（NULL 也代表历史/手动结果），
    不能只按 ``status='pending'`` 查；``pending`` 页面应包含 NULL 与 pending，
    仅排除已确认（confirmed）。同时排除垃圾桶素材，total 与「按素材去重」同口径。
    """
    if status == "confirmed":
        status_filter = InspirationFaceDetection.match_status == "confirmed"
    else:
        status_filter = or_(
            InspirationFaceDetection.match_status.is_(None),
            InspirationFaceDetection.match_status == "pending",
        )
    filters = [
        status_filter,
        InspirationFaceDetection.embedding != b"",
        InspirationFaceDetection.match_excluded.is_(False),
        InspirationFaceDetection.matched_blogger_id.is_(None),
        InspirationFaceDetection.matched_model_id.is_(None),
        Inspiration.deleted_at.is_(None),
    ]
    subq = (
        select(
            InspirationFaceDetection.inspiration_id,
            func.min(InspirationFaceDetection.id).label("detection_id"),
        )
        .join(Inspiration, Inspiration.id == InspirationFaceDetection.inspiration_id)
        .where(*filters)
        .group_by(InspirationFaceDetection.inspiration_id)
        .subquery()
    )
    base = (
        select(
            subq.c.detection_id,
            subq.c.inspiration_id,
            Inspiration.file_path,
            Inspiration.thumbnail_path,
            Inspiration.media_type,
        )
        .join(Inspiration, Inspiration.id == subq.c.inspiration_id)
        .where(Inspiration.deleted_at.is_(None))
        .order_by(subq.c.inspiration_id)
        .offset((page - 1) * size)
        .limit(size)
        .subquery()
    )
    total = (
        await db.execute(
            select(func.count())
            .select_from(subq)
            .join(Inspiration, Inspiration.id == subq.c.inspiration_id)
            .where(Inspiration.deleted_at.is_(None))
        )
    ).scalar() or 0
    rows = (
        await db.execute(select(base))
    ).all()
    items = [
        {
            "detection_id": r.detection_id,
            "inspiration_id": r.inspiration_id,
            "file_path": r.file_path,
            "thumbnail_path": r.thumbnail_path,
            "media_type": r.media_type,
        }
        for r in rows
    ]
    return items, total


@router.get("/detections/{detection_id}/face")
async def detection_face_crop(
    detection_id: int,
    db: AsyncSession = Depends(get_db),
) -> Response:
    """按检测框裁出人脸小图（候选审核时与来源素材并排查看）。

    不调用人脸子服务：直接从素材原图/视频首帧缩略图按检测 bbox 裁剪（外扩 20%），
    统一重编码为 JPEG。源图读不到或 bbox 缺失时返回 404。
    """
    import io

    from PIL import Image

    from app.services.face_image import load_inspiration_image

    det = await db.get(InspirationFaceDetection, detection_id)
    if det is None:
        raise HTTPException(status_code=404, detail="人脸检测记录不存在")
    inspiration = await db.get(Inspiration, det.inspiration_id)
    if inspiration is None:
        raise HTTPException(status_code=404, detail="人脸所属素材不存在")
    data, _warning = await load_inspiration_image(inspiration)
    if data is None:
        raise HTTPException(status_code=404, detail="素材图片无法读取")

    def _crop() -> bytes:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            rgb = image.convert("RGB")
            width, height = rgb.size
            box: tuple[int, int, int, int] | None = None
            if det.bbox:
                try:
                    raw = json.loads(det.bbox)
                    if isinstance(raw, list) and len(raw) == 4:
                        x1, y1, x2, y2 = (int(round(float(v))) for v in raw)
                        pad_x = max(8, int(round((x2 - x1) * 0.2)))
                        pad_y = max(8, int(round((y2 - y1) * 0.2)))
                        box = (
                            max(0, x1 - pad_x),
                            max(0, y1 - pad_y),
                            min(width, x2 + pad_x),
                            min(height, y2 + pad_y),
                        )
                except (ValueError, TypeError, OverflowError):
                    box = None
            if box is None:
                # 老数据没有 bbox：取中心 60% 区域，至少给出「疑似人脸位置」
                side = int(min(width, height) * 0.6)
                left = (width - side) // 2
                top = (height - side) // 2
                box = (left, top, left + side, top + side)
            if box[2] <= box[0] or box[3] <= box[1]:
                raise HTTPException(status_code=404, detail="人脸检测框异常")
            crop = rgb.crop(box)
            crop.thumbnail((256, 256))
            buf = io.BytesIO()
            crop.save(buf, format="JPEG", quality=88)
            return buf.getvalue()

    try:
        content = await asyncio.to_thread(_crop)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 —— 解码/裁剪失败统一 404
        raise HTTPException(status_code=404, detail=f"人脸裁剪失败：{exc}") from exc
    return Response(content=content, media_type="image/jpeg")


# ── 批量注册（阶段 1：先把「有素材但未注册」的博主人脸补上）──


@router.post("/register-plan")
async def register_plan(
    data: FaceRegisterPlanIn,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """批量注册候选计划（只读）：未注册博主 + 未匹配单脸簇 + 建议注册素材。"""
    from app.services.person.face_register_plan import build_register_plan

    return await build_register_plan(
        db,
        limit=data.limit,
        min_cluster_size=data.min_cluster_size,
        min_det_score=data.min_det_score,
        only_with_candidates=data.only_with_candidates,
    )


@router.post("/register-batch")
async def register_batch(
    data: FaceRegisterBatchIn,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """批量注册博主人脸（串行，最多 20 位/批）；子服务不可用时快速失败。"""
    from app.services.person.face_register_plan import register_bloggers_batch

    return await register_bloggers_batch(db, data.items)


# ── 人工审核确认（唯一写人物关联表的入口）──


@router.post("/confirm")
async def confirm(
    data: FaceConfirmIn,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """审核确认 / 驳回 / 撤销候选。

    - confirm：pending 候选 → 幂等写入人物关联表（inspiration_bloggers/models）
      + matched_* 置为该人物 + match_status=confirmed（确认后即锁定，
      重复确认幂等跳过，不报错）
    - reject：pending 候选 → 清空匹配结果（回未匹配区）
    - undo：保留兼容；已确认记录已锁定，撤销一律跳过（不提供解锁）
    """
    ids = list(dict.fromkeys(item.detection_id for item in data.items))
    rows = await db.execute(
        select(InspirationFaceDetection)
        .join(Inspiration, Inspiration.id == InspirationFaceDetection.inspiration_id)
        .where(
            InspirationFaceDetection.id.in_(ids),
            Inspiration.deleted_at.is_(None),
        )
    )
    detections = {d.id: d for d in rows.scalars().all()}
    stats = {"confirmed": 0, "rejected": 0, "undone": 0, "skipped": 0}

    if data.action == "confirm":
        # 按 (素材, 人物) 分组，复用 link_batch 幂等写关联表
        blogger_ids = {
            item.person_id
            for item in data.items
            if item.person_type == "blogger" and item.person_id is not None
        }
        model_ids = {
            item.person_id
            for item in data.items
            if item.person_type == "model" and item.person_id is not None
        }
        existing_bloggers = (
            set(
                (
                    await db.execute(
                        select(Blogger.id).where(Blogger.id.in_(blogger_ids))
                    )
                )
                .scalars()
                .all()
            )
            if blogger_ids
            else set()
        )
        existing_models = (
            set(
                (
                    await db.execute(select(Model.id).where(Model.id.in_(model_ids)))
                )
                .scalars()
                .all()
            )
            if model_ids
            else set()
        )
        blogger_groups: dict[str, list[int]] = {}
        model_groups: dict[str, list[int]] = {}
        valid: list[tuple[InspirationFaceDetection, str, int]] = []
        seen: set[int] = set()
        for item in data.items:
            if item.detection_id in seen:
                stats["skipped"] += 1
                continue
            seen.add(item.detection_id)
            det = detections.get(item.detection_id)
            # 可确认条件：待审核候选（pending），或聚合分组内的未匹配人脸
            # （matched_* 为空且非人工「不匹配」——整组指派复用本接口）。
            # 已确认（锁定）/已有匹配结果/被驳回的人脸一律跳过。
            confirmable = (
                det is not None
                and not det.match_excluded
                and (
                    det.match_status == "pending"
                    or (
                        det.matched_blogger_id is None
                        and det.matched_model_id is None
                    )
                )
            )
            if not confirmable:
                stats["skipped"] += 1
                continue
            if item.person_type == "blogger":
                exists = item.person_id in existing_bloggers
            elif item.person_type == "model":
                exists = item.person_id in existing_models
            else:
                exists = False
            if not exists or item.person_id is None:
                stats["skipped"] += 1
                continue
            target = blogger_groups if item.person_type == "blogger" else model_groups
            target.setdefault(det.inspiration_id, []).append(item.person_id)
            valid.append((det, item.person_type, item.person_id))
        for insp_id, person_ids in blogger_groups.items():
            result = await blogger_service.link_batch(db, insp_id, person_ids)
            stats["skipped"] += result["skipped"] + len(result["missing_ids"])
        for insp_id, person_ids in model_groups.items():
            result = await model_service.link_batch(db, insp_id, person_ids)
            stats["skipped"] += result["skipped"] + len(result["missing_ids"])
        for det, person_type, person_id in valid:
            if person_type == "blogger":
                det.matched_blogger_id = person_id
                det.matched_model_id = None
            else:
                det.matched_model_id = person_id
                det.matched_blogger_id = None
            det.match_status = "confirmed"
        stats["confirmed"] = len(valid)
    elif data.action == "reject":
        for item in data.items:
            det = detections.get(item.detection_id)
            if not det or det.match_status != "pending":
                stats["skipped"] += 1
                continue
            det.matched_blogger_id = None
            det.matched_model_id = None
            det.confidence = None
            det.match_status = None
            # 持久化「不匹配」决定：该人脸不再参与后续全库匹配，
            # 也不再显示在候选/未匹配区域（下次扫描不会重新捞起它）
            det.match_excluded = True
            stats["rejected"] += 1
    else:  # undo
        # 锁定为单向操作：已确认记录不提供解锁，撤销一律跳过（保留接口兼容）
        for _item in data.items:
            stats["skipped"] += 1

    await db.commit()
    return {"action": data.action, **stats}


# ── 人脸聚合聚类（未匹配人脸按「疑似同一人」分组，供批量指派）──


@router.post("/cluster/run", status_code=201)
async def cluster_run(
    data: FaceClusterRunIn,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """创建人脸聚合聚类任务（异步执行），返回 task_id。

    聚类基于 hnswlib ANN（O(n log n)）+ 平均链接合并（组间平均相似度达标
    才合并，杜绝链式合并），把全部未匹配人脸聚合成「疑似同一人」的组；
    结果存入任务 result，供 groups 接口查询。
    """
    task = await create_face_cluster_task(
        db,
        threshold=data.threshold if data.threshold is not None else EDGE_THRESHOLD,
        min_group_size=data.min_group_size if data.min_group_size is not None else MIN_GROUP_SIZE,
    )
    return {"task_id": task.id, "message": "人脸聚合聚类任务已创建"}


@router.get("/cluster/task")
async def cluster_task(
    db: AsyncSession = Depends(get_db),
) -> dict:
    """最近一次人脸聚合聚类任务状态（供扫描页轮询进度与结果）。"""
    task = (
        await db.execute(
            select(TaskQueue)
            .where(TaskQueue.type == "face_cluster")
            .order_by(TaskQueue.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return {"cluster_task": TaskOut.model_validate(task) if task else None}


@router.get("/cluster/groups")
async def cluster_groups(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """分页返回人脸聚合分组（来自最近一次成功的聚类任务结果）。

    每组返回：组内人脸数 + 代表性人脸（组内 det_score 最高者）的素材信息，
    供分组列表展示缩略图；组内明细分页由 detections 接口提供。

    注意：整组指派后，已确认的人脸会被过滤掉，该组可能变空或变小。
    """
    task = (
        await db.execute(
            select(TaskQueue)
            .where(TaskQueue.type == "face_cluster", TaskQueue.status == "success")
            .order_by(TaskQueue.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if task is None or not task.result:
        return {
            "task_status": None,
            "items": [],
            "total": 0,
            "page": page,
            "size": size,
            "summary": None,
        }
    result = task.result
    groups = result.get("groups") or []

    # 动态过滤：只返回还有未确认人脸的组。保留原始组下标（orig_idx），
    # 供明细分页接口按「最近一次聚类结果的下标」正确解析——此前返回过滤后
    # 序号，一组消失后其余组 group_id 前移，展开时取到已确认（变空）的组。
    filtered_groups: list[tuple[int, dict, int]] = []
    for orig_idx, g in enumerate(groups):
        detection_ids = g.get("detection_ids") or []
        if not detection_ids:
            continue
        # 只保留仍可审核的未匹配人脸（排除已确认/已驳回/垃圾桶素材），
        # 并直接返回这批剩余 ID：前端「全选/整组」不再把已确认记录重复提交。
        remaining = (
            await db.execute(
                select(InspirationFaceDetection.id)
                .join(Inspiration, Inspiration.id == InspirationFaceDetection.inspiration_id)
                .where(
                    InspirationFaceDetection.id.in_(detection_ids),
                    InspirationFaceDetection.matched_blogger_id.is_(None),
                    InspirationFaceDetection.matched_model_id.is_(None),
                    InspirationFaceDetection.match_excluded.is_(False),
                    Inspiration.deleted_at.is_(None),
                )
            )
        ).scalars().all()
        if remaining:
            filtered_groups.append((orig_idx, g, len(remaining)))

    total = len(filtered_groups)
    start = (page - 1) * size
    page_groups = filtered_groups[start : start + size]

    # 每组取「最高置信度人脸」作为代表：批量拉取 det_score / 素材路径
    # 只查询未确认的人脸作为代表
    items: list[dict] = []
    for orig_idx, g, _unmatched_count in page_groups:
        original_ids = g.get("detection_ids") or []
        # 与上面同口径：只取当前仍可审核的 ID（按 det_score 取代表脸）
        remaining_rows = (
            await db.execute(
                select(
                    InspirationFaceDetection.id,
                    InspirationFaceDetection.det_score,
                    InspirationFaceDetection.inspiration_id,
                    Inspiration.file_path,
                    Inspiration.thumbnail_path,
                    Inspiration.media_type,
                )
                .join(Inspiration, Inspiration.id == InspirationFaceDetection.inspiration_id)
                .where(
                    InspirationFaceDetection.id.in_(original_ids),
                    InspirationFaceDetection.matched_blogger_id.is_(None),
                    InspirationFaceDetection.matched_model_id.is_(None),
                    InspirationFaceDetection.match_excluded.is_(False),
                    Inspiration.deleted_at.is_(None),
                )
                .order_by(InspirationFaceDetection.det_score.desc())
            )
        ).all()
        if not remaining_rows:
            continue
        remaining_ids = [r[0] for r in remaining_rows]
        rep_row = remaining_rows[0]
        items.append(
            {
                "group_id": orig_idx,
                "size": len(remaining_rows),
                "detection_ids": remaining_ids,
                "rep_detection_id": rep_row[0],
                "rep_inspiration_id": rep_row[2],
                "rep_file_path": rep_row[3],
                "rep_thumbnail_path": rep_row[4],
                "rep_media_type": rep_row[5],
            }
        )

    return {
        "task_status": task.status,
        "items": items,
        "total": total,
        "page": page,
        "size": size,
        "summary": {
            "total_faces": result.get("total_faces"),
            "method": result.get("method"),
            "group_count": result.get("group_count"),
            "clustered_faces": result.get("clustered_faces"),
            "singletons": result.get("singletons"),
            "threshold": result.get("threshold"),
            "edge_threshold": result.get("edge_threshold"),
            "merge_mean_threshold": result.get("merge_mean_threshold"),
            "rejected_merges": result.get("rejected_merges"),
            "split_groups": result.get("split_groups"),
        },
    }


async def _cluster_group_detection_ids(db: AsyncSession, group_id: int) -> list[int]:
    """取最近一次成功聚类结果里某组的 detection_ids（越界/无结果 404）。"""
    task = (
        await db.execute(
            select(TaskQueue)
            .where(TaskQueue.type == "face_cluster", TaskQueue.status == "success")
            .order_by(TaskQueue.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    groups = (task.result or {}).get("groups") if task and task.result else None
    if not groups or group_id < 0 or group_id >= len(groups):
        raise HTTPException(status_code=404, detail="聚类分组不存在或聚类结果已过期")
    return [int(i) for i in (groups[group_id].get("detection_ids") or [])]


@router.post("/cluster/groups/{group_id}/ignore")
async def cluster_group_ignore(
    group_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """整组忽略：把组内未匹配人脸标记为「不匹配」，永久退出后续匹配。"""
    detection_ids = await _cluster_group_detection_ids(db, group_id)
    if not detection_ids:
        raise HTTPException(status_code=404, detail="该分组没有可忽略的人脸")
    result = await db.execute(
        update(InspirationFaceDetection)
        .where(
            InspirationFaceDetection.id.in_(detection_ids),
            InspirationFaceDetection.matched_blogger_id.is_(None),
            InspirationFaceDetection.matched_model_id.is_(None),
            InspirationFaceDetection.match_excluded.is_(False),
            InspirationFaceDetection.inspiration_id.in_(
                select(Inspiration.id).where(Inspiration.deleted_at.is_(None))
            ),
        )
        .values(match_excluded=True, match_status=None)
    )
    await db.commit()
    return {"group_id": group_id, "ignored": result.rowcount}


@router.post("/cluster/groups/{group_id}/create-person", status_code=201)
async def cluster_group_create_person(
    group_id: int,
    data: FaceClusterCreatePersonIn,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """按聚类分组新建博主，并用组内最高质量的人脸注册（随后整组确认关联）。"""
    from app.models.face import BloggerFaceEmbedding
    from app.models.inspiration import NOT_DELETED, Inspiration
    from app.models.person import InspirationBlogger
    from app.services.blogger_face import register_blogger_face

    detection_ids = await _cluster_group_detection_ids(db, group_id)
    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="人物名称不能为空")
    rows = (
        await db.execute(
            select(
                InspirationFaceDetection.id,
                InspirationFaceDetection.inspiration_id,
                InspirationFaceDetection.det_score,
            )
            .join(Inspiration, Inspiration.id == InspirationFaceDetection.inspiration_id)
            .where(
                InspirationFaceDetection.id.in_(detection_ids),
                InspirationFaceDetection.matched_blogger_id.is_(None),
                InspirationFaceDetection.matched_model_id.is_(None),
                InspirationFaceDetection.match_excluded.is_(False),
                NOT_DELETED,
            )
            .order_by(InspirationFaceDetection.det_score.desc())
        )
    ).all()
    if not rows:
        raise HTTPException(status_code=404, detail="该分组没有可关联的未匹配人脸")

    blogger = Blogger(name=name, platform=data.platform, source="manual")
    db.add(blogger)
    await db.flush()

    # 先把组内素材关联到新人物，注册服务才能按 association 读取图片
    inspiration_ids = list(dict.fromkeys(r[1] for r in rows))
    for iid in inspiration_ids:
        db.add(InspirationBlogger(inspiration_id=iid, blogger_id=blogger.id))
    await db.flush()

    top_ids = list(dict.fromkeys(r[1] for r in rows if r[2] is not None))[:3] or inspiration_ids[:3]
    try:
        # commit=False：把建人、素材关联、注册特征与检测确认收在同一个事务，
        # 避免注册函数内部提前 commit 后，后续确认失败留下半成品人物。
        reg = await register_blogger_face(db, blogger.id, [], top_ids, commit=False)
    except HTTPException:
        await db.rollback()
        raise
    except Exception as exc:  # noqa: BLE001 —— 子服务异常统一转 503
        await db.rollback()
        raise HTTPException(status_code=503, detail=f"新建人物注册失败：{exc}") from exc

    result = await db.execute(
        update(InspirationFaceDetection)
        .where(
            InspirationFaceDetection.id.in_([r[0] for r in rows]),
            InspirationFaceDetection.matched_blogger_id.is_(None),
            InspirationFaceDetection.matched_model_id.is_(None),
            InspirationFaceDetection.match_excluded.is_(False),
        )
        .values(
            matched_blogger_id=blogger.id,
            matched_model_id=None,
            match_status="confirmed",
        )
    )
    if result.rowcount == 0:
        # 并发/重复请求：另一请求已把这组人脸确认走；回滚本次新建的人物与关联。
        await db.rollback()
        raise HTTPException(status_code=409, detail="该分组已被处理，请刷新后重试")
    await db.commit()

    # 注册成功后再确认一次特征确实落库（避免子服务返回但写库失败）
    has_face = (
        await db.execute(
            select(BloggerFaceEmbedding.blogger_id).where(
                BloggerFaceEmbedding.blogger_id == blogger.id
            )
        )
    ).scalar_one_or_none() is not None
    return {
        "blogger_id": blogger.id,
        "name": blogger.name,
        "registered": has_face,
        "face_count": int(reg.get("photos_used") or 0),
        "assigned": result.rowcount,
        "group_id": group_id,
    }


@router.get("/cluster/groups/{group_id}/detections")
async def cluster_group_detections(
    group_id: int,
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """某聚合组的人脸明细分页（含素材路径/缩略图，供展开网格展示与勾选指派）。

    group_id 是组在最近一次聚类结果中的下标（0 起）；通过最近成功任务解析。
    """
    task = (
        await db.execute(
            select(TaskQueue)
            .where(TaskQueue.type == "face_cluster", TaskQueue.status == "success")
            .order_by(TaskQueue.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if task is None or not task.result:
        raise HTTPException(status_code=404, detail="尚未执行人脸聚合聚类")
    groups = task.result.get("groups") or []
    if not 0 <= group_id < len(groups):
        raise HTTPException(status_code=404, detail="聚合组不存在")
    detection_ids = groups[group_id].get("detection_ids") or []
    items, total = await load_group_detections(db, detection_ids, page, size)
    return {
        "group_id": group_id,
        "items": items,
        "total": total,
        "page": page,
        "size": size,
    }
