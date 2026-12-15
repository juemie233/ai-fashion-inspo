"""出图路由（`routers/generate.py`）、业务层与云端客户端（Seedream）的边界补测。

覆盖 2026-12 前后出图新功能里「平时不会走到、走到就是 bug」的分支：

- 候选图读取：批次不存在 / 无候选目录 / 非法文件名 / 文件缺失 → 404/400；
  原图、缩略图、坏图回退原图三条路径；
- 入库确认：色情文件名仅在传入时才透传（老客户端保持旧调用形状）；prompt 预览路由；
- `generation_service`：未知档位/非法 kind、参考素材文件缺失、批次不存在、
  空选择、已丢弃批次、非 JSON 参考图、文件不存在跳过、commit 失败回滚、
  导出筛选（until / 未入库）、停滞 running 批次对账、云端建批的参考数/尺寸/预算；
- `seedream_client`：下载重试前取消、已取消错误不重试、外部取消任务正确收尾。

不触碰真实 ComfyUI / 方舟 / 网络；假对象只实现被调用到的方法。
"""

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from PIL import Image

from app.config import settings
from app.database import async_session
from app.models.generation import GenerationRun
from app.models.inspiration import Inspiration
from app.models.task import TaskQueue
from app.routers import generate as gen_rt
from app.schemas.generation import GenerationConfirm, PromptPreviewRequest
from app.services import generation_service, pose_gallery
from app.services import seedream_client as sc
from app.services.seedream_client import SeedreamClient, SeedreamError
from app.utils.time import utcnow


def _png_bytes(color="beige", size=(32, 32)) -> bytes:
    from io import BytesIO

    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


async def _make_run(db, **overrides) -> int:
    """直接插一条出图批次（绕开 create_run 的参数校验，便于构造异常数据）。"""
    batch_dir_given = "batch_dir" in overrides
    payload = dict(
        kind="t2i",
        status="queued",
        prompt="gap 测试",
        model_key="z_image_int8",
        workflow_name="z_image_t2i",
        workflow_hash="deadbeefdeadbeef",
        batch_dir="",
        total=1,
        done=0,
        failed=0,
    )
    payload.update(overrides)
    run = GenerationRun(**payload)
    db.add(run)
    await db.flush()
    if not batch_dir_given:
        run.batch_dir = f"generated/{run.id}"
    await db.commit()
    return run.id


def _candidate_path(run_dir_rel: str, name: str = "01_seed-1.png") -> Path:
    path = settings.storage_root / run_dir_rel / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_png_bytes())
    return path


# ═══════════════════════════════════════════════════════════════
#  routers/generate.py
# ═══════════════════════════════════════════════════════════════


async def test_get_candidate_404_variants():
    """批次不存在 / 无候选目录 / 候选文件不存在，分别给出可区分 404。"""
    async with async_session() as db:
        with pytest.raises(HTTPException) as miss:
            await gen_rt.get_candidate(999999, "01_seed-1.png", w=0, db=db)
        assert miss.value.status_code == 404
        assert "出图批次不存在" in miss.value.detail

        run_id = await _make_run(db, batch_dir="")
        with pytest.raises(HTTPException) as no_dir:
            await gen_rt.get_candidate(run_id, "01_seed-1.png", w=0, db=db)
        assert no_dir.value.status_code == 404
        assert "还没有候选目录" in no_dir.value.detail

        run2 = await _make_run(db)
        with pytest.raises(HTTPException) as no_file:
            await gen_rt.get_candidate(run2, "01_seed-1.png", w=0, db=db)
        assert no_file.value.status_code == 404
        assert "候选图不存在" in no_file.value.detail


async def test_get_candidate_rejects_path_traversal_and_non_png():
    """文件名白名单：`../`、子目录、非 .png 一律 400（防路径穿越）。"""
    async with async_session() as db:
        run_id = await _make_run(db)
        for bad in ("../01_seed-1.png", "sub/01_seed-1.png", "01_seed-1.jpg", "x"):
            with pytest.raises(HTTPException) as exc:
                await gen_rt.get_candidate(run_id, bad, w=0, db=db)
            assert exc.value.status_code == 400
            assert "非法的文件名" in exc.value.detail


async def test_get_candidate_returns_original_and_thumbnail():
    """w=0 返回原图 PNG；w>0 生成并缓存 JPEG 缩略图。"""
    async with async_session() as db:
        run_id = await _make_run(db)
        run = await db.get(GenerationRun, run_id)
        path = _candidate_path(run.batch_dir)

        original = await gen_rt.get_candidate(run_id, path.name, w=0, db=db)
        assert original.path == path
        assert original.media_type == "image/png"

        thumb = await gen_rt.get_candidate(run_id, path.name, w=64, db=db)
        assert thumb.media_type == "image/jpeg"
        assert str(thumb.path).endswith("01_seed-1_w64.jpg")
        assert thumb.path.exists()


