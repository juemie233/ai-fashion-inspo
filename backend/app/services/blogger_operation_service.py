"""博主管理写/查询操作服务：列表编排、关注同步、头像设置、随机素材与人脸绑定。

从 ``app/routers/bloggers.py`` 下沉；路由层保留参数/上传解析与统一入口。
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.person_service import blogger_service
import asyncio


async def list_bloggers(
    page: Any,
    size: Any,
    search: Any,
    platform: Any,
    source: Any,
    sort: Any,
    order: Any,
    sort2: Any,
    order2: Any,
    rating_min: Any,
    face_registered_only: Any,
    grouped: Any,
    db: AsyncSession,
) -> dict:
    """路由业务体（由 bloggers 路由下沉）。"""
    items, total = await blogger_service.list_items(
        db,
        page=page,
        size=size,
        search=search,
        platform=platform,
        source=source,
        sort=sort,
        order=order,
        sort2=sort2,
        order2=order2,
        face_registered_only=face_registered_only,
        grouped=grouped,
        rating_min=rating_min,
    )
    # 人物组头像兜底：同组就是同一个人，主账号没有手动头像时用组内账号的
    # （否则「组里明明有人设过头像，折叠行却显示占位图」）
    for item in items:
        members = item.get("group_members") or []
        if not item.get("avatar_path"):
            item["avatar_path"] = next((m.get("avatar_path") for m in members if m.get("avatar_path")), None)

    return {"items": items, "total": total, "page": page, "size": size}


async def sync_douyin_follows_api(
    db: AsyncSession,
) -> dict:
    """路由业务体（由 bloggers 路由下沉）。"""
    from sqlalchemy import select

    from app.config import settings
    from app.models.task import TaskQueue
    from app.services.task_runners.douyin_follow_sync import (
        create_douyin_follow_sync_task,
    )

    if not str(settings.f2_like_user or "").strip():
        raise HTTPException(
            status_code=400,
            detail=(
                "请先在采集设置里填写「我的主页链接」（我的抖音主页链接或 sec_user_id），才能同步我的关注列表"
            ),
        )
    existing = await db.scalar(
        select(TaskQueue)
        .where(
            TaskQueue.type == "douyin_follow_sync",
            TaskQueue.status.in_(("pending", "running")),
        )
        .order_by(TaskQueue.id.desc())
    )
    if existing is not None:
        return {
            "task_id": existing.id,
            "message": "已有抖音关注同步任务正在运行",
        }
    task = await create_douyin_follow_sync_task(db)
    return {
        "task_id": task.id,
        "message": "已提交抖音关注同步任务",
    }


async def set_blogger_avatar_api(
    blogger_id: Any,
    file: Any,
    inspiration_id: Any,
    db: AsyncSession,
) -> dict:
    """路由业务体（由 bloggers 路由下沉）。"""
    from app.services.face_image import load_inspiration_image
    from app.services.person.avatar import set_blogger_avatar

    if bool(file) == bool(inspiration_id):
        raise HTTPException(status_code=400, detail="请二选一：从素材里选一张，或上传一张照片")

    if file is not None:
        from app.services.file_service import resolve_size_limit

        size_limit = resolve_size_limit(file.content_type)
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > size_limit:
                raise HTTPException(
                    status_code=400,
                    detail=(f"文件超过大小限制（{size_limit // (1024 * 1024)}MB，按媒体类型配置）"),
                )
            chunks.append(chunk)
        data = b"".join(chunks)
        if not data:
            raise HTTPException(status_code=400, detail="上传的文件为空")
        return await set_blogger_avatar(db, blogger_id, data, source="upload")

    # 从素材选择：必须属于该博主（避免借头像接口读别人的素材或任意素材）
    from sqlalchemy import select

    from app.models.inspiration import NOT_DELETED, Inspiration
    from app.models.person import InspirationBlogger

    row = (
        await db.execute(
            select(Inspiration)
            .join(InspirationBlogger, InspirationBlogger.inspiration_id == Inspiration.id)
            .where(
                Inspiration.id == inspiration_id,
                InspirationBlogger.blogger_id == blogger_id,
                NOT_DELETED,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=400, detail="该素材不存在、已删除或不属于这位博主")
    data, warning = await load_inspiration_image(row)
    if data is None:
        raise HTTPException(status_code=400, detail=f"这张素材无法用作头像：{warning}")
    return await set_blogger_avatar(db, blogger_id, data, source="inspiration")


async def blogger_random_inspirations(
    blogger_id: Any,
    size: Any,
    media_type: Any,
    quality_status: Any,
    tag_name: Any,
    rating_min: Any,
    unrated: Any,
    favorite: Any,
    face_matched: Any,
    db: AsyncSession,
) -> dict:
    """路由业务体（由 bloggers 路由下沉）。"""
    result = await blogger_service.random_inspirations(
        db,
        blogger_id,
        size=size,
        media_type=media_type,
        quality_status=quality_status,
        tag_name=tag_name,
        rating_min=rating_min,
        unrated=unrated,
        favorite=favorite,
        face_matched=face_matched,
    )
    if not result:
        raise HTTPException(status_code=404, detail="博主未找到")
    return result


async def bind_uploaded_face_api(
    blogger_id: Any,
    inspiration_id: Any,
    db: AsyncSession,
) -> dict:
    """路由业务体（由 bloggers 路由下沉）。"""

    from sqlalchemy import select

    from app.models.inspiration import NOT_DELETED, Inspiration
    from app.models.person import InspirationBlogger

    from app.services.blogger_face import run_upload_face_bind

    # 只允许绑定已经归属该博主的素材，避免任意粉丝/第三方素材被锁定成该博主。
    blogger = await blogger_service.get(db, blogger_id)
    owned = await db.scalar(
        select(Inspiration.id)
        .join(InspirationBlogger, InspirationBlogger.inspiration_id == Inspiration.id)
        .where(
            Inspiration.id == inspiration_id,
            InspirationBlogger.blogger_id == blogger.id,
            NOT_DELETED,
        )
    )
    if owned is None:
        raise HTTPException(status_code=400, detail="该素材不存在、已删除或不属于该博主")

    # 素材归属绑定由上传链路单独完成；此处仅触发人脸绑定后台任务
    asyncio.create_task(run_upload_face_bind(inspiration_id, blogger_id))
    return {
        "message": "已提交人脸绑定任务（后台异步执行）",
        "blogger_id": blogger_id,
        "inspiration_id": inspiration_id,
    }
