"""出图执行器（`task_runners/image_gen.py`）未覆盖分支补测：本地 ComfyUI + 云端 Seedream。

`test_unit_image_gen.py` 覆盖了主链路与取消前置；`test_unit_image_gen_edges.py`
覆盖了参数校验与准备阶段失败。本文件补的是**执行过程中的异常/取消/续跑**分支：

- 显存守门：等待期间被取消 → 批次记 cancelled（不是 failed）；等待失败 → failed；
- 本地 i2i：缺参考图 / 参考素材被删 / 参考文件缺失都是永久错误；
- 文生图姿势描述兜底补进 prompt（半身/双人/全身三种构图）；
- 重试续跑：候选目录里已存在的图跳过不重出，进度按实际张数重建；
- 生成结果异常：ComfyUI 没返回图、落盘失败、生成期间被取消；
- 云端 Seedream：姿势图 404 永久失败、准备后取消、生成返回取消/可重试/永久错误、
  外部 CancelledError 透传、响应后取消不落盘、落盘失败、响应 size 非宽x高时保留原值。

不碰真实 ComfyUI/方舟/显存：ComfyUI 客户端、显存守门、姿势图库、Seedream 客户端全部打桩。
"""

import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from PIL import Image

from app.config import settings
from app.database import async_session
from app.models.generation import GenerationRun
from app.models.inspiration import Inspiration
from app.models.task import TaskQueue
from app.services import pose_gallery
from app.services.comfyui.client import ComfyUIError
from app.services.seedream_client import SeedreamError
from app.services.task_runners import image_gen as runner
from app.services.task_runners.common import PermanentTaskError, RecoverableTaskError


def _png_bytes(color="beige") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buf, format="PNG")
    return buf.getvalue()


# ═══════════════════════════════════════════════════════════════
#  公共辅助
# ═══════════════════════════════════════════════════════════════


class _FakeComfy:
    """最小假 ComfyUI 客户端：显存充足、提交即完成、返回固定 PNG。"""

    def __init__(self, *args, **kwargs) -> None:
        self.submits: list[dict] = []
        self.uploads: list[str] = []
        self.closed = False

    async def system_stats(self) -> dict:
        return {"devices": [{"vram_total": 20 * 2**30, "vram_free": 19 * 2**30}]}

    async def submit(self, workflow: dict, client_id: str = "x") -> str:
        self.submits.append(workflow)
        return f"pid-{len(self.submits)}"

    async def wait_for_prompt(self, prompt_id, *, timeout, on_tick=None, tick_interval=2.0):
        return {"outputs": {"10": {"images": [{"filename": "out.png", "subfolder": ""}]}}}

    async def fetch_image(self, filename: str, subfolder: str = "", folder_type: str = "output") -> bytes:
        return _png_bytes()

    async def upload_image(self, data: bytes, filename: str) -> str:
        self.uploads.append(filename)
        return f"up_{filename}"

    async def interrupt(self) -> None:
        return None

    async def aclose(self) -> None:
        self.closed = True


def _install_comfy(monkeypatch, instance: _FakeComfy | None = None) -> _FakeComfy:
    fake = instance or _FakeComfy()
    monkeypatch.setattr(runner, "ComfyUIClient", lambda *a, **kw: fake)
    return fake


