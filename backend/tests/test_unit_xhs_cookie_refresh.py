"""小红书一键获取 Cookie：浏览器读取、写入源配置、登录态验证与恢复。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.config import settings
from app.services.scraper import cookie_verify
from app.services.scraper import xhs_cookie
from app.services.scraper.xhs_cookie import CookieRefreshError


def _cookie_file(tmp_path):
    return tmp_path / "cookies" / "xiaohongshu_cookies.json"


async def _verify_ok(platform: str, *, force: bool = False) -> dict:
    assert platform == "xiaohongshu"
    assert force is True
    return {"state": "valid", "detail": "登录态有效"}


def _ignore_invalidate(_platform: str) -> None:
    return None


def _patch_runtime(tmp_path, monkeypatch, *, verify=None):
    monkeypatch.setattr(settings, "storage_root", tmp_path)
    monkeypatch.setattr(cookie_verify, "invalidate_verification", _ignore_invalidate)
    if verify is not None:
        monkeypatch.setattr(cookie_verify, "verify_platform_cookie", verify)


async def test_refresh_reads_browser_and_writes_cookie_file(tmp_path, monkeypatch):
    _patch_runtime(tmp_path, monkeypatch, verify=_verify_ok)
    monkeypatch.setattr(
        xhs_cookie,
        "_read_browser_cookies",
        lambda _browser, _domain="xiaohongshu.com": [
            {
                "name": "web_session",
                "value": "secret-session",
                "domain": ".xiaohongshu.com",
                "path": "/",
            },
            {
                "name": "a1",
                "value": "device-id",
                "domain": ".xiaohongshu.com",
                "path": "/",
            },
        ],
    )

    result = await xhs_cookie.refresh_xhs_cookie("edge")

    assert result["ok"] is True
    assert result["browser"] == "edge"
    assert result["cookie_fields"] == 2
    assert result["verified"] is True
    assert result["state"] == "valid"
    saved = json.loads(_cookie_file(tmp_path).read_text(encoding="utf-8"))
    assert [c["name"] for c in saved] == ["web_session", "a1"]
    assert "secret-session" not in json.dumps(result)


async def test_refresh_rejects_guest_cookie_without_writing(tmp_path, monkeypatch):
    _patch_runtime(tmp_path, monkeypatch)
    cookie_file = _cookie_file(tmp_path)
    cookie_file.parent.mkdir(parents=True)
    cookie_file.write_text("old-cookie", encoding="utf-8")
    monkeypatch.setattr(
        xhs_cookie,
        "_read_browser_cookies",
        lambda _browser, _domain="xiaohongshu.com": [
            {"name": "webId", "value": "visitor", "domain": ".xiaohongshu.com", "path": "/"}
        ],
    )

    with pytest.raises(CookieRefreshError, match="登录态"):
        await xhs_cookie.refresh_xhs_cookie("chrome")
    assert cookie_file.read_text(encoding="utf-8") == "old-cookie"


async def test_refresh_restores_old_cookie_when_verification_invalid(
    tmp_path, monkeypatch
):
    async def _verify_invalid(_platform, *, force=False):
        return {"state": "invalid", "detail": "服务端判定未登录"}

    _patch_runtime(tmp_path, monkeypatch, verify=_verify_invalid)
    cookie_file = _cookie_file(tmp_path)
    cookie_file.parent.mkdir(parents=True)
    cookie_file.write_text("old-cookie", encoding="utf-8")
    monkeypatch.setattr(
        xhs_cookie,
        "_read_browser_cookies",
        lambda _browser, _domain="xiaohongshu.com": [
            {
                "name": "web_session",
                "value": "stale",
                "domain": ".xiaohongshu.com",
                "path": "/",
            }
        ],
    )

    with pytest.raises(CookieRefreshError, match="已失效"):
        await xhs_cookie.refresh_xhs_cookie("edge")
    assert cookie_file.read_text(encoding="utf-8") == "old-cookie"
    assert not cookie_file.with_name(cookie_file.name + ".tmp").exists()


async def test_refresh_keeps_cookie_when_verification_unknown(tmp_path, monkeypatch):
    async def _verify_unknown(_platform, *, force=False):
        return {"state": "unknown", "detail": "探测请求失败"}

    _patch_runtime(tmp_path, monkeypatch, verify=_verify_unknown)
    monkeypatch.setattr(
        xhs_cookie,
        "_read_browser_cookies",
        lambda _browser, _domain="xiaohongshu.com": [
            {
                "name": "web_session",
                "value": "session",
                "domain": ".xiaohongshu.com",
                "path": "/",
            }
        ],
    )

    result = await xhs_cookie.refresh_xhs_cookie("edge")

    assert result["verified"] is False
    assert result["state"] == "unknown"
    assert _cookie_file(tmp_path).exists()


async def test_refresh_permission_error_is_actionable(tmp_path, monkeypatch):
    _patch_runtime(tmp_path, monkeypatch)

    def _locked(_browser, _domain="xiaohongshu.com"):
        raise PermissionError("locked")

    monkeypatch.setattr(xhs_cookie, "_read_browser_cookies", _locked)
    with pytest.raises(CookieRefreshError, match="关闭"):
        await xhs_cookie.refresh_xhs_cookie("chrome")


async def test_refresh_rejects_unsupported_browser(tmp_path, monkeypatch):
    _patch_runtime(tmp_path, monkeypatch)
    with pytest.raises(CookieRefreshError, match="不支持的浏览器"):
        await xhs_cookie.refresh_xhs_cookie("not-a-browser")


def test_cookies_from_jar_converts_browser_fields():
    jar = [
        SimpleNamespace(
            name="web_session",
            value="v",
            domain=".xiaohongshu.com",
            path="/",
            expires=1700000000,
            secure=True,
            _rest={"HttpOnly": True, "SameSite": "Lax"},
        ),
        SimpleNamespace(
            name="other",
            value="v",
            domain=".douyin.com",
            path="/",
            expires=None,
            secure=False,
            _rest={},
        ),
    ]
    cookies = xhs_cookie._cookies_from_jar(jar)
    assert cookies == [
        {
            "name": "web_session",
            "value": "v",
            "domain": ".xiaohongshu.com",
            "path": "/",
            "expirationDate": 1700000000.0,
            "secure": True,
            "httpOnly": True,
            "sameSite": "Lax",
        }
    ]


async def test_refresh_route_returns_result_and_errors(client, monkeypatch):
    async def _fake(_browser):
        return {
            "ok": True,
            "browser": "edge",
            "cookie_fields": 3,
            "verified": True,
            "state": "valid",
        }

    monkeypatch.setattr(xhs_cookie, "refresh_xhs_cookie", _fake)
    resp = client.post("/api/scraper/xhs-cookie/refresh", params={"browser": "edge"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["cookie_fields"] == 3
    assert "cookie_fields" in resp.text

    async def _boom(_browser):
        raise CookieRefreshError("浏览器未登录小红书")

    monkeypatch.setattr(xhs_cookie, "refresh_xhs_cookie", _boom)
    resp = client.post("/api/scraper/xhs-cookie/refresh", params={"browser": "edge"})
    assert resp.status_code == 400
    assert "未登录" in resp.text
