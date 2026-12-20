"""单品标签颜色剥离治理：item_type 标签名中的颜色前缀剥离 + 撞名合并。

背景：AI 历史打标曾把颜色写进单品名，形成「颜色×品类×细节」的笛卡尔积
（如「黑色尖头细跟高跟鞋」1937 次关联 vs「白色尖头细跟高跟鞋」241 次），
标签体系碎片化。本服务提供两段式治理：

- ``dry_run_color_strip``：只统计与预览（不写库），返回将被重命名/合并的
  标签数、预计重指向的关联行数、预计新增的颜色关联行数与「旧名→新名」样例；
- ``apply_color_strip``：单事务执行——剥离颜色前缀重命名；剥离后为空名跳过；
  新名与已有标签撞名时合并（关联行重指向、同素材双关联去重）；重命名/合并
  涉及的素材补建对应颜色标签的关联（去重，source=ai_generated）；整批写一条
  color_strip 操作历史（含关联/别名/颜色关联明细），可在历史记录整批回滚。

颜色前缀词表来自 color 类别标签名（长词优先匹配，如「米白色」先于「白色」），
与 AI 打标保存器（ai_tag_saver）把 items[].color 归入 color 类别的口径一致。

2026-12-19 起袜类/丝袜与鞋靴的最终 item_type 保留「颜色+单品」完整名
（如「白色连裤袜」「红色细跟高跟鞋」），本治理会跳过这两类标签。
"""

import logging

from sqlalchemy import delete, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.models.inspiration import AIAnalysisTag
from app.models.tag import InspirationTag, Tag, TagAlias
from app.services.tag_history_service import (
    new_batch_id,
    record_history,
    snapshot_tags,
)
from app.utils.tag_compliance import is_color_carry_item_type

logger = logging.getLogger(__name__)

# 2026-12-19 起袜类/丝袜与鞋靴的最终 item_type 保留「颜色+单品」完整名，
# 颜色剥离治理必须跳过这两类标签，避免把已恢复的颜色再次剥掉。
_COLOR_CARRY_SKIP_CATEGORY = "item_type"

# 补建颜色关联使用的来源与置信度（与 ai_tag_saver 的颜色落库口径一致）
_COLOR_LINK_SOURCE = "ai_generated"

"""单条 SQL 里 ``IN (...)`` 的参数个数上限。

SQLite 老版本硬上限是 999 个占位符，item_type 类别有上万个标签、相关素材更大，
一次性拼进 IN 会直接抛 ``sqlite3.OperationalError: too many SQL variables``
（实测 2026-10：这个治理接口在本库第一次真跑就炸在这里）。统一按 500 分片。
"""
_IN_CHUNK = 500


def _chunks(values: list, size: int = _IN_CHUNK):
    """把列表切成若干片（空列表返回不产生任何片）。"""
    for i in range(0, len(values), size):
        yield values[i : i + size]


_COLOR_LINK_CONFIDENCE = 0.85

# 不能作为颜色前缀剥离的词：单字颜色（「黑」会把「黑白竖条纹衬衫」剥成
# 「白竖条纹衬衫」）、无颜色语义词（「无」「透明」「浅色」等）都会制造残名。
_EXCLUDED_COLOR_PREFIXES = {
    "无", "无色", "透明", "透明色", "浅色", "浅色系", "深色",
    "多色", "彩色", "金属色",
}


async def build_color_prefixes(db: AsyncSession) -> list[str]:
    """从 color 类别标签名构建颜色前缀词表。

    按长度降序排列，保证「米白色」优先于「白色」被匹配（最长前缀优先）。
    """
    result = await db.execute(select(Tag.name).where(Tag.category == "color"))
    names = {
        name
        for (name,) in result.all()
        if name and len(name) >= 2 and name not in _EXCLUDED_COLOR_PREFIXES
    }
    return sorted(names, key=len, reverse=True)


