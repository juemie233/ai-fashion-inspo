"""存量袜类/鞋靴 item_type 标签颜色恢复迁移。

背景：2026-12-16 标签体系迁移把 ``item_type`` 颜色前缀拆成独立 ``color`` 关联；
2026-12-19 起袜类/丝袜与鞋靴的最终 ``item_type`` 恢复「颜色+单品」完整名
（如「白色连裤袜」「红色细跟高跟鞋」）。本模块对存量库做一次迁移批次：

- 找出当前仍是基础名（如「连裤袜」「乐福鞋」）的袜类/鞋靴 ``item_type`` 标签；
- 解析关联素材最近一次可用的分析日志（图片/视频逐帧解析原始响应），按单品
  大类与名称相似度识别该单品颜色；
- 把素材关联 ``inspiration_tags`` 与历史快照 ``ai_extracted_tags`` 迁移到新建/
  已存在的「颜色+基础名」目标标签；基础标签标记 ``is_legacy`` 保留历史；
- 无可用日志/多颜色平票的关联保留在基础标签，不猜测。

颜色判定顺序（确定性、可审计）：
1. 只取同一大类（袜类 vs 鞋靴）的候选单品；
2. 优先取最新一次可用的已应用分析日志（``log_type=analysis``、
   ``apply_tags`` 为真、无错误）；逐帧解析原始响应，优先精确匹配
   （展示名以基础名结尾或基础名一致），其次用最长公共子串相似度匹配；
3. 同一日志多帧出现多个颜色时按出现次数多数投票，平票判为 ambiguous；
4. 无已应用日志或无同大类候选的关联保留在基础标签，不猜测。
"""

from __future__ import annotations

import collections
import json
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, literal, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inspiration import AIAnalysisLog, AIAnalysisTag, Inspiration
from app.models.tag import InspirationTag, Tag, TagAlias
from app.models.task import PendingVectorBackfill
from app.services.ai_parser import parse_analysis_response
from app.services.ai_tag_saver import color_prefixes_for_db, parse_color_carry_item
from app.utils.tag_compliance import (
    compose_colored_item_type,
    is_color_carry_item_type,
    is_hosiery_item_name,
    item_type_has_color_word,
)

logger = logging.getLogger(__name__)

_FRAME_SEP_RE = re.compile(r"\n-{2,}\n")
_IN_CHUNK = 500
_INSPIRATION_CHUNK = 300
# 已含颜色/透明度语义的前缀词（用于判断基础标签是否已经带颜色，避免重复迁移）
_NON_COLOR_WORD_EXCLUDES = frozenset({"无", "无色"})


@dataclass
class RestoreGroup:
    """一组「基础标签 → 目标标签」的素材关联迁移。"""

    from_tag_id: int
    from_tag_name: str
    to_tag_name: str
    inspiration_ids: list[str] = field(default_factory=list)


@dataclass
class RestorePlan:
    """一次迁移批次的完整计划（dry-run 与 apply 共用）。"""

    base_tags: dict[int, str] = field(default_factory=dict)
    base_links_total: int = 0
    resolved_links: int = 0
    ambiguous_links: int = 0
    unresolved_links: int = 0
    noop_links: int = 0
    conflict_links: int = 0
    groups: dict[tuple[int, str], RestoreGroup] = field(default_factory=dict)
    existing_targets: dict[str, int] = field(default_factory=dict)
    targets_to_create: list[str] = field(default_factory=list)
    removed_aliases: list[dict[str, Any]] = field(default_factory=list)
    samples: list[dict[str, Any]] = field(default_factory=list)
    issue_samples: list[dict[str, Any]] = field(default_factory=list)
    affected_inspirations: set[str] = field(default_factory=set)


def _chunks(values: list[Any], size: int = _IN_CHUNK) -> Iterator[list[Any]]:
    """把列表切成若干片（空列表不产生任何片）。"""
    for i in range(0, len(values), size):
        yield values[i : i + size]


def _lcs_len(a: str, b: str) -> int:
    """两个短字符串的最长公共子串长度（用于候选单品名相似度打分）。"""
    la, lb = len(a), len(b)
    if not la or not lb:
        return 0
    prev = [0] * (lb + 1)
    best = 0
    for i in range(1, la + 1):
        cur = [0] * (lb + 1)
        char_a = a[i - 1]
        for j in range(1, lb + 1):
            if char_a == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def _coerce_text(value: Any) -> str:
    """兼容模型把字段写成列表/None，统一取首个字符串并去空白。"""
    if isinstance(value, list):
        value = value[0] if value else ""
    return value.strip() if isinstance(value, str) else ""