async def test_get_candidate_falls_back_to_original_when_pillow_fails():
    """候选图损坏（缩略图生成失败）：退回原图而不是 500。"""
    async with async_session() as db:
        run_id = await _make_run(db)
        run = await db.get(GenerationRun, run_id)
        broken = settings.storage_root / run.batch_dir / "02_seed-2.png"
        broken.parent.mkdir(parents=True, exist_ok=True)
        broken.write_bytes(b"not-a-png")

        resp = await gen_rt.get_candidate(run_id, broken.name, w=64, db=db)
    assert resp.path == broken
    assert resp.media_type == "image/png"


async def test_confirm_import_route_only_forwards_pornographic_when_present(monkeypatch):
    """入库确认路由：老客户端不传色情文件名时保持旧调用形状；传了才追加参数。"""
    calls: list[dict] = []

    async def _fake_confirm(db, run_id, filenames, **kwargs):
        calls.append({"run_id": run_id, "filenames": list(filenames), **kwargs})
        return {"imported": len(filenames), "skipped": 0}

    monkeypatch.setattr(gen_rt.generation_service, "confirm_import", _fake_confirm)
    async with async_session() as db:
        out_old = await gen_rt.confirm_import(
            1,
            GenerationConfirm(filenames=["01_seed-1.png"]),
            db=db,
        )
        out_new = await gen_rt.confirm_import(
            1,
            GenerationConfirm(
                filenames=["01_seed-1.png"], pornographic_filenames=["01_seed-1.png"]
            ),
            db=db,
        )

    assert out_old["imported"] == 1
    assert "pornographic_filenames" not in calls[0]
    assert calls[1]["pornographic_filenames"] == ["01_seed-1.png"]
    assert out_new["imported"] == 1


async def test_preview_prompt_route_delegates_to_prompt_builder(monkeypatch):
    captured: dict = {}

    async def _fake_build(db, ids):
        captured["ids"] = list(ids)
        return {"positive": "米色针织"}

    monkeypatch.setattr(gen_rt.prompt_builder, "build_prompt", _fake_build)
    async with async_session() as db:
        out = await gen_rt.preview_prompt(
            PromptPreviewRequest(inspiration_ids=["insp-1", "insp-2"]), db=db
        )

    assert out == {"positive": "米色针织"}
    assert captured["ids"] == ["insp-1", "insp-2"]


# ═══════════════════════════════════════════════════════════════
#  generation_service：校验与错误分支
# ═══════════════════════════════════════════════════════════════


async def test_create_run_rejects_unknown_model_and_illegal_kind():
    async with async_session() as db:
        with pytest.raises(HTTPException) as bad_model:
            await generation_service.create_run(
                db, {"prompt": "x", "model_key": "no_such_model"}
            )
        assert bad_model.value.status_code == 400
        assert "未知模型档位" in bad_model.value.detail

        with pytest.raises(HTTPException) as bad_kind:
            await generation_service.create_run(
                db, {"prompt": "x", "model_key": "z_image_int8", "kind": "video"}
            )
        assert bad_kind.value.status_code == 400
        assert "kind 只能是 t2i 或 i2i" in bad_kind.value.detail


async def test_assert_references_exist_rejects_missing_file():
    """参考素材有行但文件不在磁盘：提交前就拦住（避免跑到一半才缺图）。"""
    async with async_session() as db:
        db.add(
            Inspiration(
                id="ref-no-file",
                source_type="douyin",
                file_path="images/gap/not-there.jpg",
                media_type="image",
            )
        )
        await db.commit()

        with pytest.raises(HTTPException) as exc:
            await generation_service._assert_references_exist(db, ["ref-no-file"])
    assert exc.value.status_code == 400
    assert "参考素材文件缺失" in exc.value.detail


async def test_list_candidates_missing_run_returns_404():
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await generation_service.list_candidates(db, 999999)
    assert exc.value.status_code == 404


async def test_confirm_import_missing_run_and_empty_selection():
    async with async_session() as db:
        with pytest.raises(HTTPException) as missing:
            await generation_service.confirm_import(db, 999999, ["01_seed-1.png"])
        assert missing.value.status_code == 404

        run_id = await _make_run(db)
        with pytest.raises(HTTPException) as empty:
            await generation_service.confirm_import(db, run_id, [])
        assert empty.value.status_code == 400
        assert "请至少选择一张图" in empty.value.detail


