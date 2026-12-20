"""标签体系深度审查修复回归测试（回滚/批量编辑/颜色剥离/网络图/历史/名称校验）。"""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.database import async_session
from app.models.inspiration import AIAnalysisLog, AIAnalysisTag, Inspiration
from app.models.tag import InspirationTag, Tag
from app.models.tag_history import TagHistory
from app.services.tag_batch_edit import batch_edit_tags
from app.services.tag_color_restore import _resolve_color
from app.services.tag_color_strip import _ensure_color_links, apply_color_strip
from app.services.tag_crud import get_or_create_tag, merge_tags
from app.services.tag_graph import analyze_tag_network
from app.services.tag_history_service import rollback_history


async def _tag(name: str, category: str = "item_type", source: str = "ai_generated") -> Tag:
    async with async_session() as db:
        tag = Tag(name=name, category=category, source=source)
        db.add(tag)
        await db.commit()
        await db.refresh(tag)
        return tag


async def _insp(insp_id: str) -> None:
    async with async_session() as db:
        db.add(
            Inspiration(
                id=insp_id,
                source_type="douyin",
                file_path=f"images/x/{insp_id}.jpg",
                media_type="image",
                quality_status="approved",
            )
        )
        await db.commit()


async def _link(
    insp_id: str,
    tag_id: int,
    *,
    confidence: float = 0.8,
    source: str = "ai_generated",
) -> None:
    async with async_session() as db:
        db.add(
            InspirationTag(
                inspiration_id=insp_id,
                tag_id=tag_id,
                confidence=confidence,
                source=source,
            )
        )
        await db.commit()


async def test_rollback_move_preserves_later_rename(client):
    """回滚 move 只恢复 parent_id，不能覆盖之后对名称的修改。"""
    parent = client.post("/api/tags", json={"name": "层级父标签", "category": "style"}).json()
    child = client.post("/api/tags", json={"name": "层级子标签", "category": "style"}).json()
    r = client.post(
        "/api/tags/move",
        json={"moves": [{"tag_id": child["id"], "parent_id": parent["id"]}]},
    )
    assert r.status_code == 200 and r.json()["moved"] == 1
    r = client.patch(f"/api/tags/{child['id']}", json={"name": "层级子标签改名"})
    assert r.status_code == 200

    rows = client.get("/api/tags/history").json()["items"]
    move_row = next(row for row in rows if row["operation"] == "move")
    async with async_session() as db:
        await rollback_history(db, move_row["id"])

    async with async_session() as db:
        tag = await db.get(Tag, child["id"])
        assert tag is not None
        assert tag.name == "层级子标签改名"
        assert tag.parent_id is None


async def test_rollback_rename_preserves_later_category_change(client):
    """回滚 rename 只恢复名称，不能覆盖之后修改的类别。"""
    tag = client.post("/api/tags", json={"name": "回滚原标签名", "category": "style"}).json()
    r = client.patch(f"/api/tags/{tag['id']}", json={"name": "回滚新标签名"})
    assert r.status_code == 200
    r = client.patch(f"/api/tags/{tag['id']}", json={"category": "color"})
    assert r.status_code == 200

    rows = client.get("/api/tags/history").json()["items"]
    rename_row = next(row for row in rows if row["operation"] == "rename")
    async with async_session() as db:
        await rollback_history(db, rename_row["id"])

    async with async_session() as db:
        restored = await db.get(Tag, tag["id"])
        assert restored is not None
        assert restored.name == "回滚原标签名"
        assert restored.category == "color"


async def test_batch_edit_merge_before_rename_name_release(client):
    """合并释放的旧名可被同批改名复用：先 merge 再两阶段改名，不触发唯一约束冲突。"""
    foo = await _tag("foo", "style")
    bar = await _tag("bar", "style")
    baz = await _tag("baz", "style")
    rules = [
        {"type": "regex_replace", "pattern": "^foo$", "replacement": "bar"},
        {"type": "regex_replace", "pattern": "^baz$", "replacement": "foo"},
    ]
    async with async_session() as db:
        result = await batch_edit_tags(db, rules, dry_run=False)

    assert result["errors"] == []
    async with async_session() as db:
        names = {
            tag.name: tag.id
            for tag in (await db.execute(select(Tag))).scalars().all()
        }
    assert names.get("bar") == bar.id
    assert names.get("foo") == baz.id
    assert "baz" not in names
    assert foo.id not in names.values()


async def test_batch_edit_invalid_template_reports_value_error(client):
    """非法捕获组模板/替换串返回 ValueError（400），不能抛裸 re.error 500。"""
    await _tag("白色毛衣", "item_type")
    async with async_session() as db:
        with pytest.raises(ValueError, match="模板"):
            await batch_edit_tags(
                db,
                [
                    {
                        "type": "regex_merge",
                        "pattern": r"^(.+)毛衣$",
                        "target_template": "$9",
                    }
                ],
                dry_run=True,
            )
        with pytest.raises(ValueError, match="模板|替换"):
            await batch_edit_tags(
                db,
                [
                    {
                        "type": "regex_replace",
                        "pattern": "毛衣",
                        "replacement": r"\9",
                    }
                ],
                dry_run=True,
            )


