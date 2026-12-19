"""小红书笔记 URL/卡片解析纯函数（从 scraper_xhs.py 抽出）。

仅依赖页面元素查询与 URL 归一，不包含浏览器启动/滚动/下载等流程。
"""

from __future__ import annotations


from .scraper_common import clean_media_url
from .scraper_xhs_api import note_ref_of


"""笔记详情路径特征：只认这两类；用户主页 / 搜索词 / 话题页都不是笔记。"""
XHS_NOTE_PATH_HINTS = ("/explore/", "/discovery/item/")


def canonical_note_url(href: str) -> str:
    """卡片 href → 笔记详情 URL；非笔记链接返回空串。

    保留 query：详情页必须带 xsec_token / xsec_source 才能打开，
    因此这里只补全协议与域名，是否重复交给 :func:`note_id_of` 判定。

    Args:
        href: 卡片内 <a> 的 href（可能是相对路径）。

    Returns:
        绝对 URL；非笔记链接返回空串。
    """
    href = clean_media_url(href)
    if not href:
        return ""
    url = href if href.startswith("http") else f"https://www.xiaohongshu.com{href}"
    path = url.split("?", 1)[0]
    if not any(hint in path for hint in XHS_NOTE_PATH_HINTS):
        return ""
    return url


def note_id_of(note_url: str) -> str:
    """从笔记 URL 取平台笔记 ID（去 query 后的末段）。

    卡片 href 带 xsec_token，同一篇笔记在不同轮次 / 不同位置拿到的 token
    可能不同——按原始 URL 串去重会把同一篇笔记重复采集、重复下载
    （这正是 MediaCrawler 用 note_id + cursor 做分页幂等的理由）。

    Args:
        note_url: 笔记 URL（可带 query）。

    Returns:
        笔记 ID；无法解析时返回空串。
    """
    path = (note_url or "").split("?", 1)[0].rstrip("/")
    return path.split("/")[-1] if path else ""


def _read_video_state(page) -> dict:
    """从详情页 window.__INITIAL_STATE__ 读取视频原片 key 与水印流地址。

    DOM 里的 `<video src>` 是**带水印**的流；无水印原片的 key 只存在于页面
    状态里。页面状态含 JS 字面量 undefined（不是合法 JSON），所以在页面上下文
    内求值并只回传需要的字段——既避开「字符串替换 undefined 再 json.loads」
    的脆弱做法，也不用把整个 state 序列化到 Python。

    Args:
        page: Playwright 页面对象。

    Returns:
        {"originKey": str, "masters": [str, ...]}；解析失败返回空字典。
    """
    try:
        state = page.evaluate(
            """() => {
                try {
                    const s = window.__INITIAL_STATE__;
                    const noteNode = (s && s.note) || {};
                    const map = noteNode.noteDetailMap || noteNode.note_detail_map || {};
                    const first = Object.values(map)[0] || {};
                    const note = first.note || first;
                    const video = (note && note.video) || {};
                    const consumer = video.consumer || {};
                    const h264 = (((video.media || {}).stream) || {}).h264 || [];
                    return {
                        originKey: consumer.originVideoKey || consumer.origin_video_key || '',
                        masters: Array.isArray(h264)
                            ? h264.map(x => (x && (x.masterUrl || x.master_url)) || '').filter(Boolean)
                            : [],
                    };
                } catch (e) {
                    return null;
                }
            }"""
        )
    except Exception:
        return {}
    return state if isinstance(state, dict) else {}