async def test_confirm_import_rejects_cancelled_run():
    """已取消（候选目录已清）的批次：提前 400，避免逐张 skipped 让用户误以为入库成功。"""
    async with async_session() as db:
        run_id = await _make_run(db, status="cancelled")
        with pytest.raises(HTTPException) as exc:
            await generation_service.confirm_import(db, run_id, ["01_seed-1.png"])
    assert exc.value.status_code == 400
    assert "本批已丢弃" in exc.value.detail


async def test_confirm_import_tolerates_bad_reference_json_and_skips_missing_file():
    """参考图字段不是合法 JSON 时按空参考处理；候选文件缺失计入 skipped 而非报错。"""
    async with async_session() as db:
        run_id = await _make_run(db, reference_ids="not-json")
        run = await db.get(GenerationRun, run_id)
        _candidate_path(run.batch_dir, "01_seed-1.png")

        out = await generation_service.confirm_import(
            db, run_id, ["01_seed-1.png", "02_missing.png"]
        )

    assert out["imported"] == 1
    assert out["skipped"] == 1
    async with async_session() as db:
        rows = (await db.execute(Inspiration.__table__.select())).all()
    assert len(rows) == 1 and rows[0].generation_run_id == run_id


async def test_confirm_import_commit_failure_rolls_back_and_cleans_files(monkeypatch):
    """commit 失败：回滚本轮入库并清理已复制的文件（不留孤儿图）。"""
    async with async_session() as db:
        run_id = await _make_run(db)
        run = await db.get(GenerationRun, run_id)
        _candidate_path(run.batch_dir, "01_seed-1.png")

        async def _boom():
            raise RuntimeError("模拟 commit 失败")

        monkeypatch.setattr(db, "commit", _boom)
        with pytest.raises(RuntimeError):
            await generation_service.confirm_import(db, run_id, ["01_seed-1.png"])

    leftovers = [p for p in settings.images_dir.rglob("*") if p.is_file()]
    assert leftovers == []


async def test_discard_run_missing_returns_404():
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await generation_service.discard_run(db, 999999)
    assert exc.value.status_code == 404


async def test_list_runs_filters_until_and_not_imported():
    """导出/列表筛选：until 右开区间 + has_imported=False（未入库批次）。"""
    async with async_session() as db:
        old_id = await _make_run(
            db, prompt="旧批次", created_at=datetime(2026, 1, 10, 12, 0)
        )
        new_id = await _make_run(db, prompt="新批次")

        only_old = await generation_service.list_runs(
            db, until=datetime(2026, 2, 1)
        )
        assert [item["id"] for item in only_old["items"]] == [old_id]

        not_imported = await generation_service.list_runs(
            db, until=datetime(2030, 1, 1), has_imported=False
        )
        assert {item["id"] for item in not_imported["items"]} == {old_id, new_id}

        # 旧批次入库一张后，has_imported=False 只应剩新批次
        old_run = await db.get(GenerationRun, old_id)
        _candidate_path(old_run.batch_dir, "01_seed-1.png")
        await generation_service.confirm_import(db, old_id, ["01_seed-1.png"])
        after = await generation_service.list_runs(
            db, until=datetime(2030, 1, 1), has_imported=False
        )
        assert [item["id"] for item in after["items"]] == [new_id]


async def test_reconcile_stale_generation_run_marks_failed():
    """running 超过 staleness 阈值：对账收尾为 failed 并写明原因（不永久卡在 running）。"""
    async with async_session() as db:
        task = TaskQueue(type="image_gen", status="running", total=1, done=0)
        db.add(task)
        await db.flush()
        run = GenerationRun(
            kind="t2i",
            status="running",
            prompt="卡住的批次",
            model_key="z_image_int8",
            workflow_name="z_image_t2i",
            workflow_hash="deadbeef",
            batch_dir="generated/stale",
            total=1,
            task_id=task.id,
            updated_at=utcnow() - timedelta(hours=100),
            created_at=utcnow() - timedelta(hours=100),
        )
        db.add(run)
        await db.commit()
        run_id = run.id

        result = await generation_service.reconcile_stale_generation_runs(db)

    assert result == {"reconciled": 1}
    async with async_session() as db:
        row = await db.get(GenerationRun, run_id)
    assert row.status == "failed"
    assert "停滞对账" in row.error


# ── 云端建批（_create_ark_run）直调：参考数 / 尺寸 / 预算 ──


