"""小红书站内接口响应的纯解析函数（从 scraper_xhs_api.py 抽出）。

覆盖主页/笔记 URL、Cookie 映射、页面状态对象/JSON 提取与笔记详情归一化；
不发起网络请求，便于独立测试。
"""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlsplit

from .scraper_common import xhs_video_urls_from_page_state

XHS_WEB_HOST = "https://www.xiaohongshu.com"
_USER_ID_RE = re.compile(r"[A-Za-z0-9_-]+")


def user_id_of(profile_url: str) -> str:
    """从博主主页 URL 解析 user_id。

    非主页链接（笔记/搜索/话题）返回空串——接口只认
    ``/user/profile/{uid}``，混用会把笔记 ID 当 uid 传过去。

    Args:
        profile_url: 博主主页 URL（可带 xsec_token 等 query）。

    Returns:
        user_id；无法解析时返回空串。
    """
    path = (profile_url or "").split("?", 1)[0]
    if "/user/profile/" not in path:
        return ""
    uid = path.split("/user/profile/", 1)[1].split("/")[0].strip()
    return uid if _USER_ID_RE.fullmatch(uid) else ""


def cookie_dict(cookies, domain_hint: str = "xiaohongshu") -> dict[str, str]:
    """把各种 Cookie 形态归一成 ``{name: value}``。

    实际出现三种形态：``{name: value}``、``{name: {name, value, ...}}``
    （run_scraper 从 Playwright context 取）、``[{name, value, domain, ...}]``
    （storage/cookies/*.json 的导出格式）。

    Args:
        cookies: 上述任一形态。
        domain_hint: 只保留域名含该子串的条目。浏览器上下文含全站 Cookie，
            混入其他站点会让 x-s-common 与实际站点对不上。

    Returns:
        Cookie 字典。
    """
    result: dict[str, str] = {}
    if isinstance(cookies, dict):
        for name, value in cookies.items():
            if isinstance(value, dict):
                domain = str(value.get("domain") or "")
                if domain and domain_hint not in domain:
                    continue
                result[str(name)] = str(value.get("value") or "")
            else:
                result[str(name)] = str(value or "")
        return result
    for item in cookies or ():
        if not isinstance(item, dict) or not item.get("name"):
            continue
        domain = str(item.get("domain") or "")
        if domain and domain_hint not in domain:
            continue
        result[str(item["name"])] = str(item.get("value") or "")
    return result


def find_balanced_object(text: str, start: int) -> str:
    """从 ``text[start]``（必须是 ``{``）起做括号配平扫描，返回完整对象字面量。

    为什么不用正则：``\\{.*?\\}`` 非贪婪匹配会在第一个 ``}`` 收尾，嵌套对象会被
    截断；贪婪又会在下一个对象处越界。配平扫描（跳过字符串与转义）才能稳定取到
    对象真实边界。

    Args:
        text: 源文本。
        start: ``{`` 的下标。

    Returns:
        完整对象字面量（含首尾花括号）。

    Raises:
        ValueError: 未找到配平的结尾（HTML 被截断或页面结构变化）。
    """
    depth = 0
    in_str = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise ValueError("对象未闭合（页面结构变化或响应被截断）")


def extract_note_detail_state(html: str) -> dict:
    """从笔记详情页 HTML 取 ``noteDetailMap`` 子树。

    只切子树而非整份 ``__INITIAL_STATE__``：外层含 ``undefined`` 等 JS 字面量，
    整体解析需要字符串替换（脆弱且实测尾部仍有非法字面量）；``noteDetailMap``
    本身是干净 JSON，直接 ``json.loads`` 即可。

    Args:
        html: 详情页 HTML。

    Returns:
        ``{note_id: {"note": {...}, ...}}``；找不到或解析失败返回空字典。
    """
    key = '"noteDetailMap"'
    pos = html.find(key)
    if pos < 0:
        return {}
    brace = html.find("{", pos + len(key))
    if brace < 0:
        return {}
    try:
        blob = find_balanced_object(html, brace)
        data = json.loads(blob)
    except (ValueError, json.JSONDecodeError):
        # 页面结构变化/响应截断：降级为空，由调用方回退 Playwright
        return {}
    return data if isinstance(data, dict) else {}


def first_note_of(note_map: dict) -> dict:
    """从 ``noteDetailMap`` 取第一篇笔记数据。

    Args:
        note_map: ``extract_note_detail_state`` 的返回值。

    Returns:
        笔记字典（``note`` 子节点优先）；无数据返回空字典。
    """
    if not isinstance(note_map, dict) or not note_map:
        return {}
    first = next(iter(note_map.values()), None)
    if not isinstance(first, dict):
        return {}
    note = first.get("note")
    return note if isinstance(note, dict) else first


