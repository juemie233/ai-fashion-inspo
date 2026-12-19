from app.services import inspiration_service
from app.utils.time import format_utc
from app.utils.file_hash import build_hash_map_prefer_content_hash, file_sha256
"""素材管理统计服务：概览仪表盘聚合与存储目录扫描。

此前 admin_stats 的 10+ 条聚合查询全部写在 routers/admin.py（152 行函数），
按「路由薄、业务在 services」的约定整体下沉到本模块，并拆分为
若干 ≤60 行的小函数，便于单独阅读与测试。
"""

import logging  # noqa: E402  (有意延迟导入：避免循环依赖)

import asyncio  # noqa: E402  (有意延迟导入：避免循环依赖)
import os  # noqa: E402  (有意延迟导入：避免循环依赖)
import time  # noqa: E402  (有意延迟导入：避免循环依赖)
from pathlib import Path  # noqa: E402  (有意延迟导入：避免循环依赖)

from datetime import datetime, timedelta  # noqa: E402  (有意延迟导入：避免循环依赖)

from sqlalchemy import func, literal, select, text  # noqa: E402  (有意延迟导入：避免循环依赖)
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402  (有意延迟导入：避免循环依赖)

from app.config import settings  # noqa: E402  (有意延迟导入：避免循环依赖)
from app.models.inspiration import (  # noqa: E402  (有意延迟导入：避免循环依赖)
    AIAnalysisLog,
    Inspiration,
    NOT_DELETED,
    applied_analysis_log_filter,
    analysis_log_filter,
    latest_analysis_log_subquery,
)
from app.models.scraper import ScraperSeenURL  # noqa: E402  (有意延迟导入：避免循环依赖)
from app.models.tag import Tag, InspirationTag  # noqa: E402  (有意延迟导入：避免循环依赖)
from app.utils.time import utcnow  # noqa: E402  (有意延迟导入：避免循环依赖)
import csv  # noqa: E402  (有意延迟导入：避免循环依赖)
import io  # noqa: E402  (有意延迟导入：避免循环依赖)
from app.utils.csv_safety import sanitize_csv_cell  # noqa: E402  (有意延迟导入：避免循环依赖)
from app.services.inspiration_query import inspiration_load_options  # noqa: E402  (有意延迟导入：避免循环依赖)
from app.models.person import Blogger, InspirationBlogger, InspirationModel, Model  # noqa: E402  (有意延迟导入：避免循环依赖)

logger = logging.getLogger(__name__)

# 素材媒体目录：完整性检查/存储统计只扫描这些目录，排除 lancedb（向量库）、
# logs（日志）、cookies、debug 等非素材数据，否则会把向量库内部文件误判为
# 「孤立文件」。垃圾桶（trash）同样不在此列：软删除文件已移入 trash/。
INSP_MEDIA_DIRS = ("images", "thumbnails", "videos")

# ── 治理页扫描缓存（2026-11-27 性能优化）──
# 真实库（35k 素材 / 70k 存储文件）实测：storage 全量扫描约 3.3s、
# collect_stats 约 5.8s、integrity_check 约 4.2s；治理页/编辑页反复打开会累计
# 20~30s。这里做短 TTL 缓存：
# - collect_stats：缓存存储扫描结果（TTL 45s，key 含 storage root + 目录 mtime 指纹）；
# - integrity_check：缓存整份巡检结果（TTL 30s，force=true 强制重扫），key 同样含
#   storage root + 目录 mtime 指纹；纯 DB 变更（如改 file_path）最多陈旧一个 TTL，
#   手动「重新检查」用 force 立即重扫。
_STORAGE_SCAN_TTL_SECONDS = 45.0
_INTEGRITY_CACHE_TTL_SECONDS = 30.0
# largest_files 候选池倍数：按入库时记录的 file_size 取前 N*10 个候选，再对候选
# 做 stat 校验并按**实际大小**重排；避免对 30k 全库逐条 stat，又容忍少量 file_size 失真。
_LARGEST_CANDIDATE_FACTOR = 10
# file_size 为 NULL 的存量数据逐条 stat 兜底的上限（真实库当前约 2.5k 条，远低于此值）。
# 超限时只检查最近的一批并告警，避免「整库 NULL」的极端库退化成全量 stat。
_LARGEST_NULL_STAT_LIMIT = 5000

_storage_scan_cache: dict[str, tuple[float, tuple[tuple[str, int], ...], dict[str, int]]] = {}
_integrity_cache: dict[str, tuple[float, tuple[tuple[str, int], ...], dict]] = {}
_scan_cache_lock = asyncio.Lock()