def _no_vram_gate(monkeypatch) -> None:
    async def _pass(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(runner, "wait_for_vram", _pass)


async def _make_local_run(
    db,
    *,
    seeds=(42,),
    kind: str = "t2i",
    model_key: str = "z_image_int8",
    workflow_name: str = "z_image_t2i",
    reference_ids=None,
    params_extra: dict | None = None,
    prompt: str = "米色针织开衫",
) -> tuple[int, int]:
    """造一条本地出图批次 + 对应任务，返回 (run_id, task_id)。"""
    params = {
        "width": 1024,
        "height": 1024,
        "steps": 8,
        "cfg": 1.0,
        "sampler": "res_multistep",
        "scheduler": "simple",
        "shift": 3.0,
        "seeds": list(seeds),
        "seed_base": seeds[0],
    }
    params.update(params_extra or {})
    run = GenerationRun(
        kind=kind,
        status="queued",
        prompt=prompt,
        params_json=json.dumps(params),
        model_key=model_key,
        workflow_name=workflow_name,
        workflow_hash="deadbeefdeadbeef",
        reference_ids=json.dumps(reference_ids) if reference_ids is not None else None,
        batch_dir="",
        total=len(seeds),
    )
    db.add(run)
    await db.flush()
    run.batch_dir = f"generated/{run.id}"
    task = TaskQueue(
        type="image_gen",
        status="running",
        progress=0,
        total=len(seeds),
        done=0,
        result={"run_id": run.id, "seeds": list(seeds)},
    )
    db.add(task)
    await db.flush()
    run.task_id = task.id
    await db.commit()
    return run.id, task.id


# ═══════════════════════════════════════════════════════════════
#  本地执行：显存守门 / 参考图校验
# ═══════════════════════════════════════════════════════════════


async def test_waiting_vram_cancelled_marks_run_cancelled(monkeypatch):
    """等待显存期间用户取消：批次记 cancelled（历史里不出现假 failed）。"""

    class _CancelWait:
        async def __call__(self, _client, _vram_gib, *, wait_seconds, on_wait, should_stop):
            await on_wait(1, 0.5)  # 触发一次等待回调（内部刷新任务状态）
            raise ComfyUIError("已取消", kind="cancelled")

    monkeypatch.setattr(runner, "wait_for_vram", _CancelWait())
    _install_comfy(monkeypatch)
    async with async_session() as db:
        run_id, task_id = await _make_local_run(db)
        task = await db.get(TaskQueue, task_id)
        run = await db.get(GenerationRun, run_id)
        task.status = "cancelled"
        await db.commit()

        await runner.execute_image_gen(db, task)
        await db.refresh(run)

    assert run.status == "cancelled"
    assert "等待显存期间" in run.error
    assert run.error


async def test_waiting_vram_failure_marks_run_failed(monkeypatch):
    """显存等待失败（ComfyUI 未启动）：批次记 failed + 可操作原因，并抛永久错误。"""

    async def _fail(*_args, **_kwargs):
        raise ComfyUIError("ComfyUI 未启动：请先启动", kind="not_running")

    monkeypatch.setattr(runner, "wait_for_vram", _fail)
    _install_comfy(monkeypatch)
    async with async_session() as db:
        run_id, task_id = await _make_local_run(db)
        task = await db.get(TaskQueue, task_id)
        run = await db.get(GenerationRun, run_id)
        with pytest.raises(PermanentTaskError) as exc:
            await runner.execute_image_gen(db, task)
        await db.refresh(run)

    assert "ComfyUI 未启动" in str(exc.value)
    assert run.status == "failed"
    assert "ComfyUI 未启动" in (run.error or "")


@pytest.mark.parametrize(
    ("reference_ids", "setup", "keyword"),
    [
        ([], "none", "图生图缺少参考素材"),
        (["ghost-ref"], "none", "参考素材已不存在或被删除"),
        (["ref-no-file"], "row", "参考素材文件缺失"),
    ],
)
async def test_i2i_reference_validation_errors(monkeypatch, reference_ids, setup, keyword):
    """i2i 执行前校验：缺参考图 / 参考素材被删 / 文件缺失都是永久错误。"""
    _no_vram_gate(monkeypatch)
    _install_comfy(monkeypatch)
    async with async_session() as db:
        if setup == "row":
            db.add(
                Inspiration(
                    id="ref-no-file",
                    source_type="douyin",
                    file_path="images/gap/missing.jpg",
                    media_type="image",
                )
            )
            await db.commit()
        run_id, task_id = await _make_local_run(
            db,
            kind="i2i",
            model_key="qwen_2_1_i2i",
            workflow_name="qwen_edit",
            reference_ids=reference_ids,
        )
        task = await db.get(TaskQueue, task_id)
        with pytest.raises(PermanentTaskError) as exc:
            await runner.execute_image_gen(db, task)
        assert keyword in str(exc.value)
        run = await db.get(GenerationRun, run_id)
        assert run.status == "failed", "i2i 准备失败必须写批次终态"
        assert keyword in (run.error or "")


@pytest.mark.parametrize(
    "raw_reference_ids",
    ["不是 JSON", "123", '{"a": 1}', '["", null]', None, ""],
)
async def test_i2i_dirty_reference_ids_marks_run_failed(monkeypatch, raw_reference_ids):
    """reference_ids 是脏 JSON / 非数组 / 无有效 id：按「无有效参考图」永久失败并写终态。"""
    _no_vram_gate(monkeypatch)
    _install_comfy(monkeypatch)
    async with async_session() as db:
        run_id, task_id = await _make_local_run(
            db,
            kind="i2i",
            model_key="qwen_2_1_i2i",
            workflow_name="qwen_edit",
            reference_ids=[],
        )
        run = await db.get(GenerationRun, run_id)
        run.reference_ids = raw_reference_ids
        await db.commit()
        task = await db.get(TaskQueue, task_id)
        with pytest.raises(PermanentTaskError) as exc:
            await runner.execute_image_gen(db, task)
        await db.refresh(run)

    assert "图生图缺少参考素材" in str(exc.value)
    assert run.status == "failed"
    assert "图生图缺少参考素材" in (run.error or "")


async def test_t2i_pose_lookup_http_error_marks_run_failed(monkeypatch):
    """t2i 姿势描述兜底查询抛 HTTPException（如姿势 404）：也收尾为批次 failed。"""
    _no_vram_gate(monkeypatch)
    _install_comfy(monkeypatch)

    async def _missing(_pose_id: str) -> dict:
        raise HTTPException(status_code=404, detail="姿势不存在：P404")

    monkeypatch.setattr(pose_gallery, "get_pose", _missing)
    async with async_session() as db:
        run_id, task_id = await _make_local_run(db, params_extra={"pose_id": "P404"})
        run = await db.get(GenerationRun, run_id)
        task = await db.get(TaskQueue, task_id)
        with pytest.raises(PermanentTaskError) as exc:
            await runner.execute_image_gen(db, task)
        await db.refresh(run)

    assert "姿势不存在" in str(exc.value)
    assert run.status == "failed"
    assert "姿势不存在" in (run.error or "")


async def test_i2i_reference_upload_failure_marks_run_failed(monkeypatch):
    """上传参考图时 ComfyUI 报错（准备阶段）：批次写 failed + 可读原因，不留 running。"""
    _no_vram_gate(monkeypatch)
    fake = _install_comfy(monkeypatch)

    async def _upload_boom(data: bytes, filename: str) -> str:
        raise ComfyUIError("上传参考图失败（HTTP 500）", detail="boom")

    fake.upload_image = _upload_boom
    rel = "images/gap/upload-ref.png"
    target = settings.storage_root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_png_bytes("red"))
    async with async_session() as db:
        db.add(
            Inspiration(
                id="ref-upload-fail",
                source_type="douyin",
                file_path=rel,
                media_type="image",
            )
        )
        await db.commit()
        run_id, task_id = await _make_local_run(
            db,
            kind="i2i",
            model_key="qwen_2_1_i2i",
            workflow_name="qwen_edit",
            reference_ids=["ref-upload-fail"],
        )
        run = await db.get(GenerationRun, run_id)
        task = await db.get(TaskQueue, task_id)
        with pytest.raises(PermanentTaskError) as exc:
            await runner.execute_image_gen(db, task)
        await db.refresh(run)

    assert "上传参考图失败" in str(exc.value)
    assert run.status == "failed"
    assert "上传参考图失败" in (run.error or "")


