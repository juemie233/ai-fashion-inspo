"""图片和缩略图的静态文件服务路由。"""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models.inspiration import Inspiration
from app.services import ai_analysis_service, video_service

router = APIRouter(prefix="/api/files", tags=["files"])

# 扩展名 → 强制 Content-Type 白名单：只允许图片/视频媒体，杜绝把误入库的
# HTML/SVG 等按 text/html 返回（存储型 XSS 的第二道防线，配合 nosniff）。
_MEDIA_EXT_TO_TYPE = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".gif": "image/gif",
    ".mp4": "video/mp4", ".mov": "video/quicktime", ".avi": "video/x-msvideo",
    ".mkv": "video/x-matroska", ".webm": "video/webm",
}


# 注意：本路由必须注册在下方「/{file_path:path}」通配路由之前，
# 否则 /api/files/keyframes/{id} 会被通配路由抢先匹配
@router.get("/keyframes/{inspiration_id}")
async def list_keyframes(inspiration_id: str, db: AsyncSession = Depends(get_db)) -> dict:
    """返回视频素材的关键帧 URL 列表（按时间序）。

    行为:
        - 非视频素材返回空 frames 列表（不报错，前端无需特判）；
        - 视频素材首次访问时懒提取关键帧（ffmpeg 幂等提取，
          失败静默降级返回空列表，不阻断页面渲染）；
        - 帧文件本体由下方通配静态路由提供（storage/keyframes 在 storage_root 下，
          .jpg 在媒体扩展名白名单内）。
    """
    insp = await db.get(Inspiration, inspiration_id)
    if insp is None:
        raise HTTPException(status_code=404, detail="素材未找到")
    if insp.media_type != "video":
        return {"inspiration_id": inspiration_id, "media_type": insp.media_type, "frames": []}

    # 始终走 extract_keyframes：它内部会校验 meta 中的算法版本/抽帧参数/视频指纹，
    # 有效缓存直接复用，缓存过期则重抽。只读 get_keyframes 会绕过校验导致旧帧滞留。
    frames = await video_service.extract_keyframes(insp)
    urls = [f"/api/files/keyframes/{inspiration_id}/{f.name}" for f in frames]
    timestamp_map = video_service.get_keyframe_timestamp_map(inspiration_id)
    current_meta = video_service.get_keyframes_metadata(inspiration_id)
    snapshot = await ai_analysis_service.get_latest_video_frame_snapshot(db, inspiration_id)
    if snapshot is not None:
        snap_fp = snapshot.get("keyframes_fingerprint")
        if isinstance(snap_fp, dict):
            current_fp = video_service.keyframes_fingerprint_from_meta(current_meta)
            if current_fp is None or snap_fp != current_fp:
                snapshot = None
        elif current_meta is not None:
            # 旧快照无指纹：逐帧比对时间戳，防止参数/视频变化重抽后旧标签错配新帧
            for frame in snapshot.get("frames", []):
                name = frame.get("frame_name")
                if not isinstance(name, str) and isinstance(frame.get("frame_path"), str):
                    name = frame["frame_path"].rsplit("/", 1)[-1]
                snap_ts = frame.get("timestamp_seconds")
                cur_ts = timestamp_map.get(name) if isinstance(name, str) else None
                if (
                    isinstance(snap_ts, (int, float))
                    and isinstance(cur_ts, (int, float))
                    and abs(float(snap_ts) - float(cur_ts)) > 0.5
                ):
                    snapshot = None
                    break
    analysis_by_name: dict[str, dict] = {}
    if snapshot:
        for frame in snapshot.get("frames", []):
            name = frame.get("frame_name")
            if not isinstance(name, str) and isinstance(frame.get("frame_path"), str):
                name = frame["frame_path"].rsplit("/", 1)[-1]
            if isinstance(name, str) and name:
                analysis_by_name[name] = frame
    items: list[dict] = []
    for frame_path, url in zip(frames, urls, strict=True):
        analyzed = analysis_by_name.get(frame_path.name)
        # 参与分析的帧优先用分析时记录的时间戳（保证点击标签定位到 AI 实际看的那一帧）；
        # 未参与分析的帧用当前关键帧元数据时间戳
        timestamp = (
            analyzed.get("timestamp_seconds") if analyzed else None
        ) or timestamp_map.get(frame_path.name)
        items.append({
            "name": frame_path.name,
            "url": url,
            "timestamp_seconds": timestamp,
            "in_analysis": analyzed is not None,
            "analysis_frame_index": analyzed.get("frame_index") if analyzed else None,
            "analysis_status": (
                ("success" if analyzed.get("success") else "failed") if analyzed else None
            ),
            "tags": analyzed.get("tags", []) if analyzed else [],
            "error": analyzed.get("error") if analyzed else None,
        })
    analysis_info = None
    if snapshot:
        analysis_info = {
            "log_id": snapshot["log_id"],
            "model_name": snapshot["model_name"],
            "created_at": snapshot["created_at"],
            "duration_seconds": snapshot.get("duration_seconds"),
            "frame_count": snapshot["frame_count"],
            "success_count": snapshot["success_count"],
            "failed_count": snapshot["failed_count"],
        }
    meta = video_service.get_keyframes_metadata(inspiration_id)
    duration_seconds = (
        meta.get("duration_seconds") if isinstance(meta, dict) else None
    )
    if duration_seconds is None and snapshot:
        duration_seconds = snapshot.get("duration_seconds")
    return {
        "inspiration_id": inspiration_id,
        "media_type": "video",
        "count": len(urls),
        "frames": urls,
        "duration_seconds": duration_seconds,
        "items": items,
        "analysis": analysis_info,
    }


@router.get("/{file_path:path}")
async def serve_file(file_path: str) -> FileResponse:
    """提供存储文件的访问。例如 /api/files/images/2026-08/abc123.jpg"""
    root = settings.storage_root.resolve()
    full_path = (settings.storage_root / file_path).resolve()

    # 安全检查：确保解析后的路径仍在 storage_root 下。
    # 用 is_relative_to 而非字符串 startswith：前缀比较会被
    # 「storage 开头的兄弟目录」（如 ../storage_backup）绕过。
    try:
        if not full_path.is_relative_to(root):
            raise HTTPException(status_code=403, detail="访问被拒绝")
    except (ValueError, OSError):
        raise HTTPException(status_code=400, detail="无效路径") from None

    if not full_path.exists() or not full_path.is_file():
        raise HTTPException(status_code=404, detail="文件未找到")

    # 只允许提供白名单内的图片/视频扩展名，并强制对应 MIME 类型
    media_type = _MEDIA_EXT_TO_TYPE.get(full_path.suffix.lower())
    if media_type is None:
        raise HTTPException(status_code=404, detail="文件未找到")

    # nosniff：防止浏览器按内容嗅探，把非图片文件当 HTML/SVG 渲染执行
    return FileResponse(
        full_path,
        media_type=media_type,
        headers={"X-Content-Type-Options": "nosniff"},
    )
