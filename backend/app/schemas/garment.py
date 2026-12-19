"""服饰鞋履单品提取接口的请求/响应模型（2026-12-18）。

接口口径见 ``docs/features/服饰鞋履单品提取.md``：
- 仅支持图片素材，且素材必须已关联穿搭博主（来源范围：博主穿搭素材）；
- 目标单品清单默认取自该素材最新一次成功的 AI 分析日志 ``raw_response.items``，
  也允许请求显式传入（前端可改名单品名称后再提取）；
- 提取是异步任务（``garment_extract``），结果先落候选，用户确认后复制入独立素材库。
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

GarmentCategory = Literal[
    "upper",
    "dress",
    "skirt",
    "pants",
    "outerwear",
    "shoes",
    "bag",
    "accessory",
    "other",
]


class _StrictModel(BaseModel):
    """拒绝未知字段的请求体基类（避免前端拼错字段被静默忽略）。"""

    model_config = ConfigDict(extra="forbid")


class GarmentExtractItemIn(_StrictModel):
    """提取目标单品（来自分析日志 items 或用户显式传入）。"""

    name: str = Field(min_length=1, max_length=128, description="单品名，如「黑色百褶短裙」")
    category: GarmentCategory | None = Field(default=None, description="类目；缺省自动推断")
    color: str | None = Field(default=None, max_length=32, description="主色")
    features: list[str] = Field(default_factory=list, description="补充特征（用于 prompt）")


class GarmentExtractRequest(_StrictModel):
    """``POST /api/garments/extract`` 请求体。"""

    inspiration_id: str = Field(min_length=1, max_length=36, description="博主素材 ID")
    items: list[GarmentExtractItemIn] | None = Field(
        default=None,
        max_length=12,
        description="目标单品清单；缺省读取该素材最新成功分析日志的 items",
    )


class GarmentExtractResponse(BaseModel):
    """创建提取任务后的响应。"""

    job_id: int
    task_id: int
    item_count: int
    message: str


class GarmentCandidateOut(BaseModel):
    """提取候选（一张单品图）。"""

    filename: str
    url: str
    thumb_url: str
    name: str
    category: str
    color: str
    features: list[str]
    status: str  # ok | error
    error: str | None = None
    confirmed: bool = False
    garment_id: int | None = None


class GarmentJobOut(BaseModel):
    """提取任务详情 + 候选列表。"""

    id: int
    status: str
    inspiration_id: str | None
    blogger_id: int | None
    total_items: int
    done_items: int
    error: str | None
    method: str
    model_key: str
    candidates: list[GarmentCandidateOut]
    source_file_path: str | None = None
    source_thumbnail_path: str | None = None
    source_blogger_name: str | None = None
    created_at: str
    updated_at: str


class GarmentConfirmCandidateIn(_StrictModel):
    """确认入库时单个候选的覆盖信息（均可选）。"""

    filename: str = Field(min_length=1, max_length=128)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    category: GarmentCategory | None = None
    color: str | None = Field(default=None, max_length=32)


class GarmentConfirmRequest(_StrictModel):
    """``POST /api/garments/extraction-jobs/{job_id}/confirm`` 请求体。"""

    candidates: list[GarmentConfirmCandidateIn] = Field(min_length=1, max_length=20)


class GarmentConfirmResponse(BaseModel):
    """确认入库结果。"""

    garment_ids: list[int]
    count: int
    message: str


class GarmentItemOut(BaseModel):
    """正式单品素材（列表/详情共用）。"""

    id: int
    name: str
    category: str
    color: str
    image_path: str
    thumb_path: str | None
    source_inspiration_id: str | None
    source_blogger_id: int | None
    source_blogger_name: str | None = None
    source_thumbnail_path: str | None = None
    source_file_path: str | None = None
    extraction_job_id: int | None
    extraction_method: str
    created_at: str
    updated_at: str


class GarmentListOut(BaseModel):
    """单品素材分页列表。"""

    items: list[GarmentItemOut]
    total: int
    page: int
    size: int


class GarmentItemUpdateRequest(_StrictModel):
    """``PATCH /api/garments/{id}`` 请求体（至少给一个字段）。"""

    name: str | None = Field(default=None, min_length=1, max_length=128)
    category: GarmentCategory | None = None
    color: str | None = Field(default=None, max_length=32)

    def provided_updates(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)