# ═══════════════════════════════════════════════════════════════
#  本地执行：姿势描述 / 重试续跑 / 生成异常
# ═══════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    ("system", "angle", "expected"),
    [
        ("全身单人・标准系", "正面", "人物姿势：S形站姿（正面），全身照。"),
        ("上半身构图", "侧身", "人物姿势：S形站姿（侧身），上半身构图（半身照）。"),
        ("双人合照（情侣）", "", "人物姿势：S形站姿，双人合照。"),
    ],
)
async def test_t2i_pose_description_appended_to_prompt(monkeypatch, system, angle, expected):
    """文生图 + pose_id：服务端兜底把姿势名/角度/构图拼进 prompt（执行器补）。"""
    _no_vram_gate(monkeypatch)
    fake = _install_comfy(monkeypatch)

    async def _get_pose(pose_id: str) -> dict:
        assert pose_id == "P1"
        return {"id": "P1", "name": "S形站姿", "angle": angle, "system": system}

    monkeypatch.setattr(pose_gallery, "get_pose", _get_pose)
    async with async_session() as db:
        run_id, task_id = await _make_local_run(db, params_extra={"pose_id": "P1"})
        task = await db.get(TaskQueue, task_id)
        await runner.execute_image_gen(db, task)
        run = await db.get(GenerationRun, run_id)

    assert expected in (run.prompt or "")
    assert run.status == "done"
    assert len(fake.submits) == 1