def _storage_dir_fingerprint() -> tuple[tuple[str, int], ...]:
    """媒体目录的目录 mtime 指纹（只 stat 目录，不 stat 文件）。

    用于缓存失效：上传/删除/改名会更新所在目录的 mtime，指纹随之变化；
    内容原地改写（crop 会同时更新 DB file_size）不影响目录 mtime，但 DB mtime
    会变（integrity 缓存 key 包含它），且扫描缓存本身有 TTL 兜底。
    目录数量约 14 个（实测 70k 文件耗时 ~0.1s），远低于全量文件扫描。
    """
    root = settings.storage_root
    parts: list[tuple[str, int]] = []
    for dir_name in INSP_MEDIA_DIRS:
        base = root / dir_name
        if not base.is_dir():
            continue
        for current, dirs, _files in os.walk(base):
            dirs.sort()
            current_path = Path(current)
            try:
                mtime_ns = current_path.stat().st_mtime_ns
            except OSError:
                mtime_ns = 0
            try:
                rel = current_path.relative_to(root).as_posix()
            except ValueError:
                rel = str(current_path)
            parts.append((rel, mtime_ns))
    return tuple(parts)



def clear_admin_scan_caches() -> None:
    """清空治理页进程内扫描缓存（测试隔离/运维手动刷新用）。"""
    _storage_scan_cache.clear()
    _integrity_cache.clear()


def _file_size_and_exists(storage_root: Path, relative_path: str | None) -> tuple[int, bool]:
    """对单个候选文件做 stat（缺失/非法路径返回 (0, False)，不抛异常）。"""
    if not relative_path:
        return 0, False
    try:
        return (storage_root / relative_path).stat().st_size, True
    except OSError as exc:
        # 预期降级：文件缺失/无权限不参与排名；debug 便于排查存储挂载问题
        logger.debug("largest_files 候选 stat 失败（按缺失计）: %s — %s", relative_path, exc)
        return 0, False


async def _cached_storage_scan_files() -> dict[str, int]:
    """collect_stats 用：带短 TTL + 目录指纹失效的 storage 扫描缓存。"""
    root_key = str(settings.storage_root)
    fingerprint = await asyncio.to_thread(_storage_dir_fingerprint)
    cache_key = fingerprint
    now = time.monotonic()
    cached = _storage_scan_cache.get(root_key)
    if (
        cached is not None
        and cached[1] == cache_key
        and now - cached[0] < _STORAGE_SCAN_TTL_SECONDS
    ):
        logger.debug("collect_stats 命中存储扫描缓存（storage_root=%s）", root_key)
        return cached[2]

    async with _scan_cache_lock:
        # 双重检查：并发请求只让一个真正扫描
        now = time.monotonic()
        cached = _storage_scan_cache.get(root_key)
        if (
            cached is not None
            and cached[1] == cache_key
            and now - cached[0] < _STORAGE_SCAN_TTL_SECONDS
        ):
            return cached[2]
        files = await asyncio.to_thread(scan_storage_files)
        _storage_scan_cache[root_key] = (time.monotonic(), cache_key, files)
        return files



def scan_storage_files(include_trash: bool = False) -> dict[str, int]:
    """扫描素材媒体目录中的实际文件，返回 {相对路径: 字节数}。

    Args:
        include_trash: 清理孤立文件时需包含 trash/（垃圾桶里的文件也可能成为孤儿）；
            普通统计保持 False，避免把垃圾桶体积算进素材总占用。
    """
    files: dict[str, int] = {}
    storage_root = settings.storage_root
    if not storage_root.exists():
        return files
    dirs = (*INSP_MEDIA_DIRS, "trash") if include_trash else INSP_MEDIA_DIRS
    for dir_name in dirs:
        dir_path = storage_root / dir_name
        if not dir_path.exists():
            continue
        for fpath in dir_path.rglob("*"):
            if fpath.is_file():
                # 计算相对于 storage 的路径
                try:
                    rel = fpath.relative_to(storage_root).as_posix()
                except ValueError:
                    rel = str(fpath)
                files[rel] = fpath.stat().st_size
    return files


def _compute_storage_sizes(storage_files: dict[str, int]) -> dict[str, int]:
    """按目录聚合存储占用：总大小 / 缩略图 / 图片。"""
    return {
        "total_size_bytes": sum(storage_files.values()),
        "thumbnail_size_bytes": sum(
            s for p, s in storage_files.items() if "thumbnails" in p
        ),
        "images_size_bytes": sum(
            s for p, s in storage_files.items() if p.startswith("images")
        ),
    }


