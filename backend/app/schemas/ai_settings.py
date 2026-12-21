"""AI 分析配置与提示词库接口的请求/响应模型（2026-12-15 参数调优重构，2026-12-21 提示词库）。

对应 ``docs/features/参数调优重构.md`` §5 与 §11：
- ``GET/PUT /api/ai/config``：全局默认（只读）+ 模型覆盖；
- ``GET /api/ai/model-config/overview``、``DELETE /api/ai/model-config``、
  ``POST /api/ai/model-config/copy``：可用模型总览、清除与跨模型复制；
- ``GET/PUT/DELETE /api/ai/prompt``：模型当前 Prompt / 绑定 / 解除绑定；
- ``GET/POST/PUT/DELETE /api/ai/prompts``、``POST /api/ai/prompts/{id}/copy``：
  全局命名提示词库的新增、查询、编辑、复制与删除（稳定 id、隐藏内容快照）。

参数覆盖只包含 7 个键：``timeout`` / ``temperature`` / ``top_p`` / ``top_k`` /
``num_predict`` / ``num_ctx`` / ``think``；与全局默认相等的值不会写入覆盖。
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _StrictModel(BaseModel):
    """拒绝未知字段的请求体基类（避免前端拼错字段被静默忽略）。"""

    model_config = ConfigDict(extra="forbid")


class AIConfigUpdate(_StrictModel):
    """``PUT /api/ai/config`` 请求体。

    ``model`` 可选（缺省当前激活模型）；7 个参数均非必填，但至少给一个，
    否则路由层返回 400。范围校验失败由 FastAPI 返回 422。
    """

    model: str | None = Field(default=None, description="目标模型；缺省为当前激活模型")
    timeout: int | None = Field(default=None, ge=10, le=300, description="AI 分析超时（秒）")
    temperature: float | None = Field(default=None, ge=0, le=2, description="采样温度")
    top_p: float | None = Field(default=None, ge=0, le=1, description="核采样 top_p")
    top_k: int | None = Field(default=None, ge=1, le=100, description="top_k 采样")
    num_predict: int | None = Field(default=None, ge=64, le=8192, description="最大生成 token 数")
    num_ctx: int | None = Field(
        default=None, ge=1024, le=131072, description="上下文窗口大小（视觉模型图片 token 消耗大）"
    )
    think: bool | None = Field(default=None, description="是否开启思考模式（思考模型适用）")

    def provided_updates(self) -> dict[str, Any]:
        """返回请求中显式给出的参数（不含 ``model``；未给或显式 null 的字段不返回）。"""
        return self.model_dump(exclude={"model"}, exclude_none=True)


class AIConfigResponse(BaseModel):
    """``GET /api/ai/config?model=`` 响应。"""

    active_model: str
    model: str
    ollama_base_url: str
    defaults: dict[str, Any]
    values: dict[str, Any]
    overrides: dict[str, Any]


class AIConfigUpdateResponse(BaseModel):
    """``PUT /api/ai/config`` 响应（保存后实际生效值与覆盖项）。"""

    message: str
    model: str
    values: dict[str, Any]
    overrides: dict[str, Any]
    defaults: dict[str, Any]


class PromptCreateRequest(_StrictModel):
    """``POST /api/ai/prompts`` 请求体：新建命名提示词模板。"""

    name: str = Field(min_length=1, max_length=100, description="提示词名称")
    note: str = Field(default="", max_length=500, description="备注")
    content: str = Field(min_length=1, max_length=100000, description="提示词正文")


class PromptUpdateRequest(_StrictModel):
    """``PUT /api/ai/prompts/{id}`` 请求体：部分更新命名提示词。"""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=500)
    content: str | None = Field(default=None, min_length=1, max_length=100000)


class PromptDuplicateRequest(_StrictModel):
    """``POST /api/ai/prompts/{id}/copy`` 请求体：复制为新的命名提示词。"""

    name: str | None = Field(default=None, min_length=1, max_length=100)


class PromptBindRequest(_StrictModel):
    """``PUT /api/ai/prompt?model=`` 请求体：绑定模型当前提示词。

    ``prompt_id=None`` 表示回退只读系统默认 Prompt。
    """

    prompt_id: int | None = Field(default=None, ge=1, description="提示词模板 id；null=系统默认")


class PromptItem(BaseModel):
    """命名提示词模板响应。"""

    id: int
    name: str
    note: str
    content: str
    content_hash: str
    created_at: str
    updated_at: str
    used_by_models: list[str] = []


class PromptListResponse(BaseModel):
    """``GET /api/ai/prompts`` 响应。"""

    items: list[PromptItem]
    total: int


class PromptDeleteResponse(BaseModel):
    """``DELETE /api/ai/prompts/{id}`` 响应。"""

    message: str
    prompt_id: int


class PromptInfoResponse(BaseModel):
    """``GET /api/ai/prompt?model=`` 响应（模型当前生效提示词与绑定信息）。"""

    prompt: str
    default_prompt: str
    length: int
    model: str
    is_custom: bool
    prompt_version: str
    default_prompt_version: str
    prompt_id: int | None = None
    prompt_name: str | None = None


class PromptBindResponse(PromptInfoResponse):
    """``PUT/DELETE /api/ai/prompt`` 响应。"""

    message: str


class ModelConfigOverviewItem(BaseModel):
    """模型总览中的单个模型项（覆盖全部可用模型，不只列有覆盖的模型）。"""

    name: str
    is_active: bool
    installed: bool
    has_config: bool
    config_fields: list[str]
    overrides: dict[str, Any]
    has_prompt: bool
    prompt_length: int


class ModelConfigOverviewResponse(BaseModel):
    """``GET /api/ai/model-config/overview`` 响应。"""

    ollama_connected: bool
    defaults: dict[str, Any]
    models: list[ModelConfigOverviewItem]


class ModelConfigDeleteResponse(BaseModel):
    """``DELETE /api/ai/model-config?model=`` 响应（仅清除参数覆盖，不影响 Prompt）。"""

    message: str
    model: str
    values: dict[str, Any]
    overrides: dict[str, Any]


class ModelConfigCopyRequest(_StrictModel):
    """``POST /api/ai/model-config/copy`` 请求体。

    ``source`` / ``destination`` 缺省为空串，由路由层统一返回 400（保持旧接口语义）。
    """

    source: str = ""
    destination: str = ""


class ModelConfigCopyResponse(BaseModel):
    """``POST /api/ai/model-config/copy`` 响应。

    ``copied_config`` / ``copied_prompt`` 为是否复制了参数覆盖 / Prompt 覆盖；
    源模型至少有一项覆盖，因此两者至少一个为 True。
    """

    message: str
    source: str
    destination: str
    copied_config: bool
    copied_prompt: bool
