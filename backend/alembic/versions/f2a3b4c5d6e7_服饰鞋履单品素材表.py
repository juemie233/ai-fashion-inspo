"""新增服饰鞋履单品提取任务表与独立单品素材库表

Revision ID: f2a3b4c5d6e7
Revises: d1e2f3a4b5c6
Create Date: 2026-12-18 10:00:00.000000

背景（2026-12-18）：
- 从博主全身穿搭素材提取单件服饰/鞋履（本地 ComfyUI Qwen-Image 2.1 i2i 重绘），
  先出候选图（``garment_extraction_jobs``），用户确认后复制入独立素材库
  （``garment_items``），与素材库 ``inspirations`` 分开；
- 旧数据无需回填（两张新表从空开始）。
"""

import sqlalchemy as sa
from alembic import op

revision = "f2a3b4c5d6e7"
down_revision = "d1e2f3a4b5c6"
branch_labels = None
depends_on = None

_JOB_TABLE = "garment_extraction_jobs"
_ITEM_TABLE = "garment_items"


def upgrade() -> None:
    """创建两张新表及其索引（幂等：已存在则跳过）。"""
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())

    if _JOB_TABLE not in tables:
        op.create_table(
            _JOB_TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "inspiration_id",
                sa.String(length=36),
                sa.ForeignKey("inspirations.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "blogger_id",
                sa.Integer(),
                sa.ForeignKey("bloggers.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("task_id", sa.Integer(), nullable=True),
            sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
            sa.Column("method", sa.String(length=16), nullable=False, server_default="redraw"),
            sa.Column("model_key", sa.String(length=32), nullable=False, server_default="qwen_2_1_i2i"),
            sa.Column("workflow_hash", sa.String(length=16), nullable=False, server_default=""),
            sa.Column("params_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("total_items", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("done_items", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
        )
        op.create_index("ix_garment_extraction_jobs_inspiration_id", _JOB_TABLE, ["inspiration_id"])
        op.create_index("ix_garment_extraction_jobs_blogger_id", _JOB_TABLE, ["blogger_id"])
        op.create_index("ix_garment_extraction_jobs_status", _JOB_TABLE, ["status"])
        op.create_index("ix_garment_extraction_jobs_status_created", _JOB_TABLE, ["status", "created_at"])

    if _ITEM_TABLE not in tables:
        op.create_table(
            _ITEM_TABLE,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("category", sa.String(length=16), nullable=False, server_default="other"),
            sa.Column("color", sa.String(length=32), nullable=False, server_default=""),
            sa.Column("image_path", sa.String(length=255), nullable=False, server_default=""),
            sa.Column("thumb_path", sa.String(length=255), nullable=True),
            sa.Column(
                "source_inspiration_id",
                sa.String(length=36),
                sa.ForeignKey("inspirations.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "source_blogger_id",
                sa.Integer(),
                sa.ForeignKey("bloggers.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "extraction_job_id",
                sa.Integer(),
                sa.ForeignKey("garment_extraction_jobs.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("extraction_method", sa.String(length=16), nullable=False, server_default="redraw"),
            sa.Column(
                "created_at",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
        )
        op.create_index("ix_garment_items_category", _ITEM_TABLE, ["category"])
        op.create_index("ix_garment_items_source_inspiration_id", _ITEM_TABLE, ["source_inspiration_id"])
        op.create_index("ix_garment_items_source_blogger_id", _ITEM_TABLE, ["source_blogger_id"])
        op.create_index("ix_garment_items_extraction_job_id", _ITEM_TABLE, ["extraction_job_id"])
        op.create_index("ix_garment_items_category_created", _ITEM_TABLE, ["category", "created_at"])


def downgrade() -> None:
    """回滚：先删单品表（引用任务表），再删任务表。"""
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if _ITEM_TABLE in tables:
        op.drop_table(_ITEM_TABLE)
    if _JOB_TABLE in tables:
        op.drop_table(_JOB_TABLE)