async def _query_base_counts(db: AsyncSession) -> dict[str, int]:
    """基础计数：素材总数、无标签数、收藏数、标签总数、墓碑数（均排除垃圾桶）。"""
    total_count = (await db.execute(
        select(func.count(Inspiration.id)).where(NOT_DELETED)
    )).scalar() or 0

    untagged_count = (await db.execute(
        select(func.count(Inspiration.id))
        .outerjoin(InspirationTag, Inspiration.id == InspirationTag.inspiration_id)
        .where(InspirationTag.inspiration_id.is_(None), NOT_DELETED)
    )).scalar() or 0

    favorite_count = (await db.execute(
        select(func.count(Inspiration.id))
        .where(Inspiration.is_favorite.is_(True), NOT_DELETED)
    )).scalar() or 0

    total_tags = (await db.execute(select(func.count(Tag.id)))).scalar() or 0

    tombstone_count = (await db.execute(
        select(func.count(ScraperSeenURL.source_url))
    )).scalar() or 0

    return {
        "total_count": total_count,
        "untagged_count": untagged_count,
        "favorite_count": favorite_count,
        "total_tags": total_tags,
        "tombstone_count": tombstone_count,
    }


async def _query_analysis_counts(db: AsyncSession) -> dict[str, int]:
    """分析状态计数：已分析（done）/ 失败（error）/ 未分析（pending）。

    口径与素材列表/队列一致：只统计真正应用到素材的标签分析日志
    （``apply_tags`` 为 True 或旧数据 NULL）；组合分析日志不能把素材算成
    已分析/分析失败。任意一次应用成功优先于之后的失败重试。
    """
    non_deleted_ids = select(Inspiration.id).where(NOT_DELETED)

    analyzed_ids_subq = (
        select(AIAnalysisLog.inspiration_id)
        .where(
            analysis_log_filter(),
            applied_analysis_log_filter(),
            AIAnalysisLog.inspiration_id.isnot(None),
            AIAnalysisLog.inspiration_id.in_(non_deleted_ids),
        )
        .distinct()
    ).subquery()

    applied_success_ids = (
        select(AIAnalysisLog.inspiration_id)
        .where(
            analysis_log_filter(),
            applied_analysis_log_filter(),
            (AIAnalysisLog.error.is_(None)) | (AIAnalysisLog.error == ""),
        )
        .distinct()
    ).subquery()

    # 「失败」按最新一条已应用标签分析日志判定，且排除已有任意一次应用成功的
    # 素材（与列表 done/error 口径一致）。
    latest_log_sub = latest_analysis_log_subquery(applied_only=True)
    failed_ids_subq = (
        select(AIAnalysisLog.inspiration_id)
        .join(
            latest_log_sub,
            (AIAnalysisLog.inspiration_id == latest_log_sub.c.inspiration_id)
            & (AIAnalysisLog.id == latest_log_sub.c.max_id),
        )
        .where(
            AIAnalysisLog.error.isnot(None),
            AIAnalysisLog.error != "",
            AIAnalysisLog.inspiration_id.in_(non_deleted_ids),
            AIAnalysisLog.inspiration_id.notin_(
                select(applied_success_ids.c.inspiration_id)
            ),
        )
        .distinct()
    ).subquery()

    analyzed_count = (await db.execute(
        select(func.count()).select_from(analyzed_ids_subq)
    )).scalar() or 0

    error_count = (await db.execute(
        select(func.count()).select_from(failed_ids_subq)
    )).scalar() or 0

    total_count = (await db.execute(
        select(func.count(Inspiration.id)).where(NOT_DELETED)
    )).scalar() or 0

    return {
        "analyzed_count": analyzed_count,
        "error_count": error_count,
        "pending_count": total_count - analyzed_count,
    }


async def _query_distributions(db: AsyncSession) -> dict[str, list]:
    """分布统计：按来源类型 / 媒体类型 / 月份（最近 12 个月）。"""
    source_stats = (await db.execute(
        select(Inspiration.source_type, func.count(Inspiration.id))
        .where(NOT_DELETED)
        .group_by(Inspiration.source_type)
    )).all()

    media_stats = (await db.execute(
        select(Inspiration.media_type, func.count(Inspiration.id))
        .where(NOT_DELETED)
        .group_by(Inspiration.media_type)
    )).all()

    month_stats = (await db.execute(
        select(
            func.strftime("%Y-%m", Inspiration.created_at).label("month"),
            func.count(Inspiration.id).label("count"),
        )
        .where(Inspiration.created_at.isnot(None), NOT_DELETED)
        .group_by("month")
        .order_by(text("month DESC"))
        .limit(12)
    )).all()

    by_source = {s[0] or "unknown": s[1] for s in source_stats}
    return {
        # 生成图单独给一个数：素材总量会被「本地出图」抬升，看采集进度时不该算进去
        "generated_count": int(by_source.get("generated", 0)),
        "by_source_type": [
            {"source_type": s[0] or "unknown", "count": s[1]} for s in source_stats
        ],
        "by_media_type": [
            {"media_type": s[0] or "unknown", "count": s[1]} for s in media_stats
        ],
        "by_month": [{"month": s[0], "count": s[1]} for s in month_stats],
    }


