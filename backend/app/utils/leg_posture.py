"""腿部姿态标签的落库前规则（与提示词口径共用一份）。

2026-11-26 500 张人工标注结论：旧 `并拢` 候选相对随机对照没有富集，
自动生成/回填不可用。因此：

- `双腿并拢` **保留标签定义供人工使用**，但不再由 AI prompt 自动输出、不做回填；
- 历史/人工输入的 `双腿并拢` 仍按高门槛归一化：必须同时有 `全身` 取景，
  且不能和交叉/分开/二郎腿等关系冲突；
- 半身/七分/腿部不可见 → 不输出任何腿部姿态；
- 需要看到脚的关系词（`踮脚`/`脚踝交叉`/`单腿抬起`）同样要求全身；
- 矛盾组合、多个关系词保守丢弃，交给裁剪二次验证兜底。

2026-12-21 起新增 `body_posture`（身体姿态）门控与蹲/跪/坐/站/躺/动态细分
词表（含「单膝交错侧蹲」）：`二郎腿` 必须与坐姿一致，蹲姿/跪姿不得归一成
`二郎腿`；同一词表同时供首次打标、落库前归一化与二次验证使用。

纯函数，不读写数据库；`ai_tag_saver` 在生成标签关联和结构化快照时共用。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

logger = logging.getLogger(__name__)

LEG_POSTURE_CATEGORY = "leg_posture"
TOGETHER_TAG = "双腿并拢"

# 旧版词表（保留用于历史数据兼容与冲突规则）
LEGACY_RELATION_POSTURES = frozenset(
    {
        "二郎腿",
        "双腿交叉",
        "脚踝交叉",
        "单腿抬起",
        "双腿分开",
        "踮脚",
        "屈膝",
        TOGETHER_TAG,
    }
)

# ── 身体姿态（一级维度）──
BODY_POSTURE_VALUES = ("站姿", "坐姿", "蹲姿", "跪姿", "躺卧", "动态")
BODY_POSTURE_ALIASES: dict[str, str] = {
    "站姿": "站姿",
    "站立": "站姿",
    "站着": "站姿",
    "standing": "站姿",
    "坐姿": "坐姿",
    "坐着": "坐姿",
    "坐": "坐姿",
    "sitting": "坐姿",
    "seated": "坐姿",
    "蹲姿": "蹲姿",
    "蹲着": "蹲姿",
    "蹲": "蹲姿",
    "squatting": "蹲姿",
    "squat": "蹲姿",
    "crouching": "蹲姿",
    "跪姿": "跪姿",
    "跪着": "跪姿",
    "跪地": "跪姿",
    "kneeling": "跪姿",
    "on_knees": "跪姿",
    "躺卧": "躺卧",
    "躺姿": "躺卧",
    "躺着": "躺卧",
    "仰卧": "躺卧",
    "侧卧": "躺卧",
    "俯卧": "躺卧",
    "lying": "躺卧",
    "reclining": "躺卧",
    "动态": "动态",
    "运动": "动态",
    "dynamic": "动态",
}

SQUAT_KNEEL_POSTURES = frozenset(
    {
        "单膝交错侧蹲",
        "前后错位蹲",
        "并腿全蹲",
        "分腿宽蹲",
        "单膝点地半跪",
        "双膝正跪",
        "双膝侧跪",
        "W坐",
        "抱膝蹲",
        "踮脚深蹲",
        "弓步蹲",
        "单腿下蹲",
    }
)
STANDING_POSTURES = frozenset(
    {
        "并腿直立",
        "自然重心站",
        "前交叉腿",
        "后交叉腿",
        "丁字步",
        "小八字",
        "大八字",
        "内八字",
        "外八字",
        "弓步站姿",
        "踮脚站",
        "靠墙单腿曲",
        "金鸡独立",
        "双腿交叉",
        "脚踝交叉",
        "单腿抬起",
        "双腿分开",
        "踮脚",
        TOGETHER_TAG,
    }
)
SITTING_POSTURES = frozenset(
    {
        "双腿并拢正坐",
        "双腿并拢侧坐",
        "二郎腿",
        "脚踝叠腿",
        "斜叠腿",
        "4字腿",
        "全盘腿",
        "半盘腿",
        "日式正坐",
        "抱膝坐",
        "长坐",
        "一屈一伸坐",
        "美人鱼坐",
        "高脚凳悬空坐",
        "盘腿坐椅",
        "开腿坐",
        "M字坐",
        "W坐",
    }
)
LYING_POSTURES = frozenset(
    {
        "仰卧伸腿",
        "仰卧屈膝",
        "仰卧4字腿",
        "侧卧叠腿",
        "侧卧蚌式",
        "俯卧屈膝翘腿",
        "俯卧交错腿",
        "斜倚半躺",
        "靠墙倒立腿",
    }
)
DYNAMIC_POSTURES = frozenset(
    {
        "迈步走",
        "大步跨走",
        "小碎步",
        "奔跑跨步",
        "跳跃屈膝",
        "跳跃后勾腿",
        "单腿后勾",
        "侧抬腿",
        "前抬腿",
        "一字马",
        "弓步拉伸",
        "单腿站立抱膝",
        "悬空坐姿",
    }
)

NEW_CANONICAL_POSTURES = (
    (SQUAT_KNEEL_POSTURES | STANDING_POSTURES | SITTING_POSTURES | LYING_POSTURES | DYNAMIC_POSTURES)
    - LEGACY_RELATION_POSTURES
)
CANONICAL_POSTURES = frozenset(LEGACY_RELATION_POSTURES | NEW_CANONICAL_POSTURES)

# 历史/近义词 → 新词表；历史 `并拢` 只作为归一化输入，不再作为新输出。
# 恒等映射不需要写：规范名本身会被识别。
LEGACY_ALIASES: dict[str, str] = {
    "并拢": TOGETHER_TAG,
    "并膝": TOGETHER_TAG,
    "双膝并拢": TOGETHER_TAG,
    "膝盖并拢": TOGETHER_TAG,
    "跷腿": "二郎腿",
    "翘腿": "二郎腿",
    "翘二郎腿": "二郎腿",
    "跷二郎腿": "二郎腿",
    "叠腿": "二郎腿",
    "标准二郎腿": "二郎腿",
    "膝叠二郎腿": "二郎腿",
    "交叉腿": "双腿交叉",
    "腿交叉": "双腿交叉",
    "腿部交叉": "双腿交叉",
    "腿交叉站立": "双腿交叉",
    "分开": "双腿分开",
    "分腿": "双腿分开",
    "岔开腿": "双腿分开",
    "双腿张开": "双腿分开",
    "抬腿": "单腿抬起",
    "单脚抬起": "单腿抬起",
    "双脚交叉": "脚踝交叉",
    "脚踝交叠": "脚踝交叉",
    "脚腕交叉": "脚踝交叉",
    "踮起脚尖": "踮脚",
    "脚尖点地": "踮脚",
    "踮脚站": "踮脚",
    "提踵站": "踮脚",
    "弯曲": "屈膝",
    "膝盖弯曲": "屈膝",
    # 蹲姿 / 跪姿
    "半跪侧蹲": "单膝交错侧蹲",
    "单膝侧蹲": "单膝交错侧蹲",
    "单膝交错蹲": "单膝交错侧蹲",
    "亚洲蹲": "并腿全蹲",
    "并腿蹲": "并腿全蹲",
    "相扑蹲": "分腿宽蹲",
    "芭蕾蹲": "分腿宽蹲",
    "求婚式半跪": "单膝点地半跪",
    "双膝跪": "双膝正跪",
    "侧跪": "双膝侧跪",
    "鸭子坐": "W坐",
    "w坐": "W坐",
    "提踵蹲": "踮脚深蹲",
    "手枪蹲": "单腿下蹲",
    # 坐姿 / 站姿 / 躺卧 / 动态
    "四字腿": "4字腿",
    "4 字腿": "4字腿",
    "figure4": "4字腿",
    "figure-4": "4字腿",
    "figure 4": "4字腿",
    "单盘腿": "半盘腿",
    "莲花坐": "全盘腿",
    "散盘": "全盘腿",
    "盘腿": "全盘腿",
    "盘腿坐": "全盘腿",
    "侧折坐": "美人鱼坐",
    "宽坐": "开腿坐",
    "m字坐": "M字坐",
    "T字步": "丁字步",
    "抬膝站": "金鸡独立",
    "劈叉": "一字马",
    "半躺": "斜倚半躺",
    "斜倚": "斜倚半躺",
    "倒立腿": "靠墙倒立腿",
    "树式": "单腿站立抱膝",
    "靠墙静蹲": "悬空坐姿",
    "空气坐": "悬空坐姿",
    "团身跳": "跳跃屈膝",
}

# 属性别名：模型/历史数据可能输出「半身照」「七分身」「全身照」等。
ATTRIBUTE_ALIASES: dict[str, str] = {
    "半身照": "半身",
    "上半身": "半身",
    "半身像": "半身",
    "半身图": "半身",
    "七分身": "七分",
    "七分照": "七分",
    "七分像": "七分",
    "全身照": "全身",
    "全身像": "全身",
    "全身图": "全身",
    "站": "站姿",
    "坐": "坐姿",
}

# 只看到这些取景时，腿部姿态不落库（与 Prompt 前置门控一致）
VISIBILITY_BLOCKING_ATTRS = frozenset({"半身", "七分"})
FULL_BODY_ATTR = "全身"
# 需要看到完整双腿/双脚才可信的关系词；没有全身属性时统一丢弃。
# 新增细分姿态全部要求全身；旧词表保持历史兼容口径（避免旧数据被误删）。
FULL_BODY_REQUIRED = frozenset(
    {TOGETHER_TAG, "脚踝交叉", "踮脚", "单腿抬起"} | NEW_CANONICAL_POSTURES
)
# 这些关系与 `双腿并拢` 同时出现时保守丢弃并拢。
# 注意：这只表示「不被当前规则信任」，不代表姿势逻辑上绝对互斥
# （例如并腿屈膝、并腿踮脚在现实中都成立，当前仍按保守口径处理）。
RELATION_CONFLICTS = frozenset(CANONICAL_POSTURES - {TOGETHER_TAG})

# 姿态 → 与之相容的身体姿态（显式声明矛盾姿态时丢弃；未声明时放行）
_POSTURE_ALLOWED_BODY: dict[str, frozenset[str]] = {}
for _name in SQUAT_KNEEL_POSTURES:
    _POSTURE_ALLOWED_BODY[_name] = frozenset({"蹲姿", "跪姿"})
for _name in STANDING_POSTURES:
    _POSTURE_ALLOWED_BODY[_name] = frozenset({"站姿", "动态"})
for _name in SITTING_POSTURES:
    _POSTURE_ALLOWED_BODY[_name] = frozenset({"坐姿", "跪姿"})
for _name in LYING_POSTURES:
    _POSTURE_ALLOWED_BODY[_name] = frozenset({"躺卧"})
for _name in DYNAMIC_POSTURES:
    _POSTURE_ALLOWED_BODY[_name] = frozenset({"动态", "站姿"})
# 特殊/重叠姿态覆盖
_POSTURE_ALLOWED_BODY.update(
    {
        "W坐": frozenset({"坐姿", "跪姿", "蹲姿"}),
        "二郎腿": frozenset({"坐姿"}),
        "双腿交叉": frozenset({"站姿", "坐姿", "动态"}),
        "脚踝交叉": frozenset({"站姿", "坐姿"}),
        "单腿抬起": frozenset({"站姿", "动态"}),
        "双腿分开": frozenset({"站姿", "坐姿"}),
        "踮脚": frozenset({"站姿", "动态"}),
        "双腿并拢": frozenset({"站姿", "坐姿"}),
        "斜倚半躺": frozenset({"躺卧", "坐姿"}),
        # 屈膝不限身体姿态（历史兼容）
    }
)


def _as_sequence(value: Iterable[str] | str | None) -> list:
    """把单个字符串/可迭代对象/None 统一成列表；避免字符串被逐字符遍历。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return list(value)


