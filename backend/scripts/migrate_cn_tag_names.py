"""存量英文标签汉化迁移脚本。

用法（在 backend 目录执行）：
    python scripts/migrate_cn_tag_names.py                   # dry-run 预览
    python scripts/migrate_cn_tag_names.py --apply           # 写库前自动备份并执行
    python scripts/migrate_cn_tag_names.py --out report.json # 可选：结果写入文件

把历史纯英文标签（Oversized / CleanFit / Lolita / Y2K 及其 Oversized 变体、
纯单位标签）替换为中文标签：
- 目标标签不存在时原地改名，保留标签 ID、关联与历史快照；
- 目标标签已存在时合并：素材关联与 ai_extracted_tags 历史快照都迁移到目标并去重，
  再删除源标签，避免历史分析记录因标签删除而丢失；
- 迁移完成后把受影响素材登记到文本向量回填队列；
- ``--apply`` 会先做整库 SQLite 在线备份与 JSON 迁移明细备份，最后提交事务。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.database import async_session  # noqa: E402
from app.models.inspiration import AIAnalysisTag  # noqa: E402
from app.models.tag import InspirationTag, Tag, TagAlias  # noqa: E402
from app.services.task_runners.vector_backfill import enqueue_vector_backfills  # noqa: E402

# 旧英文标签 → 中文目标标签。目标不存在时改名；目标存在时合并（保留历史快照）。
TAG_CN_MAP: dict[str, str] = {
    "Oversized": "宽松",
    "Oversized版型": "宽松版型",
    "oversized版型": "宽松版型",
    "CleanFit": "清爽简约",
    "Lolita": "洛丽塔",
    "Y2K": "千禧风",
    "40cm": "40厘米",
    "55cm": "55厘米",
    "70cm": "70厘米",
}


def _has_chinese(value: str) -> bool:
    return any("一" <= char <= "鿿" for char in value)


def _backup_database(db_path: Path, backup_dir: Path, stamp: str) -> Path:
    """用 SQLite 在线备份 API 生成整库快照（WAL 在线安全，不阻塞读）。"""
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"fashion_inspo_before_tag_cn_{stamp}.db"
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    # 目标文件是本次新建的备份快照，确实需要以读写方式创建并写入
    dst = sqlite3.connect(str(target))  # noqa: scripts-check
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return target


async def _find_tag(db: Any, name: str) -> Tag | None:
    result = await db.execute(select(Tag).where(Tag.name == name))
    return result.scalar_one_or_none()


async def _plan(db: Any) -> list[dict[str, Any]]:
    """生成迁移计划（dry-run 与 apply 共用）。"""
    items: list[dict[str, Any]] = []
    for source_name, target_name in TAG_CN_MAP.items():
        source = await _find_tag(db, source_name)
        if source is None:
            continue
        target = await _find_tag(db, target_name) if source_name != target_name else None
        insp_count = (
            await db.execute(
                select(InspirationTag).where(InspirationTag.tag_id == source.id)
            )
        ).scalars().all()
        snap_count = (
            await db.execute(
                select(AIAnalysisTag).where(AIAnalysisTag.tag_id == source.id)
            )
        ).scalars().all()
        target_links = set()
        if target is not None:
            target_links = set(
                (
                    await db.execute(
                        select(InspirationTag.inspiration_id).where(
                            InspirationTag.tag_id == target.id
                        )
                    )
                )
                .scalars()
                .all()
            )
        items.append(
            {
                "source_id": source.id,
                "source_name": source.name,
                "source_category": source.category,
                "target_name": target_name,
                "target_id": target.id if target is not None else None,
                "target_category": target.category if target is not None else None,
                "action": "merge" if target is not None else "rename",
                "inspiration_links": len(insp_count),
                "snapshot_rows": len(snap_count),
                "duplicate_links": sum(
                    1 for row in insp_count if row.inspiration_id in target_links
                ),
            }
        )
    return items


async def _apply(db: Any, plan: list[dict[str, Any]]) -> dict[str, Any]:
    affected_ids: set[str] = set()
    renamed = 0
    merged = 0
    links_moved = 0
    target_links_created = 0
    snapshots_moved = 0
    target_snapshots_created = 0

    created_targets: list[str] = []
    for item in plan:
        source = await db.get(Tag, item["source_id"])
        if source is None:
            continue
        target = await _find_tag(db, item["target_name"])
        if target is None:
            source_links = (
                await db.execute(
                    select(InspirationTag).where(InspirationTag.tag_id == source.id)
                )
            ).scalars().all()
            affected_ids.update(row.inspiration_id for row in source_links)
            source.name = item["target_name"]
            await db.flush()
            renamed += 1
            continue

        source_links = (
            await db.execute(
                select(InspirationTag).where(InspirationTag.tag_id == source.id)
            )
        ).scalars().all()
        affected_ids.update(row.inspiration_id for row in source_links)

        # 素材关联：已有关联的目标素材去重跳过，其余转指向目标。
        insert_links = (
            sqlite_insert(InspirationTag)
            .from_select(
                ["inspiration_id", "tag_id", "confidence", "source"],
                select(
                    InspirationTag.inspiration_id,
                    target.id,
                    InspirationTag.confidence,
                    InspirationTag.source,
                ).where(InspirationTag.tag_id == source.id),
            )
            .on_conflict_do_nothing(index_elements=["inspiration_id", "tag_id"])
        )
        result = await db.execute(insert_links)
        target_links_created += result.rowcount or 0
        result = await db.execute(
            delete(InspirationTag).where(InspirationTag.tag_id == source.id)
        )
        links_moved += result.rowcount or 0

        # 历史快照：同日志已有目标标签时去重，其余迁移后再删源快照，避免丢失。
        insert_snapshots = (
            sqlite_insert(AIAnalysisTag)
            .from_select(
                ["log_id", "tag_id", "confidence", "created_at"],
                select(
                    AIAnalysisTag.log_id,
                    target.id,
                    AIAnalysisTag.confidence,
                    AIAnalysisTag.created_at,
                ).where(AIAnalysisTag.tag_id == source.id),
            )
            .on_conflict_do_nothing(index_elements=["log_id", "tag_id"])
        )
        result = await db.execute(insert_snapshots)
        target_snapshots_created += result.rowcount or 0
        result = await db.execute(
            delete(AIAnalysisTag).where(AIAnalysisTag.tag_id == source.id)
        )
        snapshots_moved += result.rowcount or 0

        # 别名先搬迁到目标（同名别名去重），避免随源标签级联删除。
        aliases = (
            await db.execute(select(TagAlias).where(TagAlias.tag_id == source.id))
        ).scalars().all()
        for alias in aliases:
            conflict = (
                await db.execute(
                    select(TagAlias.id).where(
                        TagAlias.alias == alias.alias,
                        TagAlias.id != alias.id,
                    )
                )
            ).scalar_one_or_none()
            if conflict is not None:
                await db.delete(alias)
            else:
                alias.tag_id = target.id
        await db.flush()

        await db.delete(source)
        await db.flush()
        merged += 1
        created_targets.append(item["target_name"])

    if affected_ids:
        await enqueue_vector_backfills(db, sorted(affected_ids))
    await db.commit()
    return {
        "renamed_tags": renamed,
        "merged_tags": merged,
        "merged_targets": created_targets,
        "target_links_created": target_links_created,
        "links_moved": links_moved,
        "target_snapshots_created": target_snapshots_created,
        "snapshots_moved": snapshots_moved,
        "affected_inspirations": len(affected_ids),
        "remaining_non_chinese_tags": await _remaining_non_chinese(db),
    }


async def _remaining_non_chinese(db: Any) -> list[dict[str, Any]]:
    rows = (await db.execute(select(Tag))).scalars().all()
    return [
        {"id": tag.id, "name": tag.name, "category": tag.category}
        for tag in rows
        if not _has_chinese(tag.name)
    ]


async def _run(apply: bool) -> dict[str, Any]:
    if not apply:
        async with async_session() as db:
            plan = await _plan(db)
            return {
                "mode": "dry-run",
                "plan": plan,
                "remaining_non_chinese_tags": await _remaining_non_chinese(db),
            }

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    db_backup = _backup_database(
        settings.db_file_path,
        Path(settings.storage_root) / "_db_backups",
        stamp,
    )
    json_backup = Path(settings.storage_root) / "backups" / f"tag_cn_{stamp}.json"
    async with async_session() as db:
        plan = await _plan(db)
        result = await _apply(db, plan)
    result["mode"] = "apply"
    result["plan"] = plan
    result["db_backup_path"] = str(db_backup)
    json_backup.parent.mkdir(parents=True, exist_ok=True)
    json_backup.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    result["json_backup_path"] = str(json_backup)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(
        description="存量英文标签汉化迁移（默认 dry-run，--apply 写库前自动备份）"
    )
    parser.add_argument("--apply", action="store_true", help="写库；不传则只预览")
    parser.add_argument("--out", default="", help="可选：把结果 JSON 写入指定文件")
    args = parser.parse_args()
    result = asyncio.run(_run(args.apply))
    text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
