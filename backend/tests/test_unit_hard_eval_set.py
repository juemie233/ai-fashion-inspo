"""难例评测集构建脚本 ``backend/scripts/hard_eval_set.py`` 的纯函数单测。

覆盖：最新日志解析、袜类/姿态分层特征判定、分层配额缩放。
不读写真实数据库/存储，不触碰真实标注数据。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "hard_eval_set.py"
_SPEC = importlib.util.spec_from_file_location("hard_eval_set_under_test", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
hard_eval = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(hard_eval)


def _row(
    *,
    item_tags: list[str] | None = None,
    attrs: list[str] | None = None,
    leg_tags: list[str] | None = None,
    raw: str = "",
) -> dict:
    parsed = hard_eval._parse_raw_output(raw)
    row = {
        "id": "x",
        "item_tags": item_tags or [],
        "attrs": set(attrs or []) | parsed["attributes"],
        "leg_posture_all": set(leg_tags or []) | parsed["leg_posture"],
        "raw_items": parsed["items"],
        "raw_leg": parsed["leg_posture"],
        "body_raw": parsed["body_posture"],
        "raw_attrs": parsed["attributes"],
    }
    row["sock_flags"] = hard_eval._sock_flags(row)
    row["posture_flags"] = hard_eval._posture_flags(row)
    return row


def test_parse_raw_output_extracts_items_and_posture_fields():
    raw = (
        '[帧 1] {"items": [{"type": "黑色过膝袜", "color": "黑色", "features": []}, '
        '{"type": "白色衬衫", "color": "白色"}], '
        '"leg_posture": ["单膝交错侧蹲"], "body_posture": "蹲姿", '
        '"attributes": ["全身", "站姿"]}'
    )
    parsed = hard_eval._parse_raw_output(raw)
    assert parsed["items"] == [("黑色过膝袜", "黑色"), ("白色衬衫", "白色")]
    assert parsed["leg_posture"] == {"单膝交错侧蹲"}
    assert parsed["body_posture"] == {"蹲姿"}
    assert parsed["attributes"] == {"全身", "站姿"}


def test_sock_flags_classify_hosiery_boot_and_occlusion():
    over = hard_eval._sock_flags(_row(item_tags=["黑色过膝袜"]))
    assert over["over_black"] is True
    assert over["panty_black"] is False

    panty = hard_eval._sock_flags(_row(item_tags=["黑色连裤袜"]))
    assert panty["panty_black"] is True
    assert panty["over_black"] is False

    light = hard_eval._sock_flags(_row(item_tags=["白色过膝袜"]))
    assert light["over_light"] is True
    assert light["over_black"] is False

    boot = hard_eval._sock_flags(
        _row(
            item_tags=["黑色过膝靴", "黑色过膝袜"],
            raw='{"items":[{"type":"黑色过膝靴","color":"黑色"}]}',
        )
    )
    assert boot["boot"] is True
    assert boot["over_black"] is True

    occluded = hard_eval._sock_flags(
        _row(item_tags=["黑色过膝袜"], attrs=["半身", "坐姿"])
    )
    assert occluded["occluded"] is True
    assert occluded["partial"] is True

    long_black = hard_eval._sock_flags(_row(item_tags=["黑色长筒袜"]))
    assert long_black["long_black"] is True
    assert long_black["over_black"] is False


def test_posture_flags_distinguish_squat_and_sitting():
    squat = hard_eval._posture_flags(
        _row(
            leg_tags=["单膝交错侧蹲"],
            attrs=["全身"],
            raw='{"body_posture":"蹲姿","leg_posture":["单膝交错侧蹲"]}',
        )
    )
    assert squat["single"] is True
    assert squat["squat_ctx"] is True
    assert squat["erlang"] is False

    sitting = hard_eval._posture_flags(
        _row(
            leg_tags=["二郎腿"],
            attrs=["坐姿"],
            raw='{"body_posture":"坐姿","leg_posture":["二郎腿"]}',
        )
    )
    assert sitting["erlang"] is True
    assert sitting["sitting_ctx"] is True
    assert sitting["squat_ctx"] is False

    conflict = hard_eval._posture_flags(
        _row(
            leg_tags=["二郎腿"],
            attrs=["坐姿", "跪姿"],
        )
    )
    assert conflict["erlang"] is True
    assert conflict["squat_ctx"] is True


def test_allocate_quotas_scales_to_limit_and_keeps_predicates():
    strata = [
        ("a", 10, lambda _f: True),
        ("b", 20, lambda _f: True),
        ("c", 30, lambda _f: True),
    ]
    quotas = hard_eval._allocate_quotas(strata, 12)
    assert sum(quota for _name, quota, _pred in quotas) == 12
    assert [name for name, _quota, _pred in quotas] == ["a", "b", "c"]
    assert hard_eval._allocate_quotas(strata, 0) == []
