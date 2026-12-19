"""合并服饰鞋履单品素材表与主分支的迁移头（无结构变更）

Revision ID: 9f8e7d6c5b4a
Revises: f2a3b4c5d6e7, 7c9d1e2f3a4b
Create Date: 2026-12-19 13:00:00.000000

合并 feat/garment-extraction 与 master 合并后产生的两个 Alembic head。
两条分支均从 d1e2f3a4b5c6 分出：一侧新增服饰鞋履表，另一侧跑完了
f2 排期/xhs 排期/话题隔离/帧级快照等主链迁移；本迁移只做图拓扑合并。
"""

import sqlalchemy as sa  # noqa: F401  (保持与其它迁移一致的导入风格)

from alembic import op  # noqa: F401

revision = "9f8e7d6c5b4a"
down_revision = ("f2a3b4c5d6e7", "7c9d1e2f3a4b")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """合并点无需执行结构变更。"""
    pass


def downgrade() -> None:
    """回退合并点只会拆回两个分支 head，不执行结构变更。"""
    pass
