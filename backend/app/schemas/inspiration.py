"""灵感素材的 Pydantic 请求/响应模型。"""

from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal, get_args
from pydantic import BaseModel, Field, field_serializer, model_validator

from app.schemas.person import BloggerBriefOut, ModelBriefOut
from app.utils.time import format_utc

if TYPE_CHECKING:
    from app.models.inspiration import Inspiration

# 垃圾桶删除原因枚举（「AI生成」用于疑似 AI 素材自动移入；负样本排除「隐私」与 AI 生成图，
# 口径见 services/quality_learner.py 的 NEGATIVE_EXCLUDED_TRASH_REASONS）
TrashReason = Literal["质量差", "重复", "不喜欢", "隐私", "其他", "AI生成"]

# 垃圾桶删除原因的运行时全部取值（由 TrashReason 派生，单一来源，勿再手工维护副本）
TRASH_REASONS: tuple[str, ...] = get_args(TrashReason)
# 素材列表/搜索的枚举参数：FastAPI 直接校验，拼错返回 422 而不是静默回退。
AnalysisStatus = Literal["done", "pending", "error"]
TagStatus = Literal["tagged", "untagged"]
QualityStatus = Literal["pending", "approved", "rejected"]
MediaType = Literal["image", "video"]
# 来源类型（与前端 sourceLabel 的 SOURCE_TYPE_LABELS 保持一致）
SourceType = Literal[
    "manual_upload",
    "scraper",
    "xiaohongshu",
    "douyin",
    "browser_extension",
    "generated",
    "batch_import",
    "url_import",
]
SOURCE_TYPES: tuple[str, ...] = get_args(SourceType)

# 列表排序（/api/inspirations）
InspirationListSort = Literal[
    "newest",
    "oldest",
    "tag_count",
    "favorite_time",
    "rating",
    "rating_asc",
    "unrated_first",
    "largest",
    "random",
]
# 搜索排序（/api/search）：多 match_score，不支持 largest/favorite_time
SearchSort = Literal[
    "newest",
    "oldest",
    "tag_count",
    "match_score",
    "rating",
    "rating_asc",
    "unrated_first",
]
TagCombine = Literal["AND", "OR"]


class TagOut(BaseModel):
    """标签输出"""
    id: int
    name: str
    category: str
    is_legacy: bool = False
    created_at: datetime | None = None

    model_config = {"from_attributes": True}

    @field_serializer('created_at')
    def serialize_created_at(self, dt: datetime | None) -> str | None:
        return format_utc(dt)


class InspirationTagOut(BaseModel):
    """灵感-标签关联输出（含置信度与来源）。

    source 供前端区分 AI 打标与手动标签（如仅对 AI 标签显示「标错了」入口）。
    """
    tag: TagOut
    confidence: float
    source: str = "ai_generated"

    model_config = {"from_attributes": True}


class InspirationCreate(BaseModel):
    """创建灵感的请求体"""
    source_type: str = "manual_upload"
    source_url: str | None = None
    source_author: str | None = None
    source_platform_id: str | None = None
    media_type: str = "image"


class InspirationUpdate(BaseModel):
    """更新灵感的请求体（部分更新）"""
    is_favorite: bool | None = None
    rating: int | None = Field(None, ge=0, le=5, description="用户评分 0~5（0 表示未评分）")
    source_author: str | None = None
    quality_status: Literal["pending", "approved", "rejected"] | None = None  # 人工复核翻案
    quality_reason: str | None = None  # 翻案为 rejected 时的自定义原因
    is_ai_generated: bool | None = None  # 人工复核翻案：标记/取消「疑似 AI」
    # 色情图片标记：素材库缩略图/详情只显示模糊占位与明确提示，不删除素材。
    is_pornographic: bool | None = None


class BatchAddTagsRequest(BaseModel):
    """批量给多个素材关联标签的请求体"""

    inspiration_ids: list[str] = Field(min_length=1, max_length=200)
    names: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        min_length=1, max_length=50
    )
    category: str = "free"
    source: str = "manual"


