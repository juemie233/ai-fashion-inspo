"""应用内更新：给手机端提供「最新版本 + 安装包下载」。

为什么需要它：手机是自己构建的 APK，没有应用商店，用户不主动看仓库就不知道有新版本。
这里只做两件事：
- `GET /api/app/release`：读入库的 `backend/app_release.json`，返回版本号与下载地址；
- `GET /api/app/download`：从 `storage/app_release/` 里取 APK 返回附件下载。

安全边界：
- 下载只允许 `storage/app_release/` 目录下的 `.apk`（glob 取值 + 拒绝路径分隔符），
  不接受调用方拼接路径，避免路径穿越；
- 只读接口，不涉及破坏性操作；API_KEY 开启时由全局中间件统一校验。
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from app.config import settings

router = APIRouter(prefix="/api/app", tags=["app"])

"""发布清单：入库文件（不是运行时产物）。字段见 §4.3 规划文档。"""
RELEASE_FILE = Path(__file__).resolve().parents[2] / "app_release.json"

"""APK 存放目录：不入库（.gitignore），由发版时手工/脚本放入。"""
APK_DIR = settings.storage_root / "app_release"


def _load_release() -> dict:
    """读发布清单并校验必要字段；缺失或损坏一律 404（手机端按「无更新」处理）。"""
    if not RELEASE_FILE.is_file():
        raise HTTPException(status_code=404, detail="未配置发布信息（backend/app_release.json）")
    try:
        data = json.loads(RELEASE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=404, detail=f"发布清单不可读：{exc}") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=404, detail="发布清单格式不正确")
    version = str(data.get("version") or "").strip()
    try:
        version_code = int(data.get("version_code") or 0)
    except (TypeError, ValueError):
        version_code = 0
    if not version or version_code <= 0:
        raise HTTPException(status_code=404, detail="发布清单缺少 version / version_code")
    return {
        "version": version,
        "version_code": version_code,
        "notes": (str(data.get("notes") or "").strip() or None),
        "released_at": (str(data.get("released_at") or "").strip() or None),
    }


def _apk_for(version: str) -> Path | None:
    """只找与版本号精确匹配的 APK，绝不回退到其他版本。"""
    if not APK_DIR.is_dir():
        return None
    exact = APK_DIR / f"fashion-inspo-{version}.apk"
    return exact if exact.is_file() else None


def _latest_apk() -> Path | None:
    """取 APK 目录里按 mtime 最新的安装包；仅用于不带 version 的下载。"""
    if not APK_DIR.is_dir():
        return None
    apks = sorted(
        (p for p in APK_DIR.glob("*.apk") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return apks[0] if apks else None


@router.get("/release")
async def latest_release() -> dict:
    """最新版本信息（手机端启动时静默比对 version_code）。"""
    data = _load_release()
    apk = _apk_for(data["version"])
    return {
        **data,
        "download_url": f"/api/app/download?version={data['version']}",
        "apk_available": apk is not None,
    }


@router.get("/download")
async def download_apk(
    version: str | None = Query(None, max_length=32, description="版本号（缺省取最新 APK）"),
) -> FileResponse:
    """下载 APK（附件）。只返回 `storage/app_release/` 下的安装包。"""
    if version is None:
        apk = _latest_apk()
        if apk is None:
            raise HTTPException(
                status_code=404,
                detail="安装包不存在（请把 APK 放进 storage/app_release/）",
            )
        return FileResponse(
            apk,
            media_type="application/vnd.android.package-archive",
            filename=apk.name,
        )
    # 拒绝任何路径分隔符：version 只用于拼文件名，不能让它逃出目录
    if "/" in version or "\\" in version or ".." in version:
        raise HTTPException(status_code=400, detail="版本号不合法")
    apk = _apk_for(version)
    if apk is None:
        raise HTTPException(status_code=404, detail="安装包不存在（请把 APK 放进 storage/app_release/）")
    return FileResponse(
        apk,
        media_type="application/vnd.android.package-archive",
        filename=apk.name,
    )
