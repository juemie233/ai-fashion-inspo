"""抖音「我的关注」列表读取（``f2.following``）单测。

覆盖：参数校验、f2 运行配置/主页解析失败、分页与去重、进度回调、异常状态码、
total 非法值回退、翻页 offset 兜底、页间 sleep 与页数上限。
"""

from __future__ import annotations

import sys
import types

import pytest

from app.services.f2 import collects as f2_collects
from app.services.f2 import fetch as f2_fetch
from app.services.f2 import following as mod
from app.services.f2.following import DouyinFollowingError, fetch_douyin_following


class _FakeCrawler:
    responses: list = []
    requests: list = []
    init_kwargs: list = []

    def __init__(self, kwargs):
        type(self).init_kwargs.append(kwargs)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def fetch_user_following(self, model):
        type(self).requests.append(model)
        resp = type(self).responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


class _FakeFilter:
    """把响应 dict 转成 f2 UserFollowingFilter 的属性集合。"""

    _DEFAULTS = {
        "status_code": None,
        "status_msg": "",
        "sec_uid": [],
        "nickname_raw": [],
        "nickname": [],
        "total": None,
        "has_more": False,
        "offset": 0,
    }

    def __init__(self, response):
        self._response = response if isinstance(response, dict) else {}

    def __getattr__(self, name):
        return self._response.get(name, self._DEFAULTS.get(name))


class _FakeModel:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class _FakeSecFetcher:
    result: str | None = "MS4wLjABAAAAowner"
    error: Exception | None = None
    calls: list[str] = []

    @classmethod
    async def get_sec_user_id(cls, url):
        cls.calls.append(url)
        if cls.error is not None:
            raise cls.error
        return cls.result


def _fake_module(name: str, **attrs) -> types.ModuleType:
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


@pytest.fixture(autouse=True)
def _fake_f2_env(monkeypatch):
    """注入假 f2 模块 + 默认可用的 load_f2_runtime / like_user_url。"""
    _FakeCrawler.responses = []
    _FakeCrawler.requests = []
    _FakeCrawler.init_kwargs = []
    _FakeSecFetcher.result = "MS4wLjABAAAAowner"
    _FakeSecFetcher.error = None
    _FakeSecFetcher.calls = []

    modules = {
        "f2": _fake_module("f2", __path__=[]),
        "f2.apps": _fake_module("f2.apps", __path__=[]),
        "f2.apps.douyin": _fake_module("f2.apps.douyin", __path__=[]),
        "f2.apps.douyin.crawler": _fake_module("f2.apps.douyin.crawler", DouyinCrawler=_FakeCrawler),
        "f2.apps.douyin.filter": _fake_module("f2.apps.douyin.filter", UserFollowingFilter=_FakeFilter),
        "f2.apps.douyin.model": _fake_module("f2.apps.douyin.model", UserFollowing=_FakeModel),
        "f2.apps.douyin.utils": _fake_module("f2.apps.douyin.utils", SecUserIdFetcher=_FakeSecFetcher),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)

    monkeypatch.setattr(
        f2_collects,
        "load_f2_runtime",
        lambda f2_dir=None: ({"headers": {"Cookie": "c"}, "f2_dir": f2_dir}, "file"),
    )
    monkeypatch.setattr(f2_fetch, "like_user_url", lambda user: f"https://dy.test/{user}")
    return _FakeCrawler


async def test_blank_user_raises_without_touching_runtime():
    with pytest.raises(DouyinFollowingError, match="未配置"):
        await fetch_douyin_following("   ")
    assert _FakeCrawler.requests == []


async def test_profile_parse_failure_is_wrapped(monkeypatch):
    def _boom(_f2_dir=None):
        raise RuntimeError("Cookie 文件不存在")

    monkeypatch.setattr(f2_collects, "load_f2_runtime", _boom)
    with pytest.raises(DouyinFollowingError, match="读取 f2 运行配置失败：Cookie 文件不存在"):
        await fetch_douyin_following("u")


async def test_profile_parse_exception_is_wrapped():
    _FakeSecFetcher.error = ValueError("bad url")
    with pytest.raises(DouyinFollowingError, match="解析「我的主页链接」失败：bad url"):
        await fetch_douyin_following("u")


