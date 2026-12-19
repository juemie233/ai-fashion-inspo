"""Spider_XHS 外部采集桥接（方案 A）单元测试。

覆盖：
- 桥接脚本的 Cookie 解析、笔记归一化、refs 提取、note/search 模式主流程；
- 外部环境探测与命令构造（不启动真实 Spider_XHS）；
- manifest 入库：图片/视频校验、内容哈希去重、seen URL 去重、博主关联、路径越界；
- 任务执行器与路由。
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from sqlalchemy import select

from app.database import async_session
from app.models.inspiration import Inspiration
from app.models.person import Blogger, InspirationBlogger
from app.models.scraper import ScraperSeenURL, ScraperTask
from app.models.task import TaskQueue
from app.services.spider_xhs import bridge as xb
from app.services.spider_xhs.importer import import_spider_xhs_manifest
from app.services.task_runners import spider_xhs_fetch as xf
from app.services.task_runners.common import PermanentTaskError
from scripts import spider_xhs_bridge as sb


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

    def test_load_manifest_validates_shape(self, tmp_path):
        good = tmp_path / "good.json"
        good.write_text(json.dumps({"notes": []}), encoding="utf-8")
        assert xb.load_manifest(good) == {"notes": []}
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps({"notes": "x"}), encoding="utf-8")
        with pytest.raises(xb.SpiderXhsBridgeError):
            xb.load_manifest(bad)


class TestImporter:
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