@pytest.fixture
def ark_env(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "ark_enabled", True)
    monkeypatch.setattr(settings, "ark_api_key", "test-key")
    monkeypatch.setattr(settings, "seedream_daily_budget_cny", 0)

    async def _get_pose(_pose_id):
        return {"id": "p1", "name": "站姿", "angle": "正面", "system": "全身单人"}

    async def _no_assert(_db, _ids):
        return None

    monkeypatch.setattr(pose_gallery, "get_pose", _get_pose)
    monkeypatch.setattr(generation_service, "_assert_references_exist", _no_assert)
    return tmp_path


async def test_ark_run_rejects_bad_reference_count(ark_env):
    """云端建批：参考图数量越界（绕过 create_run 前置校验时的兜底）。"""
    spec = generation_service.MODEL_SPECS["seedream_5_0_flash"]
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await generation_service._create_ark_run(
                db,
                {"prompt": "x", "pose_id": "p1"},
                spec,
                "seedream_5_0_flash",
                [],
            )
    assert exc.value.status_code == 400
    assert "1~9 张素材图" in exc.value.detail


async def test_ark_run_rejects_invalid_size(ark_env):
    spec = generation_service.MODEL_SPECS["seedream_5_0_flash"]
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await generation_service._create_ark_run(
                db,
                {"prompt": "x", "pose_id": "p1", "size": "512x512"},
                spec,
                "seedream_5_0_flash",
                ["ref-1"],
            )
    assert exc.value.status_code == 400
    assert "像素" in exc.value.detail or "尺寸" in exc.value.detail


async def test_ark_run_rejects_over_daily_budget(ark_env, monkeypatch):
    """今日已建 1 批后再建（预算 0.12）：建批阶段拦下 400，不消耗云端额度。"""
    monkeypatch.setattr(settings, "seedream_daily_budget_cny", 0.12)
    spec = generation_service.MODEL_SPECS["seedream_5_0_flash"]
    async with async_session() as db:
        db.add(
            GenerationRun(
                kind="i2i",
                status="done",
                prompt="已用预算",
                model_key="seedream_5_0_flash",
                workflow_name="ark_seedream",
                workflow_hash="ark:x",
                batch_dir="generated/0",
                total=1,
            )
        )
        await db.commit()

        with pytest.raises(HTTPException) as exc:
            await generation_service._create_ark_run(
                db,
                {"prompt": "x", "pose_id": "p1", "size": "1536x2048"},
                spec,
                "seedream_5_0_flash",
                ["ref-1"],
            )
    assert exc.value.status_code == 400
    assert "预算不足" in exc.value.detail


# ═══════════════════════════════════════════════════════════════
#  seedream_client：取消语义
# ═══════════════════════════════════════════════════════════════


class _NoGetClient:
    """假 httpx 客户端：一被调用就失败，用来证明取消时不会发请求。"""

    def __init__(self):
        self.get_calls = 0

    async def get(self, *_args, **_kwargs):
        self.get_calls += 1
        raise AssertionError("不应发起下载请求")

    async def aclose(self):
        return None


async def test_download_with_retry_cancel_before_first_attempt():
    """下载前已取消：直接抛永久取消错误，不发起任何 GET。"""
    fake = _NoGetClient()
    client = SeedreamClient("key", client=fake)

    async def _cancelled() -> bool:
        return True

    with pytest.raises(SeedreamError) as exc:
        await client._download_with_retry("https://x/img.png", _cancelled)
    assert exc.value.code == "cancelled"
    assert not exc.value.retryable
    assert fake.get_calls == 0


async def test_download_with_retry_does_not_retry_cancelled_error(monkeypatch):
    """下载阶段抛出的 cancelled 错误不重试（直接向上抛）。"""
    client = SeedreamClient("key", client=_NoGetClient())
    calls = {"n": 0}

    async def _cancelled_download(_url, should_cancel=None):
        calls["n"] += 1
        raise SeedreamError("已取消", retryable=False, code="cancelled")

    monkeypatch.setattr(client, "_download", _cancelled_download)

    with pytest.raises(SeedreamError) as exc:
        await client._download_with_retry("https://x/img.png", None)
    assert exc.value.code == "cancelled"
    assert calls["n"] == 1


async def test_await_cancellable_propagates_external_cancellation(monkeypatch):
    """外部取消等待中的请求：取消内部任务、向上抛 CancelledError（不吞掉）。"""
    client = SeedreamClient("key", client=_NoGetClient())
    started = asyncio.Event()

    async def _blocking_wait(_fs, timeout=None):
        started.set()
        await asyncio.Event().wait()  # 直到被外部 cancel

    async def _slow_request():
        await asyncio.Event().wait()

    async def _not_cancelled() -> bool:
        return False

    monkeypatch.setattr(sc.asyncio, "wait", _blocking_wait)
    task = asyncio.create_task(client._await_cancellable(_slow_request(), _not_cancelled))
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
