"""构造小规模难例评测集（袜类 + 腿部姿态），只读数据库/图片，不修改任何标签。

背景：2026-12-21 方案确定先建立小规模人工金标评测集，再决定是否继续接
YOLOv-Pose 或更大模型。评测集分两个任务：

- 袜类（默认 120 张）：分层抽样黑色过膝袜/大腿袜、黑色连裤袜、其他颜色
  过膝袜、长靴筒、蹲坐/裙摆遮挡、半身/七分可见性难例；
- 腿部姿态（默认 180 张）：分层抽样单膝交错侧蹲、二郎腿、蹲/跪上下文、
  坐姿上下文、其他腿部姿态、半身预测与无腿部姿态对照。

输出目录默认写到 ``STORAGE_ROOT/audit/hard-eval-<时间戳>``（storage 运行时
数据，不入库），包含：
- ``gold-set-sock.json`` / ``gold-set-posture.json``：金标模板（human 为空，
  并保留 source_meta 供后续分析；标注页不会展示预测/分层信息）；
- ``annotations-sock.csv`` / ``annotations-posture.csv``：人工填写表；
- ``annotate-sock.html`` / ``annotate-posture.html``：点击式标注页
  （支持本地 localStorage、键盘 1..N、导出 JSON/CSV）；
- ``contact-sheets/``：不显示任何已有标签的联系人表；
- ``summary.json``：分层池大小、实际抽样数与产物路径。

用法（项目根执行）::

    python backend/scripts/hard_eval_set.py
    python backend/scripts/hard_eval_set.py --sock-limit 120 --posture-limit 180 --seed 20261221
    python backend/scripts/hard_eval_set.py --output G:/fashion-inspo-storage/audit/hard-eval-demo
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

_BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND_DIR))

from app.config import settings  # noqa: E402

FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)
SHEET_COLS = 4
SHEET_ROWS = 5
CELL_W = 320
CELL_H = 420

SOCK_LABELS: list[dict[str, str]] = [
    {
        "key": "1",
        "value": "黑色连裤袜",
        "desc": "黑色连体丝袜/裤袜，包裹到腰/裆部一体，无独立过膝袜口",
    },
    {
        "key": "2",
        "value": "黑色过膝袜/大腿袜",
        "desc": "黑色分体袜，膝上/大腿有独立袜口，袜口上方可见裸露大腿",
    },
    {
        "key": "3",
        "value": "其他颜色过膝袜/大腿袜",
        "desc": "白/灰/肉色/粉色等非黑色过膝袜或大腿袜",
    },
    {
        "key": "4",
        "value": "黑色长筒袜（膝下）",
        "desc": "黑色长筒袜袜口在膝下（不是过膝袜/大腿袜）",
    },
    {
        "key": "5",
        "value": "其他袜类",
        "desc": "白色/肉色连裤袜，中筒袜、短袜、堆堆袜、吊带袜等其它袜类",
    },
    {
        "key": "6",
        "value": "长靴筒/靴子（不是袜子）",
        "desc": "图中腿部被长靴/过膝靴/骑士靴覆盖，靴筒不是袜子",
    },
    {
        "key": "7",
        "value": "光腿/无袜子",
        "desc": "腿部裸露或无袜类",
    },
    {
        "key": "8",
        "value": "不可见/不确定",
        "desc": "半身/遮挡/模糊导致无法判断袜类",
    },
]

POSTURE_LABELS: list[dict[str, str]] = [
    {
        "key": "1",
        "value": "二郎腿",
        "desc": "坐姿（臀部有坐具/台阶支撑），一条腿的小腿/脚踝叠在另一条腿的大腿或膝盖上",
    },
    {
        "key": "2",
        "value": "单膝交错侧蹲",
        "desc": "蹲/跪姿（臀部无坐具支撑），前腿屈膝踩地且前膝抬起，后腿折叠/后膝着地，两腿交错",
    },
    {
        "key": "3",
        "value": "其他蹲姿/跪姿",
        "desc": "除单膝交错侧蹲外的蹲/跪/半跪/W坐/弓步蹲等",
    },
    {
        "key": "4",
        "value": "其他坐姿",
        "desc": "坐姿但不是二郎腿（如脚踝叠腿、盘腿、双腿并拢坐、普通坐姿等）",
    },
    {
        "key": "5",
        "value": "站姿/动态/其他腿部姿态",
        "desc": "站姿、动态姿态，或其他明确腿部姿态（交叉腿/抬腿/踮脚等）",
    },
    {
        "key": "6",
        "value": "无特殊腿部姿态/不可见",
        "desc": "普通站坐、无特别腿部姿态，或半身/腿部不可见",
    },
    {
        "key": "7",
        "value": "不确定",
        "desc": "画面模糊/遮挡/多图拼贴导致无法判断",
    },
]

SOCK_STRATA: list[tuple[str, int, Any]] = [
    (
        "black_overknee_occluded",
        10,
        lambda f: f["over_black"] and f["occluded"],
    ),
    (
        "boot_shaft_risk",
        25,
        lambda f: f["boot"]
        and (f["over_black"] or f["over_light"] or f["panty_black"] or f["any_sock"]),
    ),
    ("black_overknee", 20, lambda f: f["over_black"]),
    ("black_pantyhose", 20, lambda f: f["panty_black"]),
    ("light_overknee", 15, lambda f: f["over_light"]),
    ("black_long_sock", 10, lambda f: f["long_black"]),
    (
        "occluded_pose_other",
        10,
        lambda f: f["any_sock"] and f["occluded"],
    ),
    (
        "partial_visibility",
        10,
        lambda f: f["any_sock"] and f["partial"],
    ),
]

POSTURE_STRATA: list[tuple[str, int, Any]] = [
    ("pred_single_knee_squat", 15, lambda f: f["single"]),
    (
        "erlang_squat_conflict",
        5,
        lambda f: f["erlang"] and f["squat_ctx"],
    ),
    ("pred_erlang_leg", 40, lambda f: f["erlang"]),
    (
        "squat_kneel_context",
        40,
        lambda f: f["squat_ctx"] and not f["erlang"] and not f["single"],
    ),
    (
        "sitting_context",
        25,
        lambda f: f["sitting_ctx"]
        and not f["erlang"]
        and not f["single"]
        and not f["squat_ctx"],
    ),
    (
        "other_leg_posture",
        25,
        lambda f: f["any_leg"]
        and not f["erlang"]
        and not f["single"]
        and not f["squat_ctx"],
    ),
    (
        "half_body_leg_pred",
        15,
        lambda f: f["any_leg"] and f["half"],
    ),
    (
        "control_sitting_no_leg",
        15,
        lambda f: f["sitting_ctx"] and not f["any_leg"],
    ),
]

SQUAT_TERMS = {
    "蹲姿",
    "跪姿",
    "单膝交错侧蹲",
    "前后错位蹲",
    "并腿全蹲",
    "分腿宽蹲",
    "单膝点地半跪",
    "双膝正跪",
    "双膝侧跪",
    "W坐",
    "抱膝蹲",
    "弓步蹲",
    "单膝跪地",
    "单膝着地",
    "跪坐",
    "膝盖跪地",
}
OVERKNEE_TERMS = ("过膝袜", "大腿袜", "过膝长筒袜")
_ITEM_OBJ_RE = re.compile(r"\{[^{}]*\}")
_LEG_RE = re.compile(r'"leg_posture"\s*:\s*\[(.*?)\]', re.S | re.I)
_BODY_RE = re.compile(r'"body_posture"\s*:\s*"([^"]*)"', re.I)
_ATTR_RE = re.compile(r'"attributes"\s*:\s*\[(.*?)\]', re.S | re.I)
_QUOTED_RE = re.compile(r'"([^"]+)"')


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="构造袜类 + 腿部姿态小规模难例评测集（只读）")
    parser.add_argument("--sock-limit", type=int, default=120, help="袜类评测集目标数量")
    parser.add_argument(
        "--posture-limit", type=int, default=180, help="腿部姿态评测集目标数量"
    )
    parser.add_argument("--seed", type=int, default=20261221, help="随机抽样种子")
    parser.add_argument("--output", type=Path, default=None, help="输出目录（默认 storage/audit/hard-eval-<时间>）")
    parser.add_argument(
        "--skip-contact-sheets",
        action="store_true",
        help="跳过联系人表图片生成（仅生成 JSON/CSV/HTML）",
    )
    return parser.parse_args()


def _font(size: int):
    for candidate in FONT_CANDIDATES:
        path = Path(candidate)
        if not path.is_file():
            continue
        try:
            return ImageFont.truetype(str(path), size)
        except OSError:
            continue
    return ImageFont.load_default()


def _parse_raw_output(raw: str) -> dict[str, Any]:
    """从最新分析日志提取 item(type/color)、leg_posture、body_posture、attributes。"""
    items: list[tuple[str, str]] = []
    for match in _ITEM_OBJ_RE.finditer(raw or ""):
        block = match.group(0)
        if '"type"' not in block:
            continue
        try:
            obj = json.loads(block)
        except Exception:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("type"), str):
            items.append(
                (
                    obj["type"].strip(),
                    str(obj.get("color") or "").strip(),
                )
            )
    legs: set[str] = set()
    for match in _LEG_RE.finditer(raw or ""):
        legs.update(_QUOTED_RE.findall(match.group(1)))
    body = set(_BODY_RE.findall(raw or ""))
    attrs: set[str] = set()
    for match in _ATTR_RE.finditer(raw or ""):
        attrs.update(_QUOTED_RE.findall(match.group(1)))
    return {"items": items, "leg_posture": legs, "body_posture": body, "attributes": attrs}


def _is_overknee(name: str) -> bool:
    return any(term in name for term in OVERKNEE_TERMS)


def _is_pantyhose(name: str) -> bool:
    return "连裤" in name


def _is_long_sock(name: str) -> bool:
    return "长筒袜" in name and "过膝" not in name and "连裤" not in name


def _sock_flags(row: dict[str, Any]) -> dict[str, bool]:
    sock_names: list[tuple[str, bool]] = []
    for name in row["item_tags"]:
        if "袜" in name or name.endswith("丝袜"):
            sock_names.append((name, "黑" in name))
    for typ, color in row["raw_items"]:
        if "袜" in typ or typ.endswith("丝袜"):
            sock_names.append((typ, "黑" in typ or "黑" in color))
    boot = any("靴" in name for name in row["item_tags"]) or any(
        "靴" in typ for typ, _color in row["raw_items"]
    )
    attrs = set(row["attrs"])
    leg_all = set(row["leg_posture_all"])
    occluded = (
        bool(attrs & {"坐姿", "半身", "七分", "蹲姿", "跪姿"})
        or bool(row["body_raw"] & {"坐姿", "蹲姿", "跪姿"})
        or bool(leg_all & SQUAT_TERMS)
    )
    return {
        "any_sock": bool(sock_names),
        "over_black": any(_is_overknee(name) and black for name, black in sock_names),
        "over_light": any(_is_overknee(name) and not black for name, black in sock_names),
        "panty_black": any(_is_pantyhose(name) and black for name, black in sock_names),
        "long_black": any(_is_long_sock(name) and black for name, black in sock_names),
        "boot": boot,
        "occluded": occluded,
        "partial": bool(attrs & {"半身", "七分"}),
    }


def _posture_flags(row: dict[str, Any]) -> dict[str, bool]:
    leg_all = set(row["leg_posture_all"])
    attrs = set(row["attrs"])
    body = set(row["body_raw"])
    single = "单膝交错侧蹲" in leg_all
    erlang = "二郎腿" in leg_all
    squat_ctx = (
        bool(body & {"蹲姿", "跪姿"})
        or bool(leg_all & SQUAT_TERMS)
        or bool(attrs & {"蹲姿", "跪姿"})
    )
    sitting_ctx = "坐姿" in attrs or "坐姿" in body
    return {
        "single": single,
        "erlang": erlang,
        "squat_ctx": squat_ctx,
        "sitting_ctx": sitting_ctx,
        "any_leg": bool(leg_all),
        "half": bool(attrs & {"半身", "七分"}),
    }


def _load_rows(root: Path) -> list[dict[str, Any]]:
    db_path = Path(settings.db_file_path)
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        image_map: dict[str, dict[str, Any]] = {}
        for iid, file_path, thumbnail_path in con.execute(
            """
            SELECT id, file_path, thumbnail_path
              FROM inspirations
             WHERE deleted_at IS NULL AND media_type='image'
            """
        ):
            file_ok = bool(file_path) and (root / file_path).is_file()
            thumb_ok = bool(thumbnail_path) and (root / thumbnail_path).is_file()
            if not file_ok and not thumb_ok:
                continue
            display_path = file_path if file_ok else thumbnail_path
            sheet_path = thumbnail_path if thumb_ok else file_path
            image_map[iid] = {
                "id": iid,
                "file_path": file_path,
                "thumbnail_path": thumbnail_path,
                "display_path": display_path,
                "sheet_path": sheet_path,
                "item_tags": [],
                "attrs": set(),
                "leg_posture_all": set(),
                "raw_items": [],
                "raw_leg": set(),
                "body_raw": set(),
                "raw_attrs": set(),
                "latest_log_id": None,
                "prompt_version": None,
            }

        tag_rows = con.execute(
            """
            SELECT it.inspiration_id, t.category, t.name
              FROM inspiration_tags it
              JOIN tags t ON t.id = it.tag_id
              JOIN inspirations i ON i.id = it.inspiration_id
             WHERE i.deleted_at IS NULL AND i.media_type='image'
               AND t.category IN ('item_type', 'attribute', 'leg_posture')
            """
        )
        for iid, category, name in tag_rows:
            row = image_map.get(iid)
            if row is None:
                continue
            if category == "item_type":
                row["item_tags"].append(name)
            elif category == "attribute":
                row["attrs"].add(name)
            else:
                row["leg_posture_all"].add(name)

        raw_rows = con.execute(
            """
            SELECT l.inspiration_id, l.id, l.prompt_version, l.raw_response
              FROM ai_analysis_log l
              JOIN (
                    SELECT inspiration_id, MAX(id) AS mid
                      FROM ai_analysis_log
                     WHERE log_type='analysis'
                       AND error IS NULL
                       AND raw_response IS NOT NULL
                       AND raw_response != ''
                     GROUP BY inspiration_id
              ) latest ON latest.mid = l.id
            """
        )
        for iid, log_id, prompt_version, raw in raw_rows:
            row = image_map.get(iid)
            if row is None:
                continue
            parsed = _parse_raw_output(raw or "")
            row["latest_log_id"] = log_id
            row["prompt_version"] = prompt_version
            row["raw_items"] = parsed["items"]
            row["raw_leg"] = parsed["leg_posture"]
            row["body_raw"] = parsed["body_posture"]
            row["raw_attrs"] = parsed["attributes"]
    finally:
        con.close()

    rows: list[dict[str, Any]] = []
    for row in image_map.values():
        row["item_tags"] = sorted(set(row["item_tags"]))
        row["attrs"] = set(row["attrs"]) | set(row["raw_attrs"])
        row["leg_posture_all"] = set(row["leg_posture_all"]) | set(row["raw_leg"])
        row["sock_flags"] = _sock_flags(row)
        row["posture_flags"] = _posture_flags(row)
        rows.append(row)
    return rows


def _allocate_quotas(
    strata: list[tuple[str, int, Any]], limit: int
) -> list[tuple[str, int, Any]]:
    """按目标数量等比调整分层配额；默认配额总和等于目标数量时不改变。"""
    total = sum(quota for _name, quota, _pred in strata)
    if limit <= 0 or not strata:
        return []
    if limit == total:
        return strata
    if limit < len(strata):
        return strata[:limit]
    raw = []
    for name, quota, pred in strata:
        raw.append([name, max(1, quota * limit // total), pred])
    diff = limit - sum(item[1] for item in raw)
    index = 0
    while diff != 0 and raw:
        item = raw[index % len(raw)]
        if diff > 0:
            item[1] += 1
            diff -= 1
        elif item[1] > 1:
            item[1] -= 1
            diff += 1
        index += 1
        if index > len(raw) * abs(diff) * 10 + 100:
            break
    return [(name, quota, pred) for name, quota, pred in raw]


def _select_stratified(
    rows: list[dict[str, Any]],
    strata: list[tuple[str, int, Any]],
    *,
    limit: int,
    seed: int,
    used_ids: set[str],
    flags_key: str,
    fallback_predicate: Any,
    prefix: str,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, int]], dict[str, int]]:
    """按分层顺序抽样；池不足时从兜底池补齐，返回选中记录与统计。"""
    rng = random.Random(seed)
    quotas = _allocate_quotas(strata, limit)
    selected: list[dict[str, Any]] = []
    picked_ids: set[str] = set()
    stats: dict[str, dict[str, int]] = {}
    for name, quota, predicate in quotas:
        pool = [
            row
            for row in rows
            if row["id"] not in used_ids
            and row["id"] not in picked_ids
            and predicate(row[flags_key])
        ]
        take = min(quota, len(pool))
        chosen = rng.sample(pool, take) if take > 0 else []
        stats[name] = {"quota": quota, "pool": len(pool), "selected": take}
        for row in chosen:
            picked_ids.add(row["id"])
            selected.append({"row": row, "stratum": name})
    shortfall = limit - len(selected)
    if shortfall > 0:
        pool = [
            row
            for row in rows
            if row["id"] not in used_ids
            and row["id"] not in picked_ids
            and fallback_predicate(row[flags_key])
        ]
        rng.shuffle(pool)
        chosen = pool[:shortfall]
        stats["fallback_fill"] = {
            "quota": shortfall,
            "pool": len(pool),
            "selected": len(chosen),
        }
        for row in chosen:
            picked_ids.add(row["id"])
            selected.append({"row": row, "stratum": "fallback_fill"})
    selected = selected[:limit]
    if len(selected) < limit:
        stats["shortfall"] = {
            "wanted": limit,
            "actual": len(selected),
            "missing": limit - len(selected),
        }
    # 打乱展示顺序，避免同层样本连续出现；gold_no 按最终顺序编号
    rng.shuffle(selected)
    for index, item in enumerate(selected, start=1):
        item["gold_no"] = index
        item["gold_id"] = f"{prefix}-{index:03d}"
    return selected, stats, {"wanted": limit, "actual": len(selected)}


def _build_task_records(
    selected: list[dict[str, Any]],
    *,
    task: str,
    label_meta: list[dict[str, str]],
    root: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    records: list[dict[str, Any]] = []
    for item in selected:
        row = item["row"]
        flags = row["sock_flags"] if task == "sock" else row["posture_flags"]
        records.append(
            {
                "gold_no": item["gold_no"],
                "gold_id": item["gold_id"],
                "task": task,
                "inspiration_id": row["id"],
                "file_path": row["file_path"],
                "thumbnail_path": row["thumbnail_path"],
                "display_path": row["display_path"],
                "sheet_path": row["sheet_path"],
                "stratum_do_not_show_reviewer": item["stratum"],
                "source_meta": {
                    "item_tags": row["item_tags"],
                    "attributes": sorted(row["attrs"]),
                    "leg_posture_tags_or_raw": sorted(row["leg_posture_all"]),
                    "raw_items": [
                        {"type": typ, "color": color} for typ, color in row["raw_items"][:20]
                    ],
                    "raw_leg_posture": sorted(row["raw_leg"]),
                    "raw_body_posture": sorted(row["body_raw"]),
                    "latest_log_id": row["latest_log_id"],
                    "latest_prompt_version": row["prompt_version"],
                    "flags": flags,
                },
                "human": {"label": "", "notes": ""},
            }
        )
    gold = {
        "schema_version": 1,
        "task": task,
        "title": "袜类难例标注" if task == "sock" else "腿部姿态难例标注",
        "labels": label_meta,
        "records": records,
    }
    return gold, records


def _draw_sheet(
    records: list[dict[str, Any]],
    sheet_no: int,
    out_dir: Path,
    *,
    title: str,
    root: Path,
) -> Path:
    sheet = Image.new("RGB", (SHEET_COLS * CELL_W, SHEET_ROWS * CELL_H), "white")
    draw = ImageDraw.Draw(sheet)
    head_font = _font(17)
    small = _font(14)
    for index, record in enumerate(records):
        col = index % SHEET_COLS
        line = index // SHEET_COLS
        x = col * CELL_W
        y = line * CELL_H
        source = root / (record["sheet_path"] or record["display_path"])
        try:
            with Image.open(source) as image:
                image = ImageOps.exif_transpose(image).convert("RGB")
                image = ImageOps.contain(image, (CELL_W - 12, CELL_H - 42))
        except OSError:
            image = Image.new("RGB", (CELL_W - 12, CELL_H - 42), "#ddd")
        sheet.paste(image, (x + (CELL_W - image.width) // 2, y + 4))
        draw.multiline_text(
            (x + 6, y + CELL_H - 32),
            f"#{record['gold_no']:03d} / {record['gold_id']}",
            font=small,
            fill="black",
        )
        draw.rectangle((x, y, x + CELL_W - 1, y + CELL_H - 1), outline="#ccc")
    draw.text((8, 4), f"{title} / sheet {sheet_no:02d}", font=head_font, fill="black")
    out = out_dir / f"sheet-{sheet_no:02d}.jpg"
    sheet.save(out, quality=88)
    return out


_HTML_TEMPLATE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root { color-scheme: light; --bg:#f6f4ef; --card:#fffdf8; --ink:#2b2b2b; --muted:#7b7468; --line:#e6e0d4; --green:#2f6b4f; --red:#a8423a; }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--ink); font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif; }
  header { display:flex; align-items:center; gap:16px; padding:14px 22px; border-bottom:1px solid var(--line); background:var(--card); position:sticky; top:0; z-index:2; flex-wrap:wrap; }
  header h1 { font-size:16px; margin:0; letter-spacing:.02em; }
  header .sub { color:var(--muted); font-size:12px; }
  main { max-width:1280px; margin:0 auto; padding:18px 22px 32px; display:grid; grid-template-columns:minmax(0,1fr) 340px; gap:18px; }
  @media (max-width:960px){ main{grid-template-columns:1fr;} }
  .stage { background:var(--card); border:1px solid var(--line); border-radius:14px; overflow:hidden; }
  .bar { display:flex; align-items:center; gap:12px; padding:10px 14px; border-bottom:1px solid var(--line); font-size:13px; color:var(--muted); flex-wrap:wrap; }
  .bar strong { color:var(--ink); font-size:16px; }
  .progress { flex:1; min-width:120px; height:8px; background:#e8e2d6; border-radius:99px; overflow:hidden; }
  .progress > i { display:block; height:100%; width:0; background:var(--green); transition:width .2s; }
  .photo-wrap { display:flex; align-items:center; justify-content:center; min-height:420px; background:#ece8df; padding:10px; }
  #photo { max-width:100%; max-height:72vh; object-fit:contain; display:block; }
  .toolbar { display:flex; flex-wrap:wrap; align-items:center; gap:8px; padding:12px 14px; border-top:1px solid var(--line); }
  button { border:1px solid var(--line); background:#fff; color:var(--ink); border-radius:9px; padding:9px 14px; font:inherit; cursor:pointer; }
  button:hover { background:#f3efe7; }
  button.primary { color:#fff; background:var(--green); border-color:var(--green); }
  button.warn { color:#fff; background:#a5762c; border-color:#a5762c; }
  button.danger { color:#fff; background:var(--red); border-color:var(--red); }
  button.ghost { color:var(--muted); }
  button:disabled { opacity:.45; cursor:default; }
  .hint { color:var(--muted); font-size:12px; margin-left:auto; }
  aside { display:flex; flex-direction:column; gap:12px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:14px; }
  .card h2 { margin:0 0 8px; font-size:13px; letter-spacing:.04em; color:var(--muted); font-weight:600; }
  .stat { display:flex; justify-content:space-between; font-size:13px; padding:3px 0; }
  .stat b { font-size:15px; }
  .label-grid { display:grid; grid-template-columns:1fr; gap:7px; }
  .label-btn { text-align:left; padding:9px 11px; border-radius:10px; line-height:1.35; }
  .label-btn.active { background:#2f6b4f; border-color:#2f6b4f; color:#fff; }
  .label-btn .key { display:inline-block; min-width:20px; font-weight:700; margin-right:6px; }
  .label-btn .desc { display:block; font-size:11px; color:var(--muted); margin-top:2px; }
  .label-btn.active .desc { color:#dcefe5; }
  textarea { width:100%; min-height:64px; resize:vertical; border:1px solid var(--line); border-radius:9px; padding:8px; font:inherit; }
  .pill { display:inline-block; font-size:12px; border-radius:99px; padding:3px 9px; background:#eee8dc; color:var(--muted); }
  .pill.yes { background:#e2f0e8; color:var(--green); }
  .links { font-size:12px; color:var(--muted); display:flex; flex-direction:column; gap:7px; align-items:flex-start; }
  a { color:var(--green); }
  .rules { font-size:12px; color:var(--muted); line-height:1.75; }
  .rules b { color:var(--ink); }
  .toast { position:fixed; left:50%; bottom:22px; transform:translateX(-50%); background:#2b2b2b; color:#fff; padding:8px 14px; border-radius:9px; font-size:13px; opacity:0; pointer-events:none; transition:opacity .2s; z-index:9; }
  .toast.show { opacity:1; }
  .stat-mini { font-size:12px; color:var(--muted); display:flex; justify-content:space-between; gap:8px; }
</style>
</head>
<body>
<header>
  <h1>__TITLE__</h1>
  <span class="sub">只按图片本身判断，不参考系统已有标签；当前任务：__TASK_DISPLAY__</span>
  <span id="sheetLink" class="sub"></span>
</header>
<main>
  <section class="stage">
    <div class="bar">
      <strong id="caseNo">#001</strong>
      <span id="labelState" class="pill">未标注</span>
      <div class="progress"><i id="progressBar"></i></div>
      <span id="progressText">0 / 0</span>
    </div>
    <div class="photo-wrap"><img id="photo" alt="待标注图片"></div>
    <div class="toolbar">
      <button class="ghost" id="prevBtn">← 上一张</button>
      <button class="ghost" id="nextBtn">下一张 →</button>
      <label class="hint"><input type="checkbox" id="autoNext" checked> 选中后自动下一张</label>
    </div>
  </section>
  <aside>
    <div class="card">
      <h2>标注选项（键盘 1~N 可直接选）</h2>
      <div id="labelGrid" class="label-grid"></div>
    </div>
    <div class="card">
      <h2>备注（可选）</h2>
      <textarea id="notes" placeholder="如：裙摆遮挡 / 长靴筒 / 多图拼贴 / 看不清..."></textarea>
    </div>
    <div class="card">
      <h2>标注进度</h2>
      <div class="stat"><span>已标注</span><b id="labeledCount">0</b></div>
      <div id="labelStats"></div>
    </div>
    <div class="card">
      <h2>判定口径</h2>
      <div class="rules">__RULES_HTML__</div>
    </div>
    <div class="card">
      <h2>数据（本地保存）</h2>
      <div class="links">
        <button id="exportJson" class="primary">导出 JSON（人工金标）</button>
        <button id="exportCsv">导出 CSV</button>
        <button id="jumpUnlabeled" class="ghost">跳到第一张未标注</button>
        <button id="reset" class="ghost">清空本地标注</button>
      </div>
      <div class="hint" style="margin-top:8px">标注自动存在浏览器 localStorage；完成后请导出 JSON 保存到评测目录。</div>
    </div>
  </aside>
</main>
<div id="toast" class="toast"></div>
<script>
const DATA = __DATA__;
const LABELS = __LABELS__;
const TASK = __TASK__;
const TITLE = __TITLE_JSON__;
const STORAGE_KEY = __STORAGE_KEY__;
let idx = 0;
let state = {labels:{}, notes:{}};
try {
  const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
  state = {labels: saved.labels || {}, notes: saved.notes || {}};
} catch (e) {}
const $ = id => document.getElementById(id);
function save(){ try { localStorage.setItem(STORAGE_KEY, JSON.stringify(state)); } catch (e) {} }
function toast(msg){ const t=$("toast"); t.textContent=msg; t.classList.add("show"); setTimeout(()=>t.classList.remove("show"), 1300); }
function current(){ return DATA[idx]; }
function buildLabelButtons(){
  const grid = $("labelGrid"); grid.innerHTML = "";
  LABELS.forEach(label => {
    const btn = document.createElement("button");
    btn.className = "label-btn";
    btn.dataset.value = label.value;
    btn.innerHTML = `<span class="key">${label.key}</span>${label.value}<span class="desc">${label.desc || ""}</span>`;
    btn.addEventListener("click", () => setLabel(label.value));
    grid.appendChild(btn);
  });
}
function updateStats(){
  const labeled = DATA.filter(r => state.labels[r.no]);
  $("labeledCount").textContent = labeled.length + " / " + DATA.length;
  $("progressText").textContent = labeled.length + " / " + DATA.length;
  $("progressBar").style.width = (DATA.length ? (labeled.length / DATA.length * 100) : 0) + "%";
  const box = $("labelStats"); box.innerHTML = "";
  LABELS.forEach(label => {
    const count = labeled.filter(r => state.labels[r.no] === label.value).length;
    if (!count) return;
    const line = document.createElement("div");
    line.className = "stat-mini";
    line.innerHTML = `<span>${label.key}. ${label.value}</span><b>${count}</b>`;
    box.appendChild(line);
  });
}
function render(){
  if (!DATA.length) return;
  const r = current();
  $("caseNo").textContent = "#" + String(r.no).padStart(3, "0") + " / " + r.gold_id;
  const photo = $("photo");
  photo.src = r.image;
  photo.onerror = () => { photo.alt = "图片加载失败：" + r.image; };
  const sheet = $("sheetLink"); sheet.innerHTML = "";
  const link = document.createElement("a");
  link.href = r.sheet; link.textContent = "查看联系人表 " + r.sheet_name; link.target = "_blank";
  sheet.appendChild(link);
  const val = state.labels[r.no];
  $("labelState").textContent = val ? "已标注：" + val : "未标注";
  $("labelState").className = "pill" + (val ? " yes" : "");
  document.querySelectorAll(".label-btn").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.value === val);
  });
  $("notes").value = state.notes[r.no] || "";
  $("prevBtn").disabled = idx <= 0;
  $("nextBtn").disabled = idx >= DATA.length - 1;
  $("jumpUnlabeled").disabled = !DATA.some(r => !state.labels[r.no]);
  updateStats();
}
function setLabel(value){
  if (!DATA.length) return;
  const r = current();
  state.labels[r.no] = value;
  save();
  render();
  if ($("autoNext").checked && idx < DATA.length - 1) {
    setTimeout(() => { if (idx < DATA.length - 1) { idx += 1; render(); } }, 120);
  }
}
function prev(){ if (idx > 0) { idx -= 1; render(); } }
function next(){ if (idx < DATA.length - 1) { idx += 1; render(); } }
function jumpUnlabeled(){
  const at = DATA.findIndex(r => !state.labels[r.no]);
  if (at >= 0) { idx = at; render(); } else { toast("全部已标注"); }
}
function csvCell(value){
  const s = String(value == null ? "" : value);
  return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}
function download(name, text, type){
  const blob = new Blob([text], {type});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
}
function exportJson(){
  const payload = {
    schema_version: 1,
    task: TASK,
    exported_at: new Date().toISOString(),
    labels: DATA.map(r => ({
      gold_no: r.no, gold_id: r.gold_id,
      label: state.labels[r.no] || "", notes: state.notes[r.no] || ""
    }))
  };
  download(`${TASK}-human-labels.json`, JSON.stringify(payload, null, 2), "application/json");
  toast("已导出 JSON");
}
function exportCsv(){
  const rows = [["gold_no", "gold_id", "label", "notes"]];
  DATA.forEach(r => rows.push([r.no, r.gold_id, state.labels[r.no] || "", state.notes[r.no] || ""]));
  download(`${TASK}-human-labels.csv`, "\ufeff" + rows.map(row => row.map(csvCell).join(",")).join("\n"), "text/csv");
  toast("已导出 CSV");
}
$("prevBtn").addEventListener("click", prev);
$("nextBtn").addEventListener("click", next);
$("jumpUnlabeled").addEventListener("click", jumpUnlabeled);
$("exportJson").addEventListener("click", exportJson);
$("exportCsv").addEventListener("click", exportCsv);
$("reset").addEventListener("click", () => {
  if (!confirm("确认清空本任务所有本地标注？")) return;
  state = {labels:{}, notes:{}}; save(); idx = 0; render(); toast("已清空本地标注");
});
$("notes").addEventListener("input", (event) => {
  if (!DATA.length) return;
  const r = current();
  state.notes[r.no] = event.target.value;
  save();
});
document.addEventListener("keydown", (event) => {
  if (event.target && ["TEXTAREA", "INPUT"].includes(event.target.tagName)) return;
  if (event.key === "ArrowLeft") { event.preventDefault(); prev(); return; }
  if (event.key === "ArrowRight") { event.preventDefault(); next(); return; }
  const label = LABELS.find(l => l.key === event.key);
  if (label) { event.preventDefault(); setLabel(label.value); }
});
buildLabelButtons();
render();
</script>
</body>
</html>
"""


