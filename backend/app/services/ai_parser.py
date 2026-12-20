"""AI 响应解析工具：从模型输出中提取、修复并校验 JSON 与标签名称。

本模块为纯函数集合，不依赖数据库；标签长度阈值从全局配置读取
（settings.tag_name_max_length，可用 .env 的 TAG_NAME_MAX_LENGTH 覆盖），
供 ai_service / ai_tag_saver 复用。
包含：
- 各类 MiniCPM-V 输出畸形格式的修复（注释、Python set、裸词数组、单引号、截断）
- 标签名称的递归提取与过滤
"""

import json
import re
from typing import Any
import logging

from app.utils.style_rules import enforce_jk_style_rule

logger = logging.getLogger(__name__)


def quote_bare_array_words(text: str) -> str:
    """给数组内未加引号的裸中文/英文词加引号。

    MiniCPM-V 常输出 [宽松] 或 [阔腿, 运动风] 这类缺失引号的数组项。
    仅处理不含引号/花括号的简单数组，避免破坏已合法的 JSON。
    """
    def _repl(m: re.Match[str]) -> str:
        inner = m.group(1)
        if not inner.strip():
            return m.group(0)  # 空数组
        if '"' in inner or '{' in inner or '}' in inner:
            return m.group(0)  # 已含引号或对象，跳过
        # 按半角/全角逗号分隔
        parts = re.split(r'\s*[,，]\s*', inner.strip())
        quoted = []
        for p in parts:
            if re.fullmatch(r'[一-鿿A-Za-z][一-鿿A-Za-z0-9]*', p):
                quoted.append(f'"{p}"')
            else:
                quoted.append(p)
        return '[' + ', '.join(quoted) + ']'
    return re.sub(r'\[([^\[\]]*)\]', _repl, text)


def fix_python_sets(text: str) -> str:
    """将 Python set 语法转为 JSON。

    {"过膝"} → "过膝"（单元素，作为字符串）
    {"V领", "短袖"} → ["V领", "短袖"]（多元素，作为数组）
    不含冒号（冒号表示这是字典，跳过）。
    """
    def _repl(m: re.Match[str]) -> str:
        strings = re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(0))
        if len(strings) == 1:
            return f'"{strings[0]}"'
        return '[' + ', '.join(f'"{s}"' for s in strings) + ']'
    return re.sub(
        r'\{\s*("(?:[^"\\]|\\.)*")(?:\s*,\s*"(?:[^"\\]|\\.)*")*\s*\}',
        _repl,
        text,
    )


def is_empty_tag_payload(data: dict) -> bool:
    """判断解析结果是否为「合法但全空」：字典非空，但每个值都是空列表/空串/None。

    为什么要单独判定：模型对**没有穿搭内容**的图片（蛋糕、风景、纯文字截图）会
    正常返回 ``{"style": [], "items": [], ...}``——那是正确答案，不是解析失败。
    历史实现把它记成「AI 未提取到任何有效标签」的失败日志，于是这类素材永远挂在
    「未分析」里（2026-10 实测：144 个未分析里有 10 个就是这种）。

    Args:
        data: ``parse_analysis_response`` 的返回值。

    Returns:
        True 表示「解析成功、但模型一条标签都没给」；解析失败（非 dict/空 dict）返回 False，
        那种情况仍按失败处理。
    """
    if not data or not isinstance(data, dict):
        return False
    return all(not value for value in data.values())


