"""组合分析结果的纯指标、综合分/推荐排序与异常类型。

从 ``ai_analysis_review.py`` 拆出的纯计算模块：不访问数据库，便于单测与复用。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.services.model_prompt import get_model_prompt, prompt_version as _prompt_version

# 综合分基础权重（规格 §4）：success 0.40 + confidence 0.20 + tag_coverage 0.15
# + consistency 0.15 + speed 0.10；consistency 不可用时去掉该项，其余按 0.85 归一化。
SCORE_WEIGHTS: dict[str, float] = {
    "success": 0.40,
    "confidence": 0.20,
    "tag_coverage": 0.15,
    "consistency": 0.15,
    "speed": 0.10,
}
_CONSISTENCY_UNAVAILABLE_BASE = 0.85
# combo_key 长度上限（与 AnalysisApplyBatch.combo_key String(255) 对齐）
MAX_COMBO_KEY_LENGTH = 255


class AnalysisReviewError(Exception):
    """组合分析结果审查相关业务错误；默认 400（参数/业务校验不通过）。"""

    status_code: int = 400

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code


class AnalysisTaskNotFoundError(AnalysisReviewError):
    """任务 / 应用批次不存在（路由层转 404）。"""

    status_code = 404


class AnalysisTaskNotFinishedError(AnalysisReviewError):
    """任务尚未终态，暂不能对比/预览/应用（路由层转 409）。"""

    status_code = 409


class AnalysisReviewConflictError(AnalysisReviewError):
    """已有进行中的应用/回滚任务（路由层转 409）。"""

    status_code = 409


@dataclass(frozen=True)
class ReviewLog:
    """对比/预览口径的分析日志精简视图（只含聚合所需列，不加载 raw_response）。"""

    id: int
    inspiration_id: str
    model_name: str
    prompt_version: str
    error: str | None
    processing_time_ms: int | None


def _log_success(error: str | None) -> bool:
    """日志是否成功：``error`` 为 NULL 或空串视为成功（与分析历史口径一致）。"""
    return not error


def compute_combo_metrics(
    logs: Sequence[ReviewLog],
    tags_map: Mapping[int, Sequence[tuple[int, float]]],
    material_count: int,
    consistency: float | None = None,
) -> dict[str, Any]:
    """计算单个组合的原始指标（规格 §4，不含综合分/排序）。

    参数:
        logs: 该组合的全部日志（成功 + 失败）。
        tags_map: ``{log_id: [(tag_id, confidence), ...]}``（日志的标签快照）。
        material_count: 本任务实际分析的素材数（组合粒度）。
        consistency: 组合间标签一致性（0~1）；无可用比较对时为 None。

    返回:
        指标字典：``success_count`` / ``failed_count`` / ``not_attempted_count`` /
        ``success_rate`` / ``avg_tags`` / ``avg_confidence`` / ``avg_time_ms`` /
        ``consistency``。

    说明:
        - ``success_count`` / ``failed_count`` 按**素材数**去重：同一素材可能既有失败
          日志又有重试后的成功日志，两者都计入（``not_attempted_count`` 用
          ``max(0, ...)`` 兜底）；
        - ``avg_tags`` / ``avg_confidence`` / ``avg_time_ms`` 按**成功日志**平均
          （与规格 §4 文案一致）；无成功日志时 avg_tags=0、avg_confidence=0、
          avg_time_ms=None。
    """
    normalized_material_count = max(0, int(material_count))
    success_logs = [log for log in logs if _log_success(log.error)]
    failed_logs = [log for log in logs if not _log_success(log.error)]

    success_count = len({log.inspiration_id for log in success_logs})
    failed_count = len({log.inspiration_id for log in failed_logs})
    not_attempted_count = max(0, normalized_material_count - success_count - failed_count)
    # 成功率夹取到 0~1：暂停恢复后 total 缩小可能让成功日志数 > 当前 material_count；
    # 正常口径下 material_count 已保证 ≥ 成功素材数，这里再兜底一次防越界。
    success_rate = (
        min(1.0, round(success_count / normalized_material_count, 4))
        if normalized_material_count > 0
        else 0.0
    )

    tag_counts = [len(tags_map.get(log.id, ())) for log in success_logs]
    avg_tags = round(sum(tag_counts) / len(tag_counts), 2) if tag_counts else 0.0

    confidences = [
        float(confidence) for log in success_logs for _tag_id, confidence in tags_map.get(log.id, ())
    ]
    avg_confidence = round(sum(confidences) / len(confidences), 4) if confidences else 0.0

    durations = [float(log.processing_time_ms) for log in success_logs if log.processing_time_ms is not None]
    avg_time_ms = round(sum(durations) / len(durations), 1) if durations else None

    return {
        "success_count": success_count,
        "failed_count": failed_count,
        "not_attempted_count": not_attempted_count,
        "success_rate": success_rate,
        "avg_tags": avg_tags,
        "avg_confidence": avg_confidence,
        "avg_time_ms": avg_time_ms,
        "consistency": round(consistency, 4) if consistency is not None else None,
    }


def _jaccard(left: frozenset[int], right: frozenset[int]) -> float:
    """两个标签 id 集合的 Jaccard 相似度；两者都为空时视为一致（1.0）。"""
    union = left | right
    if not union:
        return 1.0
    return len(left & right) / len(union)


def compute_consistency(
    combo_tag_sets: Mapping[str, Mapping[str, frozenset[int]]],
) -> dict[str, float | None]:
    """计算各组合的标签一致性（规格 §4）。

    参数:
        combo_tag_sets: ``{combo_key: {inspiration_id: 标签 id 集合}}``，只包含各组合
            有成功日志的素材（同一素材多条成功日志时取最新一条）。

    返回:
        ``{combo_key: consistency 或 None}``：对每个素材，计算该组合标签集与其它
        成功组合标签集的 Jaccard 相似度，再对所有 (素材, 其它组合) 对取平均；
        没有可比较对时（仅一个组合 / 各组合成功素材无交集）为 None。
    """
    keys = list(combo_tag_sets)
    result: dict[str, float | None] = {}
    for key in keys:
        mine = combo_tag_sets[key]
        scores: list[float] = []
        for other_key in keys:
            if other_key == key:
                continue
            other = combo_tag_sets[other_key]
            for inspiration_id, tag_set in mine.items():
                peer = other.get(inspiration_id)
                if peer is None:
                    continue
                scores.append(_jaccard(tag_set, peer))
        result[key] = round(sum(scores) / len(scores), 4) if scores else None
    return result


def _effective_weights(consistency_available: bool) -> dict[str, float]:
    """返回实际参与加权的权重（保留两位小数口径，可据以复算综合分）。

    consistency 不可用时去掉该项并把其余权重按 0.85 归一化；返回的 ``weights``
    与计算综合分使用的是同一份数值，前端/测试可直接按
    ``score = Σ(weights[key] * scores[key])`` 复算。
    """
    if consistency_available:
        return {key: round(weight, 4) for key, weight in SCORE_WEIGHTS.items()}
    return {
        key: (round(weight / _CONSISTENCY_UNAVAILABLE_BASE, 4) if key != "consistency" else 0.0)
        for key, weight in SCORE_WEIGHTS.items()
    }


def _formula_notes(consistency_available: bool) -> str:
    """生成公式说明文案（供前端公式折叠区展示）。"""
    base = (
        "综合分 = 成功率×0.40 + 平均置信度×0.20 + 标签覆盖×0.15 + 一致性×0.15 + 耗时×0.10；"
        "标签覆盖 = 本组合平均标签数 / 各组合最大平均标签数 × 100（最大值为 0 时记 0）；"
        "耗时得分 = 最快平均耗时 / 本组合平均耗时 × 100（无耗时记 0，耗时为 0 记 100）；"
        "一致性 = 同素材与本组合之外其它成功组合标签集合的 Jaccard 相似度均值。"
    )
    if consistency_available:
        return base + "没有同素材可比较的组合一致性记 0。"
    return base + (
        "本次没有可比较的一致性对（仅一个组合或无共同成功素材），一致性项不计分，其余权重按 0.85 归一化。"
    )


def _score_components(
    item: Mapping[str, Any],
    *,
    max_avg_tags: float,
    fastest_avg_time: float | None,
    consistency_available: bool,
) -> dict[str, float]:
    """计算单项得分（0~100），口径见规格 §4。

    每项得分均 clamp 到 0~100，避免脏数据或暂停恢复后的临时口径导致分项越界。
    """
    success = _clamp_score(float(item.get("success_rate") or 0.0) * 100.0)
    confidence = _clamp_score(float(item.get("avg_confidence") or 0.0) * 100.0)
    avg_tags = float(item.get("avg_tags") or 0.0)
    tag_coverage = _clamp_score(avg_tags / max_avg_tags * 100.0) if max_avg_tags > 0 else 0.0

    consistency = item.get("consistency")
    if consistency_available and consistency is not None:
        consistency_score = _clamp_score(float(consistency) * 100.0)
    else:
        consistency_score = 0.0

    avg_time = item.get("avg_time_ms")
    if avg_time is None:
        speed = 0.0
    else:
        avg_time = float(avg_time)
        if avg_time <= 0:
            speed = 100.0
        elif fastest_avg_time is None or fastest_avg_time <= 0:
            speed = 0.0
        else:
            speed = fastest_avg_time / avg_time * 100.0
    speed = _clamp_score(speed)

    return {
        "success": round(success, 2),
        "confidence": round(confidence, 2),
        "tag_coverage": round(tag_coverage, 2),
        "consistency": round(consistency_score, 2),
        "speed": round(speed, 2),
    }


def _clamp_score(value: float) -> float:
    """把得分限制在 0~100（防脏数据/暂停恢复后 total 缩小导致越界）。"""
    return max(0.0, min(100.0, value))


def _ranking_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    """排序键：score 降序 → success_rate 降序 → avg_confidence 降序 →
    avg_time_ms 升序（null 最后）→ model_name / prompt_version 升序。"""
    avg_time = item.get("avg_time_ms")
    time_key = (1, 0.0) if avg_time is None else (0, float(avg_time))
    return (
        -float(item.get("score") or 0.0),
        -float(item.get("success_rate") or 0.0),
        -float(item.get("avg_confidence") or 0.0),
        time_key,
        str(item.get("model_name") or ""),
        str(item.get("prompt_version") or ""),
    )


def _build_recommendation_reason(combo: Mapping[str, Any]) -> str:
    """生成推荐理由（规格示例：成功率 90.0% · 平均置信度 0.87 · 一致性 0.72 · 平均耗时 12.3s）。"""
    success_rate = max(0.0, min(1.0, float(combo.get("success_rate") or 0.0)))
    avg_confidence = max(0.0, min(1.0, float(combo.get("avg_confidence") or 0.0)))
    parts = [
        f"成功率 {success_rate * 100:.1f}%",
        f"平均置信度 {avg_confidence:.2f}",
    ]
    if combo.get("consistency") is not None:
        consistency = max(0.0, min(1.0, float(combo["consistency"])))
        parts.append(f"一致性 {consistency:.2f}")
    if combo.get("avg_time_ms") is not None:
        parts.append(f"平均耗时 {float(combo['avg_time_ms']) / 1000:.1f}s")
    return " · ".join(parts)


def rank_combinations(
    combinations: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any] | None]:
    """为各组合计算综合分、排序并给出推荐（规格 §4）。

    参数:
        combinations: 各组合的原始指标字典（需含 ``combo_key`` / ``model_name`` /
            ``prompt_version`` / ``success_rate`` / ``avg_tags`` / ``avg_confidence`` /
            ``avg_time_ms`` / ``consistency``）。

    返回:
        ``(按分数排序后的组合列表, formula, recommendation)``；每个组合追加
        ``scores`` / ``score`` / ``rank`` / ``recommended`` 字段。
        ``recommendation`` 为第一名（且分数 > 0）的推荐信息；全部组合分数为 0 时
        为 None（不自动推荐，仅展示指标与排序）。

    一致性可用性（``formula.consistency_available``）：
        - 任一组合 consistency 非 None 即视为可用，使用基础权重；
        - 全部为 None（仅一个组合 / 无共同成功素材）时不可用：一致性得分记 0、
          权重去掉该项并按 0.85 归一化。
    """
    items = [dict(combo) for combo in combinations]
    consistency_available = any(item.get("consistency") is not None for item in items)
    weights = _effective_weights(consistency_available)

    max_avg_tags = max((float(item.get("avg_tags") or 0.0) for item in items), default=0.0)
    times = [float(item["avg_time_ms"]) for item in items if item.get("avg_time_ms") is not None]
    fastest_avg_time = min(times) if times else None

    for item in items:
        scores = _score_components(
            item,
            max_avg_tags=max_avg_tags,
            fastest_avg_time=fastest_avg_time,
            consistency_available=consistency_available,
        )
        item["scores"] = scores
        item["score"] = round(_clamp_score(sum(weights[key] * scores[key] for key in weights)), 2)

    items.sort(key=_ranking_key)
    for index, item in enumerate(items):
        item["rank"] = index + 1
        # 推荐资格：分数 > 0 且至少提取过标签。合法空 payload 虽然算「成功」，
        # 但它没有标签产出；只看成功率/速度会把零标签组合推为推荐（实测 58.82 分）。
        # 先全部清空，再挑第一个有标签的组合；全部零标签时无人推荐。
        item["recommended"] = False
    eligible = next(
        (item for item in items if float(item["score"]) > 0 and float(item.get("avg_tags") or 0.0) > 0),
        None,
    )
    if eligible is not None:
        eligible["recommended"] = True

    formula: dict[str, Any] = {
        "weights": weights,
        "consistency_available": consistency_available,
        "notes": _formula_notes(consistency_available),
    }

    recommendation: dict[str, Any] | None = None
    if eligible is not None:
        top = eligible
        recommendation = {
            "combo_key": top["combo_key"],
            "score": top["score"],
            "reason": _build_recommendation_reason(top),
        }
    return items, formula, recommendation


def resolve_combo_label(
    model_name: str,
    prompt_version: str,
    task_combinations: Sequence[Mapping[str, Any]],
) -> str:
    """按任务的 ``result.combinations`` 解析某日志组合的展示标签（规格 §4 组合标签）。

    匹配规则：
    1. 模型相同且「真实 Prompt 文本哈希」等于日志版本哈希 → 用该组合的
       ``prompt_label``（显式保存版本用固化 Prompt 文本；默认提示词用模型当前 Prompt）；
    2. 该模型有默认提示词组合（``prompt=None``）但当前哈希不匹配 → 说明任务排队/
       执行期间 Prompt 已变化，标注 ``prompt_label（执行时版本 <hash>）``；
    3. 都匹配不到 → 回退 ``model × 版本 <hash>``。
    """
    normalized_version = prompt_version or ""
    model_combos = [combo for combo in task_combinations if str(combo.get("model") or "") == model_name]
    for combo in model_combos:
        prompt = combo.get("prompt")
        effective_prompt = prompt if prompt is not None else get_model_prompt(model_name)
        if _prompt_version(effective_prompt or "") == normalized_version:
            return str(combo.get("prompt_label") or "当前默认提示词")
    for combo in model_combos:
        if combo.get("prompt") is None:
            base = str(combo.get("prompt_label") or "当前默认提示词")
            return f"{base}（执行时版本 {normalized_version or '未知'}）"
    return f"{model_name} × 版本 {normalized_version or '未知'}"


def parse_combo_key(combo_key: str) -> tuple[str, str]:
    """解析 ``combo_key = model|prompt_version``（按最后一个 ``|`` 分割）。

    抛出:
        AnalysisReviewError: 为空 / 超长 / 缺少分隔符 / 缺少模型名（400）。
    """
    raw = (combo_key or "").strip()
    if not raw:
        raise AnalysisReviewError("请提供组合标识 combo_key")
    if len(raw) > MAX_COMBO_KEY_LENGTH:
        raise AnalysisReviewError(f"组合标识过长（最多 {MAX_COMBO_KEY_LENGTH} 字符）")
    if "|" not in raw:
        raise AnalysisReviewError(f"组合标识格式错误：{combo_key!r}（应为「模型名|提示词版本」）")
    # 按最后一个 | 分割：模型名若含 | 也能正确保留在 model 侧（版本哈希不含 |）
    model_name, prompt_version = raw.rsplit("|", 1)
    model_name = model_name.strip()
    prompt_version = prompt_version.strip()
    if not model_name:
        raise AnalysisReviewError("组合标识缺少模型名")
    return model_name, prompt_version