def _write_annotation_html(
    path: Path,
    *,
    task: str,
    title: str,
    labels: list[dict[str, str]],
    records: list[dict[str, Any]],
    rules_html: str,
    storage_key: str,
) -> None:
    root = Path(settings.storage_root)
    data = []
    for record in records:
        sheet_no = (record["gold_no"] - 1) // (SHEET_COLS * SHEET_ROWS) + 1
        data.append(
            {
                "no": record["gold_no"],
                "gold_id": record["gold_id"],
                "image": (root / record["display_path"]).resolve().as_uri(),
                "sheet": (
                    root / "contact-sheets" / task / f"sheet-{sheet_no:02d}.jpg"
                ).resolve().as_uri(),
                "sheet_name": f"{task}/sheet-{sheet_no:02d}.jpg",
            }
        )
    html = _HTML_TEMPLATE
    replacements = {
        "__TITLE_HTML__": title,
        "__TITLE__": title,
        "__TITLE_JSON__": json.dumps(title, ensure_ascii=False),
        "__TASK_DISPLAY__": "袜类" if task == "sock" else "腿部姿态",
        "__RULES_HTML__": rules_html,
        "__TASK__": json.dumps(task, ensure_ascii=False),
        "__STORAGE_KEY__": json.dumps(storage_key, ensure_ascii=False),
        "__LABELS__": json.dumps(labels, ensure_ascii=False),
        "__DATA__": json.dumps(data, ensure_ascii=False),
    }
    for key, value in replacements.items():
        html = html.replace(key, value)
    path.write_text(html, encoding="utf-8")


