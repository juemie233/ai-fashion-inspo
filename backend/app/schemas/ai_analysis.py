"""`ai_analysis` 模块的请求/响应模型（从 routers/ 归位，见 CLAUDE.md：schemas/ 放 Pydantic 模型）。"""

import re

from pydantic import BaseModel, field_validator

# 单次批量请求的素材数上限（**去重后**）：防止超长数组把 SQL IN / 任务 result
# 撑爆；与 /unanalyzed-ids 的 5000 上限无关（后者是取数上限，这里是提交上限）。
MAX_BATCH_ANALYZE_IDS = 30_000
# 多模型组合分析的模型数上限（组合数另有 MAX_MULTI_COMBINATIONS=10 限制）
MAX_BATCH_MODELS = 32
# 提示词版本 ID 数量上限
MAX_BATCH_PROMPT_IDS = 100
# 单个模型名的长度上限（Ollama 模型名不会更长；明显非法/超长直接拒绝）
MAX_MODEL_NAME_LENGTH = 128
# Ollama 模型名允许的字符（字母数字、下划线、点、冒号、斜杠、连字符；含中文等 \w）
_MODEL_NAME_RE = re.compile(r"^[\w.:/-]+$")


class BatchAnalyzeRequest(BaseModel):
    """批量分析请求体（兼容旧版纯数组与多模型组合分析对象两种格式）。

    语义约定：
    - ``models`` / ``prompt_ids`` 任一出现或显式 ``apply_tags=False`` → 组合分析
      （multi_analyze），组合分析**不支持** apply_tags=True，路由层直接 400；
    - 其余为单模型批量分析（batch_analyze），才允许 apply_tags=True；
    - ``auto_delete_no_content`` 默认 True（显式批量分析的旧行为）；单图分析 /
      重试 / 按标签重打等入口不经过本模型，一律不自动删图。
    """

    inspiration_ids: list[str]
    models: list[str] | None = None  # 视觉模型名列表（多选）；缺省用全局默认模型
    prompt_ids: list[int] | None = None  # 提示词版本 ID 列表（0 = 当前默认提示词）
    apply_tags: bool = True  # 是否把标签合并到素材（组合分析必须 False）
    auto_delete_no_content: bool = True  # 是否允许「无穿搭内容」图片自动物理删除

    @field_validator("inspiration_ids")
    @classmethod
    def _validate_inspiration_ids(cls, value: list[str]) -> list[str]:
        """去重（保持请求顺序）并校验去重后的数组长度上限。"""
        unique: list[str] = []
        seen: set[str] = set()
        for iid in value:
            if iid in seen:
                continue
            seen.add(iid)
            unique.append(iid)
        if len(unique) > MAX_BATCH_ANALYZE_IDS:
            raise ValueError(
                f"素材数量过多（去重后 {len(unique)} 个），"
                f"单次最多支持 {MAX_BATCH_ANALYZE_IDS} 个"
            )
        return unique

    @field_validator("models")
    @classmethod
    def _validate_models(cls, value: list[str] | None) -> list[str] | None:
        """规范化模型名（去空白/去重）并做长度与字符集校验。

        说明：这里只做本地可见的格式/长度/重复校验，不联网查询 Ollama 已安装
        列表——Ollama 离线时批量分析仍应允许入队（由 worker 按可恢复错误重试），
        且测试环境不应被本机 Ollama 状态影响。真正未安装的模型在分析执行时
        由 Ollama 404 报错（模型未安装 → 永久错误）。
        """
        if value is None:
            return None
        normalized: list[str] = []
        for raw in value:
            name = (raw or "").strip()
            if not name:
                continue
            if len(name) > MAX_MODEL_NAME_LENGTH:
                raise ValueError(
                    f"模型名过长（最多 {MAX_MODEL_NAME_LENGTH} 字符）：{name[:40]}…"
                )
            if not _MODEL_NAME_RE.match(name):
                raise ValueError(f"模型名包含非法字符：{name}")
            if name not in normalized:
                normalized.append(name)
        if len(normalized) > MAX_BATCH_MODELS:
            raise ValueError(
                f"模型数量过多（{len(normalized)} 个），最多支持 {MAX_BATCH_MODELS} 个"
            )
        return normalized

    @field_validator("prompt_ids", mode="before")
    @classmethod
    def _validate_prompt_ids(cls, value: object) -> list[int] | None:
        """拒绝 bool / 负整数并去重；数量超限直接校验失败（422）。"""
        if value is None:
            return None
        if not isinstance(value, (list, tuple)):
            raise ValueError("prompt_ids 必须为整数列表")
        normalized: list[int] = []
        for raw in value:
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise ValueError("prompt_ids 必须为整数")
            if raw < 0:
                raise ValueError("prompt_ids 不能为负数")
            if raw not in normalized:
                normalized.append(raw)
        if len(normalized) > MAX_BATCH_PROMPT_IDS:
            raise ValueError(
                f"提示词版本数量过多（{len(normalized)} 个），"
                f"最多支持 {MAX_BATCH_PROMPT_IDS} 个"
            )
        return normalized