class TagCorrectionRequest(BaseModel):
    """AI 打标纠错反馈请求体（素材详情页「标错了」）。

    reason 语义：
    - multi：AI 多标（反馈同时删除该素材上该标签关联）
    - missing：AI 漏标（反馈同时补建该标签关联）
    - wrong_category：类别错（仅记录）
    - bad_name：名称不规范（仅记录）
    """

    tag_name: Annotated[str, Field(min_length=1, max_length=64)]
    reason: Literal["multi", "missing", "wrong_category", "bad_name"]
    note: Annotated[str | None, Field(max_length=500)] = None
    category: str = "free"  # 漏标补建标签时的类别（已存在标签沿用原类别）


class TagCorrectionOut(BaseModel):
    """纠错反馈写入结果。"""

    recorded: int
    reason: str
    action: str  # removed / added / noted
    applied: bool  # 是否真的变更了素材-标签关联
    tag_id: int | None = None
    tag_name: str
    category: str


class CropRequest(BaseModel):
    """手动裁剪图片素材的请求体：保留区域的上下边界（相对图片高度的比例）。

    比例基准为「EXIF 方向校正后」的图片显示高度，与前端 Cropper.js
    （checkOrientation 按 EXIF 校正）及后端 ImageOps.exif_transpose 保持一致。
    """

    y1_ratio: float = Field(..., ge=0, lt=1, description="保留区域上边界比例（0~1）")
    y2_ratio: float = Field(..., gt=0, le=1, description="保留区域下边界比例（0~1）")

    @model_validator(mode="after")
    def _validate_region_order(self) -> "CropRequest":
        """上边界必须严格小于下边界（保留区域非空）。"""
        if self.y1_ratio >= self.y2_ratio:
            raise ValueError(f"y1_ratio 必须小于 y2_ratio（当前 y1={self.y1_ratio}, y2={self.y2_ratio}）")
        return self


class MoveToTrashRequest(BaseModel):
    """移入垃圾桶的请求体（reason 为空时按素材状态自动推断）。"""

    reason: TrashReason | None = None
    source: Literal["manual", "auto"] | None = None  # 移入来源：手动 / 质量审核自动移动


class BatchFavoriteRequest(BaseModel):
    """批量收藏/取消收藏的请求体。"""

    ids: list[str] = Field(min_length=1, max_length=500)
    is_favorite: bool


class BatchTrashRequest(BaseModel):
    """批量移入垃圾桶的请求体（reason 为空时按各素材状态自动推断）。"""

    ids: list[str] = Field(min_length=1, max_length=500)
    reason: TrashReason | None = None
    source: Literal["manual", "auto"] | None = None  # 移入来源：手动 / 质量审核自动移动


class BatchUpdateRequest(BaseModel):
    """批量编辑素材元数据的请求体（仅更新显式提供的字段）。"""

    ids: list[str] = Field(min_length=1, max_length=500)
    source_type: SourceType | None = None
    is_favorite: bool | None = None
    rating: int | None = Field(None, ge=0, le=5, description="用户评分 0~5")
    quality_status: Literal["pending", "approved", "rejected"] | None = None
    is_ai_generated: bool | None = None
    is_pornographic: bool | None = None


class InspirationOut(BaseModel):
    """灵感列表项输出"""
    id: str
    source_type: str
    source_url: str | None = None
    source_author: str | None = None
    source_platform_id: str | None = None
    file_path: str
    thumbnail_path: str | None = None
    media_type: str
    dominant_colors: str | None = None
    is_favorite: bool = False
    rating: int = 0  # 用户评分 0~5（0 表示未评分，5 满分）
    quality_status: str | None = "pending"
    quality_reason: str | None = None
    is_ai_generated: bool = False
    is_pornographic: bool = False
    deleted_at: datetime | None = None
    trash_reason: TrashReason | None = None
    trash_source: str | None = None  # 移入来源：manual（手动）/ auto（质量审核自动移动）
    created_at: datetime
    updated_at: datetime | None = None
    # 收藏时间（2026-11-19 收藏增强）：最近一次「收藏」的时刻；未收藏为 null
    favorited_at: datetime | None = None
    tags: list[InspirationTagOut] = []
    bloggers: list[BloggerBriefOut] = []  # 关联穿搭博主
    models: list[ModelBriefOut] = []  # 关联职业模特
    analysis_status: str | None = "none"

    model_config = {"from_attributes": True}

    @field_serializer('created_at', 'updated_at', 'deleted_at', 'favorited_at')
    def serialize_datetime(self, dt: datetime | None, _info: Any) -> str | None:
        return format_utc(dt)


