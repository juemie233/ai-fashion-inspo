"""新增 f2 博主独立排期表 f2_author_schedules

Revision ID: c9e4a1b7d2f8
Revises: d1e2f3a4b5c6
Create Date: 2026-12-18 14:00:00.000000

按 TODO「f2 按博主独立排期（方案 B）」新增独立表：每个 f2 博主一条记录，
由后端调度循环按「该博主最近一次 f2_import 任务创建时间 + 间隔」判断到期。
与全局 f2 自动获取和关键词采集计划（scraper_schedules）互相隔离。
"""

from alembic import op
import sqlalchemy as sa


revision = "c9e4a1b7d2f8"
down_revision = "d1e2f3a4b5c6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建 f2 博主独立排期表及唯一/启用索引。"""
    op.create_table(
        "f2_author_schedules",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("author_sec_user_id", sa.String(length=128), nullable=False),
        sa.Column("author_name", sa.String(length=128), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("interval_minutes", sa.Integer(), nullable=False),
        sa.Column("since_days", sa.Integer(), nullable=True),
        sa.Column("last_run_at", sa.DateTime(), nullable=True),
        sa.Column("last_task_id", sa.Integer(), nullable=True),
        sa.Column("run_count", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("f2_author_schedules", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_f2_author_schedules_author_sec_user_id"),
            ["author_sec_user_id"],
            unique=True,
        )
        batch_op.create_index(
            batch_op.f("ix_f2_author_schedules_enabled"), ["enabled"], unique=False
        )


def downgrade() -> None:
    """回滚：删除 f2 博主独立排期表。"""
    with op.batch_alter_table("f2_author_schedules", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_f2_author_schedules_enabled"))
        batch_op.drop_index(batch_op.f("ix_f2_author_schedules_author_sec_user_id"))
    op.drop_table("f2_author_schedules")
