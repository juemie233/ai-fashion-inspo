"""标签体系迁移脚本：body_part 清理、item_feature、item_type 颜色前缀拆分。

用法（在 backend 目录执行）：
    python scripts/migrate_tag_taxonomy.py                 # dry-run
    python scripts/migrate_tag_taxonomy.py --apply         # 执行并提交
    python scripts/migrate_tag_taxonomy.py --out report.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import async_session  # noqa: E402
from app.services.tag_taxonomy_migration import migrate_tag_taxonomy  # noqa: E402


async def _run(apply: bool) -> dict:
    async with async_session() as db:
        return await migrate_tag_taxonomy(db, apply=apply)


def main() -> None:
    parser = argparse.ArgumentParser(description="标签体系分类迁移（只读 dry-run / --apply 执行）")
    parser.add_argument("--apply", action="store_true", help="真正写库；不传则只预览")
    parser.add_argument("--out", default="", help="可选：把结果 JSON 写入指定文件")
    args = parser.parse_args()
    result = asyncio.run(_run(args.apply))
    text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
