"""素材管理后台 — 统计、完整性检查、批量操作、导出与趋势分析。"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

from app.database import get_db  # noqa: E402  (有意延迟导入：避免循环依赖)
from app.services import admin_stats_service, backup_service, inspiration_service  # noqa: E402  (有意延迟导入：避免循环依赖)
from app.services import audit_service  # noqa: E402  (有意延迟导入：避免循环依赖)
from app.schemas.admin import (  # noqa: E402
    NearDuplicateScanRequest,
    PhoneCropRequest,
    PhoneCropApplyRequest,
    VectorBackfillRequest,
)  # noqa: E402  (有意延迟导入：避免循环依赖)
from app.services.admin_ops_service import (  # noqa: E402
    _get_missing_image_vector_ids as _get_missing_image_vector_ids,
    batch_delete as batch_delete_service,
    batch_unmark_ai as batch_unmark_ai_service,
    cleanup_orphan_files as cleanup_orphan_files_service,
    crop_phone_screenshots_apply as crop_phone_screenshots_apply_service,
    crop_phone_screenshots_scan as crop_phone_screenshots_scan_service,
    deduplicate_files as deduplicate_files_service,
    vector_backfill as vector_backfill_service,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/stats")
async def admin_stats(db: AsyncSession = Depends(get_db)) -> dict:
    """素材总览仪表盘数据（聚合逻辑在 app.services.admin_stats_service）。"""
    return await admin_stats_service.collect_stats(db)


@router.get("/backup/status")
async def backup_status() -> dict:
    """数据备份状态（只读）：开关/最近成功备份/历史/运行锁/日志尾部。

    供任务管理页「数据备份」卡片展示；不触发备份，也不读取数据库。
    备份双通道（每日计划任务 + 启动补备）的运行锁（.backup.lock）与
    历史目录均从备份目标目录实时读取，两通道的信息都能看到。
    """
    return backup_service.build_backup_status()


@router.get("/largest-files")
async def largest_files(
    limit: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """列出占用空间最大的前 N 个文件；扫描在 ``admin_stats_service``。"""
    return await admin_stats_service.largest_files(db, limit)


@router.get("/integrity-check")
async def integrity_check(
    db: AsyncSession = Depends(get_db),
    force: bool = Query(
        False,
        description=(
            "强制重新扫描（跳过 30s 短 TTL 缓存）；治理页「重新检查」按钮传 true。"
            "默认 false 时命中缓存，返回结构不变"
        ),
    ),
    verify_hash: bool = Query(
        False,
        description=(
            "深度校验：比对 DB 中 file_size / content_hash（Rust sidecar 开启 --hash "
            "并行校验；未配置 sidecar 时 Python 逐文件 SHA-256）。耗时随文件体积增长，"
            "默认 false；开启时不走缓存"
        ),
    ),
) -> dict:
    """数据完整性检查（缺文件 / 孤立文件；可选深度校验大小与 SHA-256）；默认短 TTL 缓存。"""
    return await admin_stats_service.integrity_check(db, force=force, verify_hash=verify_hash)


@router.get("/check-duplicate")
async def check_duplicate(
    hash: str = Query(..., min_length=64, max_length=64, description="文件 SHA-256 哈希"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """检查指定 SHA-256 的文件是否已存在（上传前去重）；查询在 ``inspiration_service``。"""
    return await inspiration_service.check_duplicate_hash(db, hash)


@router.get("/find-duplicates")
async def find_duplicates(db: AsyncSession = Depends(get_db)) -> dict:
    """检测完全重复的素材（SHA-256 相同）；查询在 ``admin_stats_service``。"""
    return await admin_stats_service.find_duplicates(db)


# ============ 数据导出 / 趋势 / 人物频次 ============


@router.get("/export")
async def export_inspirations(db: AsyncSession = Depends(get_db)) -> Response:
    """导出全部未删除素材为 CSV（UTF-8 BOM，浏览器直接下载）；内容在 ``admin_stats_service``。"""
    filename, text = await admin_stats_service.export_inspirations_csv(db)
    return Response(
        content="\ufeff" + text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/trend")
async def inspiration_trend(
    days: int = Query(30, ge=1, le=365, description="统计最近 N 天"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """按天统计新增素材数量（近 N 天）；查询在 ``admin_stats_service`` 里。"""
    return await admin_stats_service.query_inspiration_trend(db, days)


@router.get("/person-frequency")
async def person_frequency(
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """按关联素材数量降序返回人物（博主+模特合并）；查询在 ``admin_stats_service``。"""
    return await admin_stats_service.person_frequency(db, limit)


@router.get("/audit-logs")
async def audit_logs(
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """按时间倒序返回破坏性操作审计日志；查询在 ``audit_service``。"""
    return await audit_service.query_audit_logs(db, limit)


@router.post("/near-duplicates")
async def near_duplicates(
    payload: NearDuplicateScanRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """检测视觉近似重复的图片素材（感知哈希分组），仅返回候选、不删除。

    与「重复文件」（SHA-256 精确重复）互补：本接口识别字节不同但视觉相似的
    近似重复（不同压缩/缩放/水印），由前端并排预览后人工确认删除。

    扫描规则：全库图片**随机抽样**（每次覆盖不同素材）；感知哈希缓存在
    inspirations.phash。**本接口只读缓存、不在请求内补算**（实测补 300 张要 34 秒，
    超过前端 30 秒上限，用户会看到「扫描失败」而后端其实跑完了）。返回里的
    `missing` / `cache_complete` 说明缓存是否已就绪：未就绪时用
    `POST /api/admin/phash-backfill` 起后台任务一次性补齐。
    """
    from app.services.near_duplicate_service import scan_near_duplicates

    return await scan_near_duplicates(db, limit=payload.limit, threshold=payload.threshold)


@router.post("/phash-backfill")
async def phash_backfill(
    force: bool = Query(False, description="整库重算（哈希来源变更后用）"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """创建「感知哈希缓存补齐」后台任务（近似重复扫描的前置）。

    扫描接口**只读缓存**（不再限时补算：实测补 300 张要 34 秒，超过前端 30 秒上限），
    缺口全部由本任务补齐。幂等：已有 pending/running 同类任务时返回该任务
    （`reused=true`）不重复入队；缓存已完整时返回 400。返回 200 而非 201：本接口是
    「确保缓存就绪」的幂等语义，复用既有任务同样算成功。

    Args:
        force: 整库重算（含已缓存行）。哈希来源从原图换成缩略图后必须跑一次——
            两种来源的哈希不同口径（同图中位差 31 位），混在一起会让真重复对被判成
            不相似。此时缓存已完整也不返回 400。
    """
    from app.services.task_runner import create_phash_backfill_task

    created = await create_phash_backfill_task(db, force=force)
    if created["task_id"] is None:
        if created["total"] == 0:
            raise HTTPException(status_code=400, detail="哈希缓存已完整，无需补齐")
    total = created["total"]
    return {
        **created,
        "message": (
            f"已有补齐任务在跑（#{created['task_id']}，待补约 {total} 张），可在任务中心查看进度"
            if created["reused"]
            else f"已创建哈希缓存补齐任务（{total} 张），可在任务中心查看进度"
        ),
    }


# ============ 向量化管理（一键回填缺失向量） ============


@router.get("/vector-stats")
async def vector_stats(db: AsyncSession = Depends(get_db)) -> dict:
    """向量化状态统计；查询在 ``admin_stats_service``。"""
    return await admin_stats_service.vector_stats(db)


# ============ 手机图剪裁（一键裁剪手动上传的竖屏截图） ============

# ── 管理维护操作（实现见 services/admin_ops_service.py）──


@router.post("/cleanup-orphans")
async def cleanup_orphan_files(dry_run: bool = False) -> dict:
    """删除所有孤立文件（磁盘上有但数据库无记录的文件）。"""
    return await cleanup_orphan_files_service(dry_run=dry_run)


@router.post("/batch-delete")
async def batch_delete(payload: dict, db: AsyncSession = Depends(get_db)) -> dict:
    """批量删除素材（任务队列）。"""
    return await batch_delete_service(payload, db)


@router.post("/batch-unmark-ai")
async def batch_unmark_ai(payload: dict, db: AsyncSession = Depends(get_db)) -> dict:
    """批量将疑似 AI 素材重新标记为非 AI。"""
    return await batch_unmark_ai_service(payload, db)


@router.post("/deduplicate")
async def deduplicate_files(db: AsyncSession = Depends(get_db)) -> dict:
    """智能去重（任务队列）。"""
    return await deduplicate_files_service(db)


@router.post("/vector-backfill")
async def vector_backfill(
    payload: VectorBackfillRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """一键为缺失向量的素材创建向量回填任务。"""
    return await vector_backfill_service(payload, db)


@router.post("/crop-phone-screenshots/scan")
async def crop_phone_screenshots_scan(
    payload: PhoneCropRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """扫描手机图剪裁候选（只读）。"""
    return await crop_phone_screenshots_scan_service(payload, db)


@router.post("/crop-phone-screenshots/apply")
async def crop_phone_screenshots_apply(
    payload: PhoneCropApplyRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """按勾选确认的素材执行手机图剪裁。"""
    return await crop_phone_screenshots_apply_service(payload, db)