async def query_inspiration_trend(db: AsyncSession, days: int) -> dict:
    """按天统计新增素材数量（近 N 天），供管理页趋势图使用。

    ``created_at`` 按项目约定为 UTC（``utcnow`` 写入），截止时间必须同样用 UTC 计算，
    否则在非 UTC 时区（如 UTC+8）下按天边界整体偏移。
    """
    cutoff = utcnow() - timedelta(days=days)
    rows = (await db.execute(
        select(
            func.strftime("%Y-%m-%d", Inspiration.created_at).label("day"),
            func.count(Inspiration.id).label("cnt"),
        )
        .where(Inspiration.created_at >= cutoff, NOT_DELETED)
        .group_by("day")
        .order_by("day")
    )).all()
    return {
        "days": days,
        "trend": [{"day": r[0], "count": r[1]} for r in rows],
    }


async def collect_stats(db: AsyncSession) -> dict:
    """汇总素材总览仪表盘数据（原 routers/admin.py 的 admin_stats 逻辑）。"""
    base = await _query_base_counts(db)
    analysis = await _query_analysis_counts(db)
    distributions = await _query_distributions(db)
    sizes = _compute_storage_sizes(await _cached_storage_scan_files())

    return {
        **base,
        **sizes,
        "analysis_failed_count": analysis["error_count"],
        "by_analysis_status": [
            {"status": "done", "count": analysis["analyzed_count"] - analysis["error_count"], "label": "已分析"},
            {"status": "error", "count": analysis["error_count"], "label": "分析失败"},
            {"status": "pending", "count": analysis["pending_count"], "label": "未分析"},
        ],
        **distributions,
    }

async def _get_missing_image_vector_ids(db: AsyncSession) -> list[str]:
    """计算缺失图像向量的素材 ID 列表（图片素材 - 已有图像向量）。

    详情页相似推荐对无向量素材会现场做 CLIP 编码（单张数秒）导致卡顿，
    本函数用于找出这些「未入库」素材，供一键回填。
    """
    from app.services.vector import store as vector_store

    # 全部有效图片素材
    result = await db.execute(
        select(Inspiration.id).where(
            NOT_DELETED,
            Inspiration.media_type == "image",
        )
    )
    all_image_ids = [row[0] for row in result.all()]
    if not all_image_ids:
        return []

    # 已有图像向量的素材
    existing = await vector_store.list_vector_ids("image")
    return [i for i in all_image_ids if i not in existing]


async def find_duplicates(db: AsyncSession) -> dict:
    """检测完全重复的素材（优先复用入库时已算好的 ``content_hash``）。

    性能说明：此前每次请求都重新读取全库文件算 MD5，3.8 万张素材/数十 GB
    实测 90 秒仍未返回，超过前端 30 秒上限。现在直接按 ``Inspiration.content_hash``
    （入库时已算好的 SHA-256）分组，只对文件做 stat；缺少 content_hash 的
    历史行才回退读文件哈希。分组语义（内容完全相同）不变。

    从 ``routers/admin.py`` 下沉（C-3）。
    """
    result = await db.execute(
        select(Inspiration.id, Inspiration.file_path, Inspiration.content_hash).where(
            NOT_DELETED
        )
    )
    hash_map = await asyncio.to_thread(
        build_hash_map_prefer_content_hash, result.all(), settings.storage_root
    )

    duplicates = [
        {"hash": h, "files": files}
        for h, files in hash_map.items()
        if len(files) > 1
    ]

    dup_count = sum(len(d["files"]) - 1 for d in duplicates)
    dup_size = sum(
        d["files"][0]["size_bytes"] * (len(d["files"]) - 1)
        for d in duplicates
    )

    return {
        "duplicate_groups": duplicates,
        "duplicate_count": dup_count,
        "wasted_bytes": dup_size,
    }


