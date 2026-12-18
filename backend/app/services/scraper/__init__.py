"""采集服务：编排采集任务、下载图片、入库、触发 AI 分析，以及采集引擎管理。

本包按领域拆分（原 scraper_service.py 1164 行）：
- ``process.py``：Chrome/CDP 检测、采集子进程启动/自动续采/取消信号
- ``tasks.py``：采集任务 CRUD / 取消 / 重试 / 日志 / 采集源状态
- ``schedules.py``：定时采集计划 CRUD 与到期执行
- ``cookies.py``：平台 Cookie 导入 / 状态 / 删除
- ``extension.py``：浏览器插件会话任务记录
- ``results.py``：统计看板 / 任务结果列表 / 结果批量移入垃圾桶
- ``roi.py``：采集 ROI 漏斗（按关键词 / 博主拆解采集量 → 入库量 → 合格率）
- ``f2_authors.py``：f2 博主清单（下载白名单里到底有谁、各自入库了多少条素材）
- ``f2_results.py``：f2 一键获取的批次结果浏览与审查（按批次清单定位本批素材）
- ``f2_bloggers.py``：f2 入库后补建来源作者博主并绑定素材（自动登记，不进下载白名单）

``scraper_service.py`` 保留为兼容薄壳（re-export 全部符号），既有引用不变。
"""

# 薄壳：保持 from app.services.scraper_service import ... 的引用路径不变
from app.services.scraper.process import (
    CHROME_DEBUG_CMD,
    _check_cdp,
    _launch_scraper_process,
    _maybe_auto_retry,
    _safe_launch,
    _scraper_pids,
    _scraper_retry_count,
    check_cdp,
    has_active_platform_scraper_task,
    has_active_scraper_tasks,
)
from app.services.scraper.cookies import (
    _COOKIE_PLATFORMS,
    _validate_cookie_platform,
    delete_cookies,
    get_cookie_status,
    import_cookies,
)
from app.services.scraper.cookie_verify import (
    invalidate_verification,
    peek_verification,
    verify_platform_cookie,
)
from app.services.scraper.tasks import (
    cancel_scraper_task,
    clear_all_scraper_tasks,
    create_scraper_task,
    delete_single_scraper_task,
    get_scraper_sources,
    get_task_log,
    list_scraper_tasks,
    retry_failed_scraper_tasks,
    retry_single_task,
)
from app.services.scraper.schedules import (
    _SCHEDULE_PLATFORMS,
    _SCHEDULE_SORT_MODES,
    _advance_next_run,
    _build_schedule_task_config,
    _validate_schedule_platform,
    create_schedule,
    delete_schedule,
    list_schedules,
    run_due_schedules,
    run_schedule_now,
    update_schedule,
)
from app.services.scraper.xhs_author_schedules import (
    bulk_create_schedules as xhs_bulk_create_schedules,
    create_schedule as xhs_create_author_schedule,
    delete_schedule as xhs_delete_author_schedule,
    ensure_schedules_for_bloggers as xhs_ensure_author_schedules,
    create_full_history_task as xhs_create_full_history_task,
    list_eligible_bloggers as xhs_list_eligible_bloggers,
    list_schedules as xhs_list_author_schedules,
    run_due_xhs_author_schedules,
    run_schedule_now as xhs_run_author_schedule_now,
    update_schedule as xhs_update_author_schedule,
)
from app.services.scraper.extension import complete_extension_task, create_extension_task
from app.services.scraper.results import (
    batch_delete_task_results,
    get_scraper_stats,
    get_task_results,
)
from app.services.scraper.roi import get_collection_roi
from app.services.scraper.f2_authors import get_f2_authors
from app.services.scraper.f2_results import (
    RESULT_FILTERS,
    delete_f2_task_results,
    get_f2_task_results,
    register_f2_task_bloggers,
    restore_f2_task_results,
    trash_f2_task_results,
)

# 兼容别名：_utcnow 与 app.utils.time.utcnow 实现一致（收敛历史遗留）
from app.utils.time import utcnow as _utcnow

__all__ = [
    # process
    "CHROME_DEBUG_CMD",
    "_check_cdp",
    "_launch_scraper_process",
    "_maybe_auto_retry",
    "_safe_launch",
    "_scraper_pids",
    "_scraper_retry_count",
    "check_cdp",
    "has_active_platform_scraper_task",
    "has_active_scraper_tasks",
    # cookies
    "_COOKIE_PLATFORMS",
    "_validate_cookie_platform",
    "delete_cookies",
    "get_cookie_status",
    "import_cookies",
    # cookie_verify
    "invalidate_verification",
    "peek_verification",
    "verify_platform_cookie",
    # tasks
    "cancel_scraper_task",
    "clear_all_scraper_tasks",
    "create_scraper_task",
    "delete_single_scraper_task",
    "get_scraper_sources",
    "get_task_log",
    "list_scraper_tasks",
    "retry_failed_scraper_tasks",
    "retry_single_task",
    # schedules
    "_SCHEDULE_PLATFORMS",
    "_SCHEDULE_SORT_MODES",
    "_advance_next_run",
    "_build_schedule_task_config",
    "_validate_schedule_platform",
    "create_schedule",
    "delete_schedule",
    "list_schedules",
    "run_due_schedules",
    "run_schedule_now",
    "update_schedule",
    "xhs_bulk_create_schedules",
    "xhs_create_author_schedule",
    "xhs_delete_author_schedule",
    "xhs_ensure_author_schedules",
    "xhs_create_full_history_task",
    "xhs_list_eligible_bloggers",
    "xhs_list_author_schedules",
    "run_due_xhs_author_schedules",
    "xhs_run_author_schedule_now",
    "xhs_update_author_schedule",
    # extension
    "complete_extension_task",
    "create_extension_task",
    # results
    "batch_delete_task_results",
    "get_scraper_stats",
    "get_task_results",
    # roi（采集 ROI 漏斗）
    "get_collection_roi",
    # f2 博主清单（下载白名单里到底有谁）
    "get_f2_authors",
    # f2 结果浏览与审查（批次清单口径）
    "RESULT_FILTERS",
    "delete_f2_task_results",
    "get_f2_task_results",
    "register_f2_task_bloggers",
    "restore_f2_task_results",
    "trash_f2_task_results",
    # 兼容
    "_utcnow",
]
