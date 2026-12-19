"""Spider_XHS 采集历史结果、质量审核与 AI 分析门禁测试。"""

from __future__ import annotations


from app.database import async_session
from app.models.inspiration import Inspiration
from app.models.task import TaskQueue
from app.services.spider_xhs.task_results import (
    load_task_import_ids,
    record_task_imported_ids,
)
from app.utils.time import utcnow


async def _make_task(db, *, imported: int = 0) -> TaskQueue:
    task = TaskQueue(
        type="spider_xhs_fetch",
        status="success",
        progress=100,
        total=imported,
        done=imported,
        result={"mode": "search", "imported": imported, "failed": 0},
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)
    return task


async def _make_insp(
    db,
    insp_id: str,
    *,
    quality: str = "pending",
    source_platform_id: str | None = None,
    deleted: bool = False,
    author: str = "测试博主",
    caption: str = "正文",
) -> Inspiration:
    row = Inspiration(
        id=insp_id,
        source_type="scraper",
        source_url=f"https://www.xiaohongshu.com/explore/{insp_id}",
        source_author=author,
        source_platform_id=source_platform_id or f"spider_xhs:{insp_id}#0",
        file_path=f"images/2026-12/{insp_id}.jpg",
        thumbnail_path=f"thumbnails/2026-12/{insp_id}.jpg",
        media_type="image",
        caption=caption,
        quality_status=quality,
        deleted_at=utcnow() if deleted else None,
    )
    db.add(row)
    await db.commit()
    return row


class TestTaskBatchManifest:
    def test_merge_ids_across_retries(self):
        task_id = 9001
        first = record_task_imported_ids(task_id, ["a", "b"])
        second = record_task_imported_ids(task_id, ["b", "c"])
        assert first == second
        assert load_task_import_ids(task_id) == ["a", "b", "c"]
        assert second.is_file()
        assert second.parent.name == "import_batches"


class TestSpiderXhsTaskResults:
    async def test_results_include_quality_counts_filters_and_gone(self, client):
        async with async_session() as db:
            task = await _make_task(db, imported=4)
            await _make_insp(db, "s-approved", quality="approved")
            await _make_insp(db, "s-pending", quality="pending", author="另一博主")
            await _make_insp(db, "s-rejected", quality="rejected")
            await _make_insp(db, "s-trash", quality="approved", deleted=True)
            record_task_imported_ids(
                task.id,
                ["s-approved", "s-pending", "s-rejected", "s-trash", "s-gone"],
            )
            task_id = task.id

        r = client.get(f"/api/spider-xhs/tasks/{task_id}/results")
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["has_batch"] is True
        assert data["counts"] == {
            "total": 5,
            "live": 3,
            "trash": 1,
            "gone": 1,
            "pending": 1,
            "approved": 1,
            "rejected": 1,
        }
        states = {item["id"]: item["state"] for item in data["items"]}
        assert states == {
            "s-approved": "approved",
            "s-pending": "pending",
            "s-rejected": "rejected",
            "s-trash": "trash",
            "s-gone": "gone",
        }
        assert {item["name"] for item in data["authors"]} == {"测试博主", "另一博主"}

        r = client.get(f"/api/spider-xhs/tasks/{task_id}/results?state=approved")
        assert r.status_code == 200
        assert [item["id"] for item in r.json()["items"]] == ["s-approved"]

        r = client.get(f"/api/spider-xhs/tasks/{task_id}/results?author=另一博主")
        assert [item["id"] for item in r.json()["items"]] == ["s-pending"]

    async def test_results_missing_batch_and_unknown_task(self, client):
        async with async_session() as db:
            task = await _make_task(db)
            task_id = task.id
        r = client.get(f"/api/spider-xhs/tasks/{task_id}/results")
        assert r.status_code == 200
        assert r.json()["items"] == []
        assert r.json()["has_batch"] is False

        r = client.get("/api/spider-xhs/tasks/999999/results")
        assert r.status_code == 404


class TestSpiderXhsQualityActions:
    async def test_quality_check_only_submits_pending_batch_materials(self, client):
        async with async_session() as db:
            task = await _make_task(db, imported=3)
            await _make_insp(db, "q-pending-1")
            await _make_insp(db, "q-pending-2")
            await _make_insp(db, "q-approved", quality="approved")
            record_task_imported_ids(task.id, ["q-pending-1", "q-pending-2", "q-approved"])
            task_id = task.id

        r = client.post(
            f"/api/spider-xhs/tasks/{task_id}/quality-check",
            json={"ids": ["q-pending-1", "q-approved"]},
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["count"] == 1
        async with async_session() as db:
            qtask = await db.get(TaskQueue, data["task_id"])
            assert qtask is not None and qtask.type == "quality_check"
            assert (qtask.result or {}).get("inspiration_ids") == ["q-pending-1"]

    async def test_analyze_only_approved_and_skips_inflight(self, client):
        async with async_session() as db:
            task = await _make_task(db, imported=3)
            await _make_insp(db, "a-approved", quality="approved")
            await _make_insp(db, "a-pending", quality="pending")
            await _make_insp(db, "a-rejected", quality="rejected")
            record_task_imported_ids(task.id, ["a-approved", "a-pending", "a-rejected"])
            task_id = task.id

        r = client.post(f"/api/spider-xhs/tasks/{task_id}/analyze")
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["count"] == 1
        assert data["skipped_not_approved"] == 2
        async with async_session() as db:
            atask = await db.get(TaskQueue, data["task_id"])
            assert atask is not None and atask.type == "batch_analyze"
            assert (atask.result or {}).get("inspiration_ids") == ["a-approved"]
            assert (atask.result or {}).get("auto_delete_no_content") is False

    async def test_analyze_requires_approved(self, client):
        async with async_session() as db:
            task = await _make_task(db, imported=1)
            await _make_insp(db, "only-pending", quality="pending")
            record_task_imported_ids(task.id, ["only-pending"])
            task_id = task.id

        r = client.post(f"/api/spider-xhs/tasks/{task_id}/analyze")
        assert r.status_code == 400
        assert "质量审查" in r.json()["detail"]

    async def test_generic_analysis_endpoints_also_enforce_quality_gate(self, client, monkeypatch):
        async with async_session() as db:
            await _make_insp(db, "g-pending", quality="pending")
            await _make_insp(db, "g-approved", quality="approved")
            await _make_insp(
                db,
                "g-normal",
                quality="pending",
                source_platform_id="manual-legacy",
            )

        r = client.post("/api/ai/analyze/g-pending")
        assert r.status_code == 400
        assert "质量审查" in r.json()["detail"]

        async def _offline():
            return True, None

        from app.routers import ai_analysis as router

        monkeypatch.setattr(router, "_check_ollama_before_analysis", _offline)
        r = client.post("/api/ai/batch-analyze", json=["g-pending", "g-approved", "g-normal"])
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["count"] == 2
        async with async_session() as db:
            atask = await db.get(TaskQueue, data["task_id"])
            ids = set((atask.result or {}).get("inspiration_ids") or [])
            assert ids == {"g-approved", "g-normal"}