def _parse_raw_candidates(
    raw_response: str | None, prefixes: tuple[str, ...]
) -> list[tuple[str, str, str]]:
    """解析一条分析日志的全部帧，返回袜类/鞋靴候选 (基础名, 颜色, 展示名)。"""
    candidates: list[tuple[str, str, str]] = []
    for part in _FRAME_SEP_RE.split(raw_response or ""):
        parsed = parse_analysis_response(part)
        if not isinstance(parsed, dict):
            continue
        items = parsed.get("items")
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_type = _coerce_text(item.get("type"))
            raw_color = _coerce_text(item.get("color"))
            base_type, color = parse_color_carry_item(
                raw_type, raw_color, color_prefixes=prefixes
            )
            if base_type and color:
                candidates.append((base_type, color, raw_type))
    return candidates


def _resolve_color(
    base_name: str, logs: list[list[tuple[str, str, str]]]
) -> tuple[str | None, str]:
    """按最新可用日志解析基础单品名对应的颜色。

    返回 ``(颜色, 状态)``；状态为 ``resolved`` / ``ambiguous`` / ``unresolved``。
    """
    kind_hosiery = is_hosiery_item_name(base_name)
    for candidates in reversed(logs):
        scored: list[tuple[int, str]] = []
        for candidate_base, candidate_color, display in candidates:
            if is_hosiery_item_name(display) != kind_hosiery:
                continue
            if candidate_base == base_name or display.endswith(base_name):
                score = 10000
            else:
                common = _lcs_len(base_name, candidate_base)
                min_common = 2 if len(base_name) >= 2 else 1
                if common < min_common:
                    continue
                score = common * 100
                if candidate_base in base_name or base_name in candidate_base:
                    score += min(len(candidate_base), len(base_name))
            scored.append((score, candidate_color))
        if not scored:
            continue
        max_score = max(score for score, _color in scored)
        top_colors = [
            color for score, color in scored if score == max_score
        ]
        counts = collections.Counter(top_colors)
        ranked = counts.most_common()
        if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
            return None, "ambiguous"
        return ranked[0][0], "resolved"
    return None, "unresolved"


def _is_already_colored(name: str, color_names: list[str]) -> bool:
    """判断 item_type 标签名是否已带颜色语义（已带颜色的不参与基础名迁移）。"""
    if item_type_has_color_word(name):
        return True
    for color_name in color_names:
        if (
            len(color_name) >= 2
            and color_name not in _NON_COLOR_WORD_EXCLUDES
            and len(name) > len(color_name)
            and name.startswith(color_name)
        ):
            return True
    return False


