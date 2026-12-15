"""f2 Cookie 自动刷新（``app/services/f2/cookie.py``）边界与失败恢复测试。

覆盖点：配置定位、浏览器读取适配、YAML 原子写入与回滚、回读校验、
验证结果分类（ok / no_folders / cookie_expired / config_error / 网络异常）、
游客 Cookie 与空 Cookie 拒绝。全程打桩，不读真实浏览器 Cookie、不碰真实 f2 配置。
"""

from __future__ import annotations

import sqlite3
import sys
import types
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.services.f2 import collects as collects_mod
from app.services.f2 import cookie as f2_cookie
from app.services.f2.cookie import CookieRefreshError


# ── 辅助：造配置 / 假 f2 模块 / 假读取与验证 ─────────────────────


def _write_config(path: Path, cookie: str = "old=1", *, douyin: Any = None) -> None:
    """写一份最小 f2 app.yaml（保留其它配置键，便于断言「不覆盖无关键」）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {
        "douyin": {"cookie": cookie, "timeout": 10} if douyin is None else douyin,
        "bark": {"autoCopy": 1},
    }
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _install_fake_f2(
    monkeypatch: pytest.MonkeyPatch,
    pkg_file: Path,
    *,
    cookie_reader: Any = None,
) -> None:
    """注入假的 ``f2`` / ``f2.utils.utils`` 模块（CI 未安装 f2 也能测适配层）。"""
    pkg = types.ModuleType("f2")
    pkg.__file__ = str(pkg_file)
    monkeypatch.setitem(sys.modules, "f2", pkg)

    utils_pkg = types.ModuleType("f2.utils")
    utils_mod = types.ModuleType("f2.utils.utils")
    utils_mod.get_cookie_from_browser = cookie_reader or (  # type: ignore[attr-defined]
        lambda browser, domain: {}
    )
    monkeypatch.setitem(sys.modules, "f2.utils", utils_pkg)
    monkeypatch.setitem(sys.modules, "f2.utils.utils", utils_mod)


def _prepare_scope(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    existing: bool = True,
    old_cookie: str = "old=1",
) -> Path:
    """把配置路径指向 tmp_path/app.yaml，并按需预置旧配置。"""
    conf = tmp_path / "app.yaml"
    if existing:
        _write_config(conf, old_cookie)
    monkeypatch.setattr(f2_cookie, "_f2_config_path", lambda _dir=None: conf)
    return conf


def _patch_reader(
    monkeypatch: pytest.MonkeyPatch,
    cookies: Any = None,
    *,
    error: BaseException | None = None,
) -> None:
    if error is not None:

        def _boom(_browser: str, _domain: str = "douyin.com") -> dict[str, str]:
            raise error

        monkeypatch.setattr(f2_cookie, "_read_browser_cookies", _boom)
        return
    monkeypatch.setattr(
        f2_cookie,
        "_read_browser_cookies",
        lambda _browser, _domain="douyin.com": {} if cookies is None else cookies,
    )


def _patch_verify(
    monkeypatch: pytest.MonkeyPatch,
    *,
    result: dict[str, Any] | None = None,
    error: BaseException | None = None,
) -> list[str]:
    """打桩验证函数；有 error 时抛异常。返回调用记录列表。"""
    calls: list[str] = []
    if error is not None:

        def _boom() -> dict[str, Any]:
            calls.append("called")
            raise error

        monkeypatch.setattr(f2_cookie, "_verify_written_cookie", _boom)
        return calls

    def _ok() -> dict[str, Any]:
        calls.append("called")
        return result if result is not None else {"state": "ok"}

    monkeypatch.setattr(f2_cookie, "_verify_written_cookie", _ok)
    return calls


def _read_cookie(conf: Path) -> str:
    data = yaml.safe_load(conf.read_text(encoding="utf-8"))
    return str((data.get("douyin") or {}).get("cookie") or "")


# ── _f2_config_path / _read_browser_cookies / _verify_written_cookie ──


def test_f2_config_path_uses_ensure_clone_result(monkeypatch, tmp_path):
    """克隆版路径由 ``ensure_clone_f2_on_path`` 决定，配置落在 ``<pkg>/conf/app.yaml``。"""
    pkg_file = tmp_path / "clone" / "f2" / "__init__.py"
    _install_fake_f2(monkeypatch, pkg_file)
    monkeypatch.setattr(f2_cookie, "ensure_clone_f2_on_path", lambda _root: str(pkg_file))

    assert f2_cookie._f2_config_path(tmp_path) == pkg_file.parent / "conf" / "app.yaml"


def test_f2_config_path_falls_back_to_module_file(monkeypatch, tmp_path):
    """ensure 返回空串（未在克隆目录发现 f2）时，回退到已导入 f2 的 ``__file__``。"""
    pkg_file = tmp_path / "site-packages" / "f2" / "__init__.py"
    _install_fake_f2(monkeypatch, pkg_file)
    monkeypatch.setattr(f2_cookie, "ensure_clone_f2_on_path", lambda _root: "")

    assert f2_cookie._f2_config_path() == pkg_file.parent / "conf" / "app.yaml"


def test_f2_config_path_wraps_ensure_error(monkeypatch, tmp_path):
    """定位失败要转成可读的 ``CookieRefreshError``（消息带异常类型便于排查）。"""

    def _boom(_root: Any) -> str:
        raise RuntimeError("f2 目录不可读")

    monkeypatch.setattr(f2_cookie, "ensure_clone_f2_on_path", _boom)
    with pytest.raises(CookieRefreshError, match="定位 f2 配置失败.*RuntimeError"):
        f2_cookie._f2_config_path(tmp_path)


def test_read_browser_cookies_adapts_dict_and_non_dict(monkeypatch):
    """f2 读取函数返回非 dict 时归一成空 dict，避免上层 ``.get`` 崩。"""
    seen: list[tuple[str, str]] = []

    def _reader(browser: str, domain: str) -> Any:
        seen.append((browser, domain))
        return {"sessionid": "abc"}

    pkg_file = Path("pkg") / "f2" / "__init__.py"
    _install_fake_f2(monkeypatch, pkg_file, cookie_reader=_reader)
    assert f2_cookie._read_browser_cookies("edge") == {"sessionid": "abc"}
    assert seen == [("edge", "douyin.com")]

    _install_fake_f2(monkeypatch, pkg_file, cookie_reader=lambda _b, _d: ["not", "a", "dict"])
    assert f2_cookie._read_browser_cookies("chrome") == {}


def test_verify_written_cookie_delegates_to_collects_diagnosis(monkeypatch):
    """验证入口直接复用收藏夹诊断（与手动扫描同一口径）。"""
    monkeypatch.setattr(
        collects_mod,
        "diagnose_collect_folders",
        lambda _dir=None: {"ok": True, "state": "ok", "issues": []},
    )
    assert f2_cookie._verify_written_cookie() == {"ok": True, "state": "ok", "issues": []}


# ── YAML 读写 ────────────────────────────────────────────────────


def test_read_yaml_missing_file_returns_empty_dict(tmp_path):
    assert f2_cookie._read_yaml(tmp_path / "missing.yaml") == {}


def test_read_yaml_rejects_non_dict_document(tmp_path):
    """配置是 YAML 数组/标量时给明确错误，而不是后续 ``data.get`` 崩掉。"""
    path = tmp_path / "app.yaml"
    path.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(CookieRefreshError, match="不是 YAML 对象"):
        f2_cookie._read_yaml(path)


def test_write_cookie_preserves_unrelated_keys_and_creates_douyin_section(tmp_path):
    """``douyin`` 段缺失时新建，其它配置键原样保留。"""
    conf = tmp_path / "app.yaml"
    conf.write_text(yaml.safe_dump({"bark": {"autoCopy": 1}}, sort_keys=False), encoding="utf-8")

    f2_cookie._write_cookie(conf, "sessionid=new")

    data = yaml.safe_load(conf.read_text(encoding="utf-8"))
    assert data["douyin"]["cookie"] == "sessionid=new"
    assert data["bark"] == {"autoCopy": 1}
    assert not (tmp_path / "app.yaml.tmp").exists()


def test_write_cookie_replaces_non_dict_douyin_section(tmp_path):
    """历史/手改配置里 ``douyin`` 不是 dict（如字符串）时重建为 dict，不抛错。"""
    conf = tmp_path / "app.yaml"
    _write_config(conf, douyin="oops")
    # 先把 douyin 改成标量，模拟脏配置
    data = yaml.safe_load(conf.read_text(encoding="utf-8"))
    data["douyin"] = "oops"
    conf.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    f2_cookie._write_cookie(conf, "sessionid=fixed")

    data = yaml.safe_load(conf.read_text(encoding="utf-8"))
    assert data["douyin"] == {"cookie": "sessionid=fixed"}
    assert data["bark"] == {"autoCopy": 1}


def test_write_cookie_cleans_tmp_file_when_replace_fails(tmp_path, monkeypatch):
    """原子替换失败时临时文件必须清掉，旧配置保持原样。"""
    conf = tmp_path / "app.yaml"
    _write_config(conf, "old=1")
    original = conf.read_text(encoding="utf-8")

    def _boom(self: Path, _target: Any) -> None:
        raise OSError("rename failed")

    monkeypatch.setattr(Path, "replace", _boom)
    with pytest.raises(OSError, match="rename failed"):
        f2_cookie._write_cookie(conf, "sessionid=new")

    assert not (tmp_path / "app.yaml.tmp").exists()
    assert conf.read_text(encoding="utf-8") == original


# ── refresh_douyin_cookie：参数与读取错误 ───────────────────────


@pytest.mark.parametrize("browser", ["", "  ", "wechat", "safari"])
def test_refresh_rejects_unsupported_or_blank_browser(browser):
    with pytest.raises(CookieRefreshError, match="不支持的浏览器"):
        f2_cookie.refresh_douyin_cookie(browser)


def test_refresh_normalizes_browser_name(monkeypatch, tmp_path):
    """浏览器名大小写与首尾空白要归一化后再读。"""
    conf = _prepare_scope(monkeypatch, tmp_path)
    caught: list[str] = []

    def _reader(browser: str, _domain: str = "douyin.com") -> dict[str, str]:
        caught.append(browser)
        return {"sessionid": "s"}

    monkeypatch.setattr(f2_cookie, "_read_browser_cookies", _reader)
    _patch_verify(monkeypatch, result={"state": "ok"})

    result = f2_cookie.refresh_douyin_cookie("  EDGE  ")
    assert result["browser"] == "edge"
    assert caught == ["edge"]
    assert _read_cookie(conf) == "sessionid=s"


def test_refresh_propagates_custom_config_path_error(monkeypatch, tmp_path):
    """``_f2_config_path`` 已抛出 ``CookieRefreshError`` 时原样透传，不重复包一层。"""

    def _boom(_dir: Any = None) -> Path:
        raise CookieRefreshError("自定义配置路径错误")

    monkeypatch.setattr(f2_cookie, "_f2_config_path", _boom)
    with pytest.raises(CookieRefreshError, match="^自定义配置路径错误$"):
        f2_cookie.refresh_douyin_cookie("edge")


def test_refresh_wraps_unknown_read_error(monkeypatch, tmp_path):
    _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, error=RuntimeError("browser_cookie3 crashed"))
    with pytest.raises(CookieRefreshError, match="读取浏览器 Cookie 失败.*RuntimeError"):
        f2_cookie.refresh_douyin_cookie("chrome")


def test_refresh_operational_error_mentions_closing_browser(monkeypatch, tmp_path):
    """sqlite 被浏览器锁住（OperationalError）时给「先关闭浏览器」的可操作提示。"""
    _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, error=sqlite3.OperationalError("database is locked"))
    with pytest.raises(CookieRefreshError, match="关闭"):
        f2_cookie.refresh_douyin_cookie("chrome")


def test_refresh_rejects_empty_cookie_dict(monkeypatch, tmp_path):
    conf = _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, cookies={})
    with pytest.raises(CookieRefreshError, match="没有读到 douyin.com 的 Cookie"):
        f2_cookie.refresh_douyin_cookie("chrome")
    assert _read_cookie(conf) == "old=1"


def test_refresh_rejects_whitespace_sessionid_as_guest(monkeypatch, tmp_path):
    """sessionid 只有空白不算登录态，不能覆盖旧配置。"""
    conf = _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, cookies={"sessionid": "   ", "ttwid": "x"})
    with pytest.raises(CookieRefreshError, match="登录态"):
        f2_cookie.refresh_douyin_cookie("chrome")
    assert _read_cookie(conf) == "old=1"


def test_refresh_accepts_sessionid_ss_only(monkeypatch, tmp_path):
    """只带 ``sessionid_ss`` 也算登录态（LOGIN_COOKIE_NAMES 两个都认）。"""
    conf = _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, cookies={"sessionid_ss": "ss-value"})
    _patch_verify(monkeypatch, result={"state": "ok"})

    result = f2_cookie.refresh_douyin_cookie("chrome")

    assert result["ok"] is True
    assert result["cookie_fields"] == 1
    assert _read_cookie(conf) == "sessionid_ss=ss-value"


def test_refresh_filters_blank_names_and_none_values(monkeypatch, tmp_path):
    """空 name / value=None 不写进 Cookie；其他字段保留字符串化。"""
    conf = _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(
        monkeypatch,
        cookies={"sessionid": "abc", "": "drop", "   ": "drop2", "ttwid": None, "uid": 42},
    )
    _patch_verify(monkeypatch, result={"state": "ok"})

    result = f2_cookie.refresh_douyin_cookie("edge")

    assert result["cookie_fields"] == 2
    assert _read_cookie(conf) == "sessionid=abc; uid=42"
    assert result["cookie_len"] == len("sessionid=abc; uid=42")


# ── refresh_douyin_cookie：写入/回读/备份失败恢复 ────────────────


def test_refresh_backup_failure_is_actionable(monkeypatch, tmp_path):
    """备份写不出去就不该继续改配置：直接报错且旧配置不变。"""
    conf = _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, cookies={"sessionid": "new"})

    def _boom(_src: Any, _dst: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(f2_cookie.shutil, "copy2", _boom)

    with pytest.raises(CookieRefreshError, match="f2 配置备份失败"):
        f2_cookie.refresh_douyin_cookie("edge")

    assert _read_cookie(conf) == "old=1"
    assert not (tmp_path / "app.yaml.cookie-bak").exists()


def test_refresh_readback_mismatch_restores_old_config(monkeypatch, tmp_path):
    """写入后回读不一致：按失败处理并恢复旧配置（不能返回成功）。"""
    conf = _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, cookies={"sessionid": "new"})

    def _wrong_write(conf_path: Path, _cookie: str) -> None:
        data = yaml.safe_load(conf_path.read_text(encoding="utf-8")) or {}
        data.setdefault("douyin", {})["cookie"] = "someone-else"
        conf_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    monkeypatch.setattr(f2_cookie, "_write_cookie", _wrong_write)

    with pytest.raises(CookieRefreshError, match="回读不一致"):
        f2_cookie.refresh_douyin_cookie("edge")

    assert _read_cookie(conf) == "old=1"
    assert not (tmp_path / "app.yaml.cookie-bak").exists()


def test_refresh_write_failure_without_existing_config_leaves_no_file(monkeypatch, tmp_path):
    """原本没有配置：写入失败后不能留下半成品文件。"""
    conf = _prepare_scope(monkeypatch, tmp_path, existing=False)
    _patch_reader(monkeypatch, cookies={"sessionid": "new"})

    def _fail(_path: Path, _cookie: str) -> None:
        raise OSError("read-only fs")

    monkeypatch.setattr(f2_cookie, "_write_cookie", _fail)

    with pytest.raises(CookieRefreshError, match="写入 f2 配置失败"):
        f2_cookie.refresh_douyin_cookie("edge")

    assert not conf.exists()
    assert not (tmp_path / "app.yaml.cookie-bak").exists()


def test_refresh_readback_mismatch_without_existing_config_removes_new_file(monkeypatch, tmp_path):
    """原本没有配置且回读不一致：把刚写出的新配置删掉。"""
    conf = _prepare_scope(monkeypatch, tmp_path, existing=False)
    _patch_reader(monkeypatch, cookies={"sessionid": "new"})

    def _wrong_write(conf_path: Path, _cookie: str) -> None:
        conf_path.write_text("douyin:\n  cookie: wrong\n", encoding="utf-8")

    monkeypatch.setattr(f2_cookie, "_write_cookie", _wrong_write)

    with pytest.raises(CookieRefreshError, match="回读不一致"):
        f2_cookie.refresh_douyin_cookie("edge")

    assert not conf.exists()


def test_refresh_creates_config_when_missing(monkeypatch, tmp_path):
    """首次刷新（无历史配置）：新建 app.yaml，且不残留备份文件。"""
    conf = _prepare_scope(monkeypatch, tmp_path, existing=False)
    _patch_reader(monkeypatch, cookies={"sessionid": "fresh", "ttwid": "t"})
    _patch_verify(monkeypatch, result={"state": "no_folders"})

    result = f2_cookie.refresh_douyin_cookie("edge")

    assert result["ok"] is True
    assert result["verified"] is True
    assert result["state"] == "no_folders"
    assert _read_cookie(conf) == "sessionid=fresh; ttwid=t"
    assert not (tmp_path / "app.yaml.cookie-bak").exists()


def test_refresh_malformed_existing_yaml_is_wrapped_and_preserved(monkeypatch, tmp_path):
    """旧配置本身不是合法 YAML：报可读错误并保留原文件（不把它替换成新配置）。"""
    conf = _prepare_scope(monkeypatch, tmp_path, existing=False)
    conf.write_text("douyin: [unclosed\n  cookie: x\n", encoding="utf-8")
    original = conf.read_text(encoding="utf-8")
    _patch_reader(monkeypatch, cookies={"sessionid": "new"})

    with pytest.raises(CookieRefreshError, match="写入 f2 配置失败"):
        f2_cookie.refresh_douyin_cookie("edge")

    assert conf.read_text(encoding="utf-8") == original
    assert not (tmp_path / "app.yaml.cookie-bak").exists()


# ── refresh_douyin_cookie：验证结果分类 ─────────────────────────


@pytest.mark.parametrize("state", ["ok", "no_folders"])
def test_refresh_verification_success_states(monkeypatch, tmp_path, state):
    conf = _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, cookies={"sessionid": "new"})
    _patch_verify(monkeypatch, result={"state": state})

    result = f2_cookie.refresh_douyin_cookie("edge")

    assert result["verified"] is True
    assert result["state"] == state
    assert _read_cookie(conf) == "sessionid=new"
    assert not (tmp_path / "app.yaml.cookie-bak").exists()


def test_refresh_verification_expired_restores_old_config(monkeypatch, tmp_path):
    """验证返回 cookie_expired：恢复旧配置并给出重新登录指引。"""
    conf = _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, cookies={"sessionid": "stale"})
    _patch_verify(monkeypatch, result={"state": "cookie_expired"})

    with pytest.raises(CookieRefreshError, match="已失效"):
        f2_cookie.refresh_douyin_cookie("edge")

    assert _read_cookie(conf) == "old=1"
    assert not (tmp_path / "app.yaml.cookie-bak").exists()


def test_refresh_verification_expired_without_old_config_removes_new_file(monkeypatch, tmp_path):
    """没有旧配置可恢复时，验证失败必须把新写出的配置删掉，不能留下失效登录态。"""
    conf = _prepare_scope(monkeypatch, tmp_path, existing=False)
    _patch_reader(monkeypatch, cookies={"sessionid": "stale"})
    _patch_verify(monkeypatch, result={"state": "cookie_expired"})

    with pytest.raises(CookieRefreshError, match="已失效"):
        f2_cookie.refresh_douyin_cookie("edge")

    assert not conf.exists()


def test_refresh_verification_config_error_restores_old_config(monkeypatch, tmp_path):
    """验证阶段读不回配置（config_error）：恢复旧配置并报错。"""
    conf = _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, cookies={"sessionid": "new"})
    _patch_verify(monkeypatch, result={"state": "config_error"})

    with pytest.raises(CookieRefreshError, match="配置校验失败"):
        f2_cookie.refresh_douyin_cookie("edge")

    assert _read_cookie(conf) == "old=1"


def test_refresh_verification_network_unknown_is_not_fatal(monkeypatch, tmp_path):
    """验证接口被风控/网络不可达：Cookie 已写入，返回 verified=False 而不是失败。"""
    conf = _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, cookies={"sessionid": "new"})
    _patch_verify(monkeypatch, result={"state": "api_error"})

    result = f2_cookie.refresh_douyin_cookie("edge")

    assert result["ok"] is True
    assert result["verified"] is False
    assert result["state"] == "api_error"
    assert "无法通过抖音接口验证" in result["message"]
    assert _read_cookie(conf) == "sessionid=new"
    assert not (tmp_path / "app.yaml.cookie-bak").exists()


def test_refresh_verification_unexpected_exception_is_not_fatal(monkeypatch, tmp_path):
    """验证函数抛意外异常：不恢复配置、任务仍成功，但标记 verify_error。"""
    conf = _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, cookies={"sessionid": "new"})
    _patch_verify(monkeypatch, error=RuntimeError("network exploded"))

    result = f2_cookie.refresh_douyin_cookie("edge")

    assert result["ok"] is True
    assert result["verified"] is False
    assert result["state"] == "verify_error"
    assert "RuntimeError" in result["message"]
    assert _read_cookie(conf) == "sessionid=new"
    assert not (tmp_path / "app.yaml.cookie-bak").exists()


def test_refresh_verify_false_skips_verification(monkeypatch, tmp_path):
    """显式 verify=False：不调用验证、结果标记 skipped（用于离线/批量场景）。"""
    _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, cookies={"sessionid": "new"})
    calls = _patch_verify(monkeypatch, error=AssertionError("verify=False 不该调用验证"))

    result = f2_cookie.refresh_douyin_cookie("edge", verify=False)

    assert result["ok"] is True
    assert result["verified"] is None
    assert result["state"] == "skipped"
    assert calls == []


def test_refresh_verification_custom_cookie_refresh_error_restores(monkeypatch, tmp_path):
    """验证函数直接抛 ``CookieRefreshError``：同样恢复旧配置并原样上抛。"""
    conf = _prepare_scope(monkeypatch, tmp_path)
    _patch_reader(monkeypatch, cookies={"sessionid": "new"})
    _patch_verify(monkeypatch, error=CookieRefreshError("验证通道不可用"))

    with pytest.raises(CookieRefreshError, match="验证通道不可用"):
        f2_cookie.refresh_douyin_cookie("edge")

    assert _read_cookie(conf) == "old=1"
    assert not (tmp_path / "app.yaml.cookie-bak").exists()
