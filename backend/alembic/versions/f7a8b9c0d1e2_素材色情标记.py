"""inspirations 增加色情图片标记

Revision ID: f7a8b9c0d1e2
Revises: e5f6a7b8c9d0
Create Date: 2026-12-13 19:40:00.000000

色情标记与质量/AI 状态正交：只用于素材库安全展示，不参与质量审核或删除。
"""

import sqlalchemy as sa
from alembic import op

revision = "f7a8b9c0d1e2"
down_revision = "e5f6a7b8c9d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """增加 is_pornographic 列（默认 false，历史数据自动回填）。"""
    op.add_column(
        "inspirations",
        sa.Column(
            "is_pornographic",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    """删除 is_pornographic 列。"""
    with op.batch_alter_table("inspirations") as batch_op:
        batch_op.drop_column("is_pornographic")