async def test_empty_sec_user_id_is_rejected():
    _FakeSecFetcher.result = ""
    with pytest.raises(DouyinFollowingError, match="无法从「我的主页链接」解析"):
        await fetch_douyin_following("u")


async def test_crawler_exception_is_wrapped():
    _FakeCrawler.responses = [RuntimeError("network down")]
    with pytest.raises(DouyinFollowingError, match="读取抖音关注列表失败：network down"):
        await fetch_douyin_following("u", page_sleep=0)


async def test_status_error_uses_status_msg_when_present():
    _FakeCrawler.responses = [{"status_code": 5, "status_msg": "风控验证"}]
    with pytest.raises(DouyinFollowingError, match="抖音关注列表接口返回错误：风控验证"):
        await fetch_douyin_following("u", page_sleep=0)


async def test_status_error_falls_back_to_status_code():
    _FakeCrawler.responses = [{"status_code": 5, "status_msg": ""}]
    with pytest.raises(DouyinFollowingError, match="抖音关注列表接口返回错误：status=5"):
        await fetch_douyin_following("u", page_sleep=0)


@pytest.mark.parametrize("status", [None, 0, 1, "0", "1"])
async def test_acceptable_status_codes_pass(status):
    _FakeCrawler.responses = [
        {
            "status_code": status,
            "sec_uid": ["sec-1"],
            "nickname_raw": ["博主一"],
            "total": 1,
            "has_more": False,
        }
    ]
    result = await fetch_douyin_following("u", page_sleep=0)
    assert result["items"] == [{"sec_user_id": "sec-1", "nickname": "博主一"}]


async def test_single_page_extracts_items_dedups_and_skips_blank():
    progress: list[tuple[int, int]] = []
    _FakeCrawler.responses = [
        {
            "sec_uid": ["sec-1", " sec-1 ", "", "  ", "sec-2", "sec-3"],
            "nickname_raw": ["博主一", "重复", "空", "空", "博主二"],
            "total": 3,
            "has_more": False,
        }
    ]
    result = await fetch_douyin_following(
        "  https://www.douyin.com/user/me  ",
        f2_dir="D:/f2",
        page_sleep=0,
        on_progress=lambda done, total: progress.append((done, total)),
    )

    assert result == {
        "items": [
            {"sec_user_id": "sec-1", "nickname": "博主一"},
            {"sec_user_id": "sec-2", "nickname": "博主二"},
            {"sec_user_id": "sec-3", "nickname": ""},
        ],
        "total": 3,
        "pages": 0,
        "cookie_source": "file",
        "owner_sec_user_id": "MS4wLjABAAAAowner",
    }
    assert progress == [(3, 3)]
    assert _FakeCrawler.init_kwargs[0]["f2_dir"] == "D:/f2"
    assert _FakeSecFetcher.calls == ["https://dy.test/https://www.douyin.com/user/me"]
    request = _FakeCrawler.requests[0]
    assert request.sec_user_id == "MS4wLjABAAAAowner"
    assert request.offset == 0
    assert request.count == mod.FOLLOWING_PAGE_SIZE
    assert request.source_type == 4


async def test_nickname_raw_empty_falls_back_to_nickname():
    _FakeCrawler.responses = [
        {
            "sec_uid": ["sec-1"],
            "nickname_raw": [],
            "nickname": ["备用昵称"],
            "total": 1,
            "has_more": False,
        }
    ]
    result = await fetch_douyin_following("u", page_sleep=0)
    assert result["items"] == [{"sec_user_id": "sec-1", "nickname": "备用昵称"}]


async def test_multiple_pages_use_server_offset_and_progress():
    progress: list[tuple[int, int]] = []
    _FakeCrawler.responses = [
        {
            "sec_uid": ["sec-1"],
            "nickname_raw": ["A"],
            "total": 3,
            "has_more": True,
            "offset": 20,
        },
        {
            "sec_uid": ["sec-1", "sec-2", "sec-3"],
            "nickname_raw": ["A", "B", "C"],
            "total": 3,
            "has_more": False,
        },
    ]
    result = await fetch_douyin_following(
        "u",
        page_sleep=0,
        on_progress=lambda done, total: progress.append((done, total)),
    )
    assert [item["sec_user_id"] for item in result["items"]] == ["sec-1", "sec-2", "sec-3"]
    assert result["pages"] == 1
    assert [r.offset for r in _FakeCrawler.requests] == [0, 20]
    assert progress == [(1, 3), (3, 3)]


