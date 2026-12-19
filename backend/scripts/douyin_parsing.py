"""抖音 URL 归一与 RENDER_DATA 解析纯函数（从 scraper_douyin.py 抽出）。"""

from __future__ import annotations

import json
import urllib.parse

from .scraper_common import DOUYIN_MEDIA_HOST, clean_media_url, is_content_image


def _parse_douyin_aweme_id(url: str) -> str | None:
    """从抖音内容页 URL 提取作品 ID（纯函数，供单测）。

    支持 https://www.douyin.com/video/{id}、/note/{id} 以及带查询串的变体；
    分享短链（v.douyin.com/xxx）无法在客户端解析出 ID，返回 None 由调用方跳过。

    Args:
        url: 抖音内容页 URL。

    Returns:
        作品 ID 字符串，无法解析时返回 None。
    """
    if not url:
        return None
    low = url.split("?")[0].rstrip("/")
    for kind in ("video", "note"):
        marker = f"/{kind}/"
        idx = low.find(marker)
        if idx >= 0:
            tail = low[idx + len(marker) :]
            seg = tail.split("/")[0] if "/" in tail else tail
            return seg or None
    return None


def _canonical_douyin_url(href: str) -> str | None:
    """把页面上的作品 href 归一化为规范详情页 URL（纯函数，供单测）。

    卡片 href 通常带 previous_item_id 等长查询串，规范化后才能跨次运行
    稳定去重。无法解析出作品 ID 时返回 None。

    Args:
        href: 页面上的作品 href。

    Returns:
        规范化后的详情页 URL，无法解析时返回 None。
    """
    clean = clean_media_url(href)
    if not clean or clean.startswith("blob:") or clean.startswith("javascript"):
        return None
    if "douyin.com" not in clean:
        return None
    kind_marker = ""
    for marker in ("/video/", "/note/"):
        if marker in clean:
            kind_marker = marker.rstrip("/")
            break
    if not kind_marker:
        return None
    aid = _parse_douyin_aweme_id(clean)
    if not aid:
        return None
    return f"{DOUYIN_MEDIA_HOST}{kind_marker}/{aid}"


def _normalize_douyin_media_url(src: str) -> str | None:
    """归一化抖音媒体 URL：补协议头 / 补主机前缀；blob 等不可下载地址返回 None。

    Args:
        src: 原始媒体 URL 字符串。

    Returns:
        归一化后的 URL，不可下载时返回 None。
    """
    s = clean_media_url(src)
    if not s or s.startswith("blob:") or s.startswith("javascript"):
        return None
    if s.startswith("/"):
        return DOUYIN_MEDIA_HOST + s
    if not s.startswith("http"):
        return None
    return s


def _find_douyin_aweme_data(node, depth: int = 0) -> dict | None:
    """在任意嵌套 JSON 中递归寻找抖音作品数据对象（depth 防御病态深嵌套）。

    Args:
        node: JSON 节点（dict / list）。
        depth: 当前递归深度（防御上限 12）。

    Returns:
        找到的作品数据对象（包含 "desc" 字段的 dict），未找到返回 None。
    """
    if depth > 12:
        return None
    if isinstance(node, dict):
        candidate = node.get("videoData") or node.get("aweme_detail") or node.get("awemeDetail")
        if isinstance(candidate, dict) and "desc" in candidate:
            return candidate
        for v in node.values():
            hit = _find_douyin_aweme_data(v, depth + 1)
            if hit:
                return hit
    elif isinstance(node, list):
        for v in node:
            hit = _find_douyin_aweme_data(v, depth + 1)
            if hit:
                return hit
    return None


def _extract_douyin_render_data(page) -> dict:
    """解析详情页内嵌的 RENDER_DATA SSR JSON，返回提取到的字段集合。

    RENDER_DATA 是 URL 编码的 JSON 文本节点，包含当前作品的完整数据：
    desc（正文）、video.play_addr（视频播放地址）、images（图集）、封面。
    解析失败静默返回空 dict，由后续 DOM 层兜底。

    Args:
        page: Playwright 页面对象。

    Returns:
        {"img_urls": [...], "video_urls": [...], "caption": str}
    """
    out: dict = {"img_urls": [], "video_urls": [], "caption": ""}
    try:
        raw = page.evaluate(
            "() => { const el = document.getElementById('RENDER_DATA'); return el ? el.textContent : ''; }"
        )
        if not raw:
            return out
        data = json.loads(urllib.parse.unquote(raw))
    except Exception:
        return out

    aweme = _find_douyin_aweme_data(data)
    if not aweme:
        return out

    out["caption"] = (aweme.get("desc") or "").strip()[:2000]

    vid = aweme.get("video") or {}
    # 封面图作为图片兜底（部分纯视频笔记只有这一张可用图）
    for cover_key in ("origin_cover", "cover"):
        url_list = ((vid.get(cover_key) or {}).get("url_list")) or []
        for u in url_list[:1]:
            normalized = _normalize_douyin_media_url(u)
            if normalized and is_content_image(normalized):
                out["img_urls"].append(normalized)
                break

    # 视频真实播放地址（play_addr 的 url_list 可能需要登录 Cookie 才可访问，
    # 与「抓到详情立即下载 + 浏览器 Cookie 鉴权」策略配套）
    for u in ((vid.get("play_addr") or {}).get("url_list")) or []:
        normalized = _normalize_douyin_media_url(u)
        if normalized:
            out["video_urls"].append(normalized)

    # 图集多图（仅图文笔记有 images 数组）
    for im in (aweme.get("images") or [])[:20]:
        for u in ((im or {}).get("url_list")) or []:
            normalized = _normalize_douyin_media_url(u)
            if normalized and is_content_image(normalized):
                out["img_urls"].append(normalized)
                break  # 每张图取第一个可用 CDN 地址即可
    return out
