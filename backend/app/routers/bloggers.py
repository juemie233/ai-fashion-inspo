"""穿搭博主管理 REST API。

与模特（models）已物理拆分：博主拥有平台主页/小红书号/CSV 导入等能力。
路由声明顺序注意：``/top``、``/suggestions``、``/import-csv`` 必须位于
``/{blogger_id}`` 之前，否则会被单段动态路由吞掉。
"""

import asyncio
import json

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.schemas.person import UnbindInspirationsRequest
from app.schemas.person import (
    BloggerCreate,
    BloggerDetailOut,
    BloggerListOut,
    BloggerOut,
    BloggerUpdate,
    PersonImportResult,
)
from app.services.person_service import (
    blogger_service,
)
from app.services.blogger_face import (
    get_blogger_face_status,
    register_blogger_face,
    unbind_blogger_inspirations,
    unregister_blogger_face,
)

router = APIRouter(prefix="/api/bloggers", tags=["bloggers"])


def _parse_ids(body: dict | None, *, required: bool = True) -> list[int]:
    """从请求体解析 id 列表（``{"ids": [1, 2]}``）；非法抛 422。

    Args:
        body: 请求体（可为 None）。
        required: 必须传时为真；为假时缺省返回空列表（语义是「全部」）。

    Returns:
        整数 id 列表（可能为空）。
    """
    ids = (body or {}).get("ids")
    if ids is None:
        if required:
            raise HTTPException(status_code=422, detail="ids 必须是整数数组")
        return []
    if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
        raise HTTPException(status_code=422, detail="ids 必须是整数数组")
    return ids