def extract_image_pairs_from_cards(
    cards,
    need_pairs: int,
    seen_urls: set[str],
    seen_note_ids: set[str],
    counters: dict,
) -> list[tuple[str, str]]:
    """从笔记卡片提取 (笔记 URL, 图片 CDN URL)，带分页幂等与超额截断。

    对齐 MediaCrawler 的分页状态机实践——分页/滚动过程中重叠部分必须对
    「同一实体的不同表示」做归一化去重（其 API 侧是 note_id + cursor，
    DOM 侧则是去 xsec_token 后的笔记 ID）：

    - 非笔记卡片过滤：相关搜索 / 热搜 / 用户卡片没有笔记详情路径，直接跳过
    - note_id 幂等：同一篇笔记不同 token 只处理一次（seen_note_ids）
    - 图片 URL 幂等：滚动重叠区域的同图只取一次（seen_urls）
    - 超额截断：够 need_pairs 张即停，不把整页图片全拉下来

    counters 为调用方传入的计数器字典（原地累加，用于漏斗日志）：
    non_note / dup_note / without_img / with_img / small / icon / dup_img。

    Args:
        cards: 卡片元素列表。
        need_pairs: 需要的图片数量上限（超额截断）。
        seen_urls: 已采集的图片 URL 集合（跨轮次复用）。
        seen_note_ids: 已采集的笔记 ID 集合（跨轮次复用）。
        counters: 漏斗计数器（原地修改）。

    Returns:
        (笔记 URL, 图片 URL) 列表。
    """
    pairs: list[tuple[str, str]] = []

    def _bump(key: str) -> None:
        counters[key] = counters.get(key, 0) + 1

    for card in cards:
        if len(pairs) >= need_pairs:
            break
        try:
            link_el = card.query_selector("a")
            href = (link_el.get_attribute("href") if link_el else "") or ""
            note_url = canonical_note_url(href)
            if not note_url:
                _bump("non_note")
                continue
            note_id = note_id_of(note_url)
            if note_id in seen_note_ids:
                _bump("dup_note")
                continue
            # 立即登记已见（无图片的卡片同样登记）：滚动到新内容时会重扫整页
            # 卡片，不立刻登记会让「无图卡片」在每轮被重复计数
            seen_note_ids.add(note_id)

            # 从每张卡片中提取所有图片（轮播帖含多图）
            imgs = card.query_selector_all("img")
            if not imgs:
                _bump("without_img")
                continue
            _bump("with_img")

            for img in imgs:
                src = img.get_attribute("src") or img.get_attribute("data-src") or ""
                if not src or not src.startswith("http"):
                    continue
                # 过滤图标类 URL
                if any(k in src.lower() for k in ("icon", "avatar", "logo", "favicon", "emoji")):
                    _bump("icon")
                    continue
                # 过滤小尺寸（< 100px 任意边）
                w = img.get_attribute("width") or ""
                h = img.get_attribute("height") or ""
                try:
                    if w and h and (int(w) < 100 or int(h) < 100):
                        _bump("small")
                        continue
                except ValueError:
                    pass
                if src in seen_urls:
                    _bump("dup_img")
                    continue
                seen_urls.add(src)
                pairs.append((note_url, src))
        except Exception:
            continue
    return pairs


def _card_cover_url(card, counters: dict) -> str:
    """取卡片首张可用内容图（封面），同时累计图标/小图过滤计数。"""
    try:
        imgs = card.query_selector_all("img")
    except Exception:
        return ""
    for img in imgs:
        try:
            src = img.get_attribute("src") or img.get_attribute("data-src") or ""
        except Exception:
            continue
        if not src or not src.startswith("http"):
            continue
        if any(k in src.lower() for k in ("icon", "avatar", "logo", "favicon", "emoji")):
            counters["icon"] = counters.get("icon", 0) + 1
            continue
        w = img.get_attribute("width") or ""
        h = img.get_attribute("height") or ""
        try:
            if w and h and (int(w) < 100 or int(h) < 100):
                counters["small"] = counters.get("small", 0) + 1
                continue
        except ValueError:
            pass
        return src
    return ""


def extract_note_refs_from_cards(
    cards,
    max_notes: int,
    seen_note_ids: set[str],
    counters: dict,
) -> list[dict]:
    """从搜索卡片提取笔记引用（note_id / xsec_token / xsec_source / 封面）。

    搜索卡片只渲染封面，详情页才有多图与视频；这里只负责拿到可用于
    ``XhsApiScraper.note_detail`` 的引用，并把封面作为详情失败时的兜底。
    按 note_id 去重，保留首次出现的 token。
    """
    refs: list[dict] = []

    def _bump(key: str) -> None:
        counters[key] = counters.get(key, 0) + 1

    for card in cards:
        if len(refs) >= max_notes:
            break
        try:
            link_el = card.query_selector("a")
            href = (link_el.get_attribute("href") if link_el else "") or ""
            note_url = canonical_note_url(href)
            if not note_url:
                _bump("non_note")
                continue
            note_id = note_id_of(note_url)
            if not note_id:
                _bump("non_note")
                continue
            if note_id in seen_note_ids:
                _bump("dup_note")
                continue
            seen_note_ids.add(note_id)

            cover_url = _card_cover_url(card, counters)
            if cover_url:
                _bump("with_img")
            else:
                _bump("without_img")
            _, xsec_token, xsec_source = note_ref_of(note_url)
            refs.append(
                {
                    "note_url": note_url,
                    "note_id": note_id,
                    "xsec_token": xsec_token,
                    "xsec_source": xsec_source,
                    "cover_url": cover_url,
                }
            )
        except Exception:
            _bump("card_error")
            continue
    return refs