async def test_local_retry_skips_already_generated_candidates(monkeypatch):
    """重试续跑：候选目录里已存在的第 1 张跳过不重出，进度按实际张数重建。"""
    _no_vram_gate(monkeypatch)
    fake = _install_comfy(monkeypatch)
    async with async_session() as db:
        run_id, task_id = await _make_local_run(db, seeds=[111, 112])
        run = await db.get(GenerationRun, run_id)
        out_dir = settings.storage_root / run.batch_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "01_seed-111.png").write_bytes(_png_bytes("red"))

        task = await db.get(TaskQueue, task_id)
        await runner.execute_image_gen(db, task)
        await db.refresh(run)

    assert run.status == "done"
    assert run.done == 2
    assert task.progress == 100
    assert len(fake.submits) == 1  # 只重出了缺失的第 2 张


async def test_local_no_image_returned_marks_failed(monkeypatch):
    """ComfyUI 返回空 outputs：判失败并给出「未返回生成结果」原因。"""
    _no_vram_gate(monkeypatch)

    class _EmptyResult(_FakeComfy):
        async def wait_for_prompt(self, prompt_id, *, timeout, on_tick=None, tick_interval=2.0):
            return {"outputs": {}}

    _install_comfy(monkeypatch, _EmptyResult())
    async with async_session() as db:
        run_id, task_id = await _make_local_run(db)
        task = await db.get(TaskQueue, task_id)
        run = await db.get(GenerationRun, run_id)
        with pytest.raises(PermanentTaskError) as exc:
            await runner.execute_image_gen(db, task)
        await db.refresh(run)

    assert "未返回生成结果" in str(exc.value)
    assert run.status == "failed"
    assert run.failed == 1


async def test_local_candidate_write_failure_marks_failed(monkeypatch):
    """候选图写入失败（目录被丢弃/磁盘满）：转成永久错误与可读原因。"""
    _no_vram_gate(monkeypatch)
    _install_comfy(monkeypatch)

    def _boom(self, data):
        raise OSError("磁盘写满")

    monkeypatch.setattr(Path, "write_bytes", _boom)
    async with async_session() as db:
        run_id, task_id = await _make_local_run(db)
        task = await db.get(TaskQueue, task_id)
        run = await db.get(GenerationRun, run_id)
        with pytest.raises(PermanentTaskError) as exc:
            await runner.execute_image_gen(db, task)
        await db.refresh(run)

    assert "写入候选图失败" in str(exc.value)
    assert run.status == "failed"


async def test_local_cancelled_during_generation_stops_without_next_seed(monkeypatch):
    """生成期间 on_tick 检测到取消：批次记 cancelled，不再提交后续张数。"""
    _no_vram_gate(monkeypatch)
    task_holder = {"id": 0}

    class _CancelOnTick(_FakeComfy):
        async def wait_for_prompt(self, prompt_id, *, timeout, on_tick=None, tick_interval=2.0):
            async with async_session() as db2:
                t = await db2.get(TaskQueue, task_holder["id"])
                t.status = "cancelled"
                await db2.commit()
            if on_tick is not None and await on_tick():
                raise ComfyUIError("已取消", kind="cancelled")
            return {"outputs": {"10": {"images": [{"filename": "out.png"}]}}}

    fake = _install_comfy(monkeypatch, _CancelOnTick())
    async with async_session() as db:
        run_id, task_id = await _make_local_run(db, seeds=[201, 202])
        task_holder["id"] = task_id
        task = await db.get(TaskQueue, task_id)
        run = await db.get(GenerationRun, run_id)
        await runner.execute_image_gen(db, task)
        await db.refresh(run)

    assert run.status == "cancelled"
    assert run.error == "已取消"
    assert len(fake.submits) == 1  # 第 2 张不再提交


# ═══════════════════════════════════════════════════════════════
#  云端 Seedream 执行体
# ═══════════════════════════════════════════════════════════════

POSE_ID = "full_std_P001_front"


@pytest.fixture
def cloud_env(monkeypatch, tmp_path):
    """云端执行环境：预算关闭、姿势图就绪、素材文件真实落盘。"""
    monkeypatch.setattr(settings, "seedream_daily_budget_cny", 0)
    pose_file = tmp_path / "pose.png"
    pose_file.write_bytes(_png_bytes("white"))

    async def _ensure_pose(_pose_id: str) -> Path:
        return pose_file

    monkeypatch.setattr(pose_gallery, "ensure_pose_image", _ensure_pose)
    return pose_file