def parse_analysis_response(raw: str) -> dict:
    """从模型响应中提取并解析 JSON。"""
    text = raw.strip()

    # 去除可能的 markdown 代码块标记
    if text.startswith("```"):
        lines = text.split("\n")
        start_idx = 0
        end_idx = len(lines)
        for i, line in enumerate(lines):
            if line.startswith("```") and start_idx == 0:
                start_idx = i + 1
            elif line.startswith("```") and start_idx > 0:
                end_idx = i
                break
        text = "\n".join(lines[start_idx:end_idx])

    # 先尝试直接解析
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return enforce_jk_style_rule(data)
        # 顶层是数组等非 dict 时，继续走清洗+评分策略，避免下游 .get() 崩溃
    except json.JSONDecodeError as exc:
        logger.debug("parse_analysis_response: 忽略异常（预期降级）：%s", exc)
        pass

    # 预处理：清洗各类注释和非法内容
    cleaned = text
    # 去除 /* */ 多行注释
    cleaned = re.sub(r'/\*.*?\*/', '', cleaned, flags=re.DOTALL)
    # 去除 // 单行注释（负向前查找避免误删 URL 里的 https://）
    cleaned = re.sub(r'(?<!:)//[^\n]*', '', cleaned)
    # 修复单引号字符串（MiniCPM-V 有时输出 '...' 而非 "..."）
    cleaned = re.sub(r"'([^'\"]*)'", r'"\1"', cleaned)
    # 修复 Python set 语法 {"值"} → "值"、{"a","b"} → ["a","b"]
    cleaned = fix_python_sets(cleaned)
    # 修复数组内未加引号的中文词 [围巾] → ["围巾"]、[阔腿, 运动风] → ["阔腿", "运动风"]
    cleaned = quote_bare_array_words(cleaned)
    # 去除 # 风格注释/颜色标注，但用负向前查找保留字符串内的颜色值
    # （"#F4D0A3" 是合法颜色值要保留，" #FFFFFF" 是注释要删除）
    cleaned = re.sub(r'(?<!")#[0-9A-Fa-f]{6}\b', '', cleaned)
    cleaned = re.sub(r'(?<!")#[0-9A-Fa-f]{3}\b', '', cleaned)
    # 去除独立的 # 注释（非字符串内的 #）
    cleaned = re.sub(r'(?<!")#[^\n,}\]\"]*', '', cleaned)
    # 修复注释清理后留下的格式问题
    cleaned = re.sub(r'"\s+"', '\", \"', cleaned)        # "value"  " → "value", "
    cleaned = re.sub(r'",\s*"\s*\]', '\"]', cleaned)     # "value", " ] → "value"]
    cleaned = re.sub(r'"\s+\]', '\"]', cleaned)          # "value" ] → "value"]
    cleaned = re.sub(r'",\s*"\s*\}', '\"}', cleaned)     # "value", " } → "value"}
    cleaned = re.sub(r'"\s+\}', '\"}', cleaned)          # "value" } → "value"}
    # 去除尾部逗号（在 ] 或 } 前的逗号；字符串感知，不误删标签名内的 ",}"）
    cleaned = _strip_trailing_commas(cleaned)

    # 策略1：找到所有完整 { ... } 块，按「更像分析结果」打分
    # 评分标准：含有越多预期键（style/items/fit等），得分越高
    EXPECTED_KEYS = {"style", "items", "fit", "wear_style", "attributes", "dominant_colors", "Atmosphere", "Expression", "Leg_Posture", "action", "shot_type", "outfit_change", "scene"}
    candidates = []
    for m in re.finditer(r'\{', cleaned):
        depth = 0
        start = m.start()
        end = -1
        for i in range(start, len(cleaned)):
            if cleaned[i] == '{':
                depth += 1
            elif cleaned[i] == '}':
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end > 0:
            candidates.append(cleaned[start:end])
    # 尝试解析，选包含最多预期键的结果
    best = {}
    for candidate in candidates:
        try:
            data = json.loads(candidate)
            score = sum(1 for k in EXPECTED_KEYS if k in data)
            if score > sum(1 for k in EXPECTED_KEYS if k in best):
                best = data
        except json.JSONDecodeError as exc:
            logger.debug("parse_analysis_response: 忽略异常（预期降级）：%s", exc)
            continue
    if best:
        return enforce_jk_style_rule(best)

    # 策略2：找第一个 { ... } 块（兼容旧行为）
    match = re.search(r'\{.*?\}', cleaned, re.DOTALL)
    if match:
        try:
            return enforce_jk_style_rule(json.loads(match.group()))
        except json.JSONDecodeError as exc:
            logger.debug("parse_analysis_response: 忽略异常（预期降级）：%s", exc)
            pass

    # 策略3：修复可能被截断的 JSON
    repaired = repair_truncated_json(cleaned)
    if repaired:
        try:
            return enforce_jk_style_rule(json.loads(repaired))
        except json.JSONDecodeError as exc:
            logger.debug("parse_analysis_response: 忽略异常（预期降级）：%s", exc)
            pass

    return {}


