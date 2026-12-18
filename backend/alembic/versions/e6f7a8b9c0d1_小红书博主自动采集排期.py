"""新增小红书博主自动采集排期表 xhs_author_schedules

Revision ID: e6f7a8b9c0d1
Revises: d5e6f7a8b9c0
Create Date: 2026-12-18 21:30:00.000000

按已登记小红书博主配置自动采集排期：每个博主一条，到期创建按博主采集任务；
同一时间只允许一条小红书活动任务，增量跳过已入库笔记。
"""

from alembic import op
import sqlalchemy as sa


revision = "e6f7a8b9c0d1"
down_revision = "d5e6f7a8b9c0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建小红书博主自动采集排期表及索引。"""
    op.create_table(
        "xhs_author_schedules",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("blogger_id", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("interval_minutes", sa.Integer(), nullable=False),
        sa.Column("max_notes", sa.Integer(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(), nullable=True),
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
        sa.ForeignKeyConstraint(
            ["blogger_id"], ["bloggers.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("xhs_author_schedules", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_xhs_author_schedules_blogger_id"),
            ["blogger_id"],
            unique=True,
        )
        batch_op.create_index(
            batch_op.f("ix_xhs_author_schedules_enabled"),
            ["enabled"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_xhs_author_schedules_next_run_at"),
            ["next_run_at"],
            unique=False,
        )


def downgrade() -> None:
    """回滚：删除小红书博主自动采集排期表。"""
    with op.batch_alter_table("xhs_author_schedules", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_xhs_author_schedules_next_run_at"))
        batch_op.drop_index(batch_op.f("ix_xhs_author_schedules_enabled"))
        batch_op.drop_index(batch_op.f("ix_xhs_author_schedules_blogger_id"))
    op.drop_table("xhs_author_schedules")
