"""AI 子路由：质量审核相关接口（业务查询下沉 quality_dashboard_service）。"""

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inspiration import Inspiration
from app.services.ollama_utils import is_ollama_running, start_ollama

from app.config import settings
from app.database import get_db
from app.routers.ai_shared import _update_env_file
from app.services.quality_dashboard_service import (
    export_quality_csv_content,
    quality_gray as quality_gray_service,
    quality_prompt_ab as quality_prompt_ab_service,
    quality_stats as quality_stats_service,
    quality_stats_by_source as quality_stats_by_source_service,
)

router = APIRouter()

__all__ = [
    "batch_quality_check",
    "export_quality_csv",
    "quality_gray",
    "quality_prompt_ab",
    "quality_stats",
    "quality_stats_by_source",
    "recheck_quality",
]


@router.get("/manual-upload-auto-approve")
async def get_manual_upload_auto_approve() -> dict[str, bool]:
    """获取手动上传素材是否默认免审核的配置。"""
    return {"enabled": settings.manual_upload_auto_approve}


@router.put("/manual-upload-auto-approve")
async def set_manual_upload_auto_approve(
    enabled: bool = Query(...),
    persist: bool = Query(True, description="是否持久化写入 .env 文件"),
) -> dict[str, str | bool]:
    """设置手动上传素材是否默认免审核。"""
    settings.manual_upload_auto_approve = enabled
    if persist:
        await _update_env_file({"MANUAL_UPLOAD_AUTO_APPROVE": "true" if enabled else "false"})
    return {"enabled": enabled, "message": "手动上传免审核已" + ("开启" if enabled else "关闭")}


@router.post("/quality-check")
async def batch_quality_check(
    limit: int = Query(50, ge=1, le=5000),
    random: bool = Query(False, description="是否随机抽取素材（含已审查）"),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str | int]:
    """批量审核素材（默认只审核图片，视频由配置 quality_review_include_video 控制）。

    默认只处理图片；打开 quality_review_include_video 后视频从关键帧均匀采样多帧送审。
    审核结果直接写回 quality_status。
    已改造为数据库驱动任务队列：创建任务记录后立即返回 task_id，
    由独立 worker 进程异步执行，前端轮询 GET /api/tasks/{task_id} 获取进度。

    参数:
        limit: 最多审核的素材数量。上限 5000——批量导入（如 f2 抖音素材）后常有
            上万条待审核，200 的上限需要点几十次；实测审核约 12.5 秒/张，
            5000 条在单并发下约 17 小时，任务支持在任务管理页**暂停/取消**
            （每批检查一次状态，已判定结果保留）。
        random: 为 True 时随机抽取 limit 个素材（含已审查，会覆盖重审）；
            为 False 时按默认顺序取前 limit 个待审核（pending）素材。
    """
    # 提交前检查 Ollama 是否运行
    if not await is_ollama_running():
        await start_ollama()

    from app.services.task_runners.quality_check import quality_review_media_types

    # 默认只抽图片；视频是否参与由配置决定
    media_types = quality_review_media_types()
    # 随机复审抽取所有可审核素材（含已审查），普通审核仅取 pending；均排除垃圾桶素材
    stmt = select(Inspiration.id).where(
        Inspiration.media_type.in_(media_types),
        Inspiration.deleted_at.is_(None),
    )
    if random:
        stmt = stmt.order_by(func.random())
    else:
        stmt = stmt.where(Inspiration.quality_status == "pending")
    result = await db.execute(stmt.limit(limit))
    ids = [r[0] for r in result.all()]

    if not ids:
        return {"message": "没有可审核的素材", "count": 0}

    from app.services.task_runner import create_quality_check_task

    task = await create_quality_check_task(db, ids, random=random)

    return {
        "message": f"已提交 {len(ids)} 个素材进行质量审核",
        "count": len(ids),
        "task_id": task.id,
    }


