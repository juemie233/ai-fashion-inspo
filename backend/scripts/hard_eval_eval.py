"""难例评测集基线评分：读取人工金标与 gold-set source_meta 中的旧预测，输出 P/R/F1 与混淆矩阵。

只读评测目录，不写数据库、不修改标注文件；默认输出 JSON 到评测目录的
``baseline-report.json``。后续复测新 Prompt/新模型时，可复用同一套金标口径。

用法（项目根执行）::

    python backend/scripts/hard_eval_eval.py
    python backend/scripts/hard_eval_eval.py --eval-dir G:/fashion-inspo-storage/audit/hard-eval-20261221-202545
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

_BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.utils.leg_posture import (  # noqa: E402
    DYNAMIC_POSTURES,
    LEGACY_ALIASES,
    LYING_POSTURES,
    SITTING_POSTURES,
    SQUAT_KNEEL_POSTURES,
    STANDING_POSTURES,
)

SOCK_BLACK_OVER = "黑色过膝袜/大腿袜"
SOCK_BLACK_PANTY = "黑色连裤袜"
SOCK_LIGHT_OVER = "其他颜色过膝袜/大腿袜"
SOCK_BLACK_LONG = "黑色长筒袜（膝下）"
SOCK_OTHER = "其他袜类"
SOCK_BOOT = "长靴筒/靴子（不是袜子）"
SOCK_NONE = "光腿/无袜子"
SOCK_UNKNOWN = "不可见/不确定"

POSTURE_ERLANG = "二郎腿"
POSTURE_SINGLE_SQUAT = "单膝交错侧蹲"
POSTURE_OTHER_SQUAT = "其他蹲姿/跪姿"
POSTURE_OTHER_SIT = "其他坐姿"
POSTURE_STAND_OTHER = "站姿/动态/其他腿部姿态"
POSTURE_NONE = "无特殊腿部姿态/不可见"
POSTURE_UNKNOWN = "不确定"

_SQUAT_EXTRA = {"蹲姿", "跪姿", "跪坐", "单膝跪地", "膝盖跪地", "单膝着地", "蹲", "跪"}
_OTHER_LEG_CLASSES = STANDING_POSTURES | DYNAMIC_POSTURES | LYING_POSTURES


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="难例评测集基线评分（只读）")
    parser.add_argument(
        "--eval-dir",
        type=Path,
        default=None,
        help="评测目录（默认取 STORAGE_ROOT/audit 下最新 hard-eval-*）",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="JSON 输出路径（默认 <eval-dir>/baseline-report.json）",
    )
    return parser.parse_args()


def _latest_eval_dir() -> Path:
    base = Path(settings.storage_root) / "audit"
    candidates = sorted(
        path
        for path in base.glob("hard-eval-*")
        if (path / "gold-set-sock.json").is_file()
        and (path / "gold-set-posture.json").is_file()
    )
    if not candidates:
        raise SystemExit("未找到难例评测目录，请先运行 backend/scripts/hard_eval_set.py")
    return candidates[-1]


def _load_gold(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    for record in data.get("records", []):
        human = record.get("human") or {}
        if not human.get("label"):
            raise SystemExit(
                f"{path.name} 中 gold_no={record.get('gold_no')} 尚未人工标注，"
                "请先导入 human-labels JSON"
            )
    return data


def binary_metrics(y_true: list[bool], y_pred: list[bool]) -> dict[str, Any]:
    """二分类指标（正类为 True）；无预测正例时 precision=0，避免除零。"""
    tp = sum(1 for t, p in zip(y_true, y_pred, strict=True) if t and p)
    fp = sum(1 for t, p in zip(y_true, y_pred, strict=True) if not t and p)
    fn = sum(1 for t, p in zip(y_true, y_pred, strict=True) if t and not p)
    tn = sum(1 for t, p in zip(y_true, y_pred, strict=True) if not t and not p)
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {
        "support": tp + fn,
        "predicted_positive": tp + fp,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
    }


def _sock_pred_label(meta: dict[str, Any]) -> str:
    flags = meta.get("flags") or {}
    if flags.get("over_black"):
        return SOCK_BLACK_OVER
    if flags.get("panty_black"):
        return SOCK_BLACK_PANTY
    if flags.get("over_light"):
        return SOCK_LIGHT_OVER
    if flags.get("long_black"):
        return SOCK_BLACK_LONG
    if flags.get("any_sock"):
        return SOCK_OTHER
    if flags.get("boot"):
        return SOCK_BOOT
    return SOCK_NONE


def _posture_raw_terms(meta: dict[str, Any]) -> list[str]:
    # 最新分析日志存在时以其 leg_posture 输出为模型预测；无日志（极少）才回退标签。
    if meta.get("latest_log_id") is not None:
        raw = meta.get("raw_leg_posture") or []
        return [str(item) for item in raw if item]
    return [str(item) for item in (meta.get("leg_posture_tags_or_raw") or []) if item]


def _posture_pred_label(meta: dict[str, Any]) -> str:
    terms = []
    for item in _posture_raw_terms(meta):
        terms.append(LEGACY_ALIASES.get(item, item))
    if POSTURE_SINGLE_SQUAT in terms:
        return POSTURE_SINGLE_SQUAT
    if POSTURE_ERLANG in terms:
        return POSTURE_ERLANG
    if any(term in SQUAT_KNEEL_POSTURES or term in _SQUAT_EXTRA for term in terms):
        return POSTURE_OTHER_SQUAT
    if any(term in SITTING_POSTURES for term in terms):
        return POSTURE_OTHER_SIT
    if any(term in _OTHER_LEG_CLASSES for term in terms):
        return POSTURE_STAND_OTHER
    if terms:
        return POSTURE_STAND_OTHER
    return POSTURE_NONE


def _confusion(
    pairs: list[tuple[str, str]], row_labels: list[str], col_labels: list[str]
) -> dict[str, dict[str, int]]:
    matrix = {row: {col: 0 for col in col_labels} for row in row_labels}
    for gold, pred in pairs:
        if gold not in matrix:
            matrix[gold] = {col: 0 for col in col_labels}
        if pred not in matrix[gold]:
            matrix[gold][pred] = 0
        matrix[gold][pred] += 1
    return matrix


def score_sock(gold: dict[str, Any]) -> dict[str, Any]:
    records = gold["records"]
    labels = [str(item["value"]) for item in gold["labels"]]
    gold_labels = [r["human"]["label"] for r in records]
    pred_labels = [_sock_pred_label(r["source_meta"]) for r in records]
    pairs = list(zip(gold_labels, pred_labels, strict=True))
    flags = [r["source_meta"].get("flags") or {} for r in records]

    def pred_flag(name: str) -> list[bool]:
        return [bool(f.get(name)) for f in flags]

    def gold_is(*names: str) -> list[bool]:
        return [g in names for g in gold_labels]

    over_true = gold_is(SOCK_BLACK_OVER)
    panty_true = gold_is(SOCK_BLACK_PANTY)
    light_true = gold_is(SOCK_LIGHT_OVER)
    long_true = gold_is(SOCK_BLACK_LONG)
    any_sock_true = [
        g
        in {
            SOCK_BLACK_OVER,
            SOCK_BLACK_PANTY,
            SOCK_LIGHT_OVER,
            SOCK_BLACK_LONG,
            SOCK_OTHER,
        }
        for g in gold_labels
    ]
    # 靴筒难例：人类没标「长靴筒」时，列出该层实际金标分布与模型预测袜类情况
    boot_rows = [
        r
        for r in records
        if r.get("stratum_do_not_show_reviewer") == "boot_shaft_risk"
    ]
    boot_summary = {
        "count": len(boot_rows),
        "gold_labels": dict(Counter(r["human"]["label"] for r in boot_rows)),
        "predicted_sock_count": sum(
            1 for r in boot_rows if (r["source_meta"].get("flags") or {}).get("any_sock")
        ),
    }
    return {
        "task": "sock",
        "total": len(records),
        "gold_distribution": dict(Counter(gold_labels)),
        "prediction_source": "gold-set source_meta.flags（最新分析日志 + 当前标签，旧预测基线）",
        "binary": {
            "黑色过膝袜/大腿袜": binary_metrics(over_true, pred_flag("over_black")),
            "黑色连裤袜": binary_metrics(panty_true, pred_flag("panty_black")),
            "其他颜色过膝袜/大腿袜": binary_metrics(
                light_true, pred_flag("over_light")
            ),
            "黑色长筒袜（膝下）": binary_metrics(long_true, pred_flag("long_black")),
            "任何袜类": binary_metrics(any_sock_true, pred_flag("any_sock")),
        },
        "confusion": _confusion(pairs, labels, labels),
        "boot_shaft_risk": boot_summary,
        "excluded_unknown": {
            "label": SOCK_UNKNOWN,
            "count": sum(1 for g in gold_labels if g == SOCK_UNKNOWN),
        },
    }


def score_posture(gold: dict[str, Any]) -> dict[str, Any]:
    records = gold["records"]
    labels = [str(item["value"]) for item in gold["labels"]]
    gold_labels = [r["human"]["label"] for r in records]
    pred_labels = [_posture_pred_label(r["source_meta"]) for r in records]
    pairs = list(zip(gold_labels, pred_labels, strict=True))
    erlang_true = [g == POSTURE_ERLANG for g in gold_labels]
    erlang_pred = [p == POSTURE_ERLANG for p in pred_labels]
    single_true = [g == POSTURE_SINGLE_SQUAT for g in gold_labels]
    single_pred = [p == POSTURE_SINGLE_SQUAT for p in pred_labels]

    single_to_erlang = [
        r["gold_id"]
        for r in records
        if r["human"]["label"] == POSTURE_SINGLE_SQUAT
        and _posture_pred_label(r["source_meta"]) == POSTURE_ERLANG
    ]
    erlang_to_single = [
        r["gold_id"]
        for r in records
        if r["human"]["label"] == POSTURE_ERLANG
        and _posture_pred_label(r["source_meta"]) == POSTURE_SINGLE_SQUAT
    ]
    false_leg_on_no_posture = [
        r["gold_id"]
        for r in records
        if r["human"]["label"] in {POSTURE_NONE, POSTURE_UNKNOWN}
        and _posture_pred_label(r["source_meta"]) != POSTURE_NONE
    ]
    by_stratum = {}
    for stratum in sorted({r.get("stratum_do_not_show_reviewer") for r in records}):
        subset = [
            r for r in records if r.get("stratum_do_not_show_reviewer") == stratum
        ]
        by_stratum[stratum] = {
            "count": len(subset),
            "gold_labels": dict(Counter(r["human"]["label"] for r in subset)),
        }
    return {
        "task": "posture",
        "total": len(records),
        "gold_distribution": dict(Counter(gold_labels)),
        "prediction_source": "gold-set source_meta.raw_leg_posture（最新分析日志输出，旧预测基线；无日志时回退标签）",
        "binary": {
            POSTURE_ERLANG: binary_metrics(erlang_true, erlang_pred),
            POSTURE_SINGLE_SQUAT: binary_metrics(single_true, single_pred),
        },
        "confusion": _confusion(pairs, labels, labels),
        "confusion_watch": {
            "gold_单膝交错侧蹲_pred_二郎腿": single_to_erlang,
            "gold_二郎腿_pred_单膝交错侧蹲": erlang_to_single,
            "gold_无特殊或不确定_pred_有腿部姿态": false_leg_on_no_posture,
        },
        "by_stratum": by_stratum,
        "excluded_unknown": {
            "label": POSTURE_UNKNOWN,
            "count": sum(1 for g in gold_labels if g == POSTURE_UNKNOWN),
        },
    }


def main() -> int:
    args = parse_args()
    eval_dir = args.eval_dir or _latest_eval_dir()
    sock_gold = _load_gold(eval_dir / "gold-set-sock.json")
    posture_gold = _load_gold(eval_dir / "gold-set-posture.json")
    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "eval_dir": str(eval_dir),
        "sock": score_sock(sock_gold),
        "posture": score_posture(posture_gold),
    }
    out = args.out or eval_dir / "baseline-report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