async def test_next_offset_fallback_when_server_offset_not_advancing():
    _FakeCrawler.responses = [
        {
            "sec_uid": ["a", "b"],
            "nickname_raw": ["A", "B"],
            "has_more": True,
            "offset": 0,
        },
        {"sec_uid": ["c"], "nickname_raw": ["C"], "has_more": False},
    ]
    result = await fetch_douyin_following("u", page_sleep=0)
    assert [r.offset for r in _FakeCrawler.requests] == [0, 2]
    assert [i["sec_user_id"] for i in result["items"]] == ["a", "b", "c"]


async def test_next_offset_fallback_when_page_empty():
    _FakeCrawler.responses = [
        {"sec_uid": [], "has_more": True, "offset": 0},
        {"sec_uid": ["x"], "has_more": False},
    ]
    await fetch_douyin_following("u", page_sleep=0)
    assert [r.offset for r in _FakeCrawler.requests] == [0, 1]


@pytest.mark.parametrize("total_raw", ["not-a-number", 12.5, None, "0", 0])
async def test_invalid_or_zero_total_falls_back_to_item_count(total_raw):
    _FakeCrawler.responses = [
        {
            "sec_uid": ["sec-1", "sec-2"],
            "nickname_raw": ["A", "B"],
            "total": total_raw,
            "has_more": False,
        }
    ]
    result = await fetch_douyin_following("u", page_sleep=0)
    expected_total = 2 if total_raw in ("not-a-number", None, "0", 0) else 12
    assert result["total"] == expected_total


async def test_page_sleep_is_awaited_between_pages(monkeypatch):
    slept: list[float] = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(mod.asyncio, "sleep", fake_sleep)
    _FakeCrawler.responses = [
        {"sec_uid": ["a"], "has_more": True, "offset": 1},
        {"sec_uid": ["b"], "has_more": False},
    ]
    await fetch_douyin_following("u", page_sleep=0.5)
    assert slept == [0.5]


async def test_max_pages_limits_requests_and_max_pages_zero_still_one_page():
    _FakeCrawler.responses = [
        {"sec_uid": ["a"], "has_more": True, "offset": 1},
        {"sec_uid": ["b"], "has_more": True, "offset": 2},
    ]
    result = await fetch_douyin_following("u", page_sleep=0, max_pages=1)
    assert len(_FakeCrawler.requests) == 1
    assert result["pages"] == 1

    _FakeCrawler.requests = []
    _FakeCrawler.responses = [{"sec_uid": ["c"], "has_more": False}]
    await fetch_douyin_following("u", page_sleep=0, max_pages=0)
    assert len(_FakeCrawler.requests) == 1


async def test_progress_total_zero_uses_current_item_count():
    progress: list[tuple[int, int]] = []
    _FakeCrawler.responses = [
        {
            "sec_uid": ["a", "b"],
            "nickname_raw": ["A", "B"],
            "total": None,
            "has_more": False,
        }
    ]
    await fetch_douyin_following(
        "u", page_sleep=0, on_progress=lambda done, total: progress.append((done, total))
    )
    assert progress == [(2, 2)]


async def test_f2_runtime_called_with_f2_dir(monkeypatch):
    seen: list[object] = []

    def _runtime(f2_dir=None):
        seen.append(f2_dir)
        return ({"custom": True}, "browser")

    monkeypatch.setattr(f2_collects, "load_f2_runtime", _runtime)
    _FakeCrawler.responses = [{"sec_uid": ["a"], "has_more": False}]
    result = await fetch_douyin_following("u", f2_dir="E:/cloned-f2", page_sleep=0)
    assert seen == ["E:/cloned-f2"]
    assert result["cookie_source"] == "browser"
    assert _FakeCrawler.init_kwargs[0] == {"custom": True}


def test_following_constants_match_contract():
    assert mod.FOLLOWING_PAGE_SIZE == 20
    assert mod.MAX_PAGES == 500
    assert mod.DEFAULT_PAGE_SLEEP_SECONDS == 1.0
