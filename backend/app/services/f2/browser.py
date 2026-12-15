"""抖音作品页浏览器兜底：读取作品详情接口里的作者资料。

适用的场景：
- f2 ``-M one`` 对图集/图文作品、或部分视频作品返回「接口正在维护」；
- 但作品本身仍是公开的，浏览器打开 ``douyin.com/note|video/<aweme_id>`` 时，
  页面会请求 ``aweme/v1/web/aweme/detail/``，响应里带 ``aweme_detail.author``。

本模块只做**一次页面访问 + 响应解析**，不下载媒体；cookie 复用 f2 配置里的登录态。
作品已删除/私密时返回明确的 ``filter_reason``，不伪造作者。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

# 作品页无法查看时的原因映射（抖音 detail 接口 filter_reason）
_FILTER_REASONS = {
    "status_self_see": "作品仅作者自己可见或已被删除",
    "status_deleted": "作品已被删除",
    "status_friend_see": "作品仅好友可见",
    "author_secret": "作者已设置隐私，作品不可见",
}


def _parse_cookie(cookie: str) -> list[dict[str, str]]:
    """把 f2 配置里的 ``k=v; k2=v2`` cookie 字符串转成 Playwright cookie。"""
    cookies: list[dict[str, str]] = []
    for part in (cookie or "").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if not name:
            continue
        cookies.append(
            {"name": name, "value": value.strip(), "domain": ".douyin.com", "path": "/"}
        )
    return cookies


def parse_detail_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """解析 ``aweme/detail`` 响应；纯函数，便于单测。

    Returns:
        ``{"ok", "sec_user_id", "nickname", "ip_location", "source", "reason",
        "filter_reason"}``。
    """
    base: dict[str, Any] = {
        "ok": False,
        "sec_user_id": "",
        "nickname": "",
        "ip_location": "",
        "source": "browser",
        "reason": "",
        "filter_reason": "",
    }
    detail = payload.get("aweme_detail") if isinstance(payload, dict) else None
    if isinstance(detail, dict):
        raw_author = detail.get("author")
        author = raw_author if isinstance(raw_author, dict) else {}
        sec_user_id = str(author.get("sec_uid") or "").strip()
        nickname = str(author.get("nickname") or "").strip()
        if sec_user_id and nickname:
            return {
                **base,
                "ok": True,
                "sec_user_id": sec_user_id,
                "nickname": nickname,
                "ip_location": str(
                    author.get("ip_location") or author.get("ipLocation") or ""
                ).strip(),
            }
        return {**base, "reason": "作品详情里没有作者 sec_uid/nickname"}

    raw_filter_detail = payload.get("filter_detail") if isinstance(payload, dict) else None
    # filter_detail 可能是 null / 字符串 / 数组等畸形值，非 dict 一律按无原因处理
    filter_detail = raw_filter_detail if isinstance(raw_filter_detail, dict) else {}
    filter_reason = str(filter_detail.get("filter_reason") or "")
    reason = _FILTER_REASONS.get(filter_reason) or "作品暂时无法查看（可能已删除或私密）"
    return {**base, "filter_reason": filter_reason, "reason": reason}


def resolve_douyin_author_by_page(
    aweme_id: str,
    work_url: str | None = None,
    *,
    timeout_ms: int = 30000,
    headless: bool = True,
) -> dict[str, Any]:
    """用 Playwright 打开作品页，从 detail 接口响应里取作者资料。

    阻塞函数，调用方应放进线程池（``asyncio.to_thread``）。
    """
    aweme_id = str(aweme_id or "").strip()
    if not aweme_id:
        return {
            "ok": False,
            "sec_user_id": "",
            "nickname": "",
            "ip_location": "",
            "source": "browser",
            "reason": "缺少作品 ID",
            "filter_reason": "",
        }
    url = (work_url or "").strip() or f"https://www.douyin.com/video/{aweme_id}"

    try:
        from app.services.f2.collects import load_f2_runtime

        runtime, _cookie_source = load_f2_runtime()
    except Exception as exc:  # noqa: BLE001 —— 配置/依赖不可用由调用方降级
        logger.debug("读取 f2 Cookie 失败: %s", exc)
        return {
            "ok": False,
            "sec_user_id": "",
            "nickname": "",
            "ip_location": "",
            "source": "browser",
            "reason": f"读取 f2 Cookie 失败：{type(exc).__name__}: {exc}",
            "filter_reason": "",
        }

    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # noqa: BLE001
        logger.debug("Playwright 不可用: %s", exc)
        return {
            "ok": False,
            "sec_user_id": "",
            "nickname": "",
            "ip_location": "",
            "source": "browser",
            "reason": f"Playwright 不可用：{type(exc).__name__}: {exc}",
            "filter_reason": "",
        }

    captured: list[dict[str, Any]] = []
    browser = None
    page = None
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=headless, args=["--no-sandbox", "--disable-dev-shm-usage"]
            )
            context = browser.new_context(
                user_agent=str((runtime.get("headers") or {}).get("User-Agent") or ""),
                viewport={"width": 1280, "height": 900},
            )
            context.add_cookies(_parse_cookie(str(runtime.get("cookie") or "")))
            page = context.new_page()

            def _on_response(response: Any) -> None:
                if "aweme/v1/web/aweme/detail" not in response.url:
                    return
                try:
                    captured.append(response.json())
                except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001
                    logger.debug("解析 aweme detail 响应失败: %s", exc)
                    pass

            page.on("response", _on_response)
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(2500)
            if not captured:
                # 某些页面 detail 请求稍晚；再等一轮，仍没有就按不可查看处理
                page.wait_for_timeout(2000)
    except Exception as exc:  # noqa: BLE001 —— 网络/浏览器失败只回原因
        logger.warning("浏览器兜底失败 aweme=%s: %s", aweme_id, exc)
        return {
            "ok": False,
            "sec_user_id": "",
            "nickname": "",
            "ip_location": "",
            "source": "browser",
            "reason": f"打开作品页失败：{type(exc).__name__}: {exc}",
            "filter_reason": "",
        }
    finally:
        if page is not None:
            try:
                page.remove_listener("response", _on_response)
            except Exception as exc:  # noqa: BLE001
                logger.debug("移除页面响应监听失败: %s", exc)
                pass
        if browser is not None:
            try:
                browser.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭浏览器失败: %s", exc)
                pass

    if not captured:
        return {
            "ok": False,
            "sec_user_id": "",
            "nickname": "",
            "ip_location": "",
            "source": "browser",
            "reason": "作品页没有返回详情接口（可能被风控/登录拦截）",
            "filter_reason": "",
        }

    # 优先取带 aweme_detail 的响应；否则取最后一条 filter 响应
    payload = next(
        (
            item
            for item in captured
            if isinstance(item, dict) and isinstance(item.get("aweme_detail"), dict)
        ),
        captured[-1],
    )
    return parse_detail_payload(payload)


__all__ = ["parse_detail_payload", "resolve_douyin_author_by_page"]
