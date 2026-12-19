"""FastAPI 应用入口。"""

import asyncio
import hmac
import logging
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from app.logging_config import (
    request_id_var,
    setup_logging,
    setup_uvicorn_access_log,
)

from app.services.person.base import (
    PersonConflictError,
    PersonHasInspirationsError,
    PersonNotFoundError,
)
from app.config import settings
from app.background_tasks import (
    _backfill_task_result_summaries,
    _cleanup_crop_temps_on_startup,
    _scraper_schedule_loop,
    _sweep_expired_trash,
)
from app.database import init_db, run_migrations
from app.db_migrations import compute_schema_version, ensure_schema
from app.routers import (
    app_release,
    garments,
    generate,
    inspirations,
    tags,
    files,
    search,
    ai,
    scraper,
    spider_xhs,
    ws,
    admin,
    tasks,
    bloggers,
    models,
    face_scan,
    health,
    collections,
    exports,
    folder_tags,
    favorites,
    pose_gallery,
)
from app.utils.auth import (
    NO_API_KEY_LOOPBACK_ONLY_DETAIL,
    is_destructive_route,
    is_loopback_host,
)
from app.exceptions import (
    AppException,
    AuthenticationException,
    AuthorizationException,
    NotFoundException,
    ValidationException,
)

logger = logging.getLogger(__name__)

