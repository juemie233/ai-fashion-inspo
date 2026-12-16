"""标签体系分类迁移（2026-12-16）：body_part 清理 + item_feature + 颜色剥离。"""

from __future__ import annotations

import logging
from collections import Counter

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tag import Tag
from app.services.tag_color_strip import (
    apply_color_strip,
    build_color_prefixes,
    dry_run_color_strip,
)

logger = logging.getLogger(__name__)

FEATURE_CATEGORY = "item_feature"
PATTERN_TO_MATERIAL = frozenset({"格纹", "条纹", "碎花"})
# 这些基础词本身是真正的款式细节/风格，不因颜色拆分强行改成 item_type；
# 其对应的颜色前缀 item_type 标签保留给下一次人工判断，避免误伤 design_detail。
PROTECTED_ITEM_BASE_NAMES = frozenset(
    {"泡泡袖", "水手领", "毛绒领", "荷叶边裙摆", "短袖", "长袖", "汉服"}
)
_CHUNK_SIZE = 500


def _base_item_name(name: str, color_prefixes: list[str]) -> str:
    """剥离 item_type 名称中最长的颜色前缀；无前缀返回原名。"""
    for prefix in color_prefixes:
        if len(name) > len(prefix) and name.startswith(prefix):
            return name[len(prefix) :]
    return name


async def plan_body_part_reclassification(db: AsyncSession) -> dict:
    """计算 body_part 存量重分类计划（dry-run 与 apply 共用）。"""
    prefixes = await build_color_prefixes(db)
    item_names = (
        await db.execute(select(Tag.name).where(Tag.category == "item_type"))
    ).scalars().all()
    base_names = {
        base
        for name in item_names
        if (base := _base_item_name(name, prefixes)) and base != name
    }
    tags = (
        await db.execute(select(Tag).where(Tag.category == "body_part"))
    ).scalars().all()
    plans: list[tuple[Tag, str, str]] = []  # (tag, new_category, reason)
    for tag in tags:
        if tag.name in PATTERN_TO_MATERIAL:
            plans.append((tag, "material", "pattern_to_material"))
        elif tag.name in base_names:
            plans.append((tag, "item_type", "item_base_to_item_type"))
        else:
            plans.append((tag, FEATURE_CATEGORY, "features_to_item_feature"))
    # 三个图案词若历史上已被种子/其它路径写进 color/item_feature，也统一归 material。
    extra_pattern_tags = (
        await db.execute(
            select(Tag).where(
                Tag.name.in_(PATTERN_TO_MATERIAL),
                Tag.category.in_(("color", FEATURE_CATEGORY)),
            )
        )
    ).scalars().all()
    for tag in extra_pattern_tags:
        plans.append((tag, "material", "pattern_to_material"))
    # 历史 item_type 颜色标签的基础名有时落在 design_detail/material/fit；
    # 这些基础词若不改到 item_type，颜色剥离会因「跨类别撞名」跳过。除真正
    # 的款式细节/风格保护词外，统一把基础名单品归到 item_type（不改变其关联）。
    cross_base_tags = (
        await db.execute(
            select(Tag).where(
                Tag.name.in_(base_names),
                Tag.category.in_(("design_detail", "material", "fit", "item_feature")),
            )
        )
    ).scalars().all()
    for tag in cross_base_tags:
        if tag.name in PROTECTED_ITEM_BASE_NAMES or tag.category == "style":
            continue
        plans.append((tag, "item_type", "item_base_to_item_type"))
    by_target = Counter(plan[1] for plan in plans)
    samples = [
        {
            "id": tag.id,
            "name": tag.name,
            "from": tag.category,
            "to": target,
            "reason": reason,
        }
        for tag, target, reason in plans[:30]
    ]
    return {
        "total": len(plans),
        "by_target": dict(by_target),
        "base_item_names": len(base_names),
        "samples": samples,
        "_plans": plans,
    }


async def apply_body_part_reclassification(db: AsyncSession) -> dict:
    """应用 body_part 清理：图案→material、单品基础名→item_type、其余→item_feature。"""
    plan = await plan_body_part_reclassification(db)
    plans = plan["_plans"]
    if not plans:
        return {k: v for k, v in plan.items() if k != "_plans"}

    grouped: dict[str, list[int]] = {}
    for tag, target, _reason in plans:
        grouped.setdefault(target, []).append(tag.id)
    for target, ids in grouped.items():
        for start in range(0, len(ids), _CHUNK_SIZE):
            chunk = ids[start : start + _CHUNK_SIZE]
            await db.execute(
                update(Tag).where(Tag.id.in_(chunk)).values(category=target)
            )
    await db.commit()

    from app.services.audit_service import record_audit_log

    await record_audit_log(
        action="tag_taxonomy_migration",
        target_type="tags",
        count=len(plans),
        detail=(
            f"body_part 清理：{plan['by_target']}；"
            "颜色剥离见同批 color_strip 操作历史"
        ),
    )
    return {
        "total": plan["total"],
        "by_target": plan["by_target"],
        "base_item_names": plan["base_item_names"],
        "samples": plan["samples"],
    }


async def migrate_tag_taxonomy(db: AsyncSession, *, apply: bool = False) -> dict:
    """执行标签体系迁移（默认 dry-run）。"""
    if not apply:
        body_plan = await plan_body_part_reclassification(db)
        color_preview = await dry_run_color_strip(db, category="item_type")
        return {
            "mode": "dry-run",
            "body_part": {k: v for k, v in body_plan.items() if k != "_plans"},
            "color_strip_preview": color_preview,
        }

    body_result = await apply_body_part_reclassification(db)
    # 多轮剥离：个别标签可能叠了两个颜色前缀（如「粉色豹纹连衣裙」），
    # 第一轮剥出「豹纹连衣裙」后还需要再剥一次；最多 5 轮防止意外死循环。
    color_passes: list[dict] = []
    for _ in range(5):
        pass_result = await apply_color_strip(db, category="item_type")
        color_passes.append(pass_result)
        if pass_result["renamed"] == 0 and pass_result["merged"] == 0:
            break
    # 最后一轮允许跨类别合并：仅剩的少量前缀标签其基础名是真正的 design_detail/
    # style 词（短袖/泡泡袖/水手领/汉服等）。保留基础标签原类别，只把颜色前缀
    # 拆成 color 关联、把源 item_type 合并进基础标签，完成最后拆分。
    cross_pass = await apply_color_strip(
        db, category="item_type", allow_cross_category_merge=True
    )
    if cross_pass["renamed"] or cross_pass["merged"]:
        color_passes.append(cross_pass)
    color_result = {
        "category": "item_type",
        "total_scanned": color_passes[0]["total_scanned"] if color_passes else 0,
        "renamed": sum(p["renamed"] for p in color_passes),
        "merged": sum(p["merged"] for p in color_passes),
        "skipped": sum(p["skipped"] for p in color_passes),
        "alias_skipped": sum(p["alias_skipped"] for p in color_passes),
        "cross_category_skipped": sum(
            p["cross_category_skipped"] for p in color_passes
        ),
        "links_repointed": sum(p["links_repointed"] for p in color_passes),
        "color_links_added": sum(p["color_links_added"] for p in color_passes),
        "passes": len(color_passes),
        "batch_ids": [p["batch_id"] for p in color_passes if p["batch_id"]],
    }
    return {
        "mode": "apply",
        "body_part": body_result,
        "color_strip": color_result,
    }
