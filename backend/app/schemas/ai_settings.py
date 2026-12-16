"""AI 分析配置与 Prompt 调优接口的请求/响应模型（2026-12-15 参数调优重构第一批）。

对应 ``docs/features/参数调优重构.md`` §5：
- ``GET/PUT /api/ai/config``：全局默认（只读）+ 模型覆盖；
- ``GET /api/ai/model-config/overview``、``DELETE /api/ai/model-config``、
  ``POST /api/ai/model-config/copy``：可用模型总览、清除与跨模型复制；
- ``GET/PUT/DELETE /api/ai/prompt``、Prompt 版本接口：按模型读写的分析 Prompt。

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


class PromptUpdateRequest(_StrictModel):
    """``PUT /api/ai/prompt`` 请求体（空/全空白由路由层返回 400）。"""

    prompt: str = ""


class PromptInfoResponse(BaseModel):
    """``GET /api/ai/prompt?model=`` 响应。"""

    prompt: str
    length: int
    model: str
    is_custom: bool
    prompt_version: str
    default_prompt_version: str


class PromptUpdateResponse(BaseModel):
    """``PUT /api/ai/prompt?model=`` 响应。"""

    message: str
    model: str
    is_custom: bool
    prompt_version: str


class PromptResetResponse(BaseModel):
    """``DELETE /api/ai/prompt?model=`` 响应（删除覆盖，回退默认 Prompt）。"""

    message: str
    model: str
    prompt: str
    is_custom: bool
    prompt_version: str


class PromptVersionsResponse(BaseModel):
    """``GET /api/ai/prompt/versions?model=`` 响应。

    保持旧字段 ``versions``（最新在前）/ ``current``（当前生效 Prompt 前 100 字 + "..."），
    追加 ``model`` 与 ``current_prompt_version``（与日志一致的 sha256 前 8 位）。
    """

    versions: list[dict[str, Any]]
    current: str
    model: str
    current_prompt_version: str


class PromptSaveVersionResponse(BaseModel):
    """``POST /api/ai/prompt/save-version?model=`` 响应（保持旧字段并回显模型）。"""

    message: str
    total_versions: int
    model: str


class PromptRollbackRequest(_StrictModel):
    """``POST /api/ai/prompt/rollback`` 请求体。

    ``index`` 为从 0 开始的新→旧序号（0 = 最新版本，保持旧语义；缺省 0）；
    ``model`` 可选，缺省当前激活模型。
    """

    index: int = 0
    model: str | None = None


class PromptRollbackResponse(BaseModel):
    """``POST /api/ai/prompt/rollback`` 响应（保持旧字段并追加模型与版本哈希）。"""

    message: str
    prompt: str
    model: str
    current_prompt_version: str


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
