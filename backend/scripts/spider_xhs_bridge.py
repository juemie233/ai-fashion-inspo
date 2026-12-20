"""Spider_XHS 外部采集桥接脚本（方案 A）。

本脚本放在后端仓库内，但由外部 Spider_XHS 独立虚拟环境的 Python 解释器执行：

    <spider_xhs_python> backend/scripts/spider_xhs_bridge.py \\
        --spider-dir <Spider_XHS 仓库> --mode search --query 穿搭 --limit 20 \\
        --output-dir <媒体输出目录> --manifest <manifest.json> \\
        --cookie-file <xiaohongshu_cookies.json>

设计约束：
- 不依赖后端 app.* / 不直接读写数据库，只输出标准化 manifest.json 与媒体文件；
- Cookie 只从文件或环境变量读取，不放在命令行参数里（避免进程列表泄露）；
- 单篇笔记失败只记录到 errors，不阻断整批；发生初始化/认证级错误时写错误
  manifest 并返回非零退出码；
- 兼容 Spider_XHS 的当前 API（XHS_Apis / XHSPcAuth），不修改外部仓库源码。
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
import traceback
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
_NOTE_PROFILE_PREFIX = "https://www.xiaohongshu.com/user/profile/"
_NOTE_EXPLORE_PREFIX = "https://www.xiaohongshu.com/explore/"
_LOGIN_COOKIE_MARKERS = ("web_session=", "a1=")

# 与 backend/scripts/scraper_common.py 的风控词汇保持一致；桥接脚本需运行在外部
# Python 3.10 环境，不能 import 后端模块（scraper_common 使用了 3.11+ 的 datetime.UTC）。
_BLOCK_SIGNALS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("captcha", ("请完成安全验证", "滑动验证", "拖动滑块", "安全验证", "验证码")),
    (
        "login_wall",
        (
            "登录后查看",
            "手机号登录",
            "扫码登录",
            "请先登录",
            "登录后查看更多",
            "登录已失效",
            "登录失效",
            "登录已过期",
            "请重新登录",
            "未登录",
        ),
    ),
    (
        "rate_limit",
        ("访问频繁", "操作过于频繁", "请求过于频繁", "系统繁忙", "请稍后再试", "访问过快"),
    ),
    ("account_risk", ("账号异常", "安全限制", "设备异常", "账号已被", "账号风险")),
)
_FATAL_BLOCK_KINDS = frozenset({"captcha", "login_wall", "rate_limit", "account_risk"})
_BLOCK_MESSAGES = {
    "captcha": "小红书要求完成安全验证（滑块/验证码）",
    "login_wall": "小红书登录态失效（登录墙）",
    "rate_limit": "小红书提示访问频繁（已触发限流）",
    "account_risk": "小红书提示账号/设备异常（已触发账号级风控）",
}


def _classify_block_message(text: str) -> str:
    """从接口错误/异常文本识别小红书风控类型（未命中返回空串）。"""
    value = str(text or "")
    for kind, signals in _BLOCK_SIGNALS:
        if any(signal in value for signal in signals):
            return kind
    return ""


def _sleep_between_notes(args: argparse.Namespace) -> None:
    """按配置的随机区间睡眠，降低连续请求触发风控的风险。"""
    low = max(0.0, float(getattr(args, "delay_min", 1.5) or 0))
    high = max(0.0, float(getattr(args, "delay_max", 3.5) or 0))
    if high < low:
        low, high = high, low
    if high <= 0:
        return
    time.sleep(random.uniform(low, high))


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Spider_XHS 外部桥接：按链接/搜索/博主采集并输出 manifest.json"
    )
    parser.add_argument(
        "--spider-dir",
        required=True,
        help="Spider_XHS 仓库目录（需包含 apis/xhs_pc_apis.py）",
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=("note", "search", "user", "likes", "collects", "comments"),
        help="采集模式",
    )
    parser.add_argument(
        "--url",
        action="append",
        default=[],
        help="笔记链接 / 博主主页链接（可重复传入；note/comments 必需）",
    )
    parser.add_argument(
        "--query",
        default="",
        help="搜索关键词（search 模式必需）",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="最多采集多少篇笔记（默认 20，范围由调用方校验）",
    )
    parser.add_argument(
        "--sort-type",
        type=int,
        default=0,
        help="搜索排序：0 综合 1 最新 2 最多点赞 3 最多评论 4 最多收藏",
    )
    parser.add_argument(
        "--note-type",
        type=int,
        default=0,
        help="搜索类型：0 不限 1 视频 2 图文",
    )
    parser.add_argument(
        "--output-dir",
        required=True,
        help="媒体文件输出目录（由后端创建，位于 storage 下）",
    )
    parser.add_argument(
        "--manifest",
        required=True,
        help="标准化结果 manifest.json 输出路径",
    )
    parser.add_argument(
        "--cookie-file",
        default="",
        help="小红书 Cookie JSON/文本文件（优先）；也支持环境变量 SPIDER_XHS_COOKIE/COOKIES",
    )
    parser.add_argument(
        "--delay-min",
        type=float,
        default=1.5,
        help="每篇笔记之间的最小随机延时（秒，默认 1.5）",
    )
    parser.add_argument(
        "--delay-max",
        type=float,
        default=3.5,
        help="每篇笔记之间的最大随机延时（秒，默认 3.5）",
    )
    parser.add_argument(
        "--proxies",
        default="",
        help="可选：代理 JSON 对象（或设置环境变量 SPIDER_XHS_PROXIES）",
    )
    return parser.parse_args(argv)


def _cookie_header_from_data(data: Any) -> str:
    """把 Cookie 文件的 JSON（数组/字典）转成请求头需要的 name=value; ... 字符串。"""
    if isinstance(data, str):
        return data.strip()
    if isinstance(data, dict) and isinstance(data.get("cookies"), list):
        data = data["cookies"]

    parts: list[str] = []
    if isinstance(data, dict):
        for name, value in data.items():
            if isinstance(value, dict):
                domain = str(value.get("domain") or "")
                if domain and "xiaohongshu" not in domain:
                    continue
                val = value.get("value")
            else:
                val = value
            if str(name).strip() and val is not None:
                parts.append(f"{str(name).strip()}={val}")
        return "; ".join(parts)

    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            domain = str(item.get("domain") or "")
            if domain and "xiaohongshu" not in domain:
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            parts.append(f"{name}={item.get('value') or ''}")
        return "; ".join(parts)
    return ""


def _load_cookie(cookie_file: str) -> str:
    """读取 Cookie 文件或环境变量，返回 Cookie 请求头字符串。"""
    raw = ""
    path = Path(cookie_file) if cookie_file else None
    if path is not None and path.is_file():
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            try:
                raw = _cookie_header_from_data(json.loads(text))
            except ValueError:
                raw = text
    if not raw:
        env_value = (
            os.environ.get("SPIDER_XHS_COOKIE") or os.environ.get("COOKIES") or ""
        ).strip()
        if env_value:
            try:
                raw = _cookie_header_from_data(json.loads(env_value))
            except ValueError:
                raw = env_value
    if not raw:
        raise RuntimeError(
            "未提供小红书 Cookie：请在采集管理页导入/一键获取 Cookie，"
            "或通过 --cookie-file / SPIDER_XHS_COOKIE 提供"
        )
    if not any(marker in raw for marker in _LOGIN_COOKIE_MARKERS):
        raise RuntimeError("小红书 Cookie 缺少登录态字段（web_session/a1），请重新获取")
    return raw


def _parse_proxies(value: str) -> dict[str, Any] | None:
    text = (value or os.environ.get("SPIDER_XHS_PROXIES") or "").strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise RuntimeError(f"--proxies 不是合法 JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError("--proxies 必须是 JSON 对象（例如 {\"http\": \"...\"}）")
    return parsed


def _load_api(spider_dir: str, cookie: str) -> Any:
    """加载外部 Spider_XHS 的 XHS_Apis（先做目录合法性检查）。"""
    base = Path(spider_dir).expanduser().resolve()
    if not (base / "apis" / "xhs_pc_apis.py").is_file():
        raise RuntimeError(
            f"Spider_XHS 目录无效（缺少 apis/xhs_pc_apis.py）: {base}"
        )
    if str(base) not in sys.path:
        sys.path.insert(0, str(base))
    from apis.xhs_pc_apis import XHS_Apis  # type: ignore[import-not-found]
    from xhs_utils.xhs_pc import XHSPcAuth  # type: ignore[import-not-found]

    auth = XHSPcAuth.from_cookie(cookie)
    return XHS_Apis(auth)


def _unpack_api_result(result: Any, action: str) -> Any:
    """统一解包 Spider_XHS 的 ``(success, msg, payload)`` 返回值。"""
    if isinstance(result, tuple) and len(result) >= 2:
        success = bool(result[0])
        message = str(result[1] or "")
        payload = result[2] if len(result) >= 3 else None
        if not success:
            raise RuntimeError(f"{action} 失败: {message or '未知错误'}")
        return payload
    return result


def _extract_note_refs(payload: Any) -> list[dict[str, str]]:
    """从搜索/主页/点赞/收藏接口返回中提取 (note_id, xsec_token) 列表。"""
    refs: list[dict[str, str]] = []
    seen: set[str] = set()

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("model_type") == "note" or "note_card" in node or "note_id" in node:
                note_id = str(node.get("id") or node.get("note_id") or "").strip()
                if note_id and note_id not in seen:
                    seen.add(note_id)
                    refs.append({
                        "note_id": note_id,
                        "xsec_token": str(
                            node.get("xsec_token")
                            or node.get("xsecToken")
                            or ""
                        ),
                    })
                    return
            for key in ("data", "items", "notes", "note_list", "list", "users"):
                if key in node:
                    _walk(node[key])
            return
        if isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(payload)
    return refs


def _note_url_of(ref: dict[str, str]) -> str:
    token = ref.get("xsec_token") or ""
    if token:
        return f"{_NOTE_EXPLORE_PREFIX}{ref['note_id']}?xsec_token={token}"
    return f"{_NOTE_EXPLORE_PREFIX}{ref['note_id']}"


def _resolve_profile_url(value: str) -> str:
    raw = (value or "").strip()
    if raw.startswith(("http://", "https://")):
        return raw
    if raw:
        return f"{_NOTE_PROFILE_PREFIX}{raw}"
    raise RuntimeError("缺少博主主页链接或 user_id")


def _extract_video_url(card: dict[str, Any]) -> str | None:
    video_info = card.get("video") or {}
    if not isinstance(video_info, dict):
        return None
    stream_map = (video_info.get("media") or {}).get("stream") or {}
    if isinstance(stream_map, dict):
        preferred = ["h264", "EF4", "h265", "EF5"]
        codecs = preferred + [k for k in stream_map if k not in preferred]
        for codec in codecs:
            for stream in stream_map.get(codec) or []:
                if not isinstance(stream, dict):
                    continue
                url = (
                    stream.get("master_url")
                    or stream.get("masterUrl")
                    or stream.get("url")
                    or next(iter(stream.get("backup_urls") or []), None)
                )
                if url:
                    return str(url)
    consumer = video_info.get("consumer")
    if isinstance(consumer, dict):
        origin_key = consumer.get("origin_video_key") or consumer.get("originVideoKey")
        if origin_key:
            return f"https://sns-video-bd.xhscdn.com/{origin_key}"
    return None


def _extract_image_urls(card: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    for image in card.get("image_list") or []:
        if not isinstance(image, dict):
            continue
        url = ""
        infos = image.get("info_list") or []
        if isinstance(infos, list) and infos:
            for idx in (1, len(infos) - 1, 0):
                if 0 <= idx < len(infos) and isinstance(infos[idx], dict):
                    candidate = (
                        infos[idx].get("url")
                        or infos[idx].get("url_default")
                        or infos[idx].get("urlDefault")
                    )
                    if candidate:
                        url = str(candidate)
                        break
        if not url:
            url = str(
                image.get("url_default")
                or image.get("urlDefault")
                or image.get("url")
                or ""
            )
        if url and url not in urls:
            urls.append(url)
    return urls


def _normalize_note(item: dict[str, Any], note_url: str) -> dict[str, Any]:
    """把 Spider_XHS 的原始 note item 归一成 manifest 结构（容错缺字段）。"""
    card = item.get("note_card") if isinstance(item.get("note_card"), dict) else {}
    if not card and isinstance(item, dict):
        card = item
    note_id = str(item.get("id") or item.get("note_id") or "").strip()
    if not note_id:
        raise RuntimeError("笔记缺少 note_id")
    raw_type = str(card.get("type") or item.get("note_type") or "").lower()
    is_video = raw_type in ("video", "视频") or bool(card.get("video"))
    note_type = "视频" if is_video else "图集"
    user = card.get("user") if isinstance(card.get("user"), dict) else {}
    interact = (
        card.get("interact_info")
        if isinstance(card.get("interact_info"), dict)
        else {}
    )
    image_list = _extract_image_urls(card)
    video_addr = _extract_video_url(card) if is_video else None
    tags: list[str] = []
    for tag in card.get("tag_list") or []:
        if isinstance(tag, dict) and tag.get("name"):
            name = str(tag["name"]).strip()
            if name and name not in tags:
                tags.append(name)
    title = str(card.get("title") or "").strip()
    desc = str(card.get("desc") or "").strip()
    user_id = str(user.get("user_id") or item.get("user_id") or "").strip()
    return {
        "note_id": note_id,
        "note_url": note_url,
        "note_type": note_type,
        "title": title or "无标题",
        "desc": desc,
        "user_id": user_id,
        "nickname": str(
            user.get("nickname") or item.get("nickname") or ""
        ).strip(),
        "home_url": f"{_NOTE_PROFILE_PREFIX}{user_id}" if user_id else "",
        "tags": tags,
        "image_list": image_list,
        "video_addr": video_addr,
        "video_cover": image_list[0] if is_video and image_list else None,
        "interact_info": {
            "liked_count": str(
                interact.get("liked_count") or interact.get("likedCount") or ""
            ),
            "collected_count": str(
                interact.get("collected_count")
                or interact.get("collectedCount")
                or ""
            ),
            "comment_count": str(
                interact.get("comment_count") or interact.get("commentCount") or ""
            ),
            "share_count": str(
                interact.get("share_count") or interact.get("shareCount") or ""
            ),
        },
        "upload_time": card.get("time"),
        "ip_location": card.get("ip_location") or "",
    }


def _download_media_file(url: str, dest: Path, timeout: float = 60.0) -> None:
    """下载单个媒体文件到目标路径（先写 .part 临时文件再原子替换）。"""
    # 已存在非空目标直接跳过：必须在 import requests 之前判断——桥接脚本在外部
    # Spider_XHS 虚拟环境运行（那里有 requests），后端 CI 测试环境不装该包；
    # 否则连「跳过下载」路径也会因缺包失败（CI run #50564838291 回归）。
    if dest.exists() and dest.stat().st_size > 0:
        return
    import requests

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Referer": "https://www.xiaohongshu.com/",
    }
    try:
        with requests.get(
            url, headers=headers, stream=True, timeout=timeout
        ) as response:
            response.raise_for_status()
            with open(tmp, "wb") as handle:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        handle.write(chunk)
        if not tmp.exists() or tmp.stat().st_size <= 0:
            raise RuntimeError("下载结果为空")
        tmp.replace(dest)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _download_note_media(note: dict[str, Any], output_dir: Path) -> list[dict[str, str]]:
    """下载一篇笔记的媒体文件，返回 manifest.media_files（路径相对 output_dir）。"""
    note_dir = output_dir / note["note_id"]
    media_files: list[dict[str, str]] = []
    if note["note_type"] == "视频":
        video_url = note.get("video_addr")
        if not video_url:
            raise RuntimeError("视频笔记缺少 video_addr")
        dest = note_dir / "video.mp4"
        _download_media_file(str(video_url), dest)
        media_files.append({
            "path": dest.relative_to(output_dir).as_posix(),
            "type": "video",
            "url": str(video_url),
        })
        return media_files

    images = note.get("image_list") or []
    if not images:
        raise RuntimeError("图文笔记缺少 image_list")
    for index, image_url in enumerate(images):
        dest = note_dir / f"image_{index:02d}.jpg"
        _download_media_file(str(image_url), dest)
        media_files.append({
            "path": dest.relative_to(output_dir).as_posix(),
            "type": "image",
            "url": str(image_url),
        })
    return media_files


def _fetch_note(
    api: Any, url: str, output_dir: Path, *, proxies: dict[str, Any] | None
) -> dict[str, Any]:
    """拉取单篇笔记详情并下载媒体。"""
    result = api.get_note_info(url, proxies=proxies)
    payload = _unpack_api_result(result, f"获取笔记 {url}")
    data = payload.get("data") if isinstance(payload, dict) else {}
    items = data.get("items") if isinstance(data, dict) else []
    if not isinstance(items, list) or not items:
        raise RuntimeError("接口未返回 items")
    raw_item = next(
        (
            item
            for item in items
            if isinstance(item, dict) and item.get("note_card")
        ),
        items[0],
    )
    if not isinstance(raw_item, dict):
        raise RuntimeError("笔记 item 不是对象")
    note = _normalize_note({**raw_item, "url": url}, url)
    note["media_files"] = _download_note_media(note, output_dir)
    note.pop("image_list", None)
    note.pop("video_addr", None)
    note.pop("video_cover", None)
    return note


def _collect_note_urls(
    api: Any,
    args: argparse.Namespace,
    *,
    proxies: dict[str, Any] | None,
) -> list[str]:
    """按模式收集待抓取笔记 URL 列表。"""
    limit = max(1, int(args.limit or 20))
    urls: list[str] = []
    if args.mode == "note":
        urls = [str(u).strip() for u in (args.url or []) if str(u).strip()]
        if not urls:
            raise RuntimeError("note 模式必须提供 --url")
        return list(dict.fromkeys(urls))[:limit]

    if args.mode == "search":
        query = (args.query or "").strip()
        if not query:
            raise RuntimeError("search 模式必须提供 --query")
        result = api.search_some_note(
            query,
            limit,
            int(args.sort_type),
            int(args.note_type),
            0,
            0,
            0,
            "",
            proxies=proxies,
        )
        payload = _unpack_api_result(result, f"搜索关键词「{query}」")
        refs = _extract_note_refs(payload)
        return [_note_url_of(ref) for ref in refs[:limit]]

    target = ""
    if args.url:
        target = _resolve_profile_url(str(args.url[0]))
    if not target:
        raise RuntimeError(f"{args.mode} 模式必须提供 --url")
    return _collect_profile_note_urls(api, args.mode, target, limit, args, proxies)


def _collect_profile_note_urls(
    api: Any,
    mode: str,
    target: str,
    limit: int,
    args: argparse.Namespace,
    proxies: dict[str, Any] | None,
) -> list[str]:
    """按 limit 主动分页拉取博主笔记/喜欢/收藏（避免外部 get_user_all_* 全量翻页）。

    外部 Spider_XHS 的 ``get_user_all_*`` 内部会一直翻页到 ``has_more=false``，
    即使只需要少量笔记也会把整个列表拉完；这里改走分页级接口，达到 limit 即停止。
    """
    parsed = urlparse(target)
    user_id = parsed.path.rstrip("/").split("/")[-1].strip()
    if not user_id:
        raise RuntimeError(f"无法从链接解析 user_id：{target}")
    query = parse_qs(parsed.query)
    xsec_token = (query.get("xsec_token") or [""])[0]
    default_source = "pc_user" if mode == "likes" else "pc_search"
    xsec_source = (query.get("xsec_source") or [default_source])[0]

    if mode == "user":
        fetch_name = "get_user_note_info"
        fallback_name = "get_user_all_notes"
    elif mode == "likes":
        fetch_name = "get_user_like_note_info"
        fallback_name = "get_user_all_like_note_info"
    else:
        fetch_name = "get_user_collect_note_info"
        fallback_name = "get_user_all_collect_note_info"

    fetch = getattr(api, fetch_name, None)
    if not callable(fetch):
        # 兼容旧版 Spider_XHS：没有分页级方法时才退回全量接口（并在日志中提示）
        fallback = getattr(api, fallback_name, None)
        if not callable(fallback):
            raise RuntimeError(f"Spider_XHS API 缺少 {fetch_name}，无法按 limit 采集")
        print(
            f"[spider_xhs] 警告：外部库缺少 {fetch_name}，回退全量接口（limit 仅做结果截断）",
            flush=True,
        )
        payload = _unpack_api_result(
            fallback(target, proxies=proxies), f"获取用户列表 {target}"
        )
        return [_note_url_of(ref) for ref in _extract_note_refs(payload)[:limit]]

    refs: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    seen_cursors: set[str] = {""}
    cursor = ""
    pages = 0
    while len(refs) < limit:
        if pages > 0:
            _sleep_between_notes(args)
        success, message, payload = fetch(
            user_id, cursor, xsec_token, xsec_source, proxies
        )
        if not success:
            raise RuntimeError(f"获取用户列表 {target} 失败: {message or '未知错误'}")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise RuntimeError(f"获取用户列表 {target} 返回结构异常（缺少 data）")
        notes = data.get("notes")
        notes = notes if isinstance(notes, list) else []
        for ref in _extract_note_refs(notes):
            if ref["note_id"] in seen_ids:
                continue
            seen_ids.add(ref["note_id"])
            refs.append(ref)
            if len(refs) >= limit:
                break
        pages += 1
        next_cursor = str(data.get("cursor") or "")
        has_more = bool(data.get("has_more"))
        if (
            not notes
            or not has_more
            or not next_cursor
            or next_cursor in seen_cursors
        ):
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    return [_note_url_of(ref) for ref in refs[:limit]]


def _write_manifest(manifest_path: Path, manifest: dict[str, Any]) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = manifest_path.with_name(manifest_path.name + ".tmp")
    tmp.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    tmp.replace(manifest_path)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    output_dir = Path(args.output_dir).expanduser().resolve()
    manifest_path = Path(args.manifest).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "version": 1,
        "mode": args.mode,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "notes": [],
        "comments": [],
        "errors": [],
    }
    try:
        # 先落一份空 manifest，保证 0 篇结果或提前退出时后端也不会读到缺失/陈旧文件
        _write_manifest(manifest_path, manifest)
        cookie = _load_cookie(args.cookie_file)
        proxies = _parse_proxies(args.proxies)
        api = _load_api(args.spider_dir, cookie)
        if args.mode == "comments":
            if not args.url:
                raise RuntimeError("comments 模式必须提供 --url")
            url = str(args.url[0]).strip()
            payload = _unpack_api_result(
                api.get_note_all_comment(url, proxies=proxies),
                f"获取评论 {url}",
            )
            if not isinstance(payload, list):
                raise RuntimeError(
                    f"评论接口返回格式异常（期望列表，实际 {type(payload).__name__}）"
                )
            manifest["note_url"] = url
            manifest["comments"] = payload
            manifest["comments_count"] = len(manifest["comments"])
            _write_manifest(manifest_path, manifest)
            print(f"[spider_xhs] 评论采集完成: {manifest['comments_count']} 条", flush=True)
            return 0

        urls = _collect_note_urls(api, args, proxies=proxies)
        print(f"[spider_xhs] 待处理笔记 {len(urls)} 篇", flush=True)
        seen_urls: set[str] = set()
        for index, url in enumerate(urls, 1):
            if url in seen_urls:
                continue
            seen_urls.add(url)
            if index > 1:
                _sleep_between_notes(args)
            try:
                note = _fetch_note(api, url, output_dir, proxies=proxies)
                manifest["notes"].append(note)
                print(
                    f"[spider_xhs] {index}/{len(urls)} 完成: "
                    f"{note['note_id']} {note['note_type']} "
                    f"媒体 {len(note.get('media_files') or [])} 个",
                    flush=True,
                )
            except Exception as exc:  # noqa: BLE001 —— 单篇失败不影响整批
                kind = _classify_block_message(str(exc))
                if kind in _FATAL_BLOCK_KINDS:
                    # 致命风控立即终止整轮，避免继续请求加重风控
                    raise
                manifest["errors"].append({
                    "url": url,
                    "error": f"{type(exc).__name__}: {exc}",
                })
                print(
                    f"[spider_xhs] {index}/{len(urls)} 失败: {url} — {exc}",
                    flush=True,
                )
            _write_manifest(manifest_path, manifest)
        _write_manifest(manifest_path, manifest)
        print(
            f"[spider_xhs] 完成: notes={len(manifest['notes'])} "
            f"errors={len(manifest['errors'])}",
            flush=True,
        )
        return 0
    except Exception as exc:  # noqa: BLE001 —— 写错误 manifest 后返回非零由后端展示
        kind = _classify_block_message(str(exc))
        if kind in _FATAL_BLOCK_KINDS:
            manifest["error"] = f"{_BLOCK_MESSAGES[kind]}：{type(exc).__name__}: {exc}"
        else:
            manifest["error"] = f"{type(exc).__name__}: {exc}"
        manifest["traceback"] = traceback.format_exc()[-2000:]
        try:
            _write_manifest(manifest_path, manifest)
        except OSError:
            pass
        print(f"[spider_xhs] 失败: {manifest['error']}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