def _strip_color_prefix(name: str, prefixes: list[str]) -> tuple[str, str | None]:
    """剥离标签名开头的颜色前缀，返回 (新名, 命中的颜色词)。

    新名为空（标签名本身就是颜色词）或无前缀命中时返回 (原名, None)。
    """
    for prefix in prefixes:
        if name.startswith(prefix) and len(name) > len(prefix):
            return name[len(prefix) :], prefix
    return name, None


async def _build_plans(
    db: AsyncSession,
    tags: list[Tag],
    prefixes: list[str],
    category: str,
    *,
    allow_cross_category_merge: bool = False,
) -> tuple[list[dict], int, int]:
    """计算全部标签的颜色剥离计划（含批内撞名解析）。

    计划项: {"tag", "old", "new", "color", "action": "rename"|"merge"|"skip",
             "target_id"}。
    撞名解析与 batch_edit 语义一致：先到先得（先改者占用新名），
    后到且目标已存在者转为合并；目标标签与参与标签不同类别时跳过
    （避免把单品标签合并进 body_part 等跨类别标签）；新名与既有别名同名时
    也跳过（别名会干扰别名归一化链路）。
    返回 (计划列表, 别名冲突跳过数, 跨类别冲突跳过数)。
    """
    all_tags = list((await db.execute(select(Tag))).scalars().all())
    tag_by_id = {t.id: t for t in all_tags}
    taken = {t.name: t.id for t in all_tags}  # 当前名 → 归属标签 id（随执行推进更新）
    alias_names = set((await db.execute(select(TagAlias.alias))).scalars().all())

    plans: list[dict] = []
    alias_skipped = 0
    cross_category_skipped = 0
    for tag in tags:
        if (
            category == _COLOR_CARRY_SKIP_CATEGORY
            and is_color_carry_item_type(tag.name)
        ):
            # 袜类/丝袜与鞋靴按新口径保留颜色完整名，不参与剥离
            plans.append(
                {
                    "tag": tag,
                    "old": tag.name,
                    "new": None,
                    "color": None,
                    "action": "skip",
                    "target_id": None,
                }
            )
            continue
        new_name, color = _strip_color_prefix(tag.name, prefixes)
        if color is None or not new_name.strip():
            plans.append(
                {"tag": tag, "old": tag.name, "new": None, "color": None, "action": "skip", "target_id": None}
            )
            continue
        owner_id = taken.get(new_name)
        if owner_id is not None and owner_id != tag.id:
            owner_tag = tag_by_id[owner_id]
            if owner_tag.category != category and not allow_cross_category_merge:
                # 新名被其它类别的标签占用：跳过，避免跨类别合并
                cross_category_skipped += 1
                plans.append(
                    {
                        "tag": tag,
                        "old": tag.name,
                        "new": None,
                        "color": None,
                        "action": "skip",
                        "target_id": None,
                    }
                )
                continue
            # 新名已被占用 → 合并到该目标
            plans.append(
                {
                    "tag": tag,
                    "old": tag.name,
                    "new": new_name,
                    "color": color,
                    "action": "merge",
                    "target_id": owner_id,
                }
            )
            taken.pop(tag.name, None)
            continue
        if new_name in alias_names:
            # 新名与既有标签别名同名：跳过，避免别名归一化歧义
            alias_skipped += 1
            plans.append(
                {"tag": tag, "old": tag.name, "new": None, "color": None, "action": "skip", "target_id": None}
            )
            continue
        plans.append(
            {
                "tag": tag,
                "old": tag.name,
                "new": new_name,
                "color": color,
                "action": "rename",
                "target_id": None,
            }
        )
        taken.pop(tag.name, None)
        taken[new_name] = tag.id
    return plans, alias_skipped, cross_category_skipped