async def vector_stats(db: AsyncSession) -> dict:
    """向量化状态统计：素材总数 / 已有向量数 / 缺失数 / 文本向量公式版本。

    从 ``routers/admin.py`` 下沉（C-3）。
    """
    from app.services.vector import store as vector_store
    from app.services.vector.embedding import (
        IMAGE_EMBEDDING_FORMULA_VERSION,
        TEXT_EMBEDDING_FORMULA_VERSION,
    )

    missing_ids = await _get_missing_image_vector_ids(db)
    text_vectors = await vector_store.count_vectors("text")
    image_vectors = await vector_store.count_vectors("image")
    stored_version = vector_store.get_stored_text_formula_version()
    stored_image_version = vector_store.get_stored_image_formula_version()
    return {
        "total_inspirations": (
            await db.execute(
                select(func.count()).select_from(Inspiration).where(
                    NOT_DELETED, Inspiration.media_type == "image"
                )
            )
        ).scalar() or 0,
        "image_vectors": image_vectors,
        "text_vectors": text_vectors,
        "missing": len(missing_ids),
        "lancedb_available": vector_store.is_lancedb_available(),
        "text_vector_version": {
            "current": TEXT_EMBEDDING_FORMULA_VERSION,
            "stored": stored_version,
            # stored 为 None（从未记录）视为旧版本：v2 上线前的存量向量都由旧公式生成
            "stale": text_vectors > 0 and stored_version != TEXT_EMBEDDING_FORMULA_VERSION,
        },
        "image_vector_version": {
            "current": IMAGE_EMBEDDING_FORMULA_VERSION,
            "stored": stored_image_version,
            # 旧版本视频向量是首帧编码；未记录版本也按旧口径处理
            "stale": (
                image_vectors > 0
                and stored_image_version != IMAGE_EMBEDDING_FORMULA_VERSION
            ),
        },
    }

async def largest_files(
    db: AsyncSession,
    limit: int = 20,
) -> list[dict]:
    """列出占用空间最大的前 N 个文件（2026-11-27 性能优化）。

    大库（30k+）原先对全库逐条 ``stat()``（真实库实测 1.2s，慢盘/并发下可达 10s+）。
    现在：
    1. 直接用入库时记录的 ``Inspiration.file_size`` 排序取前 ``limit*10`` 候选
       （不 stat 全库），再对候选做存在性/实际大小校验，并按**实际大小**重排；
    2. ``file_size IS NULL`` 的存量数据兜底逐条 stat（上限 ``_LARGEST_NULL_STAT_LIMIT``，
       真实库约 2.5k 条；超限只检查最近一批并告警），保证老数据也能参与排名。

    Returns:
        与旧实现相同的字段：``id / file_path / source_type / created_at /
        size_bytes / exists``；文件缺失时 size=0、exists=False，按大小降序取前 N。
    """
    storage_root = settings.storage_root
    candidate_limit = max(limit, limit * _LARGEST_CANDIDATE_FACTOR)
    # 1) 有 file_size 的候选（多取一些：file_size 可能因裁剪/外部改动略有失真，
    #    校验后按实际大小重排；取前 N*10 足以覆盖真实失真范围，且仍远小于全库）
    candidates = (await db.execute(
        select(Inspiration.id, Inspiration.file_path, Inspiration.source_type, Inspiration.created_at)
        .where(NOT_DELETED, Inspiration.file_size.is_not(None))
        .order_by(Inspiration.file_size.desc(), Inspiration.created_at.desc())
        .limit(candidate_limit)
    )).all()

    # 2) 历史 NULL file_size 兜底：只 stat 这些旧行，不碰全库
    null_count = (await db.execute(
        select(func.count(Inspiration.id)).where(
            NOT_DELETED, Inspiration.file_size.is_(None)
        )
    )).scalar() or 0
    null_candidates: list = []
    if null_count:
        null_candidates = list((await db.execute(
            select(Inspiration.id, Inspiration.file_path, Inspiration.source_type, Inspiration.created_at)
            .where(NOT_DELETED, Inspiration.file_size.is_(None))
            .order_by(Inspiration.created_at.desc())
            .limit(_LARGEST_NULL_STAT_LIMIT)
        )).all())
        if null_count > _LARGEST_NULL_STAT_LIMIT:
            logger.warning(
                "largest_files: %s 条素材 file_size 为 NULL，超过兜底 stat 上限 %s，"
                "仅检查最近 %s 条（建议跑回填脚本补 file_size）",
                null_count,
                _LARGEST_NULL_STAT_LIMIT,
                _LARGEST_NULL_STAT_LIMIT,
            )

    rows = list(candidates) + list(null_candidates)

    # 磁盘 stat 属阻塞 I/O，放线程池；只对候选（约 limit*10 + NULL 旧行）执行
    def _collect() -> list[dict]:
        files = []
        for row in rows:
            size, exists = _file_size_and_exists(storage_root, row[1])
            files.append({
                "id": row[0],
                "file_path": row[1],
                "source_type": row[2],
                "created_at": format_utc(row[3]),
                "size_bytes": size,
                "exists": exists,
            })
        files.sort(key=lambda f: f["size_bytes"], reverse=True)
        return files[:limit]

    return await asyncio.to_thread(_collect)


