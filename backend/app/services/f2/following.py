"""读取「我的抖音关注列表」（f2 following/list 接口）。

与「我的喜欢 / 我的收藏」共用 :func:`load_f2_runtime` 的 Cookie 与 f2 克隆版
加载口径；只读元数据，不下载作品、不写 f2 的 ``douyin_users.db``。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path

# 每页关注数：与 f2 handler 的默认值一致；抖音网页接口单页通常最多 20 条。
FOLLOWING_PAGE_SIZE = 20
# 页间等待（秒）：比 f2 CLI 默认 timeout 短，避免几百位关注要等十几分钟；
# 可通过参数覆盖，测试传 0。
DEFAULT_PAGE_SLEEP_SECONDS = 1.0
MAX_PAGES = 500

logger = logging.getLogger(__name__)


class DouyinFollowingError(RuntimeError):
    """关注列表读取失败（消息可直接给用户看）。"""


async def fetch_douyin_following(
    user: str,
    *,
    f2_dir: Path | str | None = None,
    page_sleep: float = DEFAULT_PAGE_SLEEP_SECONDS,
    max_pages: int = MAX_PAGES,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict:
    """拉取当前登录账号的抖音关注列表。

    Args:
        user: 「我的主页链接」或 sec_user_id；空串直接报配置错误。
        f2_dir: f2 工作目录；缺省使用 ``f2.DEFAULT_F2_DIR``。
        page_sleep: 页间等待秒数；测试可传 0。
        max_pages: 防御性分页上限。
        on_progress: 每页回调 ``(已读取数量, 接口 total)``。

    Returns:
        ``{"items": [{"sec_user_id", "nickname"}...], "total", "pages",
        "cookie_source", "owner_sec_user_id"}``。

    Raises:
        DouyinFollowingError: 未配置主页链接、f2 Cookie 缺失、接口返回错误。
    """
    from app.services.f2.collects import load_f2_runtime
    from app.services.f2.fetch import like_user_url

    raw_user = (user or "").strip()
    if not raw_user:
        raise DouyinFollowingError(
            "未配置「我的抖音主页链接」：请先在采集设置里填写，才能同步我的关注列表"
        )
    try:
        kwargs, cookie_source = load_f2_runtime(f2_dir)
    except Exception as exc:  # noqa: BLE001 —— f2 缺失/Cookie 缺失统一转可读错误
        raise DouyinFollowingError(f"读取 f2 运行配置失败：{exc}") from exc

    # ⚠️ 必须在 load_f2_runtime 之后导入 f2 类：它会把克隆版 f2 放到 sys.path 最前。
    from f2.apps.douyin.crawler import DouyinCrawler
    from f2.apps.douyin.filter import UserFollowingFilter
    from f2.apps.douyin.model import UserFollowing
    from f2.apps.douyin.utils import SecUserIdFetcher

    try:
        sec_user_id = await SecUserIdFetcher.get_sec_user_id(like_user_url(raw_user))
    except Exception as exc:  # noqa: BLE001
        raise DouyinFollowingError(f"解析「我的主页链接」失败：{exc}") from exc
    if not sec_user_id:
        raise DouyinFollowingError(
            "无法从「我的主页链接」解析抖音 sec_user_id，请填写完整主页链接"
        )

    items: list[dict] = []
    seen: set[str] = set()
    offset = 0
    total = 0
    pages = 0
    while pages < max(1, max_pages):
        try:
            async with DouyinCrawler(kwargs) as crawler:
                response = await crawler.fetch_user_following(
                    UserFollowing(
                        sec_user_id=sec_user_id,
                        offset=offset,
                        count=FOLLOWING_PAGE_SIZE,
                        source_type=4,
                    )
                )
        except Exception as exc:  # noqa: BLE001 —— 网络/风控/接口变更
            raise DouyinFollowingError(f"读取抖音关注列表失败：{exc}") from exc

        page = UserFollowingFilter(response)
        status = page.status_code
        if status not in (None, 0, 1, "0", "1"):
            raise DouyinFollowingError(
                f"抖音关注列表接口返回错误：{page.status_msg or f'status={status}'}"
            )

        sec_ids = list(page.sec_uid or [])
        nicknames = list(page.nickname_raw or page.nickname or [])
        for index, raw_sec in enumerate(sec_ids):
            sec_id = str(raw_sec or "").strip()
            if not sec_id or sec_id in seen:
                continue
            seen.add(sec_id)
            nickname = (
                str(nicknames[index] or "").strip()
                if index < len(nicknames)
                else ""
            )
            items.append({"sec_user_id": sec_id, "nickname": nickname})

        raw_total = page.total
        if raw_total is not None:
            try:
                total = int(raw_total)
            except (TypeError, ValueError):
                logger.debug("抖音关注列表 total 非整数，忽略：%r", raw_total)
                pass
        if on_progress is not None:
            on_progress(len(items), total or len(items))

        if not page.has_more:
            break
        next_offset = int(page.offset or 0)
        if next_offset <= offset:
            next_offset = offset + max(len(sec_ids), 1)
        offset = next_offset
        pages += 1
        if page_sleep > 0:
            await asyncio.sleep(page_sleep)

    return {
        "items": items,
        "total": total or len(items),
        "pages": pages,
        "cookie_source": cookie_source,
        "owner_sec_user_id": sec_user_id,
    }
