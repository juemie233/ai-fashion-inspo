"""存量袜类/鞋靴 item_type 颜色恢复迁移测试（dry-run / apply）。"""

from __future__ import annotations

import json

from sqlalchemy import select

from app.database import async_session
from app.models.inspiration import AIAnalysisLog, AIAnalysisTag, Inspiration
from app.models.tag import InspirationTag, Tag, TagAlias
from app.models.task import PendingVectorBackfill
from app.services.tag_color_restore import (
    apply_color_restore,
    dry_run_color_restore,
)


async def _tag(name: str, category: str = "item_type") -> Tag:
    async with async_session() as db:
        tag = Tag(name=name, category=category, source="ai_generated")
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


async def _log(insp_id: str, raw_response: str) -> int:
    async with async_session() as db:
        log = AIAnalysisLog(
            inspiration_id=insp_id,
            model_name="m",
            log_type="analysis",
            apply_tags=True,
            raw_response=raw_response,
        )
        db.add(log)
        await db.commit()
        await db.refresh(log)
        return log.id


async def _snapshot(log_id: int, tag_id: int, confidence: float = 0.8) -> None:
    async with async_session() as db:
        db.add(
            AIAnalysisTag(
                log_id=log_id, tag_id=tag_id, confidence=confidence
            )
        )
        await db.commit()


