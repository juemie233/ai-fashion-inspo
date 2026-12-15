"""f2 作品页浏览器兜底（``app/services/f2/browser.py``）边界与异常分支测试。

全部打桩：不启动真实 Playwright、不联网；通过向 ``sys.modules`` 注入假的
``playwright.sync_api`` 模块覆盖正常/异常路径，因此 Linux CI 未安装浏览器也能跑。
"""

from __future__ import annotations

import asyncio
import sys
import types
from typing import Any

import pytest

from app.services.f2 import browser as browser_mod
from app.services.f2 import collects as collects_mod
from app.services.f2.browser import (
    _parse_cookie,
    parse_detail_payload,
    resolve_douyin_author_by_page,
)


# ── 假 Playwright 对象图 ─────────────────────────────────────────


class _FakeResponse:
    """假的 Playwright Response：可返回 JSON，也可在 ``json()`` 时抛异常。"""

    def __init__(
        self,
        url: str,
        payload: Any = None,
        *,
        json_error: BaseException | None = None,
    ) -> None:
        self.url = url
        self._payload = payload
        self._json_error = json_error

    def json(self) -> Any:
        if self._json_error is not None:
            raise self._json_error
        return self._payload


class _FakePage:
    """假的 Page：``goto`` 时把预置响应依次喂给 ``response`` 监听器。"""

    def __init__(
        self,
        responses: list[_FakeResponse] | None = None,
        *,
        goto_error: BaseException | None = None,
        listener_error: BaseException | None = None,
    ) -> None:
        self.responses = list(responses or [])
        self.goto_error = goto_error
        self.listener_error = listener_error
        self.listeners: dict[str, Any] = {}
        self.goto_calls: list[tuple[str, dict[str, Any]]] = []
        self.waits: list[int] = []
        self.removed: list[tuple[str, Any]] = []

    def on(self, event: str, handler: Any) -> None:
        self.listeners[event] = handler

    def remove_listener(self, event: str, handler: Any) -> None:
        self.removed.append((event, handler))
        if self.listener_error is not None:
            raise self.listener_error

    def goto(self, url: str, **kwargs: Any) -> None:
        self.goto_calls.append((url, kwargs))
        if self.goto_error is not None:
            raise self.goto_error
        handler = self.listeners.get("response")
        for response in self.responses:
            if handler is not None:
                handler(response)

    def wait_for_timeout(self, ms: int) -> None:
        self.waits.append(ms)


class _FakeContext:
    def __init__(self, page: _FakePage) -> None:
        self.page = page
        self.cookies: list[dict[str, str]] | None = None
        self.context_kwargs: dict[str, Any] = {}

    def add_cookies(self, cookies: list[dict[str, str]]) -> None:
        self.cookies = cookies

    def new_page(self) -> _FakePage:
        return self.page


