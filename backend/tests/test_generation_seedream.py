"""云端 Seedream 接入：provider 分支校验、提示词、状态与执行器（不调用真实 Ark）。"""

from __future__ import annotations

import json
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from PIL import Image

from app.config import settings
from app.database import async_session
from app.models.generation import GenerationRun
from app.models.inspiration import Inspiration
from app.models.task import TaskQueue
from app.services import generation_service, pose_gallery
from app.services.task_runners import image_gen as runner
from app.services.task_runners.common import PermanentTaskError, RecoverableTaskError

POSE_ID = "full_std_P001_front"
POSE = {
    "id": POSE_ID,
    "name": "S形站姿",
    "angle": "正面",
    "system": "全身单人・标准系",
    "category": "站姿",
}


def _png_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 96), "beige").save(buf, format="PNG")
    return buf.getvalue()


def _first_pixel(data: bytes) -> tuple[int, int, int]:
    """取图片左上角 RGB，用于断言执行器发送顺序没有被打乱。"""
    return Image.open(BytesIO(data)).convert("RGB").getpixel((0, 0))


@pytest.fixture
def fake_cloud(monkeypatch, tmp_path):
    """打开云端开关 + 假姿势目录；不发起任何真实请求。"""
    monkeypatch.setattr(settings, "ark_enabled", True)
    monkeypatch.setattr(settings, "ark_api_key", "test-key")
    monkeypatch.setattr(settings, "seedream_daily_budget_cny", 0)
    pose_file = tmp_path / f"{POSE_ID}.png"
    pose_file.write_bytes(_png_bytes())

    async def _get_pose(pose_id: str) -> dict:
        if pose_id != POSE_ID:
            from fastapi import HTTPException

            raise HTTPException(status_code=404, detail="姿势不存在")
        return dict(POSE)

    async def _ensure_pose_image(pose_id: str):
        return pose_file

    monkeypatch.setattr(pose_gallery, "get_pose", _get_pose)
    monkeypatch.setattr(pose_gallery, "ensure_pose_image", _ensure_pose_image)
    return pose_file


def _payload(insp_id: str, **extra) -> dict:
    return {
        "kind": "i2i",
        "model_key": "seedream_5_0_flash",
        "prompt": "x",
        "reference_ids": [insp_id],
        "pose_id": POSE_ID,
        "count": 1,
        **extra,
    }


async def test_create_seedream_run_uses_ark_branch(client, upload, fake_cloud):
    insp = upload().json()["id"]
    r = client.post("/api/generate/runs", json=_payload(insp, prompt="换成红色背景"))
    assert r.status_code == 200, r.text
    body = r.json()
    async with async_session() as db:
        run = await db.get(GenerationRun, body["run_id"])
        params = json.loads(run.params_json)
    assert run.model_key == "seedream_5_0_flash"
    assert run.kind == "i2i"
    assert run.workflow_name == "ark_seedream"
    assert run.workflow_hash.startswith("ark:")
    assert "图1" in run.prompt and "图2" in run.prompt
    assert "姿势细节" in run.prompt
    # P0-1：用户在描述框写的要求必须进入云端提示词（历史实现整段丢弃）
    assert "换成红色背景" in run.prompt
    assert params["provider"] == "ark"
    assert params["size"] == "1536x2048"
    assert params["watermark"] is False
    # P1-3：云端没有 seed，不能写假的 seed_base/seeds；接口返回 seed=None
    assert "seed_base" not in params and "seeds" not in params
    assert body["seed"] is None
    assert run.total == 1


async def test_create_seedream_rejects_bad_params(client, upload, fake_cloud):
    insp = upload().json()["id"]
    cases = [
        (_payload(insp, count=2), "每次只生成 1 张"),
        (_payload(insp, reference_ids=[]), "参考"),
        (_payload(insp, pose_id=None), "姿态"),
        (_payload(insp, size="512x512"), "像素"),
    ]
    for payload, keyword in cases:
        r = client.post("/api/generate/runs", json=payload)
        assert r.status_code == 400, (keyword, r.text)
        assert keyword in r.text, (keyword, r.text)


