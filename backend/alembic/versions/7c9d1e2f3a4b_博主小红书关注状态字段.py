"""博主资料新增「我的小红书是否关注该博主」同步字段

Revision ID: 7c9d1e2f3a4b
Revises: 63604e9ae938
Create Date: 2026-12-18 22:10:00.000000

``xhs_followed`` 为可空布尔：None = 未同步/无法判断；True / False 表示最近一次
关注列表同步的结果。``xhs_follow_synced_at`` 是该结果的同步时间。
"""

import sqlalchemy as sa
from alembic import op


revision = "7c9d1e2f3a4b"
down_revision = "63604e9ae938"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """给 bloggers 表增加小红书关注状态与同步时间字段。"""
    inspector = sa.inspect(op.get_bind())
    columns = {col["name"] for col in inspector.get_columns("bloggers")}
    with op.batch_alter_table("bloggers") as batch:
        if "xhs_followed" not in columns:
            batch.add_column(sa.Column("xhs_followed", sa.Boolean(), nullable=True))
        if "xhs_follow_synced_at" not in columns:
            batch.add_column(
                sa.Column("xhs_follow_synced_at", sa.DateTime(), nullable=True)
            )


def downgrade() -> None:
    """回滚：删除小红书关注状态字段。"""
    with op.batch_alter_table("bloggers") as batch:
        batch.drop_column("xhs_follow_synced_at")
        batch.drop_column("xhs_followed")
