"""小红书站内接口采集：xhshow 纯 Python 签名，不打开详情页拿全量图片。

为什么需要本模块（补强原有 Playwright 详情页路径）：

  - 搜索/主页卡片只渲染 1 张封面，轮播图（3~9 张）只在详情页出现
  - Playwright `goto` 详情页在**渲染层**触发风控：xsec_token 失效被重定向 404、
    频繁访问触发「扫码后再手机查看」（见 TODO.md「小红书多图与视频采集」）

本模块改走两条服务端路径，全程不渲染页面：

  1. ``user_posted`` 接口 → 博主全部笔记（note_id / xsec_token / 分页游标）
  2. 笔记详情页 HTML 的 ``window.__INITIAL_STATE__.noteDetailMap``
     → 完整 ``imageList``（轮播图全量）+ desc / tagList / video

签名由 ``xhshow``（MIT，纯 Python 实现 x-s / x-s-common）本地生成：无浏览器、
无 Tampermonkey 用户脚本、无 TLS 指纹伪装。

实测约束（改动前先读，否则会退回 HTTP 406）：

  1. **签名串必须与请求串逐字节一致**。GET 必须用 ``Xhshow.build_url()`` 拼出
     完整 URL 后原样请求——把 params 交给 httpx 拼会把逗号编码成 ``%2C``，而签名
     按原文计算 → 签名失配 → 406（已实测）。
  2. ``noteDetailMap`` 子树是**干净 JSON**，直接 ``json.loads`` 即可；不要对整个
     ``__INITIAL_STATE__`` 做 ``undefined → null`` 字符串替换——外层 state 尾部
     仍有非法字面量，替换后依然解析失败（已实测），项目既有注释也把该做法标为脆弱。
  3. 图片 URL 的 ``notes_pre_post/`` 等中间路径段必须保留，否则原图 CDN 404
     （见 ``scraper_common.xhs_image_trace_id``）。
  4. ``feed`` 接口（POST）即使body字节与签名一致仍返回 406，本模块不使用它。

失败策略：本模块是「更优路径」而非「唯一路径」。未安装 xhshow 等能力缺失时
由调用方回退 Playwright；接口调用失败由调用方按风控口径止损（搜索模式回退
卡片封面，博主模式直接失败），避免在限流时自动打开详情页继续加压。
"""

import time
from urllib.parse import quote

import httpx

from .xhs_api_parsing import (
    XHS_WEB_HOST as XHS_WEB_HOST,
    _USER_ID_RE as _USER_ID_RE,
    cookie_dict as cookie_dict,
    extract_note_detail_state as extract_note_detail_state,
    find_balanced_object as find_balanced_object,
    first_note_of as first_note_of,
    note_ref_of as note_ref_of,
    note_state_to_detail as note_state_to_detail,
    note_url_of as note_url_of,
    parse_user_posted as parse_user_posted,
    user_id_of as user_id_of,
    video_state_of as video_state_of,
)
from .scraper_common import (
    ScraperBlockedError,
    _rdsleep,
    match_xhs_block_text,
)

try:  # 可选依赖：缺失时回退 Playwright（CI / 未升级环境不应因此崩溃）
    from xhshow import Xhshow

    _HAS_XHSHOW = True
except ImportError:  # pragma: no cover - 仅在未安装 xhshow 的环境命中
    Xhshow = None
    _HAS_XHSHOW = False


# ═══════════════════════════════════════════════════════════════
#  常量
# ═══════════════════════════════════════════════════════════════

"""签名接口主机（与网页同源的 edith 域，项目 Cookie 探测也用该域）。"""
XHS_API_HOST = "https://edith.xiaohongshu.com"

"""博主笔记列表接口路径。"""
XHS_USER_POSTED_PATH = "/api/sns/web/v1/user_posted"

"""笔记列表单页条数。"""
XHS_POSTED_PAGE_SIZE = 30

"""全量历史模式的兜底安全上限：单博主最多翻 200 页（约 6000 篇）/ 1 小时。

只限制 max_notes <= 0 的全量模式；普通按篇数模式仍以 max_notes 为准。
避免接口异常持续返回新游标时任务无限运行、长期占用小红书活动任务互斥。
"""
XHS_ALL_HISTORY_MAX_PAGES = 200
XHS_ALL_HISTORY_MAX_SECONDS = 3600.0

"""向接口声明可接受的图片格式（影响 urlDefault 的 `!nd_dft_*` 后缀）。"""
XHS_IMAGE_FORMATS = "jpg,webp,avif"

"""详情页请求的 xsec_source 取值：从博主主页进入的笔记。"""
XHS_XSEC_SOURCE = "pc_user"

"""接口请求 UA（缺完整 UA 会被网关按非浏览器请求拦掉）。"""
XHS_API_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

"""HTTP 状态 → 致命风控类型（沿用 scraper_common 的风控词汇）。"""
_XHS_FATAL_STATUS = {
    401: "login_wall",
    403: "login_wall",
    429: "rate_limit",
    461: "login_wall",
    471: "account_risk",
}


class XhsApiError(RuntimeError):
    """接口采集失败（非风控）：调用方据此回退 Playwright 路径。"""