def _write_csv(path: Path, records: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(["gold_no", "gold_id", "label", "notes"])
        for record in records:
            writer.writerow([record["gold_no"], record["gold_id"], "", ""])


def _write_readme(
    out_dir: Path,
    *,
    sock_stats: dict[str, Any],
    posture_stats: dict[str, Any],
    seed: int,
) -> None:
    text = f"""小规模难例评测集（袜类 + 腿部姿态）— {out_dir.name}
生成时间：{datetime.now().isoformat(timespec="seconds")}
随机种子：{seed}

一、目录内容
- gold-set-sock.json / gold-set-posture.json
  金标模板：human 字段为空；source_meta 保留抽样分层/旧预测，供标注完成后分析，
  标注页面不会显示这些信息（避免锚定偏差）。
- annotate-sock.html / annotate-posture.html
  点击式标注页：浏览器直接打开（无需启动服务）。图片从本机 storage 读取。
  键盘 1~N 选择类别，左右方向键翻页，选完自动下一张；备注可选；
  标注自动保存在浏览器 localStorage，完成后点「导出 JSON」，把导出的
  sock-human-labels.json / posture-human-labels.json 放到本目录。
- annotations-sock.csv / annotations-posture.csv
  同样的空白人工填写表（适合不方便用浏览器时手动填写）。
- contact-sheets/sock/、contact-sheets/posture/
  每张 20 个样本的联系人表，只显示编号与图片，不显示任何预测标签。
- summary.json
  分层池大小、实际抽样数与产物路径。

二、本批数量
- 袜类：目标 {sock_stats["wanted"]}，实际 {sock_stats["actual"]}
- 腿部姿态：目标 {posture_stats["wanted"]}，实际 {posture_stats["actual"]}

三、标注口径
- 袜类：按图片本身判断最终袜类，重点区分「黑色连裤袜」与「黑色过膝袜/大腿袜」；
  长靴筒不是袜子；半身/遮挡按「不可见/不确定」处理。
- 腿部姿态：重点区分「二郎腿（坐姿叠腿）」与「单膝交错侧蹲（蹲/跪姿交错）」；
  先看臀部是否有坐具支撑/身体姿态，再看腿的接触位置；不确定不要猜。

四、标注完成后
导出 JSON 后即可按类别统计 Precision / Recall / F1 与混淆矩阵；
评测集图片与金标只保存在 storage/audit 下，不提交到仓库。
"""
    (out_dir / "README.txt").write_text(text, encoding="utf-8")


def main() -> int:
    args = parse_args()
    root = Path(settings.storage_root)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = args.output or root / "audit" / f"hard-eval-{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)

    rows = _load_rows(root)
    used_ids: set[str] = set()

    sock_selected, sock_strata_stats, sock_summary = _select_stratified(
        rows,
        SOCK_STRATA,
        limit=args.sock_limit,
        seed=args.seed,
        used_ids=used_ids,
        flags_key="sock_flags",
        fallback_predicate=lambda f: f["any_sock"] or f["boot"],
        prefix="S",
    )
    used_ids.update(item["row"]["id"] for item in sock_selected)

    posture_selected, posture_strata_stats, posture_summary = _select_stratified(
        rows,
        POSTURE_STRATA,
        limit=args.posture_limit,
        seed=args.seed + 1,
        used_ids=used_ids,
        flags_key="posture_flags",
        fallback_predicate=lambda f: f["any_leg"] or f["squat_ctx"] or f["sitting_ctx"],
        prefix="P",
    )

    sock_gold, sock_records = _build_task_records(
        sock_selected, task="sock", label_meta=SOCK_LABELS, root=root
    )
    posture_gold, posture_records = _build_task_records(
        posture_selected, task="posture", label_meta=POSTURE_LABELS, root=root
    )

    (out_dir / "gold-set-sock.json").write_text(
        json.dumps(sock_gold, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "gold-set-posture.json").write_text(
        json.dumps(posture_gold, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _write_csv(out_dir / "annotations-sock.csv", sock_records)
    _write_csv(out_dir / "annotations-posture.csv", posture_records)

    if not args.skip_contact_sheets:
        for task, records in (("sock", sock_records), ("posture", posture_records)):
            sheet_dir = out_dir / "contact-sheets" / task
            sheet_dir.mkdir(parents=True, exist_ok=True)
            title = "sock hard eval" if task == "sock" else "posture hard eval"
            for start in range(0, len(records), SHEET_COLS * SHEET_ROWS):
                _draw_sheet(
                    records[start : start + SHEET_COLS * SHEET_ROWS],
                    start // (SHEET_COLS * SHEET_ROWS) + 1,
                    sheet_dir,
                    title=title,
                    root=root,
                )
            print(f"联系人表已生成：{sheet_dir}")

    sock_rules = (
        "<b>优先判断是否真的能看到袜子：</b>靴筒（过膝靴/长筒靴/骑士靴等）不是袜子；"
        "半身/七分/被遮挡看不到腿 → 选「8 不可见/不确定」。<br>"
        "<b>黑色连裤袜：</b>连体、包裹到腰/裆部一体，大腿根无独立袜口。<br>"
        "<b>黑色过膝袜/大腿袜：</b>膝上/大腿有独立袜口，袜口之上能看到裸露大腿；"
        "拿不准时不要选黑色过膝袜（选连裤袜或不确定）。<br>"
        "其他颜色/袜类按图片实际选；标注页只展示图片，不展示系统已有标签。"
    )
    posture_rules = (
        "<b>先看身体姿态，再看腿：</b>臀部有椅子/沙发/台阶等坐具支撑 → 坐姿；"
        "臀部无坐具支撑、身体压低 → 蹲/跪姿。<br>"
        "<b>二郎腿：</b>必须是坐姿，一条腿的小腿/脚踝叠在另一条腿的大腿或膝盖上。<br>"
        "<b>单膝交错侧蹲：</b>蹲/跪姿，前腿大幅屈膝、脚掌踩地且前膝抬起，"
        "后腿折叠垫底/后膝着地，两腿交错；蹲/跪姿下两腿交错<b>不得判二郎腿</b>。<br>"
        "普通站坐/看不到腿 → 选「6 无特殊腿部姿态/不可见」；拿不准选「7 不确定」。"
    )
    storage_key_base = f"hard-eval-{stamp}"
    _write_annotation_html(
        out_dir / "annotate-sock.html",
        task="sock",
        title="袜类难例标注",
        labels=SOCK_LABELS,
        records=sock_records,
        rules_html=sock_rules,
        storage_key=f"{storage_key_base}-sock",
    )
    _write_annotation_html(
        out_dir / "annotate-posture.html",
        task="posture",
        title="腿部姿态难例标注",
        labels=POSTURE_LABELS,
        records=posture_records,
        rules_html=posture_rules,
        storage_key=f"{storage_key_base}-posture",
    )

    _write_readme(
        out_dir,
        sock_stats=sock_summary,
        posture_stats=posture_summary,
        seed=args.seed,
    )
    summary = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "seed": args.seed,
        "source_db": str(settings.db_file_path),
        "storage_root": str(root),
        "output_dir": str(out_dir),
        "sock": {
            **sock_summary,
            "strata": sock_strata_stats,
            "gold_set": str(out_dir / "gold-set-sock.json"),
            "annotate_html": str(out_dir / "annotate-sock.html"),
            "annotations_csv": str(out_dir / "annotations-sock.csv"),
            "stratum_counts": {
                name: sum(1 for x in sock_selected if x["stratum"] == name)
                for name in sorted({x["stratum"] for x in sock_selected})
            },
        },
        "posture": {
            **posture_summary,
            "strata": posture_strata_stats,
            "gold_set": str(out_dir / "gold-set-posture.json"),
            "annotate_html": str(out_dir / "annotate-posture.html"),
            "annotations_csv": str(out_dir / "annotations-posture.csv"),
            "stratum_counts": {
                name: sum(1 for x in posture_selected if x["stratum"] == name)
                for name in sorted({x["stratum"] for x in posture_selected})
            },
        },
        "files": sorted({*(p.name for p in out_dir.iterdir()), "summary.json"}),
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