async def _make_cloud_run(
    db,
    *,
    ref_id: str = "cloud-ref",
    params_extra: dict | None = None,
    batch_dir: str | None = None,
    material_bytes: bytes | None = None,
) -> tuple[int, int]:
    """造一条云端批次行 + 任务；ref 素材真实落盘（可传坏图字节）。"""
    rel = f"images/gap/{ref_id}.png"
    target = settings.storage_root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(material_bytes if material_bytes is not None else _png_bytes("beige"))
    insp = await db.get(Inspiration, ref_id)
    if insp is None:
        db.add(
            Inspiration(
                id=ref_id,
                source_type="douyin",
                file_path=rel,
                media_type="image",
            )
        )
    params = {
        "pose_id": POSE_ID,
        "size": "1536x2048",
        "width": 1536,
        "height": 2048,
        "model_id": "doubao-seedream-5-0-flash-260915",
        "cost_per_image_cny": 0.12,
        "max_refs": 9,
    }
    params.update(params_extra or {})
    run = GenerationRun(
        kind="i2i",
        status="queued",
        prompt="保持人物，换成图2姿势",
        model_key="seedream_5_0_flash",
        workflow_name="ark_seedream",
        workflow_hash="ark:doubao-seedream-5-0-flash-260915",
        reference_ids=json.dumps([ref_id]),
        params_json=json.dumps(params),
        batch_dir=batch_dir or "",
        total=1,
    )
    db.add(run)
    await db.flush()
    if batch_dir is None:
        run.batch_dir = f"generated/{run.id}"
    task = TaskQueue(
        type="image_gen",
        status="running",
        progress=0,
        total=1,
        done=0,
        result={"run_id": run.id, "seeds": []},
    )
    db.add(task)
    await db.flush()
    run.task_id = task.id
    await db.commit()
    return run.id, task.id


def _install_seedream(monkeypatch, *, result=None, error: Exception | None = None):
    calls: list[dict] = []

    class _FakeSeedream:
        def __init__(self, *args, **kwargs) -> None:
            calls.append({"init": (args, kwargs)})

        async def generate(self, **kwargs):
            calls.append({"generate": kwargs})
            if error is not None:
                raise error
            return result

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(runner, "SeedreamClient", _FakeSeedream)
    return calls


async def test_seedream_pose_404_marks_run_failed(monkeypatch, cloud_env):
    """姿势图不存在（404，永久错误）：批次写 failed，不留下永久 running。"""

    async def _missing(_pose_id: str):
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="姿势不存在")

    monkeypatch.setattr(pose_gallery, "ensure_pose_image", _missing)
    calls = _install_seedream(monkeypatch)
    async with async_session() as db:
        run_id, task_id = await _make_cloud_run(db)
        task = await db.get(TaskQueue, task_id)
        run = await db.get(GenerationRun, run_id)
        with pytest.raises(PermanentTaskError) as exc:
            await runner._execute_seedream(db, task, run)
        await db.refresh(run)

    assert "姿势不存在" in str(exc.value)
    assert run.status == "failed"
    assert calls == []  # 未发起云端请求


async def test_seedream_cancelled_after_pose_prep(monkeypatch, cloud_env):
    """准备完素材与姿势图后检测到取消：批次记 cancelled，不调用云端。"""
    sequence = iter([False, True])

    async def _is_cancelled(_db, _task) -> bool:
        return next(sequence, True)

    monkeypatch.setattr(runner, "_is_cancelled", _is_cancelled)
    calls = _install_seedream(monkeypatch)
    async with async_session() as db:
        run_id, task_id = await _make_cloud_run(db)
        task = await db.get(TaskQueue, task_id)
        run = await db.get(GenerationRun, run_id)
        await runner._execute_seedream(db, task, run)
        await db.refresh(run)

    assert run.status == "cancelled"
    assert run.error == "已取消"
    assert calls == []