async def _build_plan(db: AsyncSession) -> RestorePlan:
    """扫描存量基础标签与素材关联，构建迁移计划（只读，不写库）。"""
    plan = RestorePlan()
    prefixes = await color_prefixes_for_db(db)
    tags = list((await db.execute(select(Tag))).scalars().all())
    tag_by_id = {tag.id: tag for tag in tags}
    tag_by_name = {tag.name: tag for tag in tags}
    color_names = [tag.name for tag in tags if tag.category == "color"]
    for tag in tags:
        if (
            tag.category == "item_type"
            and is_color_carry_item_type(tag.name)
            and not _is_already_colored(tag.name, color_names)
        ):
            plan.base_tags[tag.id] = tag.name
    if not plan.base_tags:
        return plan

    aliases = list((await db.execute(select(TagAlias))).scalars().all())
    alias_owner_by_name = {alias.alias: alias.tag_id for alias in aliases}
    existing_item_type_ids = {
        tag.name: tag.id for tag in tags if tag.category == "item_type"
    }

    # 读取全部基础标签的素材关联，按素材分组（迁移时保留原关联的置信度/来源）
    links_by_insp: dict[str, list[int]] = {}
    for chunk in _chunks(list(plan.base_tags)):
        rows = await db.execute(
            select(
                InspirationTag.inspiration_id,
                InspirationTag.tag_id,
            ).where(InspirationTag.tag_id.in_(chunk))
        )
        for inspiration_id, tag_id in rows.all():
            if tag_id not in plan.base_tags:
                continue
            plan.base_links_total += 1
            links_by_insp.setdefault(inspiration_id, []).append(tag_id)

    target_status_cache: dict[str, str] = {}
    for insp_chunk in _chunks(list(links_by_insp), _INSPIRATION_CHUNK):
        logs_by_insp: dict[str, list[list[tuple[str, str, str]]]] = {
            iid: [] for iid in insp_chunk
        }
        rows = await db.execute(
            select(
                AIAnalysisLog.inspiration_id,
                AIAnalysisLog.raw_response,
            )
            .where(
                AIAnalysisLog.inspiration_id.in_(insp_chunk),
                AIAnalysisLog.log_type == "analysis",
                or_(
                    AIAnalysisLog.apply_tags.is_(None),
                    AIAnalysisLog.apply_tags.is_(True),
                ),
                AIAnalysisLog.error.is_(None),
                AIAnalysisLog.raw_response.isnot(None),
            )
            .order_by(AIAnalysisLog.id.asc())
        )
        for inspiration_id, raw_response in rows.all():
            logs_by_insp.setdefault(inspiration_id, []).append(
                _parse_raw_candidates(raw_response, prefixes)
            )

        for inspiration_id in insp_chunk:
            insp_logs = logs_by_insp.get(inspiration_id, [])
            for tag_id in links_by_insp[inspiration_id]:
                base_name = plan.base_tags[tag_id]
                color, status = _resolve_color(base_name, insp_logs)
                if status != "resolved" or not color:
                    if status == "ambiguous":
                        plan.ambiguous_links += 1
                    else:
                        plan.unresolved_links += 1
                    if len(plan.issue_samples) < 30:
                        plan.issue_samples.append(
                            {
                                "reason": status,
                                "base": base_name,
                                "inspiration_id": inspiration_id,
                            }
                        )
                    continue

                target_name = compose_colored_item_type(base_name, color)
                if not target_name or target_name == base_name:
                    plan.noop_links += 1
                    continue

                cached = target_status_cache.get(target_name)
                if cached is None:
                    existing_target = tag_by_name.get(target_name)
                    if (
                        existing_target is not None
                        and existing_target.category != "item_type"
                    ):
                        cached = "conflict"
                    else:
                        alias_owner_id = alias_owner_by_name.get(target_name)
                        if alias_owner_id is not None and (
                            existing_target is None
                            or existing_target.id != alias_owner_id
                        ):
                            owner = tag_by_id.get(alias_owner_id)
                            plan.removed_aliases.append(
                                {
                                    "alias": target_name,
                                    "tag_id": alias_owner_id,
                                    "tag_name": owner.name if owner else "",
                                }
                            )
                        cached = "ok"
                    target_status_cache[target_name] = cached
                if cached == "conflict":
                    plan.conflict_links += 1
                    if len(plan.issue_samples) < 30:
                        plan.issue_samples.append(
                            {
                                "reason": "category_conflict",
                                "base": base_name,
                                "target": target_name,
                                "inspiration_id": inspiration_id,
                            }
                        )
                    continue

                plan.resolved_links += 1
                plan.affected_inspirations.add(inspiration_id)
                group = plan.groups.get((tag_id, target_name))
                if group is None:
                    group = RestoreGroup(
                        from_tag_id=tag_id,
                        from_tag_name=base_name,
                        to_tag_name=target_name,
                    )
                    plan.groups[(tag_id, target_name)] = group
                group.inspiration_ids.append(inspiration_id)
                if len(plan.samples) < 20:
                    plan.samples.append(
                        {
                            "base": base_name,
                            "color": color,
                            "target": target_name,
                        }
                    )

    for group in plan.groups.values():
        if group.to_tag_name in existing_item_type_ids:
            plan.existing_targets[group.to_tag_name] = existing_item_type_ids[
                group.to_tag_name
            ]
    plan.targets_to_create = sorted(
        {
            group.to_tag_name
            for group in plan.groups.values()
            if group.to_tag_name not in existing_item_type_ids
        }
    )
    return plan


def _plan_summary(plan: RestorePlan) -> dict[str, Any]:
    """把计划转为可直接输出/JSON 序列化的摘要。"""
    target_names = {group.to_tag_name for group in plan.groups.values()}
    return {
        "base_tags": len(plan.base_tags),
        "base_links_total": plan.base_links_total,
        "resolved_links": plan.resolved_links,
        "ambiguous_links": plan.ambiguous_links,
        "unresolved_links": plan.unresolved_links,
        "noop_links": plan.noop_links,
        "conflict_links": plan.conflict_links,
        "target_tags_total": len(target_names),
        "target_tags_existing": len(plan.existing_targets),
        "target_tags_to_create": len(plan.targets_to_create),
        "removed_aliases": len(plan.removed_aliases),
        "affected_inspirations": len(plan.affected_inspirations),
        "samples": plan.samples,
        "issue_samples": plan.issue_samples,
    }


