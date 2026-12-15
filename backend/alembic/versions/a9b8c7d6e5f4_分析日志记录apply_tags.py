"""ai_analysis_log 增加 apply_tags 标记

Revision ID: a9b8c7d6e5f4
Revises: f7a8b9c0d1e2
Create Date: 2026-12-15 13:00:00.000000

记录该条分析日志是否把标签合并到素材：
- 旧数据（组合分析上线前）默认 True，视为已应用到素材，兼容「已分析」口径；
- 组合分析（apply_tags=False）只写日志与快照、不修改素材，这类日志不能算作
  「素材已分析」，因此需要显式记录；读取侧同时兼容 NULL 与 True。
"""

import sqlalchemy as sa
from alembic import op

revision = "a9b8c7d6e5f4"
down_revision = "f7a8b9c0d1e2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """增加 apply_tags 列（可空 + 默认 true，历史数据自动回填为 1）。"""
    op.add_column(
        "ai_analysis_log",
        sa.Column(
            "apply_tags",
            sa.Boolean(),
            nullable=True,
            server_default=sa.true(),
        ),
    )


def downgrade() -> None:
    """删除 apply_tags 列。"""
    with op.batch_alter_table("ai_analysis_log") as batch_op:
        batch_op.drop_column("apply_tags")