async def _fetch_link_map(db: AsyncSession, tag_ids: list[int]) -> dict[int, list[str]]:
    """批量取标签的素材关联，返回 {tag_id: [inspiration_id]}。"""
    link_map: dict[int, list[str]] = {tid: [] for tid in tag_ids}
    if not tag_ids:
        return link_map
    for chunk in _chunks(tag_ids):
        result = await db.execute(
            select(InspirationTag.tag_id, InspirationTag.inspiration_id).where(
                InspirationTag.tag_id.in_(chunk)
            )
        )
        for tid, iid in result.all():
            link_map.setdefault(tid, []).append(iid)
    return link_map


async def _count_existing_color_links(
    db: AsyncSession, color_tag_ids: list[int], inspiration_ids: list[str]
) -> set[tuple[str, int]]:
    """查询素材集合上已存在的颜色关联，返回 {(inspiration_id, color_tag_id)}。"""
    if not color_tag_ids or not inspiration_ids:
        return set()
    found: set[tuple[str, int]] = set()
    for chunk in _chunks(inspiration_ids):
        result = await db.execute(
            select(InspirationTag.inspiration_id, InspirationTag.tag_id).where(
                InspirationTag.tag_id.in_(color_tag_ids),
                InspirationTag.inspiration_id.in_(chunk),
            )
        )
        found.update((iid, tid) for iid, tid in result.all())
    return found


def _summarize(plans: list[dict], alias_skipped: int, cross_category_skipped: int) -> dict:
    """计划 → 统计摘要（dry-run 与 apply 共用）。"""
    renamed = sum(1 for p in plans if p["action"] == "rename")
    merged = sum(1 for p in plans if p["action"] == "merge")
    skipped = sum(1 for p in plans if p["action"] == "skip")
    return {
        "renamed": renamed,
        "merged": merged,
        "skipped": skipped,
        "alias_skipped": alias_skipped,
        "cross_category_skipped": cross_category_skipped,
    }


def _iso_datetime(value) -> str | None:
    """快照 created_at 序列化为 ISO 字符串（用于历史 meta 备份）。"""
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