# 业务异常 → HTTP 状态码映射（未列出的 AppException 子类统一按 500 处理）
_APP_EXCEPTION_STATUS: dict[type[AppException], int] = {
    NotFoundException: 404,
    ValidationException: 400,
    AuthenticationException: 401,
    AuthorizationException: 403,
}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """应用启动与关闭事件处理。"""
    # 日志最先初始化：uvicorn 自己的 configure_logging 只配 uvicorn.*、不配 root，
    # 不在这里补 root handler 的话 app.* 的业务日志会被静默丢弃（P0-1）。
    setup_logging("api")
    setup_uvicorn_access_log()

    # 安全护栏：绑定非回环地址（0.0.0.0 / 局域网 IP）且未配置 API_KEY 时，只放行
    # 回环地址的 HTTP 请求，所有非回环请求一律 401（见 no_api_key_loopback_only_middleware）。
    # 手机/局域网要用必须配 API_KEY。
    _loopback_hosts = {"127.0.0.1", "localhost", "::1"}
    if settings.host not in _loopback_hosts and not settings.api_key:
        logger.warning(
            "安全警告：当前绑定非回环地址 %s 但未配置 API_KEY，所有非本机 HTTP 请求"
            "（含读接口/健康检查）将返回 401。手机/局域网使用请运行 "
            "scripts/ops/generate_api_key.py 生成密钥并写入 backend/.env，"
            "或把 host 改回 127.0.0.1（仅本机访问）。",
            settings.host,
        )

    # 启动：确保存储目录存在
    for dir_path in settings.storage_dirs.values():
        os.makedirs(dir_path, exist_ok=True)

    # 启动兜底清理裁剪临时残留（进程崩溃/异常中断才会留下；失败只 warning）
    try:
        await _cleanup_crop_temps_on_startup()
    except Exception as e:  # noqa: BLE001 —— 双保险：清理失败绝不阻断启动
        logger.warning("[启动清理] 裁剪临时文件清理异常: %s", e)

    # 启动时清理过期的 reset/restore 前快照（保留 7 天，reset/restore 为低频
    # 操作，启动清理一次即可，无需周期轮询；失败不影响启动）
    try:
        from app.routers.ai_reset import cleanup_expired_snapshots

        await asyncio.to_thread(cleanup_expired_snapshots)
    except Exception as e:
        logger.warning(f"[启动清理] 过期快照清理失败: {e}")

    # Alembic 正式迁移必须最先执行：空库由 baseline 建表、历史库 stamp 到
    # baseline、已管理库升级增量。若先跑 create_all，会把增量迁移中的新表
    # 抢建出来，导致后续 upgrade 永远失败（table already exists）且版本停摆。
    await asyncio.to_thread(run_migrations)

    # create_all 兜底：仅补齐 metadata 中未被迁移覆盖的表（正常情况是 no-op）
    await init_db()

    # 手写迁移兜底（Alembic 不可用或失败时仍能补齐缺失列）
    await ensure_schema()

    # 列表摘要回填：历史任务的 result_summary 为空时按 result 生成
    # （2026-11-03 评审 P1-2；失败不阻断启动，列表会退回读取 result 前缀）
    try:
        filled = await _backfill_task_result_summaries()
        if filled:
            logger.info("[启动] 已补齐 %s 条任务列表摘要", filled)
    except Exception as e:  # noqa: BLE001 —— 摘要回填失败不阻断启动
        logger.warning("[启动] 任务列表摘要回填失败（列表退回旧前缀策略）: %s", e)

    # 任务完整 result 保留策略（2026-11-06 数据库审查 P1-2）：只清终态且超期的
    # result，result_summary 原样保留；失败不阻断启动
    try:
        from app.services.task_retention import prune_task_results_in_session

        pruned = await prune_task_results_in_session()
        if pruned["pruned"]:
            logger.info(
                "[启动] 任务结果保留策略清空 %s 条 result（约 %.1f MB）",
                pruned["pruned"],
                pruned["bytes"] / 1048576,
            )
    except Exception as e:  # noqa: BLE001
        logger.warning("[启动] 任务结果保留清理失败: %s", e)

    # 出图批次 running 对账（2026-11-06 数据库审查 P1-3）：任务消失/终态/超时的
    # running 批次标 failed，否则候选目录永远不会进入过期清理
    try:
        from app.database import async_session
        from app.services.generation_service import reconcile_stale_generation_runs

        async with async_session() as db:
            reconciled = await reconcile_stale_generation_runs(db)
        if reconciled["reconciled"]:
            logger.info("[启动] 已对账 %s 个停滞出图批次", reconciled["reconciled"])
    except Exception as e:  # noqa: BLE001
        logger.warning("[启动] 出图批次对账失败: %s", e)

    # 启动时清理遗留的僵尸任务
    from app.database import async_session
    from sqlalchemy import update
    from app.models.scraper import ScraperTask

    async with async_session() as db:
        result = await db.execute(
            update(ScraperTask)
            .where(ScraperTask.status.in_(["running", "pending"]))
            .values(status="failed", error="进程异常终止：后端服务重启导致采集中断")
        )
        if result.rowcount:
            await db.commit()
            logger.info(f"已清理 {result.rowcount} 个僵尸采集任务")

    # 导入预设标签
    from app.database import async_session
    from app.services.tag_service import seed_tags

    async with async_session() as db:
        added = await seed_tags(db)
        if added:
            await db.commit()
            logger.info(f"已导入 {added} 个预设标签")

    # 收藏合集的两个一级节点（系统入库手动收藏 / 抖音入库自动收藏）：迁移里已建，
    # 这里兜一层保证结构不变量自愈（用户删过、或新库迁移尚未覆盖时不会缺一级分类）
    from app.services import collection_service

    async with async_session() as db:
        roots = await collection_service.ensure_root_collections(db)
        logger.info(f"收藏合集一级节点就绪：{roots}")

    # 垃圾桶：保留期 > 0 时才启动时清理一次过期素材，并拉起周期性自动清理任务；
    # 保留期 <= 0（禁用自动回收）时跳过，垃圾桶素材永不自动删除。
    from app.services import inspiration_service

    if settings.trash_retention_days > 0:
        async with async_session() as db:
            try:
                swept = await inspiration_service.purge_trash(db, only_expired=True)
                if swept.get("deleted"):
                    logger.info(f"[垃圾桶] 启动清理 {swept['deleted']} 个过期素材")
            except Exception as e:
                logger.warning(f"[垃圾桶] 启动清理失败: {e}")

    sweep_task = asyncio.create_task(_sweep_expired_trash())
    schedule_task = asyncio.create_task(_scraper_schedule_loop())

    # 启动后自动补备（与每日 03:00 的 schtasks 双通道，backup.lock 互斥）；
    # 可通过 .env 的 BACKUP_ON_STARTUP=false 关闭
    backup_task = None
    if settings.backup_on_startup:
        from app.services.backup_service import _startup_backup_loop

        backup_task = asyncio.create_task(_startup_backup_loop())
        logger.info(
            f"[启动补备] 已启用：{settings.backup_startup_delay_minutes} 分钟后检查，"
            f"目标 {settings.backup_target_path}，近期（{settings.backup_min_interval_hours}h 内）"
            f"有成功备份则跳过"
        )

    logger.info(f"{settings.app_name} v{settings.app_version} 启动于端口 {settings.port}")
    yield
    # 关闭：取消周期性清理、定时采集与启动补备任务
    for task in (sweep_task, schedule_task, backup_task):
        if task is None:
            continue
        task.cancel()
        try:
            await task
        except asyncio.CancelledError as exc:
            logger.debug("lifespan: 忽略异常（预期降级）：%s", exc)
            pass
    logger.info("正在关闭...")


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    lifespan=lifespan,
)

