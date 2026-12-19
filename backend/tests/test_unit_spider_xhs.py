"""Spider_XHS 外部采集桥接（方案 A）单元测试。

覆盖：
- 桥接脚本的 Cookie 解析、笔记归一化、refs 提取、note/search 模式主流程；
- 外部环境探测与命令构造（不启动真实 Spider_XHS）；
- manifest 入库：图片/视频校验、内容哈希去重、seen URL 去重、博主关联、路径越界；
- 任务执行器与路由。
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from sqlalchemy import select

from app.config import settings
from app.database import async_session
from app.models.inspiration import Inspiration
from app.models.person import Blogger, InspirationBlogger
from app.models.scraper import ScraperSeenURL, ScraperTask
from app.models.task import TaskQueue
from app.services import file_service
from app.services.spider_xhs import bridge as xb
from app.services.spider_xhs import importer as xhs_importer
from app.services.spider_xhs.importer import import_spider_xhs_manifest
from app.services.task_runners import spider_xhs_fetch as xf
from app.services.task_runners.common import PermanentTaskError, RecoverableTaskError
from scripts import spider_xhs_bridge as sb


def _write_fake_spider_repo(repo: Path) -> None:
    """写一个最小假 Spider_XHS 仓库，供真实子进程桥接测试使用。"""
    (repo / "apis").mkdir(parents=True)
    (repo / "apis" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "apis" / "xhs_pc_apis.py").write_text(
        "class XHS_Apis:\n"
        "    def __init__(self, auth):\n"
        "        self.auth = auth\n"
        "\n"
        "    def get_note_all_comment(self, url, proxies=None):\n"
        "        return True, 'ok', [{'id': 'c1', 'content': 'hi'}]\n",
        encoding="utf-8",
    )
    pc_dir = repo / "xhs_utils" / "xhs_pc"
    pc_dir.mkdir(parents=True)
    (repo / "xhs_utils" / "__init__.py").write_text("", encoding="utf-8")
    (pc_dir / "__init__.py").write_text(
        "import os\n"
        "import time\n"
        "\n"
        "class XHSPcAuth:\n"
        "    @classmethod\n"
        "    def from_cookie(cls, cookie):\n"
        "        if os.environ.get('FAKE_SPIDER_FAIL'):\n"
        "            raise RuntimeError('fake cookie expired')\n"
        "        delay = float(os.environ.get('FAKE_SPIDER_SLEEP', '0') or 0)\n"
        "        if delay > 0:\n"
        "            time.sleep(delay)\n"
        "        return cls()\n",
        encoding="utf-8",
    )


def _prepare_fake_spider_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    cookie_value: str = "s1",
) -> Path:
    repo = tmp_path / "fake_spider_xhs"
    _write_fake_spider_repo(repo)
    cookie_file = xb.cookie_file_path()
    cookie_file.parent.mkdir(parents=True, exist_ok=True)
    cookie_file.write_text(
        json.dumps([{"name": "web_session", "value": cookie_value}]),
        encoding="utf-8",
    )
    monkeypatch.setattr(xb.settings, "spider_xhs_dir", str(repo))
    monkeypatch.setattr(xb.settings, "spider_xhs_python", sys.executable)
    return repo


def _jpeg_bytes(color: tuple[int, int, int] = (80, 90, 100)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buf, format="JPEG")
    return buf.getvalue()


def _real_note_payload(note_id: str = "650000000000000000000001") -> dict:
    return {
        "id": note_id,
        "note_card": {
            "type": "normal",
            "title": "测试笔记",
            "desc": "正文 #穿搭",
            "user": {
                "user_id": "user-1",
                "nickname": "测试博主",
                "avatar": "https://img/avatar.jpg",
            },
            "interact_info": {
                "liked_count": "10",
                "collected_count": "2",
                "comment_count": "1",
                "share_count": "0",
            },
            "image_list": [
                {
                    "info_list": [
                        {"url": "https://img.small/1.jpg"},
                        {"url": "https://img.orig/1.jpg"},
                    ]
                },
                {
                    "info_list": [
                        {"url": "https://img.small/2.jpg"},
                        {"url": "https://img.orig/2.jpg"},
                    ]
                },
            ],
            "tag_list": [{"name": "穿搭"}, {"name": "日常"}],
            "time": 1700000000,
        },
    }


class TestBridgeScript:
    def test_normalize_image_and_video_note(self):
        note = sb._normalize_note(
            _real_note_payload(), "https://www.xiaohongshu.com/explore/n1"
        )
        assert note["note_id"] == "650000000000000000000001"
        assert note["note_type"] == "图集"
        assert note["image_list"] == [
            "https://img.orig/1.jpg",
            "https://img.orig/2.jpg",
        ]
        assert note["nickname"] == "测试博主"
        assert note["tags"] == ["穿搭", "日常"]
        assert note["interact_info"]["liked_count"] == "10"

        raw_video = {
            "id": "650000000000000000000002",
            "note_card": {
                "type": "video",
                "title": "",
                "desc": "视频",
                "user": {"user_id": "u2", "nickname": "视频博主"},
                "video": {
                    "media": {
                        "stream": {
                            "EF4": [{"master_url": "https://video.example/stream.mp4"}]
                        }
                    }
                },
                "image_list": [],
            },
        }
        video = sb._normalize_note(raw_video, "https://www.xiaohongshu.com/explore/v2")
        assert video["note_type"] == "视频"
        assert video["video_addr"] == "https://video.example/stream.mp4"
        assert video["title"] == "无标题"

        raw_consumer = {
            "id": "650000000000000000000003",
            "note_card": {
                "type": "video",
                "desc": "消费者兜底",
                "video": {"consumer": {"origin_video_key": "origin/key.mp4"}},
                "image_list": [{"url_default": "https://img.fallback/1.jpg"}],
            },
        }
        consumer = sb._normalize_note(
            raw_consumer, "https://www.xiaohongshu.com/explore/v3"
        )
        assert consumer["video_addr"] == "https://sns-video-bd.xhscdn.com/origin/key.mp4"
        assert consumer["image_list"] == ["https://img.fallback/1.jpg"]
        assert consumer["video_cover"] == "https://img.fallback/1.jpg"

    def test_unpack_api_result_and_download_skip_existing(self, tmp_path):
        assert sb._unpack_api_result({"raw": 1}, "动作") == {"raw": 1}
        assert sb._unpack_api_result((True, "ok"), "动作") is None
        with pytest.raises(RuntimeError, match="失败原因"):
            sb._unpack_api_result((False, "失败原因", None), "动作")

        dest = tmp_path / "exists.jpg"
        dest.write_bytes(b"already-downloaded")
        sb._download_media_file("https://invalid.example/should-not-request", dest)
        assert dest.read_bytes() == b"already-downloaded"

    def test_cookie_parsing_filters_domain_and_requires_login(self, tmp_path):
        cookie_file = tmp_path / "cookies.json"
        cookie_file.write_text(
            json.dumps([
                {"name": "web_session", "value": "s1", "domain": ".xiaohongshu.com"},
                {"name": "a1", "value": "a1v", "domain": ".xiaohongshu.com"},
                {"name": "other", "value": "x", "domain": ".example.com"},
            ]),
            encoding="utf-8",
        )
        header = sb._load_cookie(str(cookie_file))
        assert "web_session=s1" in header
        assert "a1=a1v" in header
        assert "other=" not in header

        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps([{"name": "foo", "value": "bar"}]), encoding="utf-8")
        with pytest.raises(RuntimeError, match="web_session"):
            sb._load_cookie(str(bad))

    def test_extract_note_refs_and_profile_url(self):
        payload = {
            "data": {
                "items": [
                    {"id": "66a1b2c3d4e5f6a7b8c9d0e1", "xsec_token": "tok1", "model_type": "note"},
                    {"id": "66a1b2c3d4e5f6a7b8c9d0e2", "xsec_token": "tok2", "model_type": "note"},
                    {"id": "333", "model_type": "user"},
                ]
            }
        }
        refs = sb._extract_note_refs(payload)
        assert refs == [
            {"note_id": "66a1b2c3d4e5f6a7b8c9d0e1", "xsec_token": "tok1"},
            {"note_id": "66a1b2c3d4e5f6a7b8c9d0e2", "xsec_token": "tok2"},
        ]
        assert sb._resolve_profile_url("user-1").endswith("/user/profile/user-1")

    def test_main_note_mode_writes_manifest_and_media(self, tmp_path, monkeypatch):
        cookie_file = tmp_path / "cookies.json"
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1", "domain": "xiaohongshu.com"}]),
            encoding="utf-8",
        )

        class _FakeApi:
            def get_note_info(self, url, proxies=None):
                return True, "ok", {"data": {"items": [_real_note_payload()]}}

        monkeypatch.setattr(sb, "_load_api", lambda _dir, _cookie: _FakeApi())

        def _fake_download(url: str, dest: Path, timeout: float = 60.0) -> None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"media")

        monkeypatch.setattr(sb, "_download_media_file", _fake_download)
        output_dir = tmp_path / "media"
        manifest = tmp_path / "manifest.json"
        rc = sb.main([
            "--spider-dir",
            str(tmp_path),
            "--mode",
            "note",
            "--url",
            "https://www.xiaohongshu.com/explore/650000000000000000000001",
            "--output-dir",
            str(output_dir),
            "--manifest",
            str(manifest),
            "--cookie-file",
            str(cookie_file),
        ])
        assert rc == 0
        data = json.loads(manifest.read_text(encoding="utf-8"))
        assert data["version"] == 1
        assert len(data["notes"]) == 1
        media_files = data["notes"][0]["media_files"]
        assert [item["type"] for item in media_files] == ["image", "image"]
        assert (output_dir / media_files[0]["path"]).read_bytes() == b"media"

    def test_main_search_mode_and_fatal_error(self, tmp_path, monkeypatch):
        cookie_file = tmp_path / "cookies.json"
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]), encoding="utf-8"
        )

        class _FakeApi:
            def search_some_note(
                self, query, limit, sort_type, note_type, note_time, note_range,
                pos_distance, geo, proxies=None
            ):
                assert query == "穿搭"
                return True, "ok", [
                    {"id": "650000000000000000000001", "xsec_token": "t", "model_type": "note"}
                ]

            def get_note_info(self, url, proxies=None):
                return True, "ok", {"data": {"items": [_real_note_payload()]}}

        monkeypatch.setattr(sb, "_load_api", lambda _dir, _cookie: _FakeApi())

        def _write_download(url: str, dest: Path, timeout: float = 60.0) -> None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"x")

        monkeypatch.setattr(sb, "_download_media_file", _write_download)
        manifest = tmp_path / "manifest.json"
        rc = sb.main([
            "--spider-dir", str(tmp_path), "--mode", "search", "--query", "穿搭",
            "--limit", "5", "--output-dir", str(tmp_path / "out"),
            "--manifest", str(manifest), "--cookie-file", str(cookie_file),
        ])
        assert rc == 0
        data = json.loads(manifest.read_text(encoding="utf-8"))
        assert len(data["notes"]) == 1

        # 获取 API 失败：退出码 1 + manifest 带 error
        class _BoomApi:
            def search_some_note(self, *args, **kwargs):
                return False, "登录已失效", None

        monkeypatch.setattr(sb, "_load_api", lambda _dir, _cookie: _BoomApi())
        bad_manifest = tmp_path / "bad_manifest.json"
        rc2 = sb.main([
            "--spider-dir", str(tmp_path), "--mode", "search", "--query", "穿搭",
            "--output-dir", str(tmp_path / "out2"),
            "--manifest", str(bad_manifest), "--cookie-file", str(cookie_file),
        ])
        assert rc2 == 1
        assert "登录已失效" in json.loads(bad_manifest.read_text(encoding="utf-8"))["error"]

    def test_main_empty_search_writes_fresh_manifest_overwriting_stale(
        self, tmp_path, monkeypatch
    ):
        """搜索 0 篇也必须写 manifest，且覆盖重试遗留的旧 manifest。"""
        cookie_file = tmp_path / "cookies.json"
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]),
            encoding="utf-8",
        )

        class _EmptyApi:
            def search_some_note(self, *args, **kwargs):
                return True, "ok", []

        monkeypatch.setattr(sb, "_load_api", lambda _dir, _cookie: _EmptyApi())
        manifest = tmp_path / "manifest.json"
        manifest.write_text(
            json.dumps({"notes": [{"note_id": "stale"}], "errors": []}),
            encoding="utf-8",
        )
        rc = sb.main([
            "--spider-dir", str(tmp_path), "--mode", "search", "--query", "穿搭",
            "--output-dir", str(tmp_path / "out"),
            "--manifest", str(manifest), "--cookie-file", str(cookie_file),
        ])
        assert rc == 0
        data = json.loads(manifest.read_text(encoding="utf-8"))
        assert data["notes"] == []
        assert data["errors"] == []

    def test_main_fatal_rate_limit_stops_batch(self, tmp_path, monkeypatch):
        """单篇遇到限流等致命风控立即终止整轮，不再继续请求后续笔记。"""
        cookie_file = tmp_path / "cookies.json"
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]),
            encoding="utf-8",
        )
        calls: list[str] = []

        class _BlockedApi:
            def search_some_note(self, *args, **kwargs):
                return True, "ok", [
                    {"id": "n1", "xsec_token": "t1", "model_type": "note"},
                    {"id": "n2", "xsec_token": "t2", "model_type": "note"},
                ]

            def get_note_info(self, url, proxies=None):
                calls.append(url)
                return False, "访问频繁，请稍后再试", None

        monkeypatch.setattr(sb, "_load_api", lambda _dir, _cookie: _BlockedApi())
        manifest = tmp_path / "manifest.json"
        rc = sb.main([
            "--spider-dir", str(tmp_path), "--mode", "search", "--query", "穿搭",
            "--output-dir", str(tmp_path / "out"),
            "--manifest", str(manifest), "--cookie-file", str(cookie_file),
        ])
        assert rc == 1
        assert len(calls) == 1
        data = json.loads(manifest.read_text(encoding="utf-8"))
        assert data["notes"] == []
        assert "限流" in data["error"]

    def test_main_comments_non_list_payload_fails(self, tmp_path, monkeypatch):
        """评论接口返回非列表时报错，不再静默当成 0 条。"""
        cookie_file = tmp_path / "cookies.json"
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]),
            encoding="utf-8",
        )

        class _BadCommentsApi:
            def get_note_all_comment(self, url, proxies=None):
                return True, "ok", {"comments": []}

        monkeypatch.setattr(sb, "_load_api", lambda _dir, _cookie: _BadCommentsApi())
        manifest = tmp_path / "manifest.json"
        rc = sb.main([
            "--spider-dir", str(tmp_path), "--mode", "comments",
            "--url", "https://www.xiaohongshu.com/explore/n1",
            "--output-dir", str(tmp_path / "out"),
            "--manifest", str(manifest), "--cookie-file", str(cookie_file),
        ])
        assert rc == 1
        data = json.loads(manifest.read_text(encoding="utf-8"))
        assert "期望列表" in data["error"]

    def test_profile_modes_stop_pagination_at_limit(self):
        """user/likes/collects 走分页级接口，达到 limit 即停止，不再全量翻页。"""
        class _PagedApi:
            def __init__(self) -> None:
                self.calls: dict[str, list[tuple]] = {}

            def _page(self, name: str, args: tuple):
                self.calls.setdefault(name, []).append(args)
                return True, "ok", {
                    "data": {
                        "notes": [
                            {"note_id": "n1", "xsec_token": "t1"},
                            {"note_id": "n2", "xsec_token": "t2"},
                        ],
                        "cursor": "next-page",
                        "has_more": True,
                    }
                }

            def get_user_note_info(self, *args):
                return self._page("user", args)

            def get_user_like_note_info(self, *args):
                return self._page("like", args)

            def get_user_collect_note_info(self, *args):
                return self._page("collect", args)

        cases = [
            ("user", "user", "pc_search"),
            ("likes", "like", "pc_user"),
            ("collects", "collect", "pc_search"),
        ]
        for mode, method, expected_source in cases:
            api = _PagedApi()
            urls = sb._collect_profile_note_urls(
                api,
                mode,
                "https://www.xiaohongshu.com/user/profile/uid1?xsec_token=tk",
                2,
                SimpleNamespace(delay_min=0, delay_max=0),
                None,
            )
            assert urls == [
                "https://www.xiaohongshu.com/explore/n1?xsec_token=t1",
                "https://www.xiaohongshu.com/explore/n2?xsec_token=t2",
            ]
            calls = api.calls[method]
            assert len(calls) == 1
            assert calls[0][:4] == ("uid1", "", "tk", expected_source)

    def test_main_comments_success_writes_manifest(self, tmp_path, monkeypatch):
        """comments 模式返回列表时写入 manifest 与评论数。"""
        cookie_file = tmp_path / "cookies.json"
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]),
            encoding="utf-8",
        )

        class _CommentsApi:
            def get_note_all_comment(self, url, proxies=None):
                return True, "ok", [
                    {"id": "c1", "content": "好看"},
                    {"id": "c2", "content": "求链接"},
                ]

        monkeypatch.setattr(sb, "_load_api", lambda _dir, _cookie: _CommentsApi())
        manifest = tmp_path / "manifest.json"
        rc = sb.main([
            "--spider-dir", str(tmp_path), "--mode", "comments",
            "--url", "https://www.xiaohongshu.com/explore/n1",
            "--output-dir", str(tmp_path / "out"),
            "--manifest", str(manifest), "--cookie-file", str(cookie_file),
        ])
        assert rc == 0
        data = json.loads(manifest.read_text(encoding="utf-8"))
        assert data["note_url"] == "https://www.xiaohongshu.com/explore/n1"
        assert data["comments_count"] == 2
        assert len(data["comments"]) == 2

    def test_main_sleeps_between_notes_only(self, tmp_path, monkeypatch):
        """多篇笔记之间调用随机延时，首篇之前不等待。"""
        cookie_file = tmp_path / "cookies.json"
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]),
            encoding="utf-8",
        )
        sleeps: list[tuple[float, float]] = []

        class _TwoNoteApi:
            def search_some_note(self, *args, **kwargs):
                return True, "ok", [
                    {"id": "n1", "xsec_token": "t1", "model_type": "note"},
                    {"id": "n2", "xsec_token": "t2", "model_type": "note"},
                ]

            def get_note_info(self, url, proxies=None):
                return True, "ok", {"data": {"items": [_real_note_payload()]}}

        def _fake_download(url: str, dest: Path, timeout: float = 60.0) -> None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"media")

        monkeypatch.setattr(sb, "_load_api", lambda _dir, _cookie: _TwoNoteApi())
        monkeypatch.setattr(sb, "_download_media_file", _fake_download)
        monkeypatch.setattr(
            sb, "_sleep_between_notes", lambda args: sleeps.append((args.delay_min, args.delay_max))
        )
        rc = sb.main([
            "--spider-dir", str(tmp_path), "--mode", "search", "--query", "穿搭",
            "--delay-min", "0", "--delay-max", "0",
            "--output-dir", str(tmp_path / "out"),
            "--manifest", str(tmp_path / "manifest.json"),
            "--cookie-file", str(cookie_file),
        ])
        assert rc == 0
        assert sleeps == [(0.0, 0.0)]

    def test_sleep_between_notes_bounds_are_sorted(self, monkeypatch):
        slept: list[float] = []
        monkeypatch.setattr(sb.time, "sleep", lambda value: slept.append(value))
        monkeypatch.setattr(sb.random, "uniform", lambda low, high: high)
        sb._sleep_between_notes(SimpleNamespace(delay_min=2.0, delay_max=1.0))
        assert slept == [2.0]
        sb._sleep_between_notes(SimpleNamespace(delay_min=0.0, delay_max=0.0))
        assert slept == [2.0]

    def test_profile_pagination_walks_cursor_and_dedupes(self):
        class _MultiPageApi:
            def __init__(self) -> None:
                self.calls: list[str] = []

            def get_user_note_info(self, user_id, cursor, xsec_token, xsec_source, proxies=None):
                self.calls.append(cursor)
                if cursor == "":
                    return True, "ok", {
                        "data": {
                            "notes": [
                                {"note_id": "n1", "xsec_token": "t1"},
                                {"note_id": "n2", "xsec_token": "t2"},
                            ],
                            "cursor": "c2",
                            "has_more": True,
                        }
                    }
                return True, "ok", {
                    "data": {
                        "notes": [
                            {"note_id": "n2", "xsec_token": "t2"},
                            {"note_id": "n3", "xsec_token": "t3"},
                        ],
                        "cursor": "c3",
                        "has_more": True,
                    }
                }

        api = _MultiPageApi()
        urls = sb._collect_profile_note_urls(
            api,
            "user",
            "https://www.xiaohongshu.com/user/profile/uid1",
            3,
            SimpleNamespace(delay_min=0, delay_max=0),
            None,
        )
        assert api.calls == ["", "c2"]
        assert [url.rsplit("/", 1)[-1] for url in urls] == ["n1?xsec_token=t1", "n2?xsec_token=t2", "n3?xsec_token=t3"]

    def test_profile_pagination_falls_back_to_legacy_api(self):
        class _LegacyApi:
            def get_user_all_notes(self, target, proxies=None):
                return True, "ok", [
                    {"note_id": "old1", "xsec_token": "t1"},
                    {"note_id": "old2", "xsec_token": "t2"},
                ]

        urls = sb._collect_profile_note_urls(
            _LegacyApi(),
            "user",
            "https://www.xiaohongshu.com/user/profile/uid1",
            1,
            SimpleNamespace(delay_min=0, delay_max=0),
            None,
        )
        assert len(urls) == 1
        assert "old1" in urls[0]

    def test_load_cookie_supports_dict_and_env_fallback(self, monkeypatch):
        assert sb._cookie_header_from_data({
            "web_session": {"value": "s1", "domain": ".xiaohongshu.com"},
            "other": {"value": "x", "domain": ".example.com"},
        }) == "web_session=s1"
        monkeypatch.delenv("SPIDER_XHS_COOKIE", raising=False)
        monkeypatch.delenv("COOKIES", raising=False)
        monkeypatch.setenv(
            "SPIDER_XHS_COOKIE",
            json.dumps({"web_session": "env-session", "a1": "a1-value"}),
        )
        header = sb._load_cookie("")
        assert "web_session=env-session" in header
        assert "a1=a1-value" in header


class TestBridgeService:
    def test_status_resolves_python_and_builds_command(self, tmp_path, monkeypatch):
        repo = tmp_path / "Spider_XHS"
        (repo / "apis").mkdir(parents=True)
        (repo / "apis" / "xhs_pc_apis.py").write_text("# fake", encoding="utf-8")
        venv_python = repo / ".venv" / "Scripts" / "python.exe"
        venv_python.parent.mkdir(parents=True)
        venv_python.write_text("", encoding="utf-8")
        cookie_file = xb.cookie_file_path()
        cookie_file.parent.mkdir(parents=True, exist_ok=True)
        cookie_file.write_text("[]", encoding="utf-8")
        monkeypatch.setattr(xb.settings, "spider_xhs_dir", str(repo))
        monkeypatch.setattr(xb.settings, "spider_xhs_python", "")
        monkeypatch.setattr(xb.shutil, "which", lambda _name: "/usr/bin/node")

        status = xb.spider_xhs_status()
        assert status["available"] is True
        assert status["python"] == str(venv_python)
        assert status["cookie_ok"] is True
        assert status["node_ok"] is True
        assert status["warnings"] == []

        cmd = xb.build_bridge_command(
            {
                "mode": "search",
                "query": "穿搭",
                "limit": 12,
                "sort_type": 2,
                "note_type": 1,
            },
            output_dir=tmp_path / "out",
            manifest_path=tmp_path / "manifest.json",
            cookie_file=tmp_path / "cookies.json",
        )
        assert cmd[0] == str(venv_python)
        assert "--mode" in cmd and "search" in cmd
        assert "--query" in cmd and "穿搭" in cmd
        assert "--sort-type" in cmd and "2" in cmd
        assert "--delay-min" in cmd and "--delay-max" in cmd

        with pytest.raises(xb.SpiderXhsBridgeError):
            xb.build_bridge_command(
                {"mode": "bad"},
                output_dir=tmp_path / "out",
                manifest_path=tmp_path / "manifest.json",
                cookie_file=tmp_path / "cookies.json",
            )

    def test_status_reports_reasons_when_missing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(xb.settings, "spider_xhs_dir", str(tmp_path / "missing"))
        monkeypatch.setattr(xb.settings, "spider_xhs_python", "")
        status = xb.spider_xhs_status()
        assert status["available"] is False
        assert status["reasons"]
        assert status["cookie_ok"] is False

    def test_status_reports_missing_cookie_and_node_warning(self, tmp_path, monkeypatch):
        repo = tmp_path / "Spider_XHS"
        (repo / "apis").mkdir(parents=True)
        (repo / "apis" / "xhs_pc_apis.py").write_text("# fake", encoding="utf-8")
        venv_python = repo / ".venv" / "Scripts" / "python.exe"
        venv_python.parent.mkdir(parents=True)
        venv_python.write_text("", encoding="utf-8")
        monkeypatch.setattr(xb.settings, "spider_xhs_dir", str(repo))
        monkeypatch.setattr(xb.settings, "spider_xhs_python", "")
        monkeypatch.setattr(xb.shutil, "which", lambda _name: None)
        # clean_state 已清理 cookies 目录，此时应明确报告缺少 Cookie
        status = xb.spider_xhs_status()
        assert status["available"] is False
        assert status["cookie_ok"] is False
        assert any("Cookie" in item for item in status["reasons"])
        assert status["node_ok"] is False
        assert any("Node.js" in item for item in status["warnings"])

    def test_reset_bridge_output_dir_clears_stale_manifest(self, tmp_path):
        output_dir = tmp_path / "task_1"
        output_dir.mkdir(parents=True)
        (output_dir / "manifest.json").write_text('{"notes":[{"old":1}]}', encoding="utf-8")
        (output_dir / "stale.jpg").write_text("old", encoding="utf-8")
        xb.reset_bridge_output_dir(output_dir)
        assert output_dir.is_dir()
        assert not (output_dir / "manifest.json").exists()
        assert not (output_dir / "stale.jpg").exists()

    def test_build_command_does_not_put_cookie_in_argv(self, tmp_path, monkeypatch):
        repo = tmp_path / "Spider_XHS"
        (repo / "apis").mkdir(parents=True)
        (repo / "apis" / "xhs_pc_apis.py").write_text("# fake", encoding="utf-8")
        venv_python = repo / ".venv" / "Scripts" / "python.exe"
        venv_python.parent.mkdir(parents=True)
        venv_python.write_text("", encoding="utf-8")
        cookie_file = tmp_path / "cookies.json"
        secret = "TOP_SECRET_COOKIE_VALUE"
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": secret}]),
            encoding="utf-8",
        )
        monkeypatch.setattr(xb.settings, "spider_xhs_dir", str(repo))
        monkeypatch.setattr(xb.settings, "spider_xhs_python", "")
        cmd = xb.build_bridge_command(
            {"mode": "note", "url": "https://www.xiaohongshu.com/explore/n1"},
            output_dir=tmp_path / "out",
            manifest_path=tmp_path / "manifest.json",
            cookie_file=cookie_file,
        )
        assert secret not in " ".join(cmd)
        assert str(cookie_file) in cmd

    async def test_run_bridge_real_subprocess_success(self, tmp_path, monkeypatch):
        secret = "SECRET_COOKIE_VALUE_123"
        _prepare_fake_spider_env(tmp_path, monkeypatch, cookie_value=secret)
        task_id = 900101
        result = await xb.run_bridge(
            task_id,
            {"mode": "comments", "url": "https://www.xiaohongshu.com/explore/n1"},
        )
        try:
            assert result.returncode == 0
            assert result.log_path.is_file()
            manifest = xb.load_manifest(result.manifest_path)
            assert manifest["comments_count"] == 1
            assert manifest["comments"][0]["id"] == "c1"
            # Cookie 原文不能出现在任务日志或 manifest 中
            assert secret not in result.log_path.read_text(encoding="utf-8", errors="replace")
            assert secret not in result.manifest_path.read_text(encoding="utf-8", errors="replace")
        finally:
            xb.reset_bridge_output_dir(result.output_dir)

    async def test_run_bridge_timeout_kills_subprocess(self, tmp_path, monkeypatch):
        _prepare_fake_spider_env(tmp_path, monkeypatch)
        monkeypatch.setenv("FAKE_SPIDER_SLEEP", "10")
        monkeypatch.setattr(xb.settings, "spider_xhs_timeout_seconds", 1)
        task_id = 900102
        started = time.monotonic()
        with pytest.raises(xb.SpiderXhsTimeoutError):
            await xb.run_bridge(
                task_id,
                {"mode": "comments", "url": "https://www.xiaohongshu.com/explore/n1"},
            )
        elapsed = time.monotonic() - started
        assert elapsed < 5
        assert xb.bridge_log_path(task_id).is_file()
        xb.reset_bridge_output_dir(xb.bridge_output_dir(task_id))

    async def test_run_bridge_cancel_kills_subprocess(self, tmp_path, monkeypatch):
        _prepare_fake_spider_env(tmp_path, monkeypatch)
        monkeypatch.setenv("FAKE_SPIDER_SLEEP", "10")
        task_id = 900103
        task = asyncio.create_task(
            xb.run_bridge(
                task_id,
                {"mode": "comments", "url": "https://www.xiaohongshu.com/explore/n1"},
            )
        )
        await asyncio.sleep(0.3)
        started = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert time.monotonic() - started < 5
        xb.reset_bridge_output_dir(xb.bridge_output_dir(task_id))

    async def test_run_bridge_nonzero_exit_includes_log_tail(
        self, tmp_path, monkeypatch
    ):
        _prepare_fake_spider_env(tmp_path, monkeypatch)
        monkeypatch.setenv("FAKE_SPIDER_FAIL", "1")
        task_id = 900104
        with pytest.raises(xb.SpiderXhsBridgeError) as exc:
            await xb.run_bridge(
                task_id,
                {"mode": "comments", "url": "https://www.xiaohongshu.com/explore/n1"},
            )
        assert "退出码" in str(exc.value)
        assert "fake cookie expired" in str(exc.value)
        manifest = xb.load_manifest(xb.bridge_output_dir(task_id) / "manifest.json")
        assert "fake cookie expired" in str(manifest.get("error"))
        xb.reset_bridge_output_dir(xb.bridge_output_dir(task_id))

    def test_load_manifest_validates_shape(self, tmp_path):
        good = tmp_path / "good.json"
        good.write_text(json.dumps({"notes": []}), encoding="utf-8")
        assert xb.load_manifest(good) == {"notes": []}
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps({"notes": "x"}), encoding="utf-8")
        with pytest.raises(xb.SpiderXhsBridgeError):
            xb.load_manifest(bad)


class TestImporter:
    def test_media_type_and_extension_helpers(self):
        assert xhs_importer._resolve_media_type("video", Path("x.jpg")) == "video"
        assert xhs_importer._resolve_media_type("", Path("a.mp4")) == "video"
        assert xhs_importer._resolve_media_type("", Path("a.webp")) == "image"
        assert xhs_importer._resolve_media_type("", Path("a.bin")) == "image"
        assert xhs_importer._pick_extension("video", Path("x.jpg")) == ".mp4"
        assert xhs_importer._pick_extension("image", Path("x.png")) == ".png"
        assert xhs_importer._pick_extension("image", Path("x.bin")) == ".jpg"

    async def test_import_missing_note_and_media_fields_fail(
        self, client, tmp_path
    ):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        manifest_path = output_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps({
                "notes": [
                    {
                        "note_id": "n1",
                        "note_url": "https://www.xiaohongshu.com/explore/n1",
                        "media_files": [{"type": "image", "url": "https://cdn/n1.jpg"}],
                    },
                    {"note_url": "https://www.xiaohongshu.com/explore/n2", "media_files": []},
                ]
            }),
            encoding="utf-8",
        )
        async with async_session() as db:
            stats = await import_spider_xhs_manifest(db, manifest_path, output_dir)
        assert stats["imported"] == 0
        assert stats["failed"] == 2
        assert len(stats["errors"]) == 2
        async with async_session() as db:
            seen = (await db.execute(select(ScraperSeenURL))).scalars().all()
            assert seen == []

    async def test_import_note_media_dedupe_and_blogger_link(self, client, tmp_path):
        async with async_session() as db:
            blogger = Blogger(
                name="测试博主", platform="xiaohongshu", platform_user_id="user-1"
            )
            db.add(blogger)
            await db.commit()
            await db.refresh(blogger)
            blogger_id = blogger.id

        output_dir = tmp_path / "spider_out"
        media_dir = output_dir / "note-1"
        media_dir.mkdir(parents=True)
        (media_dir / "image_00.jpg").write_bytes(_jpeg_bytes((80, 90, 100)))
        manifest_path = output_dir / "manifest.json"
        note = {
            "note_id": "note-1",
            "note_url": "https://www.xiaohongshu.com/explore/note-1",
            "nickname": "测试博主",
            "user_id": "user-1",
            "home_url": "https://www.xiaohongshu.com/user/profile/user-1",
            "title": "测试",
            "desc": "正文",
            "media_files": [
                {
                    "path": "note-1/image_00.jpg",
                    "type": "image",
                    "url": "https://cdn/note-1/image_00.jpg",
                }
            ],
        }
        manifest_path.write_text(
            json.dumps({"version": 1, "notes": [note], "errors": []}),
            encoding="utf-8",
        )

        async with async_session() as db:
            stats = await import_spider_xhs_manifest(db, manifest_path, output_dir)
        assert stats["imported"] == 1
        assert stats["skipped_duplicate"] == 0
        async with async_session() as db:
            rows = (await db.execute(select(Inspiration))).scalars().all()
            assert len(rows) == 1
            insp = rows[0]
            assert insp.source_type == "scraper"
            assert insp.source_url == note["note_url"]
            assert insp.source_author == "测试博主"
            assert insp.source_platform_id == "spider_xhs:note-1#0"
            assert insp.caption == "正文"
            assert insp.content_hash
            assert insp.file_path.startswith("images/")
            link = (await db.execute(select(InspirationBlogger))).scalar_one_or_none()
            assert link is not None and link.blogger_id == blogger_id
            seen = (await db.execute(select(ScraperSeenURL))).scalars().all()
            assert {row.source_url for row in seen} == {
                note["note_url"],
                note["media_files"][0]["url"],
            }

        # 相同媒体 URL 重导：seen URL 跳过
        async with async_session() as db:
            stats2 = await import_spider_xhs_manifest(db, manifest_path, output_dir)
        assert stats2["imported"] == 0
        assert stats2["skipped_seen"] == 1

        # 另一笔记 URL + 不同媒体 URL 但内容相同：内容哈希去重
        note2 = dict(note)
        note2["note_id"] = "note-2"
        note2["note_url"] = "https://www.xiaohongshu.com/explore/note-2"
        note2["media_files"] = [
            {
                "path": "note-1/image_00.jpg",
                "type": "image",
                "url": "https://cdn/note-2/image_00.jpg",
            }
        ]
        manifest2 = output_dir / "manifest2.json"
        manifest2.write_text(
            json.dumps({"version": 1, "notes": [note2], "errors": []}),
            encoding="utf-8",
        )
        async with async_session() as db:
            stats3 = await import_spider_xhs_manifest(db, manifest2, output_dir)
        assert stats3["imported"] == 0
        assert stats3["skipped_duplicate"] == 1

    async def test_import_rejects_path_escape_and_invalid_media(
        self, client, tmp_path
    ):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        (tmp_path / "outside.jpg").write_bytes(_jpeg_bytes())
        (output_dir / "bad.jpg").write_bytes(b"not image")
        manifest_path = output_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps({
                "version": 1,
                "notes": [{
                    "note_id": "n1",
                    "note_url": "https://www.xiaohongshu.com/explore/n1",
                    "media_files": [
                        {"path": "../outside.jpg", "type": "image", "url": "u1"},
                        {"path": "bad.jpg", "type": "image", "url": "u2"},
                    ],
                }],
                "errors": [],
            }),
            encoding="utf-8",
        )
        async with async_session() as db:
            stats = await import_spider_xhs_manifest(db, manifest_path, output_dir)
        assert stats["imported"] == 0
        assert stats["failed"] == 2
        assert any("越界" in str(item.get("error")) for item in stats["errors"])
        # 有失败媒体时不登记笔记 URL，保留下次重试机会
        async with async_session() as db:
            seen = (await db.execute(select(ScraperSeenURL))).scalars().all()
            assert seen == []

    async def test_import_video_media(self, client, tmp_path, monkeypatch):
        async def _no_thumb(*_args, **_kwargs):
            return None

        monkeypatch.setattr(file_service, "generate_thumbnail", _no_thumb)
        output_dir = tmp_path / "out"
        media_dir = output_dir / "v1"
        media_dir.mkdir(parents=True)
        (media_dir / "video.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 128)
        manifest_path = output_dir / "manifest.json"
        note_url = "https://www.xiaohongshu.com/explore/v1"
        manifest_path.write_text(
            json.dumps({
                "version": 1,
                "notes": [{
                    "note_id": "v1",
                    "note_url": note_url,
                    "nickname": "视频博主",
                    "media_files": [{
                        "path": "v1/video.mp4",
                        "type": "video",
                        "url": "https://cdn/v1.mp4",
                    }],
                }],
                "errors": [],
            }),
            encoding="utf-8",
        )
        async with async_session() as db:
            stats = await import_spider_xhs_manifest(db, manifest_path, output_dir)
        assert stats["imported"] == 1
        async with async_session() as db:
            insp = (await db.execute(select(Inspiration))).scalar_one()
            assert insp.media_type == "video"
            assert insp.file_path.startswith("videos/")
            assert insp.thumbnail_path is None
            seen = {row.source_url for row in (await db.execute(select(ScraperSeenURL))).scalars().all()}
            assert seen == {note_url, "https://cdn/v1.mp4"}

    async def test_import_rejects_oversized_media(
        self, client, tmp_path, monkeypatch
    ):
        raw = os.urandom(1300 * 1300 * 3)
        buf = io.BytesIO()
        Image.frombytes("RGB", (1300, 1300), raw).save(buf, format="JPEG", quality=95)
        assert len(buf.getvalue()) > 1024 * 1024
        output_dir = tmp_path / "out"
        media_dir = output_dir / "big"
        media_dir.mkdir(parents=True)
        (media_dir / "image_00.jpg").write_bytes(buf.getvalue())
        manifest_path = output_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps({
                "version": 1,
                "notes": [{
                    "note_id": "big",
                    "note_url": "https://www.xiaohongshu.com/explore/big",
                    "media_files": [{
                        "path": "big/image_00.jpg",
                        "type": "image",
                        "url": "https://cdn/big.jpg",
                    }],
                }],
            }),
            encoding="utf-8",
        )
        monkeypatch.setattr(settings, "max_image_upload_mb", 1)
        async with async_session() as db:
            stats = await import_spider_xhs_manifest(db, manifest_path, output_dir)
        assert stats["imported"] == 0
        assert stats["failed"] == 1
        assert any("超过大小上限" in str(item.get("error")) for item in stats["errors"])
        assert not [p for p in settings.images_dir.rglob("*") if p.is_file()]

    async def test_import_partial_failure_keeps_note_url_unseen(
        self, client, tmp_path
    ):
        output_dir = tmp_path / "out"
        media_dir = output_dir / "n1"
        media_dir.mkdir(parents=True)
        (media_dir / "ok.jpg").write_bytes(_jpeg_bytes())
        (media_dir / "bad.jpg").write_bytes(b"not image")
        manifest_path = output_dir / "manifest.json"
        note_url = "https://www.xiaohongshu.com/explore/n1"
        manifest_path.write_text(
            json.dumps({
                "version": 1,
                "notes": [{
                    "note_id": "n1",
                    "note_url": note_url,
                    "media_files": [
                        {"path": "n1/ok.jpg", "type": "image", "url": "https://cdn/ok.jpg"},
                        {"path": "n1/bad.jpg", "type": "image", "url": "https://cdn/bad.jpg"},
                    ],
                }],
            }),
            encoding="utf-8",
        )
        progress: list[tuple[int, int]] = []
        async with async_session() as db:
            stats = await import_spider_xhs_manifest(
                db,
                manifest_path,
                output_dir,
                on_progress=lambda done, total: progress.append((done, total)),
            )
        assert stats["imported"] == 1
        assert stats["failed"] == 1
        assert progress == [(1, 2), (2, 2)]
        async with async_session() as db:
            seen = {
                row.source_url
                for row in (await db.execute(select(ScraperSeenURL))).scalars().all()
            }
        assert seen == {"https://cdn/ok.jpg"}
        assert note_url not in seen

        # 重试：成功媒体按 seen 跳过，失败媒体继续重试，笔记 URL 仍不登记
        async with async_session() as db:
            stats2 = await import_spider_xhs_manifest(db, manifest_path, output_dir)
        assert stats2["imported"] == 0
        assert stats2["skipped_seen"] == 1
        assert stats2["failed"] == 1
        async with async_session() as db:
            seen2 = {
                row.source_url
                for row in (await db.execute(select(ScraperSeenURL))).scalars().all()
            }
        assert note_url not in seen2

    async def test_import_invalid_manifest_raises(self, client, tmp_path):
        output_dir = tmp_path / "out"
        output_dir.mkdir()
        manifest_path = output_dir / "manifest.json"
        manifest_path.write_text("%%% not-json %%%", encoding="utf-8")
        async with async_session() as db:
            with pytest.raises(ValueError, match="读取 Spider_XHS manifest 失败"):
                await import_spider_xhs_manifest(db, manifest_path, output_dir)

    async def test_import_duplicate_media_url_within_batch_skips(
        self, client, tmp_path
    ):
        output_dir = tmp_path / "out"
        media_dir = output_dir / "n1"
        media_dir.mkdir(parents=True)
        (media_dir / "a.jpg").write_bytes(_jpeg_bytes((10, 20, 30)))
        (media_dir / "b.jpg").write_bytes(_jpeg_bytes((40, 50, 60)))
        manifest_path = output_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps({
                "version": 1,
                "notes": [{
                    "note_id": "n1",
                    "note_url": "https://www.xiaohongshu.com/explore/n1",
                    "media_files": [
                        {"path": "n1/a.jpg", "type": "image", "url": "https://cdn/same.jpg"},
                        {"path": "n1/b.jpg", "type": "image", "url": "https://cdn/same.jpg"},
                    ],
                }],
            }),
            encoding="utf-8",
        )
        async with async_session() as db:
            stats = await import_spider_xhs_manifest(db, manifest_path, output_dir)
        assert stats["imported"] == 1
        assert stats["skipped_seen"] == 1


class TestTaskRunnerAndRouter:
    async def test_execute_task_imports_bridge_manifest(
        self, client, tmp_path, monkeypatch
    ):
        cookie_file = xb.cookie_file_path()
        cookie_file.parent.mkdir(parents=True, exist_ok=True)
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            xb, "spider_xhs_status", lambda: {"available": True, "reasons": []}
        )

        async def _fake_run_bridge(task_id: int, payload: dict) -> xb.BridgeResult:
            out_dir = xb.bridge_output_dir(task_id)
            (out_dir / "n1").mkdir(parents=True, exist_ok=True)
            (out_dir / "n1" / "image_00.jpg").write_bytes(_jpeg_bytes())
            manifest = {
                "version": 1,
                "mode": "note",
                "notes": [{
                    "note_id": "n1",
                    "note_url": "https://www.xiaohongshu.com/explore/n1",
                    "nickname": "博主",
                    "user_id": "",
                    "media_files": [
                        {
                            "path": "n1/image_00.jpg",
                            "type": "image",
                            "url": "https://cdn/n1/image.jpg",
                        }
                    ],
                }],
                "errors": [],
            }
            manifest_path = out_dir / "manifest.json"
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
            )
            return xb.BridgeResult(
                returncode=0,
                manifest_path=manifest_path,
                output_dir=out_dir,
                log_path=xb.bridge_log_path(task_id),
            )

        monkeypatch.setattr(xb, "run_bridge", _fake_run_bridge)
        async with async_session() as db:
            task = await xf.create_spider_xhs_fetch_task(
                db, {"mode": "note", "url": "https://www.xiaohongshu.com/explore/n1"}
            )
            await xf.execute_spider_xhs_fetch(db, task)
            await db.refresh(task)
        assert task.total == 1
        assert task.done == 1
        assert task.progress == 100
        assert task.result["imported"] == 1
        assert task.result["notes_found"] == 1
        assert task.result["failed"] == 0
        assert task.result["batch_id"] == f"spider-xhs-{task.id}"
        assert Path(task.result["batch_file"]).is_file()

    async def test_execute_comments_task_returns_bounded_preview(
        self, client, monkeypatch
    ):
        cookie_file = xb.cookie_file_path()
        cookie_file.parent.mkdir(parents=True, exist_ok=True)
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            xb, "spider_xhs_status", lambda: {"available": True, "reasons": []}
        )
        comments = [{"id": str(i), "content": f"评论 {i}"} for i in range(60)]

        async def _fake_run_bridge(task_id: int, payload: dict) -> xb.BridgeResult:
            out_dir = xb.bridge_output_dir(task_id)
            out_dir.mkdir(parents=True, exist_ok=True)
            manifest = {
                "version": 1,
                "mode": "comments",
                "notes": [],
                "comments": comments,
                "errors": [],
            }
            manifest_path = out_dir / "manifest.json"
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
            )
            return xb.BridgeResult(
                returncode=0,
                manifest_path=manifest_path,
                output_dir=out_dir,
                log_path=xb.bridge_log_path(task_id),
            )

        monkeypatch.setattr(xb, "run_bridge", _fake_run_bridge)
        async with async_session() as db:
            task = await xf.create_spider_xhs_fetch_task(
                db, {"mode": "comments", "url": "https://www.xiaohongshu.com/explore/n1"}
            )
            await xf.execute_spider_xhs_fetch(db, task)
            await db.refresh(task)
        assert task.result["comments_count"] == 60
        assert len(task.result["comments"]) == 50
        assert task.result["comments_truncated"] is True
        assert task.result["imported"] == 0

    async def test_create_rejects_concurrent_xhs_tasks(self, client):
        async with async_session() as db:
            first = await xf.create_spider_xhs_fetch_task(
                db, {"mode": "search", "query": "穿搭"}
            )
        async with async_session() as db:
            with pytest.raises(xf.SpiderXhsTaskConflict) as exc:
                await xf.create_spider_xhs_fetch_task(
                    db, {"mode": "search", "query": "通勤"}
                )
        assert first.id > 0
        assert "Spider_XHS 采集任务" in str(exc.value)

    async def test_create_rejects_when_scraper_task_active(self, client):
        async with async_session() as db:
            db.add(ScraperTask(platform="xiaohongshu", status="running", config="{}"))
            await db.commit()
        async with async_session() as db:
            with pytest.raises(xf.SpiderXhsTaskConflict) as exc:
                await xf.create_spider_xhs_fetch_task(
                    db, {"mode": "search", "query": "穿搭"}
                )
        assert "小红书采集任务" in str(exc.value)

    async def test_create_rejects_when_follow_sync_active(self, client):
        async with async_session() as db:
            db.add(
                TaskQueue(
                    type="xhs_follow_sync",
                    status="pending",
                    progress=0,
                    total=0,
                    done=0,
                    result={},
                )
            )
            await db.commit()
        async with async_session() as db:
            with pytest.raises(xf.SpiderXhsTaskConflict) as exc:
                await xf.create_spider_xhs_fetch_task(
                    db, {"mode": "search", "query": "穿搭"}
                )
        assert "关注同步" in str(exc.value)

    async def test_execute_comments_invalid_manifest_fails(self, client, monkeypatch):
        cookie_file = xb.cookie_file_path()
        cookie_file.parent.mkdir(parents=True, exist_ok=True)
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            xb, "spider_xhs_status", lambda: {"available": True, "reasons": []}
        )

        async def _fake_run_bridge(task_id: int, payload: dict) -> xb.BridgeResult:
            out_dir = xb.bridge_output_dir(task_id)
            out_dir.mkdir(parents=True, exist_ok=True)
            manifest_path = out_dir / "manifest.json"
            manifest_path.write_text(
                json.dumps({"notes": [], "comments": {"bad": True}}),
                encoding="utf-8",
            )
            return xb.BridgeResult(
                returncode=0,
                manifest_path=manifest_path,
                output_dir=out_dir,
                log_path=xb.bridge_log_path(task_id),
            )

        monkeypatch.setattr(xb, "run_bridge", _fake_run_bridge)
        async with async_session() as db:
            task = await xf.create_spider_xhs_fetch_task(
                db,
                {"mode": "comments", "url": "https://www.xiaohongshu.com/explore/n1"},
            )
            with pytest.raises(PermanentTaskError) as exc:
                await xf.execute_spider_xhs_fetch(db, task)
        assert "评论结果格式异常" in str(exc.value)

    async def test_execute_timeout_maps_to_recoverable(self, client, monkeypatch):
        cookie_file = xb.cookie_file_path()
        cookie_file.parent.mkdir(parents=True, exist_ok=True)
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            xb, "spider_xhs_status", lambda: {"available": True, "reasons": []}
        )

        async def _timeout(_task_id: int, _payload: dict):
            raise xb.SpiderXhsTimeoutError("执行超时")

        monkeypatch.setattr(xb, "run_bridge", _timeout)
        async with async_session() as db:
            task = await xf.create_spider_xhs_fetch_task(
                db, {"mode": "note", "url": "https://www.xiaohongshu.com/explore/n1"}
            )
            with pytest.raises(RecoverableTaskError):
                await xf.execute_spider_xhs_fetch(db, task)

    async def test_execute_bridge_error_maps_to_permanent(self, client, monkeypatch):
        cookie_file = xb.cookie_file_path()
        cookie_file.parent.mkdir(parents=True, exist_ok=True)
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            xb, "spider_xhs_status", lambda: {"available": True, "reasons": []}
        )

        async def _bridge_error(_task_id: int, _payload: dict):
            raise xb.SpiderXhsBridgeError("桥接失败")

        monkeypatch.setattr(xb, "run_bridge", _bridge_error)
        async with async_session() as db:
            task = await xf.create_spider_xhs_fetch_task(
                db, {"mode": "note", "url": "https://www.xiaohongshu.com/explore/n1"}
            )
            with pytest.raises(PermanentTaskError):
                await xf.execute_spider_xhs_fetch(db, task)

    async def test_execute_missing_manifest_maps_to_permanent(
        self, client, tmp_path, monkeypatch
    ):
        cookie_file = xb.cookie_file_path()
        cookie_file.parent.mkdir(parents=True, exist_ok=True)
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            xb, "spider_xhs_status", lambda: {"available": True, "reasons": []}
        )

        async def _fake_run_bridge(task_id: int, _payload: dict) -> xb.BridgeResult:
            out_dir = xb.bridge_output_dir(task_id)
            return xb.BridgeResult(
                returncode=0,
                manifest_path=out_dir / "missing.json",
                output_dir=out_dir,
                log_path=xb.bridge_log_path(task_id),
            )

        monkeypatch.setattr(xb, "run_bridge", _fake_run_bridge)
        async with async_session() as db:
            task = await xf.create_spider_xhs_fetch_task(
                db, {"mode": "note", "url": "https://www.xiaohongshu.com/explore/n1"}
            )
            with pytest.raises(PermanentTaskError, match="manifest"):
                await xf.execute_spider_xhs_fetch(db, task)

    async def test_execute_cancelled_task_returns_without_bridge(
        self, client, monkeypatch
    ):
        cookie_file = xb.cookie_file_path()
        cookie_file.parent.mkdir(parents=True, exist_ok=True)
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            xb, "spider_xhs_status", lambda: {"available": True, "reasons": []}
        )

        async def _should_not_run(*_args, **_kwargs):
            raise AssertionError("已取消任务不应启动桥接子进程")

        monkeypatch.setattr(xb, "run_bridge", _should_not_run)
        async with async_session() as db:
            task = await xf.create_spider_xhs_fetch_task(
                db, {"mode": "search", "query": "穿搭"}
            )
            task.status = "cancelled"
            await db.commit()
            await xf.execute_spider_xhs_fetch(db, task)
            await db.refresh(task)
        assert task.status == "cancelled"

    async def test_execute_zero_notes_with_errors_fails(self, client, monkeypatch):
        cookie_file = xb.cookie_file_path()
        cookie_file.parent.mkdir(parents=True, exist_ok=True)
        cookie_file.write_text(
            json.dumps([{"name": "web_session", "value": "s1"}]),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            xb, "spider_xhs_status", lambda: {"available": True, "reasons": []}
        )

        async def _fake_run_bridge(task_id: int, payload: dict) -> xb.BridgeResult:
            out_dir = xb.bridge_output_dir(task_id)
            out_dir.mkdir(parents=True, exist_ok=True)
            manifest_path = out_dir / "manifest.json"
            manifest_path.write_text(
                json.dumps({
                    "notes": [],
                    "errors": [{"url": "https://x", "error": "笔记不存在"}],
                }),
                encoding="utf-8",
            )
            return xb.BridgeResult(
                returncode=0,
                manifest_path=manifest_path,
                output_dir=out_dir,
                log_path=xb.bridge_log_path(task_id),
            )

        monkeypatch.setattr(xb, "run_bridge", _fake_run_bridge)
        async with async_session() as db:
            task = await xf.create_spider_xhs_fetch_task(
                db, {"mode": "note", "url": "https://www.xiaohongshu.com/explore/n1"}
            )
            with pytest.raises(PermanentTaskError) as exc:
                await xf.execute_spider_xhs_fetch(db, task)
        assert "未获取到任何笔记" in str(exc.value)

    async def test_execute_task_fails_fast_when_not_ready(self, client, monkeypatch):
        monkeypatch.setattr(
            xb,
            "spider_xhs_status",
            lambda: {"available": False, "reasons": ["未找到 Spider_XHS 外部仓库目录"]},
        )
        async with async_session() as db:
            task = await xf.create_spider_xhs_fetch_task(db, {"mode": "search", "query": "x"})
            with pytest.raises(PermanentTaskError) as exc:
                await xf.execute_spider_xhs_fetch(db, task)
        assert "Spider_XHS 未就绪" in str(exc.value)

    async def test_router_status_and_fetch_validation(self, client):
        status_resp = client.get("/api/spider-xhs/status")
        assert status_resp.status_code == 200
        assert "available" in status_resp.json()

        bad = client.post("/api/spider-xhs/fetch", json={"mode": "search"})
        assert bad.status_code == 422
        bad_url = client.post("/api/spider-xhs/fetch", json={"mode": "note"})
        assert bad_url.status_code == 422
        ok = client.post(
            "/api/spider-xhs/fetch",
            json={"mode": "search", "query": "穿搭", "limit": 5},
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["task_id"] > 0
        assert body["status"] == "pending"
        async with async_session() as db:
            task = await db.get(TaskQueue, body["task_id"])
            assert task is not None and task.type == "spider_xhs_fetch"
        # 已有进行中的 Spider_XHS 任务时再次创建应被 409 拦截
        conflict = client.post(
            "/api/spider-xhs/fetch",
            json={"mode": "search", "query": "通勤", "limit": 5},
        )
        assert conflict.status_code == 409
        assert "Spider_XHS" in conflict.json()["detail"]

    async def test_router_validation_bounds_and_status_shape(self, client):
        status = client.get("/api/spider-xhs/status").json()
        assert {
            "available",
            "reasons",
            "cookie_ok",
            "node_ok",
            "warnings",
        } <= set(status)

        invalid_payloads = [
            {"mode": "search", "query": "   "},
            {"mode": "comments"},
            {"mode": "search", "query": "穿搭", "limit": 201},
            {"mode": "search", "query": "穿搭", "sort_type": 5},
            {"mode": "search", "query": "穿搭", "note_type": 3},
        ]
        for payload in invalid_payloads:
            response = client.post("/api/spider-xhs/fetch", json=payload)
            assert response.status_code == 422, payload