async def test_merge_rollback_restores_duplicate_link_metadata(client, upload):
    """重复关联回滚必须恢复原始 confidence / source，而不是默认 1.0/manual。"""
    source = await _tag("重复元数据源", "style", "ai_generated")
    target = await _tag("重复元数据目标", "style", "manual")
    insp_id = upload().json()["id"]
    await _link(insp_id, source.id, confidence=0.35, source="ai_generated")
    await _link(insp_id, target.id, confidence=0.9, source="manual")

    async with async_session() as db:
        await merge_tags(db, source.id, target.id)
    async with async_session() as db:
        row = (
            await db.execute(
                select(TagHistory).where(TagHistory.operation == "merge")
            )
        ).scalars().first()
        assert row is not None
        await rollback_history(db, row.id)

    async with async_session() as db:
        link = (
            await db.execute(
                select(InspirationTag).where(
                    InspirationTag.inspiration_id == insp_id,
                    InspirationTag.tag_id == source.id,
                )
            )
        ).scalar_one()
    assert link.confidence == pytest.approx(0.35)
    assert link.source == "ai_generated"


async def test_color_strip_rollback_restores_snapshots_and_duplicate_metadata(client):
    """颜色剥离整批回滚：恢复源标签快照/重复关联元数据，删除新增颜色与目标快照。"""
    await _tag("蓝色", "color")
    target = await _tag("针织开衫", "item_type")
    source = await _tag("蓝色针织开衫", "item_type")
    await _insp("cs1")
    await _link("cs1", target.id, confidence=0.9, source="manual")
    await _link("cs1", source.id, confidence=0.4, source="ai_generated")
    async with async_session() as db:
        log = AIAnalysisLog(
            inspiration_id="cs1",
            model_name="m",
            log_type="analysis",
            apply_tags=True,
            raw_response='{"items": [{"type": "蓝色针织开衫", "color": "蓝色"}]}',
        )
        db.add(log)
        await db.flush()
        db.add(
            AIAnalysisTag(
                log_id=log.id,
                tag_id=source.id,
                confidence=0.66,
                created_at=datetime(2026, 12, 1, 8, 0, 0),
            )
        )
        await db.commit()
        log_id = log.id

    async with async_session() as db:
        result = await apply_color_strip(db, category="item_type")
    assert result["merged"] == 1

    async with async_session() as db:
        row = (
            await db.execute(
                select(TagHistory).where(TagHistory.operation == "color_strip")
            )
        ).scalars().first()
        assert row is not None
        await rollback_history(db, row.id)

    async with async_session() as db:
        restored = await db.get(Tag, source.id)
        assert restored is not None and restored.name == "蓝色针织开衫"
        source_link = (
            await db.execute(
                select(InspirationTag).where(
                    InspirationTag.inspiration_id == "cs1",
                    InspirationTag.tag_id == source.id,
                )
            )
        ).scalar_one()
        assert source_link.confidence == pytest.approx(0.4)
        assert source_link.source == "ai_generated"
        snapshots = (
            await db.execute(
                select(Tag.name, AIAnalysisTag.confidence, AIAnalysisTag.created_at)
                .join(Tag, Tag.id == AIAnalysisTag.tag_id)
                .where(AIAnalysisTag.log_id == log_id)
            )
        ).all()
    assert len(snapshots) == 1
    name, conf, created_at = snapshots[0]
    assert name == "蓝色针织开衫"
    assert conf == pytest.approx(0.66)
    assert created_at.replace(tzinfo=None) == datetime(2026, 12, 1, 8, 0, 0)


async def test_whitespace_tag_name_rejected(client):
    """空白名称不能把已有标签改成空名，get_or_create_tag 也拒绝空名。"""
    tag = client.post("/api/tags", json={"name": "空白名校验", "category": "style"}).json()
    r = client.patch(f"/api/tags/{tag['id']}", json={"name": "   "})
    assert r.status_code == 400
    async with async_session() as db:
        unchanged = await db.get(Tag, tag["id"])
        assert unchanged is not None and unchanged.name == "空白名校验"
        with pytest.raises(HTTPException) as exc:
            await get_or_create_tag(db, "   ", "style")
        assert exc.value.status_code == 400


async def test_grouped_tags_include_is_legacy(client):
    """标签分组接口返回 is_legacy，前端 legacy 标记才有数据来源。"""
    async with async_session() as db:
        db.add(Tag(name="旧版标签", category="style", is_legacy=True))
        await db.commit()
    groups = client.get("/api/tags").json()
    item = next(
        tag
        for group in groups
        for tag in group["tags"]
        if tag["name"] == "旧版标签"
    )
    assert item["is_legacy"] is True


