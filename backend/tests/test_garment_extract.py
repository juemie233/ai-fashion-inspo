"""服饰鞋履单品提取与独立素材库（2026-12-18）回归测试。

覆盖：
- 仅博主素材（图片）可提取；无分析日志/视频/垃圾桶/未绑定博主均给出中文错误；
- 任务创建：garment_extract 任务登记且 GPU 独占；同素材进行中不可重复创建；
- 确认入库幂等、逐项改名/类目、失败候选拒绝；丢弃任务清理目录并解除单品引用；
- 独立素材库列表筛选/分页上限/详情/修改/删除；
- 破坏性端点（确认/丢弃/删除单品）需 X-API-Key；
- 执行器在 mock ComfyUI 下端到端产出候选（不依赖真实 ComfyUI / GPU）。
"""

from __future__ import annotations

import asyncio
import io
import json
from typing import Any

import pytest
from PIL import Image

from app.config import settings
from app.database import async_session
from app.models.garment import GarmentExtractionJob, GarmentItem
from app.models.inspiration import AIAnalysisLog, Inspiration
from app.models.person import InspirationBlogger
from app.models.task import TaskQueue
from app.services import garment_service
from app.services.comfyui.client import ComfyUIError
from app.services.garment_redraw import (
    build_garment_prompt,
    build_garment_workflow,
    candidate_filename,
    seed_for_item,
)


def _png_bytes(color: tuple[int, int, int] = (200, 30, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, "PNG")
    return buf.getvalue()


async def _seed_blogger_link(inspiration_id: str, blogger_id: int) -> None:
    async with async_session() as db:
        db.add(InspirationBlogger(inspiration_id=inspiration_id, blogger_id=blogger_id))
        await db.commit()


async def _seed_analysis_log(inspiration_id: str, items: list[dict[str, Any]]) -> None:
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id=inspiration_id,
                model_name="qwen3-vl:8b-instruct",
                log_type="analysis",
                raw_response=json.dumps({"items": items}, ensure_ascii=False),
            )
        )
        await db.commit()


async def _seed_video_inspiration(iid: str) -> None:
    async with async_session() as db:
        db.add(
            Inspiration(
                id=iid,
                source_type="douyin",
                file_path=f"videos/{iid}.mp4",
                media_type="video",
                quality_status="approved",
            )
        )
        await db.commit()


async def _seed_done_job(
    inspiration_id: str,
    blogger_id: int | None,
    candidates: list[dict[str, Any]],
) -> int:
    """直接造一个 done 任务 + 候选文件/元数据（绕过 ComfyUI）。"""
    async with async_session() as db:
        job = GarmentExtractionJob(
            inspiration_id=inspiration_id,
            blogger_id=blogger_id,
            status="done",
            method="redraw",
            model_key="qwen_2_1_i2i",
            total_items=len(candidates),
            done_items=len(candidates),
            params_json=json.dumps({"items": []}),
        )
        db.add(job)
        await db.flush()
        job_id = job.id
        await db.commit()
    folder = garment_service.job_dir(job_id)
    folder.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, Any]] = []
    for i, cand in enumerate(candidates, start=1):
        filename = cand.get("filename") or f"{i:02d}_seed-{100 + i}.png"
        if cand.get("status", "ok") == "ok":
            (folder / filename).write_bytes(_png_bytes((20 * i, 60, 180)))
        entries.append(
            {
                "filename": filename,
                "idx": i,
                "name": cand.get("name", f"单品{i}"),
                "category": cand.get("category", "other"),
                "color": cand.get("color", "红色"),
                "features": cand.get("features", []),
                "status": cand.get("status", "ok"),
                "error": cand.get("error"),
                "confirmed": False,
                "garment_id": None,
            }
        )
    garment_service.write_candidates_sync(job_id, entries)
    return job_id


@pytest.fixture
def blogger_image(upload, create_blogger):
    """上传一张图片并绑定到新博主，返回 (inspiration_id, blogger_id)。"""
    author = create_blogger("提取测试博主")
    body = upload().json()
    asyncio.run(_seed_blogger_link(body["id"], author["id"]))
    return body["id"], author["id"]


