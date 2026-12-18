"""ai_analysis_log 新增帧级分析快照 frame_details

Revision ID: 63604e9ae938
Revises: e6f7a8b9c0d1
Create Date: 2026-12-18 21:33:48.108195
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '63604e9ae938'
down_revision = 'e6f7a8b9c0d1'
branch_labels = None
depends_on = None


def upgrade() -> None:
    """执行升级迁移：为分析日志增加视频帧级分析快照列。"""
    with op.batch_alter_table("ai_analysis_log", schema=None) as batch_op:
        batch_op.add_column(sa.Column("frame_details", sa.Text(), nullable=True))


def downgrade() -> None:
    """执行降级迁移（回滚）：删除帧级分析快照列。"""
    with op.batch_alter_table("ai_analysis_log", schema=None) as batch_op:
        batch_op.drop_column("frame_details")
