"""备份前存储完整性预检（只读，不阻塞备份）。

调用管理端同一套 ``admin_stats_service.integrity_check``：
- 配置了 Rust sidecar 时走 storage-audit；
- 未配置/失败自动回退 Python；
- 只报告缺失/孤立文件、可选的大小/哈希不一致与垃圾桶不变量，不删除任何文件。

用法：
    python backend/scripts/storage_audit_preflight.py --json /path/report.json
    python backend/scripts/storage_audit_preflight.py --verify-hash   # 深度校验大小 + SHA-256（慢，按需）
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

# 允许从项目根直接执行：把 backend/ 加入 sys.path，才能 import app.*
_BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND_DIR))

from app.database import async_session  # noqa: E402
from app.services import admin_stats_service  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="备份前只读完整性预检")
    parser.add_argument("--json", type=Path, help="报告输出路径；不填则打印到 stdout")
    parser.add_argument(
        "--verify-hash",
        action="store_true",
        help="深度校验：比对 DB 的 file_size 与 content_hash（读全量文件，耗时较长）",
    )
    return parser.parse_args()


async def build_report(verify_hash: bool = False) -> dict:
    """生成预检报告；``verify_hash=True`` 时追加大小/哈希不一致统计。"""
    async with async_session() as db:
        if verify_hash:
            result = await admin_stats_service.integrity_check(db, verify_hash=True)
        else:
            result = await admin_stats_service.integrity_check(db)
    return {
        "scanner": result.get("scanner", "python"),
        "missing_count": result["missing_count"],
        "orphan_count": result["orphan_count"],
        "orphan_total_size_bytes": result["orphan_total_size_bytes"],
        "missing_sample": result["missing_files"][:20],
        "orphan_sample": result["orphan_files"][:20],
        "verify_hash": bool(result.get("verify_hash", False)),
        "size_mismatch_count": result.get("size_mismatch_count", 0),
        "size_mismatch_sample": result.get("size_mismatches", [])[:20],
        "hash_mismatch_count": result.get("hash_mismatch_count", 0),
        "hash_mismatch_sample": result.get("hash_mismatches", [])[:20],
        "trash_invariant_count": len(result["trash_invariants"]),
    }


def main() -> int:
    args = parse_args()
    if args.verify_hash:
        report = asyncio.run(build_report(verify_hash=True))
    else:
        report = asyncio.run(build_report())
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    print(
        f"预检完成：scanner={report['scanner']} "
        f"missing={report['missing_count']} "
        f"orphan={report['orphan_count']} "
        f"orphan_bytes={report['orphan_total_size_bytes']} "
        f"size_mismatch={report.get('size_mismatch_count', 0)} "
        f"hash_mismatch={report.get('hash_mismatch_count', 0)} "
        f"trash_violations={report['trash_invariant_count']}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