def normalize_attributes(attributes: Iterable[str] | str | None) -> set[str]:
    """归一化属性词（半身照→半身、全身照→全身等），供门控与外部模块复用。"""
    result: set[str] = set()
    for raw in _as_sequence(attributes):
        if not isinstance(raw, str):
            continue
        name = raw.strip()
        if not name:
            continue
        result.add(ATTRIBUTE_ALIASES.get(name, name))
    return result


# 兼容旧私有名
_normalize_attributes = normalize_attributes


def map_body_posture(value: object) -> str | None:
    """把中文/英文/别名身体姿态归一成规范中文值；无法识别返回 None。"""
    if value is None:
        return None
    for raw in _as_sequence(value):
        if not isinstance(raw, str):
            continue
        key = raw.strip()
        if not key:
            continue
        mapped = BODY_POSTURE_ALIASES.get(key) or BODY_POSTURE_ALIASES.get(key.lower())
        if mapped:
            return mapped
    return None


def infer_body_posture(
    attributes: Iterable[str] | str | None,
    body_posture: Iterable[str] | str | None = None,
) -> str | None:
    """从显式 body_posture 或 attributes 推断身体姿态（无可靠信息返回 None）。

    显式 ``body_posture`` 优先；否则扫描 attributes 中的站/坐/蹲/跪/躺卧/动态词。
    """
    explicit = map_body_posture(body_posture)
    if explicit:
        return explicit
    attrs = normalize_attributes(attributes)
    for posture in ("蹲姿", "跪姿", "躺卧", "坐姿", "站姿", "动态"):
        if posture in attrs:
            return posture
    return None


