"""任务队列状态/能力常量（后端唯一真源；前端有对应展示清单用例对齐）。"""

from __future__ import annotations

TERMINAL_TASK_STATUSES = ("success", "failed", "cancelled")
ACTIVE_TASK_STATUSES = frozenset({"pending", "running"})

# 支持「运行中取消」的任务类型：执行器内部每批检查 cancelled 后自行停止。
CANCELABLE_RUNNING_TYPES = (
    "face_scan",
    "face_match",
    "tag_network_analyze",
    "f2_import",
    "batch_analyze",
    "multi_analyze",
    "quality_check",
    "vector_backfill",
    "image_gen",
    "apply_analysis",
    "garment_extract",
)

# 支持「运行中暂停」的任务类型：执行器每批检查 paused 后保存进度并返回。
PAUSABLE_RUNNING_TYPES = (
    "tag_network_analyze",
    "batch_analyze",
    "multi_analyze",
    "quality_check",
    "f2_import",
    "vector_backfill",
)
