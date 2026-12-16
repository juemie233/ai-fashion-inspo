"""标签体系迁移：body_part 清理 + item_feature + 颜色前缀拆分。"""

from sqlalchemy import select

from app.database import async_session
from app.models.inspiration import Inspiration
from app.models.tag import InspirationTag, Tag
from app.services.tag_taxonomy_migration import migrate_tag_taxonomy


async def test_taxonomy_migration_dry_run_then_apply_and_idempotent(client):
    async with async_session() as db:
        db.add_all(
            [
                Inspiration(
                    id="mig1",
                    source_type="manual_upload",
                    file_path="images/mig1.jpg",
                    media_type="image",
                ),
                Tag(name="黑色", category="color", source="seed"),
                Tag(name="测试挂绳", category="body_part", source="ai_generated"),
                Tag(name="测试短裤", category="body_part", source="ai_generated"),
                Tag(name="黑色测试短裤", category="item_type", source="ai_generated"),
            ]
        )
        await db.flush()
        item_tag = (
            await db.execute(select(Tag).where(Tag.name == "黑色测试短裤"))
        ).scalar_one()
        db.add(
            InspirationTag(
                inspiration_id="mig1",
                tag_id=item_tag.id,
                confidence=0.8,
                source="ai_generated",
            )
        )
        await db.commit()

    async with async_session() as db:
        preview = await migrate_tag_taxonomy(db, apply=False)
    assert preview["mode"] == "dry-run"
    assert preview["body_part"]["total"] == 2
    assert preview["body_part"]["by_target"] == {
        "item_feature": 1,
        "item_type": 1,
    }
    async with async_session() as db:
        assert (
            await db.execute(select(Tag.category).where(Tag.name == "测试挂绳"))
        ).scalar_one() == "body_part"

    async with async_session() as db:
        result = await migrate_tag_taxonomy(db, apply=True)
    assert result["mode"] == "apply"
    assert result["body_part"]["by_target"] == {
        "item_feature": 1,
        "item_type": 1,
    }

    async with async_session() as db:
        cats = {
            name: category
            for name, category in (
                await db.execute(select(Tag.name, Tag.category))
            ).all()
        }
        assert cats["测试挂绳"] == "item_feature"
        assert cats["测试短裤"] == "item_type"
        assert "黑色测试短裤" not in cats
        links = (
            await db.execute(
                select(Tag.name, InspirationTag.source, InspirationTag.confidence)
                .join(Tag, Tag.id == InspirationTag.tag_id)
                .where(InspirationTag.inspiration_id == "mig1")
            )
        ).all()
    names = {name for name, _source, _conf in links}
    assert names == {"测试短裤", "黑色"}
    assert all(source == "ai_generated" for _name, source, _conf in links)

    # 幂等：再跑一次不再产生迁移
    async with async_session() as db:
        again = await migrate_tag_taxonomy(db, apply=True)
    assert again["body_part"]["total"] == 0
    assert again["color_strip"]["merged"] == 0
    assert again["color_strip"]["renamed"] == 0


async def test_taxonomy_migration_promotes_item_base_and_skips_protected(client):
    """item_type 颜色标签的基础名在 design_detail 时，按规则提升；保护词不误改。"""
    async with async_session() as db:
        db.add_all(
            [
                Tag(name="白色", category="color", source="seed"),
                Tag(name="测试半身裙", category="design_detail", source="ai_generated"),
                Tag(name="白色测试半身裙", category="item_type", source="ai_generated"),
                Tag(name="泡泡袖", category="design_detail", source="ai_generated"),
                Tag(name="白色泡泡袖", category="item_type", source="ai_generated"),
            ]
        )
        await db.commit()

    async with async_session() as db:
        await migrate_tag_taxonomy(db, apply=True)

    async with async_session() as db:
        cats = {
            name: category
            for name, category in (
                await db.execute(select(Tag.name, Tag.category))
            ).all()
        }
    assert cats["测试半身裙"] == "item_type"
    assert "白色测试半身裙" not in cats
    # 真正的款式细节保留在 design_detail，对应彩色标签留待人工确认
    assert cats["泡泡袖"] == "design_detail"
    assert cats["白色泡泡袖"] == "item_type"
