"""风格判定后处理：JK制服与学院风的确定性区分规则。

提示词可以约束模型，但模型仍可能因为「衬衫 + 裙子 + 领结/乐福鞋」联想到
JK 制服。这里在落库/解析阶段做最后一道门：只有画面文本里出现**可验证的
日本校服专属特征**（水手领/襟线、校徽/校章等）时才保留 JK制服；
普通衬衫、针织开衫、毛衣背心、休闲西装搭配格纹/百褶裙一律归为学院风。

规则只改 `style` 列表，不碰 items（单品类型仍是客观描述，例如「白色衬衫」
「格纹百褶短裙」）。提示词与后处理共用同一口径，见
`backend/app/config.py` 的 `_DEFAULT_AI_ANALYSIS_PROMPT`。
"""

import re
from typing import Any

JK_STYLE = "JK制服"
PREPPY_STYLE = "学院风"

# 可直接验证的日本校服专属特征；普通的领结/领带/乐福鞋/格纹百褶裙刻意不在其中，
# 这些同时也是学院风元素，不能作为 JK 的充分证据。
JK_UNIFORM_MARKERS = (
    "水手服",
    "水手领",
    "海军领",
    "水手",
    "襟线",
    "领巾",
    "三角巾",
    "胸挡",
    "胸垫",
    "校徽",
    "校章",
    "校牌",
    "校标",
    "学校徽章",
    "学院徽章",
)

_SHIRT_MARKERS = ("衬衫", "衬衣")
_PREPPY_CUES = (
    "领结",
    "领带",
    "百褶",
    "格纹",
    "乐福鞋",
    "牛津鞋",
    "玛丽珍",
    "针织开衫",
    "毛衣背心",
    "西装外套",
    "学院",
)
_STYLE_SPLIT_RE = re.compile(r"[、,，/／]")


def _iter_strings(value: Any) -> list[str]:
    """递归收集字符串值（兼容 items 为 dict/list、features 为字符串/列表）。"""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        result: list[str] = []
        for child in value.values():
            result.extend(_iter_strings(child))
        return result
    if isinstance(value, (list, tuple)):
        result = []
        for child in value:
            result.extend(_iter_strings(child))
        return result
    return []


def _is_jk_name(name: str) -> bool:
    return name.strip().lower() in ("jk", "jk制服")


def _has_jk_entry(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    return any(_is_jk_name(part) for part in _STYLE_SPLIT_RE.split(value))


def _has_preppy_evidence(items_text: str) -> bool:
    """普通衬衫/开衫 + 裙子，或裙子 + 学院风元素，足以改判学院风。"""
    has_skirt = "裙" in items_text
    has_shirt = any(marker in items_text for marker in _SHIRT_MARKERS)
    has_preppy_cue = any(cue in items_text for cue in _PREPPY_CUES)
    return (has_shirt and has_skirt) or (has_skirt and has_preppy_cue)


def enforce_jk_style_rule(data: Any) -> Any:
    """按「可验证校服特征」门控 JK制服，必要时改判为学院风。

    幂等纯函数：输入字典没有 JK 或存在水手领/校徽等强证据时原样返回；
    只有普通衬衫+裙子等日常学院风穿搭被模型标为 JK 时才改写 style。
    """
    if not isinstance(data, dict):
        return data
    styles = data.get("style")
    if not isinstance(styles, list) or not any(_has_jk_entry(v) for v in styles):
        return data

    # 只从单品/细节文本寻找校服专属特征，不能拿 style 自己当证据
    evidence_text = " ".join(
        _iter_strings(data.get("items")) + _iter_strings(data.get("design_detail"))
    )
    if any(marker in evidence_text for marker in JK_UNIFORM_MARKERS):
        return data

    new_styles: list[Any] = []
    for value in styles:
        if isinstance(value, str) and _has_jk_entry(value):
            # 兼容 "JK制服/学院风" 这类合并字符串：只删 JK，保留其余风格
            remaining = [
                part.strip()
                for part in _STYLE_SPLIT_RE.split(value)
                if part.strip() and not _is_jk_name(part)
            ]
            new_styles.extend(remaining)
        else:
            new_styles.append(value)

    if _has_preppy_evidence(evidence_text) and not any(
        isinstance(v, str)
        and any(part.strip() == PREPPY_STYLE for part in _STYLE_SPLIT_RE.split(v))
        for v in new_styles
    ):
        new_styles.append(PREPPY_STYLE)

    result = dict(data)
    result["style"] = new_styles
    return result
