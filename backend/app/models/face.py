"""人脸特征库模型：博主/模特注册特征 + 素材人脸检测结果。

- blogger_face_embeddings：一位博主一条平均池化后的 512 维特征（float32 BLOB）
- model_face_embeddings：一位模特一条平均池化后的 512 维特征（float32 BLOB，
  来源为模特写真照片组；与博主特征库对称）
- inspiration_face_detections：素材图内每张人脸一条记录（含特征与匹配结果，
  matched_blogger_id 为空表示未匹配到已知博主，即「疑似未知人脸」）

注：人物头像不再由人脸检测自动裁剪生成（改由用户手动设置，
见 :mod:`app.services.person.avatar`），因此检测记录里的 bbox 目前只作检测元数据保留。
"""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.inspiration import utcnow


class BloggerFaceEmbedding(Base):
    """博主人脸特征库：平均池化后的 512 维归一化特征（float32 BLOB，2048 字节）。"""

    __tablename__ = "blogger_face_embeddings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    blogger_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("bloggers.id", ondelete="CASCADE"), unique=True, index=True
    )
    embedding: Mapped[bytes] = mapped_column(LargeBinary)  # 512 维 float32
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow
    )

    # 关联关系
    blogger: Mapped["Blogger"] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "Blogger", back_populates="face_embedding"
    )

    def __repr__(self) -> str:
        return f"<BloggerFaceEmbedding(blogger_id={self.blogger_id})>"


class ModelFaceEmbedding(Base):
    """模特人脸特征库：平均池化后的 512 维归一化特征（float32 BLOB，2048 字节）。

    来源：模特写真照片组（model_photos）中按检测置信度挑选的 Top-K 张高质量
    人脸平均池化；与博主特征库对称。
    """

    __tablename__ = "model_face_embeddings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    model_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("models.id", ondelete="CASCADE"), unique=True, index=True
    )
    embedding: Mapped[bytes] = mapped_column(LargeBinary)  # 512 维 float32
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow
    )

    # 关联关系
    model: Mapped["Model"] = relationship("Model", back_populates="face_embedding")  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)

    def __repr__(self) -> str:
        return f"<ModelFaceEmbedding(model_id={self.model_id})>"


class InspirationFaceDetection(Base):
    """素材人脸检测：一张素材图内每张人脸一条记录。

    matched_blogger_id / matched_model_id 非空表示匹配到已知人物；两者互斥
    （一张人脸至多命中一种人物，全库匹配时取博主+模特合并库的最高分者）。
    均空表示未匹配（疑似未知人脸），可由用户手动选择或解除。

    match_status 状态语义：
    - NULL：单素材「检测并匹配」/手动指派结果（素材详情页直接展示，历史行为不变）
     - pending：批量扫描 AI 候选，未经人工审核（仅扫描审核页可见，
      素材详情页不展示，避免「没确认却显示已关联」）
     - confirmed：人工审核确认，已同步写入人物关联表（素材详情页展示）
     - manual：素材详情页人工指定人物（不经过扫描审核；重扫/全库匹配不得覆盖，
       但用户仍可在详情页再次修改/解除）
    """

    __tablename__ = "inspiration_face_detections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    inspiration_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("inspirations.id", ondelete="CASCADE")
    )
    face_index: Mapped[int] = mapped_column(Integer)  # 图内人脸序号（0 起）
    embedding: Mapped[bytes] = mapped_column(LargeBinary)  # 512 维 float32
    # 人脸检测框（原图坐标 [x1, y1, x2, y2] 的 JSON 字符串，可空）：
    # 检测子服务返回的元数据，入库保留；人物头像已改由用户手动设置，当前无消费方
    bbox: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 人脸检测置信度（insightface det_score，0~1）：低置信度人脸不自动匹配，
    # 避免模糊/侧脸/小脸特征的误判；face-service 已过滤 <0.5 的
    det_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    matched_blogger_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("bloggers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    matched_model_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("models.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)  # 匹配余弦相似度
    # 批量扫描候选状态：NULL 传统/手动结果；pending AI 候选；confirmed 已审核
    match_status: Mapped[str | None] = mapped_column(
        String(16), nullable=True, index=True
    )
    # 人工「不匹配」标记：用户在扫描审核页对该人脸点「驳回/不匹配」后置 True。
    # 该人脸不再参与后续全库匹配（match_all_faces 排除），也不再显示在
    # 候选/未匹配区域——避免每次扫描匹配后同一张被拒图反复出现。
    match_excluded: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    # 关联关系
    inspiration: Mapped["Inspiration"] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "Inspiration", back_populates="face_detections"
    )
    matched_blogger: Mapped["Blogger | None"] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "Blogger", back_populates="face_detections"
    )
    matched_model: Mapped["Model | None"] = relationship(  # noqa: F821  (关系目标按 SQLAlchemy 注册名解析，无需运行期导入)
        "Model", back_populates="face_detections"
    )

    __table_args__ = (
        Index("ix_face_detections_insp_face", "inspiration_id", "face_index"),
    )

    def __repr__(self) -> str:
        return (
            f"<InspirationFaceDetection(inspiration_id={self.inspiration_id}, "
            f"face_index={self.face_index}, matched_blogger_id={self.matched_blogger_id})>"
        )
