"""服饰鞋履单品素材模型（2026-12-18）。

背景：从博主全身穿搭图把衣物「扒下来」生成独立的白色背景单品图，形成与
``inspirations`` 分开的独立素材库，后续围绕单品做打标、搜索与出图引用。
路线取舍见 ``docs/features/服饰鞋履单品提取实验-2026-12-17.md``（选本地
ComfyUI Qwen-Image 2.1 i2i 重绘 + 候选人工确认入库）。

两张表：
- ``garment_extraction_jobs``：一次提取的候选容器（类似出图批次）。
  参数快照 ``params_json`` 记录每个目标单品与 seed/workflow 指纹；候选图片
  与元数据落在 ``storage/garment_jobs/<job_id>/``（``candidates.json``）。
- ``garment_items``：用户确认入库后的正式单品素材，记录成品图/缩略图路径
  与来源素材、来源博主，可直接删除（物理删除，无软删除）。
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.time import utcnow

"""单品类目枚举（前后端共用中文标签映射见 web/src/constants/garment.ts）。"""
GARMENT_CATEGORIES = (
    "upper",
    "dress",
    "skirt",
    "pants",
    "outerwear",
    "shoes",
    "bag",
    "accessory",
    "other",
)

"""提取任务状态（pending → running → done/failed/cancelled）。"""
GARMENT_JOB_STATUSES = ("pending", "running", "done", "failed", "cancelled")


class GarmentExtractionJob(Base):
    """一次服饰单品提取任务（候选容器）。"""

    __tablename__ = "garment_extraction_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # 来源素材 / 来源博主：素材或博主删除后置空，任务历史保留但不可再入库溯源
    inspiration_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("inspirations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    blogger_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("bloggers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # 关联的 task_queue 任务 id（取消/状态对账用）
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # 提取路线：当前固定 redraw（本地 Qwen-Image 2.1 i2i 重绘）
    method: Mapped[str] = mapped_column(String(16), default="redraw")
    model_key: Mapped[str] = mapped_column(String(32), default="qwen_2_1_i2i")
    workflow_hash: Mapped[str] = mapped_column(String(16), default="")
    # JSON 字符串：{"items": [...], "seed_base": 12345, "negative": "..."}
    params_json: Mapped[str] = mapped_column(Text, default="{}")
    total_items: Mapped[int] = mapped_column(Integer, default=0)
    done_items: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (Index("ix_garment_extraction_jobs_status_created", "status", "created_at"),)

    def __repr__(self) -> str:
        return (
            f"<GarmentExtractionJob(id={self.id}, inspiration_id={self.inspiration_id!r}, "
            f"status={self.status!r})>"
        )


class GarmentItem(Base):
    """正式入库的服饰鞋履单品素材。"""

    __tablename__ = "garment_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128))
    category: Mapped[str] = mapped_column(String(16), default="other", index=True)
    color: Mapped[str] = mapped_column(String(32), default="")
    # 相对 storage_root 的路径：garments/<id>.png（透明/白底成品图）与 garments/thumbs/<id>.jpg
    image_path: Mapped[str] = mapped_column(String(255), default="")
    thumb_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_inspiration_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("inspirations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    source_blogger_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("bloggers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    extraction_job_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("garment_extraction_jobs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    extraction_method: Mapped[str] = mapped_column(String(16), default="redraw")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (Index("ix_garment_items_category_created", "category", "created_at"),)

    def __repr__(self) -> str:
        return f"<GarmentItem(id={self.id}, name={self.name!r}, category={self.category!r})>"
