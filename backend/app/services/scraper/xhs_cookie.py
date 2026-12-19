"""从本机浏览器一键读取小红书 Cookie 并写入源配置。

安全边界：
- 只在后端本机读取浏览器 Cookie，不返回 Cookie 原文给前端/日志；
- 写入前保留旧文件内容，验证失败自动恢复旧 Cookie；
- 只接受小红书域名的 Cookie，且必须包含登录态字段。
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)

# 与 F2CookieRefresh 的浏览器选择保持同一口径；实际可用性取决于本机安装。
SUPPORTED_BROWSERS = (
    "chrome",
    "edge",
    "firefox",
    "chromium",
    "opera",
    "opera_gx",
    "brave",
    "vivaldi",
)

# 小红书登录态标记（与 cookie_verify / scripts.scraper_common 保持一致）。
LOGIN_COOKIE_NAMES = ("web_session", "a1")
XHS_DOMAIN = "xiaohongshu.com"


class CookieRefreshError(RuntimeError):
    """浏览器 Cookie 读取、校验或写入失败（消息可直接展示给用户）。"""


def _cookie_file() -> Path:
    return Path(settings.storage_root) / "cookies" / "xiaohongshu_cookies.json"


def _cookies_from_jar(jar: Any, domain: str = XHS_DOMAIN) -> list[dict[str, Any]]:
    """把 browser_cookie3 的 CookieJar 转成小红书源配置使用的 JSON 数组。"""
    cookies: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for cookie in jar:
        name = str(getattr(cookie, "name", "") or "").strip()
        if not name:
            continue
        cookie_domain = str(getattr(cookie, "domain", "") or "")
        if cookie_domain and domain not in cookie_domain:
            continue
        path = str(getattr(cookie, "path", "") or "/")
        key = (name, cookie_domain or f".{domain}", path)
        if key in seen:
            continue
        seen.add(key)
        item: dict[str, Any] = {
            "name": name,
            "value": str(getattr(cookie, "value", "") or ""),
            "domain": cookie_domain or f".{domain}",
            "path": path,
        }
        expires = getattr(cookie, "expires", None)
        if expires:
            try:
                item["expirationDate"] = float(expires)
            except (TypeError, ValueError) as exc:
                logger.debug(
                    "_cookies_from_jar: 忽略无法解析的 Cookie 过期时间 %r（%s）",
                    expires,
                    exc,
                )
        if getattr(cookie, "secure", False):
            item["secure"] = True
        rest = getattr(cookie, "_rest", {}) or {}
        if rest.get("HttpOnly") is True or str(rest.get("HttpOnly", "")).lower() == "true":
            item["httpOnly"] = True
        same_site = rest.get("SameSite")
        if isinstance(same_site, str) and same_site.strip():
            item["sameSite"] = same_site.strip()
        cookies.append(item)
    return cookies


def _read_browser_cookies(
    browser: str, domain: str = XHS_DOMAIN
) -> list[dict[str, Any]]:
    """读取本机浏览器中指定域名的 Cookie（独立函数便于测试注入）。"""
    try:
        import browser_cookie3
    except ImportError as exc:  # pragma: no cover - 依赖已在 requirements 中声明
        raise CookieRefreshError(
            "未安装 browser-cookie3，请先在 backend 执行 pip install -r requirements.txt"
        ) from exc
    reader = getattr(browser_cookie3, browser, None)
    if reader is None:
        raise CookieRefreshError(f"当前 browser-cookie3 不支持浏览器：{browser}")
    return _cookies_from_jar(reader(domain_name=domain), domain)


def _write_cookie_file(cookie_file: Path, cookies: list[dict[str, Any]]) -> None:
    cookie_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = cookie_file.with_name(cookie_file.name + ".tmp")
    try:
        tmp.write_text(
            json.dumps(cookies, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(cookie_file)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _restore_cookie_file(cookie_file: Path, old_content: str | None) -> None:
    if old_content is None:
        cookie_file.unlink(missing_ok=True)
    else:
        cookie_file.write_text(old_content, encoding="utf-8")


async def refresh_xhs_cookie(
    browser: str,
    *,
    verify: bool = True,
) -> dict[str, Any]:
    """从本机浏览器读取小红书 Cookie 并写入源配置。

    Raises:
        CookieRefreshError: 浏览器不支持、未登录、读取/写入失败或新 Cookie 已失效。
    """
    selected = str(browser or "").strip().lower()
    if selected not in SUPPORTED_BROWSERS:
        raise CookieRefreshError(f"不支持的浏览器：{browser}")

    try:
        cookies = await asyncio.to_thread(_read_browser_cookies, selected)
    except CookieRefreshError:
        raise
    except (PermissionError, sqlite3.OperationalError) as exc:
        raise CookieRefreshError(
            "读取浏览器 Cookie 被拒绝：请先完全关闭对应浏览器"
            "（Chrome/Edge 会锁住 Cookie 数据库）后重试"
        ) from exc
    except Exception as exc:  # noqa: BLE001 —— browser_cookie3 异常类型因平台而异
        raise CookieRefreshError(
            f"读取浏览器 Cookie 失败：{type(exc).__name__}: {exc}"
        ) from exc

    if not cookies:
        raise CookieRefreshError(
            "没有读到 xiaohongshu.com 的 Cookie：请先在浏览器打开并登录小红书，"
            "再关闭浏览器后重试"
        )
    login_names = {
        str(cookie.get("name") or "")
        for cookie in cookies
        if isinstance(cookie, dict)
    }
    if not any(name in login_names for name in LOGIN_COOKIE_NAMES):
        raise CookieRefreshError(
            "浏览器里没有小红书登录态（缺少 web_session/a1）：请先在浏览器登录小红书"
        )

    cookie_file = _cookie_file()
    old_content = cookie_file.read_text(encoding="utf-8") if cookie_file.exists() else None
    try:
        _write_cookie_file(cookie_file, cookies)
    except Exception as exc:  # noqa: BLE001 —— 写入失败保持旧文件
        raise CookieRefreshError(
            f"写入小红书 Cookie 失败：{type(exc).__name__}: {exc}"
        ) from exc

    from app.services.scraper.cookie_verify import (
        invalidate_verification,
        verify_platform_cookie,
    )

    invalidate_verification("xiaohongshu")
    verification: dict[str, Any] = {"verified": None, "state": "skipped"}
    if verify:
        try:
            result = await verify_platform_cookie("xiaohongshu", force=True)
            state = str(result.get("state") or "")
            detail = str(result.get("detail") or "")
            if state == "valid":
                verification = {
                    "verified": True,
                    "state": state,
                    "message": detail or "登录态有效",
                }
            elif state == "invalid":
                _restore_cookie_file(cookie_file, old_content)
                invalidate_verification("xiaohongshu")
                raise CookieRefreshError(
                    f"浏览器 Cookie 已失效（{detail or '服务端判定未登录'}），"
                    "已恢复旧 Cookie：请先在浏览器重新登录小红书，再关闭浏览器后重试"
                )
            else:
                verification = {
                    "verified": False,
                    "state": state or "unknown",
                    "message": "Cookie 已写入，但暂时无法验证登录态（网络或风控）",
                }
        except CookieRefreshError:
            raise
        except Exception as exc:  # noqa: BLE001 —— 验证通道异常不覆盖已写入 Cookie
            verification = {
                "verified": False,
                "state": "verify_error",
                "message": f"Cookie 已写入，但验证请求失败：{type(exc).__name__}",
            }

    return {
        "ok": True,
        "browser": selected,
        "cookie_source": str(cookie_file),
        "cookie_fields": len(cookies),
        **verification,
    }