async def _preserve_snapshots(db: AsyncSession, plans: list[dict]) -> dict:
    """颜色剥离前迁移 ai_extracted_tags 快照，并返回可逆的备份明细。

    - 所有 rename/merge 源标签：若关联日志还没有对应颜色标签快照，补一条；
    - merge 源标签：把源快照改指向目标基础单品（同日志已有则去重），再删源快照；
    - 返回 ``snapshot_rollback``：记录被删除的合并源快照，以及本次真正新增的
      颜色/目标快照 (tag_id, log_id) 列表，供整批回滚时精确逆向恢复。
    """
    snapshot_rollback: dict = {
        "source_snapshots": [],
        "added_color_snapshots": [],
        "added_target_snapshots": [],
    }
    active_plans = [p for p in plans if p["action"] in ("rename", "merge")]
    if not active_plans:
        return snapshot_rollback
    color_names = {p["color"] for p in active_plans if p.get("color")}
    color_ids: dict[str, int] = {}
    if color_names:
        result = await db.execute(
            select(Tag.name, Tag.id).where(
                Tag.category == "color", Tag.name.in_(color_names)
            )
        )
        color_ids = {name: tid for name, tid in result.all()}

    color_seen: dict[int, set[int]] = {}
    target_seen: dict[int, set[int]] = {}
    added_color: dict[int, list[int]] = {}
    added_target: dict[int, list[int]] = {}

    async def _existing_log_ids(tag_id: int, log_ids: list[int]) -> set[int]:
        found: set[int] = set()
        for chunk in _chunks(sorted(set(log_ids))):
            rows = await db.execute(
                select(AIAnalysisTag.log_id).where(
                    AIAnalysisTag.tag_id == tag_id,
                    AIAnalysisTag.log_id.in_(chunk),
                )
            )
            found.update(rows.scalars().all())
        return found

    for p in active_plans:
        source_id = p["tag"].id
        source_rows = (
            await db.execute(
                select(
                    AIAnalysisTag.log_id,
                    AIAnalysisTag.confidence,
                    AIAnalysisTag.created_at,
                ).where(AIAnalysisTag.tag_id == source_id)
            )
        ).all()
        log_ids = [row[0] for row in source_rows]
        if p["action"] == "merge":
            snapshot_rollback["source_snapshots"].append(
                {
                    "source_tag_id": source_id,
                    "rows": [
                        [log_id, confidence, _iso_datetime(created_at)]
                        for log_id, confidence, created_at in source_rows
                    ],
                }
            )

        color_id = color_ids.get(p.get("color") or "")
        if color_id is not None and log_ids:
            seen = color_seen.get(color_id)
            if seen is None:
                seen = await _existing_log_ids(color_id, log_ids)
                color_seen[color_id] = seen
            new_logs = [lid for lid in dict.fromkeys(log_ids) if lid not in seen]
            if new_logs:
                added_color.setdefault(color_id, []).extend(new_logs)
                seen.update(new_logs)
            await db.execute(
                sqlite_insert(AIAnalysisTag)
                .from_select(
                    ["log_id", "tag_id", "confidence", "created_at"],
                    select(
                        AIAnalysisTag.log_id,
                        literal(color_id),
                        literal(_COLOR_LINK_CONFIDENCE),
                        AIAnalysisTag.created_at,
                    ).where(AIAnalysisTag.tag_id == source_id),
                )
                .on_conflict_do_nothing(index_elements=["log_id", "tag_id"])
            )
        if p["action"] != "merge":
            continue
        target_id = p.get("target_id")
        if target_id is not None:
            if log_ids:
                seen_target = target_seen.get(target_id)
                if seen_target is None:
                    seen_target = await _existing_log_ids(target_id, log_ids)
                    target_seen[target_id] = seen_target
                new_logs = [
                    lid for lid in dict.fromkeys(log_ids) if lid not in seen_target
                ]
                if new_logs:
                    added_target.setdefault(target_id, []).extend(new_logs)
                    seen_target.update(new_logs)
            await db.execute(
                sqlite_insert(AIAnalysisTag)
                .from_select(
                    ["log_id", "tag_id", "confidence", "created_at"],
                    select(
                        AIAnalysisTag.log_id,
                        literal(target_id),
                        AIAnalysisTag.confidence,
                        AIAnalysisTag.created_at,
                    ).where(AIAnalysisTag.tag_id == source_id),
                )
                .on_conflict_do_nothing(index_elements=["log_id", "tag_id"])
            )
        await db.execute(
            delete(AIAnalysisTag).where(AIAnalysisTag.tag_id == source_id)
        )
    await db.flush()
    snapshot_rollback["added_color_snapshots"] = [
        {"tag_id": tag_id, "log_ids": sorted(set(log_ids))}
        for tag_id, log_ids in added_color.items()
    ]
    snapshot_rollback["added_target_snapshots"] = [
        {"tag_id": tag_id, "log_ids": sorted(set(log_ids))}
        for tag_id, log_ids in added_target.items()
    ]
    return snapshot_rollback


