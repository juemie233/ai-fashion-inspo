"""话题平台隔离与 f2 作品级去重

Revision ID: d5e6f7a8b9c0
Revises: c9e4a1b7d2f8
Create Date: 2026-12-18 19:00:00.000000

- ``scraper_hashtags`` 新增 ``platform``：话题榜严格按平台隔离（小红书/抖音各自计数）；
  名称唯一约束由全局唯一改为 ``(name, platform)`` 唯一；历史行按来源博主/链接回填平台。
- 新增 ``f2_hashtag_works``：f2 话题写入的作品级幂等记录，重复导入/回滚后重导不重复累计。
"""

from alembic import op
import sqlalchemy as sa


revision = "d5e6f7a8b9c0"
down_revision = "c9e4a1b7d2f8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """加平台列/组合唯一索引/作品级去重表，并回填历史话题平台。"""
    with op.batch_alter_table("scraper_hashtags", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "platform",
                sa.String(length=32),
                server_default=sa.text("'other'"),
                nullable=False,
            )
        )
        batch_op.drop_index(batch_op.f("ix_scraper_hashtags_name"))
        batch_op.create_index(
            batch_op.f("ix_scraper_hashtags_name"), ["name"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_scraper_hashtags_platform"), ["platform"], unique=False
        )
        batch_op.create_index(
            "ux_scraper_hashtags_name_platform",
            ["name", "platform"],
            unique=True,
        )

    bind = op.get_bind()
    # 有来源博主 id 的旧行按博主平台回填（博主表存在时）；限定 blogger 来源：
    # search 行的 source_id 是任务 id，不能拿去和 bloggers.id 对号入座。
    bind.execute(
        sa.text(
            "UPDATE scraper_hashtags SET platform = ("
            "SELECT b.platform FROM bloggers b WHERE b.id = scraper_hashtags.source_id"
            ") WHERE platform = 'other' AND source_kind = 'blogger' "
            "AND source_id IS NOT NULL AND EXISTS ("
            "SELECT 1 FROM bloggers b WHERE b.id = scraper_hashtags.source_id "
            "AND b.platform IN ('xiaohongshu', 'douyin'))"
        )
    )
    # 没有博主归属的搜索/历史行，按最近链接或来源明细里的链接推断
    for platform, pattern in (
        ("xiaohongshu", "%xiaohongshu.com%"),
        ("xiaohongshu", "%xhslink.com%"),
        ("douyin", "%douyin.com%"),
        ("douyin", "%iesdouyin.com%"),
    ):
        bind.execute(
            sa.text(
                "UPDATE scraper_hashtags SET platform = :platform "
                "WHERE platform = 'other' AND ("
                "note_url LIKE :pattern OR source_meta LIKE :pattern)"
            ),
            {"platform": platform, "pattern": pattern},
        )

    op.create_table(
        "f2_hashtag_works",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("work_key", sa.String(length=64), nullable=False),
        sa.Column("note_url", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("f2_hashtag_works", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_f2_hashtag_works_work_key"),
            ["work_key"],
            unique=True,
        )


def downgrade() -> None:
    """回滚：删除 f2 作品去重表并恢复话题名称全局唯一（平台列删除）。"""
    with op.batch_alter_table("f2_hashtag_works", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_f2_hashtag_works_work_key"))
    op.drop_table("f2_hashtag_works")

    bind = op.get_bind()
    # 平台隔离后同一 name 可能在多个 platform 各有一行；恢复全局唯一索引前先
    # 合并为一行（保留 seen_count 最大者、累加总计数），否则 downgrade 会撞唯一约束。
    duplicate_names = [
        row[0]
        for row in bind.execute(
            sa.text(
                "SELECT name FROM scraper_hashtags GROUP BY name HAVING COUNT(*) > 1"
            )
        ).fetchall()
    ]
    for name in duplicate_names:
        rows = bind.execute(
            sa.text(
                "SELECT id, seen_count FROM scraper_hashtags WHERE name = :name "
                "ORDER BY seen_count DESC, id ASC"
            ),
            {"name": name},
        ).fetchall()
        keep_id = rows[0][0]
        total_seen = sum(int(row[1] or 0) for row in rows)
        bind.execute(
            sa.text("UPDATE scraper_hashtags SET seen_count = :total WHERE id = :keep_id"),
            {"total": total_seen, "keep_id": keep_id},
        )
        bind.execute(
            sa.text("DELETE FROM scraper_hashtags WHERE name = :name AND id != :keep_id"),
            {"name": name, "keep_id": keep_id},
        )

    with op.batch_alter_table("scraper_hashtags", schema=None) as batch_op:
        batch_op.drop_index("ux_scraper_hashtags_name_platform")
        batch_op.drop_index(batch_op.f("ix_scraper_hashtags_platform"))
        batch_op.drop_index(batch_op.f("ix_scraper_hashtags_name"))
        batch_op.create_index(
            batch_op.f("ix_scraper_hashtags_name"), ["name"], unique=True
        )
        batch_op.drop_column("platform")