@pytest.mark.parametrize(
    ("code", "retryable", "expect_raise", "expect_status"),
    [
        ("cancelled", False, None, "cancelled"),
        ("", True, RecoverableTaskError, "failed"),
        ("", False, PermanentTaskError, "failed"),
    ],
)
async def test_seedream_error_branches(
    monkeypatch, cloud_env, code, retryable, expect_raise, expect_status
):
    """SeedreamError：cancelled 不抛且记 cancelled；可重试/永久错误分别抛对应异常。"""
    err = SeedreamError("云端错误", retryable=retryable, code=code)
    _install_seedream(monkeypatch, error=err)
    async with async_session() as db:
        run_id, task_id = await _make_cloud_run(db)
        task = await db.get(TaskQueue, task_id)
        run = await db.get(GenerationRun, run_id)
        if expect_raise is None:
            await runner._execute_seedream(db, task, run)
        else:
            with pytest.raises(expect_raise):
                await runner._execute_seedream(db, task, run)
        await db.refresh(run)

    assert run.status == expect_status
    if expect_raise is not None:
        assert "云端错误" in (run.error or "")


async def test_seedream_cancelled_error_during_prepare_propagates(monkeypatch, cloud_env):
    """准备阶段抛 asyncio.CancelledError：透传（不吞、不误记 failed）。"""

    async def _cancelled(_pose_id: str):
        raise asyncio.CancelledError

    monkeypatch.setattr(pose_gallery, "ensure_pose_image", _cancelled)
    _install_seedream(monkeypatch)
    async with async_session() as db:
        run_id, task_id = await _make_cloud_run(db)
        task = await db.get(TaskQueue, task_id)
        run = await db.get(GenerationRun, run_id)
        with pytest.raises(asyncio.CancelledError):
            await runner._execute_seedream(db, task, run)
        await db.refresh(run)

    assert run.status == "running"  # 取消透传，不擅自写终态


async def test_seedream_cancel_after_response_skips_candidate_write(monkeypatch, cloud_env):
    """云端已返回但任务被取消：不写候选图、批次记 cancelled。"""
    sequence = iter([False, False, True])

    async def _is_cancelled(_db, _task) -> bool:
        return next(sequence, True)

    monkeypatch.setattr(runner, "_is_cancelled", _is_cancelled)
    result = SimpleNamespace(image=_png_bytes(), size="1536x2048", request_id="r1", usage={}, elapsed_s=1.0)
    _install_seedream(monkeypatch, result=result)
    async with async_session() as db:
        run_id, task_id = await _make_cloud_run(db)
        task = await db.get(TaskQueue, task_id)
        run = await db.get(GenerationRun, run_id)
        await runner._execute_seedream(db, task, run)
        await db.refresh(run)
        target = settings.storage_root / run.batch_dir / "01_seed-0.png"

    assert run.status == "cancelled"
    assert run.error == "已取消"
    assert not target.exists()


async def test_seedream_candidate_write_failure_marks_failed(monkeypatch, cloud_env):
    """候选图落盘失败（批次目录被同名文件占用）：批次写 failed，不留 running。"""
    result = SimpleNamespace(image=_png_bytes(), size="1536x2048", request_id="r1", usage={}, elapsed_s=1.0)
    _install_seedream(monkeypatch, result=result)
    async with async_session() as db:
        run_id, task_id = await _make_cloud_run(db, batch_dir="generated/gap-blocked")
        blocked = settings.storage_root / "generated" / "gap-blocked"
        blocked.parent.mkdir(parents=True, exist_ok=True)
        blocked.write_bytes(b"i am a file, not a directory")
        task = await db.get(TaskQueue, task_id)
        run = await db.get(GenerationRun, run_id)
        with pytest.raises(PermanentTaskError) as exc:
            await runner._execute_seedream(db, task, run)
        await db.refresh(run)

    assert "落盘失败" in str(exc.value)
    assert run.status == "failed"


async def test_seedream_non_pixel_size_keeps_string(monkeypatch, cloud_env):
    """响应 size 是「2K」档位名（非宽x高）：保留字符串，宽高维持提交值。"""
    result = SimpleNamespace(image=_png_bytes(), size="2K", request_id="r1", usage={}, elapsed_s=1.0)
    _install_seedream(monkeypatch, result=result)
    async with async_session() as db:
        run_id, task_id = await _make_cloud_run(db)
        task = await db.get(TaskQueue, task_id)
        run = await db.get(GenerationRun, run_id)
        await runner._execute_seedream(db, task, run)
        await db.refresh(run)
        params = json.loads(run.params_json)

    assert run.status == "done"
    assert params["size"] == "2K"
    assert params["width"] == 1536
    assert params["height"] == 2048
    assert params["ark_request_id"] == "r1"