async def dry_run_color_strip(
    db: AsyncSession,
    category: str = "item_type",
    limit: int = 0,
    *,
    allow_cross_category_merge: bool = False,
) -> dict:
    """颜色剥离 dry-run：返回统计与样例，不写库。

    参数:
        category: 参与治理的标签类别（默认 item_type）
        limit: 只处理前 N 个标签（0 表示全部）

    返回:
        {"category", "total_scanned", "renamed", "merged", "skipped",
         "alias_skipped", "links_repointed", "color_links_added",
         "samples": [{"old", "new", "action"}]}
    """
    prefixes = await build_color_prefixes(db)
    query = select(Tag).where(Tag.category == category).order_by(Tag.id)
    if limit > 0:
        query = query.limit(limit)
    tags = list((await db.execute(query)).scalars().all())
    plans, alias_skipped, cross_skipped = await _build_plans(
        db,
        tags,
        prefixes,
        category,
        allow_cross_category_merge=allow_cross_category_merge,
    )

    merge_plans = [p for p in plans if p["action"] == "merge"]
    involved_ids = [p["tag"].id for p in plans if p["action"] != "skip"]
    involved_ids += [p["target_id"] for p in merge_plans]
    link_map = await _fetch_link_map(db, list(set(involved_ids)))

    # 预计重指向的关联行数：仅合并产生重指向（改名保留原标签行，关联不变），
    # 重指向数 = 源标签关联数 - 与目标标签重复的关联数（同素材双关联去重）
    links_repointed = 0
    for p in merge_plans:
        src_links = link_map.get(p["tag"].id, [])
        tgt_links = set(link_map.get(p["target_id"], []))
        links_repointed += sum(1 for iid in src_links if iid not in tgt_links)

    # 预计新增的颜色关联行数：受影响素材 ∖ 已关联对应颜色标签的素材
    color_names = list({p["color"] for p in plans if p["color"]})
    color_ids: dict[str, int] = {}
    for chunk in _chunks(color_names):
        result = await db.execute(
            select(Tag.id, Tag.name).where(Tag.category == "color", Tag.name.in_(chunk))
        )
        color_ids.update({name: tid for tid, name in result.all()})
    affected: list[tuple[str, int]] = []  # (inspiration_id, color_tag_id)
    for p in plans:
        if p["action"] == "skip" or p["color"] not in color_ids:
            continue
        for iid in link_map.get(p["tag"].id, []):
            affected.append((iid, color_ids[p["color"]]))
    existing = await _count_existing_color_links(db, list(color_ids.values()), [iid for iid, _ in affected])
    color_links_added = len({(iid, tid) for iid, tid in affected} - existing)

    samples = [
        {"old": p["old"], "new": p["new"], "action": p["action"]} for p in plans if p["action"] != "skip"
    ][:20]

    return {
        "category": category,
        "total_scanned": len(tags),
        "color_prefixes": len(prefixes),
        **_summarize(plans, alias_skipped, cross_skipped),
        "links_repointed": links_repointed,
        "color_links_added": color_links_added,
        "samples": samples,
    }


async def _merge_into(db: AsyncSession, source: Tag, target_id: int) -> dict:
    """把源标签合并进目标标签（单事务版，不提交）：重指向关联、搬迁别名、删源标签。

    返回合并明细（重指向数、关联/别名 ID），供颜色剥离整批回滚精确恢复。
    """
    source_link_rows = (
        await db.execute(
            select(
                InspirationTag.inspiration_id,
                InspirationTag.confidence,
                InspirationTag.source,
            ).where(InspirationTag.tag_id == source.id)
        )
    ).all()
    source_link_ids = [row[0] for row in source_link_rows]
    target_link_ids = set(
        (
            await db.execute(
                select(InspirationTag.inspiration_id).where(
                    InspirationTag.tag_id == target_id
                )
            )
        )
        .scalars()
        .all()
    )
    merged_link_ids = [iid for iid in source_link_ids if iid not in target_link_ids]
    duplicate_link_ids = [iid for iid in source_link_ids if iid in target_link_ids]
    duplicate_links = [
        {"inspiration_id": iid, "confidence": confidence, "source": source_name}
        for iid, confidence, source_name in source_link_rows
        if iid in target_link_ids
    ]

    # 批量重指向：INSERT ... SELECT ... ON CONFLICT DO NOTHING + DELETE 源关联。
    # 逐行 flush/SAVEPOINT 在 10 万+ 关联的实际库上会跑数分钟；整表 SQL 一次完成，
    # 同素材双关联保留目标行、删除源行，语义与逐行版一致。
    source_count = len(source_link_ids)
    duplicate_count = len(duplicate_link_ids)
    if source_count:
        await db.execute(
            sqlite_insert(InspirationTag)
            .from_select(
                ["inspiration_id", "tag_id", "confidence", "source"],
                select(
                    InspirationTag.inspiration_id,
                    literal(target_id),
                    InspirationTag.confidence,
                    InspirationTag.source,
                ).where(InspirationTag.tag_id == source.id),
            )
            .on_conflict_do_nothing(index_elements=["inspiration_id", "tag_id"])
        )
        await db.execute(
            delete(InspirationTag).where(InspirationTag.tag_id == source.id)
        )
    repointed = max(0, source_count - duplicate_count)

    # 搬迁别名（Tag.aliases 为 delete-orphan 级联，不搬迁会随源标签物理删除），
    # 语义与 tag_crud.merge_tags 一致
    target_alias_set = set(
        (await db.execute(select(TagAlias.alias).where(TagAlias.tag_id == target_id))).scalars().all()
    )
    source_aliases = (await db.execute(select(TagAlias).where(TagAlias.tag_id == source.id))).scalars().all()
    moved_alias_ids: list[int] = []
    for alias in source_aliases:
        if alias.alias in target_alias_set:
            await db.delete(alias)
        else:
            alias.tag_id = target_id
            moved_alias_ids.append(alias.id)
            target_alias_set.add(alias.alias)
    await db.flush()

    await db.delete(source)
    await db.flush()
    return {
        "source_tag_id": source.id,
        "target_tag_id": target_id,
        "repointed": repointed,
        "merged_link_ids": merged_link_ids,
        "duplicate_link_ids": duplicate_link_ids,
        "duplicate_links": duplicate_links,
        "moved_alias_ids": moved_alias_ids,
    }