class _FakeBrowser:
    def __init__(self, page: _FakePage, *, close_error: BaseException | None = None) -> None:
        self.page = page
        self.close_error = close_error
        self.context: _FakeContext | None = None
        self.closed = False

    def new_context(self, **kwargs: Any) -> _FakeContext:
        context = _FakeContext(self.page)
        context.context_kwargs = kwargs
        self.context = context
        return context

    def close(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class _FakeChromium:
    def __init__(self, browser: _FakeBrowser, *, launch_error: BaseException | None = None) -> None:
        self.browser = browser
        self.launch_error = launch_error
        self.launch_calls: list[dict[str, Any]] = []

    def launch(self, **kwargs: Any) -> _FakeBrowser:
        self.launch_calls.append(kwargs)
        if self.launch_error is not None:
            raise self.launch_error
        return self.browser


class _FakePlaywright:
    """假的 ``sync_playwright()`` 上下文管理器。"""

    def __init__(self, chromium: _FakeChromium, *, enter_error: BaseException | None = None) -> None:
        self.chromium = chromium
        self.enter_error = enter_error

    def __enter__(self) -> _FakePlaywright:
        if self.enter_error is not None:
            raise self.enter_error
        return self

    def __exit__(self, *_exc: Any) -> bool:
        return False


class _PlaywrightHarness:
    """把假 Playwright 装进 ``sys.modules``，并暴露页/浏览器/启动参数供断言。"""

    def __init__(self, page: _FakePage, browser: _FakeBrowser, chromium: _FakeChromium) -> None:
        self.page = page
        self.browser = browser
        self.chromium = chromium


def _install_fake_playwright(
    monkeypatch: pytest.MonkeyPatch,
    page: _FakePage,
    *,
    browser_close_error: BaseException | None = None,
    launch_error: BaseException | None = None,
    enter_error: BaseException | None = None,
) -> _PlaywrightHarness:
    browser = _FakeBrowser(page, close_error=browser_close_error)
    chromium = _FakeChromium(browser, launch_error=launch_error)
    pw = _FakePlaywright(chromium, enter_error=enter_error)
    module = types.ModuleType("playwright.sync_api")
    module.sync_playwright = lambda: pw  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    return _PlaywrightHarness(page, browser, chromium)


def _patch_runtime(
    monkeypatch: pytest.MonkeyPatch,
    *,
    runtime: dict[str, Any] | None = None,
    error: BaseException | None = None,
) -> None:
    """打桩 ``collects.load_f2_runtime``（browser 在函数内延迟导入它）。"""
    if error is not None:

        def _boom(f2_dir: Any = None) -> tuple[dict, str]:
            raise error

        monkeypatch.setattr(collects_mod, "load_f2_runtime", _boom)
        return
    payload = runtime if runtime is not None else {
        "cookie": "sessionid=test-session; ttwid=1",
        "headers": {"User-Agent": "UnitTestUA/1.0"},
    }
    monkeypatch.setattr(collects_mod, "load_f2_runtime", lambda f2_dir=None: (payload, "conf/app.yaml"))


def _detail_response(sec_uid: str = "MS4wLjABAAAA_author", nickname: str = "作者") -> _FakeResponse:
    return _FakeResponse(
        "https://www.douyin.com/aweme/v1/web/aweme/detail/?aweme_id=1",
        {"aweme_detail": {"author": {"sec_uid": sec_uid, "nickname": nickname}}},
    )


# ── _parse_cookie：残缺/畸形 Cookie 串 ─────────────────────────


def test_parse_cookie_skips_blank_and_malformed_entries():
    """空串、无等号、空 name 的片段必须跳过，不能生成空名 Cookie。"""
    assert _parse_cookie("") == []
    assert _parse_cookie("   ; ; ;") == []
    cookies = _parse_cookie("  =orphan; noequals; a=1; ; = ; b = x=y ; c= ")
    by_name = {c["name"]: c["value"] for c in cookies}
    assert by_name == {"a": "1", "b": "x=y", "c": ""}
    assert all(c["domain"] == ".douyin.com" and c["path"] == "/" for c in cookies)


# ── parse_detail_payload：响应结构防御与 filter_reason 映射 ─────


def test_parse_detail_payload_non_dict_payload_returns_general_reason():
    """payload 不是 dict（风控页/异常响应）时不应抛错，返回通用不可查看原因。"""
    result = parse_detail_payload("not-a-dict")  # type: ignore[arg-type]
    assert result["ok"] is False
    assert result["source"] == "browser"
    assert result["filter_reason"] == ""
    assert "无法查看" in result["reason"]


def test_parse_detail_payload_empty_dict_returns_general_reason():
    result = parse_detail_payload({})
    assert result["ok"] is False
    assert "无法查看" in result["reason"]


def test_parse_detail_payload_missing_nickname_is_not_ok():
    """有 sec_uid 但缺昵称：不伪造作者，返回明确原因。"""
    result = parse_detail_payload({"aweme_detail": {"author": {"sec_uid": "MS4w_x"}}})
    assert result["ok"] is False
    assert result["sec_user_id"] == ""
    assert result["reason"] == "作品详情里没有作者 sec_uid/nickname"


def test_parse_detail_payload_missing_sec_uid_is_not_ok():
    result = parse_detail_payload({"aweme_detail": {"author": {"nickname": "某作者"}}})
    assert result["ok"] is False
    assert result["reason"] == "作品详情里没有作者 sec_uid/nickname"


def test_parse_detail_payload_empty_aweme_detail_dict_is_no_author():
    """``aweme_detail`` 是空 dict 时走「详情里没有作者」，不是「无法查看」分支。"""
    result = parse_detail_payload({"aweme_detail": {}, "filter_detail": {"filter_reason": "status_deleted"}})
    assert result["ok"] is False
    assert result["filter_reason"] == ""
    assert result["reason"] == "作品详情里没有作者 sec_uid/nickname"


def test_parse_detail_payload_camelcase_ip_location_and_strip():
    """``ipLocation`` 兼容字段与首尾空白：返回前必须 strip。"""
    result = parse_detail_payload(
        {
            "aweme_detail": {
                "author": {
                    "sec_uid": "  MS4w_abc  ",
                    "nickname": "  作者名  ",
                    "ipLocation": "  上海  ",
                }
            }
        }
    )
    assert result["ok"] is True
    assert result["sec_user_id"] == "MS4w_abc"
    assert result["nickname"] == "作者名"
    assert result["ip_location"] == "上海"


def test_parse_detail_payload_non_string_ids_are_stringified():
    """抖音接口偶发数字形态字段：统一转字符串，避免下游比较/判重异常。"""
    result = parse_detail_payload({"aweme_detail": {"author": {"sec_uid": 123456, "nickname": 678}}})
    assert result["ok"] is True
    assert result["sec_user_id"] == "123456"
    assert result["nickname"] == "678"


@pytest.mark.parametrize(
    ("filter_reason", "expected_text"),
    [
        ("status_self_see", "仅作者自己可见"),
        ("status_deleted", "已被删除"),
        ("status_friend_see", "仅好友可见"),
        ("author_secret", "隐私"),
        ("brand_new_reason", "暂时无法查看"),
    ],
)
def test_parse_detail_payload_maps_filter_reasons(filter_reason: str, expected_text: str):
    """filter_reason 已知值给中文原因，未知值降级为通用文案且保留原始码。"""
    result = parse_detail_payload(
        {"aweme_detail": None, "filter_detail": {"filter_reason": filter_reason}}
    )
    assert result["ok"] is False
    assert result["filter_reason"] == filter_reason
    assert expected_text in result["reason"]


def test_parse_detail_payload_missing_filter_detail_uses_general_reason():
    result = parse_detail_payload({"aweme_detail": None})
    assert result["ok"] is False
    assert result["filter_reason"] == ""
    assert "暂时无法查看" in result["reason"]


@pytest.mark.parametrize(
    "payload",
    [
        {"aweme_detail": {"author": "abc"}},
        {"aweme_detail": {"author": ["not", "dict"]}},
        {"aweme_detail": {"author": 123}},
    ],
)
def test_parse_detail_payload_non_dict_author_is_no_author(payload):
    """author 不是 dict（畸形响应）：返回可读失败，不抛 AttributeError。"""
    result = parse_detail_payload(payload)
    assert result["ok"] is False
    assert result["sec_user_id"] == ""
    assert result["nickname"] == ""
    assert result["reason"] == "作品详情里没有作者 sec_uid/nickname"


@pytest.mark.parametrize("filter_detail", ["weird", ["x"], 123, True])
def test_parse_detail_payload_non_dict_filter_detail_falls_back_to_general_reason(
    filter_detail,
):
    """filter_detail 不是 dict：按无 filter 详情处理，返回通用不可查看原因。"""
    result = parse_detail_payload({"aweme_detail": None, "filter_detail": filter_detail})
    assert result["ok"] is False
    assert result["filter_reason"] == ""
    assert "暂时无法查看" in result["reason"]


# ── resolve_douyin_author_by_page：前置校验与降级原因 ───────────


@pytest.mark.parametrize("aweme_id", ["", "   ", None])
def test_resolve_rejects_missing_aweme_id_without_touching_f2(aweme_id, monkeypatch):
    """缺作品 ID 直接返回错误，不读配置、不启动浏览器。"""
    _patch_runtime(monkeypatch, error=AssertionError("缺 ID 时不该读 f2 配置"))
    result = resolve_douyin_author_by_page(aweme_id)
    assert result["ok"] is False
    assert result["reason"] == "缺少作品 ID"
    assert result["source"] == "browser"


def test_resolve_reports_cookie_load_failure(monkeypatch):
    """f2 配置不可用：说明是读 Cookie 失败，而不是笼统的「打不开」。"""
    _patch_runtime(monkeypatch, error=RuntimeError("f2 配置里没有 Cookie"))
    result = resolve_douyin_author_by_page("123")
    assert result["ok"] is False
    assert "读取 f2 Cookie 失败" in result["reason"]
    assert "RuntimeError" in result["reason"]


def test_resolve_reports_playwright_unavailable(monkeypatch):
    """环境未安装 Playwright：明确区分「不可用」与「打不开页面」。"""
    _patch_runtime(monkeypatch)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    result = resolve_douyin_author_by_page("123")
    assert result["ok"] is False
    assert "Playwright 不可用" in result["reason"]


# ── resolve_douyin_author_by_page：完整浏览器路径（假 Playwright） ──


def test_resolve_extracts_author_from_detail_response(monkeypatch):
    """主路径：忽略非 detail 响应与坏 JSON，取到 detail 响应里的作者资料。"""
    page = _FakePage(
        [
            _FakeResponse("https://www.douyin.com/other", {"ignored": True}),
            _FakeResponse(
                "https://www.douyin.com/aweme/v1/web/aweme/detail/",
                json_error=ValueError("not json"),
            ),
            _detail_response("MS4w_author", "测试作者"),
        ]
    )
    harness = _install_fake_playwright(monkeypatch, page)
    _patch_runtime(monkeypatch)

    result = resolve_douyin_author_by_page("7412345678901234567", work_url="  ")

    assert result["ok"] is True
    assert result["sec_user_id"] == "MS4w_author"
    assert result["nickname"] == "测试作者"
    # 默认 URL、DOM 就绪等待与超时透传
    assert page.goto_calls == [
        (
            "https://www.douyin.com/video/7412345678901234567",
            {"wait_until": "domcontentloaded", "timeout": 30000},
        )
    ]
    assert page.waits == [2500]
    # 上下文：UA 来自 f2 配置、固定视口、Cookie 解析后注入
    browser = harness.browser
    assert browser.context is not None
    assert browser.context.context_kwargs == {
        "user_agent": "UnitTestUA/1.0",
        "viewport": {"width": 1280, "height": 900},
    }
    assert browser.context.cookies == [
        {"name": "sessionid", "value": "test-session", "domain": ".douyin.com", "path": "/"},
        {"name": "ttwid", "value": "1", "domain": ".douyin.com", "path": "/"},
    ]
    # 清理：移除监听并关闭浏览器
    assert page.removed and page.removed[0][0] == "response"
    assert browser.closed is True
    assert harness.chromium.launch_calls == [
        {"headless": True, "args": ["--no-sandbox", "--disable-dev-shm-usage"]}
    ]


def test_resolve_honors_explicit_work_url_timeout_and_headless(monkeypatch):
    """显式 work_url / timeout_ms / headless 都要透传给浏览器。"""
    page = _FakePage([_detail_response()])
    harness = _install_fake_playwright(monkeypatch, page)
    _patch_runtime(monkeypatch)

    result = resolve_douyin_author_by_page(
        "123",
        "https://www.douyin.com/note/123?from=share",
        timeout_ms=5000,
        headless=False,
    )

    assert result["ok"] is True
    assert page.goto_calls[0][0] == "https://www.douyin.com/note/123?from=share"
    assert page.goto_calls[0][1]["timeout"] == 5000
    assert harness.chromium.launch_calls[0]["headless"] is False


def test_resolve_retries_wait_then_reports_missing_detail(monkeypatch):
    """页面没发出 detail 请求：等两轮（2.5s + 2s）后返回可解释原因。"""
    page = _FakePage([])
    harness = _install_fake_playwright(monkeypatch, page)
    _patch_runtime(monkeypatch)

    result = resolve_douyin_author_by_page("123")

    assert result["ok"] is False
    assert "没有返回详情接口" in result["reason"]
    assert page.waits == [2500, 2000]
    assert harness.browser.closed is True


def test_resolve_prefers_detail_response_over_filter_response(monkeypatch):
    """同一页既有 filter 响应又有 detail 响应时，取带作者资料的 detail 响应。"""
    page = _FakePage(
        [
            _FakeResponse(
                "https://www.douyin.com/aweme/v1/web/aweme/detail/",
                {"filter_detail": {"filter_reason": "status_self_see"}},
            ),
            _detail_response("MS4w_win", "胜出作者"),
        ]
    )
    _install_fake_playwright(monkeypatch, page)
    _patch_runtime(monkeypatch)

    result = resolve_douyin_author_by_page("123")
    assert result["ok"] is True
    assert result["sec_user_id"] == "MS4w_win"


def test_resolve_falls_back_to_last_filter_response(monkeypatch):
    """没有 detail 响应时取最后一条响应解析 filter_reason（保留真实不可见原因）。"""
    page = _FakePage(
        [
            _FakeResponse("https://www.douyin.com/other", {"nothing": 1}),
            _FakeResponse(
                "https://www.douyin.com/aweme/v1/web/aweme/detail/",
                {"filter_detail": {"filter_reason": "status_deleted"}},
            ),
        ]
    )
    _install_fake_playwright(monkeypatch, page)
    _patch_runtime(monkeypatch)

    result = resolve_douyin_author_by_page("123")
    assert result["ok"] is False
    assert result["filter_reason"] == "status_deleted"
    assert "已被删除" in result["reason"]


def test_resolve_ignores_non_dict_detail_response(monkeypatch):
    """detail 接口响应 JSON 不是对象（如数组）：不能抛 AttributeError，按不可查看返回。"""
    page = _FakePage(
        [
            _FakeResponse(
                "https://www.douyin.com/aweme/v1/web/aweme/detail/",
                ["not", "a", "dict"],
            )
        ]
    )
    _install_fake_playwright(monkeypatch, page)
    _patch_runtime(monkeypatch)

    result = resolve_douyin_author_by_page("123")
    assert result["ok"] is False
    assert "暂时无法查看" in result["reason"]


def test_resolve_handles_cancelled_error_while_parsing_response(monkeypatch):
    """响应解析抛 ``asyncio.CancelledError``（BaseException）时也要吞掉并继续等下一轮。"""
    page = _FakePage(
        [
            _FakeResponse(
                "https://www.douyin.com/aweme/v1/web/aweme/detail/",
                json_error=asyncio.CancelledError("cancelled"),
            )
        ]
    )
    _install_fake_playwright(monkeypatch, page)
    _patch_runtime(monkeypatch)

    result = resolve_douyin_author_by_page("123")
    assert result["ok"] is False
    assert "没有返回详情接口" in result["reason"]
    assert page.waits == [2500, 2000]


def test_resolve_handles_goto_failure_and_cleans_up(monkeypatch):
    """打开页面失败：返回可读原因，且仍移除监听、关闭浏览器。"""
    page = _FakePage(goto_error=RuntimeError("net down"))
    harness = _install_fake_playwright(monkeypatch, page)
    _patch_runtime(monkeypatch)

    result = resolve_douyin_author_by_page("123")

    assert result["ok"] is False
    assert "打开作品页失败" in result["reason"]
    assert "net down" in result["reason"]
    assert page.removed and page.removed[0][0] == "response"
    assert harness.browser.closed is True


def test_resolve_tolerates_listener_removal_and_close_errors(monkeypatch):
    """清理阶段自身报错不能覆盖已经拿到的解析结果。"""
    page = _FakePage(
        [_detail_response("MS4w_ok", "正常作者")],
        listener_error=RuntimeError("listener remove failed"),
    )
    harness = _install_fake_playwright(
        monkeypatch, page, browser_close_error=RuntimeError("close failed")
    )
    _patch_runtime(monkeypatch)

    result = resolve_douyin_author_by_page("123")

    assert result["ok"] is True
    assert result["sec_user_id"] == "MS4w_ok"
    assert harness.browser.closed is True


def test_resolve_handles_browser_launch_failure(monkeypatch):
    """浏览器启动失败：没有 page/browser 可清理，返回打开失败原因且不抛异常。"""
    page = _FakePage()
    _install_fake_playwright(monkeypatch, page, launch_error=RuntimeError("chromium missing"))
    _patch_runtime(monkeypatch)

    result = resolve_douyin_author_by_page("123")

    assert result["ok"] is False
    assert "打开作品页失败" in result["reason"]
    assert "chromium missing" in result["reason"]
    assert page.removed == []


def test_resolve_handles_context_enter_failure(monkeypatch):
    """``with sync_playwright()`` 进入失败同样归为「打开作品页失败」。"""
    page = _FakePage()
    _install_fake_playwright(monkeypatch, page, enter_error=RuntimeError("driver crashed"))
    _patch_runtime(monkeypatch)

    result = resolve_douyin_author_by_page("123")

    assert result["ok"] is False
    assert "打开作品页失败" in result["reason"]
    assert "driver crashed" in result["reason"]


def test_resolve_returns_filter_reason_when_detail_absent(monkeypatch):
    """页面只返回 filter_detail：结果带 filter_reason，且不伪造作者字段。"""
    page = _FakePage(
        [
            _FakeResponse(
                "https://www.douyin.com/aweme/v1/web/aweme/detail/",
                {"aweme_detail": None, "filter_detail": {"filter_reason": "status_self_see"}},
            )
        ]
    )
    _install_fake_playwright(monkeypatch, page)
    _patch_runtime(monkeypatch)

    result = resolve_douyin_author_by_page("123")
    assert result["ok"] is False
    assert result["filter_reason"] == "status_self_see"
    assert result["sec_user_id"] == ""
    assert result["nickname"] == ""
    assert "仅作者自己可见" in result["reason"]


def test_browser_module_exports_only_public_entrypoints():
    """公开导出面保持最小：只导出解析函数与解析入口（避免误 import 私有助手）。"""
    assert browser_mod.__all__ == ["parse_detail_payload", "resolve_douyin_author_by_page"]
