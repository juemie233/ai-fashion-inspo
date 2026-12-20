"""标签操作历史服务：快照记录、历史查询与单条操作回滚。

记录策略：
- 标签域的写操作（create / rename / category_change / update / move / merge /
  alias_add / alias_remove / batch_edit / delete）在各自操作点调用
  record_history 写入 before/after 快照；
- 快照为 JSON 文本，记录受影响标签的可编辑状态（含别名与关联数），
  供历史查看与回滚冲突检测；
- merge 等需要精确恢复关联的操作，把关键明细（重指向的关联/别名 ID）写入 meta。

回滚策略：
- 单条操作级回滚：用 before 快照恢复字段/别名，delete 回滚重建标签行
  （保留原 id），merge 回滚重建源标签并恢复关联；
- 回滚前做冲突检测：仅比较本次操作实际变更的字段；create 回滚额外校验
  关联数（防止级联删除新增关联导致数据丢失）；冲突时抛 TagHistoryRollbackError
  （路由层转 409）。
"""

import json
import logging
import uuid
from datetime import datetime, UTC

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inspiration import AIAnalysisTag
from app.models.tag import InspirationTag, Tag, TagAlias
from app.models.tag_history import TagHistory
from app.utils.time import format_utc, utcnow

logger = logging.getLogger(__name__)

# 冲突检测/回滚需要比较的「可编辑」字段（不含派生计数）
_EDITABLE_FIELDS = (
    "name",
    "category",
    "parent_id",
    "pinned",
    "sort_order",
    "description",
    "source",
)

# 操作类型 → 中文描述（回滚成功提示用）
_OP_LABELS = {
    "create": "创建标签",
    "rename": "重命名标签",
    "category_change": "修改类别",
    "move": "移动层级",
    "merge": "合并标签",
    "alias_add": "添加别名",
    "alias_remove": "删除别名",
    "batch_edit": "批量编辑",
    "delete": "删除标签",
    "update": "更新标签",
    "color_strip": "颜色剥离",
}


class TagHistoryNotFoundError(Exception):
    """历史记录不存在（路由层转为 404）。"""


