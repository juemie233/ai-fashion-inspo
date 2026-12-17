"""负样本初筛器：用 CLIP 图像向量训练轻量分类器，做质量审核前置初筛。

方案阶段 0（热身验证）与阶段 2（初筛器）的核心模块：

- 正样本：``quality_status=approved`` 且未删除的图片素材
- 负样本：垃圾桶中所有图片素材（``deleted_at`` 非空，不限删除原因——凡是用户
  移入垃圾桶的素材都是明确「不想要」的强负信号，全部计入）
- 输入：LanceDB 中已存储的 512 维 CLIP 图像向量（垃圾桶素材向量保留，天然可复用）
- 模型：sklearn 逻辑回归（无需 GPU，秒级训练）
- 落盘：``storage/quality_classifier/``（joblib 序列化模型 + JSON 元数据）

「宁缺毋滥」哲学：分类器只做前置初筛，高置信度垃圾直接拒绝，低置信度仍走 VLM 复审；
阈值通过 ``settings.quality_classifier_threshold`` 调整，人工翻案机制原样保留。
若指标变差，可删除落盘模型（reset）回滚到纯 VLM 审核。
"""

import asyncio
import json
import logging
import os
import threading

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.inspiration import Inspiration
from app.services.vector import store as vector_store
from app.utils.time import format_utc, utcnow

logger = logging.getLogger(__name__)

NEGATIVE_EXCLUDED_TRASH_REASONS = ("隐私",)
"""不作为负样本的垃圾桶原因（审查老 #9）。

「隐私」图不是「穿得不好」——把它学进初筛器会让分类器把「露肤/私密场景」这类**正常穿搭**
也判成垃圾。其余原因（质量差/重复/不喜欢/其他/AI生成）仍全部计入，保持原有口径。
"""

_MODEL_DIR = settings.storage_root / "quality_classifier"
_MODEL_PATH = _MODEL_DIR / "classifier.joblib"
_META_PATH = _MODEL_DIR / "meta.json"

# 模型缓存（跨进程重训后按文件 mtime 失效重载；预测在 to_thread 线程池运行，加锁保护）
_model_cache: dict = {"mtime": None, "model": None}
_model_lock = threading.Lock()


async def _collect_labeled_ids(
    db: AsyncSession,
) -> tuple[list[str], list[str], dict[str, int]]:
    """收集正/负样本素材 ID 与负样本删除原因分布（不读取向量表）。"""
    positive_ids = (
        await db.execute(
            select(Inspiration.id).where(
                Inspiration.quality_status == "approved",
                Inspiration.deleted_at.is_(None),
                Inspiration.media_type == "image",
            )
        )
    ).scalars().all()

    # 负样本 = 垃圾桶中的图片素材，默认不看删除原因（移进垃圾桶即表示不想要），
    # 但有两类**显式排除**：①「隐私」（NEGATIVE_EXCLUDED_TRASH_REASONS，隐私图
    # 不是「穿得不好」）；② AI 生成图（见下一段）。
    #
    # **排除 AI 生成图（is_ai_generated=True）**：本地出图的废片被丢进垃圾桶，多是
    # 「构图/风格不满意」，与「采集到的垃圾素材」不是一回事。混进负样本会让初筛器
    # 学到「AI 生成特征 = 垃圾」，进而误杀日后采集到的、风格接近 AI 的优质素材。
    # 若将来产品口径改为「接受 AI 生成图作负样本」，删掉这一行并同步更新本注释。
    negative_rows = (
        await db.execute(
            select(Inspiration.id, Inspiration.trash_reason).where(
                Inspiration.media_type == "image",
                Inspiration.deleted_at.isnot(None),
                Inspiration.is_ai_generated.is_(False),
                # 「隐私」不作为负样本（口径见 NEGATIVE_EXCLUDED_TRASH_REASONS）
                Inspiration.trash_reason.notin_(NEGATIVE_EXCLUDED_TRASH_REASONS),
            )
        )
    ).all()
    negative_ids = [r[0] for r in negative_rows]
    # 按删除原因分层统计：让人能看出负样本构成（哪个原因的样本占大头）
    negative_by_reason: dict[str, int] = {}
    for _id, reason in negative_rows:
        key = reason or "未标注"
        negative_by_reason[key] = negative_by_reason.get(key, 0) + 1
    return list(positive_ids), negative_ids, negative_by_reason


