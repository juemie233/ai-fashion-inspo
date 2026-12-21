"""灵感素材模型：核心实体，代表一条保存的穿搭图片/视频。"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    ColumnElement,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    or_,
    select,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.utils.time import utcnow  # noqa: F401  # 供其他模型/服务统一导入，保持旧 import 路径可用


class Inspiration(Base):
    """穿搭灵感素材"""

    __tablename__ = "inspirations"

    __table_args__ = (
        # 部分唯一索引：仅在未删除素材（deleted_at IS NULL）之间保证平台 ID 唯一。
        # 垃圾桶素材释放该 ID，允许通过上传等非采集路径重新入库（采集路径由
        # URL 墓碑拦截，不参与重新采集）；同时充当查重查询的查找索引。
        Index(
            "ix_inspirations_source_platform_id",
            "source_platform_id",
            unique=True,
            sqlite_where=text("deleted_at IS NULL"),
        ),
        # 2026-11-06 数据库审查 P2：默认列表/筛选的复合索引。默认列表是
        # deleted_at IS NULL ORDER BY created_at DESC，单列 deleted_at 之后仍要
        # 临时 B-tree 排序；复合索引让「过滤 + 排序」一次走完。
        Index("ix_inspirations_active_created", "deleted_at", "created_at"),
        Index(
            "ix_inspirations_active_quality_created",
            "deleted_at",
            "quality_status",
            "created_at",
        ),
        Index(
            "ix_inspirations_active_source_created",
            "deleted_at",
            "source_type",
            "created_at",
        ),
        # 2026-11-12 评分功能：评分排序/筛选复合索引。评分排序以
        # (deleted_at, rating, created_at) 为主，降序扫描复用同一索引；
        # 末尾带 id 让 id DESC tie-breaker 也能走索引，避免同分翻页漂移。
        Index(
            "ix_inspirations_active_rating_created",
            "deleted_at",
            "rating",
            "created_at",
            "id",
        ),
        # 2026-11-12 收藏审查：仅收藏是高频筛选；部分索引只覆盖收藏行，
        # 查询 `deleted_at IS NULL AND is_favorite=1` 可直接命中。
        Index(
            "ix_inspirations_favorite_active",
            "is_favorite",
            "deleted_at",
            "created_at",
            sqlite_where=text("is_favorite = 1"),
        ),
        # 2026-11-19 收藏增强：收藏时间排序/收藏中心。部分索引只覆盖收藏行，
        # 查询 `is_favorite=1 AND deleted_at IS NULL ORDER BY favorited_at DESC` 直接命中。
        Index(
            "ix_inspirations_favorite_time",
            "is_favorite",
            "deleted_at",
            "favorited_at",
            "id",
            sqlite_where=text("is_favorite = 1"),
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    source_type: Mapped[str] = mapped_column(
        String(32), default="manual_upload", index=True
    )
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_author: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_platform_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True
    )  # 唯一性由 __table_args__ 中的部分唯一索引保证（垃圾桶素材不参与）
    scraper_task_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("scraper_tasks.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )  # 关联采集任务，用于追溯来源
    generation_run_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("generation_runs.id", ondelete="SET NULL"),
        nullable=True, index=True,
    )  # 关联出图批次（仅 source_type='generated' 有值）：溯源 + 同参再生成

    file_path: Mapped[str] = mapped_column(Text)
    # 文件字节数（入库时/回填脚本写入）：largest 排序不再全库 stat；
    # 历史行可能为 NULL，读取方按需 stat 兜底。
    file_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thumbnail_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )  # 文件内容 SHA-256（上传去重用，存量可回填）
    phash: Mapped[str | None] = mapped_column(
        String(192), nullable=True
    )  # 感知哈希缓存（768 位 RGB dHash 的 16 进制串，近似重复检测用；文件替换后置空懒重算）
    media_type: Mapped[str] = mapped_column(String(16), default="image")
    dominant_colors: Mapped[str | None] = mapped_column(
        String(128), nullable=True  # JSON 数组字符串
    )
    caption: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )  # 笔记正文描述（详情页采集；手动上传可为空）

    is_favorite: Mapped[bool] = mapped_column(Boolean, default=False)
    # 收藏时间（2026-11-19 收藏增强）：收藏时写入，取消收藏清空；历史收藏由迁移
    # 回填为 updated_at（近似值，注释见迁移文件），未收藏恒为 NULL。
    favorited_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rating: Mapped[int] = mapped_column(Integer, default=0)  # 用户评分：0~5（0 表示未评分，5 满分）

    quality_status: Mapped[str] = mapped_column(
        String(16), default="pending", index=True
    )  # 质量审核状态：pending/approved/rejected
    quality_reason: Mapped[str | None] = mapped_column(Text, nullable=True)  # 拒绝原因
    # 判定来源：ai=模型审核 / human=人工翻案或手动设置 / None=历史数据（未知）。
    # 用途：随机复审（force=True）不得覆盖人工判定，否则人工翻案会被下一次复审推翻。
    quality_reviewed_by: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # 拒绝原因的结构化编码（not_outfit/single_item/partial/low_quality/ad/other；
    # 初筛器拒绝记 prefilter_reject）；approved 时为 NULL。自由文本 reason 保留给人看。
    quality_reason_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    is_ai_generated: Mapped[bool] = mapped_column(
        Boolean, default=False, index=True
    )  # 疑似 AI 生成标记（只标记不拒绝，与 quality_status 正交）
    # 色情图片标记：与质量/AI 状态正交，仅用于素材库「模糊显示 + 明确提示」，
    # 不删除、不进垃圾桶，避免误删或污染负样本。
    is_pornographic: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, server_default=text("0")
    )

    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, index=True
    )  # 软删除时间戳（非空表示在垃圾桶中，可恢复）
    trash_reason: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )  # 删除原因：质量差/重复/不喜欢/隐私/其他；负样本口径见 quality_learner
    # （「隐私」与 AI 生成图不进负样本，不要写成「全部」）
    trash_source: Mapped[str | None] = mapped_column(
        String(16), nullable=True
    )  # 移入来源：manual（手动移入）/ auto（质量审核自动移动），用于垃圾桶区分展示

    @property
    def trash_state(self) -> str:
        """垃圾桶状态（软删除三字段的单一状态源）：active 正常 / trashed 垃圾桶中。

        所有 Python 侧的状态判断应使用本属性而非散落判断 deleted_at，
        保证「deleted_at / trash_reason / trash_source 三字段同真同假」的约定单点可查。
        """
        return "trashed" if self.deleted_at is not None else "active"

    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow
    )

    # 关联关系
    tags: Mapped[list["InspirationTag"]] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "InspirationTag",
        back_populates="inspiration",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
    )
    analysis_logs: Mapped[list["AIAnalysisLog"]] = relationship(
        "AIAnalysisLog",
        back_populates="inspiration",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
    )
    bloggers: Mapped[list["InspirationBlogger"]] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "InspirationBlogger",
        back_populates="inspiration",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
    )
    models: Mapped[list["InspirationModel"]] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "InspirationModel",
        back_populates="inspiration",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
    )
    face_detections: Mapped[list["InspirationFaceDetection"]] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "InspirationFaceDetection",
        back_populates="inspiration",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
    )

    def __repr__(self) -> str:
        return f"<Inspiration(id={self.id}, source={self.source_type})>"


# 未删除素材的统一过滤条件（软删除后所有正常查询都应排除垃圾桶素材）。
# 单一来源定义在此，服务/路由统一导入，避免各文件重复维护。
NOT_DELETED = Inspiration.deleted_at.is_(None)


class AIAnalysisLog(Base):
    """AI 分析日志：记录每次模型分析的过程和结果。"""

    __tablename__ = "ai_analysis_log"
    __table_args__ = (
        # 未分析计数/筛选按 log_type 等值 + inspiration_id 分组；id 是 rowid，
        # 该索引对 GROUP BY inspiration_id ... max(id) 可用。
        Index("ix_ai_log_type_insp", "log_type", "inspiration_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    inspiration_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("inspirations.id", ondelete="CASCADE"), index=True
    )
    # 产生该日志的队列任务 id（由分析执行器通过 contextvar 写入；直接调用分析函数
    # 或历史数据为 NULL）。multi_analyze 按任务聚合对比/推荐/批量应用依赖该列，
    # 旧任务日志 task_id=NULL 不支持按任务聚合。
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    model_name: Mapped[str] = mapped_column(String(64))
    log_type: Mapped[str] = mapped_column(
        String(16), default="analysis", server_default="analysis", nullable=False
    )  # analysis | quality_check
    # 大字段：列表/详情/轮询默认不加载，只有分析历史/日志详情显式 undefer
    raw_response: Mapped[str | None] = mapped_column(
        Text, nullable=True, deferred=True
    )
    # 视频帧级分析快照 JSON（仅视频多帧分析写入；图片/质量审核日志为 NULL）。
    # 结构：{version, duration_seconds, frames: [{frame_index, frame_path,
    # frame_name, timestamp_seconds, success, error, tags: [{name, category,
    # confidence}]}]}；详情页/分析详情与关键帧条带据此展示「哪一帧支撑哪个标签」。
    frame_details: Mapped[str | None] = mapped_column(
        Text, nullable=True, deferred=True
    )
    prompt_version: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )  # 分析所用 Prompt 的内容哈希（前 8 位），用于版本追溯
    # 分析所用提示词模板的稳定 id 与当时名称快照（提示词库为运行时 JSON，不建外键）。
    # 旧日志与直接传入临时 Prompt 的调用可能为 NULL；prompt_name 在模板改名/删除后
    # 仍保留当时的展示名称。
    prompt_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    prompt_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    model_version: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )  # 模型版本标识（当前为模型名，如 qwen3-vl:8b-instruct）
    processing_time_ms: Mapped[int | None] = mapped_column(nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 是否把本次分析结果合并到素材正式标签（inspiration_tags / 主色调）。
    # 组合分析（apply_tags=False）只记录日志与快照、不修改素材，这类日志不能
    # 算作「素材已分析」；旧数据由 server_default 回填为 True（视为已应用），
    # 读取侧同时兼容 NULL 与 True（见 ai_analysis_service / batch_analyze）。
    apply_tags: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=True, server_default=true()
    )
    # Python 侧显式给 utcnow()（微秒级），保证与任务 created_at 可直接比较；
    # 保留 server_default 兼容旧库结构与直接 SQL 写入。
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, server_default=func.now()
    )

    # 关联关系
    inspiration: Mapped["Inspiration"] = relationship(
        "Inspiration", back_populates="analysis_logs"
    )
    extracted_tags: Mapped[list["AIAnalysisTag"]] = relationship(
        "AIAnalysisTag",
        back_populates="log",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
    )
    quality_reviews: Mapped[list["AIQualityReview"]] = relationship(
        "AIQualityReview",
        back_populates="log",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
    )

    def __repr__(self) -> str:
        return f"<AIAnalysisLog(id={self.id}, model={self.model_name})>"


class AIAnalysisTag(Base):
    """AI 分析提取标签的结构化快照：每次分析「提取了什么」的版本记录。

    与 inspiration_tags（素材当前全量标签）不同，本表按日志记录单次分析的
    提取结果，支撑「不同模型/Prompt 版本的历史标签对比与追溯」。
    """

    __tablename__ = "ai_extracted_tags"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    log_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ai_analysis_log.id", ondelete="CASCADE"), index=True
    )
    tag_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tags.id", ondelete="CASCADE"), index=True
    )
    confidence: Mapped[float] = mapped_column(Float, default=0.8)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )

    __table_args__ = (
        # 2026-11-06 数据库审查 P2：当前 0 重复，但重复分析会继续写入重复标签；
        # 唯一索引把「重复写」变成显式约束。
        Index("uq_ai_extracted_tags_log_tag", "log_id", "tag_id", unique=True),
    )

    # 关联关系
    log: Mapped["AIAnalysisLog"] = relationship("AIAnalysisLog", back_populates="extracted_tags")
    tag: Mapped["Tag"] = relationship("Tag")  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)


class AIQualityReview(Base):
    """质量审核的结构化结果：单次审核的判定与原因。

    与 Inspiration.quality_status（素材当前状态）不同，本表按日志记录每次
    审核的判定，支撑「质量审核与标签提取互不干扰、可独立管理」的追溯需求。
    """

    __tablename__ = "ai_quality_review"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    log_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ai_analysis_log.id", ondelete="CASCADE"), index=True
    )
    result: Mapped[str] = mapped_column(String(16))  # approved | rejected | pending
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    # 以下三列用于「事后复盘」：模型原始输出（JSON 文本）、prompt 指纹、模型名。
    # 此前只存判定与原因，prompt 调优时无法回答「模型当时到底看到了什么、回了什么」。
    raw_output: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 初筛器给出的「垃圾概率」（0~1，仅当本次审核跑了初筛器时有值）。
    # 用于「灰区优先人工复审」：0.5 ~ 阈值之间的样本模型最没把握，人工看收益最大。
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)

    # 关联关系
    log: Mapped["AIAnalysisLog"] = relationship("AIAnalysisLog", back_populates="quality_reviews")


def analysis_log_filter() -> ColumnElement[bool]:
    """返回「标签分析日志」的过滤条件（排除 quality_check 质量审核日志）。

    判断「是否已做标签分析」时应使用本条件：quality_check 只做二分类审核，
    不产出标签，不能算作「已分析」。历史 NULL 已由迁移回填为 analysis，
    log_type 已改为 NOT NULL，因此这里用可命中索引的等值条件。
    """
    return AIAnalysisLog.log_type == "analysis"


def applied_analysis_log_filter() -> ColumnElement[bool]:
    """只统计「真正会把结果应用到素材」的标签分析日志。

    ``apply_tags=False`` 的组合分析只写日志/快照、不改素材标签与主色，不能
    充当素材「已分析」或「分析失败」的依据；旧数据 NULL 按已应用兼容。
    """
    return or_(
        AIAnalysisLog.apply_tags.is_(None),
        AIAnalysisLog.apply_tags.is_(True),
    )


def latest_analysis_log_subquery(*, applied_only: bool = False) -> Any:
    """返回「每个素材最新一条标签分析日志」的子查询（inspiration_id, max_id）。

    分析状态的判定（done/error）应基于**最新一条**日志，而非「任意一条」：
    旧失败日志不应覆盖后续成功（反之亦然）。调用方 join 本子查询并按
    ``AIAnalysisLog.id == max_id`` 取最新记录后判断 error。

    Args:
        applied_only: 为 True 时排除 ``apply_tags=False`` 的组合分析日志，
            用于素材分析状态/失败计数；统计分析尝试量时仍可保留全部日志。
    """
    conditions = [analysis_log_filter()]
    if applied_only:
        conditions.append(applied_analysis_log_filter())
    return (
        select(
            AIAnalysisLog.inspiration_id,
            func.max(AIAnalysisLog.id).label("max_id"),
        )
        .where(*conditions)
        .group_by(AIAnalysisLog.inspiration_id)
        .subquery()
    )


class QualityCorrection(Base):
    """质量审核的「误判反馈」记录（审查 P0：误判反馈闭环）。

    与 `quality_reviewed_by='human'` 的区别：那只是「人工改过状态」，本表记录**为什么改**——
    原判定是什么、应该是什么、错在哪一类（复用 `quality_reason_code` 枚举）、补充说明。
    有了它，prompt 调优与初筛器重训才有「已知误判集」可用。
    """

    __tablename__ = "quality_corrections"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    inspiration_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("inspirations.id", ondelete="CASCADE"), index=True
    )
    original_status: Mapped[str] = mapped_column(String(16))  # AI 原判定 approved/rejected
    corrected_status: Mapped[str] = mapped_column(String(16))  # 人工纠正为 approved/rejected
    reason_code: Mapped[str | None] = mapped_column(String(32), nullable=True)  # 错在哪类（复用原因码）
    note: Mapped[str | None] = mapped_column(Text, nullable=True)  # 自由备注
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class FavoriteEvent(Base):
    """收藏 / 取消收藏事件流水（2026-11-19 收藏增强）。

    只记录**真实状态变化**：重复收藏已收藏素材、重复取消未收藏素材都不写事件
    （接口层幂等）；素材软删除（垃圾桶）时事件保留但查询接口按未删除过滤，
    物理删除时随外键级联删除。

    用途：
    - 单条素材的收藏历史（``GET /api/inspirations/{id}/favorite-history``）；
    - 收藏中心的最近动态（``GET /api/favorites/history``）；
    - 迁移回填时把「当前已收藏」补成一条 ``source='legacy'`` 的 favorite 事件，
      保证上线前的老收藏也有历史可追溯（时间取 updated_at，为近似值）。
    """

    __tablename__ = "favorite_events"
    __table_args__ = (
        Index("ix_favorite_events_inspiration_time", "inspiration_id", "created_at"),
        # 收藏中心「最近动态」按全局 created_at 倒序，单素材历史索引帮不上忙
        Index("ix_favorite_events_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    inspiration_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("inspirations.id", ondelete="CASCADE"),
    )
    action: Mapped[str] = mapped_column(String(10))  # favorite / unfavorite
    # 事件来源：web（单条接口）/ batch（批量接口）/ api（其它程序入口）/ legacy（迁移回填）
    source: Mapped[str] = mapped_column(String(10), default="web")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AnalysisApplyBatch(Base):
    """组合分析结果「批量应用」批次：记录一次应用的范围、计数与回滚快照。

    生命周期：
    - 应用（mode=apply）：``pending`` → ``running`` → ``success`` / ``failed`` / ``cancelled``；
    - 回滚（mode=rollback）：成功时写 ``rolled_back_at`` 并把 ``status`` 置为
      ``rolled_back``；失败/取消不改 ``status`` 与 ``rolled_back_at``（允许重试）。

    ``snapshot`` 为 JSON 文本，条目结构：
    ``[{inspiration_id, log_id, tags: [{tag_id, confidence}], dominant_colors}]``。
    快照在调用 ``apply_analysis_to_material`` **之前**落库，保证取消/崩溃后已应用项
    仍可回滚；回滚只依据快照恢复 AI 标签关联与 ``dominant_colors``，手动标签保留。
    """

    __tablename__ = "analysis_apply_batches"
    __table_args__ = (
        # 「某源任务最近的批次」查询：source_task_id 等值 + id 倒序取最新一条。
        # 复合索引已覆盖 source_task_id 前缀；列上仍保留单列索引以对齐规格。
        Index("ix_analysis_apply_batches_source_id", "source_task_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # 源 multi_analyze 任务 id（不做外键：任务可被用户删除，批次记录不应被级联清掉）
    source_task_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    apply_task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rollback_task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # "{model_name}|{prompt_version}"
    combo_key: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    model_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    prompt_label: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    # pending / running / success / failed / cancelled / rolled_back
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    applied_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rolled_back_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