def xhs_api_available() -> bool:
    """xhshow 是否可用（不可用时调用方应直接走 Playwright）。"""
    return _HAS_XHSHOW


# ═══════════════════════════════════════════════════════════════
#  纯函数（无网络、无浏览器，便于单测）
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
#  接口客户端
# ═══════════════════════════════════════════════════════════════


def _api_headers(referer: str) -> dict[str, str]:
    """签名接口的浏览器请求头（签名头由调用方合并进来）。"""
    return {
        "User-Agent": XHS_API_UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Origin": XHS_WEB_HOST,
        "Referer": referer,
    }


def _html_headers() -> dict[str, str]:
    """笔记详情页 HTML 的浏览器请求头。"""
    return {
        "User-Agent": XHS_API_UA,
        "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8"),
        "Accept-Language": "zh-CN,zh;q=0.9",
    }


def _raise_for_status(resp: httpx.Response, detail: str) -> None:
    """HTTP 状态 → 风控异常 / 通用失败（风控类不可重试）。"""
    kind = _XHS_FATAL_STATUS.get(resp.status_code)
    if kind:
        raise ScraperBlockedError(kind, f"{detail} HTTP {resp.status_code}")
    if resp.status_code >= 400:
        raise XhsApiError(f"{detail} HTTP {resp.status_code}")


def _raise_for_payload(payload: dict, detail: str) -> None:
    """业务层 ``success: false`` → 风控异常 / 通用失败。

    复用 ``match_xhs_block_text``：接口把风控原因写在 ``msg`` 里时，与页面文案
    是同一套词汇（登录/验证/频繁/账号异常），无需另立映射表。
    """
    if not isinstance(payload, dict) or payload.get("success") is not False:
        return
    msg = str(payload.get("msg") or payload.get("message") or "")
    kind = match_xhs_block_text(msg)
    if kind:
        raise ScraperBlockedError(kind, detail)
    raise XhsApiError(f"{detail} 接口返回失败：{msg or payload}")


class XhsApiScraper:
    """小红书站内接口采集器（同步 HTTP，与既有爬虫的同步执行模型一致）。"""

    def __init__(self, cookies, timeout: int = 20) -> None:
        """初始化。

        Args:
            cookies: 任意形态的 Cookie（见 :func:`cookie_dict`）。
            timeout: 单次请求超时（秒）。

        Raises:
            XhsApiError: xhshow 未安装或 Cookie 为空。
        """
        if not _HAS_XHSHOW:
            raise XhsApiError("未安装 xhshow（pip install xhshow），无法走接口采集")
        self.cookies = cookie_dict(cookies)
        if not self.cookies:
            raise XhsApiError("小红书 Cookie 为空，无法调用接口")
        self._signer = Xhshow()
        self._client = httpx.Client(cookies=self.cookies, timeout=timeout, follow_redirects=True)

    # ── 内部 ──

    def _request(self, method: str, url: str, headers: dict, **kwargs) -> httpx.Response:
        try:
            resp = self._client.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as e:
            raise XhsApiError(f"网络异常：{type(e).__name__}: {str(e)[:120]}") from e
        _raise_for_status(resp, url[:120])
        return resp

    def _signed_get(self, path: str, params: dict, referer: str) -> dict:
        """签名 GET（URI 与请求串逐字节一致，见模块文档约束 1）。"""
        url = self._signer.build_url(XHS_API_HOST + path, params)
        signed = self._signer.sign_headers_get(uri=XHS_API_HOST + path, cookies=self.cookies, params=params)
        resp = self._request("GET", url, headers={**_api_headers(referer), **signed})
        try:
            payload = resp.json()
        except ValueError as e:
            raise XhsApiError(f"{path} 响应非 JSON") from e
        _raise_for_payload(payload, path)
        return payload

    # ── 对外 ──

    def blogger_notes(self, user_id: str, max_notes: int, delay: float = 1.0) -> list[dict]:
        """分页拉取博主笔记列表。

        Args:
            user_id: 博主 user_id。
            max_notes: 笔记数上限；<=0 表示拉取全部历史（按游标翻到底，
                仅依赖接口 has_more / cursor 保护，不再按篇数截断）。
            delay: 翻页间隔基准（秒），实际取 0.5~1.5 倍随机。

        Returns:
            笔记记录列表（含 note_id / xsec_token，按发布时间倒序）。

        Raises:
            ScraperBlockedError: 命中致命风控。
            XhsApiError: 其他失败。
        """
        notes: list[dict] = []
        seen_ids: set[str] = set()
        seen_cursors: set[str] = {""}
        cursor = ""
        unlimited = max_notes <= 0
        pages = 0
        started_at = time.monotonic()
        while unlimited or len(notes) < max_notes:
            if unlimited:
                if pages >= XHS_ALL_HISTORY_MAX_PAGES:
                    print(
                        f"  全量历史达到最大页数 {XHS_ALL_HISTORY_MAX_PAGES}，"
                        f"已获取 {len(notes)} 篇，停止翻页"
                    )
                    break
                if time.monotonic() - started_at >= XHS_ALL_HISTORY_MAX_SECONDS:
                    print(
                        f"  全量历史达到最大时长 {XHS_ALL_HISTORY_MAX_SECONDS:.0f}s，"
                        f"已获取 {len(notes)} 篇，停止翻页"
                    )
                    break
            pages += 1
            page_size = (
                XHS_POSTED_PAGE_SIZE if unlimited else min(XHS_POSTED_PAGE_SIZE, max_notes - len(notes))
            )
            payload = self._signed_get(
                XHS_USER_POSTED_PATH,
                {
                    "num": str(page_size),
                    "cursor": cursor,
                    "user_id": user_id,
                    "image_formats": XHS_IMAGE_FORMATS,
                },
                referer=f"{XHS_WEB_HOST}/user/profile/{user_id}",
            )
            page, next_cursor, has_more = parse_user_posted(payload)
            for note in page:
                note_id = str(note.get("note_id") or "")
                if not note_id or note_id in seen_ids:
                    continue
                seen_ids.add(note_id)
                notes.append(note)
                if not unlimited and len(notes) >= max_notes:
                    break
            # 游标不前进即止：接口异常时会一直回同一页，无保护会空转打满风控
            if not has_more or not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
            _rdsleep(delay * 0.5, delay * 1.5)
        return notes

    def note_detail(self, note_id: str, xsec_token: str = "", xsec_source: str = "") -> dict:
        """拉取单篇笔记详情（详情页 HTML → ``noteDetailMap`` → 详情字典）。

        Args:
            note_id: 笔记 ID。
            xsec_token: 笔记 token（``user_posted`` 返回；缺失时多数笔记会被
                重定向到错误页）。
            xsec_source: token 的来源（``pc_user`` / ``pc_search`` 等）；
                缺省沿用 ``pc_user``（博主模式旧行为）。

        Returns:
            与 ``extract_note_detail`` 同形的详情字典。

        Raises:
            ScraperBlockedError: 致命风控，或笔记已删除/不可见（非致命，跳过本篇）。
            XhsApiError: 其他失败（页面结构变化等）。
        """
        url = f"{XHS_WEB_HOST}/explore/{note_id}"
        if xsec_token:
            url = (
                f"{url}?xsec_token={quote(xsec_token, safe='')}"
                f"&xsec_source={quote(xsec_source or XHS_XSEC_SOURCE, safe='')}"
            )
        resp = self._request("GET", url, headers=_html_headers())
        if "/explore/" not in str(resp.url):
            # token 失效/笔记删除会被重定向到错误页：非致命，跳过本篇
            raise ScraperBlockedError("not_found", f"笔记 {note_id} 被重定向到 {str(resp.url)[:80]}")
        note = first_note_of(extract_note_detail_state(resp.text))
        if not note:
            raise XhsApiError(f"笔记 {note_id} 详情页未取到 noteDetailMap")
        return note_state_to_detail(note)

    def close(self) -> None:
        """关闭底层连接池。"""
        self._client.close()