def _strip_trailing_commas(text: str) -> str:
    """删除结构层的尾部逗号（`]` 或 `}` 前的逗号）。

    仅处理字符串外的逗号：字符串内部内容（如标签名 "黑,}"）不受影响。
    逐字符跟踪字符串状态与转义——不能用「去掉 \\" 后数引号」的简单替换：
    字符串值为单个反斜杠时 ``json.dumps`` 产出 ``"\\\\"``，其「转义反斜杠 +
    结束引号」会被误当成转义引号，导致结构层尾部逗号漏删（属性测试发现）。
    """
    out: list[str] = []
    in_string = False
    escaped = False
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if in_string:
            out.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if char == ",":
            # 结构层：逗号后只跟空白 + ]/} 才是尾部逗号；丢弃逗号，保留空白
            probe = index + 1
            while probe < length and text[probe] in " \t\r\n":
                probe += 1
            if probe < length and text[probe] in "]}":
                index += 1
                continue
        out.append(char)
        index += 1
    return "".join(out)


def repair_truncated_json(text: str) -> str | None:
    """尝试修复被截断的 JSON（模型输出超限或提前结束）。"""
    start = text.find("{")
    if start == -1:
        return None
    fragment = text[start:]

    # 追踪括号栈
    brackets = []
    in_string = False
    escaped = False
    for ch in fragment:
        if escaped:
            escaped = False
            continue
        if ch == '\\':
            escaped = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == '{':
            brackets.append('}')
        elif ch == '[':
            brackets.append(']')
        elif ch == '}' and brackets and brackets[-1] == '}':
            brackets.pop()
        elif ch == ']' and brackets and brackets[-1] == ']':
            brackets.pop()

    # 闭合末尾未闭合的字符串（模型被截断时常见）
    if in_string:
        fragment += '"'

    # 补齐缺失的闭合符
    fragment += ''.join(reversed(brackets))

    # 补全后清理结构层尾部逗号（如 "...]," → "...]"），
    # JSON 不允许尾部逗号；字符串感知，不触碰字符串内部内容（如 "黑,}"）。
    fragment = _strip_trailing_commas(fragment)

    return fragment if fragment.startswith('{') else None


