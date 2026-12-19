"""出图云端（Seedream/Ark）日预算与参数快照读取。

从 ``generation_service.py`` 拆出：预算统计只依赖 GenerationRun 与配置，
便于出图提交、执行前检查与单测独立演进。
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.generation import GenerationRun
from app.services.comfyui.probe import MODEL_SPECS

logger = logging.getLogger(__name__)


def _params_of(run: GenerationRun) -> dict:
    """安全解析 params_json 快照。

    脏数据（非法 JSON / ``null`` / 数组）返回空 dict：生成历史是列表页，不能让
    单条坏记录把整个接口变成 500。
    """
    try:
        value = json.loads(run.params_json or "{}")
    except (TypeError, ValueError) as exc:
        logger.debug("_params_of: 忽略异常（预期降级）：%s", exc)
        return {}
    return value if isinstance(value, dict) else {}


def _ark_budget_day_start() -> datetime:
    """日预算的「今天 00:00」——按本地时区算，再换算成库里的 naive UTC。"""
    local_now = datetime.now().astimezone()
    local_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    return local_midnight.astimezone(UTC).replace(tzinfo=None)


async def ark_budget_used(db: AsyncSession, model_key: str | None = None) -> int:
    """当天（本地日）已创建的所有 Seedream 云端批次数（含排队/失败）。"""
    day_start = _ark_budget_day_start()
    used = (
        await db.execute(
            select(func.count())
            .select_from(GenerationRun)
            .where(
                GenerationRun.model_key.like("seedream%"),
                GenerationRun.created_at >= day_start,
            )
        )
    ).scalar()
    return int(used or 0)


def _ark_run_estimated_cost(run: GenerationRun) -> float:
    """取一条云端批次提交时落库的估算费用；旧数据按已存单价/档位单价兜底。"""
    params = _params_of(run)
    for key in ("estimated_cost_cny", "cost_per_image_cny"):
        value = params.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            return float(value)
    spec = MODEL_SPECS.get(run.model_key or "") or {}
    return float(spec.get("cost_per_image_cny") or 0.12)


async def ark_budget_spent(
    db: AsyncSession,
    *,
    exclude_run_id: int | None = None,
) -> float:
    """当天（本地日）已提交云端批次的估算费用合计。"""
    day_start = _ark_budget_day_start()
    stmt = select(GenerationRun).where(
        GenerationRun.model_key.like("seedream%"),
        GenerationRun.created_at >= day_start,
    )
    if exclude_run_id is not None:
        stmt = stmt.where(GenerationRun.id != exclude_run_id)
    rows = (await db.execute(stmt)).scalars().all()
    return round(sum(_ark_run_estimated_cost(run) for run in rows), 4)


async def ark_budget_exceeded(
    db: AsyncSession,
    model_key: str,
    cost: float,
    *,
    exclude_run_id: int | None = None,
) -> str | None:
    """执行前二次预算检查：返回超预算提示，未超则 None。"""
    budget = float(settings.seedream_daily_budget_cny or 0)
    if budget <= 0:
        return None
    spent = await ark_budget_spent(db, exclude_run_id=exclude_run_id)
    if spent + float(cost) > budget:
        return (
            f"今日云端预算已用尽：已估算 ¥{spent:.2f}，本次预计 ¥{float(cost):.2f}，"
            f"日上限 ¥{budget:.2f}（SEEDREAM_DAILY_BUDGET_CNY）；"
            "如需调整，请修改 backend/.env 的 SEEDREAM_DAILY_BUDGET_CNY 后重启后端与 worker"
        )
    return None