async def test_cloud_disabled_hides_model_and_rejects_run(client, upload, monkeypatch):
    # 本机 .env 可能已配置 ARK_ENABLED=true；这个用例专门验证关闭态
    monkeypatch.setattr(settings, "ark_enabled", False)
    monkeypatch.setattr(settings, "ark_api_key", "")
    insp = upload().json()["id"]
    models = client.get("/api/generate/models").json()["items"]
    assert all(item["key"] != "seedream_5_0_flash" for item in models)

    monkeypatch.setattr(settings, "ark_enabled", False)
    r = client.post("/api/generate/runs", json=_payload(insp))
    assert r.status_code == 400
    assert "未启用" in r.text


async def test_cloud_enabled_exposes_model_metadata(client, monkeypatch):
    monkeypatch.setattr(settings, "ark_enabled", True)
    monkeypatch.setattr(settings, "ark_api_key", "test-key")
    monkeypatch.setattr(settings, "seedream_max_poses", 3)
    models = client.get("/api/generate/models").json()["items"]
    cloud = next(item for item in models if item["key"] == "seedream_5_0_flash")
    assert cloud["provider"] == "ark"
    assert cloud["cost_per_image_cny"] == 0.12
    # 云端计费元数据：输入图单价/首张免费/输出像素档位（前端据此算最终价格）
    assert cloud["cost_per_input_image_cny"] == 0
    assert cloud["free_input_images"] == 0
    assert cloud["requires_upload"] is True
    assert cloud["supports_seed"] is False
    assert cloud["supports_negative"] is False
    # 云端最多 9 张人物参考图 + 1 张姿态图（共 10 张输入）
    assert cloud["max_refs"] == 9
    # P3：多姿态上限来自配置（而不是前端硬编码 10）
    assert cloud["max_poses"] == 3


async def test_cloud_pricing_metadata_includes_multi_input_and_tiers(client, monkeypatch):
    monkeypatch.setattr(settings, "ark_enabled", True)
    monkeypatch.setattr(settings, "ark_api_key", "test-key")
    models = client.get("/api/generate/models").json()["items"]
    by_key = {item["key"]: item for item in models}
    five_five = by_key["seedream_5_5"]
    assert five_five["cost_per_input_image_cny"] == 0.05
    assert five_five["free_input_images"] == 0
    assert five_five["output_price_tiers"] == [
        {"max_pixels": 2_610_000, "price_cny": 0.13},
        {"max_pixels": 4_630_000, "price_cny": 0.23},
        {"max_pixels": 8_300_000, "price_cny": 0.52},
    ]
    pro = by_key["seedream_5_0_pro"]
    assert pro["cost_per_input_image_cny"] == 0.02
    assert pro["free_input_images"] == 1


async def test_cloud_cost_breakdown_includes_all_inputs_and_output_tier(
    client, upload, fake_cloud
):
    """Seedream 5.5 的 2 张素材 + 1 张姿态 = 3 张输入图；1K 输出走低像素档。"""
    refs = [upload().json()["id"] for _ in range(2)]
    r = client.post(
        "/api/generate/runs",
        json=_payload(
            refs[0],
            model_key="seedream_5_5",
            reference_ids=refs,
            size="1024x1024",
        ),
    )
    assert r.status_code == 200, r.text
    async with async_session() as db:
        run = await db.get(GenerationRun, r.json()["run_id"])
        params = json.loads(run.params_json)
    assert params["input_image_count"] == 3
    assert params["input_cost_cny"] == 0.15
    assert params["output_cost_cny"] == 0.13
    assert params["estimated_cost_cny"] == 0.28
    assert params["cost_per_image_cny"] == 0.13
    assert r.json()["estimated_cost_cny"] == 0.28


