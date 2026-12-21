"""难例评测基线评分脚本 ``backend/scripts/hard_eval_eval.py`` 的纯函数单测。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "hard_eval_eval.py"
_SPEC = importlib.util.spec_from_file_location("hard_eval_eval_under_test", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
hard_eval_eval = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(hard_eval_eval)


def test_binary_metrics_handles_zero_and_standard_counts():
    perfect = hard_eval_eval.binary_metrics([True, False, True], [True, False, True])
    assert perfect["precision"] == 1.0
    assert perfect["recall"] == 1.0
    assert perfect["f1"] == 1.0
    assert perfect["support"] == 2

    empty_pred = hard_eval_eval.binary_metrics([True, True], [False, False])
    assert empty_pred["precision"] == 0.0
    assert empty_pred["recall"] == 0.0
    assert empty_pred["fn"] == 2

    mixed = hard_eval_eval.binary_metrics([True, True, False], [True, False, True])
    assert mixed["tp"] == 1 and mixed["fp"] == 1 and mixed["fn"] == 1


def test_sock_pred_label_priority_and_fallback():
    assert (
        hard_eval_eval._sock_pred_label({"flags": {"over_black": True, "any_sock": True}})
        == hard_eval_eval.SOCK_BLACK_OVER
    )
    assert (
        hard_eval_eval._sock_pred_label({"flags": {"panty_black": True, "boot": True}})
        == hard_eval_eval.SOCK_BLACK_PANTY
    )
    assert (
        hard_eval_eval._sock_pred_label({"flags": {"any_sock": True}})
        == hard_eval_eval.SOCK_OTHER
    )
    assert (
        hard_eval_eval._sock_pred_label({"flags": {"boot": True}})
        == hard_eval_eval.SOCK_BOOT
    )
    assert hard_eval_eval._sock_pred_label({"flags": {}}) == hard_eval_eval.SOCK_NONE


def test_posture_pred_label_uses_aliases_and_squat_terms():
    def pred(raw: list[str], *, log_id: int | None = 1, tags: list[str] | None = None) -> str:
        meta = {
            "latest_log_id": log_id,
            "raw_leg_posture": raw,
            "leg_posture_tags_or_raw": tags or [],
        }
        return hard_eval_eval._posture_pred_label(meta)

    assert pred(["单膝交错侧蹲"]) == hard_eval_eval.POSTURE_SINGLE_SQUAT
    assert pred(["跷腿"]) == hard_eval_eval.POSTURE_ERLANG
    assert pred(["跪姿"]) == hard_eval_eval.POSTURE_OTHER_SQUAT
    assert pred(["4字腿"]) == hard_eval_eval.POSTURE_OTHER_SIT
    assert pred(["双腿交叉"]) == hard_eval_eval.POSTURE_STAND_OTHER
    assert pred([]) == hard_eval_eval.POSTURE_NONE
    # 无最新分析日志时回退标签
    assert (
        pred([], log_id=None, tags=["二郎腿"]) == hard_eval_eval.POSTURE_ERLANG
    )