# CORS 中间件 — 本地开发允许所有来源
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def destructive_api_key_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """破坏性接口的 API Key 认证 + 未配置密钥时的回环限制。

    命中 DESTRUCTIVE_ROUTES 清单的写操作（不可恢复删除/重置/批量破坏）需要
    有效的 X-API-Key；未配置 api_key 时只允许本机回环来源，非回环一律 401
    （中文提示见 ``NO_API_KEY_LOOPBACK_ONLY_DETAIL``）。来源判定只看
    ``request.client.host``，不信任 X-Forwarded-For 等可伪造请求头。
    读接口与普通写接口不受本中间件影响。
    """
    if not is_destructive_route(request.method, request.url.path):
        return await call_next(request)
    if not settings.api_key:
        # 未配置密钥 ≠ 无鉴权：把安全边界收到本机，避免 HOST=0.0.0.0 时局域网
        # 任意客户端可清空垃圾桶/物理删除（task-7，口径与 require_api_key 一致）。
        client_host = request.client.host if request.client else None
        if not is_loopback_host(client_host):
            logger.warning(
                "拒绝破坏性接口：未配置 API_KEY 且来源非回环（client=%s, %s %s）",
                client_host,
                request.method,
                request.url.path,
            )
            return JSONResponse(
                status_code=401,
                content={"detail": NO_API_KEY_LOOPBACK_ONLY_DETAIL},
            )
        return await call_next(request)

    api_key = request.headers.get("X-API-Key")
    if not api_key:
        return JSONResponse(
            status_code=401,
            content={"detail": "缺少 API 密钥，请在请求头中提供 X-API-Key"},
        )
    # 常数时间比较，避免时序侧信道泄露密钥前缀
    if not hmac.compare_digest(api_key, settings.api_key):
        return JSONResponse(status_code=403, content={"detail": "API 密钥无效"})
    return await call_next(request)


@app.middleware("http")
async def no_api_key_loopback_only_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """未配置 API_KEY 时，**所有**非回环 HTTP 请求一律 401。

    这是单机本地部署的安全边界（CLAUDE.md「认证」）：api_key 为空时只放行
    回环地址，而不是只保护破坏性接口——否则 HOST=0.0.0.0 时局域网的任何客户端
    都能完整读写素材库。配置了 API_KEY 时本中间件不拦截，按既有逻辑
    （破坏性接口校验 X-API-Key）处理。

    来源只看 TCP 对端 ``request.client.host``；不信任 X-Forwarded-For 等
    客户端可控请求头。``testclient``（pytest TestClient 固定 host）视为回环。
    """
    if settings.api_key:
        return await call_next(request)
    client_host = request.client.host if request.client else None
    if not is_loopback_host(client_host):
        logger.warning(
            "拒绝非回环请求：未配置 API_KEY（client=%s, %s %s）",
            client_host,
            request.method,
            request.url.path,
        )
        return JSONResponse(
            status_code=401,
            content={"detail": NO_API_KEY_LOOPBACK_ONLY_DETAIL},
        )
    return await call_next(request)