async def collect_sample_stats(db: AsyncSession) -> dict:
    """只统计样本池与已有向量的 ID 数，不加载整张向量表（状态接口用）。"""
    positive_ids, negative_ids, negative_by_reason = await _collect_labeled_ids(db)
    vector_ids = await vector_store.list_vector_ids("image")
    positive_with_vector = sum(1 for i in positive_ids if i in vector_ids)
    negative_with_vector = sum(1 for i in negative_ids if i in vector_ids)
    return {
        "negative_by_reason": negative_by_reason,
        "excluded_reasons": list(NEGATIVE_EXCLUDED_TRASH_REASONS),
        "positive_total": len(positive_ids),
        "negative_total": len(negative_ids),
        "with_vector": positive_with_vector + negative_with_vector,
        "positive_with_vector": positive_with_vector,
        "negative_with_vector": negative_with_vector,
    }


async def collect_samples(db: AsyncSession) -> tuple[list[list[float]], list[int], dict]:
    """收集正负样本及其 CLIP 图像向量，返回 (X, y, 统计)。

    正样本 label=1（合格），负样本 label=0（垃圾）。只取已在 LanceDB 中存有
    图像向量的样本（无向量样本跳过，训练不现场编码 CLIP 以免阻塞）。

    策略说明：正样本不排除 ``is_ai_generated=True`` 的素材——项目对 AI 生成图
    采取「只标记不拒绝」策略，将其纳入正样本与策略一致（初筛器不会因此把
    AI 生成图学成垃圾）。若未来策略改为拒绝 AI 生成图，需在此同步过滤。
    """
    positive_ids, negative_ids, negative_by_reason = await _collect_labeled_ids(db)

    # 正/负样本合并成一次批量读取：整张向量表只展开一次，再在内存中按 ID 归类
    sample_ids = list(positive_ids) + list(negative_ids)
    vec_map = await vector_store.get_vectors_batch("image", sample_ids)

    X: list[list[float]] = []
    y: list[int] = []
    for insp_id in positive_ids:
        if insp_id in vec_map:
            X.append(vec_map[insp_id])
            y.append(1)
    for insp_id in negative_ids:
        if insp_id in vec_map:
            X.append(vec_map[insp_id])
            y.append(0)

    stats = {
        # 负样本已排除「隐私」；negative_by_reason 是**排除后**的构成
        "negative_by_reason": negative_by_reason,
        "excluded_reasons": list(NEGATIVE_EXCLUDED_TRASH_REASONS),
        "positive_total": len(positive_ids),
        "negative_total": len(negative_ids),
        "with_vector": len(X),
        "positive_with_vector": int(sum(y)),
        "negative_with_vector": int(len(y) - sum(y)),
    }
    return X, y, stats