# ═══════════════════════════════════════════════════════════════
#  回退策略封装
# ═══════════════════════════════════════════════════════════════


def try_fetch_blogger_notes(
    profile_url: str,
    platform_user_id: str,
    cookies,
    max_notes: int,
    delay: float = 1.0,
) -> tuple[XhsApiScraper, list[dict]] | None:
    """尽力用接口拉博主笔记列表；不可用或失败时返回 ``None`` 让调用方回退。

    **只有致命风控**（验证码/登录墙/限流/账号异常）照常抛出：调用方必须在此时
    停止整轮（与 ``run_blogger_mode`` 中详情页风控的处理口径一致）。非致命类型
    （``not_found``：博主被删/不可见）返回 ``None`` 让调用方决定是否回退；
    是否允许打开 Playwright 由调用方按「是否有接口能力」与业务策略决定。

    Args:
        profile_url: 博主主页 URL。
        platform_user_id: 博主 user_id（profile_url 解析失败时兜底）。
        cookies: 任意形态 Cookie。
        max_notes: 笔记数上限。
        delay: 翻页间隔基准（秒）。

    Returns:
        ``(客户端, 笔记列表)``；接口不可用/失败返回 ``None``。
        客户端需由调用方在使用完毕后 ``close()``。
    """
    if not _HAS_XHSHOW:
        return None
    user_id = user_id_of(profile_url) or str(platform_user_id or "").strip()
    if not user_id:
        return None
    scraper = None
    try:
        scraper = XhsApiScraper(cookies)
        notes = scraper.blogger_notes(user_id, max_notes, delay)
    except ScraperBlockedError as e:
        if scraper:
            scraper.close()
        if e.is_fatal:
            raise
        print(f"  接口不可用（{e.message}），回退详情页路径")
        return None
    except Exception as e:  # 其他非风控失败同样回退，保证不劣于改造前
        if scraper:
            scraper.close()
        print(f"  接口采集不可用（{type(e).__name__}: {str(e)[:100]}），回退详情页路径")
        return None
    if not notes:
        scraper.close()
        print("  接口未返回笔记，回退详情页路径")
        return None
    return scraper, notes