async def test_dry_run_and_apply_color_restore(client, tmp_path):
    """主链路：精确匹配、候选近似匹配、多数投票、平票/无日志保留、别名清理。"""
    white = await _tag("白色", "color")
    black = await _tag("黑色", "color")
    base_tights = await _tag("连裤袜")
    base_loafer = await _tag("乐福鞋")
    base_heels = await _tag("高跟鞋")
    base_knee = await _tag("过膝袜")
    existing_target = await _tag("黑色连裤袜")
    old_tag = await _tag("旧标签")
    async with async_session() as db:
        db.add(TagAlias(tag_id=old_tag.id, alias="白色连裤袜"))
        await db.commit()

    for insp_id in ("r1", "r2", "r3", "r4"):
        await _insp(insp_id)

    # r1：精确匹配（已带颜色 type）→ 白色连裤袜 / 黑色乐福鞋 / 红色高跟鞋
    await _link("r1", base_tights.id)
    await _link("r1", base_loafer.id)
    await _link("r1", base_heels.id)
    log1 = await _log(
        "r1",
        json.dumps(
            {
                "items": [
                    {"type": "白色连裤袜", "color": "白色"},
                    {"type": "黑色乐福鞋", "color": "黑色"},
                    {"type": "红色高跟鞋", "color": "红色"},
                ]
            },
            ensure_ascii=False,
        ),
    )
    await _snapshot(log1, base_tights.id)
    await _snapshot(log1, base_loafer.id)
    await _snapshot(log1, base_heels.id)
    await _snapshot(log1, white.id)
    await _snapshot(log1, black.id)

    # r2：原始 type 只有基础名 + color 字段；目标标签已存在且已有手动关联
    await _link("r2", base_tights.id)
    await _link("r2", existing_target.id, confidence=0.95, source="manual")
    log2 = await _log(
        "r2",
        json.dumps(
            {"items": [{"type": "连裤袜", "color": "黑色"}]}, ensure_ascii=False
        ),
    )
    await _snapshot(log2, base_tights.id)
    await _snapshot(log2, existing_target.id)

    # r3：视频多帧多数投票（白 2 : 黑 1）→ 白色过膝袜
    await _link("r3", base_knee.id)
    await _log(
        "r3",
        "[帧 1] " + json.dumps({"items": [{"type": "白色过膝袜", "color": "白色"}]}, ensure_ascii=False)
        + "\n----\n[帧 2] "
        + json.dumps({"items": [{"type": "黑色过膝袜", "color": "黑色"}]}, ensure_ascii=False)
        + "\n----\n[帧 3] "
        + json.dumps({"items": [{"type": "白色过膝袜", "color": "白色"}]}, ensure_ascii=False),
    )

    # r4：无日志 → 保留基础关联
    await _link("r4", base_heels.id)

    async with async_session() as db:
        dry = await dry_run_color_restore(db)

    assert dry["base_tags"] == 4
    assert dry["base_links_total"] == 6
    assert dry["resolved_links"] == 5  # r1 三个 + r2 一个 + r3 一个
    assert dry["unresolved_links"] == 1  # r4 无日志
    assert dry["ambiguous_links"] == 0
    assert dry["target_tags_total"] == 5
    assert dry["target_tags_existing"] == 1
    assert dry["target_tags_to_create"] == 4
    assert dry["removed_aliases"] == 1
    assert dry["affected_inspirations"] == 3

    backup_path = tmp_path / "tag_color_restore_backup.json"
    async with async_session() as db:
        result = await apply_color_restore(db, backup_path=backup_path)

    assert result["links_moved"] == 5
    assert result["target_tags_created"] == 4
    assert result["aliases_removed"] == 1
    assert result["legacy_tags_marked"] == 4
    assert result["vector_pending_added"] == 3
    assert backup_path.exists()
    backup = json.loads(backup_path.read_text(encoding="utf-8"))
    assert backup["summary"]["links_moved"] == 5
    assert backup["removed_aliases"][0]["alias"] == "白色连裤袜"

    async with async_session() as db:
        tags_by_name = {
            tag.name: tag for tag in (await db.execute(select(Tag))).scalars().all()
        }
        assert tags_by_name["白色连裤袜"].category == "item_type"
        assert tags_by_name["白色连裤袜"].source == "ai_generated"
        assert tags_by_name["白色连裤袜"].is_legacy is False
        assert tags_by_name["红色高跟鞋"].category == "item_type"
        for base_name in ("连裤袜", "乐福鞋", "高跟鞋", "过膝袜"):
            assert tags_by_name[base_name].is_legacy is True
        alias_names = {
            alias
            for alias in (await db.execute(select(TagAlias.alias))).scalars().all()
        }
        assert "白色连裤袜" not in alias_names

    async with async_session() as db:
        r1_tags = {
            tag.name
            for tag in (
                await db.execute(
                    select(Tag)
                    .join(InspirationTag, InspirationTag.tag_id == Tag.id)
                    .where(InspirationTag.inspiration_id == "r1")
                )
            ).scalars().all()
        }
        assert {"白色连裤袜", "黑色乐福鞋", "红色高跟鞋"} <= r1_tags
        assert not ({"连裤袜", "乐福鞋", "高跟鞋"} & r1_tags)

        r2_rows = (
            await db.execute(
                select(Tag.name, InspirationTag.confidence, InspirationTag.source)
                .join(InspirationTag, InspirationTag.tag_id == Tag.id)
                .where(InspirationTag.inspiration_id == "r2")
            )
        ).all()
        assert r2_rows == [("黑色连裤袜", 0.95, "manual")]

        r3_tags = {
            tag
            for tag in (
                await db.execute(
                    select(Tag.name)
                    .join(InspirationTag, InspirationTag.tag_id == Tag.id)
                    .where(InspirationTag.inspiration_id == "r3")
                )
            ).scalars().all()
        }
        assert r3_tags == {"白色过膝袜"}

        r4_tags = {
            tag
            for tag in (
                await db.execute(
                    select(Tag.name)
                    .join(InspirationTag, InspirationTag.tag_id == Tag.id)
                    .where(InspirationTag.inspiration_id == "r4")
                )
            ).scalars().all()
        }
        assert r4_tags == {"高跟鞋"}

    async with async_session() as db:
        log1_names = {
            tag
            for tag in (
                await db.execute(
                    select(Tag.name)
                    .join(AIAnalysisTag, AIAnalysisTag.tag_id == Tag.id)
                    .where(AIAnalysisTag.log_id == log1)
                )
            ).scalars().all()
        }
        assert {"白色连裤袜", "黑色乐福鞋", "红色高跟鞋"} <= log1_names
        assert not ({"连裤袜", "乐福鞋", "高跟鞋"} & log1_names)

        log2_rows = (
            await db.execute(
                select(Tag.name)
                .join(AIAnalysisTag, AIAnalysisTag.tag_id == Tag.id)
                .where(AIAnalysisTag.log_id == log2)
            )
        ).scalars().all()
        assert list(log2_rows).count("黑色连裤袜") == 1
        assert "连裤袜" not in log2_rows

        pending = {
            iid
            for iid in (
                await db.execute(select(PendingVectorBackfill.inspiration_id))
            ).scalars().all()
        }
        assert pending == {"r1", "r2", "r3"}

    # 幂等：再次执行无迁移计划（r4 无日志仍保留，但不产生新变更）
    async with async_session() as db:
        again = await apply_color_restore(db)
    assert again["links_moved"] == 0
    assert again["target_tags_created"] == 0


async def test_ambiguous_tie_keeps_base_link(client):
    """同一日志内多颜色平票 → 不猜测，基础关联保留。"""
    knee = await _tag("长筒袜")
    await _insp("tie1")
    await _link("tie1", knee.id)
    await _log(
        "tie1",
        "[帧 1] "
        + json.dumps({"items": [{"type": "白色长筒袜", "color": "白色"}]}, ensure_ascii=False)
        + "\n----\n[帧 2] "
        + json.dumps({"items": [{"type": "黑色长筒袜", "color": "黑色"}]}, ensure_ascii=False),
    )

    async with async_session() as db:
        dry = await dry_run_color_restore(db)
    assert dry["ambiguous_links"] == 1
    assert dry["resolved_links"] == 0
    assert dry["target_tags_total"] == 0

    async with async_session() as db:
        result = await apply_color_restore(db)
    assert result["links_moved"] == 0
    async with async_session() as db:
        names = (
            await db.execute(
                select(Tag.name)
                .join(InspirationTag, InspirationTag.tag_id == Tag.id)
                .where(InspirationTag.inspiration_id == "tie1")
            )
        ).scalars().all()
    assert names == ["长筒袜"]