async def test_cloud_catalog_contains_all_seedream_models(client, monkeypatch):
    """五个 Seedream 云端模型都要出现在目录里，并带真实 Model ID / 描述。"""
    monkeypatch.setattr(settings, "ark_enabled", True)
    monkeypatch.setattr(settings, "ark_api_key", "test-key")
    items = client.get("/api/generate/models").json()["items"]
    by_key = {item["key"]: item for item in items}
    expected = {
        "seedream_5_5": "doubao-seedream-5-5-261028",
        "seedream_5_0_flash": "doubao-seedream-5-0-flash-260915",
        "seedream_5_0_pro": "doubao-seedream-5-0-pro-260628",
        "seedream_5_0_lite": "doubao-seedream-5-0-260128",
        "seedream_4_5": "doubao-seedream-4-5-251128",
    }
    assert set(expected).issubset(by_key)
    for key, model_id in expected.items():
        assert by_key[key]["model_id"] == model_id
        assert by_key[key]["provider"] == "ark"
        assert by_key[key]["description"]
        assert by_key[key]["max_refs"] == 9
    assert by_key["seedream_5_5"]["badge"] == "最新"


async def test_create_seedream_run_uses_spec_model_id(client, upload, fake_cloud):
    """批次按所选档位的 Model ID 入队，不被全局 SEEDREAM_MODEL 覆盖。"""
    insp = upload().json()["id"]
    r = client.post(
        "/api/generate/runs",
        json=_payload(insp, model_key="seedream_5_5"),
    )
    assert r.status_code == 200, r.text
    async with async_session() as db:
        run = await db.get(GenerationRun, r.json()["run_id"])
        params = json.loads(run.params_json)
    assert run.model_key == "seedream_5_5"
    assert params["model_id"] == "doubao-seedream-5-5-261028"
    assert run.workflow_hash == "ark:doubao-seedream-5-5-261028"


async def test_create_seedream_run_accepts_multiple_references(client, upload, fake_cloud):
    """云端批次允许多张参考图；提示词明确区分人物参考与最后一张姿态参考。"""
    refs = [upload().json()["id"] for _ in range(3)]
    r = client.post(
        "/api/generate/runs",
        json=_payload(refs[0], reference_ids=refs, prompt="换成酒店卧室"),
    )
    assert r.status_code == 200, r.text
    async with async_session() as db:
        run = await db.get(GenerationRun, r.json()["run_id"])
        params = json.loads(run.params_json)
    assert params["reference_ids"] == refs
    assert params["max_refs"] == 9
    assert "图1至图3" in run.prompt
    assert "图4是姿势参考图" in run.prompt


async def test_create_seedream_run_accepts_empty_prompt(client, upload, fake_cloud):
    """云端描述可留空：服务端模板负责描述，不能因 schema min_length 被 422。"""
    insp = upload().json()["id"]
    r = client.post("/api/generate/runs", json=_payload(insp, prompt=""))
    assert r.status_code == 200, r.text
    async with async_session() as db:
        run = await db.get(GenerationRun, r.json()["run_id"])
    assert "图1" in run.prompt and "图2" in run.prompt


async def test_local_run_still_rejects_empty_prompt(client):
    """放开云端空描述后，本地链路仍必须拒绝空 prompt。"""
    r = client.post(
        "/api/generate/runs",
        json={"kind": "t2i", "prompt": "", "model_key": "z_image_int8"},
    )
    assert r.status_code == 400
    assert "prompt 不能为空" in r.text


async def test_seedream_reference_count_boundary(client, upload, fake_cloud):
    """人物参考 9 张通过，10 张拒绝（姿态图另占 1 张）。"""
    nine = [upload().json()["id"] for _ in range(9)]
    r = client.post(
        "/api/generate/runs",
        json=_payload(nine[0], reference_ids=nine),
    )
    assert r.status_code == 200, r.text

    ten = [upload().json()["id"] for _ in range(10)]
    r = client.post(
        "/api/generate/runs",
        json=_payload(ten[0], reference_ids=ten),
    )
    assert r.status_code == 400
    assert "1~9" in r.text


async def test_execute_seedream_writes_candidate(client, upload, fake_cloud, monkeypatch):
    insp = upload().json()["id"]
    r = client.post("/api/generate/runs", json=_payload(insp))
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            self.args = args

        async def generate(self, **kwargs):
            assert len(kwargs["images"]) == 2
            return SimpleNamespace(image=_png_bytes(), request_id="req-test", usage={}, elapsed_s=1.2)

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(runner, "SeedreamClient", _FakeClient)
    async with async_session() as db:
        run = await db.get(GenerationRun, run_id)
        task = await db.get(TaskQueue, run.task_id)
        await runner.execute_image_gen(db, task)
        await db.refresh(run)
        target = settings.storage_root / run.batch_dir / "01_seed-0.png"
        assert target.exists()
        assert run.status == "done"
        assert run.done == 1
        assert task.progress == 100
        params = json.loads(run.params_json)
        assert params["ark_request_id"] == "req-test"
        assert "ark_elapsed_s" in params