@app.middleware("http")
async def request_context_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """请求关联 ID + 慢请求记账 + 未处理异常的堆栈（P0-2 / P1-3）。

    - 每请求生成 ``request_id``（优先复用调用方传入的 ``X-Request-ID``），写进
      contextvar，日志格式里的 ``req=`` 自动带上；响应头回传，便于前端把用户
      看到的报错与 backend.log 对上；
    - 慢请求（> ``settings.slow_request_ms``）记一条 WARNING：uvicorn 的访问
      日志不再记 2xx，慢请求靠这条可见；
    - 未处理异常：先用带 request_id 的 ``logger.exception`` 落完整堆栈，再返回
      统一 ``{"detail": ...}`` 500（不让 uvicorn 再打一遍重复 traceback）。

    为什么中间件里自己兜 500：Starlette 的 ``ServerErrorMiddleware`` 在用户
    中间件之外，异常一路抛出去后 request_id 上下文已经被 reset，堆栈日志里就
    没有关联 ID；在这里截住才能保证「日志里的堆栈」和「前端拿到的 ID」对应。
    """
    request_id = request.headers.get("X-Request-ID") or uuid4().hex[:12]
    request.state.request_id = request_id
    token = request_id_var.set(request_id)
    started = time.perf_counter()
    try:
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - started) * 1000
        if elapsed_ms >= settings.slow_request_ms:
            logger.warning(
                "慢请求 %s %s -> %s（%.0fms）",
                request.method,
                request.url.path,
                response.status_code,
                elapsed_ms,
            )
    except Exception:  # noqa: BLE001 —— 全局兜底，日志留堆栈后返回统一 500
        elapsed_ms = (time.perf_counter() - started) * 1000
        logger.exception("未处理异常 %s %s（%.0fms）", request.method, request.url.path, elapsed_ms)
        response = JSONResponse(status_code=500, content={"detail": "服务器内部错误"})
    finally:
        request_id_var.reset(token)
    response.headers["X-Request-ID"] = request_id
    return response


# ── 人物模块的领域异常 → HTTP 状态码（集中一处，路由层不再逐处转译）──
# 这三个异常此前在每个路由里被 try/except 手工翻译成 404/409/400（29 处样板，顺带带来
# ruff B904）。现在只在这里声明一次：服务层直接抛领域异常，由 Starlette 统一转成
# {"detail": ...}，与原先手工 HTTPException 的响应完全一致。
@app.exception_handler(PersonNotFoundError)
async def _person_not_found_handler(request: Request, exc: PersonNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": exc.message})


@app.exception_handler(PersonConflictError)
async def _person_conflict_handler(request: Request, exc: PersonConflictError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": exc.message})


@app.exception_handler(PersonHasInspirationsError)
async def _person_has_inspirations_handler(request: Request, exc: PersonHasInspirationsError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": exc.message})


@app.exception_handler(AppException)
async def app_exception_handler(request: Request, exc: AppException) -> JSONResponse:
    """业务异常统一转换：保持 {detail} 错误响应契约，服务层可抛领域异常。

    Starlette 按 MRO 匹配处理器，注册基类即可捕获全部子类；
    映射表未覆盖的异常类型按 500 处理，消息原文返回便于排查。
    """
    status_code = 500
    for exc_type, code in _APP_EXCEPTION_STATUS.items():
        if isinstance(exc, exc_type):
            status_code = code
            break
    return JSONResponse(status_code=status_code, content={"detail": exc.message})


# 注册路由
app.include_router(inspirations.router)
app.include_router(app_release.router)
app.include_router(tags.router)
app.include_router(files.router)
app.include_router(search.router)
app.include_router(ai.router)
app.include_router(scraper.router)
app.include_router(spider_xhs.router)
app.include_router(admin.router)
app.include_router(ws.router)
app.include_router(tasks.router)
app.include_router(bloggers.router)
app.include_router(models.router)
app.include_router(face_scan.router)
app.include_router(face_scan.match_router)
app.include_router(generate.router)
app.include_router(garments.router)
app.include_router(health.router)
app.include_router(collections.router)
app.include_router(folder_tags.router)
app.include_router(exports.router)
app.include_router(favorites.router)
app.include_router(pose_gallery.router)


@app.get("/api/health")
async def health_check() -> dict:
    """健康检查端点。

    返回 schema_version 供前端启动时比对，检测前后端契约是否一致。
    """
    return {
        "status": "ok",
        "app": settings.app_name,
        "version": settings.app_version,
        "schema_version": compute_schema_version(),
    }
