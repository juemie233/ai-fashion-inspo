"""收藏夹枚举与按夹下载（``app/services/f2/collects.py``）分支补测。

通过向 ``sys.modules`` 注入假的 f2 模块（crawler / filter / handler / utils /
conf_manager），在不安装 f2、不联网、不启动浏览器的前提下覆盖：

- 收藏夹接口错误码（未登录/风控）与空页终止；
- 收藏夹清单诊断的状态机（config_error / cookie_missing / cookie_expired /
  api_error / no_folders / ok）；
- 按夹下载的跳过、预链接、归属清单合并、取消与停止标记；
- f2 运行时装配（Cookie 缺失/默认值回退）。

与 ``test_unit_f2_collects.py``（依赖真实 f2 本体、会被 CI skip）互补：这里不
``importorskip``，Linux CI 同样执行。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import types
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.services.f2 import collects as f2_collects


# ── 假 f2 模块与响应构造 ────────────────────────────────────────


def _folder_page(
    items: list[tuple[Any, Any, Any]],
    *,
    has_more: bool = False,
    cursor: int = 0,
    status_code: int = 0,
    status_msg: str = "",
) -> dict[str, Any]:
    """构造 ``collects/list/`` 原始响应（字段名与抖音接口一致）。"""
    return {
        "status_code": status_code,
        "status_msg": status_msg,
        "cursor": cursor,
        "has_more": has_more,
        "total_number": len(items),
        "collects_list": [
            {"collects_id": str(fid), "collects_name": name, "total_number": total}
            for fid, name, total in items
        ],
    }


class _WorkPage:
    """假的作品页对象：只提供 ``_to_list``。"""

    def __init__(self, aweme_ids: list[str]) -> None:
        self._ids = list(aweme_ids)

    def _to_list(self) -> list[dict[str, str]]:
        return [{"aweme_id": str(a)} for a in self._ids]


class _FakeDownloader:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.saved_last: list[tuple[str, str]] = []

    async def create_download_tasks(self, kwargs: dict, aweme_list: list, user_path: Path) -> None:
        self.calls.append({"kwargs": kwargs, "aweme_list": list(aweme_list), "user_path": user_path})

    async def save_last_aweme_id(self, sec_user_id: str, aweme_id: str) -> None:
        self.saved_last.append((sec_user_id, aweme_id))


class _FakeHandler:
    """假的 ``DouyinHandler``：按收藏夹吐预置页，并记录下载器收到的作品。"""

    def __init__(self, kwargs: dict, folder_pages: dict[str, list[list[str]]], nickname: str) -> None:
        self.kwargs = kwargs
        self.folder_pages = folder_pages
        self.nickname = nickname
        self.downloader = _FakeDownloader()
        self.profile_sec_ids: list[str] = []

    async def fetch_user_profile(self, sec_user_id: str) -> Any:
        self.profile_sec_ids.append(sec_user_id)
        return types.SimpleNamespace(nickname=self.nickname)

    def fetch_user_collects_videos(
        self, collects_id: str, cursor: int = 0, counts: int = 20, max_counts: int | None = None
    ) -> Any:
        return self._gen(collects_id, max_counts)

    async def _gen(self, collects_id: str, max_counts: int | None) -> Any:
        remaining = max_counts if max_counts and max_counts > 0 else None
        for ids in self.folder_pages.get(str(collects_id), []):
            batch = list(ids)
            if remaining is not None:
                if remaining <= 0:
                    break
                batch = batch[:remaining]
                remaining -= len(batch)
            yield _WorkPage(batch)


def _install_fake_f2_stack(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    config: dict[str, Any] | None = None,
    responses: list[dict[str, Any]] | None = None,
    folder_pages: dict[str, list[list[str]]] | None = None,
    nickname: str = "还行吧",
    user_folder: Any = None,
) -> dict[str, Any]:
    """把 f2 的 crawler/filter/model/handler/utils/conf_manager 全部换成假的。

    返回状态字典：``responses``（可断言消耗了几页）、``crawler_calls``（每次翻页参数）、
    ``handlers``（下载阶段构造的假 handler）、``pkg_file`` / ``conf_path``。
    """
    pkg_file = tmp_path / "f2proj" / "f2" / "__init__.py"
    conf_path = pkg_file.parent / "conf" / "app.yaml"
    # 未显式指定配置时给一份最小可用配置（cookie 非空），让 load_f2_runtime 走通
    effective_config = config if config is not None else {"douyin": {"cookie": "sessionid=test"}}
    conf_path.parent.mkdir(parents=True, exist_ok=True)
    conf_path.write_text(
        yaml.safe_dump(effective_config, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    state: dict[str, Any] = {
        "pkg_file": pkg_file,
        "conf_path": conf_path,
        "responses": list(responses or []),
        "crawler_calls": [],
        "handlers": [],
    }

    class _Crawler:
        def __init__(self, kwargs: dict) -> None:
            self.kwargs = kwargs

        async def __aenter__(self) -> _Crawler:
            return self

        async def __aexit__(self, *_exc: Any) -> bool:
            return False

        async def fetch_user_collects(self, params: Any) -> Any:
            state["crawler_calls"].append((self.kwargs, params))
            if not state["responses"]:
                raise AssertionError("预置的收藏夹响应已耗尽")
            return state["responses"].pop(0)

    class _CollectsFilter:
        def __init__(self, response: Any) -> None:
            response = response if isinstance(response, dict) else {}
            if "collects_id" in response:
                self.collects_id = list(response.get("collects_id") or [])
                self.collects_name = list(response.get("collects_name") or [])
                self.total_number = list(response.get("total_number") or [])
            else:
                items = response.get("collects_list") or []
                self.collects_id = [x.get("collects_id") for x in items]
                self.collects_name = [x.get("collects_name") for x in items]
                self.total_number = [x.get("total_number") for x in items]
            self.has_more = bool(response.get("has_more"))
            self.max_cursor = response.get("cursor", 0)

    class _CollectsModel:
        def __init__(self, cursor: int = 0, count: int = 20) -> None:
            self.cursor = cursor
            self.count = count

    class _SecUserIdFetcher:
        @staticmethod
        async def get_sec_user_id(_url: str) -> str:
            return "MS4w_fake_sec"

    class _ClientConfManager:
        @staticmethod
        def user_agent() -> str:
            return "FakeUA/2.0"

        @staticmethod
        def referer() -> str:
            return "https://www.douyin.com/"

    class _ConfigManager:
        def __init__(self, path: str) -> None:
            self.path = path

        def get_config(self, name: str) -> dict[str, Any]:
            data = yaml.safe_load(Path(self.path).read_text(encoding="utf-8")) or {}
            return data.get(name) or {}

    def _create_user_folder(_kwargs: dict, name: str) -> Path:
        if user_folder is not None:
            path = user_folder(_kwargs, name)
        else:
            path = tmp_path / "users" / str(name)
        # 与真实 f2 的 create_user_folder 同形：落盘前先把目录建好（预链接/归属清单依赖它）
        Path(path).mkdir(parents=True, exist_ok=True)
        return Path(path)

    def _build_handler(kwargs: dict) -> _FakeHandler:
        handler = _FakeHandler(kwargs, folder_pages or {}, nickname)
        state["handlers"].append(handler)
        return handler

    f2_pkg = types.ModuleType("f2")
    f2_pkg.__file__ = str(pkg_file)
    modules: dict[str, types.ModuleType] = {
        "f2": f2_pkg,
        "f2.apps": types.ModuleType("f2.apps"),
        "f2.apps.douyin": types.ModuleType("f2.apps.douyin"),
        "f2.apps.douyin.crawler": types.ModuleType("f2.apps.douyin.crawler"),
        "f2.apps.douyin.filter": types.ModuleType("f2.apps.douyin.filter"),
        "f2.apps.douyin.model": types.ModuleType("f2.apps.douyin.model"),
        "f2.apps.douyin.handler": types.ModuleType("f2.apps.douyin.handler"),
        "f2.apps.douyin.utils": types.ModuleType("f2.apps.douyin.utils"),
        "f2.utils": types.ModuleType("f2.utils"),
        "f2.utils.conf_manager": types.ModuleType("f2.utils.conf_manager"),
    }
    modules["f2.apps.douyin.crawler"].DouyinCrawler = _Crawler  # type: ignore[attr-defined]
    modules["f2.apps.douyin.filter"].UserCollectsFilter = _CollectsFilter  # type: ignore[attr-defined]
    modules["f2.apps.douyin.model"].UserCollects = _CollectsModel  # type: ignore[attr-defined]
    modules["f2.apps.douyin.handler"].DouyinHandler = _build_handler  # type: ignore[attr-defined]
    modules["f2.apps.douyin.utils"].SecUserIdFetcher = _SecUserIdFetcher  # type: ignore[attr-defined]
    modules["f2.apps.douyin.utils"].create_user_folder = _create_user_folder  # type: ignore[attr-defined]
    modules["f2.apps.douyin.utils"].ClientConfManager = _ClientConfManager  # type: ignore[attr-defined]
    modules["f2.utils.conf_manager"].ConfigManager = _ConfigManager  # type: ignore[attr-defined]
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)

    monkeypatch.setattr(f2_collects, "ensure_clone_f2_on_path", lambda _root: str(pkg_file))
    monkeypatch.setattr(f2_collects, "DEFAULT_F2_DOWNLOAD_ROOT", tmp_path / "Download")
    return state


def _patch_runtime(
    monkeypatch: pytest.MonkeyPatch,
    *,
    cookie: str = "sessionid=test",
    source: str = "conf/app.yaml",
    error: BaseException | None = None,
) -> None:
    """打桩 ``load_f2_runtime``（供不关心装配细节的用例使用）。"""
    if error is not None:

        def _boom(_dir: Any = None) -> tuple[dict, str]:
            raise error

        monkeypatch.setattr(f2_collects, "load_f2_runtime", _boom)
        return
    monkeypatch.setattr(
        f2_collects,
        "load_f2_runtime",
        lambda _dir=None: ({"cookie": cookie}, source),
    )


# ── load_f2_runtime：装配与 Cookie 缺失 ──────────────────────────


def test_load_f2_runtime_raises_readable_error_without_cookie(monkeypatch, tmp_path):
    """配置里没有 Cookie：给出「先登录/更新 Cookie」的可操作错误。"""
    _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        config={"douyin": {"cookie": "", "timeout": 10}},
    )

    with pytest.raises(RuntimeError, match="f2 配置里没有 Cookie") as ei:
        f2_collects.load_f2_runtime(tmp_path / "f2proj")

    assert "收藏列表只有本人可见" in str(ei.value)


def test_load_f2_runtime_assembles_kwargs_from_config(monkeypatch, tmp_path):
    """读取 YAML 里的 cookie/超时/并发参数，并固定产物落点与分页粒度。"""
    state = _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        config={
            "douyin": {
                "cookie": "sessionid=abc; ttwid=1",
                "timeout": 7,
                "max_tasks": 3,
                "max_connections": 4,
                "max_retries": 2,
            }
        },
    )

    kwargs, cookie_source = f2_collects.load_f2_runtime(tmp_path / "f2proj")

    assert kwargs == {
        "cookie": "sessionid=abc; ttwid=1",
        "headers": {"User-Agent": "FakeUA/2.0", "Referer": "https://www.douyin.com/"},
        "proxies": {"http://": None, "https://": None},
        "timeout": 7,
        "max_tasks": 3,
        "max_connections": 4,
        "max_retries": 2,
        "app_name": "douyin",
        "path": str(tmp_path / "Download"),
        "page_counts": f2_collects.COLLECTS_WORKS_PAGE_COUNTS,
    }
    assert cookie_source == str(state["conf_path"])


def test_load_f2_runtime_uses_defaults_for_missing_config_keys(monkeypatch, tmp_path):
    """配置缺 timeout/并发项时回落到默认值（10 / 5 / 5 / 5），不能变成 0 或 None。"""
    _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        config={"douyin": {"cookie": "sessionid=only"}},
    )

    kwargs, _source = f2_collects.load_f2_runtime(tmp_path / "f2proj")

    assert (kwargs["timeout"], kwargs["max_tasks"], kwargs["max_connections"], kwargs["max_retries"]) == (
        10,
        5,
        5,
        5,
    )


def test_load_f2_runtime_falls_back_to_module_file_when_clone_missing(monkeypatch, tmp_path):
    """克隆目录没检出 f2 时，配置路径回退到已安装 f2 包的 ``__file__``。"""
    state = _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        config={"douyin": {"cookie": "sessionid=fallback"}},
    )
    monkeypatch.setattr(f2_collects, "ensure_clone_f2_on_path", lambda _root: "")

    _kwargs, cookie_source = f2_collects.load_f2_runtime(tmp_path / "f2proj")

    assert cookie_source == str(state["pkg_file"].parent / "conf" / "app.yaml")


# ── 收藏夹清单：状态码 / 分页 / 空页 ────────────────────────────


def test_list_collect_folders_parses_folders_and_totals(monkeypatch, tmp_path):
    _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        responses=[_folder_page([("111", "秘书OL", 96), ("222", "股票", 1)])],
    )

    data = f2_collects.list_collect_folders(tmp_path / "f2proj")

    assert data["folders"] == [
        {"id": "111", "name": "秘书OL", "total": 96},
        {"id": "222", "name": "股票", "total": 1},
    ]
    assert data["total_folders"] == 2
    assert data["total_works"] == 97


def test_list_collect_folders_fills_missing_name_and_total(monkeypatch, tmp_path):
    """过滤器返回的 name/total 列表短于 id 列表时：缺的补空串/0，不能 IndexError。"""
    _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        responses=[
            {
                "status_code": 0,
                "has_more": False,
                "collects_id": ["1", "2"],
                "collects_name": ["只有第一个有名字"],
                "total_number": [5],
            }
        ],
    )

    data = f2_collects.list_collect_folders(tmp_path / "f2proj")

    assert data["folders"] == [
        {"id": "1", "name": "只有第一个有名字", "total": 5},
        {"id": "2", "name": "", "total": 0},
    ]
    assert data["total_works"] == 5


def test_list_collect_folders_reports_status_code_with_message(monkeypatch, tmp_path):
    """Cookie 失效时接口仍 HTTP 200，但 status_code!=0：必须抛错而不是报「没有收藏夹」。"""
    _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        responses=[
            _folder_page([], status_code=8, status_msg="用户未登录"),
        ],
    )

    with pytest.raises(RuntimeError, match=r"status_code=8，用户未登录"):
        f2_collects.list_collect_folders(tmp_path / "f2proj")


def test_list_collect_folders_reports_status_code_without_message(monkeypatch, tmp_path):
    """status_msg 为空时错误文案不出现多余的「，」；仍带出状态码。"""
    _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        responses=[_folder_page([], status_code=2154)],
    )

    with pytest.raises(RuntimeError, match=r"status_code=2154）"):
        f2_collects.list_collect_folders(tmp_path / "f2proj")


def test_list_collect_folders_stops_on_empty_page_even_if_has_more(monkeypatch, tmp_path):
    """ids 为空立即终止：不再按 has_more 翻下一页（避免空转打接口）。"""
    state = _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        responses=[
            _folder_page([], has_more=True, cursor=10),
            _folder_page([("111", "不该读到", 1)]),
        ],
    )

    data = f2_collects.list_collect_folders(tmp_path / "f2proj")

    assert data["folders"] == []
    assert len(state["responses"]) == 1  # 第二页没被消费
    assert len(state["crawler_calls"]) == 1


def test_list_collect_folders_paginates_with_cursor_until_page_limit(monkeypatch, tmp_path):
    """has_more=True 时用 max_cursor 翻页；到 page_limit 就收手（不无限翻）。"""
    state = _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        responses=[
            _folder_page([("111", "A", 1)], has_more=True, cursor=99),
            _folder_page([("222", "B", 2)], has_more=True, cursor=199),
            _folder_page([("333", "C", 3)], has_more=False),
        ],
    )
    monkeypatch.setattr(f2_collects, "COLLECTS_PAGE_SLEEP", 0)

    data = f2_collects.list_collect_folders(tmp_path / "f2proj", page_limit=2)

    assert [f["id"] for f in data["folders"]] == ["111", "222"]
    assert len(state["crawler_calls"]) == 2
    assert len(state["responses"]) == 1
    # 第一页 cursor=0，第二页应接着用第一页返回的 max_cursor=99
    assert state["crawler_calls"][0][1].cursor == 0
    assert state["crawler_calls"][1][1].cursor == 99


def test_list_collect_folders_stops_when_has_more_false(monkeypatch, tmp_path):
    """has_more=False 即最后一页：即使预置了更多响应也不能继续打接口。"""
    state = _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        responses=[
            _folder_page([("111", "A", 1)], has_more=False),
            _folder_page([("222", "B", 2)]),
        ],
    )

    data = f2_collects.list_collect_folders(tmp_path / "f2proj")

    assert [f["id"] for f in data["folders"]] == ["111"]
    assert len(state["responses"]) == 1


def test_list_collect_folders_handles_non_dict_response(monkeypatch, tmp_path):
    """接口返回非 dict（异常/风控页）按空响应处理并终止，不抛 AttributeError。"""
    _install_fake_f2_stack(monkeypatch, tmp_path, responses=[[]])

    data = f2_collects.list_collect_folders(tmp_path / "f2proj")

    assert data["folders"] == []


# ── diagnose_collect_folders：状态机 ─────────────────────────────


def test_diagnose_config_error(monkeypatch):
    """f2 配置/依赖不可用：state=config_error，给安装与登录指引。"""
    _patch_runtime(monkeypatch, error=RuntimeError("f2 未安装"))

    result = f2_collects.diagnose_collect_folders()

    assert result["state"] == "config_error"
    assert result["ok"] is False
    assert any("f2 配置不可用" in issue for issue in result["issues"])
    assert any("先确认 f2 已安装" in step for step in result["next_steps"])


def test_diagnose_cookie_missing(monkeypatch):
    """配置可读但 Cookie 为空：state=cookie_missing（不是「没有收藏夹」）。"""
    _patch_runtime(monkeypatch, cookie="")

    result = f2_collects.diagnose_collect_folders()

    assert result["state"] == "cookie_missing"
    assert result["ok"] is False
    assert any("没有抖音 Cookie" in issue for issue in result["issues"])
    assert any("手动跑一次 f2" in step for step in result["next_steps"])


def test_diagnose_short_cookie_without_sessionid_adds_warning(monkeypatch):
    """Cookie 过短且缺 sessionid：先记一条「可能不完整」提示，再按接口结果分类。"""
    _patch_runtime(monkeypatch, cookie="ttwid=short", source="conf/app.yaml")

    async def _expired(_kwargs: dict, _limit: int) -> list:
        raise RuntimeError("抖音收藏夹接口返回错误（status_code=8，用户未登录）")

    monkeypatch.setattr(f2_collects, "_list_folders_async", _expired)

    result = f2_collects.diagnose_collect_folders()

    assert result["state"] == "cookie_expired"
    assert result["has_sessionid"] is False
    assert result["cookie_len"] == len("ttwid=short")
    assert any("字段偏少或缺少 sessionid" in issue for issue in result["issues"])
    assert any("用户未登录" in issue for issue in result["issues"])
    assert any("重新登录" in step for step in result["next_steps"])


def test_diagnose_api_error_for_non_auth_runtime_error(monkeypatch):
    """接口抛 RuntimeError 但原因不是「用户未登录」：归类 api_error 并提示重试。"""
    _patch_runtime(monkeypatch, cookie="sessionid=" + "x" * 1200)

    async def _blocked(_kwargs: dict, _limit: int) -> list:
        raise RuntimeError("抖音收藏夹接口返回错误（status_code=2154，风控拦截）")

    monkeypatch.setattr(f2_collects, "_list_folders_async", _blocked)

    result = f2_collects.diagnose_collect_folders()

    assert result["state"] == "api_error"
    assert result["ok"] is False
    assert any("status_code=2154" in issue for issue in result["issues"])
    assert result["next_steps"] == ["稍后重试；若持续失败，检查抖音风控/网络和 f2 版本"]


def test_diagnose_api_error_for_generic_exception(monkeypatch):
    """网络/解析等未预期异常：state=api_error，issues 带「读取收藏夹接口失败」。"""
    _patch_runtime(monkeypatch, cookie="sessionid=" + "x" * 1200)

    async def _boom(_kwargs: dict, _limit: int) -> list:
        raise ValueError("unexpected payload")

    monkeypatch.setattr(f2_collects, "_list_folders_async", _boom)

    result = f2_collects.diagnose_collect_folders()

    assert result["state"] == "api_error"
    assert any("读取收藏夹接口失败：unexpected payload" in issue for issue in result["issues"])
    assert any("稍后重试" in step for step in result["next_steps"])


def test_diagnose_no_folders(monkeypatch):
    """接口正常但账号下确实没有收藏夹：state=no_folders，与 Cookie 失效区分开。"""
    _patch_runtime(monkeypatch, cookie="sessionid=" + "x" * 1200)

    async def _empty(_kwargs: dict, _limit: int) -> list:
        return []

    monkeypatch.setattr(f2_collects, "_list_folders_async", _empty)

    result = f2_collects.diagnose_collect_folders()

    assert result["state"] == "no_folders"
    assert result["ok"] is False
    assert result["folders_count"] == 0
    assert any("确实没有收藏夹" in issue for issue in result["issues"])
    assert any("确认收藏夹" in step for step in result["next_steps"])


def test_diagnose_ok_with_folders(monkeypatch):
    """链路正常：state=ok、ok=True，并回填 Cookie 字段数/长度与夹数量。"""
    # Cookie 需 ≥1000 字符且含 sessionid，否则诊断会额外记一条「可能不完整」提示
    cookie = "sessionid=" + "x" * 1200 + "; ttwid=1; uid=2"
    _patch_runtime(monkeypatch, cookie=cookie, source="conf/app.yaml")

    async def _folders(_kwargs: dict, _limit: int) -> list:
        return [{"id": "1", "name": "A", "total": 2}]

    monkeypatch.setattr(f2_collects, "_list_folders_async", _folders)

    result = f2_collects.diagnose_collect_folders()

    assert result["state"] == "ok"
    assert result["ok"] is True
    assert result["folders_count"] == 1
    assert result["cookie_len"] == len(cookie)
    assert result["cookie_fields"] == 3
    assert result["has_sessionid"] is True
    assert result["issues"] == []
    assert result["next_steps"] == []


# ── _iter_folder_works：分页与停止标记 ──────────────────────────


def test_iter_folder_works_stops_before_first_page():
    """进入循环前已停止：一页都不取、不回调。"""
    handler = _FakeHandler({}, {"111": [["a1", "a2"]]}, "昵称")
    pages: list[list] = []

    processed = asyncio.run(
        f2_collects._iter_folder_works(handler, "111", 0, lambda: True, pages.append)
    )

    assert processed == 0
    assert pages == []


def test_iter_folder_works_skips_empty_pages_and_continues():
    """空页继续下一页；非空页交给 on_page 并计数。"""
    handler = _FakeHandler({}, {"111": [[], ["a1", "a2"]]}, "昵称")
    pages: list[list] = []

    processed = asyncio.run(
        f2_collects._iter_folder_works(handler, "111", 0, lambda: False, pages.append)
    )

    assert processed == 2
    assert pages == [[{"aweme_id": "a1"}, {"aweme_id": "a2"}]]


def test_iter_folder_works_awaits_async_on_page_and_stops_after_page():
    """on_page 是协程时要 await；处理完该页后 should_stop 为真立即停止。"""
    handler = _FakeHandler({}, {"111": [["a1"], ["a2"]]}, "昵称")
    seen: list[str] = []
    state = {"stop": False}

    async def _on_page(aweme_list: list) -> None:
        seen.append(aweme_list[0]["aweme_id"])
        state["stop"] = True

    processed = asyncio.run(
        f2_collects._iter_folder_works(handler, "111", 0, lambda: state["stop"], _on_page)
    )

    assert processed == 1
    assert seen == ["a1"]


def test_iter_folder_works_counts_all_pages_without_stop():
    handler = _FakeHandler({}, {"111": [["a1"], ["a2", "a3"]]}, "昵称")
    seen: list[list] = []

    processed = asyncio.run(
        f2_collects._iter_folder_works(handler, "111", 0, lambda: False, seen.append)
    )

    assert processed == 3
    assert [len(p) for p in seen] == [1, 2]


# ── _prelink：已存在 / 链接失败 ─────────────────────────────────


def test_prelink_returns_false_when_target_exists(tmp_path):
    """目标已存在（真下载过或此前链接过）：不动它，返回 False。"""
    source = tmp_path / "like" / "a.jpg"
    source.parent.mkdir()
    source.write_bytes(b"source-bytes")
    target_dir = tmp_path / "collection"
    target_dir.mkdir()
    target = target_dir / "a.jpg"
    target.write_bytes(b"existing-bytes")

    assert f2_collects._prelink(source, target_dir) is False
    assert target.read_bytes() == b"existing-bytes"


def test_prelink_returns_false_when_os_link_fails(tmp_path, monkeypatch):
    """跨卷/权限导致硬链接失败：返回 False（让 f2 正常下载），不抛异常。"""
    source = tmp_path / "like" / "a.jpg"
    source.parent.mkdir()
    source.write_bytes(b"bytes")
    target_dir = tmp_path / "collection"
    target_dir.mkdir()

    def _boom(_src: Any, _dst: Any) -> None:
        raise OSError("cross-device link")

    monkeypatch.setattr(f2_collects.os, "link", _boom)

    assert f2_collects._prelink(source, target_dir) is False
    assert not (target_dir / "a.jpg").exists()


# ── _merge_folder_map：旧数据兼容与并集 ─────────────────────────


def test_merge_folder_map_keeps_old_name_when_new_name_blank(tmp_path):
    """旧清单有名字、本次条目名字为空：保留旧名字；ID 取并集并排序去重。"""
    path = tmp_path / "nested" / "_collect_folders.json"
    f2_collects._merge_folder_map(path, {"111": {"name": "旧名字", "aweme_ids": ["a2", "a1"]}})

    payload = f2_collects._merge_folder_map(
        path, {"111": {"name": "", "aweme_ids": ["a1", "a3", "", None]}}
    )

    assert payload is not None
    assert payload["folders"]["111"] == {"name": "旧名字", "aweme_ids": ["a1", "a2", "a3"]}


def test_merge_folder_map_new_name_overrides_old(tmp_path):
    """收藏夹改名：本次带名字时以本次为准。"""
    path = tmp_path / "_collect_folders.json"
    f2_collects._merge_folder_map(path, {"1": {"name": "旧名", "aweme_ids": ["a1"]}})

    payload = f2_collects._merge_folder_map(path, {"1": {"name": "新名", "aweme_ids": []}})

    assert payload is not None
    assert payload["folders"]["1"]["name"] == "新名"
    assert payload["folders"]["1"]["aweme_ids"] == ["a1"]


def test_merge_folder_map_rebuilds_when_folders_section_wrong_type(tmp_path):
    """清单里 folders 不是 dict（被手改成字符串）：按空清单重建，不让下载失败。"""
    path = tmp_path / "_collect_folders.json"
    path.write_text(json.dumps({"version": 1, "folders": "oops"}), encoding="utf-8")

    payload = f2_collects._merge_folder_map(path, {"111": {"name": "A", "aweme_ids": ["a1"]}})

    assert payload is not None
    assert payload["folders"] == {"111": {"name": "A", "aweme_ids": ["a1"]}}


# ── 按夹下载（全假 f2 栈） ──────────────────────────────────────


def test_download_collect_folders_skips_existing_prelinks_and_writes_map(
    monkeypatch, tmp_path
):
    """按夹下载主链路（全假 f2 栈）：只下选中夹、跳过库内已有、预链接同名文件、写归属清单。"""
    # 同类目录（like）里已有作品 7670881947199742833 的文件：应被硬链接过来（不重复下载）
    like_root = tmp_path / "like" / "我的账号"
    like_root.mkdir(parents=True)
    source_name = "不养羊_2026-09-14 10-31-14_下一站再见吧#jk_7670881947199742833_image_1.jpg"
    source_file = like_root / source_name
    source_file.write_bytes(b"same-work-bytes")

    target_dir = tmp_path / "users" / "还行吧"
    state = _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        config={"douyin": {"cookie": "sessionid=abc; ttwid=1"}},
        responses=[
            _folder_page([("111", "秘书OL", 3), ("222", "股票", 1)]),
        ],
        folder_pages={
            "111": [["a1", "a2", "7670881947199742833"]],
            "222": [["b1"]],
        },
        user_folder=lambda _kwargs, _name: target_dir,
    )

    progress: list[dict] = []
    stats = f2_collects.download_collect_folders(
        tmp_path / "f2proj",
        "MS4w_fake_sec",
        ["111"],
        existing_aweme_ids={"a2"},
        link_from_root=tmp_path / "like",
        on_progress=progress.append,
    )

    handler = state["handlers"][0]
    # 只把「库里没有且未被预链接影响」的 a1 与作品 767... 交给下载器；a2 被跳过
    delivered = [w["aweme_id"] for c in handler.downloader.calls for w in c["aweme_list"]]
    assert delivered == ["a1", "7670881947199742833"]
    assert handler.profile_sec_ids == ["MS4w_fake_sec"]
    assert stats["works"] == 3
    assert stats["total_works"] == 3
    assert stats["skipped_existing"] == 1
    assert stats["skipped_existing_ids"] == ["a2"]
    assert stats["prelinked"] == 1
    assert stats["link_index_size"] == 1
    assert stats["missing_folders"] == []
    assert stats["stopped"] is False
    # 硬链接：两处路径指向同一份数据
    linked = target_dir / source_name
    assert linked.exists()
    assert os.stat(linked).st_ino == os.stat(source_file).st_ino
    # 归属清单：被跳过的 a2 也要记在夹里（入库阶段要把已在库的补进二级）
    map_path = Path(stats["folder_map_file"])
    assert map_path == target_dir / "_collect_folders.json"
    payload = json.loads(map_path.read_text(encoding="utf-8"))
    assert payload["folders"]["111"] == {"name": "秘书OL", "aweme_ids": ["7670881947199742833", "a1", "a2"]}
    # 进度回调：首个快照给分母；夹完成后给 works=3
    assert progress[0]["total_works"] == 3
    assert progress[-1]["works"] == 3
    # f2 用户库写回被摘掉：调用覆盖后的 save_last_aweme_id 是空操作
    assert asyncio.run(handler.downloader.save_last_aweme_id("sec", "aweme")) is None
    assert handler.downloader.saved_last == []


def test_download_collect_folders_stops_between_folders(monkeypatch, tmp_path):
    """外部停止标记在第一个夹完成后置位：第二个夹一件都不下载，stats 标 stopped。"""
    state = _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        config={"douyin": {"cookie": "sessionid=abc"}},
        responses=[_folder_page([("111", "A", 1), ("222", "B", 1)])],
        folder_pages={"111": [["a1"]], "222": [["b1"]]},
        user_folder=lambda _kwargs, _name: tmp_path / "users" / "还行吧",
    )
    stop = {"flag": False}

    def _on_progress(stats: dict) -> None:
        if stats["folders"]:
            stop["flag"] = True

    stats = f2_collects.download_collect_folders(
        tmp_path / "f2proj",
        "MS4w_fake_sec",
        ["111", "222"],
        should_stop=lambda: stop["flag"],
        on_progress=_on_progress,
    )

    handler = state["handlers"][0]
    delivered = [w["aweme_id"] for c in handler.downloader.calls for w in c["aweme_list"]]
    assert delivered == ["a1"]
    assert stats["stopped"] is True
    assert [f["id"] for f in stats["folders"]] == ["111"]


def test_download_collect_folders_skips_map_when_nothing_enumerated(monkeypatch, tmp_path):
    """选中夹一页作品都没有：不写空归属清单，folder_map_file 保持空串。"""
    _install_fake_f2_stack(
        monkeypatch,
        tmp_path,
        config={"douyin": {"cookie": "sessionid=abc"}},
        responses=[_folder_page([("111", "空夹", 0)])],
        folder_pages={"111": []},
        user_folder=lambda _kwargs, _name: tmp_path / "users" / "还行吧",
    )

    stats = f2_collects.download_collect_folders(
        tmp_path / "f2proj", "MS4w_fake_sec", ["111"]
    )

    assert stats["works"] == 0
    assert stats["folder_map_file"] == ""
    assert not (tmp_path / "users" / "还行吧" / "_collect_folders.json").exists()
