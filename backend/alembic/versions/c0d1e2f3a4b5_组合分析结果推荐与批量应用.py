"""组合分析结果推荐与批量应用：日志 task_id + 应用批次表

Revision ID: c0d1e2f3a4b5
Revises: a9b8c7d6e5f4
Create Date: 2026-12-15 19:40:00.000000

背景（2026-12-15「组合分析结果推荐与批量应用」）：
- ``ai_analysis_log.task_id``：分析执行器通过 contextvar 把当前任务 id 写入每条日志，
  ``multi_analyze`` 才能按任务聚合对比/推荐并解析可应用日志；旧日志保持 NULL。
- ``analysis_apply_batches``：记录一次「应用某组合到素材」的范围、计数与回滚快照；
  快照在应用前落库，取消/崩溃后仍可回滚（只恢复 AI 标签与主色调，保留手动标签）。

可重入（迁移可能被中断后重跑）：列 / 表 / 索引都先检查是否存在再创建。
"""

import sqlalchemy as sa
from alembic import op

revision = "c0d1e2f3a4b5"
down_revision = "a9b8c7d6e5f4"
branch_labels = None
depends_on = None

_LOG_TASK_ID_INDEX = "ix_ai_analysis_log_task_id"
_SOURCE_INDEX = "ix_analysis_apply_batches_source_task_id"
_SOURCE_ID_INDEX = "ix_analysis_apply_batches_source_id"


def _index_names(table: str) -> set[str]:
    """当前库该表的索引名集合（重入检查用）。"""
    return {item["name"] for item in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    """新增日志 task_id 列与索引、应用批次表与索引。"""
    inspector = sa.inspect(op.get_bind())

    # 1) ai_analysis_log.task_id（可空整数；旧日志保持 NULL，不支持按任务聚合）
    columns = {col["name"] for col in inspector.get_columns("ai_analysis_log")}
    if "task_id" not in columns:
        op.add_column(
            "ai_analysis_log",
            sa.Column("task_id", sa.Integer(), nullable=True),
        )
    if _LOG_TASK_ID_INDEX not in _index_names("ai_analysis_log"):
        op.create_index(_LOG_TASK_ID_INDEX, "ai_analysis_log", ["task_id"])

    # 2) analysis_apply_batches 应用批次表（无外键：任务删除不影响批次追溯）
    if "analysis_apply_batches" not in set(inspector.get_table_names()):
        op.create_table(
            "analysis_apply_batches",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("source_task_id", sa.Integer(), nullable=False),
            sa.Column("apply_task_id", sa.Integer(), nullable=True),
            sa.Column("rollback_task_id", sa.Integer(), nullable=True),
            sa.Column("combo_key", sa.String(length=255), nullable=False),
            sa.Column("model_name", sa.String(length=128), nullable=False),
            sa.Column("prompt_label", sa.String(length=255), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("applied_count", sa.Integer(), nullable=False),
            sa.Column("failed_count", sa.Integer(), nullable=False),
            sa.Column("skipped_count", sa.Integer(), nullable=False),
            sa.Column("snapshot", sa.Text(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("rolled_back_at", sa.DateTime(), nullable=True),
        )

    # 3) 索引（表可能在上一步才创建，重新取 inspector；中断重跑也能补齐）
    indexes = _index_names("analysis_apply_batches")
    if _SOURCE_INDEX not in indexes:
        op.create_index(
            _SOURCE_INDEX, "analysis_apply_batches", ["source_task_id"]
        )
    if _SOURCE_ID_INDEX not in indexes:
        op.create_index(
            _SOURCE_ID_INDEX,
            "analysis_apply_batches",
            ["source_task_id", "id"],
        )


def downgrade() -> None:
    """回滚：删批次索引与表、删日志 task_id 索引与列（task_id 链路数据丢失）。"""
    inspector = sa.inspect(op.get_bind())
    if "analysis_apply_batches" in set(inspector.get_table_names()):
        indexes = _index_names("analysis_apply_batches")
        if _SOURCE_ID_INDEX in indexes:
            op.drop_index(_SOURCE_ID_INDEX, table_name="analysis_apply_batches")
        if _SOURCE_INDEX in indexes:
            op.drop_index(_SOURCE_INDEX, table_name="analysis_apply_batches")
        op.drop_table("analysis_apply_batches")

    if _LOG_TASK_ID_INDEX in _index_names("ai_analysis_log"):
        op.drop_index(_LOG_TASK_ID_INDEX, table_name="ai_analysis_log")
    columns = {col["name"] for col in inspector.get_columns("ai_analysis_log")}
    if "task_id" in columns:
        with op.batch_alter_table("ai_analysis_log") as batch_op:
            batch_op.drop_column("task_id")
