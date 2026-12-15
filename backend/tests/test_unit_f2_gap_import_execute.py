"""f2 导入执行编排层补测（``app/services/task_runners/f2_import.py``）。

覆盖执行器里几条容易漏掉的短路分支：
- ``fetch=false`` + ``collect_ids``：不下载，只入库勾选收藏夹里已下载的作品；
- 「我的喜欢」下载完被取消：立即收尾，不做扫描入库；
- 按选中收藏夹下载完被取消：同样立即收尾，不再扫描。

不启动真实 f2 子进程、不触网；下载/扫描全部打桩。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.config import settings
from app.database import async_session
from app.models.task import TaskQueue
from app.services import task_runner
from app.services.task_runners import f2_import as runner
from f2_patch import patch_f2


def _write_jpeg(path: Path, color: str = "red") -> None:
    """写一张最小真实 JPEG（入库会做格式校验，不能只写占位字节）。"""
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), color).save(path, "JPEG")


def _patch_f2_roots(monkeypatch, tmp_path: Path) -> tuple[Path, Path, Path]:
    """把 f2 工作目录、下载根与两个「我的列表」产物根都指到 tmp_path。"""
    f2_dir = tmp_path / "f2proj"
    f2_dir.mkdir(parents=True, exist_ok=True)
    like_root = tmp_path / "like"
    collect_root = tmp_path / "collection"
    like_root.mkdir(exist_ok=True)
    collect_root.mkdir(exist_ok=True)
    patch_f2(monkeypatch, "DEFAULT_F2_DIR", f2_dir)
    patch_f2(monkeypatch, "DEFAULT_F2_ROOT", f2_dir / "Download" / "douyin" / "post")
    patch_f2(monkeypatch, "DEFAULT_F2_LIKE_ROOT", like_root)
    patch_f2(monkeypatch, "DEFAULT_F2_COLLECT_ROOT", collect_root)
    patch_f2(monkeypatch, "f2_available", lambda: True)
    patch_f2(monkeypatch, "load_f2_authors", lambda _dir: [])
    patch_f2(monkeypatch, "load_douyin_bloggers", lambda: {})
    return f2_dir, like_root, collect_root


def _write_folder_map(root: Path, folders: dict[str, dict[str, Any]]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "_collect_folders.json").write_text(
        json.dumps(
            {"version": 1, "updated_at": "2026-09-01 00:00:00", "folders": folders},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


async def _cancelled_status(_db: Any, _task_id: Any) -> str:
    return "cancelled"


async def test_fetch_false_with_collect_ids_scopes_import_without_download(
    client, tmp_path, monkeypatch
):
    """fetch=false + collect_ids：不下载，但入库范围仍按勾选的收藏夹收窄。"""
    _f2_dir, _like_root, collect_root = _patch_f2_roots(monkeypatch, tmp_path)
    author_dir = collect_root / "我的账号"
    selected = "7000000000000000001"
    unselected = "7000000000000000002"
    _write_jpeg(author_dir / f"作者A_2026-09-01 10-00-00_穿搭#jk_{selected}_image_1.jpg")
    _write_jpeg(
        author_dir / f"作者B_2026-09-01 10-00-00_股票_{unselected}_image_1.jpg", "blue"
    )
    _write_folder_map(author_dir, {"111": {"name": "秘书OL", "aweme_ids": [selected]}})

    async with async_session() as db:
        task = await task_runner.create_f2_import_task(
            db,
            fetch=False,
            fetch_mode="collection",
            collect_ids=["111"],
            make_thumbnails=False,
            register_bloggers=False,
        )
        task_id = task.id
        await task_runner.execute_f2_import(db, task)

    async with async_session() as db:
        stored = await db.get(TaskQueue, task_id)
        assert stored.result["plan"]["scoped_out"] == 1
        assert stored.result["plan"]["files"] == 1
        assert stored.result["import"]["imported"] == 1
        assert stored.result["fetch"]["mode"] == "collection"
        # 未勾选夹里的作品被范围过滤挡掉，结果里留痕
        assert any("未勾选的收藏夹跳过 1 个文件" in n for n in stored.result["notices"])


async def test_like_fetch_cancelled_after_download_skips_scan_and_import(
    client, tmp_path, monkeypatch
):
    """「我的喜欢」下载完即被取消：立即收尾（status=cancelled），不再扫描重活。"""
    _f2_dir, like_root, _collect_root = _patch_f2_roots(monkeypatch, tmp_path)
    _write_jpeg(
        like_root / "我的账号" / "不养羊_2026-09-14 10-31-14_下一站再见吧#jk_image_1.jpg"
    )
    patch_f2(
        monkeypatch,
        "run_fetch_likes",
        lambda *a, **k: {
            "total": 1,
            "ok": 1,
            "failed": 0,
            "results": [{"nickname": "我的喜欢", "rc": 0, "cmd": "f2 dy -M like"}],
        },
    )
    monkeypatch.setattr(
        settings, "f2_like_user", "https://www.douyin.com/user/MS4wLjABAAAAme"
    )
    monkeypatch.setattr(runner, "_current_status", _cancelled_status)
    # 跨模式重复合并本身会扫 like/collection 目录（下载后、扫描前），这里打桩掉，
    # 让「取消后不得进入扫描入库阶段」的断言只针对入库前的 scan_directory。
    patch_f2(
        monkeypatch,
        "merge_personal_duplicates",
        lambda: {"linked": 0, "conflict": 0, "failed": 0, "saved_bytes": 0, "samples": []},
    )
    patch_f2(
        monkeypatch,
        "scan_directory",
        lambda _root: pytest.fail("下载被取消后不应再扫描目录"),
    )

    async with async_session() as db:
        task = await task_runner.create_f2_import_task(
            db, fetch=True, fetch_mode="like", make_thumbnails=False
        )
        task_id = task.id
        await task_runner.execute_f2_import(db, task)

    async with async_session() as db:
        stored = await db.get(TaskQueue, task_id)
        assert stored.status == "cancelled"
        assert stored.result["fetch"]["ok"] == 1
        assert stored.result["fetch"]["mode"] == "like"
        # 未进入扫描/入库阶段，旧产物字段不应出现
        assert "plan" not in stored.result
        assert "import" not in stored.result


async def test_collect_folder_fetch_cancelled_after_download_skips_scan_and_import(
    client, tmp_path, monkeypatch
):
    """按选中收藏夹下载完即被取消：保留下载产物与进度，但不做扫描入库。"""
    _f2_dir, _like_root, collect_root = _patch_f2_roots(monkeypatch, tmp_path)
    aweme_id = "7670881947199742833"

    def _fake_download(
        f2_dir,
        user,
        collect_ids,
        max_counts=0,
        should_stop=None,
        on_progress=None,
        existing_aweme_ids=None,
        link_from_root=None,
    ):
        root = collect_root / "我的账号"
        _write_jpeg(root / f"作者A_2026-09-14 10-00-00_标题#jk_{aweme_id}_image_1.jpg")
        _write_folder_map(root, {collect_ids[0]: {"name": "秘书OL", "aweme_ids": [aweme_id]}})
        stats = {
            "folders": [
                {"id": collect_ids[0], "name": "秘书OL", "total": 1, "works": 1, "skipped_existing": 0}
            ],
            "works": 1,
            "total_works": 1,
            "stopped": False,
            "missing_folders": [],
            "skipped_existing": 0,
            "skipped_existing_ids": [],
            "skipped_ids_truncated": False,
            "prelinked": 0,
        }
        if on_progress is not None:
            on_progress(stats)
        return stats

    patch_f2(monkeypatch, "download_collect_folders", _fake_download)
    patch_f2(
        monkeypatch,
        "run_fetch_collects",
        lambda *_a, **_k: pytest.fail("选中收藏夹时不该走平铺收藏命令"),
    )
    monkeypatch.setattr(
        settings, "f2_like_user", "https://www.douyin.com/user/MS4wLjABAAAAme"
    )
    monkeypatch.setattr(runner, "_current_status", _cancelled_status)
    patch_f2(
        monkeypatch,
        "merge_personal_duplicates",
        lambda: {"linked": 0, "conflict": 0, "failed": 0, "saved_bytes": 0, "samples": []},
    )
    patch_f2(
        monkeypatch,
        "scan_directory",
        lambda _root: pytest.fail("下载被取消后不应再扫描目录"),
    )

    async with async_session() as db:
        task = await task_runner.create_f2_import_task(
            db,
            fetch=True,
            fetch_mode="collection",
            collect_ids=["7650133299343595322"],
            make_thumbnails=False,
            register_bloggers=False,
        )
        task_id = task.id
        await task_runner.execute_f2_import(db, task)

    async with async_session() as db:
        stored = await db.get(TaskQueue, task_id)
        assert stored.status == "cancelled"
        fetched = stored.result["fetch"]
        assert fetched["collect"]["folders"][0]["name"] == "秘书OL"
        assert fetched["collect"]["works"] == 1
        assert fetched["mode"] == "collection"
        assert "plan" not in stored.result
        assert "import" not in stored.result
