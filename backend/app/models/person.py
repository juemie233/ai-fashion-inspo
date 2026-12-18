"""人物模型：穿搭博主（Blogger）与职业模特（Model）两张独立表。

原 ``persons`` 单表以 ``person_type`` 区分博主/模特，因两者后续业务逻辑
分叉（博主：平台主页/小红书号/按博主采集；模特：写真照片组），现拆为
``bloggers`` 与 ``models`` 两张独立表，素材关联同样拆为
``inspiration_bloggers`` / ``inspiration_models`` 两张关联表；
模特写真组独立为 ``model_photo_sets`` / ``model_photos``。
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.inspiration import utcnow


class _PersonBaseFields:
    """博主/模特共用的字段定义（mixin 仅提供字段，不参与建表）。"""

    name: Mapped[str] = mapped_column(String(128), index=True)  # 人物名 / 博主昵称
    platform: Mapped[str] = mapped_column(
        String(32), default="other", index=True
    )  # 平台标识：xiaohongshu | douyin | other
    platform_user_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, index=True
    )  # 平台用户 ID（支撑"按博主采集"；手动录入的人物可为空）
    xhs_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, unique=True, index=True
    )  # 小红书号（唯一索引，CSV 导入按此 upsert 防重复）
    ip_location: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )  # IP 属地（如「浙江」「江苏」）
    profile_url: Mapped[str | None] = mapped_column(Text, nullable=True)  # 主页链接
    avatar_path: Mapped[str | None] = mapped_column(Text, nullable=True)  # 头像文件路径
    bio: Mapped[str | None] = mapped_column(Text, nullable=True)  # 简介
    # 按人自适应的余弦相似度匹配阈值：为空表示回退全局
    # ``settings.face_match_threshold``（默认 0.5）。对同一人不同角度/妆造
    # 导致特征波动大的人物可单独调（调低减少漏匹配），互不影响他人。
    face_match_threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(
        String(16), default="manual", index=True
    )  # manual 手动 | ai_generated AI 创建 | auto_collect 采集自动登记（如「我的喜欢」
    # 入库时补建的来源作者：算博主但**不算已登记**，不进「一键获取素材」下载白名单）
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow
    )


class Blogger(_PersonBaseFields, Base):
    """穿搭博主：穿搭图片中的主体人物，拥有平台主页/小红书号等元数据。

    与标签不同，博主是一级实体——支撑「按博主采集」「博主风格画像」
    「AI 识别人物」等增值能力。
    """

    __tablename__ = "bloggers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # ── 平台统计快照（来自 f2 用户库，离线可读）──
    # 为什么是「快照」而不是实时：抖音侧没有稳定的免登录接口可查粉丝数，f2 只在
    # 采过 TA 主页时把 user_info_web 写进自己的库；因此这组值必须配合
    # ``stats_synced_at`` 一起展示（前端写「同步于 X 天前」），不能暗示实时。
    follower_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    following_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    aweme_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_favorited: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 上面统计字段的采集时间（None = 从未同步过）
    stats_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # 我的抖音账号是否关注了该博主：None = 未同步/无法判断（如缺少 sec_user_id），
    # True/False = 最近一次同步「我的关注」列表的结果。
    douyin_followed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    douyin_follow_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    # 我的小红书账号是否关注了该博主：None = 未同步/无法判断，
    # True/False = 最近一次同步「我的关注」列表的结果。
    xhs_followed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    xhs_follow_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )

    # 人物组（方案 B）：同一现实人物在多个平台的账号集合。
    # person_group_id 为空 = 独立账号；非空 = 与组内其它账号声明为同一人。
    # 组被删除时（ondelete=SET NULL）账号回退为独立，不级联删账号。
    person_group_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("person_groups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # 关联关系
    inspirations: Mapped[list["InspirationBlogger"]] = relationship(
        "InspirationBlogger",
        back_populates="blogger",
        cascade="all, delete-orphan",
    )
    face_embedding: Mapped["BloggerFaceEmbedding | None"] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "BloggerFaceEmbedding",
        back_populates="blogger",
        uselist=False,
        cascade="all, delete-orphan",
    )
    face_detections: Mapped[list["InspirationFaceDetection"]] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "InspirationFaceDetection",
        back_populates="matched_blogger",
    )
    person_group: Mapped["PersonGroup | None"] = relationship(
        "PersonGroup",
        back_populates="bloggers",
        # person_groups 与 bloggers 间有多条外键（primary_blogger_id 等），
        # 必须显式声明本关系走 person_group_id，否则 mapper 配置报歧义
        foreign_keys="Blogger.person_group_id",
    )

    def __repr__(self) -> str:
        return f"<Blogger(name={self.name}, platform={self.platform})>"


class Model(_PersonBaseFields, Base):
    """职业模特：写真主体人物，拥有独立的写真照片组（与穿搭素材分离）。"""

    __tablename__ = "models"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # 关联关系
    inspirations: Mapped[list["InspirationModel"]] = relationship(
        "InspirationModel",
        back_populates="model",
        cascade="all, delete-orphan",
    )
    photo_sets: Mapped[list["ModelPhotoSet"]] = relationship(
        "ModelPhotoSet",
        back_populates="model",
        cascade="all, delete-orphan",
    )
    face_embedding: Mapped["ModelFaceEmbedding | None"] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "ModelFaceEmbedding",
        back_populates="model",
        uselist=False,
        cascade="all, delete-orphan",
    )
    face_detections: Mapped[list["InspirationFaceDetection"]] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "InspirationFaceDetection",
        back_populates="matched_model",
    )

    def __repr__(self) -> str:
        return f"<Model(name={self.name}, platform={self.platform})>"


class InspirationBlogger(Base):
    """素材-博主多对多关联表：带 AI 置信度分数。

    对标 inspiration_tags：一条素材可关联多位博主（转发/撞图场景），
    confidence 记录 AI 识别出「图里是谁」时的置信度。
    """

    __tablename__ = "inspiration_bloggers"

    inspiration_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("inspirations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    blogger_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("bloggers.id", ondelete="CASCADE"),
        primary_key=True,
    )
    confidence: Mapped[float] = mapped_column(Float, default=1.0)

    # 关联关系
    inspiration: Mapped["Inspiration"] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "Inspiration", back_populates="bloggers"
    )
    # raise_on_sql：必须链式预加载（见 inspiration_query.inspiration_load_options），
    # 否则异步序列化时抛 MissingGreenlet（表现为接口 500）；raise_on_sql 让漏预加载
    # 当场点名属性。2026-09-27 的候选序列化 500 事故就出在这条关系上。
    blogger: Mapped["Blogger"] = relationship(
        "Blogger", back_populates="inspirations", lazy="raise_on_sql"
    )

    __table_args__ = (
        UniqueConstraint("inspiration_id", "blogger_id", name="uq_inspiration_blogger"),
        # 按博主筛选（WHERE blogger_id = X）需要单列索引；
        # 复合主键索引 (inspiration_id, blogger_id) 无法高效服务此类查询
        Index("ix_inspiration_bloggers_blogger_id", "blogger_id"),
    )

    def __repr__(self) -> str:
        return (
            f"<InspirationBlogger(inspiration_id={self.inspiration_id}, "
            f"blogger_id={self.blogger_id})>"
        )


class InspirationModel(Base):
    """素材-模特多对多关联表：带 AI 置信度分数。"""

    __tablename__ = "inspiration_models"

    inspiration_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("inspirations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    model_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("models.id", ondelete="CASCADE"),
        primary_key=True,
    )
    confidence: Mapped[float] = mapped_column(Float, default=1.0)

    # 关联关系
    inspiration: Mapped["Inspiration"] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "Inspiration", back_populates="models"
    )
    # 同 InspirationBlogger.blogger：内层实体必须链式预加载，漏了当场报错
    model: Mapped["Model"] = relationship(
        "Model", back_populates="inspirations", lazy="raise_on_sql"
    )

    __table_args__ = (
        UniqueConstraint("inspiration_id", "model_id", name="uq_inspiration_model"),
        Index("ix_inspiration_models_model_id", "model_id"),
    )

    def __repr__(self) -> str:
        return (
            f"<InspirationModel(inspiration_id={self.inspiration_id}, "
            f"model_id={self.model_id})>"
        )


class ModelPhotoSet(Base):
    """模特照片组：一组属于某位模特的写真照片（对应一次导入的文件夹）。

    与穿搭素材（Inspiration）分离：模特写真不进入素材库、不参与 AI 打标与
    检索，仅按「模特 → 照片组 → 照片」浏览。
    """

    __tablename__ = "model_photo_sets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    model_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("models.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(128))  # 组名（默认取文件夹名）
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow
    )

    # 关联关系
    model: Mapped["Model"] = relationship("Model", back_populates="photo_sets")
    photos: Mapped[list["ModelPhoto"]] = relationship(
        "ModelPhoto",
        back_populates="photo_set",
        cascade="all, delete-orphan",
        order_by="ModelPhoto.sort_order",
    )

    def __repr__(self) -> str:
        return f"<ModelPhotoSet(id={self.id}, name={self.name})>"


class ModelPhoto(Base):
    """模特照片：照片组内的一张写真照片。"""

    __tablename__ = "model_photos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    set_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("model_photo_sets.id", ondelete="CASCADE"), index=True
    )
    file_path: Mapped[str] = mapped_column(Text)
    thumbnail_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )  # 文件内容 SHA-256（组内去重用）
    sort_order: Mapped[int] = mapped_column(Integer, default=0)  # 组内排序（按文件名）
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    # 关联关系
    photo_set: Mapped["ModelPhotoSet"] = relationship(
        "ModelPhotoSet", back_populates="photos"
    )

    def __repr__(self) -> str:
        return f"<ModelPhoto(id={self.id}, set_id={self.set_id})>"


class PersonGroup(Base):
    """人物组：同一现实人物在多个平台（抖音/小红书）的账号集合。

    方案 B（账号关联，保留双账号）：同一人两个平台的博主记录各自保留，
    通过 ``person_group_id`` 声明为同一人；组内账号信息无损，按平台
    采集/浏览能力不受影响。组名初始取组内主账号名，可手动改。

    仅穿搭博主（bloggers）参与分组；职业模特（models）暂不分组。
    """

    __tablename__ = "person_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128))  # 组名（默认取主账号名）
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # 手动指定的主账号（可选）：为空时主账号自动取「素材数最多者」；
    # 设置后列表折叠以该账号为主，不受素材数变化影响
    primary_blogger_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("bloggers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # 关联关系：组内博主（按 person_group_id 关联；组删除时账号回退独立）
    bloggers: Mapped[list["Blogger"]] = relationship(
        "Blogger",
        back_populates="person_group",
        foreign_keys="Blogger.person_group_id",
    )
    primary_blogger: Mapped["Blogger | None"] = relationship(
        "Blogger",
        foreign_keys=[primary_blogger_id],
    )

    def __repr__(self) -> str:
        return f"<PersonGroup(id={self.id}, name={self.name})>"


class BloggerEnrichmentSkip(Base):
    """博主主页信息补全「跳过」记录：确定性无法补全的博主（缺小红书号/搜索无结果等）。

    跳过后不再出现在缺失列表（避免每次补全重复失败）；可解除跳过重新纳入。
    临时性问题（Cookie 缺失/登录墙/网络异常）不写本表——保留在缺失列表供重试。
    """

    __tablename__ = "blogger_enrichment_skips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    blogger_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("bloggers.id", ondelete="CASCADE"), unique=True, index=True
    )
    reason: Mapped[str] = mapped_column(Text)  # 跳过原因（确定性失败原因）
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    def __repr__(self) -> str:
        return f"<BloggerEnrichmentSkip(blogger_id={self.blogger_id})>"
