"""采集任务模型：管理自动化内容采集作业。"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ScraperTask(Base):
    """采集任务：记录每次采集作业的参数和进度。"""

    __tablename__ = "scraper_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(
        String(16), default="pending", index=True
    )
    config: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 字符串
    items_found: Mapped[int] = mapped_column(Integer, default=0)
    items_added: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    diagnostics: Mapped[str | None] = mapped_column(Text, nullable=True)  # 漏斗日志 JSON
    resume_token: Mapped[str | None] = mapped_column(Text, nullable=True)  # 断点续采进度 JSON
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


class ScraperSeenURL(Base):
    """采集 URL 墓碑表：记录所有已下载过的图片 URL。

    素材被物理删除后，该 URL 仍保留在此表中，
    确保下次采集不会重复下载相同的图片。
    """

    __tablename__ = "scraper_seen_urls"

    source_url: Mapped[str] = mapped_column(
        Text, primary_key=True
    )  # 图片 URL 作为主键，天然去重
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


class ScraperSchedule(Base):
    """定时采集计划：按固定间隔自动创建采集任务。"""

    __tablename__ = "scraper_schedules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(32), index=True)
    keywords: Mapped[str] = mapped_column(Text)  # JSON 数组字符串
    max_count: Mapped[int] = mapped_column(Integer, default=20)
    sort_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)  # 仅小红书生效
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=1440)  # 执行间隔（分钟）
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    run_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class F2AuthorSchedule(Base):
    """f2 按博主独立排期：覆盖全局 f2 自动获取的博主级频率与开关。

    与 ``ScraperSchedule`` 分离：关键词计划和小红书/抖音 CDP 采集绑定，f2 博主排期
    只用于 ``f2_import`` 的 post 模式增量下载；用自己的表避免把两套完全不同的
    字段硬塞进同一张表。

    - ``author_sec_user_id`` 是稳定身份键；昵称只做展示快照
    - ``since_days`` 为空表示继承全局 ``F2_FETCH_SINCE_DAYS``，0 表示全历史
    - 是否到期由该博主最近一次 f2_import 任务时间 + ``interval_minutes`` 计算，
      因此手动或专属任务都能顺延下一次到期，不单独存 next_run_at
    """

    __tablename__ = "f2_author_schedules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    author_sec_user_id: Mapped[str] = mapped_column(
        String(128), nullable=False, unique=True, index=True
    )
    author_name: Mapped[str] = mapped_column(String(128), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=1440)
    since_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    run_count: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class XhsAuthorSchedule(Base):
    """小红书已登记博主的自动采集排期。

    与关键词定时计划（``ScraperSchedule``）和抖音 f2 排期（``F2AuthorSchedule``）
    分离：小红书按博主采集依赖已登记博主的 profile_url / platform_user_id，
    任务执行走 ``run_scraper.py`` 的按博主模式；同一时间只允许一条小红书活动采集
    任务，因此调度器每次只认领一条到期排期。
    """

    __tablename__ = "xhs_author_schedules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    blogger_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("bloggers.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=1440)
    max_notes: Mapped[int] = mapped_column(Integer, default=30)
    next_run_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, index=True
    )
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    run_count: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class ScraperHashtag(Base):
    """采集话题标签存档：详情页正文提取的 #话题 全局去重存档。

    供「话题 → 定时采集关键词」闭环：发现博主常发话题 → 作为搜索关键词
    建定时采集任务。仅存档采集上下文（不进入素材标签体系）。

    - 同一平台下 name 唯一（去 #、strip 后），重复出现累加 seen_count；不同平台各自计数
    - platform：xiaohongshu / douyin / other（严格按平台隔离话题榜）
    - source_kind：blogger / search / f2
    - source_meta：JSON，最近若干条来源明细（保留 10 条，防膨胀）
    """

    __tablename__ = "scraper_hashtags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), index=True)  # 话题词（去 #）
    platform: Mapped[str] = mapped_column(
        String(32), default="other", server_default="other", index=True
    )  # xiaohongshu | douyin | other
    seen_count: Mapped[int] = mapped_column(Integer, default=1)  # 累计出现次数
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime, default=func.now(), server_default=func.now()
    )
    source_kind: Mapped[str] = mapped_column(
        String(16), default="blogger", index=True
    )  # blogger | search（预留）
    source_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 博主 id 或任务 id
    note_url: Mapped[str | None] = mapped_column(Text, nullable=True)  # 最近来源笔记链接
    source_meta: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON 来源明细

    __table_args__ = (
        Index(
            "ux_scraper_hashtags_name_platform",
            "name",
            "platform",
            unique=True,
        ),
    )


class F2HashtagWork(Base):
    """f2 话题写入的作品级幂等记录。

    一个 f2 作品（图集/视频）可能有多个文件；同一作品的 #话题 只能累计一次。
    ``work_key`` 优先取真实 aweme_id，历史无作品 ID 时取文件名 work_hash；
    与 ``inspirations.source_platform_id`` 中 ``f2:<key>#...`` 的 key 一致。
    回滚素材不删除本表，历史话题计数保留，重复导入不会再次累计。
    """

    __tablename__ = "f2_hashtag_works"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_key: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )
    note_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