# ── 提取任务创建校验 ────────────────────────────────────────────────────


def test_extract_requires_analysis_log(client, blogger_image):
    iid, _ = blogger_image
    r = client.post("/api/garments/extract", json={"inspiration_id": iid})
    assert r.status_code == 400
    assert "AI 分析" in r.json()["detail"]


def test_extract_rejects_non_blogger_and_video_and_trashed(client, upload, create_blogger):
    # 未绑定博主
    plain = upload().json()["id"]
    r = client.post("/api/garments/extract", json={"inspiration_id": plain})
    assert r.status_code == 400
    assert "未关联穿搭博主" in r.json()["detail"]

    # 视频素材（即使绑定了博主也不支持）
    author = create_blogger("视频博主")
    video_id = "video-test-0001"
    asyncio.run(_seed_video_inspiration(video_id))
    asyncio.run(_seed_blogger_link(video_id, author["id"]))
    r = client.post("/api/garments/extract", json={"inspiration_id": video_id})
    assert r.status_code == 400
    assert "仅支持" in r.json()["detail"]

    # 垃圾桶素材
    trashed = upload().json()["id"]
    asyncio.run(_seed_blogger_link(trashed, author["id"]))

    async def _trash() -> None:
        async with async_session() as db:
            row = await db.get(Inspiration, trashed)
            assert row is not None
            row.deleted_at = row.created_at
            row.trash_reason = "其他"
            row.trash_source = "manual"
            await db.commit()

    asyncio.run(_trash())
    r = client.post("/api/garments/extract", json={"inspiration_id": trashed})
    assert r.status_code == 404


def test_extract_creates_job_task_and_blocks_duplicate(client, blogger_image):
    from app.services.task_runner import TASK_REGISTRY

    iid, bid = blogger_image
    asyncio.run(
        _seed_analysis_log(
            iid,
            [
                {"type": "黑色百褶短裙", "color": "黑色", "features": ["百褶", "短裙"]},
                {"type": "白色衬衫", "color": "白色", "features": ["长袖"]},
            ],
        )
    )
    r = client.post("/api/garments/extract", json={"inspiration_id": iid})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["item_count"] == 2
    assert body["job_id"] > 0 and body["task_id"] > 0
    assert "2 个单品" in body["message"]

    # GPU 独占登记（与出图/分析任务互斥）
    spec = TASK_REGISTRY["garment_extract"]
    assert spec.gpu_exclusive is True

    async def _check() -> tuple[GarmentExtractionJob, TaskQueue]:
        async with async_session() as db:
            job = await db.get(GarmentExtractionJob, body["job_id"])
            task = await db.get(TaskQueue, body["task_id"])
            assert job is not None and task is not None
            return job, task

    job, task = asyncio.run(_check())
    assert job.status == "pending"
    assert job.blogger_id == bid
    assert job.total_items == 2
    assert task.type == "garment_extract"
    assert task.result == {"job_id": job.id}
    params = json.loads(job.params_json)
    by_name = {x["name"]: x for x in params["items"]}
    assert by_name["黑色百褶短裙"]["category"] == "skirt"
    assert by_name["白色衬衫"]["category"] == "upper"

    # 同素材已有进行中任务 → 409
    r2 = client.post("/api/garments/extract", json={"inspiration_id": iid})
    assert r2.status_code == 409

    # 任务详情可轮询
    detail = client.get(f"/api/garments/extraction-jobs/{body['job_id']}")
    assert detail.status_code == 200
    d = detail.json()
    assert d["status"] == "pending"
    assert d["total_items"] == 2
    assert d["candidates"] == []
    assert d["source_blogger_name"] == "提取测试博主"

    # 恢复轮询：按素材查最近进行中任务
    latest = client.get("/api/garments/extraction-jobs/latest", params={"inspiration_id": iid})
    assert latest.status_code == 200
    assert latest.json()["id"] == body["job_id"]
    assert (
        client.get("/api/garments/extraction-jobs/latest", params={"inspiration_id": "no-such"}).status_code
        == 404
    )