def note_url_of(note: dict) -> str:
    """笔记记录 → 站点笔记 URL（**不带 xsec_token**）。

    不带 token 是刻意的：该 URL 会作为 ``source_url`` 落库，token 会过期，
    存进去的地址很快就打不开；去 token 后与 ``note_id_of()`` 口径一致，
    也天然完成「同一篇笔记不同 token 只算一篇」的幂等。

    Args:
        note: ``user_posted`` 的笔记记录。

    Returns:
        笔记 URL；无 note_id 返回空串。
    """
    note_id = str(note.get("note_id") or "").strip()
    return f"{XHS_WEB_HOST}/explore/{note_id}" if note_id else ""


def note_ref_of(note_url: str) -> tuple[str, str, str]:
    """从笔记 URL 提取详情接口所需的 ``note_id`` / ``xsec_token`` / ``xsec_source``。

    搜索结果卡片与主页卡片的 href 都可能带 ``xsec_token`` 与
    ``xsec_source``；同一篇笔记不同入口 token 可能不同，但 note_id 稳定。
    缺失的 query 返回空串，由调用方决定是否跳过/回退。

    Args:
        note_url: 笔记 URL（可带 query）。

    Returns:
        ``(note_id, xsec_token, xsec_source)``。
    """
    raw = str(note_url or "").strip()
    if not raw:
        return "", "", ""
    path = urlsplit(raw).path.rstrip("/")
    note_id = path.split("/")[-1] if path else ""
    query = parse_qs(urlsplit(raw).query)
    token = str((query.get("xsec_token") or [""])[0])
    source = str((query.get("xsec_source") or [""])[0])
    return note_id, token, source


def parse_user_posted(payload: dict) -> tuple[list[dict], str, bool]:
    """解析 ``user_posted`` 响应。

    Args:
        payload: 接口返回的 JSON。

    Returns:
        ``(笔记列表, 下一页游标, 是否还有更多)``。
    """
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return [], "", False
    notes = [n for n in (data.get("notes") or []) if isinstance(n, dict)]
    return notes, str(data.get("cursor") or ""), bool(data.get("has_more"))


def video_state_of(note: dict) -> dict:
    """从笔记数据的 ``video`` 节点抽出视频状态（供无水印直链复用）。

    与 Playwright 路径从页面 state 抠出的结构保持一致，于是
    ``xhs_video_urls_from_page_state`` 可以原样复用（无水印原片优先）。

    Args:
        note: 笔记数据。

    Returns:
        ``{"originKey": str, "masters": [str, ...]}``。
    """
    video = note.get("video") or {}
    consumer = video.get("consumer") or {}
    stream = (video.get("media") or {}).get("stream") or {}
    masters: list[str] = []
    for item in stream.get("h264") or []:
        if not isinstance(item, dict):
            continue
        url = item.get("masterUrl") or item.get("master_url") or ""
        if url and url not in masters:
            masters.append(url)
    return {
        "originKey": str(consumer.get("originVideoKey") or ""),
        "masters": masters,
    }


def note_state_to_detail(note: dict) -> dict:
    """笔记数据 → 与 ``scraper_xhs.extract_note_detail`` **同形**的详情字典。

    保持同形是关键：``run_blogger_mode`` 的下载/入库/漏斗/日志全部复用，
    接口与 DOM 两个来源可互换。

    图片返回**原始** ``urlDefault``（不在这里展开原图候选链）——候选链由
    ``scraper_download.download_batch`` 统一展开，与 DOM 路径口径一致。

    Args:
        note: 笔记数据（``noteDetailMap`` 里的 ``note`` 节点）。

    Returns:
        ``{"img_urls": [...], "video_urls": [...], "caption": str, "tags": [...]}``。
    """
    images = note.get("imageList") or note.get("image_list") or []
    img_urls: list[str] = []
    for item in images:
        if not isinstance(item, dict):
            continue
        url = item.get("urlDefault") or item.get("url_default") or item.get("url") or ""
        if isinstance(url, str) and url.strip() and url not in img_urls:
            img_urls.append(url.strip())

    caption = str(note.get("desc") or note.get("title") or "")
    tags = [
        str(t.get("name")).strip()
        for t in (note.get("tagList") or note.get("tag_list") or [])
        if isinstance(t, dict) and str(t.get("name") or "").strip()
    ]
    return {
        "img_urls": img_urls,
        "video_urls": xhs_video_urls_from_page_state(video_state_of(note)),
        "caption": caption,
        "tags": tags,
    }