async def test_execute_seedream_sends_all_references(client, upload, fake_cloud, monkeypatch):
    """执行器按提交顺序发送全部参考图，最后追加姿态图。"""
    colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
    refs = [upload(color=color).json()["id"] for color in colors]
    r = client.post(
        "/api/generate/runs",
        json=_payload(refs[0], reference_ids=refs),
    )
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    captured: dict = {}

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def generate(self, **kwargs):
            captured["images"] = kwargs["images"]
            return SimpleNamespace(
                image=_png_bytes(),
                request_id="req-multi",
                usage={"input_images": 4},
                elapsed_s=1.0,
            )

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(runner, "SeedreamClient", _FakeClient)
    async with async_session() as db:
        run = await db.get(GenerationRun, run_id)
        task = await db.get(TaskQueue, run.task_id)
        await runner.execute_image_gen(db, task)
        await db.refresh(run)
    assert run.status == "done"
    assert len(captured["images"]) == 4  # 3 张参考 + 1 张姿态
    sent_pixels = [_first_pixel(image) for image in captured["images"]]
    for actual, expected in zip(sent_pixels[:3], colors, strict=True):
        assert all(abs(actual[i] - expected[i]) < 30 for i in range(3))
    assert sent_pixels[3] != sent_pixels[2]  # 最后一张必须仍是姿态图


async def test_cloud_daily_budget_rejects_second_run(client, upload, fake_cloud, monkeypatch):
    """日预算软上限：当天已建 1 个云端批次后，再提交超过预算直接 400。"""
    # 先不限预算建第 1 个批次，再把预算压到 0.12：第 2 个必然超额
    monkeypatch.setattr(settings, "seedream_daily_budget_cny", 0)
    insp = upload().json()["id"]
    first = client.post("/api/generate/runs", json=_payload(insp))
    assert first.status_code == 200, first.text
    monkeypatch.setattr(settings, "seedream_daily_budget_cny", 0.12)
    second = client.post("/api/generate/runs", json=_payload(insp))
    assert second.status_code == 400
    assert "预算" in second.text


async def test_cloud_allowlist_filters_models(client, monkeypatch):
    """只展示账户已开通的云端档位；留空仍展示全部。"""
    monkeypatch.setattr(settings, "ark_enabled", True)
    monkeypatch.setattr(settings, "ark_api_key", "test-key")
    monkeypatch.setattr(settings, "ark_model_allowlist", "seedream_5_0_flash")

    keys = {
        item["key"]
        for item in client.get("/api/generate/models").json()["items"]
        if item["provider"] == "ark"
    }
    assert keys == {"seedream_5_0_flash"}


async def test_cloud_status_reports_ark_ready(client, monkeypatch):
    monkeypatch.setattr(settings, "ark_enabled", True)
    monkeypatch.setattr(settings, "ark_api_key", "test-key")
    status = client.get("/api/generate/status").json()
    assert status["ark"]["ready"] is True
    assert status["ark"]["model"] == settings.seedream_model
    assert status["ark"]["models"]["seedream_5_5"] == "doubao-seedream-5-5-261028"


# ── 2026-11-03 评审修复：P0-1/P0-2/P1-3/P1-4/P1-5/P2-2/P2-3/P2-4 ──


class _FakeSeedream:
    """记录构造/调用参数的假客户端（不发起真实请求）。"""

    instances: list[_FakeSeedream] = []

    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs
        self.generate_kwargs: dict = {}
        _FakeSeedream.instances.append(self)

    async def generate(self, **kwargs):
        self.generate_kwargs = kwargs
        return SimpleNamespace(
            image=_png_bytes(),
            size=str(kwargs.get("size") or ""),
            request_id="req-test",
            usage={"generated_images": 1},
            elapsed_s=1.2,
        )

    async def aclose(self) -> None:
        return None