async def dry_run_color_restore(db: AsyncSession) -> dict[str, Any]:
    """存量袜类/鞋靴颜色恢复迁移 dry-run（只读统计与样例）。"""
    plan = await _build_plan(db)
    return {"mode": "dry-run", **_plan_summary(plan)}


async def _register_pending_vector_backfills(
    db: AsyncSession, inspiration_ids: set[str]
) -> int:
    """把受影响素材分批登记到向量回填攒批队列，返回新增 pending 数。"""
    ids = list(inspiration_ids)
    existing: list[str] = []
    for chunk in _chunks(ids):
        rows = await db.execute(select(Inspiration.id).where(Inspiration.id.in_(chunk)))
        chunk_set = {row[0] for row in rows.all()}
        existing.extend(iid for iid in chunk if iid in chunk_set)
    added = 0
    for chunk in _chunks(existing):
        result = await db.execute(
            sqlite_insert(PendingVectorBackfill)
            .values([{"inspiration_id": iid} for iid in chunk])
            .on_conflict_do_nothing(index_elements=["inspiration_id"])
        )
        added += result.rowcount if result.rowcount and result.rowcount > 0 else 0
    await db.flush()
    return added


def _build_backup_payload(
    plan: RestorePlan,
    target_ids: dict[str, int],
    *,
    summary: dict[str, Any],
) -> dict[str, Any]:
    """构建可读的迁移备份 JSON（关联迁移明细 + 新建标签 + 移除别名）。"""
    groups = []
    for group in plan.groups.values():
        to_tag_id = target_ids.get(group.to_tag_name)
        if to_tag_id is None:
            continue
        groups.append(
            {
                "from_tag_id": group.from_tag_id,
                "from_tag_name": group.from_tag_name,
                "to_tag_id": to_tag_id,
                "to_tag_name": group.to_tag_name,
                "inspiration_ids": list(dict.fromkeys(group.inspiration_ids)),
            }
        )
    return {
        "version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "summary": summary,
        "base_tags": [
            {"id": tag_id, "name": name}
            for tag_id, name in sorted(plan.base_tags.items())
        ],
        "removed_aliases": plan.removed_aliases,
        "groups": groups,
    }


