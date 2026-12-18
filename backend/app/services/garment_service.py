"""服饰鞋履单品提取服务：任务创建、候选读取/确认入库、独立素材库 CRUD。

DB 逻辑集中在本模块（router 不直接 import SQLAlchemy / 模型，守住架构棘轮
``test_router_db_coupling_ratchet`` 基线）。

目录约定（相对 ``settings.storage_root``）：
- ``garment_jobs/<job_id>/``：候选图 ``NN_seed-*.png`` + ``candidates.json``，
  与出图候选区一样是「未确认草稿」；丢弃任务时整目录删除；
- ``garments/<id>.png`` 与 ``garments/thumbs/<id>.jpg``：确认入库后的正式单品图。
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from PIL import Image
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.garment import (
    GARMENT_CATEGORIES,
    GarmentExtractionJob,
    GarmentItem,
)
from app.models.inspiration import AIAnalysisLog, Inspiration
from app.models.person import Blogger, InspirationBlogger
from app.models.task import TaskQueue
from app.services.ai_parser import parse_analysis_response
from app.services.garment_redraw import (
    DEFAULT_SEED_BASE,
    GARMENT_MODEL_KEY,
    GARMENT_NEGATIVE_PROMPT,
    METHOD_REDRAW,
)
from app.utils.time import format_utc

logger = logging.getLogger(__name__)

MAX_ITEMS_PER_JOB = 12
"""单个提取任务最多处理的单品数（与 schema max_length=12 一致）。"""

_THUMB_WIDTH = 400

_JOB_DIR_NAME = "garment_jobs"
_GARMENTS_DIR_NAME = "garments"

"""进程内串行化确认/丢弃操作：防止同一 job 并发确认导致重复入库。"""
_job_lock = asyncio.Lock()


class GarmentError(Exception):
    """服饰单品业务错误（路由层转成 HTTPException）。"""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


# ── 路径与候选元数据 IO ────────────────────────────────────────────────────


def job_dir(job_id: int) -> Path:
    """提取任务候选目录（``storage/garment_jobs/<job_id>``）。"""
    return settings.storage_root / _JOB_DIR_NAME / str(int(job_id))


def garment_image_path(garment_id: int) -> str:
    """正式单品图相对路径（同时写入 DB）。"""
    return f"{_GARMENTS_DIR_NAME}/{int(garment_id)}.png"


def garment_thumb_path(garment_id: int) -> str:
    """正式单品缩略图相对路径（同时写入 DB）。"""
    return f"{_GARMENTS_DIR_NAME}/thumbs/{int(garment_id)}.jpg"


def _meta_path(job_id: int) -> Path:
    return job_dir(job_id) / "candidates.json"


def read_candidates_sync(job_id: int) -> list[dict[str, Any]]:
    """读取候选元数据文件（不存在/损坏返回空列表）。"""
    path = _meta_path(job_id)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("读取单品候选元数据失败 job #%s：%s", job_id, exc)
        return []
    return data if isinstance(data, list) else []


def write_candidates_sync(job_id: int, entries: list[dict[str, Any]]) -> None:
    """原子写入候选元数据（临时文件 + os.replace）。"""
    folder = job_dir(job_id)
    folder.mkdir(parents=True, exist_ok=True)
    path = _meta_path(job_id)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# ── 目标单品解析与类目推断 ─────────────────────────────────────────────────

_CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("dress", ("连衣裙", "旗袍", "背带裙", "吊带裙")),
    ("skirt", ("半身裙", "短裙", "长裙", "百褶裙", "包臀裙", "伞裙", "纱裙", "蓬蓬裙", "裙")),
    ("pants", ("裤",)),
    ("shoes", ("鞋", "靴", "凉鞋", "拖鞋", "乐福", "玛丽珍", "高跟", "帆布", "板鞋", "老爹鞋")),
    ("bag", ("包", "背包", "挎包", "手提包", "托特", "胸包", "腰包")),
    ("outerwear", ("外套", "风衣", "大衣", "夹克", "羽绒", "皮衣", "西装", "棉服", "冲锋衣", "披肩")),
    (
        "accessory",
        (
            "帽",
            "袜",
            "丝巾",
            "围巾",
            "领带",
            "领结",
            "墨镜",
            "眼镜",
            "项链",
            "耳环",
            "手链",
            "手表",
            "腰带",
            "皮带",
            "手套",
            "发饰",
            "头饰",
            "胸针",
            "配饰",
        ),
    ),
    (
        "upper",
        (
            "上衣",
            "衬衫",
            "T恤",
            "t恤",
            "针织",
            "开衫",
            "卫衣",
            "背心",
            "吊带",
            "马甲",
            "毛衣",
            "水手服",
            "制服",
        ),
    ),
]


def infer_category(name: str) -> str:
    """按单品名关键词推断规范类目（用户/前端可在确认入库时覆盖）。"""
    text = (name or "").strip()
    for category, keywords in _CATEGORY_RULES:
        if any(k in text for k in keywords):
            return category
    return "other"


def _as_text(value: Any, limit: int) -> str:
    return str(value if value is not None else "").strip()[:limit]


def _normalize_item(raw: Any) -> dict[str, Any] | None:
    """把 dict / Pydantic 对象统一成内部单品 dict；名称为空返回 None。"""
    if isinstance(raw, dict):
        data = raw
    else:
        data = {
            "name": getattr(raw, "name", None),
            "category": getattr(raw, "category", None),
            "color": getattr(raw, "color", None),
            "features": getattr(raw, "features", None),
        }
    name = _as_text(data.get("name"), 128)
    if not name:
        return None
    category_raw = _as_text(data.get("category"), 16)
    category = category_raw if category_raw in GARMENT_CATEGORIES else infer_category(name)
    features_raw = data.get("features") or []
    if isinstance(features_raw, str):
        features_raw = [features_raw]
    features: list[str] = []
    if isinstance(features_raw, Iterable):
        for f in list(features_raw)[:8]:
            text = _as_text(f, 32)
            if text and text not in features:
                features.append(text)
    return {
        "name": name,
        "category": category,
        "color": _as_text(data.get("color"), 32),
        "features": features,
    }


def normalize_items(raw_items: Iterable[Any]) -> list[dict[str, Any]]:
    """规范化目标单品清单并截断到单任务上限。"""
    items: list[dict[str, Any]] = []
    for raw in raw_items:
        item = _normalize_item(raw)
        if item is not None:
            items.append(item)
        if len(items) >= MAX_ITEMS_PER_JOB:
            break
    return items


async def resolve_target_items(db: AsyncSession, inspiration_id: str) -> list[dict[str, Any]]:
    """从素材最新一次成功的 AI 分析日志 ``raw_response.items`` 解析目标单品。

    Raises:
        GarmentError: 没有成功分析日志 / items 为空。
    """
    # raw_response 是 deferred 大字段：直接查列，避免异步会话里触发同步懒加载
    raw_response = (
        await db.execute(
            select(AIAnalysisLog.raw_response)
            .where(
                AIAnalysisLog.inspiration_id == inspiration_id,
                or_(AIAnalysisLog.log_type.is_(None), AIAnalysisLog.log_type == "analysis"),
                or_(AIAnalysisLog.error.is_(None), AIAnalysisLog.error == ""),
                AIAnalysisLog.raw_response.isnot(None),
                AIAnalysisLog.raw_response != "",
            )
            .order_by(AIAnalysisLog.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if not raw_response:
        raise GarmentError(
            "该素材还没有成功的 AI 分析记录，请先对它做一次 AI 分析后再提取单品",
            status_code=400,
        )
    data = parse_analysis_response(raw_response)
    raw_items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(raw_items, list) or not raw_items:
        raise GarmentError(
            "该素材的 AI 分析结果里没有可提取的单品（items 为空），可先重新分析或手动指定单品",
            status_code=400,
        )
    parsed: list[Any] = []
    for row in raw_items:
        if isinstance(row, dict):
            parsed.append(
                {
                    "name": row.get("type") or row.get("name"),
                    "color": row.get("color"),
                    "features": row.get("features"),
                }
            )
        elif isinstance(row, str) and row.strip():
            parsed.append({"name": row.strip()})
    items = normalize_items(parsed)
    if not items:
        raise GarmentError(
            "该素材的 AI 分析结果里没有可提取的单品（items 为空），可先重新分析或手动指定单品",
            status_code=400,
        )
    return items


async def _resolve_blogger_id(db: AsyncSession, inspiration_id: str) -> int | None:
    """取素材关联的博主（多博主时取置信度最高者）；未绑定返回 None。"""
    row = (
        await db.execute(
            select(InspirationBlogger.blogger_id)
            .where(InspirationBlogger.inspiration_id == inspiration_id)
            .order_by(
                func.coalesce(InspirationBlogger.confidence, 0).desc(),
                InspirationBlogger.blogger_id.asc(),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    return int(row) if row is not None else None


# ── 提取任务 ────────────────────────────────────────────────────────────────


async def create_extraction_job(
    db: AsyncSession, inspiration_id: str, raw_items: Iterable[Any] | None = None
) -> dict[str, Any]:
    """校验素材并创建提取任务。

    范围口径：仅图片素材、且必须已关联穿搭博主（来源 = 博主穿搭素材）。
    「判重 + 建 job/task」在进程内锁中串行，避免同素材并发请求创建两个任务。
    """
    iid = (inspiration_id or "").strip()
    if not iid:
        raise GarmentError("请提供素材 ID", status_code=400)
    async with _job_lock:
        inspiration = await db.get(Inspiration, iid)
        if inspiration is None or inspiration.deleted_at is not None:
            raise GarmentError("素材不存在或已删除", status_code=404)
        if inspiration.media_type != "image":
            raise GarmentError("当前仅支持从图片素材提取服饰单品（视频暂不支持）", status_code=400)
        blogger_id = await _resolve_blogger_id(db, iid)
        if blogger_id is None:
            raise GarmentError("该素材未关联穿搭博主，当前仅支持从博主穿搭素材中提取单品", status_code=400)

        # 先把「任务已在队列侧取消/失败但 job 行仍是 pending/running」的陈旧记录对账，
        # 否则用户在任务管理取消后重新提取会被误判为「已有进行中任务」。
        candidate_jobs = (
            (
                await db.execute(
                    select(GarmentExtractionJob)
                    .where(
                        GarmentExtractionJob.inspiration_id == iid,
                        GarmentExtractionJob.status.in_(("pending", "running")),
                    )
                    .order_by(GarmentExtractionJob.id.desc())
                )
            )
            .scalars()
            .all()
        )
        changed = False
        for old_job in candidate_jobs:
            changed = await _sync_job_from_task(db, old_job) or changed
        if changed:
            await db.commit()
        if any(j.status in ("pending", "running") for j in candidate_jobs):
            raise GarmentError("该素材已有进行中的单品提取任务，请等待完成或取消后再试", status_code=409)

        if raw_items:
            items = normalize_items(raw_items)
            if not items:
                raise GarmentError("目标单品清单为空，请至少提供一个单品", status_code=400)
        else:
            items = await resolve_target_items(db, iid)

        params = {
            "items": items,
            "seed_base": DEFAULT_SEED_BASE,
            "negative": GARMENT_NEGATIVE_PROMPT,
        }
        job = GarmentExtractionJob(
            inspiration_id=iid,
            blogger_id=blogger_id,
            status="pending",
            method=METHOD_REDRAW,
            model_key=GARMENT_MODEL_KEY,
            total_items=len(items),
            done_items=0,
            params_json=json.dumps(params, ensure_ascii=False),
        )
        db.add(job)
        await db.flush()

        from app.services.task_runner import create_garment_extract_task

        try:
            task = await create_garment_extract_task(db, job, len(items))
        except Exception:
            await db.rollback()
            raise
        return {
            "job_id": job.id,
            "task_id": task.id,
            "item_count": len(items),
            "message": f"已创建单品提取任务 #{task.id}（共 {len(items)} 个单品）",
        }


def _candidate_urls(job_id: int, filename: str) -> tuple[str, str]:
    base = f"/api/garments/extraction-jobs/{int(job_id)}/candidates/{filename}"
    return base, f"{base}?w={_THUMB_WIDTH}"


async def _effective_job_state(db: AsyncSession, job: GarmentExtractionJob) -> tuple[str, str | None]:
    """计算 job 的有效状态（不写库）。

    排队中的任务可能已在任务管理页被取消/失败，而 worker 尚未/无法回写 job 行；
    GET 接口按任务侧真实状态返回，写操作（如重新创建任务）再调用
    :func:`_sync_job_from_task` 把结果落库。
    """
    status, error = job.status, job.error
    if status not in ("pending", "running") or not job.task_id:
        return status, error
    task = await db.get(TaskQueue, job.task_id)
    if task is None:
        return status, error
    if task.status == "cancelled":
        return "cancelled", error or "已取消"
    if task.status == "failed":
        return "failed", error or task.error or "单品提取失败"
    return status, error


async def _sync_job_from_task(db: AsyncSession, job: GarmentExtractionJob) -> bool:
    """任务侧已终态时把 job 行写成终态（不 commit，由调用方统一提交）。"""
    status, error = await _effective_job_state(db, job)
    if status == job.status and error == job.error:
        return False
    job.status = status
    job.error = error
    return True


async def get_extraction_job_payload(db: AsyncSession, job_id: int) -> dict[str, Any]:
    """提取任务详情 + 候选清单（供轮询与候选确认弹窗）。"""
    job = await db.get(GarmentExtractionJob, job_id)
    if job is None:
        raise GarmentError("单品提取任务不存在", status_code=404)
    effective_status, effective_error = await _effective_job_state(db, job)
    entries = await asyncio.to_thread(read_candidates_sync, job.id)
    candidates: list[dict[str, Any]] = []
    for e in entries:
        filename = str(e.get("filename") or "")
        status = str(e.get("status") or "error")
        url, thumb_url = _candidate_urls(job.id, filename) if status == "ok" and filename else ("", "")
        features = e.get("features") or []
        candidates.append(
            {
                "filename": filename,
                "url": url,
                "thumb_url": thumb_url,
                "name": str(e.get("name") or ""),
                "category": str(e.get("category") or "other"),
                "color": str(e.get("color") or ""),
                "features": [str(x) for x in features] if isinstance(features, list) else [],
                "status": status,
                "error": e.get("error"),
                "confirmed": bool(e.get("confirmed")),
                "garment_id": e.get("garment_id"),
            }
        )

    source_file_path = source_thumbnail_path = None
    if job.inspiration_id:
        insp = await db.get(Inspiration, job.inspiration_id)
        if insp is not None:
            source_file_path = insp.file_path
            source_thumbnail_path = insp.thumbnail_path
    blogger_name = None
    if job.blogger_id:
        blogger = await db.get(Blogger, job.blogger_id)
        if blogger is not None:
            blogger_name = blogger.name
    return {
        "id": job.id,
        "status": effective_status,
        "inspiration_id": job.inspiration_id,
        "blogger_id": job.blogger_id,
        "total_items": job.total_items,
        "done_items": job.done_items,
        "error": effective_error,
        "method": job.method,
        "model_key": job.model_key,
        "candidates": candidates,
        "source_file_path": source_file_path,
        "source_thumbnail_path": source_thumbnail_path,
        "source_blogger_name": blogger_name,
        "created_at": format_utc(job.created_at),
        "updated_at": format_utc(job.updated_at),
    }


async def get_latest_active_job_payload(db: AsyncSession, inspiration_id: str) -> dict[str, Any]:
    """返回某素材最近一个**有效**进行中（pending/running）的提取任务；没有则 404。

    已在队列侧取消/失败、仅 job 行尚未对账的陈旧记录不算进行中（GET 不写库）。
    """
    jobs = (
        (
            await db.execute(
                select(GarmentExtractionJob)
                .where(
                    GarmentExtractionJob.inspiration_id == inspiration_id.strip(),
                    GarmentExtractionJob.status.in_(("pending", "running")),
                )
                .order_by(GarmentExtractionJob.id.desc())
            )
        )
        .scalars()
        .all()
    )
    for job in jobs:
        status, _error = await _effective_job_state(db, job)
        if status in ("pending", "running"):
            return await get_extraction_job_payload(db, job.id)
    raise GarmentError("没有进行中的单品提取任务", status_code=404)


def candidate_file_path(job_id: int, filename: str) -> Path:
    """校验并返回候选图路径（防目录穿越）。"""
    safe_name = Path(filename).name
    if safe_name != filename or not safe_name.endswith(".png"):
        raise GarmentError("非法的候选文件名", status_code=400)
    root = (settings.storage_root / _JOB_DIR_NAME / str(int(job_id))).resolve()
    path = (root / safe_name).resolve()
    if not path.is_relative_to(root):
        raise GarmentError("非法的候选文件名", status_code=400)
    if not path.exists() or not path.is_file():
        raise GarmentError("候选图不存在", status_code=404)
    return path


async def _make_thumb(src: Path, dst: Path, width: int = _THUMB_WIDTH) -> None:
    """生成 JPEG 缩略图（放线程池调用）。"""

    def _sync() -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(src) as image:
            rgb = image.convert("RGB")
            rgb.thumbnail((width, width))
            rgb.save(dst, "JPEG", quality=85, optimize=True)

    await asyncio.to_thread(_sync)


async def confirm_candidates(db: AsyncSession, job_id: int, selections: Iterable[Any]) -> dict[str, Any]:
    """把选中的候选图复制入独立素材库（garment_items）。

    - 仅允许确认候选状态为 ok 且文件存在的条目；
    - 已确认过的候选幂等跳过（返回已有 garment id，不重复建行）；
    - 支持逐项覆盖名称/类目/颜色。
    """
    sel_list = list(selections)
    if not sel_list:
        raise GarmentError("请至少选择一个候选单品", status_code=400)
    async with _job_lock:
        job = await db.get(GarmentExtractionJob, job_id)
        if job is None:
            raise GarmentError("单品提取任务不存在", status_code=404)
        if job.status != "done":
            raise GarmentError("提取任务尚未完成（或已失败），暂不能确认入库", status_code=400)
        entries = await asyncio.to_thread(read_candidates_sync, job_id)
        by_name = {str(e.get("filename") or ""): e for e in entries}
        folder = job_dir(job_id)

        created_files: list[Path] = []
        garment_ids: list[int] = []
        seen_names: set[str] = set()
        try:
            for sel in sel_list:
                if isinstance(sel, dict):
                    filename = _as_text(sel.get("filename"), 128)
                    override_name = _as_text(sel.get("name"), 128)
                    override_category = _as_text(sel.get("category"), 16)
                    override_color = sel.get("color")
                else:
                    filename = _as_text(getattr(sel, "filename", None), 128)
                    override_name = _as_text(getattr(sel, "name", None), 128)
                    override_category = _as_text(getattr(sel, "category", None), 16)
                    override_color = getattr(sel, "color", None)
                if filename in seen_names:
                    raise GarmentError(f"候选文件名重复：{filename}", status_code=400)
                seen_names.add(filename)
                entry = by_name.get(filename)
                if entry is None:
                    raise GarmentError(f"候选不存在：{filename}", status_code=400)
                if str(entry.get("status")) != "ok":
                    raise GarmentError(f"候选生成失败，不能入库：{filename}", status_code=400)
                if entry.get("garment_id"):
                    existing = await db.get(GarmentItem, int(entry["garment_id"]))
                    if existing is not None:
                        garment_ids.append(existing.id)
                        continue
                    entry["garment_id"] = None
                    entry["confirmed"] = False
                source = folder / filename
                if not source.exists():
                    raise GarmentError(f"候选图文件缺失：{filename}", status_code=400)

                name = override_name or str(entry.get("name") or "").strip()
                if not name:
                    raise GarmentError("单品名称不能为空", status_code=400)
                category = override_category or str(entry.get("category") or "other")
                if category not in GARMENT_CATEGORIES:
                    raise GarmentError(f"未知单品类目：{category}", status_code=400)
                color = (
                    _as_text(override_color, 32)
                    if override_color is not None
                    else str(entry.get("color") or "")
                )

                item = GarmentItem(
                    name=name[:128],
                    category=category,
                    color=color[:32],
                    source_inspiration_id=job.inspiration_id,
                    source_blogger_id=job.blogger_id,
                    extraction_job_id=job.id,
                    extraction_method=job.method,
                    image_path="",
                    thumb_path=None,
                )
                db.add(item)
                await db.flush()
                gid = item.id
                image_rel = garment_image_path(gid)
                thumb_rel = garment_thumb_path(gid)
                target = settings.storage_root / image_rel
                thumb_target = settings.storage_root / thumb_rel
                await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
                await asyncio.to_thread(shutil.copyfile, source, target)
                created_files.append(target)
                await _make_thumb(target, thumb_target)
                created_files.append(thumb_target)
                item.image_path = image_rel
                item.thumb_path = thumb_rel
                entry["confirmed"] = True
                entry["garment_id"] = gid
                garment_ids.append(gid)

            # 确认即结单：未勾选的 ok 候选按弹窗提示「随任务丢弃」——删文件并从候选清单移除；
            # 已确认条目保留（幂等重确认用）、失败条目保留（供排查/重试）。
            kept_entries: list[dict[str, Any]] = []
            for entry_item in entries:
                if entry_item.get("confirmed"):
                    kept_entries.append(entry_item)
                    continue
                if str(entry_item.get("status")) == "ok":
                    fname = str(entry_item.get("filename") or "")
                    if fname:
                        try:
                            await asyncio.to_thread((folder / fname).unlink, True)
                        except OSError as exc:
                            logger.warning("清理未入库候选文件失败（忽略）：%s（%s）", fname, exc)
                    continue
                kept_entries.append(entry_item)
            entries = kept_entries
            await asyncio.to_thread(write_candidates_sync, job_id, entries)
            await db.commit()
        except Exception:
            await db.rollback()
            for path in created_files:
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    logger.debug("清理入库失败后的残留文件忽略：%s（%s）", path, exc)
            raise
        # 提交成功后再清掉已确认候选的候选图（正式图已复制到 garments/，候选清单只留
        # 元数据用于幂等与追溯）；避免任务目录长期保留重复图片占用存储。
        for entry_item in entries:
            if not entry_item.get("confirmed"):
                continue
            fname = str(entry_item.get("filename") or "")
            if not fname:
                continue
            try:
                await asyncio.to_thread((folder / fname).unlink, True)
            except OSError as exc:
                logger.warning("清理已确认候选文件失败（忽略）：%s（%s）", fname, exc)
        return {
            "garment_ids": garment_ids,
            "count": len(garment_ids),
            "message": f"已入库 {len(garment_ids)} 件单品",
        }


async def discard_job(db: AsyncSession, job_id: int) -> dict[str, Any]:
    """丢弃提取任务：删除候选目录与任务记录（已入库单品不受影响）。"""
    async with _job_lock:
        job = await db.get(GarmentExtractionJob, job_id)
        if job is None:
            raise GarmentError("单品提取任务不存在", status_code=404)
        if job.status == "running":
            raise GarmentError("提取任务正在执行，请先在任务管理取消，待停止后再丢弃", status_code=400)
        if job.task_id:
            task = await db.get(TaskQueue, job.task_id)
            if task is not None and task.status in ("pending", "running"):
                raise GarmentError(
                    "提取任务尚未停止（排队中/执行中），请先在任务管理取消后再丢弃",
                    status_code=400,
                )
        folder = job_dir(job_id)
        if folder.exists():
            root = (settings.storage_root / _JOB_DIR_NAME).resolve()
            if folder.resolve().is_relative_to(root):
                await asyncio.to_thread(shutil.rmtree, folder, True)
        await db.execute(
            update(GarmentItem).where(GarmentItem.extraction_job_id == job_id).values(extraction_job_id=None)
        )
        await db.delete(job)
        await db.commit()
        return {"message": "已丢弃候选", "deleted_job_id": job_id}


# ── 独立单品素材库 CRUD ────────────────────────────────────────────────────


def _garment_payload(row: Any) -> dict[str, Any]:
    """(GarmentItem, blogger_name, source_thumbnail_path, source_file_path) → dict。"""
    item, blogger_name, source_thumb, source_file = row
    return {
        "id": item.id,
        "name": item.name,
        "category": item.category,
        "color": item.color or "",
        "image_path": item.image_path,
        "thumb_path": item.thumb_path,
        "source_inspiration_id": item.source_inspiration_id,
        "source_blogger_id": item.source_blogger_id,
        "source_blogger_name": blogger_name,
        "source_thumbnail_path": source_thumb,
        "source_file_path": source_file,
        "extraction_job_id": item.extraction_job_id,
        "extraction_method": item.extraction_method,
        "created_at": format_utc(item.created_at),
        "updated_at": format_utc(item.updated_at),
    }


def _garment_select() -> Any:
    return (
        select(
            GarmentItem,
            Blogger.name,
            Inspiration.thumbnail_path,
            Inspiration.file_path,
        )
        .outerjoin(Blogger, GarmentItem.source_blogger_id == Blogger.id)
        .outerjoin(Inspiration, GarmentItem.source_inspiration_id == Inspiration.id)
    )


async def list_garments(
    db: AsyncSession,
    *,
    page: int,
    size: int,
    category: str | None = None,
    blogger_id: int | None = None,
    source_inspiration_id: str | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    """分页列出正式单品素材（支持按类目/来源博主/来源素材/名称筛选）。"""
    conditions: list[Any] = []
    if category:
        if category not in GARMENT_CATEGORIES:
            raise GarmentError(f"未知单品类目：{category}", status_code=400)
        conditions.append(GarmentItem.category == category)
    if blogger_id is not None:
        conditions.append(GarmentItem.source_blogger_id == blogger_id)
    if source_inspiration_id:
        conditions.append(GarmentItem.source_inspiration_id == source_inspiration_id.strip())
    if q and q.strip():
        conditions.append(GarmentItem.name.contains(q.strip()))

    count_stmt = select(func.count()).select_from(GarmentItem)
    if conditions:
        count_stmt = count_stmt.where(*conditions)
    total = int((await db.execute(count_stmt)).scalar() or 0)

    stmt = _garment_select()
    if conditions:
        stmt = stmt.where(*conditions)
    stmt = stmt.order_by(GarmentItem.id.desc()).offset((page - 1) * size).limit(size)
    rows = (await db.execute(stmt)).all()
    return {
        "items": [_garment_payload(row) for row in rows],
        "total": total,
        "page": page,
        "size": size,
    }


async def get_garment_payload(db: AsyncSession, garment_id: int) -> dict[str, Any]:
    """单个单品详情。"""
    row = (await db.execute(_garment_select().where(GarmentItem.id == garment_id))).first()
    if row is None:
        raise GarmentError("单品素材不存在", status_code=404)
    return _garment_payload(row)


async def update_garment(db: AsyncSession, garment_id: int, updates: dict[str, Any]) -> dict[str, Any]:
    """修改单品的名称/类目/颜色。"""
    if not updates:
        raise GarmentError("请提供要修改的字段", status_code=400)
    item = await db.get(GarmentItem, garment_id)
    if item is None:
        raise GarmentError("单品素材不存在", status_code=404)
    if "name" in updates:
        name = _as_text(updates.get("name"), 128)
        if not name:
            raise GarmentError("单品名称不能为空", status_code=400)
        item.name = name
    if "category" in updates:
        category = _as_text(updates.get("category"), 16)
        if category not in GARMENT_CATEGORIES:
            raise GarmentError(f"未知单品类目：{category}", status_code=400)
        item.category = category
    if "color" in updates:
        item.color = _as_text(updates.get("color"), 32)
    await db.commit()
    return await get_garment_payload(db, garment_id)


async def delete_garment(db: AsyncSession, garment_id: int) -> dict[str, Any]:
    """物理删除单品素材（DB 行 + 成品图/缩略图文件）。"""
    item = await db.get(GarmentItem, garment_id)
    if item is None:
        raise GarmentError("单品素材不存在", status_code=404)
    root = settings.storage_root.resolve()
    for rel in (item.image_path, item.thumb_path):
        if not rel:
            continue
        path = (settings.storage_root / rel).resolve()
        try:
            if not path.is_relative_to(root):
                logger.warning("删除单品文件时发现越界路径，已跳过：%s", rel)
                continue
        except (ValueError, OSError) as exc:
            logger.debug("删除单品文件时路径解析异常（忽略）：%s（%s）", rel, exc)
            continue
        try:
            await asyncio.to_thread(path.unlink, True)
        except OSError as exc:
            logger.warning("删除单品文件失败（忽略）：%s → %s", path, exc)
    await db.delete(item)
    await db.commit()
    return {"message": "单品已删除", "deleted_id": garment_id}