def _safe_nonneg_int(value: object) -> int:
    """把外部/DB 数值安全转成非负 int；非法值（None/NaN/负数/布尔）按 0。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return max(0, int(value))
        except (OverflowError, ValueError) as exc:
            logger.debug("_safe_nonneg_int: 忽略非法数值 %r（%s）", value, exc)
            return 0
    return 0


def _valid_sha256(value: object) -> str | None:
    """只接受 64 位十六进制 SHA-256 字符串（返回小写）；其余返回 None。"""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if len(text) == 64 and all(ch in "0123456789abcdef" for ch in text):
        return text
    return None


async def integrity_check(
    db: AsyncSession, force: bool = False, verify_hash: bool = False
) -> dict:
    """数据完整性检查（带短 TTL 缓存；``force=True`` 强制重扫）。

    2026-11-27 性能优化：治理页/编辑页会反复触发巡检，原先每次都全量扫盘（真实库
    约 4.2s）。缓存 key = ``storage root + 存储目录 mtime 指纹``：上传/删除文件会
    自动失效；纯 DB 变更（如改 file_path）最多陈旧一个 TTL（30s），``force=true``
    （前端「重新检查」按钮）跳过缓存并刷新结果。返回结构不变。

    ``verify_hash=True`` 为深度校验：比对 DB 中 ``file_size`` / ``content_hash``，
    Rust sidecar 开启 ``--hash``（并行逐文件 SHA-256）；深度校验结果不走缓存
    （文件内容原地变化不会改目录 mtime，缓存会给出过期的「健康」结论）。
    """
    root_key = str(settings.storage_root)
    cache_token = await asyncio.to_thread(_storage_dir_fingerprint)
    now = time.monotonic()
    cached = _integrity_cache.get(root_key)
    if (
        not verify_hash
        and not force
        and cached is not None
        and cached[1] == cache_token
        and now - cached[0] < _INTEGRITY_CACHE_TTL_SECONDS
    ):
        logger.debug("integrity_check 命中缓存（storage_root=%s, force=false）", root_key)
        return cached[2]
    result = await _compute_integrity_check(db, verify_hash=verify_hash)
    if not verify_hash:
        _integrity_cache[root_key] = (time.monotonic(), cache_token, result)
    return result


def _map_rust_mismatches(
    report: dict, key: str, id_by_path: dict[str, list[str]]
) -> list[dict]:
    """把 Rust 报告的 size/hash mismatch 条目映射成稳定业务字段（脏条目过滤）。"""
    raw_items = report.get(key, [])
    if raw_items is None:
        return []
    if not isinstance(raw_items, list):
        raise TypeError(f"Rust 报告 {key} 不是列表")
    mapped: list[dict] = []
    for item in raw_items:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            continue
        path = item["path"]
        ids = sorted(set(id_by_path.get(path, ())))
        if key == "size_mismatches":
            mapped.append(
                {
                    "file_path": path,
                    "expected_bytes": _safe_nonneg_int(item.get("expected")),
                    "actual_bytes": _safe_nonneg_int(item.get("actual")),
                    "inspiration_ids": ids,
                }
            )
        else:
            expected = item.get("expected")
            actual = item.get("actual")
            if not isinstance(expected, str) or not isinstance(actual, str):
                continue
            mapped.append(
                {
                    "file_path": path,
                    "expected": expected,
                    "actual": actual,
                    "inspiration_ids": ids,
                }
            )
    return mapped


async def _compute_integrity_check(
    db: AsyncSession, *, verify_hash: bool = False
) -> dict:
    """数据完整性检查（管理页巡检）：
    - missing_files: 数据库有记录但文件不存在的素材
    - orphan_files: 磁盘上有文件但数据库无对应记录的文件
    - size_mismatches / hash_mismatches: 仅 ``verify_hash=True`` 时校验
      （内容哈希只看带 ``content_hash`` 的素材主文件；缩略图/视频通常无哈希）
    """
    storage_root = settings.storage_root

    # 所有数据库记录的 file_path / thumbnail_path（排除垃圾桶：其文件已移入 trash/）；
    # 深度校验需要 file_size + content_hash 构建带校验信息的 manifest。
    db_files_result = (await db.execute(
        select(
            Inspiration.id,
            Inspiration.file_path,
            Inspiration.thumbnail_path,
            Inspiration.file_size,
            Inspiration.content_hash,
        )
        .where(NOT_DELETED)
    )).all()

    db_file_paths: set[str] = set()
    id_by_path: dict[str, list[str]] = {}  # path → [id, ...]
    manifest_entries: dict[str, dict] = {}  # path → Rust ExpectedEntry
    for row in db_files_result:
        insp_id, file_path, thumb_path, file_size, content_hash = row
        for p in (file_path, thumb_path):
            if p:
                db_file_paths.add(p)
                id_by_path.setdefault(p, []).append(insp_id)
        if file_path:
            entry = manifest_entries.setdefault(file_path, {"path": file_path})
            if file_size is not None:
                entry["size"] = _safe_nonneg_int(file_size)
            sha256 = _valid_sha256(content_hash)
            if sha256:
                entry["sha256"] = sha256
        if thumb_path:
            manifest_entries.setdefault(thumb_path, {"path": thumb_path})

    # 可选 Rust sidecar：只做磁盘扫描；数据库路径/ID 映射仍由 Python 负责。
    from app.services import storage_audit_service

    try:
        if verify_hash:
            rust_report = await storage_audit_service.run_storage_audit(
                [manifest_entries[p] for p in sorted(manifest_entries)],
                verify_hash=True,
            )
        else:
            rust_report = await storage_audit_service.run_storage_audit(sorted(db_file_paths))
    except Exception as exc:
        # sidecar 是可选加速路径，任何启动/临时目录/进程异常都不能让巡检 500
        logger.warning("Rust storage-audit 调用异常，回退 Python：%s", exc)
        rust_report = None
    if rust_report is not None and not isinstance(rust_report, dict):
        # 契约外形状（不是对象）：按 sidecar 异常处理，回退 Python 而不是 500
        logger.warning("Rust storage-audit 返回形状异常，回退 Python：%r", type(rust_report).__name__)
        rust_report = None
    if rust_report is not None:
        try:
            # 逐项做类型过滤/兜底：sidecar 输出被写坏时不能让整个巡检 500
            missing_files = [
                {
                    "file_path": file_path,
                    "inspiration_ids": sorted(set(id_by_path.get(file_path, ()))),
                }
                for file_path in rust_report.get("missing", [])
                if isinstance(file_path, str)
            ]
            orphan_files = []
            for item in rust_report.get("orphans", []):
                if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                    continue
                orphan_files.append(
                    {
                        "file_path": item["path"],
                        "size_bytes": _safe_nonneg_int(item.get("size")),
                    }
                )
            size_mismatches = _map_rust_mismatches(
                rust_report, "size_mismatches", id_by_path
            )
            hash_mismatches = _map_rust_mismatches(
                rust_report, "hash_mismatches", id_by_path
            )
            return {
                "missing_files": missing_files,
                "missing_count": len(missing_files),
                "orphan_files": orphan_files,
                "orphan_count": len(orphan_files),
                "orphan_total_size_bytes": sum(
                    int(item["size_bytes"]) for item in orphan_files
                ),
                "size_mismatches": size_mismatches,
                "size_mismatch_count": len(size_mismatches),
                "hash_mismatches": hash_mismatches,
                "hash_mismatch_count": len(hash_mismatches),
                "verify_hash": bool(verify_hash),
                "trash_invariants": await inspiration_service.verify_trash_invariants(db),
                "scanner": "rust",
            }
        except Exception as exc:  # noqa: BLE001 —— 契约外报告：映射失败一律回退 Python
            logger.warning("Rust storage-audit 报告映射失败，回退 Python：%s", exc)

    # 检查 missing files（磁盘 exists 属阻塞 I/O，放线程池）；verify_hash 时一并
    # 在同一个线程里校验大小与 SHA-256（Python 回退路径，行为与 Rust 对齐）。
    def _find_missing() -> tuple[list[dict], list[dict], list[dict]]:
        missing: list[dict] = []
        size_mismatches: list[dict] = []
        hash_mismatches: list[dict] = []
        for file_path, ids in id_by_path.items():
            fpath = storage_root / file_path
            if not fpath.exists():
                missing.append({
                    "file_path": file_path,
                    "inspiration_ids": list(set(ids)),
                })
                continue
            if not verify_hash:
                continue
            entry = manifest_entries.get(file_path, {})
            insp_ids = sorted(set(ids))
            try:
                actual_size = fpath.stat().st_size
            except OSError as exc:
                logger.debug(
                    "深度校验：无法读取文件大小（预期降级）：%s（%s）", fpath, exc
                )
                continue
            expected_size = entry.get("size")
            if isinstance(expected_size, int) and actual_size != expected_size:
                size_mismatches.append(
                    {
                        "file_path": file_path,
                        "expected_bytes": expected_size,
                        "actual_bytes": actual_size,
                        "inspiration_ids": insp_ids,
                    }
                )
            expected_hash = entry.get("sha256")
            if isinstance(expected_hash, str):
                actual_hash = file_sha256(fpath)
                if actual_hash is not None and actual_hash.lower() != expected_hash:
                    hash_mismatches.append(
                        {
                            "file_path": file_path,
                            "expected": expected_hash,
                            "actual": actual_hash.lower(),
                            "inspiration_ids": insp_ids,
                        }
                    )
        return missing, size_mismatches, hash_mismatches

    missing_files, size_mismatches, hash_mismatches = await asyncio.to_thread(_find_missing)

    # 扫描磁盘媒体文件，找孤立文件（scan_storage_files 已排除 lancedb/logs 等非素材目录）
    disk_files = await asyncio.to_thread(scan_storage_files)
    orphan_files: list[dict] = []
    orphan_total_size = 0
    for rel_path, size in disk_files.items():
        if rel_path not in db_file_paths:
            orphan_files.append({
                "file_path": rel_path,
                "size_bytes": size,
            })
            orphan_total_size += size

    return {
        "missing_files": missing_files,
        "missing_count": len(missing_files),
        "orphan_files": orphan_files,
        "orphan_count": len(orphan_files),
        "orphan_total_size_bytes": orphan_total_size,
        "size_mismatches": size_mismatches,
        "size_mismatch_count": len(size_mismatches),
        "hash_mismatches": hash_mismatches,
        "hash_mismatch_count": len(hash_mismatches),
        "verify_hash": bool(verify_hash),
        # 垃圾桶状态不变量违规（R1/R2/R3）：软删除三字段必须同真同假，见
        # inspiration_service.verify_trash_invariants；空列表 = 健康
        "trash_invariants": await inspiration_service.verify_trash_invariants(db),
        "scanner": "python",
    }


async def export_inspirations_csv(db: AsyncSession) -> tuple[str, str]:
    """导出全部未删除素材为 CSV，返回 ``(filename, csv_text)``（不含 BOM）。

    从 ``routers/admin.py`` 下沉（C-3）：服务层只产出文本，HTTP 细节（BOM / Content-Type /
    Content-Disposition）留给路由，避免业务层依赖 FastAPI 的 Response。
    """
    result = await db.execute(
        select(Inspiration)
        .options(
            *inspiration_load_options(),
        )
        .where(NOT_DELETED)
        .order_by(Inspiration.created_at.desc())
    )
    inspirations = result.unique().scalars().all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "id", "source_type", "source_author", "source_url", "media_type",
        "is_favorite", "quality_status", "quality_reason", "is_ai_generated",
        "dominant_colors", "tags", "bloggers", "models", "created_at", "updated_at",
    ])
    for insp in inspirations:
        tags = "|".join(t.tag.name for t in insp.tags)
        bloggers = "|".join(b.blogger.name for b in insp.bloggers)
        models = "|".join(m.model.name for m in insp.models)
        row = [
            insp.id,
            insp.source_type,
            insp.source_author or "",
            insp.source_url or "",
            insp.media_type,
            "1" if insp.is_favorite else "0",
            insp.quality_status or "",
            insp.quality_reason or "",
            "1" if insp.is_ai_generated else "0",
            insp.dominant_colors or "",
            tags,
            bloggers,
            models,
            format_utc(insp.created_at) or "",
            format_utc(insp.updated_at) or "",
        ]
        # 防 CSV 公式注入：用户/模型可控的单元格以 = + - @ 开头时加 ' 转义
        writer.writerow([sanitize_csv_cell(x) for x in row])

    filename = f"inspirations_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    return filename, buf.getvalue()


async def person_frequency(
    db: AsyncSession,
    limit: int = 20,
) -> list[dict]:
    """按关联素材数量降序返回人物（排除垃圾桶素材），辅助识别高频模特/博主。

    博主与模特已拆分两表，本统计合并两者返回；``person_type`` 保留以区分来源。
    """
    combined = (
        select(
            Blogger.id.label("id"),
            Blogger.name.label("name"),
            Blogger.platform.label("platform"),
            func.count(InspirationBlogger.inspiration_id).label("cnt"),
            literal("blogger").label("person_type"),
        )
        .join(InspirationBlogger, InspirationBlogger.blogger_id == Blogger.id)
        .join(Inspiration, Inspiration.id == InspirationBlogger.inspiration_id)
        .where(NOT_DELETED)
        .group_by(Blogger.id, Blogger.name, Blogger.platform)
        .union_all(
            select(
                Model.id.label("id"),
                Model.name.label("name"),
                Model.platform.label("platform"),
                func.count(InspirationModel.inspiration_id).label("cnt"),
                literal("model").label("person_type"),
            )
            .join(InspirationModel, InspirationModel.model_id == Model.id)
            .join(Inspiration, Inspiration.id == InspirationModel.inspiration_id)
            .where(NOT_DELETED)
            .group_by(Model.id, Model.name, Model.platform)
        )
        .subquery()
    )
    rows = (await db.execute(
        select(
            combined.c.id,
            combined.c.name,
            combined.c.platform,
            combined.c.cnt,
            combined.c.person_type,
        )
        .select_from(combined)
        .order_by(combined.c.cnt.desc(), combined.c.name.asc())
        .limit(limit)
    )).all()
    return [
        {
            "id": r[0],
            "name": r[1],
            "person_type": r[4],
            "platform": r[2],
            "count": r[3],
        }
        for r in rows
    ]