def _train_sync(X: list[list[float]], y: list[int]) -> dict:
    """同步训练并评估（放入线程池），落盘模型与元数据，返回元数据字典。"""
    import joblib
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import (
        accuracy_score,
        confusion_matrix,
        f1_score,
        precision_score,
        recall_score,
    )
    from sklearn.model_selection import train_test_split
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    if len(set(y)) < 2:
        return {"error": "正负样本至少各需 1 条（当前只有单类样本，无法训练分类器）"}
    if len(X) < 10:
        return {"error": f"样本量过少（{len(X)} 条），不足以训练有意义的分类器，请先积累样本"}

    # stratify 保证训练/验证集正负比例一致（样本不均衡时尤为重要）。
    # 某类样本量过小（如 1 条）时 stratify 无法分层会直接抛 ValueError，
    # 此时降级为不分层随机划分，避免训练流程因个别罕见样本崩溃。
    y_counts = {c: y.count(c) for c in set(y)}
    stratify_arg = y if all(cnt >= 2 for cnt in y_counts.values()) else None
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.25, random_state=42, stratify=stratify_arg
    )

    model = make_pipeline(
        StandardScaler(),
        LogisticRegression(max_iter=2000, class_weight="balanced"),
    )
    model.fit(X_train, y_train)
    pred = model.predict(X_test)

    # label=1 为「合格」，label=0 为「垃圾」；误杀率 = 合格被判为垃圾的比例
    # 防御：随机划分（样本不均衡降级路径）下测试集可能只剩单类，
    # confusion_matrix 为 1×1，ravel() 解包会崩溃——单类时跳过指标计算
    metrics: dict = {}
    if len(set(y_test)) < 2 or len(set(pred)) < 2:
        metrics = {
            "note": "测试集仅单类，指标不可计算（样本过少或分布极端）",
            "test_size": int(len(y_test)),
        }
    else:
        tn, fp, fn, tp = confusion_matrix(y_test, pred).ravel()
        good_total = tp + fn
        false_reject_rate = round(fn / good_total, 4) if good_total else 0.0

        metrics = {
            "accuracy": round(float(accuracy_score(y_test, pred)), 4),
            "precision": round(float(precision_score(y_test, pred, zero_division=0)), 4),
            "recall": round(float(recall_score(y_test, pred, zero_division=0)), 4),
            "f1": round(float(f1_score(y_test, pred, zero_division=0)), 4),
            "false_reject_rate": false_reject_rate,
            "test_size": int(len(y_test)),
            "confusion": {"tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp)},
        }

    _MODEL_DIR.mkdir(parents=True, exist_ok=True)
    # 先写临时文件再原子替换：进程中途被杀也不会留下损坏的模型文件
    tmp_path = _MODEL_PATH.with_suffix(".joblib.tmp")
    joblib.dump(model, tmp_path)
    os.replace(tmp_path, _MODEL_PATH)

    meta = {
        "trained_at": format_utc(utcnow()),
        "sample_total": len(X),
        "positive": int(sum(y)),
        "negative": int(len(y) - sum(y)),
        "dim": settings.lancedb_image_dim,
        "threshold": settings.quality_classifier_threshold,
        "metrics": metrics,
    }
    _META_PATH.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    # 训练后清空进程内缓存，保证本进程下次预测加载最新模型
    _drop_model_cache()
    return meta


async def train(db: AsyncSession) -> dict:
    """构建数据集并训练分类器，返回元数据（含指标）。"""
    if not vector_store.is_lancedb_available():
        return {"error": "lancedb 未安装，请先执行：pip install lancedb"}

    X, y, stats = await collect_samples(db)
    if len(set(y)) < 2 or len(X) < 10:
        return {"error": f"样本不足：共 {len(X)} 条含向量样本（正 {stats['positive_with_vector']} / 负 {stats['negative_with_vector']}），无法训练"}

    meta = await asyncio.to_thread(_train_sync, X, y)
    meta["dataset"] = stats
    return meta


def _drop_model_cache() -> None:
    """清空进程内模型缓存（训练 / 重置后调用）。"""
    global _model_cache
    with _model_lock:
        _model_cache["mtime"] = None
        _model_cache["model"] = None


def _load_model() -> object | None:
    """懒加载模型（按文件 mtime 失效重载，跨进程重训后自动生效，线程安全）。"""
    global _model_cache
    if not _MODEL_PATH.exists():
        return None
    mtime = _MODEL_PATH.stat().st_mtime
    with _model_lock:
        if _model_cache["model"] is not None and _model_cache["mtime"] == mtime:
            return _model_cache["model"]
        import joblib

        model = joblib.load(_MODEL_PATH)
        _model_cache["model"] = model
        _model_cache["mtime"] = mtime
        return model


def _predict_sync(vector: list[float]) -> tuple[bool, float] | None:
    """同步预测单条图像向量，返回 (是否垃圾, 垃圾置信度)；模型未训练返回 None。"""
    model = _load_model()
    if model is None:
        return None
    try:
        proba_good = float(model.predict_proba([vector])[0][1])
    except Exception as e:
        logger.warning(f"初筛器预测失败: {e}")
        return None
    proba_garbage = 1.0 - proba_good
    return proba_garbage >= settings.quality_classifier_threshold, round(proba_garbage, 4)


async def predict_vector(vector: list[float]) -> tuple[bool, float] | None:
    """对图像向量做负样本初筛，返回 (是否垃圾, 垃圾置信度)；未训练时返回 None。"""
    return await asyncio.to_thread(_predict_sync, vector)


def get_status() -> dict:
    """返回初筛器状态（是否已训练、指标、样本量、阈值）。"""
    trained = _MODEL_PATH.exists()
    meta: dict | None = None
    if _META_PATH.exists():
        try:
            meta = json.loads(_META_PATH.read_text(encoding="utf-8"))
        except Exception:
            meta = None
    return {
        "trained": trained,
        "model_path": str(_MODEL_PATH),
        "threshold": settings.quality_classifier_threshold,
        "meta": meta,
    }


def reset() -> dict:
    """删除已训练的模型与元数据，回滚到纯 VLM 审核（指标变差时使用）。"""
    _drop_model_cache()
    removed = []
    for p in (_MODEL_PATH, _META_PATH):
        try:
            if p.exists():
                p.unlink()
                removed.append(p.name)
        except Exception as exc:
            logger.debug("reset: 忽略异常（预期降级）：%s", exc)
            pass
    return {"reset": bool(removed), "removed": removed}
