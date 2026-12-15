"""f2 导入链路的辅助模块补测：哈希缓存、视频缩略图、进度观察器、个人列表助手。

覆盖 ``app/services/f2/hash_cache.py``、``video_thumbnail.py``、
``app/services/task_runners/f2_progress.py``、``f2_personal.py`` 的边界/异常分支：
缓存失效与落盘失败降级、ffmpeg 失败、子进程日志与短进度落库失败、收藏夹清单
损坏/缺字段、sid_guard 过期时间解析、并发建合集竞态回退。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from app import logging_config
from app.database import async_session
from app.models.collection import Collection
from app.models.task import TaskQueue
from app.services import collection_service
from app.services import f2 as f2_app
from app.services.f2 import hash_cache as hc
from app.services.f2 import video_thumbnail as vt
from app.services.task_runners import f2_personal as f2p
from app.services.task_runners import f2_progress as fp


# ═══════════════════════════════════════════════════════════════
#  HashCache：缺文件 / 查询接口 / 落盘失败 / 结果收尾
# ═══════════════════════════════════════════════════════════════


def test_hash_cache_get_contains_and_default(tmp_path):
    """未命中返回默认值；算过哈希后 ``in`` 与 ``get`` 都能命中（含 pending 行）。"""
    path = tmp_path / "a.bin"
    path.write_bytes(b"hello")
    cache = hc.HashCache(tmp_path / "h.db")
    try:
        assert path not in cache
        assert cache.get(path) is None
        assert cache.get(path, "fallback") == "fallback"

        digest = cache.digest(path)
        assert digest == hc.sha256_file(path)
        assert path in cache
        assert cache.get(path) == digest
        assert cache.stats()["computed"] == 1
        assert cache.stats()["miss"] == 1
    finally:
        cache.close()


def test_hash_cache_missing_file_is_treated_as_miss(tmp_path):
    """文件被删除/不可读：视为未命中返回默认值，不抛 OSError。"""
    cache = hc.HashCache(tmp_path / "h.db")
    try:
        missing = tmp_path / "gone.bin"
        assert cache.get(missing, "fallback") == "fallback"
        assert missing not in cache
        # 已缓存文件随后被删：同样降级为未命中，而不是把旧摘要当有效值
        present = tmp_path / "present.bin"
        present.write_bytes(b"x")
        cache.digest(present)
        present.unlink()
        assert cache.get(present) is None
        assert present not in cache
    finally:
        cache.close()


def test_hash_cache_flush_sqlite_error_recorded_not_raised(tmp_path):
    """写缓存撞 SQLite 错误：只记进 stats.error，不向调用方抛异常。"""

    cache = hc.HashCache(tmp_path / "h.db")
    path = tmp_path / "a.bin"
    path.write_bytes(b"data")
    cache[path] = "deadbeef"

    class _BoomConn:
        def __enter__(self) -> _BoomConn:
            return self

        def __exit__(self, *_exc: Any) -> bool:
            return False

        def executemany(self, *_args: Any, **_kwargs: Any) -> None:
            raise sqlite3.OperationalError("disk I/O error")

        def close(self) -> None:
            pass

    boom = _BoomConn()
    cache._conn = boom  # type: ignore[assignment]
    try:
        assert cache.flush() == 1  # 待写条数照常返回，但错误被兜住
        assert "disk I/O error" in cache.stats()["error"]
        assert cache.flush() == 0  # pending 已清空，不会反复重试
    finally:
        cache.close()


def test_finish_cache_handles_none_and_closes_cache(tmp_path):
    """``_finish_cache``：无缓存返回空 dict；有缓存时落盘、回传统计并关闭连接。"""
    assert hc._finish_cache(None) == {}

    cache = hc.HashCache(tmp_path / "h.db")
    path = tmp_path / "b.bin"
    path.write_bytes(b"content")
    cache.digest(path)

    stats = hc._finish_cache(cache)

    assert stats["computed"] == 1
    assert stats["miss"] == 1
    assert stats["error"] == ""
    assert cache._conn is None  # 已关闭
    # 数据确实落盘：重新打开能命中
    again = hc.HashCache(tmp_path / "h.db")
    try:
        assert again.get(path) == hc.sha256_file(path)
    finally:
        again.close()


# ═══════════════════════════════════════════════════════════════
#  video_thumbnail：ffmpeg 成功 / 异常 / 空产物
# ═══════════════════════════════════════════════════════════════


class _FakeFfmpeg:
    """假的 ``subprocess.run``：记录命令，按需造出/不造出缩略图。"""

    def __init__(self, *, content: bytes | None = b"jpeg-bytes", error: BaseException | None = None):
        self.content = content
        self.error = error
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, cmd: list[str], **kwargs: Any) -> None:
        self.calls.append((cmd, kwargs))
        if self.error is not None:
            raise self.error
        if self.content is not None:
            Path(cmd[-1]).write_bytes(self.content)


def test_video_thumbnail_success_builds_ffmpeg_command_and_returns_relative_path(tmp_path, monkeypatch):
    """成功路径：命令参数固定、产物落在 ``{thumbs_dir}/{today}``、返回相对路径。"""
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake-video")
    fake = _FakeFfmpeg()
    monkeypatch.setattr(vt.subprocess, "run", fake)

    result = vt.extract_video_thumbnail_sync(video, "2026-12", thumbs_dir=tmp_path / "thumbs")

    assert result == "thumbnails/2026-12/thumb_clip.jpg"
    assert (tmp_path / "thumbs" / "2026-12" / "thumb_clip.jpg").read_bytes() == b"jpeg-bytes"
    cmd, kwargs = fake.calls[0]
    assert cmd[:2] == ["ffmpeg", "-y"]
    assert cmd[cmd.index("-i") + 1] == str(video)
    assert cmd[-1] == str(tmp_path / "thumbs" / "2026-12" / "thumb_clip.jpg")
    assert kwargs["timeout"] == 30
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL


def test_video_thumbnail_returns_none_when_ffmpeg_missing(tmp_path, monkeypatch):
    """ffmpeg 未安装/启动失败：返回 None，不向上抛异常（调用方按无缩略图处理）。"""
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake")
    fake = _FakeFfmpeg(error=FileNotFoundError("ffmpeg not found"))
    monkeypatch.setattr(vt.subprocess, "run", fake)

    assert vt.extract_video_thumbnail_sync(video, "2026-12", thumbs_dir=tmp_path / "thumbs") is None
    assert len(fake.calls) == 1


def test_video_thumbnail_returns_none_when_output_empty(tmp_path, monkeypatch):
    """ffmpeg 退出但产物为空（0 字节或未生成）：返回 None，不把空文件当缩略图。"""
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake")
    empty = _FakeFfmpeg(content=b"")
    monkeypatch.setattr(vt.subprocess, "run", empty)
    assert vt.extract_video_thumbnail_sync(video, "2026-12", thumbs_dir=tmp_path / "thumbs") is None

    missing = _FakeFfmpeg(content=None)
    monkeypatch.setattr(vt.subprocess, "run", missing)
    assert vt.extract_video_thumbnail_sync(video, "2026-12", thumbs_dir=tmp_path / "thumbs") is None


# ═══════════════════════════════════════════════════════════════
#  f2_progress：日志尾巴 / 子进程日志 / 进度观察器
# ═══════════════════════════════════════════════════════════════


def test_tail_lines_handles_missing_empty_and_tail(tmp_path):
    """日志文件缺失/为空/多行：都返回可读文本，不抛异常。"""
    assert fp._tail_lines(tmp_path / "missing.log") == "（读取 f2 输出文件失败）"

    empty = tmp_path / "empty.log"
    empty.write_text("", encoding="utf-8")
    assert fp._tail_lines(empty) == "（无输出）"

    log = tmp_path / "run.log"
    log.write_text("l1\nl2\nl3\nl4\n", encoding="utf-8")
    assert fp._tail_lines(log, count=2) == "l3\nl4"
    assert fp._tail_lines(log) == "l1\nl2\nl3\nl4"


class _FakePopen:
    """假的 ``subprocess.Popen``：往日志文件写固定输出并返回指定退出码。"""

    def __init__(self, cmd, cwd=None, stdout=None, stderr=None, returncode=0, output="out\n"):
        self.cmd = cmd
        self.cwd = cwd
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        stdout.write(output)

    def wait(self) -> int:
        return self.returncode


def _patch_popen(monkeypatch, **kwargs: Any) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def _factory(cmd, cwd=None, stdout=None, stderr=None):
        calls.append({"cmd": cmd, "cwd": cwd, "stdout": stdout, "stderr": stderr})
        return _FakePopen(cmd, cwd=cwd, stdout=stdout, stderr=stderr, **kwargs)

    monkeypatch.setattr(fp.subprocess, "Popen", _factory)
    return calls


def test_run_subprocess_writes_log_and_returns_nonzero(tmp_path, monkeypatch):
    """f2 子进程输出落到独立日志文件（不再直灌 worker 日志），失败时读尾部写 warning。"""
    log_dir = tmp_path / "logs"
    monkeypatch.setattr(logging_config, "LOG_DIR", log_dir)
    calls = _patch_popen(
        monkeypatch, returncode=3, output="first line\nsecond line\nthird line\n"
    )

    rc = fp._run_subprocess(["python", "-m", "f2", "dy"], tmp_path)

    assert rc == 3
    assert len(calls) == 1
    assert calls[0]["cmd"] == ["python", "-m", "f2", "dy"]
    assert calls[0]["cwd"] == str(tmp_path)
    assert calls[0]["stderr"] is subprocess.STDOUT
    logs = list(log_dir.glob("f2-*.log"))
    assert len(logs) == 1
    assert logs[0].read_text(encoding="utf-8") == "first line\nsecond line\nthird line\n"


def test_run_subprocess_success_returns_zero(tmp_path, monkeypatch):
    log_dir = tmp_path / "logs"
    monkeypatch.setattr(logging_config, "LOG_DIR", log_dir)
    _patch_popen(monkeypatch, returncode=0, output="done\n")

    assert fp._run_subprocess(["python", "-m", "f2"], tmp_path) == 0
    logs = list(log_dir.glob("f2-*.log"))
    assert len(logs) == 1 and logs[0].read_text(encoding="utf-8") == "done\n"


def test_watch_download_tolerates_commit_failure(tmp_path, monkeypatch):
    """进度落库抛异常：回滚后继续等下载结果，不能把已完成的下载判成失败。"""
    monkeypatch.setattr(fp, "_WATCH_INTERVAL", 0.01)
    monkeypatch.setattr(f2_app, "download_tree_stats", lambda _root: {"files": 3, "bytes": 15})

    class _FlakyDb:
        def __init__(self) -> None:
            self.commits = 0
            self.rolled_back = 0

        async def commit(self) -> None:
            self.commits += 1
            if self.commits == 1:
                raise RuntimeError("database is locked")

        async def rollback(self) -> None:
            self.rolled_back += 1

    async def _job() -> dict[str, Any]:
        return {"ok": 1}

    task = TaskQueue(id=1, type="f2_import", status="running")
    db = _FlakyDb()

    async def _run() -> tuple[Any, dict[str, Any]]:
        future = asyncio.create_task(_job())
        return await fp._watch_download(
            db,
            task,
            future,
            tmp_path,
            {"files": 2, "bytes": 10},
            {"fetch_mode": "like"},
            lambda _elapsed: 7,
            extra={"author": "某作者"},
            result_extra={"fetch": {"ok": 1}},
        )

    result, stats = asyncio.run(_run())

    assert result == {"ok": 1}
    assert stats == {"files": 3, "bytes": 15}
    # 下载已结束时的最后一次进度落库失败：回滚并吞掉异常，结果照常返回
    assert db.commits == 1
    assert db.rolled_back == 1
    assert task.progress == 7
    progress = task.result["download_progress"]
    assert progress["files"] == 3
    assert progress["added"] == 1
    assert progress["author"] == "某作者"
    assert task.result["fetch"] == {"ok": 1}


def test_watch_download_emits_progress_before_future_finishes(tmp_path, monkeypatch):
    """future 尚未完成时先落一次进度（超时轮询路径），完成后返回最终结果。"""
    monkeypatch.setattr(fp, "_WATCH_INTERVAL", 0.01)
    monkeypatch.setattr(f2_app, "download_tree_stats", lambda _root: {"files": 1, "bytes": 10})

    async def _scenario() -> tuple[Any, dict[str, Any], int, int]:
        gate = asyncio.Event()

        class _Db:
            def __init__(self) -> None:
                self.commits = 0

            async def commit(self) -> None:
                self.commits += 1
                gate.set()

            async def rollback(self) -> None:
                pass

        async def _job() -> dict[str, Any]:
            await gate.wait()
            return {"ok": 2}

        task = TaskQueue(id=2, type="f2_import", status="running")
        db = _Db()
        future = asyncio.create_task(_job())
        result, stats = await fp._watch_download(
            db,
            task,
            future,
            tmp_path,
            {"files": 0, "bytes": 0},
            {"fetch_mode": "like"},
            lambda _elapsed: 5,
        )
        return result, stats, db.commits, task.progress

    result, stats, commits, progress = asyncio.run(_scenario())

    assert result == {"ok": 2}
    assert stats == {"files": 1, "bytes": 10}
    assert commits >= 2
    assert progress == 5


def test_soft_fraction_starts_at_zero_and_approaches_one():
    """软进度比例：0 秒为 0， halftime 为 0.5，永不到 1。"""
    half = fp._SOFT_PROGRESS_HALF_SECONDS
    assert fp._soft_fraction(0) == 0
    assert fp._soft_fraction(half) == pytest.approx(0.5)
    assert fp._soft_fraction(half * 9) == pytest.approx(0.9)
    assert fp._soft_fraction(half * 1000) < 1


# ═══════════════════════════════════════════════════════════════
#  f2_personal：收藏夹清单读取
# ═══════════════════════════════════════════════════════════════


def _write_folder_map(root: Path, folders: dict[str, dict], name: str = "_collect_folders.json") -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"version": 1, "folders": folders}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def test_load_collect_folder_entries_missing_root_returns_empty(tmp_path):
    assert f2p.load_collect_folder_entries(tmp_path / "nope") == {}


def test_load_collect_folder_entries_merges_and_skips_bad_files(tmp_path):
    """多处清单合并：同夹 ID 取并集、空乘员跳过、坏 JSON 文件忽略不影响其它清单。"""
    _write_folder_map(
        tmp_path,
        {
            "1": {"name": "秘书OL", "aweme_ids": ["x"]},
            "2": {"name": "空夹", "aweme_ids": []},
            "3": {"name": "", "aweme_ids": ["y"]},
        },
    )
    # 坏清单：读取失败应记 warning 并跳过，而不是让整次下载失败
    (tmp_path / "坏昵称").mkdir()
    (tmp_path / "坏昵称" / "_collect_folders.json").write_text("{bad json", encoding="utf-8")
    # 同一夹在另一昵称目录下又出现：名字以先读到的为准，ID 取并集去重排序
    _write_folder_map(
        tmp_path / "第二昵称",
        {
            "1": {"name": "秘书OL改名", "aweme_ids": ["z", "x"]},
            "4": {"name": "通勤", "aweme_ids": ["w"]},
        },
    )

    entries = f2p.load_collect_folder_entries(tmp_path)

    assert entries["1"] == {"name": "秘书OL", "aweme_ids": ["x", "z"]}
    assert entries["4"] == {"name": "通勤", "aweme_ids": ["w"]}
    # 空乘员/无名字夹：空乘员清单被跳过；无名字但有作品的夹保留空 name
    assert "2" not in entries
    assert entries["3"] == {"name": "", "aweme_ids": ["y"]}


def test_load_collect_folder_map_groups_by_name_and_skips_unnamed(tmp_path):
    """二级收藏夹视图：按夹名聚合；没名字的夹不进映射（无法建二级）。"""
    _write_folder_map(
        tmp_path,
        {
            "1": {"name": "同款", "aweme_ids": ["a"]},
            "2": {"name": "同款", "aweme_ids": ["b"]},
            "3": {"name": "", "aweme_ids": ["c"]},
        },
    )

    assert f2p.load_collect_folder_map(tmp_path) == {"同款": ["a", "b"]}


# ═══════════════════════════════════════════════════════════════
#  f2_personal：Cookie 配置提取与 sid_guard 过期解析
# ═══════════════════════════════════════════════════════════════


def test_read_f2_config_returns_empty_text_on_read_error(tmp_path, monkeypatch):
    """配置存在但读取失败（权限/占用）：返回空文本并按「读不到」处理，不阻断任务。"""
    conf = tmp_path / "app.yaml"
    conf.write_text("douyin:\n  cookie: x\n", encoding="utf-8")

    def _boom(self: Path, *_args: Any, **_kwargs: Any) -> str:
        raise OSError("permission denied")

    monkeypatch.setattr(Path, "read_text", _boom)

    path, text = f2p._read_f2_config(tmp_path)

    assert path == conf
    assert text == ""


def test_extract_douyin_cookie_handles_block_scalar_quotes_and_next_key():
    """支持 ``>`` 块标量、空行、引号包裹；遇到下一个配置键/顶层键即停止。"""
    block = (
        "douyin:\n"
        "  cookie: >\n"
        "    sessionid=abc;\n"
        "    ttwid=1\n"
        "\n"
        "  naming: '{create}'\n"
        "tiktok:\n"
        "  cookie: tiktok-cookie\n"
    )
    assert f2p._extract_douyin_cookie(block) == "sessionid=abc; ttwid=1"

    single = "douyin:\n  cookie: 'sessionid=quoted'\ntiktok:\n  cookie: other\n"
    assert f2p._extract_douyin_cookie(single) == "sessionid=quoted"

    # 没有 douyin 段：返回空串
    assert f2p._extract_douyin_cookie("tiktok:\n  cookie: t\n") == ""


def test_parse_sid_guard_expiry_missing_guard_returns_error():
    expires, error = f2p._parse_sid_guard_expiry("sessionid=abc; ttwid=1")
    assert expires is None
    assert "sid_guard" in (error or "")


def test_parse_sid_guard_expiry_unparseable_date_falls_back_to_ttl():
    """日期字段坏了就用「创建时间戳 + TTL 秒」兜底，不因格式小瑕疵直接失败。"""
    expires, error = f2p._parse_sid_guard_expiry("sid_guard=abc|1700000000|60|not-a-date")

    assert error is None
    assert expires == datetime.fromtimestamp(1700000060, tz=UTC)


def test_parse_sid_guard_expiry_naive_date_assumed_utc():
    """没有 GMT 时区后缀的日期按 UTC 处理（项目时间口径：naive UTC）。"""
    expires, error = f2p._parse_sid_guard_expiry(
        "sid_guard=abc|1700000000|60|Wed, 01 Jan 2030 00:00:00"
    )

    assert error is None
    assert expires == datetime(2030, 1, 1, tzinfo=UTC)


def test_parse_sid_guard_expiry_malformed_returns_error():
    expires, error = f2p._parse_sid_guard_expiry("sid_guard=abc|notint|also-not|")
    assert expires is None
    assert "格式无法解析" in (error or "")


# ═══════════════════════════════════════════════════════════════
#  f2_personal.ensure_collection：并发竞态与异常回退
# ═══════════════════════════════════════════════════════════════


async def _collection_exists(name: str) -> Collection | None:
    from sqlalchemy import select

    async with async_session() as probe:
        return (await probe.execute(select(Collection).where(Collection.name == name))).scalars().first()


async def test_ensure_collection_recovers_from_integrity_error_race(client, monkeypatch):
    """SELECT 之后、INSERT 之前被别的会话抢先建好：IntegrityError 回退成查询已有。"""

    async def _racing_create(db, **kwargs):
        async with async_session() as other:
            other.add(
                Collection(
                    name=kwargs["name"],
                    position=1,
                    parent_id=kwargs.get("parent_id"),
                    auto_source=kwargs.get("auto_source"),
                )
            )
            await other.commit()
        raise IntegrityError("INSERT INTO collections", {}, Exception("UNIQUE constraint failed"))

    monkeypatch.setattr(collection_service, "create_collection", _racing_create)

    async with async_session() as db:
        collection_id, created = await f2p.ensure_collection(db, "并发建出来的夹", auto_source="douyin")

    existing = await _collection_exists("并发建出来的夹")
    assert created is False
    assert existing is not None
    assert collection_id == existing.id


async def test_ensure_collection_reraises_integrity_error_when_row_missing(client, monkeypatch):
    """IntegrityError 后仍查不到同名夹（非竞态而是真约束冲突）：必须原样抛出。"""

    async def _bad_create(_db, **_kwargs):
        raise IntegrityError("INSERT INTO collections", {}, Exception("NOT NULL constraint failed"))

    monkeypatch.setattr(collection_service, "create_collection", _bad_create)

    async with async_session() as db:
        with pytest.raises(IntegrityError):
            await f2p.ensure_collection(db, "永远建不出的夹")


async def test_ensure_collection_reraises_non_409_http_error(client, monkeypatch):
    """非重名的 400 等业务错误不能被当成竞态吞掉。"""

    async def _bad_create(_db, **_kwargs):
        raise HTTPException(status_code=400, detail="参数非法")

    monkeypatch.setattr(collection_service, "create_collection", _bad_create)

    async with async_session() as db:
        with pytest.raises(HTTPException) as ei:
            await f2p.ensure_collection(db, "参数非法的夹")
    assert ei.value.status_code == 400


async def test_ensure_collection_reraises_409_when_no_existing_row(client, monkeypatch):
    """409 但回查不到同名夹：说明不是重名竞态，原样抛出 409 让调用方看到。"""

    async def _conflict_create(_db, **_kwargs):
        raise HTTPException(status_code=409, detail="合集名称已存在")

    monkeypatch.setattr(collection_service, "create_collection", _conflict_create)

    async with async_session() as db:
        with pytest.raises(HTTPException) as ei:
            await f2p.ensure_collection(db, "查无实体的冲突夹")
    assert ei.value.status_code == 409
