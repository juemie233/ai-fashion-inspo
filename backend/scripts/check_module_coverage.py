"""关键模块覆盖率地板（2026-11-04 测试体系评测 P1-2；2026-12-15 补测后上调）。

全局覆盖率 82% 会掩盖「关键模块低于均值也能过」：worker / 出图 / 搜索 / AI 设置
这些最近频繁改动、又直接触达用户的模块必须单独设地板。脚本读取当前目录的
``.coverage``（test.sh 第 1 步 pytest 生成），逐模块检查，低于地板直接退出 1。

地板值取 2026-12-15 补测后的全量实测值向下留 4~6 个百分点的安全余量
（给 Linux CI 与实现微调留空间）。只升不降；以后补测试继续往上调。

- 原有 6 项：worker / 出图 / 搜索 / AI 设置 / AI 质检（本轮补测后实测 90~99%）
- 2026-12-15 新增：f2 采集链路、scraper / face_scan / inspirations / tasks /
  generate 路由、出图与人脸任务 runner、face_client / face_crop / audit_service
"""

from __future__ import annotations

from pathlib import Path

import coverage

# 模块相对 backend/ 的路径 → 覆盖率地板（百分数，保留一位小数）
MODULE_FLOORS: dict[str, float] = {
    # 原有核心模块（2026-12-15 按补测后实测上调）
    "app/worker.py": 86.0,
    "app/services/generation_service.py": 95.0,
    "app/services/seedream_client.py": 95.0,
    "app/routers/search.py": 96.0,
    "app/routers/ai_settings.py": 94.0,
    "app/routers/ai_quality.py": 96.0,
    # f2 采集链路（2026-12-15 补测：browser/cookie/collects/fetch_stages/import 均 >99%）
    "app/services/f2/browser.py": 94.0,
    "app/services/f2/cookie.py": 93.0,
    "app/services/f2/collects.py": 95.0,
    "app/services/f2/hash_cache.py": 94.0,
    "app/services/f2/video_thumbnail.py": 94.0,
    "app/services/f2/plan.py": 94.0,
    "app/services/task_runners/f2_fetch_stages.py": 94.0,
    "app/services/task_runners/f2_import.py": 95.0,
    # 采集 / 人脸 / 素材 / 任务 / 出图路由（2026-12-15 补测后实测 98.7~100%）
    "app/routers/scraper.py": 93.0,
    "app/routers/face_scan.py": 94.0,
    "app/routers/inspirations.py": 95.0,
    "app/routers/tasks.py": 95.0,
    "app/routers/generate.py": 95.0,
    # 任务 runner 与面部服务（2026-12-15 补测后实测 96~100%）
    "app/services/task_runners/image_gen.py": 94.0,
    "app/services/task_runners/face_scan.py": 94.0,
    "app/services/face_client.py": 94.0,
    "app/services/face_crop.py": 94.0,
    "app/services/audit_service.py": 94.0,
    "app/services/person/face_candidates.py": 92.0,
}


def module_percent(cov: coverage.Coverage, path: Path) -> float:
    """返回单个文件的语句覆盖率；文件无语句时按 100 处理。"""
    _filename, statements, _excluded, missing, _missing_text = cov.analysis2(str(path))
    total = len(statements)
    if total == 0:
        return 100.0
    return (total - len(missing)) / total * 100


def main() -> int:
    cov = coverage.Coverage()
    try:
        cov.load()
    except coverage.CoverageException as exc:
        print(f"[FAIL] 读取 .coverage 失败：{exc}（请先跑 pytest --cov）")
        return 2

    root = Path(__file__).resolve().parents[1]
    failures: list[str] = []
    print("关键模块覆盖率地板：")
    for relative, floor in MODULE_FLOORS.items():
        path = root / relative
        percent = module_percent(cov, path)
        status = "OK" if percent + 1e-9 >= floor else "FAIL"
        print(f"  [{status}] {relative:48s} {percent:6.2f}%  地板 {floor:5.1f}%")
        if status == "FAIL":
            failures.append(f"{relative}: {percent:.2f}% < {floor:.1f}%")

    if failures:
        print("\n[FAIL] 以下关键模块低于覆盖率地板：")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("\n[ok] 关键模块覆盖率地板全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