async def apply_color_restore(
    db: AsyncSession, *, backup_path: Path | None = None
) -> dict[str, Any]:
    """执行存量袜类/鞋靴颜色恢复迁移（单事务）。

    - 新建缺少的目标标签（``category=item_type``、``source=ai_generated``）；
    - 删除与目标标签同名的冲突别名（避免 ``get_or_create_tag`` 再归一化回旧标签）；
    - 迁移 ``inspiration_tags`` 关联与 ``ai_extracted_tags`` 历史快照；
    - 基础标签标记 ``is_legacy=True``（不删除，保留历史与审计）；
    - 受影响的现存素材登记到向量回填攒批队列；
    - 可选把迁移明细备份写入 ``backup_path``（JSON，供审计/人工回滚参考）。
    """
    plan = await _build_plan(db)
    summary = _plan_summary(plan)
    if not plan.groups:
        return {
            "mode": "apply",
            **summary,
            "target_tags_created": 0,
            "links_moved": 0,
            "target_links_created": 0,
            "snapshot_rows_moved": 0,
            "legacy_tags_marked": 0,
            "aliases_removed": 0,
            "vector_pending_added": 0,
            "backup_path": None,
        }

    # 1) 移除与目标标签同名的冲突别名
    for alias_info in plan.removed_aliases:
        await db.execute(
            delete(TagAlias).where(TagAlias.alias == alias_info["alias"])
        )

    # 2) 新建缺少的目标标签（先 flush 拿到自增 id）
    target_ids: dict[str, int] = dict(plan.existing_targets)
    new_tags: list[tuple[str, Tag]] = []
    for name in plan.targets_to_create:
        tag = Tag(name=name, category="item_type", source="ai_generated")
        db.add(tag)
        new_tags.append((name, tag))
    await db.flush()
    for name, tag in new_tags:
        target_ids[name] = tag.id
    created_targets = [
        {"id": target_ids[name], "name": name} for name in plan.targets_to_create
    ]

    # 3) 迁移素材关联与历史快照（按「基础标签 → 目标标签」分组批量 SQL）
    links_moved = 0
    target_links_created = 0
    snapshot_rows_moved = 0
    for group in plan.groups.values():
        to_tag_id = target_ids[group.to_tag_name]
        inspiration_ids = list(dict.fromkeys(group.inspiration_ids))
        for insp_chunk in _chunks(inspiration_ids):
            insert_links = (
                sqlite_insert(InspirationTag)
                .from_select(
                    ["inspiration_id", "tag_id", "confidence", "source"],
                    select(
                        InspirationTag.inspiration_id,
                        literal(to_tag_id),
                        InspirationTag.confidence,
                        InspirationTag.source,
                    ).where(
                        InspirationTag.tag_id == group.from_tag_id,
                        InspirationTag.inspiration_id.in_(insp_chunk),
                    ),
                )
                .on_conflict_do_nothing(
                    index_elements=["inspiration_id", "tag_id"]
                )
            )
            insert_result = await db.execute(insert_links)
            target_links_created += (
                insert_result.rowcount
                if insert_result.rowcount and insert_result.rowcount > 0
                else 0
            )
            delete_result = await db.execute(
                delete(InspirationTag).where(
                    InspirationTag.tag_id == group.from_tag_id,
                    InspirationTag.inspiration_id.in_(insp_chunk),
                )
            )
            links_moved += delete_result.rowcount or 0

            # 历史快照：把该素材相关日志里的基础标签快照迁移到目标标签；
            # 同日志已有目标快照时 ON CONFLICT 忽略，再删源快照行。
            insert_snapshots = (
                sqlite_insert(AIAnalysisTag)
                .from_select(
                    ["log_id", "tag_id", "confidence", "created_at"],
                    select(
                        AIAnalysisTag.log_id,
                        literal(to_tag_id),
                        AIAnalysisTag.confidence,
                        AIAnalysisTag.created_at,
                    )
                    .join(
                        AIAnalysisLog,
                        AIAnalysisLog.id == AIAnalysisTag.log_id,
                    )
                    .where(
                        AIAnalysisTag.tag_id == group.from_tag_id,
                        AIAnalysisLog.inspiration_id.in_(insp_chunk),
                    ),
                )
                .on_conflict_do_nothing(index_elements=["log_id", "tag_id"])
            )
            await db.execute(insert_snapshots)
            delete_snapshots = await db.execute(
                delete(AIAnalysisTag).where(
                    AIAnalysisTag.tag_id == group.from_tag_id,
                    AIAnalysisTag.log_id.in_(
                        select(AIAnalysisLog.id).where(
                            AIAnalysisLog.inspiration_id.in_(insp_chunk)
                        )
                    ),
                )
            )
            snapshot_rows_moved += delete_snapshots.rowcount or 0

    # 4) 基础标签标记 legacy（保留标签与历史快照）
    legacy_marked = 0
    for chunk in _chunks(list(plan.base_tags)):
        result = await db.execute(
            update(Tag)
            .where(Tag.id.in_(chunk), Tag.is_legacy.is_(False))
            .values(is_legacy=True)
        )
        legacy_marked += result.rowcount or 0

    # 5) 受影响素材登记向量回填攒批队列
    vector_pending_added = await _register_pending_vector_backfills(
        db, plan.affected_inspirations
    )

    summary = {
        **_plan_summary(plan),
        "target_tags_created": len(created_targets),
        "links_moved": links_moved,
        "target_links_created": target_links_created,
        "snapshot_rows_moved": snapshot_rows_moved,
        "legacy_tags_marked": legacy_marked,
        "aliases_removed": len(plan.removed_aliases),
        "vector_pending_added": vector_pending_added,
    }

    backup_written: str | None = None
    if backup_path is not None:
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        payload = _build_backup_payload(plan, target_ids, summary=summary)
        payload["created_targets"] = created_targets
        backup_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        backup_written = str(backup_path)

    await db.commit()

    # 6) 清除标签扫描/去重缓存并写审计日志
    from app.services.audit_service import record_audit_log
    from app.services.tag_dedupe_cache import clear_all

    clear_all()
    await record_audit_log(
        action="tag_color_restore",
        target_type="tags",
        count=links_moved,
        detail=(
            f"存量袜类/鞋靴颜色恢复：迁移关联 {links_moved}，"
            f"新建目标标签 {len(created_targets)}，"
            f"迁移历史快照 {snapshot_rows_moved}，"
            f"标记历史基础标签 {legacy_marked}，"
            f"移除冲突别名 {len(plan.removed_aliases)}"
        ),
    )

    return {
        "mode": "apply",
        **summary,
        "backup_path": backup_written,
    }
