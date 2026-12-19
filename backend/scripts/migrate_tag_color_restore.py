"""存量袜类/丝袜与鞋靴 item_type 标签颜色恢复迁移脚本。

用法（在 backend 目录执行）：
    python scripts/migrate_tag_color_restore.py                   # dry-run 预览
    python scripts/migrate_tag_color_restore.py --apply           # 写库前自动备份并执行
    python scripts/migrate_tag_color_restore.py --out report.json # 可选：结果写入文件

``--apply`` 会先用 SQLite 在线备份 API 生成整库快照（默认落到
``storage/_db_backups/fashion_inspo_before_tag_color_restore_<时间>.db``），
再把迁移明细 JSON 备份写入 ``storage/backups/tag_color_restore_<时间>.json``；
两步备份都成功后才提交标签迁移事务。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.database import async_session  # noqa: E402
from app.services.tag_color_restore import (  # noqa: E402
    apply_color_restore,
    dry_run_color_restore,
)


def _backup_database(db_path: Path, backup_dir: Path, stamp: str) -> Path:
    """用 SQLite 在线备份 API 生成整库快照（WAL 在线安全，不阻塞读）。"""
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"fashion_inspo_before_tag_color_restore_{stamp}.db"
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    # 目标文件是本次新建的备份快照，确实需要以读写方式创建并写入
    dst = sqlite3.connect(str(target))  # noqa: scripts-check
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return target


async def _run(apply: bool) -> dict:
    if not apply:
        async with async_session() as db:
            return await dry_run_color_restore(db)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    db_backup = _backup_database(
        settings.db_file_path,
        Path(settings.storage_root) / "_db_backups",
        stamp,
    )
    json_backup = (
        Path(settings.storage_root) / "backups" / f"tag_color_restore_{stamp}.json"
    )
    async with async_session() as db:
        result = await apply_color_restore(db, backup_path=json_backup)
    result["db_backup_path"] = str(db_backup)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(
        description="存量袜类/鞋靴标签颜色恢复迁移（默认 dry-run，--apply 写库前自动备份）"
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
