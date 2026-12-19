"""合并同平台同名重复博主（数据修复脚本）。

背景（2026-12-11）：抖音补全时出现「反查到 sec_user_id 已绑定到另一位博主」，
进一步排查发现库里存在**同平台同名**的两行博主：一行有 sec_user_id/主页资料，
另一行没有；两行各自挂着一部分素材。典型原因是按作者昵称建博主时产生重复行。

本脚本按 ``platform + name`` 找重复组，选一行作为保留行（canonical），
把其余行的素材关联、人脸特征、跳过记录合并过去，再删除重复行。

- 默认 dry-run，只打印合并计划；``--apply`` 才写库。
- 写库前会把待删除行与关联 ID 备份到 ``storage/backups/``。
- 不合并不同名的博主；名称必须完全相同才进入候选。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.config import settings  # noqa: E402

# 合并时从 donor 补到 canonical 的字段（只补 canonical 的空缺）
_FILL_FIELDS = [
    "xhs_id",
    "ip_location",
    "profile_url",
    "avatar_path",
    "bio",
    "source",
    "person_group_id",
    "face_match_threshold",
    "follower_count",
    "following_count",
    "aweme_count",
    "total_favorited",
    "stats_synced_at",
]


def _is_blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _association_counts(conn: sqlite3.Connection, blogger_id: int) -> dict[str, int]:
    return {
        "works": conn.execute(
            "select count(*) from inspiration_bloggers where blogger_id=?", (blogger_id,)
        ).fetchone()[0],
        "faces": conn.execute(
            "select count(*) from blogger_face_embeddings where blogger_id=?", (blogger_id,)
        ).fetchone()[0],
        "skips": conn.execute(
            "select count(*) from blogger_enrichment_skips where blogger_id=?", (blogger_id,)
        ).fetchone()[0],
    }


def _choose_canonical(rows: list[sqlite3.Row], conn: sqlite3.Connection) -> sqlite3.Row:
    """优先保留有 sec_user_id 的行；其次保留素材关联更多的行。"""
    with_uid = [r for r in rows if not _is_blank(r["platform_user_id"])]
    candidates = with_uid or rows
    return max(
        candidates,
        key=lambda r: (
            _association_counts(conn, r["id"])["works"],
            -r["id"],
        ),
    )


def _find_groups(conn: sqlite3.Connection) -> list[list[sqlite3.Row]]:
    groups = conn.execute(
        """
        select platform, name, count(*) as n
        from bloggers
        group by platform, name
        having n > 1
        order by n desc, platform, name
        """
    ).fetchall()
    result = []
    for group in groups:
        rows = conn.execute(
            "select * from bloggers where platform=? and name=? order by id",
            (group["platform"], group["name"]),
        ).fetchall()
        result.append(rows)
    return result


def _backup_row(row: sqlite3.Row) -> dict:
    """把 sqlite Row 转成可 JSON 序列化的 dict（bytes 以 hex 保存）。"""
    out: dict = {}
    for key in row.keys():
        value = row[key]
        if isinstance(value, (bytes, bytearray, memoryview)):
            out[key] = {"hex": bytes(value).hex()}
        else:
            out[key] = value
    return out


def _donor_references(conn: sqlite3.Connection, donor_id: int) -> dict:
    """收集删除 donor 前会被迁移/级联/置空的全部关联记录，供人工回滚。"""
    return {
        "works": [
            _backup_row(r)
            for r in conn.execute(
                "select * from inspiration_bloggers where blogger_id=?", (donor_id,)
            ).fetchall()
        ],
        "face_embeddings": [
            _backup_row(r)
            for r in conn.execute(
                "select * from blogger_face_embeddings where blogger_id=?", (donor_id,)
            ).fetchall()
        ],
        "enrichment_skips": [
            _backup_row(r)
            for r in conn.execute(
                "select * from blogger_enrichment_skips where blogger_id=?", (donor_id,)
            ).fetchall()
        ],
        "matched_face_detections": [
            _backup_row(r)
            for r in conn.execute(
                "select * from inspiration_face_detections where matched_blogger_id=?",
                (donor_id,),
            ).fetchall()
        ],
        "person_groups_primary": [
            _backup_row(r)
            for r in conn.execute(
                "select * from person_groups where primary_blogger_id=?", (donor_id,)
            ).fetchall()
        ],
        "xhs_author_schedules": [
            _backup_row(r)
            for r in conn.execute(
                "select * from xhs_author_schedules where blogger_id=?", (donor_id,)
            ).fetchall()
        ],
    }


def _build_backup(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> dict:
    backup: dict = {"generated_at": datetime.now().isoformat(timespec="seconds"), "groups": []}
    for group in rows:
        canonical = _choose_canonical(group, conn)
        donors = [r for r in group if r["id"] != canonical["id"]]
        backup["groups"].append(
            {
                "canonical": _backup_row(canonical),
                "donors": [_backup_row(d) for d in donors],
                "donor_references": {
                    str(d["id"]): _donor_references(conn, d["id"]) for d in donors
                },
            }
        )
    return backup


def _merge_group(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> tuple[int, int]:
    canonical = _choose_canonical(rows, conn)
    donors = [r for r in rows if r["id"] != canonical["id"]]
    if not donors:
        return 0, 0

    updates: dict[str, object] = {}
    for field in _FILL_FIELDS:
        if _is_blank(canonical[field]):
            value = next((d[field] for d in donors if not _is_blank(d[field])), None)
            if value is not None:
                updates[field] = value
    if updates:
        set_sql = ", ".join(f"{field}=?" for field in updates)
        conn.execute(
            f"update bloggers set {set_sql} where id=?",
            (*updates.values(), canonical["id"]),
        )

    for donor in donors:
        # 先把 donor 的素材关联搬到 canonical；同一素材已挂在 canonical 上的跳过
        conn.execute(
            """
            delete from inspiration_bloggers
            where blogger_id=?
              and inspiration_id in (
                select inspiration_id from inspiration_bloggers where blogger_id=?
              )
            """,
            (donor["id"], canonical["id"]),
        )
        conn.execute(
            "update inspiration_bloggers set blogger_id=? where blogger_id=?",
            (canonical["id"], donor["id"]),
        )

        # 人脸特征/跳过记录：canonical 已有就丢 donor，没有就搬过去（保持唯一）
        for table in ("blogger_face_embeddings", "blogger_enrichment_skips"):
            has_canonical = conn.execute(
                f"select 1 from {table} where blogger_id=? limit 1", (canonical["id"],)
            ).fetchone()
            if has_canonical:
                conn.execute(f"delete from {table} where blogger_id=?", (donor["id"],))
            else:
                conn.execute(
                    f"update {table} set blogger_id=? where blogger_id=?",
                    (canonical["id"], donor["id"]),
                )

        # 其他引用 bloggers.id 的表：迁移到 canonical，避免删除时 SET NULL / CASCADE 丢数据
        conn.execute(
            "update inspiration_face_detections set matched_blogger_id=? "
            "where matched_blogger_id=?",
            (canonical["id"], donor["id"]),
        )
        conn.execute(
            "update person_groups set primary_blogger_id=? where primary_blogger_id=?",
            (canonical["id"], donor["id"]),
        )
        canonical_schedule = conn.execute(
            "select id from xhs_author_schedules where blogger_id=?", (canonical["id"],)
        ).fetchone()
        donor_schedule = conn.execute(
            "select id from xhs_author_schedules where blogger_id=?", (donor["id"],)
        ).fetchone()
        if donor_schedule is not None:
            if canonical_schedule is None:
                conn.execute(
                    "update xhs_author_schedules set blogger_id=? where id=?",
                    (canonical["id"], donor_schedule["id"]),
                )
            else:
                print(
                    f"  注意：#{canonical['id']} 与 #{donor['id']} 均有自动采集排期；"
                    f"保留 #{canonical_schedule['id']}，丢弃 #{donor_schedule['id']}"
                    "（两份排期均已写入备份 JSON）"
                )
                conn.execute(
                    "delete from xhs_author_schedules where id=?", (donor_schedule["id"],)
                )

        conn.execute("delete from bloggers where id=?", (donor["id"],))

    return canonical["id"], len(donors)


def _run(args: argparse.Namespace) -> int:
    db_path = Path(settings.db_file_path)
    if not db_path.exists():
        print(f"数据库不存在：{db_path}")
        return 1
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")

    groups = _find_groups(conn)
    if not groups:
        print("没有同平台同名重复博主。")
        conn.close()
        return 0

    total_donors = sum(len(g) - 1 for g in groups)
    print(f"发现 {len(groups)} 组同名重复，涉及 {total_donors} 个待删除重复行：")
    for group in groups:
        canonical = _choose_canonical(group, conn)
        names = "、".join(
            f"#{r['id']}({_association_counts(conn, r['id'])['works']} 素材)"
            for r in group
        )
        print(f"  {group[0]['platform']} / {group[0]['name']}: {names} → 保留 #{canonical['id']}")

    if not args.apply:
        print("dry-run：未写库；加 --apply 执行合并。")
        conn.close()
        return 0

    backup = _build_backup(conn, groups)
    backup_dir = Path(settings.storage_root) / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / f"blogger_duplicate_merge_{datetime.now():%Y%m%d_%H%M%S}.json"
    backup_path.write_text(json.dumps(backup, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已备份待删除行：{backup_path}")

    conn.execute("BEGIN IMMEDIATE")
    try:
        merged = 0
        for group in groups:
            canonical_id, donor_count = _merge_group(conn, group)
            if donor_count:
                print(f"  合并完成：保留 #{canonical_id}，删除 {donor_count} 行")
                merged += donor_count
        conn.commit()
    except Exception:
        conn.rollback()
        conn.close()
        raise

    problems = conn.execute("PRAGMA foreign_key_check").fetchall()
    if problems:
        print(f"外键检查异常：{problems}")
    else:
        print(f"完成：删除 {merged} 个重复博主行，外键检查通过。")
    conn.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="合并同平台同名重复博主")
    parser.add_argument("--apply", action="store_true", help="实际写库（默认只 dry-run）")
    return _run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
