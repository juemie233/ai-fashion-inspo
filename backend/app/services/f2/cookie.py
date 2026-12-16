"""从本机浏览器读取抖音 Cookie，并写回 f2 配置。

f2 的 ``--auto-cookie`` 已经实现了同一能力（``browser_cookie3`` + 写 app.yaml），
但它的 ``ConfigManager.update_config_with_args`` 会调用 ``click.confirm``，在 API
进程里会阻塞/失败。这里只复用 f2 的浏览器读取函数，自行原子写 YAML，避免交互提示。

安全边界：
- 只在后端本机读取浏览器 Cookie，不返回 Cookie 原文给前端/日志；
- 写配置前备份、写后回读校验，失败恢复旧文件；
- 浏览器必须已登录抖音（至少存在 sessionid/sessionid_ss），否则不覆盖配置。
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any

import yaml

from .common import DEFAULT_F2_DIR
from .f2_path import ensure_clone_f2_on_path

SUPPORTED_BROWSERS = (
    "chrome",
    "edge",
    "firefox",
    "opera",
    "opera_gx",
    "chromium",
    "brave",
    "vivaldi",
    "librewolf",
)

# 游客 Cookie 通常有 ttwid 但没有 sessionid；必须要求登录态标记，
# 避免把游客 Cookie 当成功结果写进 f2 配置。
LOGIN_COOKIE_NAMES = ("sessionid", "sessionid_ss")


class CookieRefreshError(RuntimeError):
    """浏览器 Cookie 读取或 f2 配置写入失败（消息可直接展示给用户）。"""


def _f2_config_path(f2_dir: Path | str | None = None) -> Path:
    """定位 f2 克隆版实际使用的 ``conf/app.yaml``（与 load_f2_runtime 同口径）。"""
    try:
        root = Path(f2_dir or DEFAULT_F2_DIR)
        pkg_file = ensure_clone_f2_on_path(root)
        import f2 as f2_pkg  # noqa: PLC0415 —— 必须在插路径之后导入克隆版
    except Exception as exc:  # noqa: BLE001 —— f2 未安装/路径错误都要给用户可读原因
        raise CookieRefreshError(
            f"定位 f2 配置失败（f2 未安装或工作目录不可用）：{type(exc).__name__}: {exc}"
        ) from exc
    return Path(pkg_file or f2_pkg.__file__).parent / "conf" / "app.yaml"


def _read_browser_cookies(browser: str, domain: str = "douyin.com") -> dict[str, str]:
    """读取浏览器中指定 domain 的 Cookie（独立函数便于测试注入）。"""
    try:  # f2 0.0.1.8 起浏览器 Cookie 工具迁移到 f2.utils.http.browser
        from f2.utils.utils import get_cookie_from_browser  # type: ignore[import-not-found]  # noqa: PLC0415
    except ImportError:
        from f2.utils.http.browser import get_cookie_from_browser  # noqa: PLC0415

    result = get_cookie_from_browser(browser, domain)
    return result if isinstance(result, dict) else {}


def _verify_written_cookie() -> dict[str, Any]:
    """用现有收藏夹诊断验证新 Cookie 是否真的能登录（独立函数便于测试注入）。"""
    from .collects import diagnose_collect_folders  # noqa: PLC0415

    return diagnose_collect_folders()


def _read_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(data, dict):
        raise CookieRefreshError(f"f2 配置格式不是 YAML 对象：{path}")
    return data


def _write_cookie(conf_path: Path, cookie: str) -> None:
    """原子写入 ``douyin.cookie``，保留其它配置键。"""
    data = _read_yaml(conf_path)
    douyin = data.get("douyin")
    if not isinstance(douyin, dict):
        douyin = {}
        data["douyin"] = douyin
    douyin["cookie"] = cookie

    tmp = conf_path.with_name(conf_path.name + ".tmp")
    try:
        tmp.write_text(
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        tmp.replace(conf_path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def refresh_douyin_cookie(
    browser: str,
    f2_dir: Path | str | None = None,
    *,
    verify: bool = True,
) -> dict[str, Any]:
    """从本机浏览器读取抖音 Cookie 并更新 f2 ``app.yaml``。

    Raises:
        CookieRefreshError: 浏览器不支持、未登录、读取失败或配置写入失败。
    """
    selected = str(browser or "").strip().lower()
    if selected not in SUPPORTED_BROWSERS:
        raise CookieRefreshError(f"不支持的浏览器：{browser}")

    try:
        conf_path = _f2_config_path(f2_dir)
    except CookieRefreshError:
        raise
    except Exception as exc:  # noqa: BLE001 —— 路径/导入异常统一给用户可读原因
        raise CookieRefreshError(f"定位 f2 配置失败：{type(exc).__name__}: {exc}") from exc
    try:
        cookies = _read_browser_cookies(selected)
    except (PermissionError, sqlite3.OperationalError) as exc:
        raise CookieRefreshError(
            "读取浏览器 Cookie 被拒绝：请先完全关闭对应浏览器（Chrome/Edge 会锁住 Cookie 数据库）后重试"
        ) from exc
    except Exception as exc:  # noqa: BLE001 —— f2/browser_cookie3 的异常类型因平台而异
        raise CookieRefreshError(f"读取浏览器 Cookie 失败：{type(exc).__name__}: {exc}") from exc

    if not cookies:
        raise CookieRefreshError(
            "没有读到 douyin.com 的 Cookie：请先在浏览器打开并登录抖音，再关闭浏览器后重试"
        )
    if not any(str(cookies.get(name) or "").strip() for name in LOGIN_COOKIE_NAMES):
        raise CookieRefreshError(
            "浏览器里没有抖音登录态（缺少 sessionid/sessionid_ss）：请先在浏览器登录抖音"
        )

    normalized_cookies = {
        str(name): str(value)
        for name, value in cookies.items()
        if str(name or "").strip() and value is not None
    }
    if not normalized_cookies:
        raise CookieRefreshError("浏览器 Cookie 为空，无法写入 f2 配置")
    cookie_text = "; ".join(f"{name}={value}" for name, value in normalized_cookies.items())
    backup = conf_path.with_name(conf_path.name + ".cookie-bak")
    had_config = conf_path.exists()
    if had_config:
        try:
            shutil.copy2(conf_path, backup)
        except OSError as exc:
            raise CookieRefreshError(f"f2 配置备份失败：{type(exc).__name__}: {exc}") from exc
    try:
        _write_cookie(conf_path, cookie_text)
        # 回读校验：避免 YAML 写入异常却返回成功
        actual = str((_read_yaml(conf_path).get("douyin") or {}).get("cookie") or "")
        if actual != cookie_text:
            raise CookieRefreshError("f2 配置回读不一致，已恢复旧配置")
    except Exception as exc:
        if had_config and backup.exists():
            backup.replace(conf_path)
        elif not had_config:
            conf_path.unlink(missing_ok=True)
        if isinstance(exc, CookieRefreshError):
            raise
        raise CookieRefreshError(f"写入 f2 配置失败：{type(exc).__name__}: {exc}") from exc

    verification: dict[str, Any] = {"verified": None, "state": "skipped"}
    if verify:
        try:
            diagnosis = _verify_written_cookie()
            state = str(diagnosis.get("state") or "")
            if state in ("ok", "no_folders"):
                verification = {"verified": True, "state": state}
            elif state == "cookie_expired":
                raise CookieRefreshError(
                    "浏览器 Cookie 已失效（抖音返回用户未登录），已恢复旧 f2 配置："
                    "请先在浏览器重新登录抖音，再关闭浏览器后重试"
                )
            elif state == "config_error":
                raise CookieRefreshError("新 Cookie 写入后 f2 配置校验失败，已恢复旧配置")
            else:
                verification = {
                    "verified": False,
                    "state": state or "unknown",
                    "message": "Cookie 已写入，但暂时无法通过抖音接口验证（网络/风控）",
                }
        except CookieRefreshError:
            if had_config and backup.exists():
                backup.replace(conf_path)
            elif not had_config:
                conf_path.unlink(missing_ok=True)
            raise
        except Exception as exc:  # noqa: BLE001 —— 验证失败不恢复：可能只是网络问题
            verification = {
                "verified": False,
                "state": "verify_error",
                "message": f"Cookie 已写入，但验证请求失败：{type(exc).__name__}",
            }

    backup.unlink(missing_ok=True)

    return {
        "ok": True,
        "browser": selected,
        "cookie_source": str(conf_path),
        "cookie_fields": len(normalized_cookies),
        "cookie_len": len(cookie_text),
        **verification,
    }