def pose_allowed_for_body(pose: str, body_posture: str | None) -> bool:
    """判断姿态与身体姿态是否相容；body 未知/None 时放行。"""
    body = map_body_posture(body_posture)
    if not body:
        return True
    allowed = _POSTURE_ALLOWED_BODY.get(pose)
    return allowed is None or body in allowed


def _normalized_names(values: Iterable[str] | str | None) -> list[str]:
    """提取规范名；只接受字符串元素，未知词/非字符串元素静默跳过并 debug 记录。"""
    result: list[str] = []
    for value in _as_sequence(values):
        if not isinstance(value, str):
            logger.debug("leg posture 忽略非字符串元素: %r", value)
            continue
        raw = value.strip()
        if not raw:
            continue
        name = (
            LEGACY_ALIASES.get(raw)
            or LEGACY_ALIASES.get(raw.lower())
            or raw
        )
        if name not in CANONICAL_POSTURES:
            logger.debug("leg posture 未知词已丢弃: %r", raw)
            continue
        if name not in result:
            result.append(name)
    return result


def canonical_pose_names(values: Iterable[str] | str | None) -> list[str]:
    """仅做别名→规范名归一化（不做可见性/身体姿态门控），供验证触发分组使用。"""
    return _normalized_names(values)


def normalize_leg_posture(
    names: Iterable[str] | str | None,
    attributes: Iterable[str] | str | None = None,
    body_posture: Iterable[str] | str | None = None,
) -> list[str]:
    """把模型输出规整为最多一个可落库的腿部姿态。

    Args:
        names: 原始腿部姿态名（列表/单个字符串；可含历史近义词）。
        attributes: 图片属性（列表/单个字符串，如 ``{"全身", "站姿"}``）。
        body_posture: 可选身体姿态（中文/英文；如 ``"squatting"``/``"蹲姿"``）。

    Returns:
        规整后的标签名列表；无法安全判断时返回空列表。
    """
    attrs = normalize_attributes(attributes)
    if attrs & VISIBILITY_BLOCKING_ATTRS:
        logger.debug("leg posture 半身/七分门控丢弃，attrs=%s", attrs)
        return []

    normalized = _normalized_names(names)
    if not normalized:
        return []

    # 需要完整腿部/脚部的关系词：没有全身属性时统一丢弃
    if FULL_BODY_ATTR not in attrs:
        filtered = [name for name in normalized if name not in FULL_BODY_REQUIRED]
        if len(filtered) != len(normalized):
            logger.debug("leg posture 缺全身属性，丢弃: %s", set(normalized) - set(filtered))
        normalized = filtered
        if not normalized:
            return []

    # 身体姿态门控：显式坐/蹲/跪/站/躺等与姿态矛盾时丢弃（如蹲姿不得判二郎腿）
    body = infer_body_posture(attrs, body_posture)
    if body:
        allowed = [name for name in normalized if pose_allowed_for_body(name, body)]
        if len(allowed) != len(normalized):
            logger.debug(
                "leg posture 与身体姿态 %s 冲突，丢弃: %s",
                body,
                set(normalized) - set(allowed),
            )
        normalized = allowed
        if not normalized:
            return []

    # `双腿并拢` 与其它关系词同时出现时保守丢弃并拢
    if TOGETHER_TAG in normalized and any(
        name in RELATION_CONFLICTS for name in normalized
    ):
        logger.debug("leg posture 并拢与其他关系冲突，丢弃并拢")
        normalized = [name for name in normalized if name != TOGETHER_TAG]

    # 只保留一个关系词；多个关系词无法判定主次时保守清空
    if len(normalized) > 1:
        logger.debug("leg posture 多个关系词无法判定主次，保守清空: %s", normalized)
        return []
    return normalized
