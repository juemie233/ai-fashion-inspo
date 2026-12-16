"""同步「我的抖音关注」→ 博主列表的关注状态。

只维护 ``bloggers.douyin_followed`` / ``douyin_follow_synced_at``：
- 有抖音 sec_user_id 的博主：按关注列表 sec_uid 集合更新 True/False；
- 缺少 sec_user_id 的抖音博主：状态记 NULL（未知），不误判为未关注；
- 非抖音博主不参与。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.person import Blogger
from app.services.f2.fetch import profile_author
from app.utils.time import format_utc, utcnow


def blogger_sec_user_id(blogger: Blogger) -> str | None:
    """取博主的抖音 sec_user_id（优先显式字段，其次解析主页链接）。"""
    direct = str(blogger.platform_user_id or "").strip()
    if direct:
        return direct
    author = profile_author(blogger.profile_url or "")
    if author:
        return str(author.get("sec_user_id") or "").strip() or None
    return None


async def sync_douyin_follows(
    db: AsyncSession,
    *,
    following: list[dict] | None = None,
    user: str | None = None,
) -> dict:
    """同步我关注的抖音账号到博主表，返回本次统计。

    Args:
        db: 数据库会话。
        following: 测试或调用方已取得的关注条目；为空时通过 f2 在线拉取。
        user: 我的主页链接/sec_user_id；缺省读取 ``settings.f2_like_user``。
    """
    cookie_source = ""
    following_total = 0
    if following is None:
        from app.config import settings
        from app.services.f2.following import fetch_douyin_following

        raw_user = (user or settings.f2_like_user or "").strip()
        result = await fetch_douyin_following(raw_user)
        items = list(result.get("items") or [])
        following_total = int(result.get("total") or len(items))
        cookie_source = str(result.get("cookie_source") or "")
    else:
        items = list(following)
        following_total = len(items)

    followed_sec_ids = {
        str(item.get("sec_user_id") or "").strip()
        for item in items
        if isinstance(item, dict) and str(item.get("sec_user_id") or "").strip()
    }
    rows = (
        await db.execute(
            select(Blogger).where(Blogger.platform == "douyin").order_by(Blogger.id)
        )
    ).scalars().all()
    now = utcnow()
    followed = 0
    not_followed = 0
    unknown = 0
    for blogger in rows:
        sec_user_id = blogger_sec_user_id(blogger)
        blogger.douyin_follow_synced_at = now
        if not sec_user_id:
            blogger.douyin_followed = None
            unknown += 1
            continue
        is_followed = sec_user_id in followed_sec_ids
        blogger.douyin_followed = is_followed
        if is_followed:
            followed += 1
        else:
            not_followed += 1
    await db.commit()
    return {
        "following_total": following_total,
        "followed": followed,
        "not_followed": not_followed,
        "unknown": unknown,
        "synced_at": format_utc(now),
        "cookie_source": cookie_source,
    }