async def _ensure_color_links(
    db: AsyncSession, plans: list[dict], link_map: dict[int, list[str]]
) -> dict:
    """为重命名/合并源的关联素材补建颜色标签关联（去重）。

    颜色标签不存在时创建（复用 get_or_create_tag 的别名归一化与竞态处理），
    新关联 source=ai_generated、置信度与 ai_tag_saver 的颜色落库口径一致。
    返回新增行数、触及/新建的颜色标签与新增关联明细，供整批回滚精确撤销。
    """
    from app.services.tag_crud import get_or_create_tag

    # 按颜色词收集需要补关联的素材集合
    pairs: dict[str, set[str]] = {}
    for p in plans:
        if p["action"] == "skip":
            continue
        pairs.setdefault(p["color"], set()).update(link_map.get(p["tag"].id, []))
    if not pairs:
        return {
            "added": 0,
            "color_tag_ids": [],
            "created_tag_ids": [],
            "added_pairs": [],
        }

    from app.utils.tag_normalizer import normalize_tag_name_async

    color_tag_ids: dict[str, int] = {}
    created_tag_ids: list[int] = []
    for name in pairs:
        # 只有本次操作前任何类别都不存在同名标签、且创建出的确实是 color 标签，
        # 才记为“本次新建”；否则回滚时误删已有非 color 标签。
        normalized = (await normalize_tag_name_async(db, name)).strip()
        existing_tag = (
            await db.execute(select(Tag.id).where(Tag.name == normalized))
        ).scalar_one_or_none() if normalized else None
        tag = await get_or_create_tag(db, name, "color", _COLOR_LINK_SOURCE)
        color_tag_ids[name] = tag.id
        if existing_tag is None and tag.category == "color" and tag.id not in created_tag_ids:
            created_tag_ids.append(tag.id)

    # 一次查出已存在的颜色关联（避免逐条判重）
    all_ids = [iid for ids in pairs.values() for iid in ids]
    existing: set[tuple[str, int]] = set()
    for chunk in _chunks(list(all_ids)):
        existing.update(
            (
                await db.execute(
                    select(InspirationTag.inspiration_id, InspirationTag.tag_id).where(
                        InspirationTag.tag_id.in_(list(color_tag_ids.values())),
                        InspirationTag.inspiration_id.in_(chunk),
                    )
                )
            ).all()
        )

    new_rows: list[dict] = []
    for name, ids in pairs.items():
        color_tag_id = color_tag_ids[name]
        for iid in ids:
            if (iid, color_tag_id) in existing:
                continue
            new_rows.append(
                {
                    "inspiration_id": iid,
                    "tag_id": color_tag_id,
                    "confidence": _COLOR_LINK_CONFIDENCE,
                    "source": _COLOR_LINK_SOURCE,
                }
            )
    if not new_rows:
        return {
            "added": 0,
            "color_tag_ids": sorted(set(color_tag_ids.values())),
            "created_tag_ids": sorted(set(created_tag_ids)),
            "added_pairs": [],
        }
    # 批量 INSERT OR IGNORE（每批 200 行，避免 SQLite 变量上限与逐行 flush 开销）；
    # 同一批内/并发重复的 (素材, 颜色标签) 由唯一约束忽略。
    added = 0
    for chunk in _chunks(new_rows, 200):
        result = await db.execute(
            sqlite_insert(InspirationTag)
            .values(chunk)
            .on_conflict_do_nothing(index_elements=["inspiration_id", "tag_id"])
        )
        added += result.rowcount if result.rowcount and result.rowcount > 0 else 0
    await db.flush()
    return {
        "added": added,
        "color_tag_ids": sorted(set(color_tag_ids.values())),
        "created_tag_ids": sorted(set(created_tag_ids)),
        "added_pairs": [
            {"inspiration_id": row["inspiration_id"], "tag_id": row["tag_id"]}
            for row in new_rows
        ],
    }


