"""出图相关的请求/响应模型。

只定义"需要校验的入参"用 Pydantic；出参大量是动态拼装的 dict（与项目其它模块一致），
不额外套一层 schema，减少无谓的样板。
"""

from pydantic import BaseModel, Field


class GenerationRunCreate(BaseModel):
    """提交一次出图批次。"""

    kind: str = Field(default="t2i", description="t2i=文生图；i2i=参考图（一期未开放）")
    # 云端 Seedream 可以没有用户补充描述（服务端按姿态/参考图数量生成模板）；
    # 本地链路仍由 generation_service._validate_params 拒绝空 prompt。
    prompt: str = Field(default="", max_length=2000, description="正向描述")
    negative: str | None = Field(default=None, max_length=2000, description="负向描述")
    width: int = Field(default=1024, description="宽（像素）")
    height: int = Field(default=1024, description="高（像素）")
    steps: int = Field(default=8, description="采样步数")
    cfg: float = Field(default=1.0, description="提示词引导强度")
    seed: int = Field(default=0, description="0=随机；>0 则固定（可复现）")
    count: int = Field(default=1, description="本次生成张数（1~4）")
    # 不传 = 按 kind 取默认档位（t2i → z_image_int8 / i2i → qwen_2_1_i2i）。
    # 这里**不能**写成 str + 默认 "z_image_int8"：model_dump() 会把它当成用户显式选择，
    # 于是 kind=i2i 的请求会被「档位与生成方式不符」直接拒掉（2026-10 实测的图生图报错）。
    model_key: str | None = Field(default=None, description="模型档位（不传则按 kind 取默认）")
    reference_ids: list[str] = Field(default_factory=list, description="参考素材 id（i2i）")
    # 姿势参考（换姿势）：来自 /api/pose-gallery 的姿势 id。与 reference_ids 是两个概念——
    # 参考素材是「主体/服装」，姿势图是「要换成哪个姿势」；执行器会把姿势图作为
    # **最后一张参考图**上传（提示词按「第 1 张是主体、最后一张是姿势」约定写）。
    pose_id: str | None = Field(
        default=None, max_length=64, description="姿势图 id（图生图换姿势，来自姿势图库）"
    )
    # ── 云端 Seedream 专用（本地 ComfyUI 忽略）──
    size: str | None = Field(
        default=None,
        max_length=32,
        description="云端输出尺寸：1K/1.5K/2K 或「宽x高」（云端档位专有，本地忽略）",
    )
    watermark: bool | None = Field(default=None, description="云端是否加水印（默认关；本地忽略）")
    # 多姿态提交分组（前端生成 32 位十六进制）：同一次「一次选多个姿态」提交的
    # 多个独立批次共用一个 group_id，历史/候选区按组合并展示；任务仍各自独立。
    group_id: str | None = Field(
        default=None,
        max_length=32,
        pattern=r"^[a-f0-9]{32}$",
        description="多姿态提交分组 id（32 位小写十六进制；单批次不传）",
    )


class GenerationRunPatch(BaseModel):
    """批次标注的部分更新（P1：收藏 / 命名 / 备注）。

    为什么清空要单独的 `clear_*` 开关：`None` 在 PATCH 里表示「本次不改」，
    要清空已填的命名/备注必须给一个明确信号（否则前端删不掉内容）。
    """

    favorite: bool | None = None
    title: str | None = Field(default=None, max_length=64)
    note: str | None = Field(default=None, max_length=2000)
    clear_title: bool = False
    clear_note: bool = False


class GenerationConfirm(BaseModel):
    """确认把候选图入库。"""

    filenames: list[str] = Field(min_length=1, description="候选文件名列表")
    # 仅本地出图前端会提供：同一批里哪些候选需要标记为色情图片。
    # 云端出图不提供该入口，默认全部为 false。
    pornographic_filenames: list[str] = Field(
        default_factory=list,
        description="需要标记为色情图片的候选文件名（仅本地出图）",
    )
    tag_ids: list[int] = Field(default_factory=list, description="入库时直接关联的标签")
    caption_from_prompt: bool = Field(default=True, description="是否把 prompt 写进素材正文（便于日后检索）")


class PromptPreviewRequest(BaseModel):
    """从素材反推 prompt。"""

    inspiration_ids: list[str] = Field(min_length=1, max_length=10)


class PromptVisionRequest(BaseModel):
    """用本地 Qwen4 识别参考图，生成图生图描述。"""

    inspiration_ids: list[str] = Field(min_length=1, max_length=10)