async def test_graph_resume_ignores_stale_node_state(client):
    """恢复状态与当前共现图节点集合不匹配时必须重算，不能按旧下标错配社区。"""
    a = await _tag("图标签甲", "style")
    b = await _tag("图标签乙", "style")
    for i in range(2):
        await _insp(f"graph{i}")
        await _link(f"graph{i}", a.id)
        await _link(f"graph{i}", b.id)
    async with async_session() as db:
        from app.services.task_runners.tag_graph import create_tag_network_analyze_task

        task = await create_tag_network_analyze_task(db, limit=10, min_count=2)
        task.stage_state = {
            "stage": "betweenness_centrality",
            "progress": 90,
            "iteration": 0,
            "labels": {"0": 99, "1": 99},
            "sources_processed": 100,
            "betweenness_partial": {"0": 0.5, "1": 0.5},
            "node_ids": [999999, 999998],
            "graph_signature": "stale",
        }
        await db.commit()
        result = await analyze_tag_network(
            db,
            task.id,
            limit=10,
            min_count=2,
            resume_from_state=task.stage_state,
        )
    assert result is not None
    assert len(result["nodes"]) == 2
    assert all(node["community"] != 99 for node in result["nodes"])
    assert {c["size"] for c in result["communities"]} == {2}


async def test_history_compact_list_and_detail(client):
    """大历史列表 compact 不内联快照，详情接口返回完整 before/after/meta。"""
    ids = list(range(1, 202))
    async with async_session() as db:
        row = TagHistory(
            batch_id="compact-test",
            operation="delete",
            tag_ids=json.dumps(ids),
            before_snapshot=json.dumps({"1": {"name": "甲"}}),
            after_snapshot=json.dumps({"1": {"deleted": True, "name": "甲"}}),
            meta=json.dumps({"k": "v"}),
        )
        db.add(row)
        await db.commit()
        row_id = row.id

    listed = client.get("/api/tags/history", params={"compact": True}).json()["items"]
    item = next(x for x in listed if x["id"] == row_id)
    assert item["truncated"] is True
    assert item["before"] == {} and item["after"] == {} and item["meta"] is None

    detail = client.get(f"/api/tags/history/{row_id}").json()
    assert detail["truncated"] is False
    assert detail["before"] == {"1": {"name": "甲"}}
    assert detail["after"] == {"1": {"deleted": True, "name": "甲"}}
    assert detail["meta"] == {"k": "v"}
    assert client.get("/api/tags/history/9999999").status_code == 404


def test_color_restore_requires_stronger_name_match():
    """存量迁移相似度至少 2 字公共子串，不能凭单个「袜」把过膝袜颜色套到连裤袜。"""
    assert _resolve_color(
        "连裤袜", [[("过膝长筒袜", "白色", "白色过膝长筒袜")]]
    ) == (None, "unresolved")
    assert _resolve_color(
        "连裤袜", [[("连裤袜", "白色", "白色连裤袜")]]
    ) == ("白色", "resolved")


async def test_color_ensure_links_does_not_mark_existing_non_color_tag_created(client):
    """已有非 color 同名标签不能被记为本次新建（否则回滚会误删）。"""
    async with async_session() as db:
        free_tag = Tag(name="白色", category="free")
        source = Tag(name="白色衬衫", category="item_type")
        db.add_all([free_tag, source])
        await db.commit()
        await db.refresh(free_tag)
        await db.refresh(source)
        info = await _ensure_color_links(
            db,
            [{"action": "rename", "color": "白色", "tag": source}],
            {source.id: []},
        )
    assert free_tag.id not in info["created_tag_ids"]
    assert info["created_tag_ids"] == []


async def test_merge_batch_and_scan_reject_invalid_payload_values(client):
    """merge-batch 非法 source_ids、NaN 阈值、Infinity 整数都不能 500。"""
    await _tag("批量占位标签", "style")
    target = await _tag("批量目标", "style")
    r = client.post(
        "/api/tags/merge-batch",
        json={"source_ids": [True, {"bad": 1}, "x"], "target_id": target.id},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["merged"] == 0
    assert len(body["failed"]) == 3

    r = client.post("/api/tags/health/scan", json={"duplicate_threshold": "NaN"})
    assert r.status_code == 400
    r = client.post("/api/tags/network/analyze", json={"limit": "Infinity"})
    assert r.status_code == 400


async def test_graph_state_serialization_roundtrip():
    """阶段状态序列化保留 node_ids / graph_signature。"""
    from app.services.tag_graph import TagNetworkState

    state = TagNetworkState(
        stage="community_detection",
        progress=55,
        labels={0: 1},
        node_ids=[10, 20],
        graph_signature="sig",
    )
    restored = TagNetworkState.from_dict(json.loads(json.dumps(state.to_dict())))
    assert restored.node_ids == [10, 20]
    assert restored.graph_signature == "sig"
    assert restored.labels == {0: 1}
