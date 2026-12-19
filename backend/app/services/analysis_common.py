"""AI 分析域公共纯函数：日志状态条件、状态归一与 SQLite 分片。"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import and_, or_
from sqlalchemy.sql.elements import ColumnElement

from app.models.inspiration import AIAnalysisLog


def success_error_condition() -> ColumnElement[bool]:
    """成功日志条件：error 为空（NULL 或空串）。"""
    return or_(AIAnalysisLog.error.is_(None), AIAnalysisLog.error == "")


def failed_error_condition() -> ColumnElement[bool]:
    """失败日志条件：error 非空且非空串。"""
    return and_(AIAnalysisLog.error.isnot(None), AIAnalysisLog.error != "")


def applied_log_condition() -> ColumnElement[bool]:
    """真正应用到素材的日志条件：apply_tags 为 True 或旧数据 NULL。"""
    return or_(
        AIAnalysisLog.apply_tags.is_(None),
        AIAnalysisLog.apply_tags.is_(True),
    )


def normalize_apply_tags(value: bool | None) -> bool:
    """把三态 apply_tags 归一为布尔：旧数据 NULL 视为 True。"""
    return True if value is None else bool(value)


def log_status(error: str | None) -> str:
    """日志状态：error 为空即成功，其余为失败。"""
    return "error" if (error is not None and error != "") else "success"


def chunk_sequence[T](items: Sequence[T], size: int = 500) -> list[list[T]]:
    """把序列切成固定大小分片（空序列返回空列表）。"""
    return [list(items[i : i + size]) for i in range(0, len(items), size)]


def chunk_ids(ids: list[int], size: int = 500) -> list[list[int]]:
    """按 SQLite 变量上限分片 ID 列表。"""
    return chunk_sequence(ids, size)