@router.post("/quality-recheck")
async def recheck_quality(db: AsyncSession = Depends(get_db)) -> dict[str, str | int]:
    """重新审核所有已通过（approved）的可审核素材（图片 + 按配置包含视频）。

    将 approved 重置为 pending 后提交任务队列批量审核，用最新审核标准重新判定。
    用于修正审核标准升级后历史素材的误判（如「只有腿部」被误判为通过）。
    """
    # 提交前检查 Ollama 是否运行
    if not await is_ollama_running():
        await start_ollama()

    from app.services.task_runners.quality_check import quality_review_media_types

    # 与 /quality-check 同一媒体类型口径：视频是否参与由配置决定，
    # 重新审核不能硬编码只处理图片。
    media_types = quality_review_media_types()
    result = await db.execute(
        update(Inspiration)
        .where(
            Inspiration.media_type.in_(media_types),
            Inspiration.quality_status == "approved",
            Inspiration.deleted_at.is_(None),
        )
        .values(
            quality_status="pending",
            quality_reason=None,
            # 旧原因码也必须清空，否则重新判定前的 pending 窗口仍会被原因筛选/统计计入
            quality_reason_code=None,
        )
    )
    await db.commit()
    reset_count = result.rowcount

    if not reset_count:
        return {"message": "没有已通过的素材可重新审核", "count": 0}

    # 提交所有待审核素材（含刚重置的），由 worker 异步执行
    items_result = await db.execute(
        select(Inspiration.id).where(
            Inspiration.quality_status == "pending",
            Inspiration.media_type.in_(media_types),
            Inspiration.deleted_at.is_(None),
        )
    )
    ids = [r[0] for r in items_result.all()]

    from app.services.task_runner import create_quality_check_task

    task = await create_quality_check_task(db, ids)

    return {
        "message": f"已重置 {reset_count} 个已通过素材，重新提交 {len(ids)} 个待审核",
        "count": len(ids),
        "task_id": task.id,
    }


@router.get("/quality-stats-by-source")
async def quality_stats_by_source(db: AsyncSession = Depends(get_db)) -> dict[str, object]:
    """按素材来源统计审核通过率。"""
    return await quality_stats_by_source_service(db)


@router.post("/quality-corrections")
async def create_quality_correction(payload: dict, db: AsyncSession = Depends(get_db)) -> dict:
    """提交误判反馈。"""
    inspiration_id = str(payload.get("inspiration_id") or "").strip()
    corrected_status = str(payload.get("corrected_status") or "").strip()
    if not inspiration_id:
        raise HTTPException(status_code=400, detail="请提供 inspiration_id")
    from app.services.quality_correction import record_correction

    try:
        return await record_correction(
            db,
            inspiration_id,
            corrected_status,
            reason_code=payload.get("reason_code") or None,
            note=payload.get("note") or None,
        )
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.get("/quality-corrections")
async def list_quality_corrections(
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """分页列出误判反馈。"""
    from app.services.quality_correction import list_corrections

    items, total = await list_corrections(db, page=page, size=size)
    return {"items": items, "total": total, "page": page, "size": size}


@router.get("/quality-corrections/stats")
async def quality_correction_stats(db: AsyncSession = Depends(get_db)) -> dict:
    """误判反馈统计。"""
    from app.services.quality_correction import correction_stats

    return await correction_stats(db)


@router.get("/quality-export.csv")
async def export_quality_csv(db: AsyncSession = Depends(get_db)) -> Response:
    """导出质量审核结果 CSV。"""
    csv_bytes = await export_quality_csv_content(db)
    return Response(
        content=csv_bytes,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="quality_reviews.csv"'},
    )


@router.get("/quality-prompt-ab")
async def quality_prompt_ab(db: AsyncSession = Depends(get_db)) -> dict[str, object]:
    """按 prompt 指纹对比审核结果。"""
    return await quality_prompt_ab_service(db)


@router.get("/quality-gray")
async def quality_gray(
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """列出灰区素材。"""
    return await quality_gray_service(limit, db)


@router.get("/quality-stats")
async def quality_stats(
    include_trashed: bool = Query(
        False, description="是否把已入垃圾桶的素材计入统计（自动入垃圾桶开启时会用到）"
    ),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    """质量审核统计。"""
    return await quality_stats_service(include_trashed, db)
