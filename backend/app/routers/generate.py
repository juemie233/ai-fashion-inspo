"""本地出图（ComfyUI）的 REST 接口。

设计约束（见 docs/features/ComfyUI出图接入方案.md 第 6 节）：

- 前端**不直连** ComfyUI（8188 无鉴权），所有交互经这里；
- 提交立即返回 ``run_id + task_id``，跑图在 worker 里异步执行；
- 候选图读取走本路由的 `/candidates/{filename}`，文件名做白名单校验（防路径穿越）；
- 不做任何不可恢复删除：`DELETE /runs/{id}` 只删本批次自己生成的候选文件，
  已入库素材不受影响（所以不进破坏性接口清单）。
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models.generation import GenerationRun
from app.schemas.generation import (
    GenerationConfirm,
    GenerationRunCreate,
    GenerationRunPatch,
    PromptPreviewRequest,
    PromptVisionRequest,
)
from app.services import generation_service
from app.services import qwen4_vision
from app.services.comfyui import probe as probe_service
from app.services.comfyui import prompt_builder

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/generate", tags=["generate"])


def _visible_model_specs() -> list[tuple[str, dict]]:
    """对前端可见的档位：云端档位在未启用/未配置 key 时隐藏（不建任务、不入队）。"""
    allowed_ark = {
        item.strip()
        for item in (settings.ark_model_allowlist or "").split(",")
        if item.strip()
    }
    return [
        (key, spec)
        for key, spec in probe_service.MODEL_SPECS.items()
        if str(spec.get("provider") or "comfyui") != "ark"
        or (
            settings.ark_enabled
            and bool(settings.ark_api_key)
            and (not allowed_ark or key in allowed_ark)
        )
    ]


def _pricing_fields(spec: dict) -> dict:
    """云端计费元数据：输入图单价、首张免费数、输出像素档位。

    前端据此展示「多张输入图也收费」和最终估算；不在前端硬编码价格。
    """
    return {
        # 兼容旧字段：默认输出图单价；按尺寸计费时以 output_price_tiers 为准
        "cost_per_image_cny": spec.get("cost_per_image_cny"),
        "cost_per_input_image_cny": spec.get("cost_per_input_image_cny", 0.0),
        "free_input_images": spec.get("free_input_images", 0),
        "output_price_tiers": spec.get("output_price_tiers") or [],
    }


@router.get("/status")
async def generate_status() -> dict:
    """就绪状态：ComfyUI 是否可用、哪些模型就位、Ollama 占了显存。

    前端据此决定「运行」按钮是否可点，并在不可用时给出中文引导（不是点了才失败）。
    """
    status = await probe_service.probe()
    data = status.to_dict()
    data["models_meta"] = {
        key: {
            "label": spec["label"],
            "short_label": spec.get("short_label") or spec["label"],
            "description": spec.get("description"),
            "badge": spec.get("badge"),
            "model_id": spec.get("model_id"),
            "kind": spec["kind"],
            "defaults": spec["defaults"],
            # 未审查档位必须在选择前就能看出来（前端据此打标 + 弹风险提示）
            "uncensored": bool(spec.get("uncensored")),
            "notice": spec.get("notice"),
            "provider": str(spec.get("provider") or "comfyui"),
            **_pricing_fields(spec),
            "supports_seed": spec.get("supports_seed", True),
            "supports_negative": spec.get("supports_negative", True),
            "requires_upload": bool(spec.get("requires_upload")),
            # 多姿态上限走配置（默认 10）：前端据此限制云端可选的姿态数
            "max_poses": (
                settings.seedream_max_poses
                if str(spec.get("provider") or "comfyui") == "ark"
                else spec.get("max_poses")
            ),
            "max_refs": spec.get("max_refs"),
        }
        for key, spec in _visible_model_specs()
    }
    return data


@router.get("/models")
async def generate_models() -> dict:
    """可用模型档位与默认参数（前端填默认值、显示预期耗时）。"""
    return {
        "items": [
            {
                "key": key,
                "label": spec["label"],
                "short_label": spec.get("short_label") or spec["label"],
                "description": spec.get("description"),
                "badge": spec.get("badge"),
                "model_id": spec.get("model_id"),
                "kind": spec["kind"],
                "defaults": spec["defaults"],
                "max_pixels": spec.get("max_pixels"),
                "vram_gib": spec.get("vram_gib"),
                "uncensored": bool(spec.get("uncensored")),
                "notice": spec.get("notice"),
                "provider": str(spec.get("provider") or "comfyui"),
                **_pricing_fields(spec),
                "supports_seed": spec.get("supports_seed", True),
                "supports_negative": spec.get("supports_negative", True),
                "requires_upload": bool(spec.get("requires_upload")),
                "max_poses": (
                    settings.seedream_max_poses
                    if str(spec.get("provider") or "comfyui") == "ark"
                    else spec.get("max_poses")
                ),
                "max_refs": spec.get("max_refs"),
            }
            for key, spec in _visible_model_specs()
        ],
        "limits": {
            "max_count": generation_service.MAX_COUNT,
            "max_pixels": generation_service.MAX_PIXELS,
            "max_steps": generation_service.MAX_STEPS,
        },
    }


@router.post("/runs")
async def create_run(
    payload: GenerationRunCreate, db: AsyncSession = Depends(get_db)
) -> dict:
    """提交出图批次（立即返回，任务在 worker 里执行）。"""
    return await generation_service.create_run(db, payload.model_dump())


@router.get("/runs")
async def list_runs(
    page: int = Query(1, ge=1),
    size: int | None = Query(None, ge=1, le=100),
    limit: int | None = Query(None, ge=1, le=100, deprecated=True),
    kind: str | None = Query(None, pattern="^(t2i|i2i)$"),
    model_key: str | None = Query(None, max_length=32),
    status: str | None = Query(None, max_length=16),
    has_imported: bool | None = Query(None, description="只看已入库 / 未入库的批次"),
    favorite: bool | None = Query(None, description="只看已收藏 / 未收藏的批次"),
    q: str | None = Query(None, max_length=200, description="关键字：描述或负面词"),
    reference_id: str | None = Query(None, max_length=64, description="参考素材 id"),
    since: datetime | None = Query(None, description="创建时间 >=（ISO 8601）"),
    until: datetime | None = Query(None, description="创建时间 <（ISO 8601）"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """生成历史：分页 + 筛选 + 列表增强（缩略图条 / 已入库张数 / 目录是否已清理）。

    为什么保留 `limit`：这是老前端的调用方式（也是既有测试的写法），语义等价于
    `size`；新前端一律用 `size` + `page`。

    Returns:
        ``{"items", "total", "page", "size"}``。
    """
    page_size = size or limit or 20
    return await generation_service.list_runs(
        db,
        page=page,
        size=page_size,
        kind=kind,
        model_key=model_key,
        status=status,
        has_imported=has_imported,
        favorite=favorite,
        q=q,
        reference_id=reference_id,
        since=since,
        until=until,
    )


@router.patch("/runs/{run_id}")
async def patch_run(
    run_id: int,
    payload: GenerationRunPatch,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """更新批次的用户标注：收藏 / 命名 / 备注（收藏的批次不参与过期清理）。

    `favorite=False` 是「取消收藏」而不是「不改」；要清空命名/备注请传
    `clear_title=true` / `clear_note=true`（`null` 在这套语义里表示「本次不改」）。

    Returns:
        更新后的批次摘要（与列表项同形）。
    """
    return await generation_service.update_run_meta(
        db,
        run_id,
        favorite=payload.favorite,
        title=payload.title,
        note=payload.note,
        clear_title=payload.clear_title,
        clear_note=payload.clear_note,
    )


@router.post("/runs/{run_id}/auto-title")
async def auto_title(run_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """用本地模型给这批起一个 ≤20 字的中文标题（返回建议，不写库）。

    模型不可用/超时/输出为空时自动回退为「描述前 20 字」并标记 `source=fallback`，
    前端据此提示用户「可以自己改」。
    """
    return await generation_service.auto_title_for_run(db, run_id)


@router.get("/runs/export")
async def export_runs(
    fmt: str = Query("csv", pattern="^(csv|json)$"),
    kind: str | None = Query(None, pattern="^(t2i|i2i)$"),
    model_key: str | None = Query(None, max_length=32),
    status: str | None = Query(None, max_length=16),
    has_imported: bool | None = Query(None),
    favorite: bool | None = Query(None),
    q: str | None = Query(None, max_length=200),
    reference_id: str | None = Query(None, max_length=64),
    since: datetime | None = Query(None),
    until: datetime | None = Query(None),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """导出生成历史（CSV / JSON），筛选参数与列表接口一致。

    CSV 带 UTF-8 BOM（Excel 直接打开中文不乱码）；最多导出 5000 行。
    """
    filename, text = await generation_service.export_runs(
        db,
        fmt=fmt,
        kind=kind,
        model_key=model_key,
        status=status,
        has_imported=has_imported,
        favorite=favorite,
        q=q,
        reference_id=reference_id,
        since=since,
        until=until,
    )
    if fmt == "json":
        return Response(
            content=text,
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    return Response(
        content="\ufeff" + text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/runs/stats")
async def run_stats(
    days: int = Query(30, ge=0, le=365, description="统计窗口天数；0 = 全部历史"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """近 N 天出图统计（历史区顶部数字卡）：批次/张数/入库率/平均耗时/失败率/档位分布。"""
    return await generation_service.run_stats(db, days)


@router.get("/runs/{run_id}")
async def get_run(run_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """批次详情 + 候选图列表（含是否已入库）。"""
    return await generation_service.list_candidates(db, run_id)


@router.get("/runs/{run_id}/candidates/{filename}")
async def get_candidate(
    run_id: int,
    filename: str,
    w: int = Query(0, ge=0, le=1024, description="缩略图宽度；0 = 返回原图"),
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    """读取候选图文件（原图或缩略图）。

    `w>0` 时返回 256px 级别的 JPEG 缩略图（首次请求生成并缓存到批次目录下的
    ``.thumbs/``，随批次目录一起被清理）。为什么需要它：候选图是 1.6 MB 的 1024² PNG，
    历史列表一屏 20 行全用原图 ≈ 75 MB（实测），缩略图约 20 KB/张。
    """
    run = await db.get(GenerationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="出图批次不存在")
    if not run.batch_dir:
        # 批次刚建、目录还没定（batch_dir 在 create_run 里 flush 后写入）→ 直接 404，
        # 否则 settings.storage_root / "" 会把 storage 根当成批次目录
        raise HTTPException(status_code=404, detail="该批次还没有候选目录")
    # 白名单：只允许纯文件名（拒绝 ../ 与绝对路径）
    safe_name = Path(filename).name
    if safe_name != filename or not safe_name.endswith(".png"):
        raise HTTPException(status_code=400, detail="非法的文件名")
    path = settings.storage_root / run.batch_dir / safe_name
    if not path.exists():
        raise HTTPException(status_code=404, detail="候选图不存在")
    if w <= 0:
        return FileResponse(path, media_type="image/png")

    # 生成/复用缩略图放线程池：Pillow 解码 1.6 MB PNG 约 10~20 ms，别占事件循环
    thumb = await asyncio.to_thread(generation_service.ensure_thumbnail, path, w)
    if thumb is None:
        # Pillow 解不开（损坏图）：退回原图，至少不会 500
        return FileResponse(path, media_type="image/png")
    return FileResponse(thumb, media_type="image/jpeg")


@router.post("/runs/{run_id}/confirm")
async def confirm_import(
    run_id: int, payload: GenerationConfirm, db: AsyncSession = Depends(get_db)
) -> dict:
    """把选中的候选图入库（生成图来源=generated，标记疑似 AI 生成）。

    本地 ComfyUI 与云端 Seedream 出图均默认通过质量审核。
    """
    kwargs = {
        "tag_ids": payload.tag_ids,
        "caption_from_prompt": payload.caption_from_prompt,
    }
    # 老客户端不传该字段时保持原调用形状；只有本地出图标记了色情才追加参数。
    if payload.pornographic_filenames:
        kwargs["pornographic_filenames"] = payload.pornographic_filenames
    return await generation_service.confirm_import(
        db,
        run_id,
        payload.filenames,
        **kwargs,
    )


@router.post("/runs/{run_id}/retry")
async def retry_run(
    run_id: int,
    seed: int = Query(0, description="0=随机新 seed；>0 复现指定 seed"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """同参数再生成（新建批次，历史保留）。"""
    return await generation_service.retry_run(db, run_id, seed=seed)


# 多姿态分组 id 格式：与前端 _newGroupId 一致（32 位小写十六进制）
_GROUP_ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")


@router.post("/runs/{run_id}/regenerate")
async def regenerate_candidate(
    run_id: int,
    filename: str = Query(..., description="要重出的候选图文件名（如 02_seed-123456.png）"),
    seed: int = Query(0, description="新 seed；0=随机（沿用原 seed 会出同一张）"),
    db: AsyncSession = Depends(get_db),
    group_id: str | None = Query(
        None,
        description=(
            "可选：归入原多姿态组的 group id（32 位小写十六进制，与前端 _newGroupId 一致）；"
            "不传则新批次单独成行（旧行为）"
        ),
    ),
) -> dict:
    """单张换 seed 重出（新建只含 1 张的批次，不动原批次）。

    ``group_id`` 非空时透传到新批次，历史列表按原多姿态组归组；不传/传空串时
    保持旧行为（新批次 group_id=NULL，单独一行）。
    """
    normalized_group_id = (group_id or "").strip()
    if normalized_group_id and not _GROUP_ID_PATTERN.fullmatch(normalized_group_id):
        raise HTTPException(
            status_code=422,
            detail="group_id 必须是 32 位小写十六进制字符串（与前端 _newGroupId 格式一致）",
        )
    # 不传 group_id 时保持与旧代码完全相同的调用形状（兼容既有 mock/测试）
    if normalized_group_id:
        return await generation_service.regenerate_candidate(
            db, run_id, filename, seed, group_id=normalized_group_id
        )
    return await generation_service.regenerate_candidate(db, run_id, filename, seed)


@router.post("/runs/cleanup")
async def cleanup_runs(
    days: int | None = Query(None, ge=0, le=365, description="保留天数（缺省取配置 7 天）"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """清理过期候选目录（不动已入库素材与历史记录）。"""
    return await generation_service.cleanup_expired_runs(db, days)


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """取消批次：把队列任务标记为 cancelled（已出的图保留在候选区）。"""
    run = await db.get(GenerationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="出图批次不存在")
    if run.task_id:
        from app.models.task import TaskQueue

        task = await db.get(TaskQueue, run.task_id)
        if task is not None and task.status in ("pending", "running", "paused"):
            task.status = "cancelled"
    run.status = "cancelled"
    await db.commit()
    return {"run_id": run.id, "status": run.status}


@router.delete("/runs/{run_id}")
async def discard_run(run_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """丢弃批次：删除候选目录（不影响已入库素材）。"""
    return await generation_service.discard_run(db, run_id)


@router.post("/prompt/preview")
async def preview_prompt(
    payload: PromptPreviewRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """从素材的标签/正文/主色反推出图 prompt（分段返回，前端可逐段删改）。"""
    return await prompt_builder.build_prompt(db, payload.inspiration_ids)


@router.post("/prompt/vision")
async def preview_prompt_vision(
    payload: PromptVisionRequest, db: AsyncSession = Depends(get_db)
) -> dict:
    """用本地 Qwen4 视觉模型识别参考图，返回图生图描述（只做提示词辅助）。"""
    try:
        return await qwen4_vision.describe_reference_images(db, payload.inspiration_ids)
    except qwen4_vision.Qwen4VisionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
