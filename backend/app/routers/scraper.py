"""采集引擎管理的 REST API 路由。"""

import asyncio

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.scraper import ScraperSchedule
from app.schemas.scraper import (
    F2AuthorScheduleCreate,
    F2AuthorScheduleOut,
    F2AuthorScheduleUpdate,
    F2ImportRequest,
    ScraperScheduleCreate,
    ScraperScheduleOut,
    ScraperScheduleUpdate,
    ScraperTaskCreate,
    ScraperTaskOut,
    XhsAuthorScheduleBulkCreate,
    XhsAuthorScheduleCreate,
    XhsAuthorScheduleOut,
    XhsAuthorScheduleUpdate,
)
from app.services import scraper_service
from app.services.scraper import f2_schedules
from app.services.scraper import xhs_author_schedules
from app.services.chrome_manager import chrome_manager
from app.utils.auth import require_api_key
from app.utils.time import format_utc

router = APIRouter(prefix="/api/scraper", tags=["scraper"])

# Cookie 刷新会备份/替换 f2 配置文件；并发点击时串行化，避免备份互相覆盖。
_F2_COOKIE_LOCK = asyncio.Lock()
_XHS_COOKIE_LOCK = asyncio.Lock()


def _split_multi(values: list[str] | None, legacy_array: list[str] | None) -> list[str]:
    """把多值查询参数归一成列表，兼容三种写法（都会出现，必须都认）。

    1. ``?collect_ids=111,222``           —— 逗号分隔（文档里的口径，前端现在就这么发）
    2. ``?collect_ids=111&collect_ids=222`` —— 重复键
    3. ``?collect_ids[]=111&collect_ids[]=222`` —— **axios 默认的数组序列化**

    第 3 种是真事故：前端一直用 axios 的 `params` 传数组，后端按 `collect_ids`
    取值，于是**永远收到空**——「我勾了 19 个收藏夹」被后端理解成「一个都没勾」，
    旧代码因此退回平铺收藏、把整棵目录全收进素材库（任务 #386/#387），加上硬前置
    之后又变成任务一开始就失败（#389）。所以这里三种都收，前端也改成显式拼串。
    """
    out: list[str] = []
    # 逗号/空白/全角逗号都算分隔符：profiles 允许空格分隔（用户粘贴多个链接时常见）
    for chunk in [*(values or []), *(legacy_array or [])]:
        for part in str(chunk).replace("，", ",").replace(",", " ").split():
            if part:
                out.append(part)
    return out


@router.get("/sources")
async def scraper_sources() -> dict:
    """列出所有可用的采集源及其状态。"""
    return await scraper_service.get_scraper_sources()