class InspirationListOut(BaseModel):
    """灵感分页列表"""

    items: list[InspirationOut]
    total: int
    page: int
    size: int
    # 垃圾桶保留天数（仅垃圾桶列表返回，前端据此展示剩余天数，避免硬编码 30 天）
    trash_retention_days: int | None = None


class InspirationDetailOut(InspirationOut):
    """灵感详情（含 AI 分析日志）"""
    analysis_logs: list["AnalysisLogOut"] = []

    model_config = {"from_attributes": True}


class AnalysisLogOut(BaseModel):
    """AI 分析日志"""
    id: int
    model_name: str
    processing_time_ms: int | None = None
    error: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}

    @field_serializer('created_at')
    def serialize_created_at(self, dt: datetime | None) -> str | None:
        return format_utc(dt)


def analysis_status_from_logs(logs: list) -> str:
    """从分析日志推断素材的分析状态（只计已应用/旧数据的标签分析日志）。

    质量审核（quality_check）日志不产出标签、不参与判定；旧失败日志不影响
    后续成功的判定——只要最新一次标签分析成功即视为「已完成」，避免「重试
    成功后仍因残留失败日志显示为错误」。

    与列表筛选/队列「未分析」同一口径：``apply_tags=False`` 的组合分析只写日志
    与快照、不改素材标签，不能算作素材已分析；但已有任意一次已应用成功日志时，
    后续失败重试不回退成未分析/失败（与 inspiration_query 的 done 语义一致）。
    """
    analysis_logs = [
        log
        for log in logs
        if (log.log_type or "analysis") == "analysis"
        and getattr(log, "apply_tags", None) is not False
    ]
    if not analysis_logs:
        return "none"
    if any(not log.error for log in analysis_logs):
        return "done"
    return "error"


def inspiration_to_out(inspiration: "Inspiration") -> InspirationOut:
    """将 ORM 素材对象转换为列表/详情响应模型（各路由共用）。

    此前该转换逻辑在 routers/inspirations.py 与 routers/search.py 重复
    实现（后者甚至反向 import 前者），现统一收敛到 schema 层。
    """
    tags_out = [
        InspirationTagOut(
            tag=TagOut.model_validate(t.tag),
            confidence=t.confidence,
            source=t.source,
        )
        for t in inspiration.tags
    ]

    # 推断分析状态：仅看最新一次标签分析日志（旧失败日志不覆盖后续成功）
    status = analysis_status_from_logs(inspiration.analysis_logs)

    return InspirationOut(
        id=inspiration.id,
        source_type=inspiration.source_type,
        source_url=inspiration.source_url,
        source_author=inspiration.source_author,
        source_platform_id=inspiration.source_platform_id,
        file_path=inspiration.file_path,
        thumbnail_path=inspiration.thumbnail_path,
        media_type=inspiration.media_type,
        dominant_colors=inspiration.dominant_colors,
        is_favorite=inspiration.is_favorite,
        rating=inspiration.rating,
        quality_status=inspiration.quality_status,
        quality_reason=inspiration.quality_reason,
        is_ai_generated=inspiration.is_ai_generated,
        is_pornographic=inspiration.is_pornographic,
        deleted_at=inspiration.deleted_at,
        trash_reason=inspiration.trash_reason,
        trash_source=inspiration.trash_source,
        created_at=inspiration.created_at,
        updated_at=inspiration.updated_at,
        favorited_at=inspiration.favorited_at,
        tags=tags_out,
        bloggers=[BloggerBriefOut.model_validate(t.blogger) for t in inspiration.bloggers],
        models=[ModelBriefOut.model_validate(t.model) for t in inspiration.models],
        analysis_status=status,
    )
