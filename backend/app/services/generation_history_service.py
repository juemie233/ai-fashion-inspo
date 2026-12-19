"""出图历史与批次查询服务：列表/筛选、元数据更新、导出、统计、启动对账。

从 ``generation_service.py`` 拆出；仅依赖 GenerationRun/Inspiration 与任务表，
保留原模块的函数与常量兼容导出。
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.generation import GenerationRun
from app.models.inspiration import Inspiration
from app.models.task import TaskQueue
from app.services.generation_budget import _params_of
from app.utils.time import format_utc, utcnow

logger = logging.getLogger(__name__)

CANDIDATE_SUFFIX = ".png"

LIST_CANDIDATES_LIMIT = 4

GROUP_CANDIDATES_LIMIT = 8

THUMB_WIDTH = 256

TERMINAL_STATUSES = ("done", "failed", "cancelled")

EXPORT_MAX_ROWS = 5000

EXPORT_COLUMNS = (
    "id",
    "created_at",
    "status",
    "kind",
    "model_key",
    "total",
    "done",
    "failed",
    "imported_count",
    "favorite",
    "title",
    "prompt",
    "negative",
    "error",
    # 换姿势批次：导出里带上姿势 id，方便事后按姿势筛选/复现（一键出图几百批时尤其需要）
    "pose_id",
)


def _merged_run_status(runs: list[GenerationRun]) -> str:
    """多姿态组的聚合状态：有在跑的就显示在跑，全失败/全取消才显示对应终态。"""
    statuses = [run.status for run in runs]
    for active in ("running", "waiting_vram", "queued"):
        if active in statuses:
            return active
    if statuses and all(status == "failed" for status in statuses):
        return "failed"
    if statuses and all(status == "cancelled" for status in statuses):
        return "cancelled"
    return "done"


def ensure_thumbnail(source: Path, width: int = THUMB_WIDTH) -> Path | None:
    """返回候选图的缩略图路径（存在则直接复用；不存在则生成）。

    同步函数（Pillow 解码 + 编码），调用方用 ``asyncio.to_thread`` 包起来。

    缓存失效判据是 **mtime 比较**：候选图文件被重生成时（同文件名换内容）mtime 会变，
    缩略图自动重建，不需要额外的版本号。

    Args:
        source: 原图路径（PNG）。
        width: 目标宽度（等比缩放，最长边不超过它）。

    Returns:
        缩略图路径；Pillow 解不开（文件损坏/不是图片）时返回 None，由调用方退回原图。
    """
    from PIL import Image  # 延迟导入：列表/创建批次等热路径不需要 Pillow

    thumb_dir = source.parent / ".thumbs"
    target = thumb_dir / f"{source.stem}_w{width}.jpg"
    try:
        if target.exists() and target.stat().st_mtime >= source.stat().st_mtime:
            return target
        thumb_dir.mkdir(parents=True, exist_ok=True)
        with Image.open(source) as image:
            rgb = image.convert("RGB")
            rgb.thumbnail((width, width))
            # quality=82：256px 缩略图约 20 KB，肉眼与 UI 用途足够
            rgb.save(target, "JPEG", quality=82, optimize=True)
        return target
    except Exception as exc:  # noqa: BLE001 —— 缩略图失败不能影响看图，退回原图
        logger.warning(f"生成缩略图失败（退回原图）：{source} → {exc}")
        return None


def _list_candidates(folder: Path) -> tuple[bool, list[str]]:
    """列出批次目录里的候选图文件名，并回报目录是否存在。

    为什么要回报「存在」：只凭「没文件」判断「图已清理」会冤枉排队中/生成中的批次
    （目录还没建或还没出图）。纯同步 IO，调用方放线程池。

    Returns:
        (目录是否存在, 候选图文件名列表（按名排序，不含 .thumbs 子目录）)。
    """
    if not folder.is_dir():
        return False, []
    return True, sorted(p.name for p in folder.glob(f"*{CANDIDATE_SUFFIX}"))


def thumb_url(run_id: int, filename: str) -> str:
    """候选图的缩略图地址（走同一个文件接口，加 w 参数触发缩略图）。"""
    return f"/api/generate/runs/{run_id}/candidates/{filename}?w={THUMB_WIDTH}"


def _serialize_run(
    run: GenerationRun,
    *,
    candidates: list[str],
    imported_count: int,
    folder_exists: bool,
    candidate_total: int | None = None,
) -> dict:
    """把一行批次序列化成列表项（保留原有字段，另加 P0 三件套）。"""
    params = _params_of(run)
    # prompt / negative 已单独返回，params 里的副本不再重复（列表最多 100 条）
    params.pop("prompt", None)
    params.pop("negative", None)
    return {
        "id": run.id,
        "kind": run.kind,
        "status": run.status,
        "prompt": run.prompt,
        "negative": run.negative,
        "params": params,
        "model_key": run.model_key,
        "workflow_name": run.workflow_name,
        "total": run.total,
        "done": run.done,
        "failed": run.failed,
        "error": run.error,
        "created_at": format_utc(run.created_at),
        "updated_at": format_utc(run.updated_at),
        # ── 列表增强（P0 A1）：缩略图条 + 已入库张数 + 目录是否还在 ──
        "candidates": [{"filename": name, "thumb_url": thumb_url(run.id, name)} for name in candidates],
        # 候选图总数（candidates 最多带 LIST_CANDIDATES_LIMIT 张缩略图）
        "candidate_total": (candidate_total if candidate_total is not None else len(candidates)),
        "imported_count": imported_count,
        # ── 多姿态分组（2026-11-03）：group_id 为空即单批次 ──
        # 组内每个条目仍保留自己的 id（代表批次 = 组内最新批次，操作以它为准）；
        # run_ids 供前端展开时逐批拉详情、入库/删除时逐批调用接口。
        "group_id": run.group_id,
        "run_ids": [run.id],
        # 终态 + 目录不在 = 真被清理过；排队/生成中目录还没建，不能显示「图已清理」
        "files_missing": (not folder_exists) and run.status in TERMINAL_STATUSES,
        # ── 用户标注与保留期（P1）──
        "favorite": bool(run.favorite),
        "title": run.title,
        "note": run.note,
        # 保留期截止时间：收藏批次不清理，给 None（前端显示「已收藏，不自动清理」）
        "expires_at": None
        if run.favorite
        else format_utc(run.created_at + timedelta(days=settings.image_gen_keep_candidates_days)),
    }


async def _imported_counts(db: AsyncSession, run_ids: list[int]) -> dict[int, int]:
    """按批次统计已入库素材数（一条聚合 SQL；列表**不**逐文件算哈希）。"""
    if not run_ids:
        return {}
    rows = await db.execute(
        select(Inspiration.generation_run_id, func.count())
        .where(
            Inspiration.generation_run_id.in_(run_ids),
            Inspiration.deleted_at.is_(None),
        )
        .group_by(Inspiration.generation_run_id)
    )
    return {int(run_id): int(count) for run_id, count in rows.all()}


def _apply_run_filters(stmt, filters: dict):
    """把筛选条件翻译成 where 子句（列表与计数共用，避免两边口径漂移）。"""
    if filters.get("kind"):
        stmt = stmt.where(GenerationRun.kind == filters["kind"])
    if filters.get("model_key"):
        stmt = stmt.where(GenerationRun.model_key == filters["model_key"])
    if filters.get("status"):
        stmt = stmt.where(GenerationRun.status == filters["status"])
    if filters.get("q"):
        # 关键字同时匹配描述与负面词：用户记不清写在哪一边
        like = f"%{filters['q']}%"
        stmt = stmt.where(or_(GenerationRun.prompt.like(like), GenerationRun.negative.like(like)))
    if filters.get("reference_id"):
        # reference_ids 是 JSON 数组字符串；用带引号的 LIKE 命中完整 id，避免前缀误伤
        stmt = stmt.where(GenerationRun.reference_ids.like(f'%"{filters["reference_id"]}"%'))
    if filters.get("since"):
        stmt = stmt.where(GenerationRun.created_at >= filters["since"])
    if filters.get("until"):
        stmt = stmt.where(GenerationRun.created_at < filters["until"])
    if filters.get("favorite") is not None:
        stmt = stmt.where(GenerationRun.favorite == filters["favorite"])
    if filters.get("has_imported") is not None:
        imported_subq = select(Inspiration.generation_run_id).where(
            Inspiration.generation_run_id.is_not(None),
            Inspiration.deleted_at.is_(None),
        )
        if filters["has_imported"]:
            stmt = stmt.where(GenerationRun.id.in_(imported_subq))
        else:
            stmt = stmt.where(GenerationRun.id.not_in(imported_subq))
    return stmt


def _run_dir(run: GenerationRun) -> Path:
    return settings.storage_root / run.batch_dir


async def list_runs(
    db: AsyncSession,
    *,
    page: int = 1,
    size: int = 20,
    kind: str | None = None,
    model_key: str | None = None,
    status: str | None = None,
    has_imported: bool | None = None,
    q: str | None = None,
    reference_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    favorite: bool | None = None,
) -> dict:
    """生成历史（分页 + 筛选），供出图页历史区使用。

    为什么不用旧的 ``recent_runs`` 直接改成带参：它是「最近 N 条」的语义，仍有调用方；
    这里返回 ``{items, total, page, size}``，前端据此做服务端分页。

    Args:
        page: 页码（从 1 开始）。
        size: 每页条数。
        kind: t2i / i2i。
        model_key: 档位 key。
        status: 批次状态。
        has_imported: True 只看有入库的批次；False 只看没入库的。
        q: 关键字（匹配描述或负面词）。
        reference_id: 参考素材 id（精确命中 JSON 数组里的那一项）。
        since / until: 创建时间区间（左闭右开）。

    Returns:
        ``{"items": [...], "total": n, "page": p, "size": s}``；items 每项含
        ``candidates``（最多 4 张 + 缩略图地址）、``imported_count``、``files_missing``。
    """
    filters = {
        "kind": kind,
        "model_key": model_key,
        "status": status,
        "has_imported": has_imported,
        "q": (q or "").strip() or None,
        "reference_id": (reference_id or "").strip() or None,
        "since": since,
        "until": until,
        "favorite": favorite,
    }

    base = _apply_run_filters(select(GenerationRun), filters)
    page = max(1, page)
    size = max(1, size)

    # ── 多姿态分组分页（2026-11-03）──
    # group_id 非空的批次属于同一次「多姿态提交」，历史里合并成一行；
    # group_id 为空的是单批次，各自独立成行。两类分别查询/计数后在内存里
    # 按创建时间合并排序再切页（组数不会大到需要 SQL 窗口函数）。
    group_query = (
        base.with_only_columns(
            GenerationRun.group_id.label("gid"),
            func.max(GenerationRun.created_at).label("sort_at"),
            func.max(GenerationRun.id).label("sort_id"),
        )
        .where(GenerationRun.group_id.is_not(None))
        .group_by(GenerationRun.group_id)
        .order_by(
            func.max(GenerationRun.created_at).desc(),
            func.max(GenerationRun.id).desc(),
        )
    )
    single_query = (
        base.with_only_columns(
            GenerationRun.id.label("rid"),
            GenerationRun.created_at.label("sort_at"),
        )
        .where(GenerationRun.group_id.is_(None))
        .order_by(GenerationRun.created_at.desc(), GenerationRun.id.desc())
    )
    group_total = int(
        (await db.execute(select(func.count()).select_from(group_query.subquery()))).scalar() or 0
    )
    single_total = int(
        (await db.execute(select(func.count()).select_from(single_query.subquery()))).scalar() or 0
    )
    total = group_total + single_total

    # 分别多取到当前页末尾，再统一排序/切页：组与单批次的排序键都是
    # (created_at, id)，放在一起排才能保证「最新在前」。
    need = (page - 1) * size + size
    entries: list[tuple[str, int | str, datetime, int]] = []
    if group_total:
        for gid, sort_at, sort_id in (await db.execute(group_query.limit(need))).all():
            entries.append(("group", gid, sort_at, sort_id))
    if single_total:
        for rid, sort_at in (await db.execute(single_query.limit(need))).all():
            entries.append(("single", rid, sort_at, rid))
    entries.sort(key=lambda item: (item[2], item[3]), reverse=True)
    page_entries = entries[(page - 1) * size : page * size]

    group_ids = [str(key) for kind, key, *_ in page_entries if kind == "group"]
    single_ids = [int(key) for kind, key, *_ in page_entries if kind == "single"]

    # 组内批次一次取回（**不加筛选**）：组里只要有一批命中筛选，整组都该完整展示，
    # 否则用户会看到「10 个姿态只显示 2 张」这种被筛选条件截断的假象。
    runs: list[GenerationRun] = []
    if group_ids:
        runs.extend(
            (await db.execute(select(GenerationRun).where(GenerationRun.group_id.in_(group_ids))))
            .scalars()
            .all()
        )
    if single_ids:
        runs.extend(
            (await db.execute(select(GenerationRun).where(GenerationRun.id.in_(single_ids)))).scalars().all()
        )
    groups: dict[tuple[str, int | str], list[GenerationRun]] = {}
    for run in runs:
        key: tuple[str, int | str] = ("group", run.group_id) if run.group_id else ("single", run.id)
        groups.setdefault(key, []).append(run)

    imported_counts = await _imported_counts(db, [run.id for run in runs])
    exists_by_run: dict[int, tuple[bool, list[str]]] = {}
    listed = await asyncio.gather(*[asyncio.to_thread(_list_candidates, _run_dir(run)) for run in runs])
    for run, item in zip(runs, listed, strict=True):
        exists_by_run[run.id] = item

    items: list[dict] = []
    for kind, key, *_ in page_entries:
        run_list = sorted(groups.get((kind, key), []), key=lambda r: r.id)
        if not run_list:
            continue
        rep = run_list[-1]
        if kind == "single":
            exists, filenames = exists_by_run[rep.id]
            items.append(
                _serialize_run(
                    rep,
                    candidates=filenames[:LIST_CANDIDATES_LIMIT],
                    imported_count=imported_counts.get(rep.id, 0),
                    folder_exists=exists,
                    candidate_total=len(filenames),
                )
            )
            continue

        # 合并组：候选图带 run_id，前端据此按批入库；状态/总数取组内聚合。
        candidates: list[dict] = []
        for run in run_list:
            _exists, filenames = exists_by_run[run.id]
            for name in filenames:
                candidates.append(
                    {
                        "filename": name,
                        "thumb_url": thumb_url(run.id, name),
                        "run_id": run.id,
                    }
                )
        favorite = any(run.favorite for run in run_list)
        merged = _serialize_run(
            rep,
            candidates=[],
            imported_count=sum(imported_counts.get(run.id, 0) for run in run_list),
            folder_exists=any(exists_by_run[run.id][0] for run in run_list),
            candidate_total=len(candidates),
        )
        merged.update(
            {
                "candidates": candidates[:GROUP_CANDIDATES_LIMIT],
                "candidate_total": len(candidates),
                "id": rep.id,
                "group_id": rep.group_id,
                "run_ids": [run.id for run in run_list],
                "total": sum(run.total for run in run_list),
                "done": sum(run.done for run in run_list),
                "failed": sum(run.failed for run in run_list),
                "status": _merged_run_status(run_list),
                "error": next((run.error for run in run_list if run.error), rep.error),
                "favorite": favorite,
                "files_missing": (not any(exists_by_run[run.id][0] for run in run_list))
                and all(run.status in TERMINAL_STATUSES for run in run_list),
                "expires_at": None
                if favorite
                else format_utc(rep.created_at + timedelta(days=settings.image_gen_keep_candidates_days)),
            }
        )
        items.append(merged)

    return {
        "items": items,
        "total": total,
        "page": page,
        "size": size,
        # 保留期天数：前端用它显示「图还剩 N 天」（收藏批次不清理）
        "keep_days": settings.image_gen_keep_candidates_days,
    }


async def update_run_meta(
    db: AsyncSession,
    run_id: int,
    *,
    favorite: bool | None = None,
    title: str | None = None,
    note: str | None = None,
    clear_title: bool = False,
    clear_note: bool = False,
) -> dict:
    """更新批次的用户标注（收藏 / 命名 / 备注）。

    为什么用「显式 clear_*」而不是 `None` 表示清空：PATCH 语义里 `None` 通常表示
    「本次不改」，要清空得给一个明确信号（否则前端没法把已填的备注删掉）。

    注意：本函数**不推进 `updated_at`**（显式保留原值）。它代表生成状态的最后变更，
    统计卡的「均耗时」依赖它——收藏/改名若刷新它，几十天前的旧批次会把均值拉到几天。

    Args:
        favorite: 是否收藏（收藏批次不参与过期清理）。
        title: 新命名（≤64 字，空白按清空处理）。
        note: 新备注（≤2000 字，空白按清空处理）。
        clear_title / clear_note: 显式清空对应字段。

    Returns:
        更新后的批次摘要（与列表项同形，便于前端原地替换）。

    Raises:
        HTTPException: 404 批次不存在 / 400 字段超长。
    """
    run = await db.get(GenerationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="出图批次不存在")

    # 显式带上「updated_at = 原值」：本函数只改用户标注，不能让统计卡的均耗时
    # 把收藏/改名当成一次生成（updated_at 只应随生成状态推进）。
    values: dict = {"updated_at": GenerationRun.updated_at}
    if favorite is not None:
        values["favorite"] = bool(favorite)
    if clear_title:
        values["title"] = None
    elif title is not None:
        text = title.strip()
        if len(text) > 64:
            raise HTTPException(status_code=400, detail="命名最多 64 个字")
        values["title"] = text or None
    if clear_note:
        values["note"] = None
    elif note is not None:
        text = note.strip()
        if len(text) > 2000:
            raise HTTPException(status_code=400, detail="备注最多 2000 个字")
        values["note"] = text or None

    result = await db.execute(update(GenerationRun).where(GenerationRun.id == run_id).values(**values))
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="出图批次不存在")
    await db.commit()
    await db.refresh(run)

    imported = await _imported_counts(db, [run.id])
    exists, filenames = await asyncio.to_thread(_list_candidates, _run_dir(run))
    return _serialize_run(
        run,
        candidates=filenames[:LIST_CANDIDATES_LIMIT],
        imported_count=imported.get(run.id, 0),
        folder_exists=exists,
        candidate_total=len(filenames),
    )


async def export_runs(
    db: AsyncSession,
    *,
    fmt: str = "csv",
    kind: str | None = None,
    model_key: str | None = None,
    status: str | None = None,
    has_imported: bool | None = None,
    favorite: bool | None = None,
    q: str | None = None,
    reference_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> tuple[str, str]:
    """导出生成历史（CSV / JSON 文本 + 建议文件名）。

    与 ``list_runs`` **共用同一套筛选**（`_apply_run_filters`），保证「导出的是你筛出来的」。
    不返回候选文件，只导出参数台账与统计；候选图本身是 1.6 MB/张的 PNG，不适合塞进导出。

    Args:
        fmt: ``csv`` 或 ``json``。
        ds..until: 与列表接口同名同义。

    Returns:
        ``(filename, text)``；CSV 文本**不含 BOM**（由路由统一加，避免二次编码）。

    Raises:
        HTTPException: fmt 非法。
    """
    if fmt not in ("csv", "json"):
        raise HTTPException(status_code=400, detail="导出格式只支持 csv / json")

    filters = {
        "kind": kind,
        "model_key": model_key,
        "status": status,
        "has_imported": has_imported,
        "favorite": favorite,
        "q": (q or "").strip() or None,
        "reference_id": (reference_id or "").strip() or None,
        "since": since,
        "until": until,
    }
    rows = (
        (
            await db.execute(
                _apply_run_filters(select(GenerationRun), filters)
                .order_by(GenerationRun.created_at.desc(), GenerationRun.id.desc())
                .limit(EXPORT_MAX_ROWS)
            )
        )
        .scalars()
        .all()
    )

    imported = await _imported_counts(db, [run.id for run in rows])
    records = [
        {
            "id": run.id,
            "created_at": format_utc(run.created_at),
            "status": run.status,
            "kind": run.kind,
            "model_key": run.model_key,
            "total": run.total,
            "done": run.done,
            "failed": run.failed,
            "imported_count": imported.get(run.id, 0),
            "favorite": bool(run.favorite),
            "title": run.title or "",
            "prompt": run.prompt or "",
            "negative": run.negative or "",
            "error": run.error or "",
            "pose_id": str(_params_of(run).get("pose_id") or ""),
        }
        for run in rows
    ]

    stamp = utcnow().strftime("%Y%m%d-%H%M")
    if fmt == "json":
        import json as _json

        return (
            f"generate-history-{stamp}.json",
            _json.dumps(records, ensure_ascii=False, indent=2),
        )

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=EXPORT_COLUMNS, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(records)
    return (f"generate-history-{stamp}.csv", buffer.getvalue())


async def run_stats(db: AsyncSession, days: int = 30) -> dict:
    """近 N 天的出图统计（历史区顶部数字卡）。

    - ``import_rate`` = 已入库张数 / 出图张数（按 **入库素材数** 而非批次数，
      因为一批可能只入库其中一张）；
    - ``avg_duration_s`` 用 `updated_at - created_at`（含排队等待，文案要写「含排队」）；
    - 一个批次都没有时返回全 0，不报错（新库/清空历史后前端正常显示空卡）。

    Args:
        days: 统计窗口（天），`<=0` 时按全部历史统计。

    Returns:
        ``{runs, images, imported_images, import_rate, avg_duration_s, failure_rate,
        by_model: [{model_key, runs, images}], days}``。
    """
    cutoff = utcnow() - timedelta(days=days) if days > 0 else None
    conditions = [GenerationRun.created_at >= cutoff] if cutoff else []

    rows = (await db.execute(select(GenerationRun).where(*conditions))).scalars().all()
    run_ids = [r.id for r in rows]

    images = sum(int(r.total or 0) for r in rows)
    imported_images = 0
    if run_ids:
        imported_images = (
            await db.execute(
                select(func.count())
                .select_from(Inspiration)
                .where(
                    Inspiration.generation_run_id.in_(run_ids),
                    Inspiration.deleted_at.is_(None),
                )
            )
        ).scalar() or 0

    durations = [(r.updated_at - r.created_at).total_seconds() for r in rows if r.updated_at and r.created_at]
    failed = sum(1 for r in rows if r.status == "failed")
    by_model: dict[str, dict] = {}
    for run in rows:
        item = by_model.setdefault(run.model_key or "unknown", {"runs": 0, "images": 0})
        item["runs"] += 1
        item["images"] += int(run.total or 0)

    return {
        "days": days,
        "runs": len(rows),
        "images": images,
        "imported_images": imported_images,
        "import_rate": round(imported_images / images, 4) if images else 0,
        "avg_duration_s": round(sum(durations) / len(durations), 1) if durations else 0,
        "failure_rate": round(failed / len(rows), 4) if rows else 0,
        "by_model": [
            {"model_key": key, **value}
            for key, value in sorted(by_model.items(), key=lambda kv: -kv[1]["runs"])
        ],
    }


async def reconcile_stale_generation_runs(db: AsyncSession) -> dict:
    """收尾停滞的 running 出图批次（2026-11-06 数据库审查 P1-3）。

    判据：批次仍 running，且满足任一：
    - task_id 为空 / 对应任务已不存在 / 任务已终态；
    - 批次 updated_at 超过 ``settings.image_gen_stale_run_hours``（例如 worker 崩溃后
      task_queue 行被清掉，批次没有执行器再推进）。

    收尾为 failed 并写 error，后续候选目录由正常过期清理处理；收藏批次不在这里删除。
    """
    cutoff = utcnow() - timedelta(hours=settings.image_gen_stale_run_hours)
    terminal = ("success", "failed", "cancelled")
    rows = (await db.execute(select(GenerationRun).where(GenerationRun.status == "running"))).scalars().all()
    reconciled = 0
    for run in rows:
        task = await db.get(TaskQueue, run.task_id) if run.task_id else None
        reason: str | None = None
        if task is None:
            reason = "关联任务不存在，启动对账标记失败"
        elif task.status in terminal:
            reason = f"关联任务已是终态 {task.status}，启动对账标记失败"
        elif run.updated_at and run.updated_at < cutoff:
            reason = f"批次 running 超过 {settings.image_gen_stale_run_hours} 小时无更新，按停滞对账标记失败"
        if reason is None:
            continue
        run.status = "failed"
        run.error = reason
        reconciled += 1
    if reconciled:
        await db.commit()
        logger.warning("[出图对账] 收尾 %s 个停滞 running 批次", reconciled)
    return {"reconciled": reconciled}