async def apply_color_strip(
    db: AsyncSession,
    category: str = "item_type",
    limit: int = 0,
    *,
    allow_cross_category_merge: bool = False,
) -> dict:
    """颜色剥离执行：重命名 / 合并 / 补建颜色关联，全程单事务。

    语义：
    - 剥离后名称为空的标签跳过（不产生空名标签）；
    - 新名与已有标签撞名 → 合并（关联行重指向 + 同素材双关联去重 + 别名搬迁）；
    - 重命名/合并涉及的素材补建对应颜色标签的关联（去重，source=ai_generated）；
    - 写一条整批可回滚的 color_strip 操作历史（含合并关联明细、颜色标签/关联新增明细）
      与审计日志。

    返回:
        {"category", "total_scanned", "renamed", "merged", "skipped",
         "alias_skipped", "links_repointed", "color_links_added", "batch_id"}
    """
    prefixes = await build_color_prefixes(db)
    query = select(Tag).where(Tag.category == category).order_by(Tag.id)
    if limit > 0:
        query = query.limit(limit)
    tags = list((await db.execute(query)).scalars().all())
    plans, alias_skipped, cross_skipped = await _build_plans(
        db,
        tags,
        prefixes,
        category,
        allow_cross_category_merge=allow_cross_category_merge,
    )

    batch_id = new_batch_id("color-strip")
    rename_plans = [p for p in plans if p["action"] == "rename"]
    merge_plans = [p for p in plans if p["action"] == "merge"]
    if not rename_plans and not merge_plans:
        return {
            "category": category,
            "total_scanned": len(tags),
            **_summarize(plans, alias_skipped, cross_skipped),
            "links_repointed": 0,
            "color_links_added": 0,
            "batch_id": None,
        }

    # 本批会触及的颜色标签也要进快照：回滚时需要确认颜色标签的链接数未再变化。
    plan_colors = {
        p["color"]
        for p in plans
        if p["action"] != "skip" and p.get("color")
    }
    from app.utils.tag_normalizer import normalize_tag_name_async

    canonical_colors = {
        (await normalize_tag_name_async(db, name)).strip()
        for name in plan_colors
        if name
    }
    canonical_colors.discard("")
    existing_color_ids = (
        list(
            (
                await db.execute(
                    select(Tag.id).where(
                        Tag.category == "color", Tag.name.in_(canonical_colors)
                    )
                )
            )
            .scalars()
            .all()
        )
        if canonical_colors
        else []
    )

    # 操作前快照（供操作历史与回滚）
    snap_ids = [p["tag"].id for p in rename_plans + merge_plans]
    snap_ids += [p["target_id"] for p in merge_plans]
    snap_ids += existing_color_ids
    before_snap = await snapshot_tags(db, list(set(snap_ids)))

    # 合并前先缓存改名/合并源标签的关联素材（合并源随后被删除，无法事后反查），
    # 用于补建颜色关联与登记文本向量重建
    involved_source_ids = [p["tag"].id for p in rename_plans + merge_plans]
    link_map = await _fetch_link_map(db, involved_source_ids)
    affected_ids = [iid for tid in involved_source_ids for iid in link_map.get(tid, [])]

    # 迁移/补建历史快照必须在合并删除源标签之前完成（否则 tag 删除会级联删快照）
    snapshot_rollback = await _preserve_snapshots(db, rename_plans + merge_plans)

    # 1) 先合并：合并会删除源标签并释放其名称，
    #    避免改名先落库时与尚未删除的合并源旧名触发唯一约束冲突
    links_repointed = 0
    merge_details: list[dict] = []
    for p in merge_plans:
        detail = await _merge_into(db, p["tag"], p["target_id"])
        links_repointed += detail["repointed"]
        merge_details.append(detail)

    # 2) 再改名（合并源已删除，目标名已腾空）
    for p in rename_plans:
        p["tag"].name = p["new"]
    await db.flush()

    # 3) 补建颜色关联（去重，source=ai_generated）
    color_info = await _ensure_color_links(db, plans, link_map)
    color_links_added = color_info["added"]

    # 4) 生成操作后快照并写整批历史（与主数据同一事务，避免历史/数据分裂）
    after_ids = [p["tag"].id for p in rename_plans]
    after_ids += [p["target_id"] for p in merge_plans]
    after_ids += existing_color_ids
    after_ids += color_info["created_tag_ids"]
    after_snap = await snapshot_tags(db, list(set(after_ids)))
    for p in merge_plans:
        after_snap[p["tag"].id] = {
            "deleted": True,
            "name": before_snap.get(p["tag"].id, {}).get("name", ""),
        }
    await record_history(
        db,
        operation="color_strip",
        before=before_snap,
        after=after_snap,
        batch_id=batch_id,
        meta={
            "origin": "color_strip",
            "category": category,
            "renames": [p["tag"].id for p in rename_plans],
            "merges": merge_details,
            "created_color_tag_ids": color_info["created_tag_ids"],
            "color_tag_ids": color_info["color_tag_ids"],
            "color_links_added": color_info["added_pairs"],
            "snapshot_rollback": snapshot_rollback,
        },
    )

    # 5) 受影响素材的标签集合/名称变了，登记文本向量重建（攒批，随事务落库）
    if affected_ids:
        from app.services.tag_crud import _rebuild_vectors_for_tag_change

        await _rebuild_vectors_for_tag_change(db, list(set(affected_ids)))

    await db.commit()

    # 6) 审计留痕 + 清除重复扫描缓存（标签数据已变更）
    from app.services.audit_service import record_audit_log
    from app.services.tag_dedupe_cache import clear_all

    await record_audit_log(
        action="color_strip",
        target_type="tags",
        count=len(rename_plans) + len(merge_plans),
        detail=f"颜色剥离（{category}）：重命名 {len(rename_plans)}，合并 {len(merge_plans)}，"
        f"重指向 {links_repointed}，补建颜色关联 {color_links_added}",
    )
    clear_all()

    return {
        "category": category,
        "total_scanned": len(tags),
        **_summarize(plans, alias_skipped, cross_skipped),
        "links_repointed": links_repointed,
        "color_links_added": color_links_added,
        "batch_id": batch_id,
    }
