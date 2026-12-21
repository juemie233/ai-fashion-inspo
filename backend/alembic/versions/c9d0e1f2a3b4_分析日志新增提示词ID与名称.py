"""AI 分析日志记录所用提示词模板 id 与名称快照

Revision ID: c9d0e1f2a3b4
Revises: 9f8e7d6c5b4a
Create Date: 2026-12-21

提示词库存储于运行时 JSON（prompt_library.json），因此这里只加普通列，
不建外键；旧日志两列可为空，由历史接口按 prompt_version 兼容展示。
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "c9d0e1f2a3b4"
down_revision = "9f8e7d6c5b4a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("ai_analysis_log", schema=None) as batch_op:
        batch_op.add_column(sa.Column("prompt_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("prompt_name", sa.String(length=200), nullable=True))
    op.create_index(
        "ix_ai_analysis_log_prompt_id",
        "ai_analysis_log",
        ["prompt_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_ai_analysis_log_prompt_id", table_name="ai_analysis_log")
    with op.batch_alter_table("ai_analysis_log", schema=None) as batch_op:
        batch_op.drop_column("prompt_name")
        batch_op.drop_column("prompt_id")