@router.get("", response_model=BloggerListOut)
async def list_bloggers(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    search: str | None = Query(None, description="名称模糊搜索"),
    platform: str | None = Query(None, description="平台筛选"),
    # 来源筛选：manual 手动 / auto_collect「我的喜欢」自动登记。
    # 自动登记的博主动辄几百个（实测 435），混在追踪名单里既看不清也点不过来
    source: str | None = Query(None, description="来源筛选（manual/auto_collect）"),
    sort: str = Query(
        "newest", pattern="^(newest|name|count|rating|rating_asc)$"
    ),
    # 素材数排序方向（sort=count 时生效；asc 便于找「素材最少」的人物）
    order: str = Query("desc", pattern="^(asc|desc)$"),
    # 两级排序（2026-11-19）：sort/order 为主排序，sort2/order2 为次排序；
    # 主/次同键时忽略次键；主/次任一为 rating* 时会隐藏「已评 < 5」的博主。
    sort2: str | None = Query(
        None,
        pattern="^(name|count|rating|rating_asc)$",
        description="次排序键（最多两级；与主排序同键时忽略）",
    ),
    order2: str = Query(
        "desc", pattern="^(asc|desc)$", description="次排序为 count 时的方向"
    ),
    # 作品评分筛选：仅博主；至少 5 张已评分才参与
    rating_min: int | None = Query(
        None, ge=1, le=5, description="作品均分下限（至少 5 张已评分才参与）"
    ),
    # 人脸检测约束：仅保留已注册人脸库的博主（确保只匹配候选人脸库内的人）
    face_registered_only: bool = Query(False, description="仅返回已注册人脸库的博主"),
    # 人物组折叠（方案 B）：同组只返回主记录，组内账号放 group_members；
    # 仅在未指定平台时生效（平台筛选是单平台视角，保持平铺）
    grouped: bool = Query(True, description="按人物组折叠（同组只显示主账号）"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """分页获取博主列表，支持名称搜索、平台筛选与人脸检测约束。

    人脸检测约束：
    - face_registered_only=true：仅返回已注册人脸库的博主，确保人脸检测
      只匹配候选人脸库内的人；防止将库外人物误匹配

    人物组折叠（方案 B）：
    - grouped=true（默认）：同组只返回主账号（素材数最多者或手动指定），
      组内其余账号在 group_members 中，供前端展开显示与多平台徽标；
    - 平台筛选时自动平铺（同组该平台账号各自显示）。

    排序（2026-11-19）：
    - 最多两级：``sort``/``order`` 为主排序，``sort2``/``order2`` 为次排序；
      主/次同键时去重，合并后的顺序为「主键 → 次键 → id 稳定兜底」；
    - 主/次任一为 ``rating`` / ``rating_asc`` 时，样本不足（已评数 < 5）的博主
      保留在结果里但排到该评分级别最后，保证 total 不缩水、分页可继续翻；
      分组折叠路径在组合并后按组均分/组已评数排序。
    """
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


@router.post("", response_model=BloggerOut, status_code=status.HTTP_201_CREATED)
async def create_blogger(data: BloggerCreate, db: AsyncSession = Depends(get_db)) -> dict:
    """创建穿搭博主。"""
    return await blogger_service.create(
        db,
        name=data.name,
        platform=data.platform,
        platform_user_id=data.platform_user_id,
        xhs_id=data.xhs_id,
        ip_location=data.ip_location,
        profile_url=data.profile_url,
        avatar_path=data.avatar_path,
        bio=data.bio,
        face_match_threshold=data.face_match_threshold,
    )


@router.post(
    "/import-csv",
    response_model=PersonImportResult,
    status_code=status.HTTP_200_OK,
)
async def import_bloggers_csv(
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """上传 CSV 批量导入博主（按 xhs_id upsert，昵称/小红书号必填）。

    CSV 表头：nickname, xhs_id, ip_location（列顺序不限，编码 UTF-8）；
    重复导入相同 xhs_id 不会产生重复记录，而是更新昵称与 IP 属地。
    """
    return await blogger_service.import_from_csv(db, file)


@router.post("/enrich-missing-profile", status_code=status.HTTP_201_CREATED)
async def enrich_missing_profile(
    body: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """创建「博主资料补全」异步任务（人物管理页一键补全）。

    body:
        - ``blogger_ids``: [1, 2]（可选；缺省 = 全部有缺口的博主）
        - ``deep``: 是否对仍缺资料的抖音博主走 f2 联网深度解析（默认 true；
          每任务最多 30 位，约 3~5 秒/位；false 则只做离线 f2 用户库匹配）
    缺口定义：小红书缺 profile_url / platform_user_id；抖音缺 sec_user_id /
    profile_url / ip_location 任一。
    任务执行：小红书拉一次「关注列表」按昵称解析 uid（其余走本地 URL↔ID 互推）；
    抖音先离线读 f2 用户库，仍缺时按作品 ID 跑 f2 -M one 反查作者并补
    sec_user_id / 主页链接 / IP 属地。
    返回 task_id；进度/明细通过任务接口轮询。
    """
    blogger_ids = body.get("blogger_ids")
    if blogger_ids is not None and (
        not isinstance(blogger_ids, list) or not all(isinstance(i, int) for i in blogger_ids)
    ):
        raise HTTPException(status_code=422, detail="blogger_ids 必须为整数数组")
    deep = body.get("deep", True)
    if not isinstance(deep, bool):
        raise HTTPException(status_code=422, detail="deep 必须为布尔值")
    from app.services.task_runners.enrich_blogger_profile import (
        create_enrich_blogger_profile_task,
    )

    task, total = await create_enrich_blogger_profile_task(
        db, blogger_ids, deep=deep
    )
    if task is None:
        raise HTTPException(status_code=400, detail="没有资料有缺口的博主可补全")
    return {
        "task_id": task.id,
        "total": total,
        "message": f"本次将补全 {total} 位博主",
    }


@router.post("/avatars/fill-missing", status_code=status.HTTP_201_CREATED)
async def fill_missing_avatars(
    body: dict | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """创建「博主头像批量补全」异步任务（人物管理页一键补头像）。

    body: {"blogger_ids": [1, 2]}（可选；缺省 = 全部有素材且没头像的博主），
          {"overwrite": true}（可选；默认只补空缺，不覆盖已手动设置的头像）。

    头像来源：从**该博主自己的素材**里裁真实人像——优先用已匹配到 TA 的人脸检测
    （``inspiration_face_detections``，带 bbox），否则扫最近的几张素材送人脸子服务
    检测、取主体脸裁成方形人像。因此需要人脸服务在跑，且 TA 得有素材。
    """
    payload = body or {}
    blogger_ids = payload.get("blogger_ids")
    if blogger_ids is not None and (
        not isinstance(blogger_ids, list) or not all(isinstance(i, int) for i in blogger_ids)
    ):
        raise HTTPException(status_code=422, detail="blogger_ids 必须为整数数组")
    overwrite = bool(payload.get("overwrite"))
    from app.services.task_runners.blogger_avatar_fill import create_avatar_fill_task

    task, total = await create_avatar_fill_task(db, blogger_ids, overwrite)
    if task is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "没有可补头像的博主：头像从博主自己的素材里裁人脸，需要 TA 有素材"
                "（且最近素材里能检出人脸）"
            ),
        )
    return {
        "task_id": task.id,
        "total": total,
        "message": f"本次将为 {total} 位博主补全头像",
    }


@router.get("/missing-profile")
async def missing_profile_bloggers(
    db: AsyncSession = Depends(get_db),
) -> dict:
    """资料有缺口的博主列表（人物管理页补全功能用）。

    缺口定义：小红书缺 profile_url / platform_user_id；抖音缺 ip_location。
    返回 platform 与平台相关字段，前端据此显示「缺小红书号 / 缺 sec_user_id」。
    """
    from app.services.blogger_enrichment_service import (
        list_missing_profile_bloggers,
    )

    bloggers = await list_missing_profile_bloggers(db)
    return {
        "items": [
            {
                "id": b.id,
                "name": b.name,
                "platform": b.platform,
                "xhs_id": b.xhs_id,
                "platform_user_id": b.platform_user_id,
            }
            for b in bloggers
        ],
        "total": len(bloggers),
    }


@router.post("/enrich-skip")
async def enrich_skip(
    body: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """手动跳过补全（确定性无法获取信息的博主，从缺失列表移除）。

    body: {"blogger_ids": [1, 2], "reason": "可选跳过原因"}
    """
    blogger_ids = body.get("blogger_ids")
    if not isinstance(blogger_ids, list) or not all(isinstance(i, int) for i in blogger_ids):
        raise HTTPException(status_code=422, detail="blogger_ids 必须为整数数组")
    from app.services.blogger_enrichment_service import mark_skipped

    count = await mark_skipped(db, blogger_ids, str(body.get("reason") or "手动跳过"))
    return {"skipped": count}


@router.post("/enrich-unskip")
async def enrich_unskip(
    body: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """解除跳过（博主重新纳入补全范围）。

    body: {"blogger_ids": [1, 2]}
    """
    blogger_ids = body.get("blogger_ids")
    if not isinstance(blogger_ids, list) or not all(isinstance(i, int) for i in blogger_ids):
        raise HTTPException(status_code=422, detail="blogger_ids 必须为整数数组")
    from app.services.blogger_enrichment_service import unskip

    count = await unskip(db, blogger_ids)
    return {"unskipped": count}


@router.get("/enrich-skips")
async def enrich_skips(
    db: AsyncSession = Depends(get_db),
) -> dict:
    """已跳过补全的博主列表（含原因，供前端管理与解除）。"""
    from app.services.blogger_enrichment_service import list_skipped

    items = await list_skipped(db)
    return {"items": items, "total": len(items)}


@router.get("/stats")
async def blogger_stats(
    db: AsyncSession = Depends(get_db),
) -> dict:
    """博主数量统计：总数 + 各平台分布（穿搭博主页顶部统计卡片）。"""
    return await blogger_service.platform_stats(db)


@router.get("/ip-stats")
async def blogger_ip_stats(
    limit: int = Query(30, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """按 IP 属地分组统计博主数量（空属地归入「未知」）。

    供人物管理页展示穿搭博主的地域分布（柱状图）。
    """
    return await blogger_service.ip_location_stats(db, limit=limit)


@router.get("/top", response_model=list[BloggerOut])
async def top_bloggers(
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """按素材数倒序返回热门博主排行。"""
    return await blogger_service.top(db, limit)


@router.get("/suggestions", response_model=list[BloggerOut])
async def suggest_bloggers(
    name: str = Query(..., min_length=1, description="名称模糊关键字"),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """按名称模糊匹配博主（用于前端选择去重）。"""
    return await blogger_service.suggest(db, name)


# ── 人物组（方案 B）：同一现实人物跨平台账号绑定 ──
# 注意：/groups/* 静态段路由必须先于 /{blogger_id} 声明，否则会被单段
# 动态路由吞掉（blogger_id 解析为 "groups" → 422）。


@router.post("/groups/link", status_code=status.HTTP_200_OK)
async def link_bloggers_group_api(
    body: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """把两个博主绑定为同一人（新建组），或把博主并入已有组。

    请求体（二选一）:
        {"blogger_id": 1, "target_blogger_id": 2}   # 两账号组成新组
        {"blogger_id": 1, "group_id": 5}            # 并入已有组

    返回: {"group_id", "group_name", "primary_blogger_id", "member_ids"}
    """
    from app.services.person.person_groups import link_bloggers

    blogger_id = body.get("blogger_id")
    target_blogger_id = body.get("target_blogger_id")
    group_id = body.get("group_id")
    if not isinstance(blogger_id, int):
        raise HTTPException(status_code=422, detail="blogger_id 必须为整数")
    if target_blogger_id is not None and not isinstance(target_blogger_id, int):
        raise HTTPException(status_code=422, detail="target_blogger_id 必须为整数")
    if group_id is not None and not isinstance(group_id, int):
        raise HTTPException(status_code=422, detail="group_id 必须为整数")
    return await link_bloggers(db, blogger_id, target_blogger_id, group_id)


@router.post("/groups/unlink", status_code=status.HTTP_200_OK)
async def unlink_blogger_group_api(
    body: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """把博主移出人物组（变独立账号）；组内仅剩 1 个账号时自动清理组。

    请求体: {"blogger_id": 1}
    """
    from app.services.person.person_groups import unlink_blogger

    blogger_id = body.get("blogger_id")
    if not isinstance(blogger_id, int):
        raise HTTPException(status_code=422, detail="blogger_id 必须为整数")
    return await unlink_blogger(db, blogger_id)


@router.post("/groups/{group_id}/set-primary", status_code=status.HTTP_200_OK)
async def set_primary_blogger_api(
    group_id: int,
    body: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """手动指定组内主账号（列表折叠展示位）。

    请求体: {"blogger_id": 1}
    """
    from app.services.person.person_groups import set_primary_blogger

    blogger_id = body.get("blogger_id")
    if not isinstance(blogger_id, int):
        raise HTTPException(status_code=422, detail="blogger_id 必须为整数")
    return await set_primary_blogger(db, group_id, blogger_id)


@router.get("/groups/{group_id}", status_code=status.HTTP_200_OK)
async def group_info_api(
    group_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """查询人物组完整信息（组内各账号 + 主账号）。"""
    from app.services.person.person_groups import get_group_info

    return await get_group_info(db, group_id)


@router.post("/batch/promote", status_code=status.HTTP_200_OK)
async def batch_promote_api(body: dict, db: AsyncSession = Depends(get_db)) -> dict:
    """批量把「自动登记」的博主纳入追踪（source 改回 manual）。

    body: ``{"ids": [1, 2, 3]}``。返回 ``{"promoted", "skipped": [{id, name, reason}]}``；
    不是自动登记的、已不存在的都进 skipped 并写明原因（不静默丢弃）。
    """
    ids = _parse_ids(body)
    from app.services.person.batch import batch_promote

    return await batch_promote(db, ids)


@router.post("/batch/delete", status_code=status.HTTP_200_OK)
async def batch_delete_api(body: dict, db: AsyncSession = Depends(get_db)) -> dict:
    """批量删除博主（**逐条校验**：有素材关联的一律拒绝并给出原因）。

    body: ``{"ids": [1, 2, 3]}``。返回 ``{"deleted", "blocked": [{id, name, reason}]}``。
    """
    ids = _parse_ids(body)
    from app.services.person.batch import batch_delete

    return await batch_delete(db, ids)


@router.get("/avatars/coverage")
async def avatar_coverage_api(db: AsyncSession = Depends(get_db)) -> dict:
    """头像覆盖率：``{"total", "with_avatar", "fillable"}``（人物管理页统计卡片用）。"""
    from app.services.person.batch import avatar_coverage

    return await avatar_coverage(db)


@router.post("/avatars/clear", status_code=status.HTTP_200_OK)
async def clear_avatars_api(
    body: dict | None = None, db: AsyncSession = Depends(get_db)
) -> dict:
    """批量清除头像。**必须明确指定范围**：``{"ids": [...]}`` 或 ``{"all": true}``。

    为什么不做「空 body = 全清」：这是个不可撤销的破坏性操作，前端拼错参数或
    第三方误调一下就把全库头像清空了；要求显式 ``all`` 只多打一个字段，却能挡住误触。

    返回 ``{"cleared"}``；头像文件在事务提交后才删。
    """
    payload = body or {}
    ids = _parse_ids(payload, required=False)
    if not ids and not payload.get("all"):
        raise HTTPException(
            status_code=422,
            detail="请指定 ids（要清除的博主）或显式传 all=true（清空全部博主头像）",
        )
    from app.services.person.batch import clear_avatars

    return await clear_avatars(db, ids or None)


@router.get("/duplicate-names")
async def duplicate_names_api(db: AsyncSession = Depends(get_db)) -> dict:
    """同名博主建议（供合并/删除）：归一化昵称相同的记录分组返回。

    只给建议、不改数据；已在同一人物组里的不再提示。
    返回 ``{"groups": [{"key", "items": [...]}], "total": 组数}``。
    """
    from app.services.person.batch import duplicate_name_groups

    groups = await duplicate_name_groups(db)
    return {"groups": groups, "total": len(groups)}


@router.get("/rating-priority")
async def blogger_rating_priority(
    limit: int = Query(1000, ge=1, le=2000, description="最多返回多少位博主"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """人物优先评分队列：按「已评占比升序」返回还有未评分图片素材的博主。

    用户已确认的口径（2026-11-18）：
    - 只统计图片素材（``media_type=image``、未删除）；纳入**所有**还有未评分图片的
      博主（不设素材数门槛）；
    - 排序升序：已评占比（rated_count/image_count）→ 已评数 → 图片素材数 → id；
    - 已评 = ``rating>0``；未评 = ``rating`` 为空或 0；``rating_average`` 只算已评图片。

    前端「人物优先评分」页用它排队，再用
    ``GET /api/bloggers/{id}/random?unrated=true&media_type=image`` 逐张抽未评分图片。
    """
    return await blogger_service.rating_priority(db, limit)


@router.post("/douyin-follow/sync", status_code=status.HTTP_201_CREATED)
async def sync_douyin_follows_api(db: AsyncSession = Depends(get_db)) -> dict:
    """提交「同步我的抖音关注列表」后台任务。

    只需要已配置「我的主页链接」（F2_LIKE_USER）与 f2 Cookie；任务在 worker 中拉取
    ``following/list``，按 sec_user_id 更新穿搭博主的抖音关注状态。
    """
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
                "请先在采集设置里填写「我的主页链接」（我的抖音主页链接或 sec_user_id），"
                "才能同步我的关注列表"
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


@router.get("/{blogger_id}", response_model=BloggerDetailOut)
async def get_blogger(blogger_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """获取博主详情（含素材数与风格画像）。"""
    blogger = await blogger_service.get(db, blogger_id)

    count, last_at, rating_sum, rated_count = await blogger_service.inspiration_stats(
        db, blogger_id
    )
    profile = await blogger_service.style_profile(db, blogger_id)
    base = blogger_service._to_dict(
        blogger, count, last_at, rating_sum, rated_count
    )
    return {**base, "style_profile": profile}


@router.patch("/{blogger_id}", response_model=BloggerOut)
async def update_blogger(blogger_id: int, data: BloggerUpdate, db: AsyncSession = Depends(get_db)) -> dict:
    """更新博主信息（部分更新；显式传 null 的字段会被清空）。"""
    return await blogger_service.update(db, blogger_id, data.model_dump(exclude_unset=True))


@router.post("/{blogger_id}/resolve-douyin-profile", status_code=status.HTTP_200_OK)
async def resolve_douyin_profile_api(blogger_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """解析抖音博主的主页标识（sec_user_id + 主页链接），供「下载所有作品」直接可用。

    使用场景：从抖音「我的喜欢 / 我的收藏」采回来的素材只带**作者昵称**（f2 把原作者
    写进文件名，目录名却是「我」），补建的博主没有主页链接 → 详情页按钮点不动，只能
    手工补链接。本接口按成本从低到高尝试：本地互推 → f2 用户库按昵称唯一命中（离线）
    → 拿素材里的**真实作品 ID** 跑一次 ``f2 -M one`` 反查作者（联网，约 20~40 秒，
    故前端需给足超时并提示等待）。

    安全：联网反查回来的作者昵称必须与博主名一致，且该账号未被别的博主占用，否则
    **不写库**、只返回原因（细节见 ``blogger_enrichment_service.resolve_douyin_profile``）。

    Returns:
        ``{"ok", "blogger_id", "name", "profile_url", "platform_user_id",
        "ip_location", "source", "attempts", "reason"}``；
        非抖音博主返回 400，博主不存在返回 404；解析失败是 200 + ``ok=false``
        （带可读原因，前端提示用户手工补链接）。
    """
    from app.services.blogger_enrichment_service import resolve_douyin_profile

    blogger = await blogger_service.get(db, blogger_id)
    if blogger.platform != "douyin":
        raise HTTPException(status_code=400, detail="仅抖音博主支持：作品下载走 f2 的抖音通道")
    return await resolve_douyin_profile(db, blogger)


@router.get("/{blogger_id}/face-candidates", status_code=status.HTTP_200_OK)
async def blogger_face_candidates(blogger_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """列出该博主的「人脸注册候选」：已匹配素材 + 未匹配候选脸聚类。

    解决两个实际问题：
    1. 注册率只有 4.4%——详情页「注册人脸」要求上传照片或手挑素材，没人愿意为 498 人做；
    2. 「已匹配素材」只存在于已注册的人身上，所以单靠它只能覆盖那 30 位。

    本接口把「TA 素材里反复出现、但尚未匹配」的那张脸聚成簇（单脸素材、det_score ≥0.5、
    出现 ≥3 次），前端确认后调既有 ``POST /{id}/face`` 注册（传 inspiration_ids）。
    **不做自动注册**：素材里有路人/买家秀/其他博主，误注册会污染整库匹配。

    Returns:
        ``{"matched": [...], "clusters": [...], "candidate_faces": N, "face_dim": 512}``；
        博主不存在 404。
    """
    from app.services.person.face_candidates import list_face_candidates

    blogger = await blogger_service.get(db, blogger_id)
    if blogger.platform != "douyin" and blogger.platform != "xiaohongshu":
        raise HTTPException(status_code=400, detail="仅支持有素材人脸检测的人物")
    return await list_face_candidates(db, blogger_id)


@router.post("/{blogger_id}/enrich-profile", status_code=status.HTTP_200_OK)
async def enrich_blogger_profile_api(
    blogger_id: int, db: AsyncSession = Depends(get_db)
) -> dict:
    """按 f2 用户库补齐单个博主的资料卡（离线：IP 属地 + 粉丝/关注/作品/获赞快照）。

    为什么要这个单条入口：批量「一键补全」解决的是存量，详情页需要的是「我看这一个人，
    现在就把 TA 的资料补上」。**与批量共用同一个 service 函数**，避免两套口径漂移。

    写入策略（见 ``backfill_douyin_profile_from_f2``）：IP 属地只补空缺（手填优先），
    四个统计数总是刷新并写 ``stats_synced_at`` 快照时间；**不回填简介**（抖音签名
    简介能力已下线，2026-11-13）。

    Returns:
        ``{"status": "updated"|"skipped", "updated_fields": [...], "reason"?}`` +
        刷新后的博主详情（`blogger`），前端不用再发一次详情请求。
        非抖音博主 400；博主不存在 404。
    """
    from app.services.blogger_enrichment_service import (
        backfill_douyin_profile_from_f2,
        load_f2_profile_map,
    )

    blogger = await blogger_service.get(db, blogger_id)
    if blogger.platform != "douyin":
        raise HTTPException(
            status_code=400, detail="仅抖音博主支持：资料卡来自 f2 用户库"
        )

    profiles = await asyncio.to_thread(load_f2_profile_map)
    result = await backfill_douyin_profile_from_f2(db, blogger, profiles)

    await db.refresh(blogger)
    count = await blogger_service.count_inspirations(db, blogger_id)
    return {**result, "blogger": blogger_service._to_dict(blogger, count)}


@router.post("/{blogger_id}/promote", response_model=BloggerOut)
async def promote_blogger(blogger_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """把「自动登记」的博主纳入追踪（source 改回 manual）。

    自动登记的博主来自「我的喜欢」入库时补建的来源作者：算博主、也算素材归属，
    但**不算已登记博主**，因此不会被「一键获取素材（博主主页）」下载。用户确认
    想追踪这个人时点这里，之后增量下载就会带上 TA 的主页作品。
    """
    return await blogger_service.update(db, blogger_id, {"source": "manual"})


@router.post("/{blogger_id}/avatar")
async def set_blogger_avatar_api(
    blogger_id: int,
    file: UploadFile | None = File(None, description="本地上传的照片（与 inspiration_id 二选一）"),
    inspiration_id: str | None = Form(None, description="从 TA 的素材里选一张（与 file 二选一）"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """设置博主头像（覆盖旧的）：从该博主的素材里选一张，或直接上传一张照片。

    两种来源二选一：
    - ``inspiration_id``：必须已关联到该博主（前端的选择器只列 TA 的素材）；
      视频素材用首帧缩略图（视频本体不能当图片用）
    - ``file``：本地上传的 JPG/PNG/WebP 等

    拿到照片后**提取人像**：送人脸识别子服务取照片里最大的一张人脸，按检测框外扩
    裁成 256×256 正方形头像；照片里没检出人脸（或人脸子服务不可用）时回退整张照片
    （长边 ≤512）。

    Returns:
        {"avatar_path": str, "face_cropped": bool, "message": str, "blogger": {...}}
    """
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
                    detail=(
                        f"文件超过大小限制"
                        f"（{size_limit // (1024 * 1024)}MB，按媒体类型配置）"
                    ),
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


@router.delete("/{blogger_id}/avatar")
async def clear_blogger_avatar_api(blogger_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """清除头像（avatar_path 置空，前端回退首字占位），同时删除头像文件。

    Returns:
        {"avatar_path": None, "face_cropped": False, "message": str}
    """
    from app.services.person.avatar import clear_blogger_avatar

    return await clear_blogger_avatar(db, blogger_id)


@router.delete("/{blogger_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_blogger(blogger_id: int, db: AsyncSession = Depends(get_db)) -> None:
    """删除博主：仅当该博主无关联素材时允许删除，否则返回 400。"""
    from app.services.person.avatar import delete_avatar_file

    await blogger_service.delete(db, blogger_id)
    # 清理头像文件（博主已删，避免残留孤儿文件）
    delete_avatar_file(blogger_id)


@router.get("/{blogger_id}/inspirations")
async def blogger_inspirations(
    blogger_id: int,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
    sort: str = Query("newest", pattern="^(newest|oldest|confidence)$"),
    media_type: str | None = Query(None, pattern="^(image|video)$"),
    quality_status: str | None = Query(None, pattern="^(approved|pending|rejected)$"),
    tag_name: str | None = Query(None, description="只看带该标签的素材"),
    rating_min: int | None = Query(None, ge=1, le=5),
    favorite: bool = Query(False, description="只看已收藏"),
    face_matched: bool = Query(False, description="只看人脸已匹配到该人物的素材"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取该博主的素材列表（分页 + 排序 + 筛选，排除软删除素材）。"""
    result = await blogger_service.list_inspirations(
        db,
        blogger_id,
        page,
        size,
        sort,
        media_type=media_type,
        quality_status=quality_status,
        tag_name=tag_name,
        rating_min=rating_min,
        favorite=favorite,
        face_matched=face_matched,
    )
    if not result:
        raise HTTPException(status_code=404, detail="博主未找到")
    return result


@router.get("/{blogger_id}/random")
async def blogger_random_inspirations(
    blogger_id: int,
    size: int = Query(1, ge=1, le=30),
    media_type: str | None = Query(None, pattern="^(image|video)$"),
    quality_status: str | None = Query(None, pattern="^(approved|pending|rejected)$"),
    tag_name: str | None = None,
    rating_min: int | None = Query(None, ge=1, le=5),
    unrated: bool = Query(False, description="仅未评分素材（rating 为空或 0）"),
    favorite: bool = Query(False),
    face_matched: bool = Query(False),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """随机取该博主的若干素材（详情页「随机浏览」）。

    为什么单独一个接口：详情页素材可达 3,426 条，分页翻不完；随机浏览是「看看她都有
    什么」的最短路径。筛选参数与 `/inspirations` **完全一致**，所以在当前筛选结果里
    随机也成立（前端把同一份 filters 传进来即可）。

    ``unrated=true`` 只抽未评分素材（rating 为空或 0），与其它筛选可组合；
    「人物优先评分」页传 ``unrated=true&media_type=image`` 抽当前博主的未评分图片。

    Returns:
        ``{"person", "items": [...], "total": 满足筛选条件的素材总数}``；
        人物不存在 404。
    """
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


@router.get("/{blogger_id}/works")
async def blogger_works(
    blogger_id: int,
    page: int = Query(1, ge=1),
    size: int = Query(12, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """按「作品」分组分页（同一抖音作品的 6~9 张图算一组）。

    为什么需要：9 位博主的素材量 500+（最大 3,426），逐张瀑布流翻不动；作品视图按
    「一次发布」的粒度看，与她在主页上的观感一致。小红书素材没有稳定作品 ID，
    这些素材会自成一组（``work_id=null``），前端可据此隐藏作品视图。
    """
    result = await blogger_service.list_works(db, blogger_id, page, size)
    if not result:
        raise HTTPException(status_code=404, detail="博主未找到")
    return result


@router.get("/{blogger_id}/insights")
async def blogger_insights(blogger_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """人物洞察：近 12 个月新增、质量构成、媒体构成、首末素材时间。

    详情页用来回答两个问题：**这号还在更新吗**（新增曲线 + 最近素材）、
    **这些素材值不值得留**（通过/待审/拒绝占比）。
    """
    from app.services.person.insights import person_insights

    blogger = await blogger_service.get(db, blogger_id)
    return await person_insights(
        db, blogger_service.link_model, blogger_service._link_id_col(), blogger.id
    )


@router.get("/{blogger_id}/similar")
async def blogger_similar(
    blogger_id: int,
    limit: int = Query(6, ge=1, le=20),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """风格相近的博主（标签集合余弦相似度）+ 疑似重复账号（归一化同名）。

    相似度只比同类型人物，且要求 ≥3 个共同标签——实测「共同标签 1~2 个」的相似基本是
    巧合（都用了「白色」这种高频词）。
    """
    from app.services.person.batch import duplicate_name_groups
    from app.services.person.insights import similar_persons

    blogger = await blogger_service.get(db, blogger_id)
    similar = await similar_persons(
        db,
        blogger_service.model,
        blogger_service.link_model,
        blogger_service._link_id_col(),
        blogger.id,
        limit=limit,
    )
    # 疑似重复：只保留「包含当前博主」的分组，前端直接给「合并为同一人」入口
    duplicates = [
        group
        for group in await duplicate_name_groups(db)
        if any(item["id"] == blogger.id for item in group.get("items") or [])
    ]
    return {"similar": similar, "duplicates": duplicates}


@router.post("/{blogger_id}/generate-bio")
async def generate_blogger_bio(
    blogger_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """根据该博主的标签画像调用本地大模型生成一段简介（不自动入库，由前端确认后保存）。"""
    from app.routers._person_bio import generate_person_bio_endpoint

    return await generate_person_bio_endpoint(db, blogger_service, blogger_id)


# ── 博主人脸注册（素材人脸自动匹配依赖此特征库；职业模特无此人脸能力）──


@router.post("/{blogger_id}/face")
async def register_blogger_face_api(
    blogger_id: int,
    files: list[UploadFile] = File(None, description="博主正脸照片（1~5 张，可选）"),
    inspiration_ids: str | None = Form(
        None, description='已关联素材 ID 列表，JSON 数组字符串，如 "[uuid1,uuid2]"'
    ),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """注册/重新注册博主人脸：上传照片与/或选择已关联素材（合计 1~5 张）。

    两种来源可同时提供，也可只提供一种；素材文件缺失/读取失败自动跳过并
    在返回的 warnings 中提示。
    """
    image_bytes_list = []
    for f in files or []:
        data = await f.read()
        if data:
            image_bytes_list.append(data)

    ids: list[str] = []
    if inspiration_ids:
        try:
            parsed = json.loads(inspiration_ids)
        except (ValueError, TypeError):
            raise HTTPException(status_code=422, detail="inspiration_ids 格式错误：应为 JSON 数组") from None
        if not isinstance(parsed, list):
            raise HTTPException(status_code=422, detail="inspiration_ids 格式错误：应为 JSON 数组") from None
        ids = [str(i) for i in parsed if str(i).strip()]

    return await register_blogger_face(db, blogger_id, image_bytes_list, ids)


@router.get("/{blogger_id}/face")
async def blogger_face_status_api(
    blogger_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """查询博主人脸注册状态。"""
    return await get_blogger_face_status(db, blogger_id)


@router.delete("/{blogger_id}/face")
async def unregister_blogger_face_api(
    blogger_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """注销博主人脸：删除人脸特征、回退所有人脸匹配记录、解除全部素材归属。

    博主账号本身保留（可重新注册）；手动设置的头像（avatar_path）不受影响。
    """
    return await unregister_blogger_face(db, blogger_id)


@router.post("/{blogger_id}/unbind-inspirations", status_code=status.HTTP_200_OK)
async def unbind_blogger_inspirations_api(
    blogger_id: int,
    payload: UnbindInspirationsRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """解除博主与素材的归属（保留人脸特征）。

    - 传 inspiration_ids：仅解绑指定素材（单张/多张）；
    - 不传或传空数组：清空该博主与全部素材的归属。
    同时把这些素材里识别为该博主的人脸检测记录回退为未匹配（含已确认锁定）。
    """
    ids = payload.inspiration_ids if payload else None
    return await unbind_blogger_inspirations(db, blogger_id, ids)


@router.post("/{blogger_id}/bind-face/{inspiration_id}", status_code=status.HTTP_200_OK)
async def bind_uploaded_face_api(
    blogger_id: int,
    inspiration_id: str,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """上传选了博主后，后台检测素材人脸并把「主脸」直接绑定到该博主（异步）。

    来源可信场景（如 F2 下载目标博主作品）：检测到人脸即认定归属——主脸
    绑定该博主并锁定（match_status=confirmed），合照中的其余人脸保持未匹配
    （不把路人脸绑死）；无人脸/检测失败不写绑定，素材归属不受影响。
    后台执行不阻塞上传；失败不致命，后续人脸扫描增量链路可兜底。
    """
    import asyncio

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
        raise HTTPException(
            status_code=400, detail="该素材不存在、已删除或不属于该博主"
        )

    # 素材归属绑定由上传链路单独完成；此处仅触发人脸绑定后台任务
    asyncio.create_task(run_upload_face_bind(inspiration_id, blogger_id))
    return {
        "message": "已提交人脸绑定任务（后台异步执行）",
        "blogger_id": blogger_id,
        "inspiration_id": inspiration_id,
    }
