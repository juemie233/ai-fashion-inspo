"""Spider_XHS 素材平台标识与质量门禁判定。

Spider_XHS 导入的素材使用 ``spider_xhs:{note_id}#{序号}`` 作为
``source_platform_id``：既保留平台内容身份，也让 AI 分析入口能识别
「必须通过质量审查后才能提交标签分析」的小红书 Spider_XHS 素材，
不依赖容易失效的任务结果扫盘。
"""

from __future__ import annotations

SPIDER_XHS_SOURCE_PREFIX = "spider_xhs:"
SPIDER_XHS_QUALITY_GATE_DETAIL = "小红书 Spider_XHS 采集的素材必须先通过质量审查，才能提交 AI 标签分析"


def spider_xhs_platform_id(note_id: str, media_index: int) -> str:
    """构造 Spider_XHS 素材的平台标识（同一笔记下的媒体按序号区分）。"""
    return f"{SPIDER_XHS_SOURCE_PREFIX}{note_id}#{media_index}"


def is_spider_xhs_source(source_platform_id: str | None) -> bool:
    """判断素材是否来自 Spider_XHS 采集。"""
    return str(source_platform_id or "").startswith(SPIDER_XHS_SOURCE_PREFIX)