def parse_is_outfit(value: Any) -> bool | None:
    """严格解析模型的 is_outfit 输出，避免脏数据误判。

    仅布尔 True 或明确的真值字符串判定为通过；模糊值返回 None（保持 pending）。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("true", "1", "是", "yes", "y"):
            return True
        if v in ("false", "0", "否", "no", "n"):
            return False
    return None


def looks_truncated(raw: str) -> bool:
    """粗略判断模型输出是否因 token 截断而 JSON 未闭合（括号不平衡）。"""
    if not raw:
        return False
    depth = 0
    in_str = False
    escape = False
    for ch in raw:
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
    return depth > 0


_TAG_DROP_SENTENCES = ("这是一", "图片中", "背景为", "整体造型", "完整展示", "人物为")


def _extract_str_tag(s: str, max_length: int | None = None) -> list[str]:
    """从单个字符串值中提取合法标签（长度/标点/句式过滤）。

    参数:
        max_length: 标签名最大允许字数；为 None 时读取全局配置
            ``settings.tag_name_max_length``（默认 12），与低质命名判定阈值一致。
    """
    if max_length is None:
        from app.config import settings

        max_length = settings.tag_name_max_length
    if len(s) <= 1:
        return []
    if s.startswith("{") and s.endswith("}"):
        return []
    if any(c in s for c in "。！？…~"):
        return []
    if any(w in s for w in _TAG_DROP_SENTENCES):
        return []

    # 先做分隔符拆分（拆分后再递归检查每部分的长度和合法性）
    if "，" in s or "," in s:
        parts = [p.strip() for p in s.replace("，", ",").split(",") if p.strip()]
        results = []
        for p in parts:
            results.extend(extract_tag_names(p))
        return results
    if "、" in s:
        parts = [p.strip() for p in s.split("、") if p.strip()]
        results = []
        for p in parts:
            results.extend(extract_tag_names(p))
        return results
    if "/" in s:
        parts = [p.strip() for p in s.split("/") if p.strip()]
        results = []
        for p in parts:
            results.extend(extract_tag_names(p))
        return results

    # 去除括号内容（如 "室内拍摄（棚拍）" → "室内拍摄"），需在长度检查之前
    if "（" in s or "(" in s:
        s = s.split("（")[0].split("(")[0].strip() if "（" in s else s.split("(")[0].strip()
        if not s or len(s) <= 1:
            return []

    # 拆分后再检查长度
    if len(s) > max_length:
        return []
    if s.isascii() and not any(c.isdigit() for c in s):
        # 纯英文标签默认过滤（避免模型输出英文描述碎片），但 Prompt 明确要求且
        # 校验规则认可的时尚专有名词（Lolita/CleanFit/Oversized/JK…）必须保留；
        # 白名单与 tag_normalizer 共用，防止两处规则再次漂移。
        from app.utils.tag_normalizer import ALLOWED_ENGLISH_TAGS

        if s.lower() not in ALLOWED_ENGLISH_TAGS:
            return []
    if s.startswith("#") or (len(s) == 6 and all(c in "0123456789ABCDEFabcdef" for c in s)):
        return []
    if s.isdigit():
        return []
    return [s]


def _extract_dict_tags(value: dict) -> list[str]:
    """从嵌套 dict 中按已知键优先级提取标签，兜底遍历所有值。"""
    results = []

    # 第1轮：已知的 value-only key（直接提取值）
    known_value_keys = (
        "type", "name", "label",
        "属性", "属性名称", "属性标签", "标签",
        "部位", "style_name", "style",
        "description", "描述",
        "Atmosphere", "Expression", "Leg_Posture"
    )
    for key in known_value_keys:
        v = value.get(key)
        if v is not None:
            results.extend(extract_tag_names(v))

    # 第2轮：pose/position 结构字段
    for key in ("pose", "position", "body_position", "orientation"):
        v = value.get(key)
        if v is not None:
            results.extend(extract_tag_names(v))

    # 第3轮：中文语境键（图片属性、季节等）
    for key in ("图片属性", "属性值", "穿着方式",
                 "穿着方式/身体部位关系"):
        v = value.get(key)
        if v is not None:
            results.extend(extract_tag_names(v))

    # 第4轮：兜底 — 遍历所有值，通过递归确保过滤一致
    # 处理 {"宽松/修身": "修身"} 或 {"上衣": "黑色长袖"} 等非标准键
    if not results:
        for k, v in value.items():
            # 跳过纯英文 boolean 键（如 {'face': True}）
            if isinstance(k, str) and not any("一" <= c <= "鿿" for c in k):
                if isinstance(v, bool):
                    continue
            # 所有值统一通过递归 extract_tag_names 处理，复用长度/标点过滤
            results.extend(extract_tag_names(v))

    return results


def extract_tag_names(value: Any) -> list[str]:
    """从任意 AI 返回值中递归提取标签名称字符串。

    AI 模型可能返回:
      - 纯字符串: "坐姿"
      - 嵌套 dict: {"type": "坐姿", "position": ["沙发"]}
      - 混合列表
    此函数递归提取所有有意义的字符串值。
    """
    if isinstance(value, str):
        return _extract_str_tag(value.strip() or "")

    if isinstance(value, (int, float, bool)):
        return []

    if isinstance(value, dict):
        return _extract_dict_tags(value)

    if isinstance(value, list):
        results = []
        for item in value:
            results.extend(extract_tag_names(item))
        return results

    return []