def test_ark_prompt_prioritizes_user_request_and_truncates():
    """P0-1 + P2-10：用户要求进入提示词；超长时保留用户要求、截断姿势细节。"""
    text = generation_service._ark_prompt_text(POSE, "原始姿势细节", "模糊", "换成红色背景")
    assert "换成红色背景" in text
    assert len(text) <= generation_service._ARK_PROMPT_LIMIT

    long_user = "换成红色背景" * 80
    long_text = generation_service._ark_prompt_text(POSE, "姿" * 100, None, long_user)
    assert "换成红色背景" in long_text
    assert len(long_text) <= generation_service._ARK_PROMPT_LIMIT


def test_ark_prompt_multi_reference_declares_order_and_keeps_user_request():
    """多参考模板要声明图1~图N是人物参考、图N+1是姿态，并优先保留用户要求。"""
    text = generation_service._ark_prompt_text(POSE, "姿势细节", None, "换成酒店卧室", reference_count=3)
    assert "图1至图3" in text
    assert "图4是姿势参考图" in text
    assert "换成酒店卧室" in text
    assert len(text) <= generation_service._ARK_PROMPT_LIMIT

    long_text = generation_service._ark_prompt_text(
        POSE, "姿" * 100, None, "换成酒店卧室" * 40, reference_count=9
    )
    assert "换成酒店卧室" in long_text
    assert len(long_text) <= generation_service._ARK_PROMPT_LIMIT


def test_ark_budget_day_start_is_local_midnight():
    """P2-1：预算日按本地零点切，而不是 UTC 零点（中国用户 08:00 才重置）。"""
    start = generation_service._ark_budget_day_start()
    local_now = generation_service.datetime.now().astimezone()
    expected = (
        local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        .astimezone(generation_service.UTC)
        .replace(tzinfo=None)
    )
    assert abs((start - expected).total_seconds()) < 2


async def test_cloud_rejects_dual_person_pose(client, upload, fake_cloud, monkeypatch):
    """P1-5：双人姿态 + 单张素材图会被合成/截断，一期直接拒绝。"""

    async def _get_pose(pose_id: str) -> dict:
        pose = dict(POSE)
        pose["system"] = "双人合照（情侣）"
        return pose

    monkeypatch.setattr(pose_gallery, "get_pose", _get_pose)
    insp = upload().json()["id"]
    r = client.post("/api/generate/runs", json=_payload(insp))
    assert r.status_code == 400, r.text
    assert "双人" in r.text


async def test_retry_preserves_cloud_size_and_watermark(client, upload, fake_cloud):
    """P1-4：同参重跑不能把云端 size/watermark 悄悄退回默认值。"""
    insp = upload().json()["id"]
    first = client.post(
        "/api/generate/runs",
        json=_payload(insp, size="1K", watermark=True, prompt="换成红色背景"),
    )
    assert first.status_code == 200, first.text

    async with async_session() as db:
        out = await generation_service.retry_run(db, first.json()["run_id"])
        await db.commit()
        new_run = await db.get(GenerationRun, out["run_id"])
        params = json.loads(new_run.params_json)

    assert out["seed"] is None
    assert params["size"] == "1K"
    assert params["watermark"] is True
    assert params["user_prompt"] == "换成红色背景"
    assert new_run.prompt.count("用户补充要求：") == 1
    assert "换成红色背景" in new_run.prompt


@pytest.mark.parametrize("failure", ["missing_material", "pose_503", "corrupt_material"])
async def test_prep_failure_marks_run_failed(client, upload, fake_cloud, monkeypatch, failure: str):
    """P0-2：准备阶段失败必须把批次写成 failed，而不是永久停在 running。"""
    insp = upload().json()["id"]
    created = client.post("/api/generate/runs", json=_payload(insp))
    assert created.status_code == 200, created.text
    run_id = created.json()["run_id"]

    async with async_session() as db:
        run = await db.get(GenerationRun, run_id)
        task = await db.get(TaskQueue, run.task_id)
        ref_ids = json.loads(run.reference_ids)
        insp_row = await db.get(Inspiration, ref_ids[0])
        material_path = settings.storage_root / insp_row.file_path

        if failure == "missing_material":
            material_path.unlink()
            with pytest.raises(PermanentTaskError):
                await runner.execute_image_gen(db, task)
        elif failure == "pose_503":

            async def _ensure_pose_unavailable(pose_id: str):
                raise HTTPException(status_code=503, detail="姿势图库暂不可用")

            monkeypatch.setattr(pose_gallery, "ensure_pose_image", _ensure_pose_unavailable)
            with pytest.raises(RecoverableTaskError):
                await runner.execute_image_gen(db, task)
        else:
            material_path.write_bytes(b"not-an-image")
            with pytest.raises(PermanentTaskError):
                await runner.execute_image_gen(db, task)

        await db.refresh(run)
        assert run.status == "failed", run.status
        assert run.error, "失败必须给出可读原因"