class TagHistoryRollbackError(Exception):
    """回滚冲突或失败（路由层转为 409）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _chunks(values, size: int = 500):
    """按 SQLite 参数上限切分 IN 查询列表。"""
    for i in range(0, len(values), size):
        yield values[i : i + size]


def _duplicate_link_entries(source: dict) -> list[dict]:
    """兼容新旧历史 meta：优先返回带置信度/来源的 duplicate_links，回退旧版 ID 列表。"""
    entries = source.get("duplicate_links")
    if isinstance(entries, list) and entries:
        return [entry for entry in entries if isinstance(entry, dict)]
    return [
        {"inspiration_id": insp_id}
        for insp_id in (source.get("duplicate_link_ids") or [])
    ]


def _snapshot_created_at(value) -> datetime:
    """恢复快照时间：支持 datetime / ISO 字符串，异常时退回当前 UTC（naive）。"""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.strip())
        except ValueError as exc:
            logger.debug("快照 created_at 无法解析，回退当前时间: %r（%s）", value, exc)
    return utcnow()


def new_batch_id(prefix: str = "b") -> str:
    """生成批次 ID（同一批操作的 history 分组）。"""
    ts = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"{prefix}-{ts}-{uuid.uuid4().hex[:6]}"


# ============ 快照 ============


async def _aliases_of(db: AsyncSession, tag_ids: list[int]) -> dict[int, list[str]]:
    """一次性查询多个标签的别名列表。"""
    result = await db.execute(
        select(TagAlias.tag_id, TagAlias.alias)
        .where(TagAlias.tag_id.in_(tag_ids))
        .order_by(TagAlias.alias)
    )
    out: dict[int, list[str]] = {tid: [] for tid in tag_ids}
    for tid, alias in result.all():
        out.setdefault(tid, []).append(alias)
    return out


async def _link_counts_of(db: AsyncSession, tag_ids: list[int]) -> dict[int, int]:
    """一次性查询多个标签的素材关联数。"""
    result = await db.execute(
        select(InspirationTag.tag_id, func.count(InspirationTag.inspiration_id))
        .where(InspirationTag.tag_id.in_(tag_ids))
        .group_by(InspirationTag.tag_id)
    )
    return {tid: cnt for tid, cnt in result.all()}


async def snapshot_tags(db: AsyncSession, tag_ids: list[int]) -> dict[int, dict]:
    """采集多个标签的快照（可编辑字段 + 别名 + 关联数），返回 {tag_id: snapshot}。"""
    ids = list(dict.fromkeys(tag_ids))
    if not ids:
        return {}
    result = await db.execute(select(Tag).where(Tag.id.in_(ids)))
    tags = {t.id: t for t in result.scalars().all()}
    aliases = await _aliases_of(db, ids)
    link_counts = await _link_counts_of(db, ids)
    snap: dict[int, dict] = {}
    for tid, tag in tags.items():
        snap[tid] = {
            "id": tid,
            "name": tag.name,
            "category": tag.category,
            "parent_id": tag.parent_id,
            "pinned": tag.pinned,
            "sort_order": tag.sort_order,
            "description": tag.description,
            "source": tag.source,
            "aliases": aliases.get(tid, []),
            "link_count": link_counts.get(tid, 0),
        }
    return snap


async def snapshot_tag(db: AsyncSession, tag_id: int) -> dict | None:
    """采集单个标签快照；标签不存在返回 None。"""
    return (await snapshot_tags(db, [tag_id])).get(tag_id)


# ============ 记录 ============


async def record_history(
    db: AsyncSession,
    *,
    operation: str,
    before: dict[int, dict],
    after: dict[int, dict],
    batch_id: str | None = None,
    meta: dict | None = None,
) -> TagHistory:
    """写入一条标签操作历史（仅 flush，随调用方事务一并提交）。

    参数:
        operation: 操作类型（create/rename/category_change/update/move/merge/
            alias_add/alias_remove/batch_edit/delete/color_strip）
        before: 操作前快照 {tag_id: snapshot}
        after: 操作后快照 {tag_id: snapshot}；被删除的标签用
            {"deleted": True, "name": ...} 表示
        batch_id: 同批次操作的 ID（批量编辑 / 聚类 apply / 批量移动）
        meta: 附加信息（merge 的关联明细 / 正则规则等）
    """
    affected = sorted(set(before) | set(after))
    row = TagHistory(
        batch_id=batch_id,
        operation=operation,
        tag_ids=json.dumps(affected, ensure_ascii=False),
        before_snapshot=json.dumps(before, ensure_ascii=False, sort_keys=True),
        after_snapshot=json.dumps(after, ensure_ascii=False, sort_keys=True),
        meta=json.dumps(meta, ensure_ascii=False, sort_keys=True) if meta else None,
    )
    db.add(row)
    await db.flush()
    return row


# ============ 查询 ============


# 列表接口在 compact 模式下对超大历史（如颜色剥离整批数千标签）不内联完整快照，
# 由 GET /api/tags/history/{id} 详情接口按需加载，避免单页响应达到数十 MB。
_HISTORY_COMPACT_THRESHOLD = 200


async def _tag_name_map(db: AsyncSession, tag_ids: list[int]) -> dict[int, str]:
    """批量取标签当前名（按 500 分片，避免 SQLite IN 参数上限）。"""
    ids = list(set(tag_ids))
    name_map: dict[int, str] = {}
    for chunk in _chunks(ids):
        tag_rows = await db.execute(select(Tag.id, Tag.name).where(Tag.id.in_(chunk)))
        name_map.update({tid: name for tid, name in tag_rows.all()})
    return name_map


def _serialize_history_row(
    row: TagHistory,
    name_map: dict[int, str],
    *,
    compact: bool = False,
) -> dict:
    """把历史记录序列化为接口结构；compact 且受影响标签过多时省略大快照。"""
    ids = json.loads(row.tag_ids)
    truncated = compact and len(ids) > _HISTORY_COMPACT_THRESHOLD
    return {
        "id": row.id,
        "batch_id": row.batch_id,
        "operation": row.operation,
        "tag_ids": ids,
        "tag_names": [name_map.get(tid) or f"#{tid}" for tid in ids],
        "before": {} if truncated else json.loads(row.before_snapshot),
        "after": {} if truncated else json.loads(row.after_snapshot),
        "meta": None if truncated else (json.loads(row.meta) if row.meta else None),
        "truncated": truncated,
        # 带 Z 后缀：isoformat() 输出 naive UTC 无时区，前端会当本地时间解析
        "created_at": format_utc(row.created_at),
    }


async def list_history(
    db: AsyncSession,
    page: int = 1,
    size: int = 20,
    operation: str | None = None,
    tag_id: int | None = None,
    batch_id: str | None = None,
    *,
    compact: bool = False,
) -> dict:
    """分页查询操作历史（按时间倒序），支持按操作类型 / 标签 / 批次过滤。

    ``compact=True`` 时对大历史（受影响标签 > 200）不内联 before/after/meta，
    返回 ``truncated=True``，由详情接口补齐。
    """
    query = select(TagHistory)
    count_query = select(func.count(TagHistory.id))
    if operation:
        query = query.where(TagHistory.operation == operation)
        count_query = count_query.where(TagHistory.operation == operation)
    if batch_id:
        query = query.where(TagHistory.batch_id == batch_id)
        count_query = count_query.where(TagHistory.batch_id == batch_id)
    if tag_id is not None:
        # tag_ids 存 JSON 数组文本，用 SQLite json_each 精确匹配成员
        exists_clause = text(
            "EXISTS (SELECT 1 FROM json_each(tag_history.tag_ids) je "
            "WHERE je.value = :tid)"
        ).bindparams(tid=tag_id)
        query = query.where(exists_clause)
        count_query = count_query.where(exists_clause)

    total = (await db.execute(count_query)).scalar() or 0
    result = await db.execute(
        query.order_by(TagHistory.created_at.desc(), TagHistory.id.desc())
        .offset((page - 1) * size)
        .limit(size)
    )
    rows = result.scalars().all()
    page_ids = [tid for r in rows for tid in json.loads(r.tag_ids)]
    name_map = await _tag_name_map(db, page_ids)
    items = [
        _serialize_history_row(r, name_map, compact=compact) for r in rows
    ]
    return {"items": items, "total": total, "page": page, "size": size}


async def get_history_detail(db: AsyncSession, history_id: int) -> dict | None:
    """获取单条操作历史完整明细（含 before/after/meta，不受列表 compact 截断影响）。"""
    row = await db.get(TagHistory, history_id)
    if row is None:
        return None
    ids = json.loads(row.tag_ids)
    name_map = await _tag_name_map(db, ids)
    return _serialize_history_row(row, name_map, compact=False)


# ============ 回滚 ============


def _diff_fields(before_snap: dict, after_snap: dict) -> list[str]:
    """返回操作前后发生变化的可编辑字段名。"""
    return [f for f in _EDITABLE_FIELDS if before_snap.get(f) != after_snap.get(f)]


async def _check_color_strip_conflicts(
    db: AsyncSession, before: dict, after: dict
) -> None:
    """颜色剥离整批回滚的严格冲突检测。

    颜色剥离会同时改标签名、合并标签、补建颜色标签与关联；只要任一受影响
    标签（含颜色标签）在操作后又被改过，就不能安全整批回滚。
    """
    conflicts: list[str] = []
    for tid_str, after_snap in after.items():
        tid = int(tid_str)
        cur = await snapshot_tag(db, tid)
        if after_snap.get("deleted"):
            if cur is not None:
                conflicts.append(
                    f"标签「{after_snap.get('name', tid)}」在颜色剥离后又被重新创建"
                )
            continue
        if cur is None:
            conflicts.append(f"标签「{after_snap.get('name', tid)}」已不存在")
            continue
        diffs: list[str] = []
        for field in _EDITABLE_FIELDS:
            if cur.get(field) != after_snap.get(field):
                diffs.append(field)
        if sorted(cur.get("aliases") or []) != sorted(
            after_snap.get("aliases") or []
        ):
            diffs.append("别名")
        if (cur.get("link_count") or 0) != (after_snap.get("link_count") or 0):
            diffs.append("关联数")
        if diffs:
            conflicts.append(
                f"标签「{cur.get('name', tid)}」自操作后已被修改（{', '.join(diffs)}）"
            )
    if conflicts:
        raise TagHistoryRollbackError("；".join(conflicts))


async def _check_conflicts(
    db: AsyncSession, operation: str, before: dict, after: dict
) -> None:
    """回滚前冲突检测：仅比较本次操作实际变更的内容。

    冲突时抛 TagHistoryRollbackError，汇总全部冲突项。
    """
    if operation == "color_strip":
        await _check_color_strip_conflicts(db, before, after)
        return

    conflicts: list[str] = []
    for tid_str, after_snap in after.items():
        tid = int(tid_str)
        cur = await snapshot_tag(db, tid)
        if after_snap.get("deleted"):
            # 该标签在操作后被删除：回滚要求它当前不存在
            if cur is not None:
                conflicts.append(f"标签「{after_snap.get('name', tid)}」在删除后又被重新创建")
            continue
        if cur is None:
            conflicts.append(f"标签「{after_snap.get('name', tid)}」已不存在")
            continue

        before_snap = before.get(tid_str, {})
        if operation == "create":
            # 创建回滚 = 删除标签：任何后续修改（含新增关联）都阻断
            changed = list(_EDITABLE_FIELDS) + ["aliases", "link_count"]
        elif operation in ("alias_add", "alias_remove"):
            changed = ["aliases"]
        elif operation == "merge":
            # 合并不修改目标可编辑字段，但会改目标别名/关联数；后续增删关联时
            # 若不阻断回滚，会把合并后新增的关联误移回源标签。
            changed = list(_EDITABLE_FIELDS) + ["aliases", "link_count"]
        else:
            # rename / category_change / update / move / batch_edit：
            # 只比较本次操作实际变更的字段
            changed = _diff_fields(before_snap, after_snap) or list(_EDITABLE_FIELDS)

        diffs: list[str] = []
        for f in changed:
            if f == "aliases":
                if sorted(cur.get("aliases") or []) != sorted(after_snap.get("aliases") or []):
                    diffs.append("别名")
            elif f == "link_count":
                if (cur.get("link_count") or 0) != (after_snap.get("link_count") or 0):
                    diffs.append("关联数")
            elif cur.get(f) != after_snap.get(f):
                diffs.append(f)
        if diffs:
            conflicts.append(f"标签「{cur['name']}」自操作后已被修改（{', '.join(diffs)}）")
    if conflicts:
        raise TagHistoryRollbackError("；".join(conflicts))


async def _restore_aliases(db: AsyncSession, tag_id: int, before_aliases: list[str]) -> None:
    """把标签的别名列表恢复为 before_aliases（增删差异行）。"""
    cur = (
        await db.execute(select(TagAlias).where(TagAlias.tag_id == tag_id))
    ).scalars().all()
    cur_set = {a.alias for a in cur}
    target_set = set(before_aliases)
    for a in cur:
        if a.alias not in target_set:
            await db.delete(a)
    for alias in target_set - cur_set:
        # 别名全局唯一：若已被其它标签占用则跳过（正常回滚场景不会发生）
        occupied = await db.execute(select(TagAlias.id).where(TagAlias.alias == alias))
        if occupied.scalar_one_or_none() is not None:
            raise TagHistoryRollbackError(
                f"无法回滚：别名「{alias}」已被其它标签占用"
            )
        # 别名不能与任何主标签同名（与 create_alias 规则一致；回滚时操作后可能
        # 新建了同名的标签，直接插入会留下与主标签歧义的别名）
        tag_occupied = await db.execute(select(Tag.id).where(Tag.name == alias))
        if tag_occupied.scalar_one_or_none() is not None:
            raise TagHistoryRollbackError(
                f"无法回滚：别名「{alias}」与已有标签同名"
            )
        db.add(TagAlias(tag_id=tag_id, alias=alias))


async def _restore_tag_fields(
    db: AsyncSession,
    tid: int,
    before_snap: dict,
    *,
    fields: set[str] | None = None,
) -> None:
    """用 before 快照恢复标签的可编辑字段。

    ``fields`` 为空时恢复全部可编辑字段；普通操作回滚只恢复本次实际改动
    的字段，避免把操作之后用户对其它字段的修改一并覆盖掉。
    恢复 name 前检查全局唯一：操作后其它标签可能占用了旧名，
    直接赋值会撞唯一约束导致 500（应友好拒绝回滚）。
    """
    tag = await db.get(Tag, tid)
    if not tag:
        return
    target_fields = set(_EDITABLE_FIELDS) if fields is None else set(fields)
    target_fields &= set(_EDITABLE_FIELDS)
    if "name" in target_fields and before_snap["name"] != tag.name:
        occupied = await db.execute(
            select(Tag.id).where(Tag.name == before_snap["name"], Tag.id != tid)
        )
        if occupied.scalar_one_or_none() is not None:
            raise TagHistoryRollbackError(
                f"无法回滚：标签名「{before_snap['name']}」已被其它标签占用"
            )
    for field in target_fields:
        if field in before_snap:
            setattr(tag, field, before_snap[field])


async def _ensure_name_available(db: AsyncSession, name: str, exclude_id: int) -> None:
    """回滚重建标签前校验 name 未被其它标签占用（占用则拒绝回滚，防唯一约束 500）。"""
    occupied = await db.execute(
        select(Tag.id).where(Tag.name == name, Tag.id != exclude_id)
    )
    if occupied.scalar_one_or_none() is not None:
        raise TagHistoryRollbackError(
            f"无法回滚：标签名「{name}」已被其它标签占用"
        )


async def _restore_deleted_tags(
    db: AsyncSession, before: dict, after: dict, meta: dict
) -> None:
    """delete 回滚：按 before 快照重建被删除的标签行（保留原 id）、别名与素材关联。"""
    # 删除前留底的素材关联明细（tag_crud._collect_links 写入 meta.deleted_links）。
    # 删除标签会级联物理删除 inspiration_tags 行，必须一并恢复，否则素材的
    # 标签集合在回滚后永久缺失该标签。
    links_by_tag: dict[int, list[dict]] = {}
    for link in meta.get("deleted_links") or []:
        links_by_tag.setdefault(int(link["tag_id"]), []).append(link)

    for tid_str, before_snap in before.items():
        tid = int(tid_str)
        if str(tid) not in after or not after[str(tid)].get("deleted"):
            continue
        if await db.get(Tag, tid):
            continue  # 冲突检测已保证不存在，这里防御性跳过
        await _ensure_name_available(db, before_snap["name"], tid)
        db.add(
            Tag(
                id=tid,
                name=before_snap["name"],
                category=before_snap["category"],
                source=before_snap.get("source", "manual"),
                pinned=before_snap.get("pinned", False),
                sort_order=before_snap.get("sort_order", 0),
                description=before_snap.get("description"),
                parent_id=before_snap.get("parent_id"),
            )
        )
        for alias in before_snap.get("aliases", []):
            alias_occupied = await db.execute(
                select(TagAlias.id).where(TagAlias.alias == alias)
            )
            if alias_occupied.scalar_one_or_none() is not None:
                raise TagHistoryRollbackError(
                    f"无法回滚：别名「{alias}」已被其它标签占用"
                )
            tag_name_occupied = await db.execute(
                select(Tag.id).where(Tag.name == alias)
            )
            if tag_name_occupied.scalar_one_or_none() is not None:
                raise TagHistoryRollbackError(
                    f"无法回滚：别名「{alias}」与已有标签同名"
                )
            db.add(TagAlias(tag_id=tid, alias=alias))
        # 恢复素材关联（回滚前先校验素材/关联是否仍存在，避免 FK/唯一冲突）
        for link in links_by_tag.get(tid, []):
            insp_id = link["inspiration_id"]
            still_exists = await db.execute(
                select(InspirationTag.inspiration_id).where(
                    InspirationTag.inspiration_id == insp_id,
                    InspirationTag.tag_id == tid,
                )
            )
            if still_exists.scalar_one_or_none() is not None:
                continue
            db.add(
                InspirationTag(
                    inspiration_id=insp_id,
                    tag_id=tid,
                    confidence=link.get("confidence", 1.0),
                    source=link.get("source", "manual"),
                )
            )


async def _rollback_color_strip(
    db: AsyncSession, before: dict, after: dict, meta: dict
) -> None:
    """颜色剥离整批回滚：撤销颜色关联/新建颜色标签，恢复改名与合并。"""
    merges = meta.get("merges")
    if not isinstance(merges, list) or "color_links_added" not in meta:
        raise TagHistoryRollbackError(
            "旧版颜色剥离历史缺少关联明细，无法自动回滚；请使用操作前数据库备份恢复"
        )

    # 1) 删除本次新建的颜色标签（其关联随标签级联删除），并移除既有颜色标签上
    #    本次新增的关联。冲突检测已保证这些颜色标签/关联在操作后未被改动。
    created_color_ids = {
        int(tid) for tid in (meta.get("created_color_tag_ids") or [])
    }
    for cid in sorted(created_color_ids):
        tag = await db.get(Tag, cid)
        if tag is not None:
            await db.delete(tag)

    added_by_color: dict[int, list[str]] = {}
    for pair in meta.get("color_links_added") or []:
        try:
            tid = int(pair["tag_id"])
            iid = str(pair["inspiration_id"])
        except (KeyError, TypeError, ValueError):
            logger.debug("颜色剥离历史含无法解析的颜色关联明细，跳过: %r", pair)
            continue
        if tid not in created_color_ids:
            added_by_color.setdefault(tid, []).append(iid)
    for tid, ids in added_by_color.items():
        for chunk in _chunks(list(set(ids))):
            await db.execute(
                delete(InspirationTag).where(
                    InspirationTag.tag_id == tid,
                    InspirationTag.inspiration_id.in_(chunk),
                )
            )

    # 2) 先恢复改名的标签（回到旧名，释放新名）；合并目标不按 before 快照整字段
    #    还原，否则会把刚并入的源标签别名/关联错误删掉，仅恢复源标签即可。
    for tid_value in meta.get("renames") or []:
        tid = int(tid_value)
        before_snap = before.get(str(tid))
        if not before_snap:
            continue
        await _restore_tag_fields(db, tid, before_snap)
        await _restore_aliases(db, tid, before_snap.get("aliases", []))

    # 3) 重建合并源标签、恢复别名与关联（多源合并到同一目标时按各自明细恢复）
    for merge in merges:
        try:
            source_id = int(merge["source_tag_id"])
            target_id = int(merge["target_tag_id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise TagHistoryRollbackError(
                "颜色剥离历史缺少源/目标标签信息，无法回滚"
            ) from exc
        src_before = before.get(str(source_id))
        if not src_before:
            raise TagHistoryRollbackError(
                f"颜色剥离历史缺少源标签 {source_id} 的快照，无法回滚"
            )
        if await db.get(Tag, source_id) is None:
            await _ensure_name_available(db, src_before["name"], source_id)
            db.add(
                Tag(
                    id=source_id,
                    name=src_before["name"],
                    category=src_before["category"],
                    source=src_before.get("source", "manual"),
                    pinned=src_before.get("pinned", False),
                    sort_order=src_before.get("sort_order", 0),
                    description=src_before.get("description"),
                    parent_id=src_before.get("parent_id"),
                )
            )
        for alias in src_before.get("aliases", []):
            row = (
                await db.execute(select(TagAlias).where(TagAlias.alias == alias))
            ).scalar_one_or_none()
            if row is None:
                db.add(TagAlias(tag_id=source_id, alias=alias))
            elif row.tag_id == target_id:
                row.tag_id = source_id
            elif row.tag_id != source_id:
                raise TagHistoryRollbackError(
                    f"无法回滚：别名「{alias}」已被其它标签占用"
                )

    await db.flush()

    # 4) 恢复关联：源标签合并前独有的关联从目标移回，重复关联重新插入源标签。
    #    多源合并到同一目标时，各源 merged_link_ids 在合并时互不重叠，可依次移回。
    for merge in merges:
        source_id = int(merge["source_tag_id"])
        target_id = int(merge["target_tag_id"])
        merged_ids = list(merge.get("merged_link_ids") or [])
        for chunk in _chunks(merged_ids):
            await db.execute(
                update(InspirationTag)
                .where(
                    InspirationTag.tag_id == target_id,
                    InspirationTag.inspiration_id.in_(chunk),
                )
                .values(tag_id=source_id)
            )
        for entry in _duplicate_link_entries(merge):
            insp_id = entry.get("inspiration_id")
            if not insp_id:
                continue
            exists = await db.execute(
                select(InspirationTag.inspiration_id).where(
                    InspirationTag.tag_id == source_id,
                    InspirationTag.inspiration_id == insp_id,
                )
            )
            if exists.scalar_one_or_none() is None:
                db.add(
                    InspirationTag(
                        inspiration_id=insp_id,
                        tag_id=source_id,
                        confidence=entry.get("confidence", 1.0),
                        source=entry.get("source", "manual"),
                    )
                )
    await db.flush()

    # 5) 恢复 ai_extracted_tags 历史快照：删除本次新增的颜色/目标快照，
    #    还原合并时被删除的源标签快照（旧版历史无 snapshot_rollback 时跳过）。
    snapshot_info = meta.get("snapshot_rollback") or {}
    for key in ("added_color_snapshots", "added_target_snapshots"):
        for item in snapshot_info.get(key) or []:
            try:
                tag_id = int(item["tag_id"])
                log_ids = sorted({int(v) for v in item.get("log_ids") or []})
            except (KeyError, TypeError, ValueError) as exc:
                logger.debug("颜色剥离快照回滚明细无法解析，跳过: %r（%s）", item, exc)
                continue
            for chunk in _chunks(log_ids):
                await db.execute(
                    delete(AIAnalysisTag).where(
                        AIAnalysisTag.tag_id == tag_id,
                        AIAnalysisTag.log_id.in_(chunk),
                    )
                )
    for item in snapshot_info.get("source_snapshots") or []:
        try:
            source_tag_id = int(item["source_tag_id"])
        except (KeyError, TypeError, ValueError) as exc:
            logger.debug("颜色剥离源快照明细无法解析，跳过: %r（%s）", item, exc)
            continue
        rows: list[dict] = []
        for row in item.get("rows") or []:
            if isinstance(row, dict):
                log_id = row.get("log_id")
                confidence = row.get("confidence", 0.8)
                created_at = row.get("created_at")
            elif isinstance(row, (list, tuple)) and len(row) >= 3:
                log_id, confidence, created_at = row[0], row[1], row[2]
            else:
                continue
            if log_id is None:
                continue
            rows.append(
                {
                    "log_id": int(log_id),
                    "tag_id": source_tag_id,
                    "confidence": float(confidence) if confidence is not None else 0.8,
                    "created_at": _snapshot_created_at(created_at),
                }
            )
        for chunk in _chunks(rows, 200):
            await db.execute(
                sqlite_insert(AIAnalysisTag)
                .values(chunk)
                .on_conflict_do_nothing(index_elements=["log_id", "tag_id"])
            )
    await db.flush()


async def _rollback_merge(
    db: AsyncSession, before: dict, after: dict, meta: dict
) -> None:
    """merge 回滚：重建源标签行、恢复别名归属、把关联移回源标签。"""
    if "source_tag_id" not in meta or "target_tag_id" not in meta:
        raise TagHistoryRollbackError(
            "旧版颜色剥离合并历史缺少关联明细，无法自动回滚；请使用操作前数据库备份恢复"
        )
    source_id = int(meta["source_tag_id"])
    target_id = int(meta["target_tag_id"])
    src_before = before.get(str(source_id), {})
    tgt_before = before.get(str(target_id), {})

    # 1. 重建源标签行
    if await db.get(Tag, source_id) is None:
        await _ensure_name_available(db, src_before["name"], source_id)
        db.add(
            Tag(
                id=source_id,
                name=src_before["name"],
                category=src_before["category"],
                source=src_before.get("source", "manual"),
                pinned=src_before.get("pinned", False),
                sort_order=src_before.get("sort_order", 0),
                description=src_before.get("description"),
                parent_id=src_before.get("parent_id"),
            )
        )

    # 2. 恢复源标签别名：合并时重指向目标的别名行改回源标签
    moved_alias_ids = meta.get("moved_alias_ids") or []
    if moved_alias_ids:
        await db.execute(
            update(TagAlias)
            .where(TagAlias.id.in_(moved_alias_ids))
            .values(tag_id=source_id)
        )

    # 3. 恢复关联：
    #    - 合并时重指向目标的关联行改回源标签
    #    - 合并时因目标已有同素材关联而删除的源关联行，重新插入
    merged_link_ids = meta.get("merged_link_ids") or []
    if merged_link_ids:
        await db.execute(
            update(InspirationTag)
            .where(
                InspirationTag.tag_id == target_id,
                InspirationTag.inspiration_id.in_(merged_link_ids),
            )
            .values(tag_id=source_id)
        )
    for entry in _duplicate_link_entries(meta):
        insp_id = entry.get("inspiration_id")
        if not insp_id:
            continue
        exists = await db.execute(
            select(InspirationTag.inspiration_id).where(
                InspirationTag.tag_id == source_id,
                InspirationTag.inspiration_id == insp_id,
            )
        )
        if exists.scalar_one_or_none() is None:
            db.add(
                InspirationTag(
                    inspiration_id=insp_id,
                    tag_id=source_id,
                    confidence=entry.get("confidence", 1.0),
                    source=entry.get("source", "manual"),
                )
            )

    # 4. 目标标签字段防御性恢复（merge 本身不改字段，正常无需变更）
    if tgt_before:
        await _restore_tag_fields(db, target_id, tgt_before)


async def _apply_rollback(
    db: AsyncSession,
    operation: str,
    before: dict,
    after: dict,
    meta: dict,
) -> None:
    """按操作类型执行回滚（未提交，由调用方统一 commit）。"""
    if operation == "create":
        # 创建回滚 = 删除该标签（冲突检测已保证其未被后续修改/关联）
        tid = int(next(iter(after)))
        tag = await db.get(Tag, tid)
        if tag:
            await db.delete(tag)
        return

    if operation == "alias_add":
        # 移除新增的别名（after - before 的差集）
        tid = int(next(iter(after)))
        added = set(after[str(tid)]["aliases"]) - set(before.get(str(tid), {}).get("aliases", []))
        for alias in added:
            row = (
                await db.execute(
                    select(TagAlias).where(TagAlias.tag_id == tid, TagAlias.alias == alias)
                )
            ).scalar_one_or_none()
            if row:
                await db.delete(row)
        return

    if operation == "alias_remove":
        # 重新添加被删除的别名
        tid = int(next(iter(after)))
        alias = (meta or {}).get("alias")
        if alias:
            exists = await db.execute(
                select(TagAlias.id).where(TagAlias.tag_id == tid, TagAlias.alias == alias)
            )
            if exists.scalar_one_or_none() is None:
                alias_occupied = await db.execute(
                    select(TagAlias.id).where(TagAlias.alias == alias)
                )
                if alias_occupied.scalar_one_or_none() is not None:
                    raise TagHistoryRollbackError(
                        f"无法回滚：别名「{alias}」已被其它标签占用"
                    )
                tag_occupied = await db.execute(
                    select(Tag.id).where(Tag.name == alias)
                )
                if tag_occupied.scalar_one_or_none() is not None:
                    raise TagHistoryRollbackError(
                        f"无法回滚：别名「{alias}」与已有标签同名"
                    )
                db.add(TagAlias(tag_id=tid, alias=alias))
        return

    if operation == "merge":
        await _rollback_merge(db, before, after, meta)
        return

    if operation == "color_strip":
        await _rollback_color_strip(db, before, after, meta)
        return

    if operation == "delete":
        await _restore_deleted_tags(db, before, after, meta)
        return

    # rename / category_change / update / move / batch_edit：
    # 只恢复本次操作实际改动的字段；若本次未改别名，也不触碰操作后新增/删除的别名
    for tid_str, before_snap in before.items():
        tid = int(tid_str)
        after_snap = after.get(tid_str, {})
        changed_fields = set(_diff_fields(before_snap, after_snap))
        if changed_fields:
            await _restore_tag_fields(db, tid, before_snap, fields=changed_fields)
        if sorted(before_snap.get("aliases") or []) != sorted(
            after_snap.get("aliases") or []
        ):
            await _restore_aliases(db, tid, before_snap.get("aliases", []))


async def rollback_history(db: AsyncSession, history_id: int) -> dict:
    """回滚一条操作历史（单条操作级；冲突时抛 TagHistoryRollbackError）。

    返回: {"rolled_back": True, "message": ...}
    """
    row = await db.get(TagHistory, history_id)
    if not row:
        raise TagHistoryNotFoundError("历史记录未找到")

    before = json.loads(row.before_snapshot)
    after = json.loads(row.after_snapshot)
    meta = json.loads(row.meta) if row.meta else {}

    # 旧版颜色剥离的 merge 历史缺少关联/别名明细，只能明确拒绝，不能 500 或猜测恢复
    if (
        row.operation == "merge"
        and meta.get("origin") == "color_strip"
        and "source_tag_id" not in meta
    ):
        raise TagHistoryRollbackError(
            "旧版颜色剥离合并历史缺少关联明细，无法自动回滚；请使用操作前数据库备份恢复"
        )
    if row.operation == "color_strip" and (
        not isinstance(meta.get("merges"), list)
        or "color_links_added" not in meta
    ):
        raise TagHistoryRollbackError(
            "颜色剥离历史缺少回滚明细，无法自动回滚"
        )

    await _check_conflicts(db, row.operation, before, after)
    await _apply_rollback(db, row.operation, before, after, meta)

    # 回滚同样改变标签名/关联关系，登记受影响素材的文本向量重建，避免语义搜索陈旧
    affected_tag_ids = sorted(
        {int(tid) for tid in before} | {int(tid) for tid in after}
    )
    affected_ids: list[str] = []
    for chunk in _chunks(affected_tag_ids):
        rows = await db.execute(
            select(InspirationTag.inspiration_id)
            .where(InspirationTag.tag_id.in_(chunk))
            .distinct()
        )
        affected_ids.extend(rows.scalars().all())
    if affected_ids:
        from app.services.tag_crud import _rebuild_vectors_for_tag_change

        await _rebuild_vectors_for_tag_change(db, list(dict.fromkeys(affected_ids)))
    await db.commit()
    return {
        "rolled_back": True,
        "message": f"已回滚「{_OP_LABELS.get(row.operation, row.operation)}」",
    }