def test_extract_accepts_explicit_items_and_validation(client, blogger_image):
    iid, _ = blogger_image
    r = client.post(
        "/api/garments/extract",
        json={
            "inspiration_id": iid,
            "items": [{"name": "米色针织开衫", "color": "米色", "features": ["开衫"]}],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["item_count"] == 1

    # 未知字段被拒（extra=forbid）
    r = client.post(
        "/api/garments/extract",
        json={"inspiration_id": iid, "items": [{"name": "x", "bad": 1}]},
    )
    assert r.status_code == 422


# ── 候选确认 / 丢弃 / 文件服务 ──────────────────────────────────────────


def test_confirm_candidates_idempotent_and_overrides(client, blogger_image):
    iid, bid = blogger_image
    job_id = asyncio.run(
        _seed_done_job(
            iid,
            bid,
            [
                {"name": "黑色百褶短裙", "category": "skirt", "color": "黑色", "features": ["百褶"]},
                {"name": "失败单品", "status": "error", "error": "生成超时"},
            ],
        )
    )
    r = client.post(
        f"/api/garments/extraction-jobs/{job_id}/confirm",
        json={"candidates": [{"filename": "01_seed-101.png", "name": "改名的短裙"}]},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["count"] == 1
    gid = body["garment_ids"][0]

    async def _check() -> tuple[GarmentItem, list[dict[str, Any]]]:
        async with async_session() as db:
            item = await db.get(GarmentItem, gid)
            assert item is not None
            return item, garment_service.read_candidates_sync(job_id)

    item, entries = asyncio.run(_check())
    assert item.name == "改名的短裙"
    assert item.category == "skirt"
    assert item.source_inspiration_id == iid
    assert item.source_blogger_id == bid
    assert item.extraction_job_id == job_id
    assert item.image_path == f"garments/{gid}.png"
    assert item.thumb_path == f"garments/thumbs/{gid}.jpg"
    assert (settings.storage_root / item.image_path).exists()
    assert (settings.storage_root / item.thumb_path).exists()
    assert entries[0]["confirmed"] is True and entries[0]["garment_id"] == gid

    # 幂等：重复确认同一候选不新建行
    r2 = client.post(
        f"/api/garments/extraction-jobs/{job_id}/confirm",
        json={"candidates": [{"filename": "01_seed-101.png"}]},
    )
    assert r2.status_code == 200
    assert r2.json()["garment_ids"] == [gid]

    async def _count() -> int:
        async with async_session() as db:
            rows = (await db.execute(select_count_garments())).scalar()
            return int(rows or 0)

    from sqlalchemy import func, select

    def select_count_garments() -> Any:
        return select(func.count()).select_from(GarmentItem)

    assert asyncio.run(_count()) == 1

    # 失败候选不能入库
    r3 = client.post(
        f"/api/garments/extraction-jobs/{job_id}/confirm",
        json={"candidates": [{"filename": "02_seed-101.png"}]},
    )
    # 文件名需与种子数据一致（第二件为 02_seed-102.png）
    assert r3.status_code == 400
    r4 = client.post(
        f"/api/garments/extraction-jobs/{job_id}/confirm",
        json={"candidates": [{"filename": "02_seed-102.png"}]},
    )
    assert r4.status_code == 400
    assert "生成失败" in r4.json()["detail"]

    # 候选详情里能看到已确认标记
    d = client.get(f"/api/garments/extraction-jobs/{job_id}").json()
    confirmed = [c for c in d["candidates"] if c["filename"] == "01_seed-101.png"][0]
    assert confirmed["confirmed"] is True and confirmed["garment_id"] == gid


def test_confirm_requires_done_job(client, blogger_image):
    iid, bid = blogger_image

    async def _seed_pending() -> int:
        async with async_session() as db:
            job = GarmentExtractionJob(inspiration_id=iid, blogger_id=bid, status="running", total_items=1)
            db.add(job)
            await db.flush()
            await db.commit()
            return job.id

    job_id = asyncio.run(_seed_pending())
    r = client.post(
        f"/api/garments/extraction-jobs/{job_id}/confirm",
        json={"candidates": [{"filename": "01_seed-1.png"}]},
    )
    assert r.status_code == 400
    assert "尚未完成" in r.json()["detail"]


def test_discard_job_cleans_files_and_keeps_items(client, blogger_image):
    iid, bid = blogger_image
    job_id = asyncio.run(
        _seed_done_job(iid, bid, [{"name": "白色衬衫", "category": "upper"}, {"name": "备用"}])
    )
    confirm = client.post(
        f"/api/garments/extraction-jobs/{job_id}/confirm",
        json={"candidates": [{"filename": "01_seed-101.png"}]},
    )
    assert confirm.status_code == 200
    gid = confirm.json()["garment_ids"][0]
    folder = garment_service.job_dir(job_id)
    assert folder.exists()

    r = client.delete(f"/api/garments/extraction-jobs/{job_id}")
    assert r.status_code == 200, r.text
    assert not folder.exists()

    async def _check() -> tuple[GarmentExtractionJob | None, GarmentItem | None]:
        async with async_session() as db:
            return (
                await db.get(GarmentExtractionJob, job_id),
                await db.get(GarmentItem, gid),
            )

    job, item = asyncio.run(_check())
    assert job is None
    assert item is not None
    assert item.extraction_job_id is None
    # 丢弃任务不影响已入库单品文件
    assert (settings.storage_root / item.image_path).exists()


def test_discard_blocks_while_task_pending(client, blogger_image):
    iid, bid = blogger_image

    async def _seed() -> int:
        async with async_session() as db:
            task = TaskQueue(type="garment_extract", status="pending", total=1, done=0)
            db.add(task)
            await db.flush()
            job = GarmentExtractionJob(
                inspiration_id=iid,
                blogger_id=bid,
                task_id=task.id,
                status="pending",
                total_items=1,
            )
            db.add(job)
            await db.flush()
            await db.commit()
            return job.id

    job_id = asyncio.run(_seed())
    r = client.delete(f"/api/garments/extraction-jobs/{job_id}")
    assert r.status_code == 400
    assert "取消" in r.json()["detail"]


def test_candidate_file_serving_and_thumbnail(client, blogger_image):
    iid, bid = blogger_image
    job_id = asyncio.run(_seed_done_job(iid, bid, [{"name": "黑色短裙", "category": "skirt"}]))
    url = f"/api/garments/extraction-jobs/{job_id}/candidates/01_seed-101.png"
    r = client.get(url)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/png")

    r_thumb = client.get(url, params={"w": 200})
    assert r_thumb.status_code == 200
    assert r_thumb.headers["content-type"].startswith("image/jpeg")

    assert client.get(f"/api/garments/extraction-jobs/{job_id}/candidates/not-a-png.jpg").status_code == 400
    assert client.get(f"/api/garments/extraction-jobs/{job_id}/candidates/99_seed-1.png").status_code == 404


# ── 独立素材库 CRUD ─────────────────────────────────────────────────────


def _seed_garment_item(
    name: str = "黑色百褶短裙",
    category: str = "skirt",
    blogger_id: int | None = None,
    inspiration_id: str | None = None,
) -> int:
    async def _do() -> int:
        async with async_session() as db:
            item = GarmentItem(
                name=name,
                category=category,
                color="黑色",
                image_path="garments/placeholder.png",
                source_blogger_id=blogger_id,
                source_inspiration_id=inspiration_id,
                extraction_method="redraw",
            )
            db.add(item)
            await db.flush()
            gid = item.id
            await db.commit()
            return gid

    return asyncio.run(_do())


def test_list_detail_update_delete_garment(client, blogger_image):
    iid, bid = blogger_image
    g1 = _seed_garment_item("黑色百褶短裙", "skirt", bid, iid)
    g2 = _seed_garment_item("白色玛丽珍鞋", "shoes", bid, iid)

    # 分页上限
    assert client.get("/api/garments", params={"size": 201}).status_code == 422

    listing = client.get("/api/garments", params={"blogger_id": bid}).json()
    assert listing["total"] == 2
    assert {x["id"] for x in listing["items"]} == {g1, g2}
    assert listing["items"][0]["source_blogger_name"] == "提取测试博主"

    filtered = client.get("/api/garments", params={"category": "shoes", "q": "玛丽珍"}).json()
    assert filtered["total"] == 1
    assert filtered["items"][0]["id"] == g2

    assert client.get("/api/garments", params={"category": "unknown"}).status_code == 400

    detail = client.get(f"/api/garments/{g1}")
    assert detail.status_code == 200
    assert detail.json()["source_inspiration_id"] == iid

    patched = client.patch(
        f"/api/garments/{g1}",
        json={"name": "藏青格纹短裙", "category": "pants", "color": "藏青"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["name"] == "藏青格纹短裙"
    assert patched.json()["category"] == "pants"
    assert patched.json()["color"] == "藏青"

    # 空 body 无字段更新 → 400
    assert client.patch(f"/api/garments/{g1}", json={}).status_code == 400

    deleted = client.delete(f"/api/garments/{g1}")
    assert deleted.status_code == 200
    assert client.get(f"/api/garments/{g1}").status_code == 404
    assert client.get("/api/garments").json()["total"] == 1


def test_delete_garment_removes_files(client, blogger_image):
    iid, bid = blogger_image
    job_id = asyncio.run(_seed_done_job(iid, bid, [{"name": "白色衬衫", "category": "upper"}]))
    gid = client.post(
        f"/api/garments/extraction-jobs/{job_id}/confirm",
        json={"candidates": [{"filename": "01_seed-101.png"}]},
    ).json()["garment_ids"][0]

    async def _paths() -> tuple[str, str | None]:
        async with async_session() as db:
            item = await db.get(GarmentItem, gid)
            assert item is not None
            return item.image_path, item.thumb_path

    image_path, thumb_path = asyncio.run(_paths())
    assert (settings.storage_root / image_path).exists()
    assert thumb_path and (settings.storage_root / thumb_path).exists()

    assert client.delete(f"/api/garments/{gid}").status_code == 200
    assert not (settings.storage_root / image_path).exists()
    assert thumb_path and not (settings.storage_root / thumb_path).exists()


def test_garment_destructive_endpoints_require_key(client, monkeypatch, blogger_image):
    monkeypatch.setattr(settings, "api_key", "pytest-secret-key")
    assert client.delete("/api/garments/1").status_code == 401
    assert client.delete("/api/garments/extraction-jobs/1").status_code == 401
    assert (
        client.post(
            "/api/garments/extraction-jobs/1/confirm",
            json={"candidates": [{"filename": "01_seed-1.png"}]},
        ).status_code
        == 401
    )
    # 读接口不受影响；PATCH 修改不在破坏性清单（带 key 后按业务逻辑返回 404）
    assert client.get("/api/garments").status_code == 200
    headers = {"X-API-Key": "pytest-secret-key"}
    assert client.delete("/api/garments/1", headers=headers).status_code == 404


# ── 纯函数 / 执行器 ──────────────────────────────────────────────────────


def test_pure_helpers_infer_category_and_prompt():
    assert garment_service.infer_category("粉色吊带连衣裙") == "dress"
    assert garment_service.infer_category("藏青格纹百褶短裙") == "skirt"
    assert garment_service.infer_category("黑色紧身裤") == "pants"
    assert garment_service.infer_category("黑色漆皮尖头细跟高跟鞋") == "shoes"
    assert garment_service.infer_category("蓝色双肩背包") == "bag"
    assert garment_service.infer_category("黑色长款皮衣") == "outerwear"
    assert garment_service.infer_category("黑色过膝袜") == "accessory"
    assert garment_service.infer_category("白色荷叶边短袖上衣") == "upper"
    assert garment_service.infer_category("未知物件") == "other"

    items = garment_service.normalize_items(
        [
            {"name": " 黑色短裙 ", "category": "bad", "color": "黑色", "features": ["百褶", "百褶", ""]},
            {"name": ""},
            {"name": "白色衬衫"},
        ]
    )
    assert [x["name"] for x in items] == ["黑色短裙", "白色衬衫"]
    assert items[0]["category"] == "skirt"
    assert items[0]["features"] == ["百褶"]
    assert items[1]["category"] == "upper"

    prompt = build_garment_prompt("黑色百褶短裙", "黑色", ["格纹", "百褶"])
    assert "黑色百褶短裙" in prompt
    assert "白色背景" in prompt and "平铺" in prompt
    assert seed_for_item(12345, 1) == 12345
    assert seed_for_item(12345, 3) == 12347
    assert candidate_filename(2, 12346) == "02_seed-12346.png"


def test_build_workflow_uses_qwen_edit_template():
    from app.services.comfyui import workflow as wf

    template, _ = wf.load_template("qwen_edit")
    workflow = build_garment_workflow(
        template,
        reference_name="garment_src_1.png",
        prompt="测试 prompt",
        seed=12345,
        prefix="garment_1_01",
    )
    assert workflow["4"]["inputs"]["image"] == "garment_src_1.png"
    assert workflow["6"]["inputs"]["prompt"] == "测试 prompt"
    assert workflow["7"]["inputs"]["seed"] == 12345


def test_execute_runner_with_mocked_comfy(client, monkeypatch, blogger_image):
    """执行器端到端（mock ComfyUI）：出 2 张候选、写 candidates.json、job=done。"""
    from app.services.task_runners import garment_extract as runner

    iid, bid = blogger_image

    async def _setup() -> tuple[int, int]:
        async with async_session() as db:
            task = TaskQueue(type="garment_extract", status="running", total=2, done=0, max_retries=0)
            db.add(task)
            await db.flush()
            job = GarmentExtractionJob(
                inspiration_id=iid,
                blogger_id=bid,
                task_id=task.id,
                status="pending",
                total_items=2,
                params_json=json.dumps(
                    {
                        "items": [
                            {"name": "黑色百褶短裙", "category": "skirt", "color": "黑色", "features": []},
                            {"name": "白色衬衫", "category": "upper", "color": "白色", "features": []},
                        ],
                        "seed_base": 500,
                        "negative": "人物",
                    },
                    ensure_ascii=False,
                ),
            )
            db.add(job)
            await db.flush()
            task.result = {"job_id": job.id}
            await db.commit()
            return job.id, task.id

    job_id, task_id = asyncio.run(_setup())

    class _FakeClient:
        submitted: list[dict[str, Any]] = []

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def upload_image(self, data: bytes, filename: str) -> str:
            assert data
            return "uploaded_ref.png"

        async def submit(self, workflow: dict[str, Any], client_id: str = "fashion-inspo") -> str:
            _FakeClient.submitted.append(workflow)
            return "prompt-id"

        async def wait_for_prompt(
            self, prompt_id: str, timeout: int = 600, on_tick: Any = None
        ) -> dict[str, Any]:
            return {"outputs": {"9": {"images": [{"filename": "out.png", "subfolder": ""}]}}}

        async def fetch_image(self, filename: str, subfolder: str = "") -> bytes:
            return _png_bytes()

        async def aclose(self) -> None:
            pass

    async def _no_wait(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(runner, "ComfyUIClient", _FakeClient)
    monkeypatch.setattr(runner, "wait_for_vram", _no_wait)

    async def _run() -> None:
        async with async_session() as db:
            task = await db.get(TaskQueue, task_id)
            assert task is not None
            await runner.execute_garment_extract(db, task)

    asyncio.run(_run())

    async def _check() -> tuple[GarmentExtractionJob, list[dict[str, Any]]]:
        async with async_session() as db:
            job = await db.get(GarmentExtractionJob, job_id)
            assert job is not None
            return job, garment_service.read_candidates_sync(job_id)

    job, entries = asyncio.run(_check())
    assert job.status == "done"
    assert job.done_items == 2
    assert [e["status"] for e in entries] == ["ok", "ok"]
    assert entries[0]["filename"] == "01_seed-500.png"
    assert entries[1]["filename"] == "02_seed-501.png"
    assert (garment_service.job_dir(job_id) / entries[0]["filename"]).exists()
    assert len(_FakeClient.submitted) == 2


def test_execute_runner_failure_sets_job_failed(client, monkeypatch, blogger_image):
    """ComfyUI 未启动：job=failed + 中文错误，任务抛 PermanentTaskError。"""
    from app.services.task_runners import garment_extract as runner
    from app.services.task_runners.common import PermanentTaskError

    iid, bid = blogger_image

    async def _setup() -> tuple[int, int]:
        async with async_session() as db:
            task = TaskQueue(type="garment_extract", status="running", total=1, done=0)
            db.add(task)
            await db.flush()
            job = GarmentExtractionJob(
                inspiration_id=iid,
                blogger_id=bid,
                task_id=task.id,
                status="pending",
                total_items=1,
                params_json=json.dumps(
                    {"items": [{"name": "黑色短裙", "category": "skirt"}]}, ensure_ascii=False
                ),
            )
            db.add(job)
            await db.flush()
            task.result = {"job_id": job.id}
            await db.commit()
            return job.id, task.id

    job_id, task_id = asyncio.run(_setup())

    class _DeadClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def upload_image(self, data: bytes, filename: str) -> str:
            raise ComfyUIError("ComfyUI 未启动或端口不通", kind="not_running")

        async def aclose(self) -> None:
            pass

    async def _no_wait(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(runner, "ComfyUIClient", _DeadClient)
    monkeypatch.setattr(runner, "wait_for_vram", _no_wait)

    async def _run() -> None:
        async with async_session() as db:
            task = await db.get(TaskQueue, task_id)
            assert task is not None
            with pytest.raises(PermanentTaskError):
                await runner.execute_garment_extract(db, task)

    asyncio.run(_run())

    async def _job() -> GarmentExtractionJob:
        async with async_session() as db:
            job = await db.get(GarmentExtractionJob, job_id)
            assert job is not None
            return job

    job = asyncio.run(_job())
    assert job.status == "failed"
    assert job.error and "ComfyUI 未启动" in job.error
    # 上传参考图阶段失败也走 friendly_comfy_error，给出可操作指引而非原始异常
    assert "run_nvidia_gpu.bat" in job.error


def test_confirm_discards_unselected_ok_candidates(client, blogger_image):
    """确认即结单：未勾选的 ok 候选文件被删除并从候选清单移除；已确认条目保留。"""
    iid, bid = blogger_image
    job_id = asyncio.run(
        _seed_done_job(
            iid,
            bid,
            [
                {"name": "黑色百褶短裙", "category": "skirt"},
                {"name": "白色衬衫", "category": "upper"},
            ],
        )
    )
    folder = garment_service.job_dir(job_id)
    second_file = folder / "02_seed-102.png"
    assert second_file.exists()

    r = client.post(
        f"/api/garments/extraction-jobs/{job_id}/confirm",
        json={"candidates": [{"filename": "01_seed-101.png"}]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["count"] == 1

    # 未选候选与已确认候选的候选图均已清理（正式图已复制到 garments/），
    # 候选清单只保留元数据
    assert not second_file.exists()
    assert not (folder / "01_seed-101.png").exists()
    entries = garment_service.read_candidates_sync(job_id)
    assert [e["filename"] for e in entries] == ["01_seed-101.png"]
    detail = client.get(f"/api/garments/extraction-jobs/{job_id}").json()
    assert [c["filename"] for c in detail["candidates"]] == ["01_seed-101.png"]
    assert detail["candidates"][0]["confirmed"] is True

    # 已确认条目仍幂等：再次确认返回同一 id
    again = client.post(
        f"/api/garments/extraction-jobs/{job_id}/confirm",
        json={"candidates": [{"filename": "01_seed-101.png"}]},
    )
    assert again.status_code == 200
    assert again.json()["garment_ids"] == r.json()["garment_ids"]


def test_confirm_rejects_duplicate_filenames(client, blogger_image):
    iid, bid = blogger_image
    job_id = asyncio.run(_seed_done_job(iid, bid, [{"name": "黑色短裙", "category": "skirt"}]))
    r = client.post(
        f"/api/garments/extraction-jobs/{job_id}/confirm",
        json={
            "candidates": [
                {"filename": "01_seed-101.png"},
                {"filename": "01_seed-101.png"},
            ]
        },
    )
    assert r.status_code == 400
    assert "重复" in r.json()["detail"]
    # 事务回滚：没有生成单品，源候选文件仍保留
    assert client.get("/api/garments").json()["total"] == 0
    assert (garment_service.job_dir(job_id) / "01_seed-101.png").exists()


def test_stale_cancelled_job_does_not_block_new_extraction(client, blogger_image):
    """队列侧已取消但 job 行仍 pending：GET 只按有效状态返回（不写库），
    latest 视为无进行中任务，重新提取时对账后允许新建。"""
    iid, bid = blogger_image
    asyncio.run(_seed_analysis_log(iid, [{"type": "黑色百褶短裙", "color": "黑色", "features": []}]))

    async def _seed_pending_cancelled() -> int:
        async with async_session() as db:
            task = TaskQueue(type="garment_extract", status="cancelled", total=1, done=0, error="已取消")
            db.add(task)
            await db.flush()
            job = GarmentExtractionJob(
                inspiration_id=iid,
                blogger_id=bid,
                task_id=task.id,
                status="pending",
                total_items=1,
                params_json=json.dumps({"items": [{"name": "黑色百褶短裙"}]}),
            )
            db.add(job)
            await db.flush()
            job_id = job.id
            await db.commit()
            return job_id

    old_job_id = asyncio.run(_seed_pending_cancelled())

    # GET 详情按任务侧真实状态返回 cancelled，且不在 GET 中写库
    detail = client.get(f"/api/garments/extraction-jobs/{old_job_id}")
    assert detail.status_code == 200
    assert detail.json()["status"] == "cancelled"

    async def _db_status() -> str:
        async with async_session() as db:
            job = await db.get(GarmentExtractionJob, old_job_id)
            assert job is not None
            return job.status

    assert asyncio.run(_db_status()) == "pending"

    # latest 不再把陈旧记录当成进行中任务
    assert (
        client.get("/api/garments/extraction-jobs/latest", params={"inspiration_id": iid}).status_code == 404
    )

    # 重新提取：先对账旧任务为 cancelled，再成功创建新任务
    r = client.post("/api/garments/extract", json={"inspiration_id": iid})
    assert r.status_code == 200, r.text
    assert r.json()["job_id"] != old_job_id
    assert asyncio.run(_db_status()) == "cancelled"


def test_concurrent_extract_requests_create_only_one_job(client, blogger_image):
    """同素材并发创建：进程内锁串行化「判重 + 建任务」，只允许一个成功、另一个 409。"""
    iid, _bid = blogger_image
    asyncio.run(_seed_analysis_log(iid, [{"type": "黑色百褶短裙", "color": "黑色", "features": []}]))

    async def _race() -> list[Any]:
        async with async_session() as db1, async_session() as db2:
            return list(
                await asyncio.gather(
                    garment_service.create_extraction_job(db1, iid),
                    garment_service.create_extraction_job(db2, iid),
                    return_exceptions=True,
                )
            )

    results = asyncio.run(_race())
    successes = [r for r in results if isinstance(r, dict)]
    conflicts = [r for r in results if isinstance(r, garment_service.GarmentError) and r.status_code == 409]
    assert len(successes) == 1, results
    assert len(conflicts) == 1, results

    async def _job_count() -> int:
        async with async_session() as db:
            rows = (await db.execute(select_count_jobs())).scalar()
            return int(rows or 0)

    from sqlalchemy import func, select

    def select_count_jobs() -> Any:
        return select(func.count()).select_from(GarmentExtractionJob)

    assert asyncio.run(_job_count()) == 1
