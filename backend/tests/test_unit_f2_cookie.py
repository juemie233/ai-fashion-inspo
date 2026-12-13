"""f2 浏览器 Cookie 刷新服务测试：读取、写入、失败恢复与 API 参数校验。"""

from __future__ import annotations

import yaml
import pytest

from app.config import settings
from app.services import f2
from app.services.f2 import cookie as f2_cookie


def _write_config(path, cookie: str = "old=1") -> None:
    path.write_text(
        yaml.safe_dump(
            {
                "douyin": {"cookie": cookie, "timeout": 10},
                "bark": {"autoCopy": 1},
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )


def test_refresh_douyin_cookie_writes_and_preserves_other_config(tmp_path, monkeypatch):
    conf = tmp_path / "app.yaml"
    _write_config(conf)
    monkeypatch.setattr(f2_cookie, "_f2_config_path", lambda _dir=None: conf)
    monkeypatch.setattr(
        f2_cookie,
        "_read_browser_cookies",
        lambda _browser, _domain="douyin.com": {
            "sessionid": "secret-session",
            "ttwid": "ttwid-value",
        },
    )
    monkeypatch.setattr(
        f2_cookie,
        "_verify_written_cookie",
        lambda: {"ok": True, "state": "ok"},
    )

    result = f2.refresh_douyin_cookie("edge")

    assert result["ok"] is True
    assert result["browser"] == "edge"
    assert result["cookie_fields"] == 2
    assert result["verified"] is True
    data = yaml.safe_load(conf.read_text(encoding="utf-8"))
    assert data["douyin"]["cookie"] == "sessionid=secret-session; ttwid=ttwid-value"
    assert data["douyin"]["timeout"] == 10
    assert data["bark"]["autoCopy"] == 1
    assert not (tmp_path / "app.yaml.cookie-bak").exists()


def test_refresh_douyin_cookie_rejects_guest_cookie(tmp_path, monkeypatch):
    conf = tmp_path / "app.yaml"
    _write_config(conf)
    monkeypatch.setattr(f2_cookie, "_f2_config_path", lambda _dir=None: conf)
    monkeypatch.setattr(
        f2_cookie,
        "_read_browser_cookies",
        lambda _browser, _domain="douyin.com": {"ttwid": "guest-only"},
    )

    try:
        f2.refresh_douyin_cookie("chrome")
    except f2.CookieRefreshError as exc:
        assert "sessionid" in str(exc)
    else:
        raise AssertionError("游客 Cookie 不应覆盖配置")

    data = yaml.safe_load(conf.read_text(encoding="utf-8"))
    assert data["douyin"]["cookie"] == "old=1"


def test_refresh_douyin_cookie_restores_config_when_verification_says_expired(tmp_path, monkeypatch):
    conf = tmp_path / "app.yaml"
    _write_config(conf)
    monkeypatch.setattr(f2_cookie, "_f2_config_path", lambda _dir=None: conf)
    monkeypatch.setattr(
        f2_cookie,
        "_read_browser_cookies",
        lambda _browser, _domain="douyin.com": {"sessionid": "stale-session"},
    )
    monkeypatch.setattr(
        f2_cookie,
        "_verify_written_cookie",
        lambda: {"ok": False, "state": "cookie_expired"},
    )

    try:
        f2.refresh_douyin_cookie("edge")
    except f2.CookieRefreshError as exc:
        assert "已失效" in str(exc)
    else:
        raise AssertionError("验证失败不应返回成功")

    data = yaml.safe_load(conf.read_text(encoding="utf-8"))
    assert data["douyin"]["cookie"] == "old=1"
    assert not (tmp_path / "app.yaml.cookie-bak").exists()


def test_refresh_douyin_cookie_restores_config_when_write_fails(tmp_path, monkeypatch):
    conf = tmp_path / "app.yaml"
    _write_config(conf)
    monkeypatch.setattr(f2_cookie, "_f2_config_path", lambda _dir=None: conf)
    monkeypatch.setattr(
        f2_cookie,
        "_read_browser_cookies",
        lambda _browser, _domain="douyin.com": {"sessionid": "new-session"},
    )

    def _boom(_path, _cookie):
        raise OSError("disk full")

    monkeypatch.setattr(f2_cookie, "_write_cookie", _boom)
    with pytest.raises(f2.CookieRefreshError, match="写入 f2 配置失败"):
        f2.refresh_douyin_cookie("edge")

    data = yaml.safe_load(conf.read_text(encoding="utf-8"))
    assert data["douyin"]["cookie"] == "old=1"


def test_refresh_douyin_cookie_permission_error_is_actionable(tmp_path, monkeypatch):
    conf = tmp_path / "app.yaml"
    _write_config(conf)
    monkeypatch.setattr(f2_cookie, "_f2_config_path", lambda _dir=None: conf)

    def _locked(_browser, _domain="douyin.com"):
        raise PermissionError("locked")

    monkeypatch.setattr(f2_cookie, "_read_browser_cookies", _locked)

    try:
        f2.refresh_douyin_cookie("chrome")
    except f2.CookieRefreshError as exc:
        assert "关闭" in str(exc)
    else:
        raise AssertionError("PermissionError 应转成可读错误")


def test_refresh_douyin_cookie_config_path_error_is_actionable(monkeypatch):
    def _missing(_dir=None):
        raise FileNotFoundError("no f2")

    monkeypatch.setattr(f2_cookie, "_f2_config_path", _missing)
    try:
        f2.refresh_douyin_cookie("edge")
    except f2.CookieRefreshError as exc:
        assert "定位 f2 配置失败" in str(exc)
    else:
        raise AssertionError("配置路径错误应转成可读错误")


def test_refresh_douyin_cookie_rejects_unknown_browser():
    with pytest.raises(f2.CookieRefreshError, match="不支持的浏览器"):
        f2.refresh_douyin_cookie("not-a-browser")


def test_refresh_endpoint_returns_result_without_cookie(client, monkeypatch):
    monkeypatch.setattr(
        f2,
        "refresh_douyin_cookie",
        lambda _browser: {
            "ok": True,
            "browser": "edge",
            "cookie_source": "conf/app.yaml",
            "cookie_fields": 2,
            "cookie_len": 20,
        },
    )

    resp = client.post("/api/scraper/f2-cookie/refresh", params={"browser": "edge"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["browser"] == "edge"
    assert "secret-session" not in resp.text


def test_refresh_endpoint_400_for_read_error(client, monkeypatch):
    def _boom(_browser):
        raise f2.CookieRefreshError("浏览器未登录抖音")

    monkeypatch.setattr(f2, "refresh_douyin_cookie", _boom)
    resp = client.post("/api/scraper/f2-cookie/refresh", params={"browser": "edge"})
    assert resp.status_code == 400
    assert "未登录" in resp.text


def test_refresh_endpoint_requires_api_key_when_configured(client, monkeypatch):
    monkeypatch.setattr(settings, "api_key", "secret")
    resp = client.post("/api/scraper/f2-cookie/refresh", params={"browser": "edge"})
    assert resp.status_code == 401