async def test_execute_seedream_writes_back_actual_size(client, upload, fake_cloud, monkeypatch):
    """P2-3：响应的真实尺寸要回写参数快照（档位名 ≠ 实际输出像素）。"""
    insp = upload().json()["id"]
    run_id = client.post("/api/generate/runs", json=_payload(insp)).json()["run_id"]
    monkeypatch.setattr(runner, "SeedreamClient", _FakeSeedream)
    _FakeSeedream.instances.clear()

    async with async_session() as db:
        run = await db.get(GenerationRun, run_id)
        task = await db.get(TaskQueue, run.task_id)
        await runner.execute_image_gen(db, task)
        await db.refresh(run)
        params = json.loads(run.params_json)

    assert params["size"] == "1536x2048"
    assert params["width"] == 1536
    assert params["height"] == 2048
    assert params["ark_model_id"] == settings.seedream_model


async def test_execute_seedream_uses_run_model_id(client, upload, fake_cloud, monkeypatch):
    """P2-4：执行时用批次参数里的 model_id，不受提交后改全局配置影响。"""
    insp = upload().json()["id"]
    run_id = client.post("/api/generate/runs", json=_payload(insp)).json()["run_id"]
    original_model = settings.seedream_model
    monkeypatch.setattr(settings, "seedream_model", "changed-after-submit")
    monkeypatch.setattr(runner, "SeedreamClient", _FakeSeedream)
    _FakeSeedream.instances.clear()

    async with async_session() as db:
        run = await db.get(GenerationRun, run_id)
        task = await db.get(TaskQueue, run.task_id)
        await runner.execute_image_gen(db, task)

    assert _FakeSeedream.instances[0].kwargs["model"] == original_model


async def test_execute_seedream_second_budget_check(client, upload, fake_cloud, monkeypatch):
    """P2-2：排队期间预算被用满 → 执行前二次检查拦下，不再调用云端。"""
    insp = upload().json()["id"]
    run_id = client.post("/api/generate/runs", json=_payload(insp)).json()["run_id"]
    monkeypatch.setattr(settings, "seedream_daily_budget_cny", 0.05)
    monkeypatch.setattr(runner, "SeedreamClient", _FakeSeedream)
    _FakeSeedream.instances.clear()

    async with async_session() as db:
        run = await db.get(GenerationRun, run_id)
        task = await db.get(TaskQueue, run.task_id)
        with pytest.raises(PermanentTaskError):
            await runner.execute_image_gen(db, task)
        await db.refresh(run)

    assert run.status == "failed"
    assert "预算" in (run.error or "")
    assert _FakeSeedream.instances == [], "超预算时不应发起云端请求"


async def test_execute_seedream_marks_run_cancelled(client, upload, fake_cloud, monkeypatch):
    """取消语义：任务已取消 → 批次置 cancelled，不发起云端请求。"""
    insp = upload().json()["id"]
    run_id = client.post("/api/generate/runs", json=_payload(insp)).json()["run_id"]
    monkeypatch.setattr(runner, "SeedreamClient", _FakeSeedream)
    _FakeSeedream.instances.clear()

    async with async_session() as db:
        run = await db.get(GenerationRun, run_id)
        task = await db.get(TaskQueue, run.task_id)
        task.status = "cancelled"
        await db.commit()
        await runner.execute_image_gen(db, task)
        await db.refresh(run)

    assert run.status == "cancelled"
    assert _FakeSeedream.instances == [], "取消后不应发起云端请求"
