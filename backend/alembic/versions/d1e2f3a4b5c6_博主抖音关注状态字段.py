"""博主资料新增「我的抖音是否关注该博主」同步字段

Revision ID: d1e2f3a4b5c6
Revises: c0d1e2f3a4b5
Create Date: 2026-12-16 21:50:00.000000

``douyin_followed`` 为可空布尔：None = 未同步或缺少 sec_user_id 无法判断；
True / False 表示最近一次同步「我的关注」列表的结果。
``douyin_follow_synced_at`` 是该结果的同步时间。
"""

import sqlalchemy as sa
from alembic import op


revision = "d1e2f3a4b5c6"
down_revision = "c0d1e2f3a4b5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """仅给 bloggers 表加两列；models 不参与抖音关注关系。"""
    inspector = sa.inspect(op.get_bind())
    columns = {col["name"] for col in inspector.get_columns("bloggers")}
    with op.batch_alter_table("bloggers") as batch:
        if "douyin_followed" not in columns:
            batch.add_column(sa.Column("douyin_followed", sa.Boolean(), nullable=True))
        if "douyin_follow_synced_at" not in columns:
            batch.add_column(
                sa.Column("douyin_follow_synced_at", sa.DateTime(), nullable=True)
            )


def downgrade() -> None:
    """回滚：删除博主抖音关注状态字段。"""
    with op.batch_alter_table("bloggers") as batch:
        batch.drop_column("douyin_follow_synced_at")
        batch.drop_column("douyin_followed")