@router.post("/f2-import")
async def create_f2_import(
    fetch: bool = Query(True, description="是否先调 f2 增量下载（否则只入库已下载文件）"),
    authors: str | None = Query(None, description="只处理这些作者（逗号分隔，归一化名）"),
    limit: int | None = Query(None, ge=1, description="最多导入多少个作品"),
    skip_live: bool = Query(False, description="跳过 live 实况的分段视频"),
    fetch_limit: int | None = Query(None, ge=1, description="下载阶段最多处理多少个作者"),
    make_thumbnails: bool = Query(True, description="是否生成缩略图"),
    prune_downloads: bool = Query(
        False,
        description=(
            "入库成功后是否删除 f2 下载目录里的源文件（**默认保留**）。"
            "f2 的 Download/ 只增不减，开启后不再无限增长；只删本批入库成功的文件，"
            "跳过/失败的原样保留"
        ),
    ),
    since_days: int | None = Query(
        None, ge=0, le=3650, description="f2 日期窗口天数（0=全历史；缺省取配置）"
    ),
    include_unknown_authors: bool = Query(
        False, description="是否连未登记到博主库的 f2 账号一起处理（默认跳过）"
    ),
    mode: str = Query(
        "post",
        pattern="^(post|like|collection)$",
        description=(
            "post=博主主页作品（默认）；like=我的喜欢（点赞）；"
            "collection=我的收藏（抖音收藏列表，入库后归位到「抖音入库自动收藏」，"
            "按抖音收藏夹建二级收藏夹）。"
            "后两者都需要 like_user"
        ),
    ),
    like_user: str | None = Query(
        None,
        description=(
            "mode=like/collection 时用我的主页链接 / sec_user_id"
            "（缺省取已保存的配置；点赞与收藏列表都只有本人可见）"
        ),
    ),
    register_bloggers: bool = Query(
        True,
        description=(
            "「我的喜欢 / 我的收藏」入库后把未登记的来源作者补建成抖音博主并绑定素材"
            "（默认开；post 模式恒不生效，显式 false 可关闭）。"
            "2026-11-27 用户口径覆盖旧「收藏不补建」：collection 现默认登记"
            "（旧口径导致收藏导入素材没有博主归属）。补建的博主标记「自动登记」，"
            "不算已登记博主、不进下载白名单，在博主列表点「纳入追踪」才进"
        ),
    ),
    like_max_counts: int | None = Query(
        None,
        ge=0,
        le=100000,
        description=(
            "mode=like/collection 时最多翻多少条（0/缺省=全量翻到底）。"
            "**按收藏夹下载（带 collect_ids）时是「每个夹」的上限**：每个夹各取最近 N 件"
        ),
    ),
    profiles: list[str] | None = Query(
        None,
        description=(
            "按博主全量下载：博主主页链接或 sec_user_id（逗号/空格分隔，"
            "也接受重复键与 axios 的 `profiles[]` 数组写法）。"
            "非空时只下这些博主，且不需要它们已在 f2 用户库里；首次采集自动翻全量"
        ),
    ),
    profiles_array: list[str] | None = Query(
        None,
        alias="profiles[]",
        include_in_schema=False,
        description="兼容 axios 默认数组序列化（`profiles[]=a&profiles[]=b`）",
    ),
    collect_ids: list[str] | None = Query(
        None,
        description=(
            "mode=collection 时**只下这些收藏夹**（夹 ID，逗号分隔；来自 GET /f2-collects；"
            "也接受重复键与 axios 的 `collect_ids[]` 数组写法）。"
            "未勾选的夹既不会下载也不会入库。空 = 不导入任何文件（除非 "
            "allow_all_collect=true）"
        ),
    ),
    collect_ids_array: list[str] | None = Query(
        None,
        alias="collect_ids[]",
        include_in_schema=False,
        description="兼容 axios 默认数组序列化（`collect_ids[]=a&collect_ids[]=b`）",
    ),
    allow_all_collect: bool = Query(
        False,
        description=(
            "mode=collection 且没勾收藏夹时，是否允许「平铺收藏」导入**全部**收藏"
            "（含未勾选的夹）。默认 false —— 这条路径会把无关的夹也收进素材库，"
            "只有前端在确认弹窗后才置 true"
        ),
    ),
    body: F2ImportRequest | None = Body(
        None,
        description=(
            "可选 JSON 请求体（新前端）：字段与 query 同名，非 null 时覆盖 query；"
            "profiles/collect_ids 用原生数组（不拆逗号）。不传 body 时行为与旧版完全一致"
        ),
    ),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """一键获取素材：调 f2 增量下载抖音作品 → 去重 → 入库。

    请求体（可选，2026-11-27）：可传与 query 同名的 JSON body
    （``F2ImportRequest``），字段非 null 时**覆盖同名 query**；``profiles`` /
    ``collect_ids`` 用原生数组、不拆逗号。不传 body 时完全沿用旧 query 行为
    （旧前端无需改动）；body 与 query 同时出现时以 body 为准。

    与 CLI（``python -m scripts.import_f2_downloads --fetch --apply``）同一条链路，
    区别是走任务队列：创建任务后立即返回 task_id，由独立 worker 异步执行，
    前端轮询 ``GET /api/tasks/{task_id}`` 获取进度。

    两条约定：**导入不做标签分析/不建向量**（素材以未打标状态入库，打标请另行
    触发批量分析任务）；**入库前五层去重**（内容哈希 / 垃圾桶 / 批次内 /
    合成平台 ID / 参数过滤）。

    参数:
        fetch: 是否先调 f2 下载（需要本机已装 f2 且其用户库里有作者）。
        authors: 只处理这些作者（与下载、导入阶段共用同一归一化口径）。
        limit: 最多导入多少个作品（按作品计，一个图集只吃一个配额）。
        skip_live: 跳过 live 实况的分段视频。
        fetch_limit: 下载阶段最多处理多少个作者（试跑用）。
        make_thumbnails: 是否生成缩略图（关掉更快，但列表页缺预览图）。
        include_unknown_authors: 是否连「未登记到博主库」的 f2 账号一起处理。
            默认 False——f2 用户库存的是它见过的所有账号，实测混进过网易第五人格
            这类官方号并被原样入库；默认只处理能对上游记博主的账号。
        since_days: f2 只翻最近 N 天的作品。**别轻易用 0**：`-i all` 会让 f2 把
            作者全部历史翻完且每页固定等 timeout 秒（实测单作者 84% 的时间花在
            翻页等待上）；窗口会按「该作者上次下载时间」自动放大，长时间不跑
            也不会漏作品。
        mode: `post`=博主主页作品（默认）；`like`=我的喜欢（点赞）；
            `collection`=我的收藏（抖音收藏列表）。
            后两者（「我的列表」）都不逐作者、不给时间窗口，也不做作者白名单
            （点赞/收藏的作品天然跨作者），入库仍走五层判重；collection 模式在入库
            之后把作品归位到「抖音入库自动收藏」收藏夹，二级收藏夹与抖音侧的收藏夹
            一一对应（归属来自按夹下载时写的清单，平铺下载时只进一级节点）。
            注：**f2 的点赞/收藏模式根本不读 `-i`**（源码实测），所以这里传不传日期
            窗口都一样——能收窄翻页量的只有 `like_max_counts`。
        like_user: mode=like/collection 时的「我的主页链接 / sec_user_id」
            （缺省取已保存配置；两种列表都只有本人可见）。
        register_bloggers: 「我的喜欢 / 我的收藏」入库后是否把**未登记的来源作者**
            补建成抖音博主并绑定本批素材（默认开；显式 false 可关闭；post 模式恒不生效）。
            补建的博主标记为「自动登记」，不算已登记博主、不进「一键获取素材」的下载
            白名单；在博主列表点「纳入追踪」才进。
            2026-11-27 用户口径覆盖旧的「收藏不补建」：collection 现与 like 一致默认登记
            （旧口径导致任务 #905 收藏导入的素材没有博主归属，用户要求新作者进入人物管理库）。
        like_max_counts: mode=like/collection 时最多翻多少条（0/缺省=全量翻到底）。
            列表最新在前，填 100~200 可把日常增量降到一两页；代价是两次运行之间
            新增超过该值时会漏。
        profiles: **按博主全量下载**——博主主页链接或 sec_user_id（逗号/空格分隔）。
            用途：给一个博主，下她**全部**作品。非空时只下这些博主，且**不需要它们
            已在 f2 用户库里**（f2 的下载目标只来自它自己的用户库，库里没有的账号
            跑不到，这正是那个限制的出口）；首次采集自动用 `-i all` 翻全量，
            入库范围就是这些博主的产物。抖音号与 v.douyin.com 短链不支持。
    """
    from app.services.task_runner import create_f2_import_task_if_idle, f2_import_status

    # ── JSON body 优先、query 兜底（2026-11-27）──
    # 字段为 None = 请求体未提供 → 回落同名 query；显式 false / 空数组同样覆盖
    # （布尔字段因此不能用 False 默认值）。旧前端不传 body 时全部走 query，
    # 行为与改动前完全一致。
    body = body or F2ImportRequest()
    fetch = body.fetch if body.fetch is not None else fetch
    authors = body.authors if body.authors is not None else authors
    limit = body.limit if body.limit is not None else limit
    skip_live = body.skip_live if body.skip_live is not None else skip_live
    fetch_limit = body.fetch_limit if body.fetch_limit is not None else fetch_limit
    make_thumbnails = body.make_thumbnails if body.make_thumbnails is not None else make_thumbnails
    prune_downloads = body.prune_downloads if body.prune_downloads is not None else prune_downloads
    since_days = body.since_days if body.since_days is not None else since_days
    include_unknown_authors = (
        body.include_unknown_authors if body.include_unknown_authors is not None else include_unknown_authors
    )
    mode = body.mode if body.mode is not None else mode
    like_user = body.like_user if body.like_user is not None else like_user
    register_bloggers = body.register_bloggers if body.register_bloggers is not None else register_bloggers
    like_max_counts = body.like_max_counts if body.like_max_counts is not None else like_max_counts
    allow_all_collect = body.allow_all_collect if body.allow_all_collect is not None else allow_all_collect

    # 参数解析放在可用性判定之前：profiles 的可用性口径与发布模式不同（见下）
    author_list = [a.strip() for a in (authors or "").split(",") if a.strip()]
    # body 的数组是原生的（不拆逗号）；query 仍认逗号/重复键/axios `arr[]` 三种旧写法
    profile_list = body.profiles if body.profiles is not None else _split_multi(profiles, profiles_array)

    if fetch:
        status = f2_import_status()
        # 四个入口的可用性口径不同，别互相借用：发布模式依赖「已登记博主」白名单
        # （f2 用户库混进的无关账号默认跳过）；点赞/收藏只要求 f2 + 工作目录 +
        # 已配置我的主页链接（这些列表天然跨作者）；**按博主全量下载（profiles）
        # 只要求 f2 + 工作目录**——它点名的 sec_user_id / 主页链接不需要先在 f2
        # 用户库里（首次采集自己会翻全量）。借用发布模式的口径会把「给一个还没进
        # f2 用户库的博主下全部作品」挡在白名单外，而那正是这个入口的用途。
        personal = mode in ("like", "collection")
        if profile_list:
            ready = status["profiles_available"]
            reason = status.get("profiles_reason") or status.get("reason", "")
        elif personal:
            ready = status["like_available"]
            reason = status.get("collect_reason", "") if mode == "collection" else status["like_reason"]
        else:
            ready = status["available"]
            reason = status["reason"]
        if not ready:
            return {"message": reason, "task_id": None}

    collect_id_list = (
        body.collect_ids if body.collect_ids is not None else _split_multi(collect_ids, collect_ids_array)
    )

    # 并发保护：同一时刻只允许一个「一键获取素材」任务（连点会起多个任务 →
    # f2 子进程并发下载、同一平台 ID 撞唯一索引堆失败）。「查进行中 + 创建」
    # 在服务层由进程内锁串行化（自动调度循环也走同一入口），已有进行中任务时
    # 直接复用它，不新建。
    task, running_id = await create_f2_import_task_if_idle(
        db,
        authors=author_list,
        limit=limit,
        skip_live=skip_live,
        fetch=fetch,
        fetch_limit=fetch_limit,
        make_thumbnails=make_thumbnails,
        prune_downloads=prune_downloads,
        since_days=since_days,
        include_unknown_authors=include_unknown_authors,
        fetch_mode=mode,
        like_user=(like_user or "").strip() or None,
        register_bloggers=register_bloggers,
        like_max_counts=like_max_counts,
        profiles=profile_list,
        collect_ids=collect_id_list,
        allow_all_collect=allow_all_collect,
    )
    if task is None:
        return {
            "message": f"已有进行中的一键获取素材任务（#{running_id}），请等待完成或先取消",
            "task_id": running_id,
            "reused": True,
        }
    return {
        "message": "已提交「一键获取素材」任务",
        "task_id": task.id,
        "fetch": fetch,
        "authors": author_list,
    }


@router.get("/f2-preview")
async def f2_preview(
    authors: str | None = Query(None, description="只算这些作者（逗号分隔，归一化名）"),
    limit: int | None = Query(None, ge=1, description="最多算多少个作品"),
    skip_live: bool = Query(False, description="跳过 live 实况的分段视频"),
    mode: str = Query("post", pattern="^(post|like|collection)$"),
    include_unknown_authors: bool = Query(False, description="是否连未登记博主一起算"),
) -> dict:
    """入库前预览：返回「新增 N 个文件 / M 个作品、跳过明细（含原因）」，**不写库**。

    与 ``POST /f2-import`` 用同一条「扫描 → 五层判重」链路（``build_import_plan``），
    所以数字与真正入库一致；区别只在于它是只读的。

    ⚠️ 预览的是**下载目录里已有的产物**：任务参数带 ``fetch=true`` 时会先增量下载，
    新下下来的作品不在预览里 —— 实际入库可能更多（预览是下限，不是承诺值）。
    首次预览会实算全目录哈希（15k 文件约 80 秒），之后走哈希缓存（1~2 秒）。
    """
    from app.services.scraper import f2_preview as preview_service

    author_list = [a.strip() for a in (authors or "").split(",") if a.strip()]
    return await preview_service.preview_f2_import(
        authors=author_list,
        limit=limit,
        skip_live=skip_live,
        include_unknown_authors=include_unknown_authors,
        fetch_mode=mode,
    )


@router.get("/f2-status")
async def f2_status(db: AsyncSession = Depends(get_db)) -> dict:
    """「一键获取素材」状态：可用性 + 每日自动获取的配置与到期信息。

    供采集管理页的按钮置灰、开关与「上次/下次运行」提示使用。
    """
    from app.services.task_runner import f2_import_status, get_f2_auto_status

    info = f2_import_status()
    info["auto"] = await get_f2_auto_status(db)
    return info


@router.get("/f2-collects")
async def f2_collects() -> dict:
    """**先扫描**：列出抖音收藏夹（夹名 / 夹 ID / 夹内作品数），只读、不下载任何媒体。

    为什么要先扫描：平铺的「我的收藏」会把收藏夹里的作品一并下下来（实测 31 个夹、
    约 2000 件，里面混着「股票 / 哲学 / 历史」这类明显不想要的），用户在下载前需要
    看到清单并**勾掉不想要的夹**，只下勾选的。

    实现：走 f2 的收藏夹接口（`collects/list/`）只取元数据；Cookie 从 f2 配置整份
    YAML 解析（不是截 `cookie:` 那一行——那样只有 172 字符的残缺登录态，接口会返回
    「200 但内容为空」）。同步返回：收藏夹清单通常 1~2 页，2~5 秒。
    """
    from app.services import f2

    try:
        data = await asyncio.to_thread(f2.list_collect_folders)
    except Exception as exc:  # noqa: BLE001 —— 风控/Cookie 失效都要给用户可读原因
        raise HTTPException(
            status_code=400,
            detail=(
                f"读取收藏夹失败：{exc}。"
                "常见原因：f2 配置里的 Cookie 失效（请手动跑一次 f2 重新登录）"
                "或接口风控（稍后重试）"
            ),
        ) from exc
    return data


@router.post("/f2-cookie/refresh")
async def refresh_f2_cookie(
    browser: str = Query(
        "edge",
        min_length=2,
        max_length=20,
        description=(
            "从哪个本机浏览器读取抖音 Cookie：chrome / edge / firefox / chromium 等。"
            "需要该浏览器已登录抖音且通常先完全关闭浏览器"
        ),
    ),
    _api_key: str | None = Depends(require_api_key),
) -> dict:
    """一键读取本机浏览器抖音 Cookie 并更新 f2 配置（不返回 Cookie 原文）。"""
    from app.services import f2

    try:
        async with _F2_COOKIE_LOCK:
            return await asyncio.to_thread(f2.refresh_douyin_cookie, browser)
    except f2.CookieRefreshError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/f2-collects/repair")
async def repair_f2_collects() -> dict:
    """检测收藏夹扫描链路（重点区分 Cookie 失效与「确实没有收藏夹」）。

    只读检测：不会自动登录、不会改 Cookie。检测到接口瞬时错误时会重试一次；
    Cookie 失效会明确提示去 f2 重新登录，而不是让用户误以为账号没有收藏夹。
    """
    from app.services import f2

    first = await asyncio.to_thread(f2.diagnose_collect_folders)
    if first["ok"]:
        first["repairs"] = ["收藏夹接口可用"]
        return first

    # 接口瞬时错误重试一次；明确 Cookie 过期/没有收藏夹不重复打接口。
    if first["state"] in ("api_error", "unknown"):
        second = await asyncio.to_thread(f2.diagnose_collect_folders)
        if second["ok"]:
            second["repairs"] = ["收藏夹接口已恢复（重试成功）"]
            return second
        second["repairs"] = ["已重试一次，问题仍在"]
        return second

    first["repairs"] = []
    return first


@router.get("/f2-authors")
async def f2_authors(db: AsyncSession = Depends(get_db)) -> dict:
    """列出 f2 用户库里的账号，并标出哪些在「一键获取素材」的下载白名单里。

    为什么需要：卡片只报一句「可增量下载 19 个已登记博主」，用户看不到这 19 个
    到底是谁、各自已经带来多少素材，也看不到 f2 库里还有哪些账号会被跳过。
    判定口径与执行侧共用（见 services/scraper/f2_authors.py）。
    """
    return await scraper_service.get_f2_authors(db)


@router.get("/f2-tasks/{task_id}/results")
async def f2_task_results(
    task_id: int,
    page: int = Query(1, ge=1),
    size: int = Query(60, ge=1, le=200),
    state: str = Query("all", description="筛选：all/pending/approved/rejected/trash/gone"),
    author: str = Query("", description="只保留该作者（source_author 精确匹配）"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """浏览某次「一键获取素材」任务产出的素材（供采集管理页的结果与审查面板）。

    归属以该任务落盘的**批次清单**为准（f2 素材没有 scraper_task_id 可关联）；
    每条素材的当前状态（是否在垃圾桶、质量审核状态、实际文件路径）以数据库为准。
    """
    return await scraper_service.get_f2_task_results(
        db, task_id, page=page, size=size, state=state, author=author
    )


@router.get("/f2-tasks/{task_id}/rollback/preview")
async def f2_task_rollback_preview(
    task_id: int,
    force: bool = Query(
        False,
        description="是否连「已被改动」的素材一起删（默认保留：打过标/收藏/评分的不动）",
    ),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """预览「回滚本批」（只读）：返回可删/保留数量与保留原因，**不删任何数据**。

    与 CLI ``--rollback``（不带 ``--apply``）同一份实现：只撤销本批导入、且之后
    没被人改动过的素材；已经打标/收藏/评分/改过质量状态的一律保留。
    """
    from app.services.scraper import f2_results

    return await f2_results.preview_f2_task_rollback(db, task_id, force=force)


@router.post("/f2-tasks/{task_id}/rollback")
async def f2_task_rollback(
    task_id: int,
    force: bool = Query(False, description="是否连「已被改动」的素材一起删"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """执行「回滚本批」：**物理删除**本批素材（库行 + 文件 + 缩略图 + 关键帧）。

    与 CLI ``--rollback --apply`` 语义一致，且不做垃圾桶软删除——撤销误导入的素材
    若进垃圾桶，会作为「质量差」负样本污染质量学习。操作留审计（`f2_rollback`）。
    """
    from app.services.scraper import f2_results

    return await f2_results.rollback_f2_task(db, task_id, force=force)


@router.post("/f2-tasks/{task_id}/results/trash")
async def f2_task_results_trash(
    task_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """把本批素材移入垃圾桶（软删除，可在垃圾桶恢复；同时作为负样本）。

    请求体: {"ids": [...], "reason": "质量差"}
    """
    return await scraper_service.trash_f2_task_results(
        db, task_id, payload.get("ids") or [], payload.get("reason")
    )


@router.post("/f2-tasks/{task_id}/results/restore")
async def f2_task_results_restore(
    task_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """还原本批已在垃圾桶的素材（逐条复用单条恢复逻辑，单条失败不影响其余）。

    请求体: {"ids": [...]}
    """
    return await scraper_service.restore_f2_task_results(db, task_id, payload.get("ids") or [])


@router.post("/f2-tasks/{task_id}/results/delete")
async def f2_task_results_delete(
    task_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """彻底删除本批素材（不可恢复）：创建 batch_delete 任务，由 worker 执行。

    请求体: {"ids": [...]}
    """
    return await scraper_service.delete_f2_task_results(db, task_id, payload.get("ids") or [])


@router.post("/f2-tasks/{task_id}/results/register-bloggers")
async def f2_task_results_register_bloggers(task_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """把本批未绑定博主的来源作者补登记为抖音博主并绑定素材（幂等，可重复点）。

    自动路径在「我的喜欢 / 我的收藏」入库后（创建任务时的 ``register_bloggers``，
    2026-11-27 起收藏也默认自动登记）；这个入口用于手工回填：老批次、建任务时关掉了
    自动登记、或旧口径下未登记的收藏批次。补建的博主标记为「自动登记」，
    不进「一键获取素材」的下载白名单。
    """
    return await scraper_service.register_f2_task_bloggers(db, task_id)


@router.put("/f2-auto")
async def set_f2_auto(
    enabled: bool = Query(..., description="是否开启每日自动增量入库"),
    interval_hours: int | None = Query(None, ge=1, le=720, description="最小间隔（小时）"),
    skip_live: bool | None = Query(None, description="自动获取是否跳过 live 实况分段"),
    mode: str | None = Query(
        None,
        pattern="^(post|like|collection)$",
        description=(
            "自动获取走哪个入口：post=已登记博主主页作品（默认）；"
            "like=我的喜欢；collection=我的收藏（入库后归位到「抖音入库自动收藏」）。"
            "后两者需要先配置「我的主页链接」"
        ),
    ),
    collect_ids: str | None = Query(
        None,
        max_length=4000,
        description=(
            "自动收藏模式要同步的收藏夹 ID，逗号分隔（来自收藏夹扫描）；"
            "空字符串=清空选择。收藏模式没有选夹时调度器会跳过，不会平铺导入全部收藏。"
        ),
    ),
    persist: bool = Query(True, description="是否持久化写入 .env 文件"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """开关 f2 每日自动获取素材（f2 增量下载 → 去重 → 入库）。

    与手动入口同一条链路，区别是由后端调度循环按间隔自动创建任务；到期判定见
    `maybe_schedule_auto_import`（已有任务在跑或未到间隔则跳过）。
    ``mode`` 决定自动跑哪个入口（博主主页作品 / 我的喜欢 / 我的收藏）。
    配置写入 settings 并（默认）持久化到 .env，重启后保持。
    """
    from app.config import settings
    from app.routers.ai_shared import _update_env_file
    from app.services.task_runner import get_f2_auto_status

    # 先完成全部校验再改 settings：否则 422 返回失败，但进程内开关/模式已经被改掉。
    normalized_collect_ids: str | None = None
    if collect_ids is not None:
        parsed_ids = [item.strip() for item in collect_ids.split(",") if item.strip()]
        if any(not item.isdigit() for item in parsed_ids):
            raise HTTPException(
                status_code=422,
                detail="collect_ids 必须是收藏夹数字 ID（逗号分隔）",
            )
        normalized_collect_ids = ",".join(dict.fromkeys(parsed_ids))

    settings.f2_import_auto_enabled = enabled
    if interval_hours is not None:
        settings.f2_import_interval_hours = interval_hours
    if skip_live is not None:
        settings.f2_import_auto_skip_live = skip_live
    if mode is not None:
        settings.f2_import_auto_mode = mode
    if normalized_collect_ids is not None:
        settings.f2_import_auto_collect_ids = normalized_collect_ids

    if persist:
        updates = {"F2_IMPORT_AUTO_ENABLED": "true" if enabled else "false"}
        if interval_hours is not None:
            updates["F2_IMPORT_INTERVAL_HOURS"] = str(interval_hours)
        if skip_live is not None:
            updates["F2_IMPORT_AUTO_SKIP_LIVE"] = "true" if skip_live else "false"
        if mode is not None:
            updates["F2_IMPORT_AUTO_MODE"] = mode
        if collect_ids is not None:
            updates["F2_IMPORT_AUTO_COLLECT_IDS"] = settings.f2_import_auto_collect_ids
        await _update_env_file(updates)

    status = await get_f2_auto_status(db)
    mode_label = {
        "post": "博主主页作品",
        "like": "我的喜欢",
        "collection": "我的收藏",
    }.get(status["mode"], status["mode"])
    return {
        "message": f"每日自动获取素材已{'开启' if enabled else '关闭'}"
        f"（间隔 {status['interval_hours']} 小时，入口：{mode_label}）",
        "auto": status,
    }


@router.post("/f2-auto/repair")
async def repair_f2_auto(
    persist: bool = Query(True, description="是否把修复后的配置写回 .env"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """检测并修复「每日自动获取」的配置漂移。

    用于用户遇到「开关看起来开着但一直不跑 / 收藏模式没有选夹」时的一键自检：
    - 模式非法 → 回退 post；
    - 收藏模式没有配置收藏夹 → 关闭自动获取（避免每 30 秒空转），提示先选夹；
    - 我的列表模式缺主页链接 / f2 不可用 → 关闭自动获取；
    - 把当前运行时配置重新写回 .env，修复 `.env` 与进程内配置不一致。

    只做保守修复，不会自动开启自动获取，也不会自动替用户选收藏夹。
    """
    from app.config import settings
    from app.routers.ai_shared import _update_env_file
    from app.services.task_runner import get_f2_auto_status
    from app.services.task_runners.f2_import import auto_collect_ids

    issues: list[str] = []
    repairs: list[str] = []
    warnings: list[str] = []

    raw_mode = str(settings.f2_import_auto_mode or "post")
    if raw_mode not in ("post", "like", "collection"):
        issues.append(f"自动获取模式非法：{raw_mode}")
        settings.f2_import_auto_mode = "post"
        repairs.append("已将自动获取模式回退为「博主主页作品」")

    status = await get_f2_auto_status(db)
    if status["enabled"]:
        mode = str(status["mode"] or "post")
        if mode == "post":
            ready = bool(status["available"])
            not_ready_reason = str(status["reason"])
        else:
            ready = bool(status["like_available"])
            not_ready_reason = str(status["like_reason"])
        if not ready:
            issues.append(f"自动获取当前模式不可用：{not_ready_reason}")
            settings.f2_import_auto_enabled = False
            repairs.append("已关闭自动获取（当前模式不可用）")
        elif mode == "collection" and not auto_collect_ids():
            issues.append("收藏模式已开启，但还没有选择自动收藏夹")
            settings.f2_import_auto_enabled = False
            repairs.append("已先关闭自动获取；请选择自动收藏夹后再重新开启")
        elif status["running_task_id"] is not None:
            warnings.append(f"当前已有采集任务 #{status['running_task_id']} 在执行")

    # 把生效配置写回 .env，修复「界面显示 / 进程内配置 / 文件」三者漂移。
    if persist:
        await _update_env_file(
            {
                "F2_IMPORT_AUTO_ENABLED": ("true" if settings.f2_import_auto_enabled else "false"),
                "F2_IMPORT_INTERVAL_HOURS": str(settings.f2_import_interval_hours),
                "F2_IMPORT_AUTO_SKIP_LIVE": ("true" if settings.f2_import_auto_skip_live else "false"),
                "F2_IMPORT_AUTO_MODE": str(settings.f2_import_auto_mode),
                "F2_IMPORT_AUTO_COLLECT_IDS": str(settings.f2_import_auto_collect_ids or ""),
            }
        )
        repairs.append("已把生效配置同步写入 .env")
    return {
        "ok": not issues,
        "issues": issues,
        "warnings": warnings,
        "repairs": repairs,
        "auto": await get_f2_auto_status(db),
    }


@router.get("/f2-schedules", response_model=list[F2AuthorScheduleOut])
async def list_f2_schedules(db: AsyncSession = Depends(get_db)) -> list[dict]:
    """列出 f2 按博主独立排期（每个博主最多一条）。"""
    return await f2_schedules.list_schedules(db)


@router.post(
    "/f2-schedules",
    response_model=F2AuthorScheduleOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_f2_schedule(
    data: F2AuthorScheduleCreate, db: AsyncSession = Depends(get_db)
) -> dict:
    """为一条已登记 f2 博主创建独立排期。

    只允许 f2 用户库中能匹配到已登记抖音博主的账号；同一账号重复创建返回 409。
    排期独立于全局 f2 自动获取开关，停用后不再自动下载该作者。
    """
    schedule = await f2_schedules.create_schedule(db, data)
    return await f2_schedules.schedule_to_dict(db, schedule)


@router.patch("/f2-schedules/{schedule_id}", response_model=F2AuthorScheduleOut)
async def update_f2_schedule(
    schedule_id: int,
    data: F2AuthorScheduleUpdate,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """更新 f2 博主排期的间隔/日期窗口/启用状态。"""
    schedule = await f2_schedules.update_schedule(db, schedule_id, data)
    return await f2_schedules.schedule_to_dict(db, schedule)


@router.delete("/f2-schedules/{schedule_id}")
async def delete_f2_schedule(
    schedule_id: int, db: AsyncSession = Depends(get_db)
) -> dict:
    """删除 f2 博主排期；删除后该博主回到全局 post 自动获取。"""
    return await f2_schedules.delete_schedule(db, schedule_id)


@router.post("/f2-schedules/{schedule_id}/run")
async def run_f2_schedule_now(
    schedule_id: int, db: AsyncSession = Depends(get_db)
) -> dict:
    """立即为某个博主执行一次 f2 获取任务。"""
    return await f2_schedules.run_schedule_now(db, schedule_id)


@router.get("/xhs-author-schedules/eligible-bloggers")
async def list_xhs_schedule_eligible_bloggers(
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """列出可供配置小红书自动采集排期的小红书博主。"""
    return await xhs_author_schedules.list_eligible_bloggers(db)


@router.get("/xhs-author-schedules", response_model=list[XhsAuthorScheduleOut])
async def list_xhs_author_schedules(
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    """列出小红书博主自动采集排期。"""
    return await xhs_author_schedules.list_schedules(db)


@router.post(
    "/xhs-author-schedules",
    response_model=XhsAuthorScheduleOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_xhs_author_schedule(
    data: XhsAuthorScheduleCreate,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """为单个已登记小红书博主创建自动采集排期。"""
    return await xhs_author_schedules.create_schedule(db, data)


@router.post("/xhs-author-schedules/bulk")
async def bulk_create_xhs_author_schedules(
    data: XhsAuthorScheduleBulkCreate,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """为全部已登记小红书博主补齐/启用自动采集排期。"""
    return await xhs_author_schedules.bulk_create_schedules(db, data)


@router.patch(
    "/xhs-author-schedules/{schedule_id}",
    response_model=XhsAuthorScheduleOut,
)
async def update_xhs_author_schedule(
    schedule_id: int,
    data: XhsAuthorScheduleUpdate,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """更新小红书博主自动采集排期的间隔/篇数/启用状态。"""
    return await xhs_author_schedules.update_schedule(db, schedule_id, data)


@router.delete("/xhs-author-schedules/{schedule_id}")
async def delete_xhs_author_schedule(
    schedule_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """删除小红书博主自动采集排期（不影响博主与已入库素材）。"""
    return await xhs_author_schedules.delete_schedule(db, schedule_id)


@router.post("/xhs-author-schedules/{schedule_id}/run")
async def run_xhs_author_schedule_now(
    schedule_id: int,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """立即为某个小红书博主创建一次按博主采集任务。"""
    return await xhs_author_schedules.run_schedule_now(db, schedule_id)


@router.post("/xhs-author-schedules/fetch-all-history")
async def fetch_all_xhs_author_history(
    db: AsyncSession = Depends(get_db),
) -> dict:
    """为全部已登记小红书博主创建一个全量历史采集任务。

    同一个采集任务内串行遍历博主，已入库 token-free 源地址跳过详情请求；
    全量模式不受 max_notes=200 限制。需要调试 Chrome 可用且已登录小红书。
    """
    return await xhs_author_schedules.create_full_history_task(db)


@router.post("/xhs-follow-sync", status_code=status.HTTP_201_CREATED)
async def create_xhs_follow_sync(
    db: AsyncSession = Depends(get_db),
) -> dict:
    """提交「同步我的小红书关注列表」后台任务。

    拉取当前登录账号的关注列表，幂等登记/补全小红书博主；同步完成后可在
    「小红书博主自动采集」中为博主开启定时增量采集。
    """
    from pathlib import Path

    from app.config import settings
    from app.services.scraper.process import has_active_platform_scraper_task
    from app.services.task_runners.xhs_follow_sync import (
        create_xhs_follow_sync_task,
    )
    from app.services.task_runners.spider_xhs_fetch import (
        find_active_spider_xhs_task_id,
    )

    if await has_active_platform_scraper_task(db, "xiaohongshu"):
        raise HTTPException(
            status_code=409,
            detail="已有小红书采集任务正在运行或排队，请等待完成后再同步关注列表",
        )
    spider_task_id = await find_active_spider_xhs_task_id(db)
    if spider_task_id is not None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"已有进行中的 Spider_XHS 采集任务（#{spider_task_id}），"
                "请等待完成后再同步关注列表"
            ),
        )
    cookie_path = Path(settings.storage_root) / "cookies" / "xiaohongshu_cookies.json"
    if not cookie_path.exists():
        raise HTTPException(
            status_code=400,
            detail=(
                "未找到小红书 Cookie（storage/cookies/xiaohongshu_cookies.json），"
                "请先在源配置页导入小红书 Cookie 后再同步关注列表"
            ),
        )
    task, running_id = await create_xhs_follow_sync_task(db)
    if task is None:
        raise HTTPException(
            status_code=409,
            detail=f"已有进行中的小红书关注同步任务（#{running_id}）",
        )
    return {
        "task_id": task.id,
        "message": "已提交小红书关注列表同步任务",
    }


@router.put("/f2-like-user")
async def set_f2_like_user(
    like_user: str = Query("", description="我的抖音主页链接或 sec_user_id（空=清除）"),
    persist: bool = Query(True, description="是否持久化写入 .env 文件"),
) -> dict:
    """保存「我的喜欢」用的主页链接。

    抖音的点赞列表只有本人可见，f2 的 `-M like` 要求 `-u` 填**你自己的**主页链接；
    这里接受完整链接（`https://www.douyin.com/user/…`）或纯 sec_user_id，
    归一成链接后写入 settings 与 .env（默认持久化），下次采集直接用。
    """
    from app.config import settings
    from app.routers.ai_shared import _update_env_file
    from app.services import f2

    raw = (like_user or "").strip()
    if raw and (len(raw) < 4 or any(ch.isspace() for ch in raw)):
        raise HTTPException(
            status_code=400,
            detail="请填写抖音主页链接（https://www.douyin.com/user/…）或 sec_user_id（不含空格）",
        )

    normalized = f2.like_user_url(raw)
    settings.f2_like_user = normalized
    if persist:
        await _update_env_file({"F2_LIKE_USER": normalized})

    return {
        "message": (f"已保存「我的主页链接」：{normalized}" if normalized else "已清除「我的主页链接」"),
        "like_user": normalized,
    }


@router.put("/f2-like-max-counts")
async def set_f2_like_max_counts(
    max_counts: int = Query(0, ge=0, le=100000, description="最多翻多少条点赞（0=全量翻到底）"),
    persist: bool = Query(True, description="是否持久化写入 .env 文件"),
) -> dict:
    """保存「我的喜欢」每次最多翻多少条点赞作品。

    为什么需要：f2 的点赞分页**没有「遇到已下载就停」**——它从 `cursor=0` 一路翻到底，
    且每页固定 `asyncio.sleep(timeout)`（本机 10 秒）。点赞目录 919 个作品即 ≥46 页、
    ≥7.7 分钟纯等待，**每次运行都一样，哪怕零新增**；同时进度条按「已落盘文件数」
    计算，零新增时会全程停在 0，看起来像卡死。

    点赞列表最新在前，所以只翻最近 N 条即可覆盖新增（f2 的 `-o/--max-counts` 确实
    gate 住翻页循环）。代价：两次运行之间新增点赞超过 N 条会漏，故默认 0（全量，
    行为与改造前一致）。
    """
    from app.config import settings
    from app.routers.ai_shared import _update_env_file

    settings.f2_like_max_counts = max(0, int(max_counts or 0))
    if persist:
        await _update_env_file({"F2_LIKE_MAX_COUNTS": str(settings.f2_like_max_counts)})

    return {
        "message": (
            f"已保存：每次最多翻 {settings.f2_like_max_counts} 条点赞（增量模式）"
            if settings.f2_like_max_counts
            else "已保存：全量翻页到底"
        ),
        "like_max_counts": settings.f2_like_max_counts,
    }


@router.get("/hashtags")
async def scraper_hashtags(
    sort: str = Query("count", pattern="^(count|recent)$"),
    min_count: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
    platform: str | None = Query(
        None, pattern="^(xiaohongshu|douyin)$", description="按平台隔离话题榜"
    ),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """采集话题标签存档：详情页提取的 #话题 按平台隔离统计。

    供「话题 → 定时采集关键词」闭环：定时计划配置页按热度勾选话题
    写入计划 keywords。sort=count（按出现次数）/ recent（按最近出现）；
    platform 传入时只返回该平台（小红书/抖音），不传保持全量兼容。
    """
    from sqlalchemy import select

    from app.models.person import Blogger
    from app.models.scraper import ScraperHashtag

    stmt = (
        select(
            ScraperHashtag.name,
            ScraperHashtag.platform,
            ScraperHashtag.seen_count,
            ScraperHashtag.last_seen_at,
            ScraperHashtag.source_kind,
            ScraperHashtag.source_id,
            Blogger.name.label("blogger_name"),
        )
        .outerjoin(Blogger, Blogger.id == ScraperHashtag.source_id)
        .where(ScraperHashtag.seen_count >= min_count)
    )
    if platform:
        stmt = stmt.where(ScraperHashtag.platform == platform)
    if sort == "recent":
        stmt = stmt.order_by(ScraperHashtag.last_seen_at.desc(), ScraperHashtag.seen_count.desc())
    else:
        stmt = stmt.order_by(ScraperHashtag.seen_count.desc(), ScraperHashtag.last_seen_at.desc())
    stmt = stmt.limit(limit)
    rows = (await db.execute(stmt)).all()
    return {
        "items": [
            {
                "name": r[0],
                "platform": r[1],
                "seen_count": r[2],
                "last_seen_at": format_utc(r[3]),
                "source_kind": r[4],
                "source_id": r[5],
                "blogger_name": r[6],
            }
            for r in rows
        ],
        "total": len(rows),
    }


@router.get("/stats")
async def scraper_stats(days: int = 30) -> dict:
    """采集任务统计看板：近 N 天的总量/成功率/按平台与按日分布。"""
    if days < 1 or days > 365:
        days = 30
    return await scraper_service.get_scraper_stats(days)


@router.get("/collection-roi")
async def collection_roi(
    days: int = Query(180, ge=1, le=3650, description="统计窗口（天）"),
    limit: int = Query(20, ge=1, le=200, description="每个维度最多返回多少行"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """采集 ROI 漏斗：按关键词 / 博主拆解「采集量 → 入库量 → 质量合格率」。

    两个维度的取数口径不同，都不猜、不摊派：CDP 采集走任务级 `items_found`/`items_added`
    并用素材的 `scraper_task_id` 归属合格数；f2 通道没有该关联，按素材的 `source_author`
    聚合。样本为 0 时合格率返回 `null`（前端显示「—」），具体边界见 `coverage.notes`。
    """
    return await scraper_service.get_collection_roi(db, days=days, limit=limit)


@router.get("/cdp-check/{port}")
async def check_cdp_endpoint(port: int) -> dict:
    """检查指定端口的 Chrome 调试连接是否就绪。"""
    return await scraper_service.check_cdp(port)


# ============ Chrome 生命周期管理 ============


@router.post("/chrome/start")
async def chrome_start() -> dict:
    """由后端拉起采集专用 Chrome（调试模式）。

    启动流程含子进程拉起与最长 chrome_startup_timeout 秒的就绪轮询
    （同步 sleep），放入线程池执行，避免阻塞整条事件循环。
    """
    return await asyncio.to_thread(chrome_manager.start)


@router.post("/chrome/stop")
async def chrome_stop() -> dict:
    """停止由后端拉起的采集专用 Chrome（含 taskkill 与等待，走线程池）。"""
    return await asyncio.to_thread(chrome_manager.stop)


@router.get("/chrome/status")
async def chrome_status() -> dict:
    """查询采集专用 Chrome 的连接状态（端口探测含 socket 超时，走线程池）。"""
    return await asyncio.to_thread(chrome_manager.status)


# ============ Cookie 管理 ============


@router.get("/cookie-status")
async def cookie_status(platform: str = "xiaohongshu") -> dict:
    """检查指定平台的 Cookie 文件状态。"""
    return await scraper_service.get_cookie_status(platform)


@router.post("/cookie-verify/{platform}")
async def cookie_verify(platform: str) -> dict:
    """真实校验平台 Cookie 登录态（携带 Cookie 请求平台轻量登录态接口）。

    强制探测（不走缓存）；无 Cookie 文件返回 no_file，网络/风控等
    不确定因素返回 unknown，只有确定性证据才判 invalid。
    """
    return await scraper_service.verify_platform_cookie(platform, force=True)


@router.post("/cookie-import")
async def cookie_import(payload: dict) -> dict:
    """导入平台 Cookie（JSON 格式，自动校验平台合法性）。"""
    return await scraper_service.import_cookies(payload)


@router.post("/xhs-cookie/refresh")
async def refresh_xhs_cookie(
    browser: str = Query(
        "edge",
        min_length=2,
        max_length=20,
        description=(
            "从哪个本机浏览器读取小红书 Cookie：chrome / edge / firefox / chromium 等。"
            "需要该浏览器已登录小红书且通常先完全关闭浏览器"
        ),
    ),
    _api_key: str | None = Depends(require_api_key),
) -> dict:
    """一键读取本机浏览器小红书 Cookie 并写入源配置（不返回 Cookie 原文）。"""
    from app.services.scraper import xhs_cookie

    try:
        async with _XHS_COOKIE_LOCK:
            return await xhs_cookie.refresh_xhs_cookie(browser)
    except xhs_cookie.CookieRefreshError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/cookie/{platform}")
async def delete_cookie(platform: str) -> dict:
    """删除指定平台的 Cookie 文件。"""
    return await scraper_service.delete_cookies(platform)


# ============ 定时采集计划 ============


@router.get("/schedules", response_model=list[ScraperScheduleOut])
async def list_schedules(db: AsyncSession = Depends(get_db)) -> list[ScraperSchedule]:
    """列出全部定时采集计划。"""
    return await scraper_service.list_schedules(db)


@router.post("/schedules", response_model=ScraperScheduleOut, status_code=status.HTTP_201_CREATED)
async def create_schedule(data: ScraperScheduleCreate, db: AsyncSession = Depends(get_db)) -> ScraperSchedule:
    """创建定时采集计划。"""
    return await scraper_service.create_schedule(db, data)


@router.patch("/schedules/{schedule_id}", response_model=ScraperScheduleOut)
async def update_schedule(
    schedule_id: int, data: ScraperScheduleUpdate, db: AsyncSession = Depends(get_db)
) -> ScraperSchedule:
    """更新定时采集计划（启用/停用/改间隔/改关键词等）。"""
    return await scraper_service.update_schedule(db, schedule_id, data)


@router.delete("/schedules/{schedule_id}")
async def delete_schedule(schedule_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """删除定时采集计划。"""
    return await scraper_service.delete_schedule(db, schedule_id)


@router.post("/schedules/{schedule_id}/run")
async def run_schedule_now(schedule_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """立即执行一次定时采集计划。"""
    return await scraper_service.run_schedule_now(db, schedule_id)


# ============ 浏览器插件任务记录 ============


@router.post("/extension-tasks", status_code=status.HTTP_201_CREATED)
async def create_extension_task(payload: dict, db: AsyncSession = Depends(get_db)) -> dict:
    """浏览器插件采集会话开始：创建任务记录并返回 task_id。"""
    task = await scraper_service.create_extension_task(db, payload)
    return {"id": task.id}


@router.post("/extension-tasks/{task_id}/complete")
async def complete_extension_task(task_id: int, payload: dict, db: AsyncSession = Depends(get_db)) -> dict:
    """浏览器插件采集会话结束：汇总发现/入库数量并标记任务完成。"""
    return await scraper_service.complete_extension_task(db, task_id, payload)


# ============ 任务日志 ============


@router.get("/tasks/{task_id}/log")
async def task_log(task_id: int) -> dict:
    """获取采集任务的日志内容（最近 200 行）。"""
    return await scraper_service.get_task_log(task_id)


# ============ 任务取消 ============


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """取消运行中或等待中的采集任务（发送终止信号给子进程）。"""
    return await scraper_service.cancel_scraper_task(db, task_id)


# ============ 创建任务 ============


@router.post("/tasks", response_model=ScraperTaskOut, status_code=status.HTTP_201_CREATED)
async def create_scraper_task(
    data: ScraperTaskCreate,
    db: AsyncSession = Depends(get_db),
) -> ScraperTaskOut:
    """创建并启动一个新的采集任务。

    CDP 模式下会预先检测 Chrome 调试端口，不可用时返回明确的错误提示。
    """
    task = await scraper_service.create_scraper_task(db, data)
    return ScraperTaskOut.model_validate(task)


@router.get("/tasks")
async def list_scraper_tasks(
    platform: str | None = None,
    status: str | None = None,
    sort: str = "newest",  # newest | oldest | most_found | most_added
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取采集任务列表，支持筛选、排序与分页（返回 items + total + stats）。"""
    tasks, total, stats = await scraper_service.list_scraper_tasks(db, platform, status, sort, page, size)
    return {
        "items": [ScraperTaskOut.model_validate(t) for t in tasks],
        "total": total,
        "page": page,
        "size": size,
        "stats": stats,
    }


@router.delete("/tasks/{task_id}", status_code=status.HTTP_200_OK)
async def delete_single_task(task_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """物理删除单条采集任务（素材的 scraper_task_id 自动置 NULL，不删除素材）。"""
    return await scraper_service.delete_single_scraper_task(db, task_id)


@router.delete("/tasks", status_code=status.HTTP_200_OK)
async def clear_all_scraper_tasks(db: AsyncSession = Depends(get_db)) -> dict:
    """物理删除所有采集任务历史记录。"""
    return await scraper_service.clear_all_scraper_tasks(db)


@router.post("/tasks/retry-failed")
async def retry_failed_scraper_tasks(db: AsyncSession = Depends(get_db)) -> dict:
    """重试所有失败的采集任务，使用相同配置重新创建任务。"""
    return await scraper_service.retry_failed_scraper_tasks(db)


@router.post("/tasks/{task_id}/retry")
async def retry_single_task(task_id: int, db: AsyncSession = Depends(get_db)) -> dict:
    """重试单个失败任务，沿用断点续采（不重复采集已处理内容）。"""
    return await scraper_service.retry_single_task(db, task_id)


@router.get("/tasks/{task_id}/results")
async def task_results(
    task_id: int,
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """获取指定采集任务产出的素材列表（缩略图网格）。"""
    return await scraper_service.get_task_results(db, task_id, page, size)


@router.post("/tasks/{task_id}/results/batch-delete")
async def task_results_batch_delete(
    task_id: int,
    payload: dict,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """批量将采集任务产出的指定素材移入垃圾桶（软删除，可恢复）。

    请求体: {"ids": ["id1", "id2", ...], "reason": "不喜欢"}
    reason 为空时按素材状态自动推断（质量审核被拒 → 质量差，其余 → 不喜欢）。
    """
    ids = payload.get("ids", [])
    reason = payload.get("reason")
    return await scraper_service.batch_delete_task_results(db, task_id, ids, reason)
