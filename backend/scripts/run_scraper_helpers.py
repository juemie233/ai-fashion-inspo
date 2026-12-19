"""采集主入口的纯配置/计划/诊断/批处理辅助。

从 ``run_scraper.py`` 抽出；均不碰网络/浏览器/数据库，便于独立测试与复用。
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field

from .scraper_common import ScraperBlockedError


@dataclass(frozen=True)
class TaskConfig:
    """采集任务的配置快照（从 ``scraper_tasks.config`` JSON 解析出来的最小集合）。

    单独建模的原因：这段解析原本内联在 700+ 行的 ``run_scraper_sync`` 里，校验失败
    只靠 print + return，既测不到也看不清「缺什么会退出」。抽出来后可单测，
    且错误文案（前端/日志都在看）保持一字不改。
    """

    keywords: list[str]
    max_count: int
    platform: str
    is_blogger: bool
    blogger_id: int | None
    bloggers: list[dict] = field(default_factory=list)
    fetch_all_history: bool = False


def parse_task_config(config: dict, platform: str) -> TaskConfig:
    """解析采集配置并做最小校验（不合法直接抛 ``ValueError``，文案面向用户）。

    Args:
        config: ``scraper_tasks.config`` 解析出的 dict（可能为空）。
        platform: 任务平台（``xiaohongshu`` / ``douyin``）。

    Returns:
        :class:`TaskConfig`。

    Raises:
        ValueError: 按博主采集缺 ``blogger_id``，或搜索采集没有关键词。
    """
    keywords = [k.strip() for k in config.get("keywords", []) if k.strip()]
    max_count = int(config.get("max_count", 50))
    # 采集模式：search 关键词搜索（默认）| user 单个博主 | user_batch 批量博主
    mode = config.get("collect_mode") or config.get("mode") or "search"
    is_blogger = mode in ("user", "user_batch")
    blogger_id: int | None = None
    bloggers: list[dict] = []
    if is_blogger:
        if mode == "user_batch":
            if platform != "xiaohongshu":
                raise ValueError("批量按博主采集当前仅支持小红书")
            raw_bloggers = config.get("bloggers")
            if not isinstance(raw_bloggers, list) or not raw_bloggers:
                raise ValueError("批量按博主采集缺少 bloggers")
            for item in raw_bloggers:
                if not isinstance(item, dict):
                    raise ValueError("批量按博主采集配置格式不正确")
                raw_bid = item.get("blogger_id")
                profile_url = str(item.get("profile_url") or "").strip()
                uid = str(item.get("platform_user_id") or "").strip()
                if not raw_bid:
                    raise ValueError("批量按博主采集缺少 blogger_id")
                if not profile_url and not uid:
                    raise ValueError("批量按博主采集缺少主页信息（profile_url / 平台用户 ID）")
                bloggers.append(
                    {
                        "blogger_id": int(raw_bid),
                        "profile_url": profile_url,
                        "platform_user_id": uid,
                    }
                )
        else:
            raw_bid = config.get("blogger_id")
            if not raw_bid:
                raise ValueError("按博主采集缺少 blogger_id")
            blogger_id = int(raw_bid)
    if not keywords and not is_blogger:
        raise ValueError("无关键词")
    return TaskConfig(
        keywords=keywords,
        max_count=max_count,
        platform=platform,
        is_blogger=is_blogger,
        blogger_id=blogger_id,
        bloggers=bloggers,
        fetch_all_history=bool(config.get("fetch_all_history")),
    )


def format_funnel_summary(
    *,
    items_found: int,
    skipped_existing: int,
    skipped_content_dup: int,
    skipped_non200: int,
    skipped_network: int,
    skipped_video: int,
    items_added: int,
) -> str:
    """把采集漏斗渲染成定宽文本框（纯函数：可单测，也避免报告里数字与统计脱节）。"""
    return "\n".join(
        (
            "",
            "  ╔══════════════════════════════════════════",
            "  ║ 采集漏斗汇总",
            "  ╠══════════════════════════════════════════",
            f"  ║ 搜索提取总数:   {items_found}",
            f"  ║ 跨次已存在:     {skipped_existing}",
            f"  ║ 内容MD5重复:    {skipped_content_dup}",
            f"  ║ HTTP 非 200:    {skipped_non200}",
            f"  ║ 网络失败:       {skipped_network}",
            f"  ║ 视频跳过:       {skipped_video}",
            f"  ║ ★ 最终入库:     {items_added}",
            "  ╚══════════════════════════════════════════",
        )
    )


@dataclass(frozen=True)
class SearchPlan:
    """一次采集的执行计划（关键词 × 排序）与断点计数。

    ``resumed`` 只用于日志：告诉用户「这是接着上次跑的」，不参与任何逻辑判断，
    避免把「是否恢复」混进计划本身。
    """

    plan: list[dict]
    done: int
    items_found: int
    items_added: int
    resumed: bool = False


def build_search_plan(
    *,
    keywords: list[str],
    platform: str,
    config: dict,
    is_blogger: bool,
    resume: dict | None,
) -> SearchPlan:
    """构建（或从 resume_token 恢复）搜索执行计划。

    三支语义（与改造前逐行一致）：

    1. **按博主采集**：不走关键词计划，一轮完成 → 空计划；
    2. **有断点**（且计划非空）：原样恢复 plan/done/累计计数，保证跨重启顺序确定；
    3. **首次运行**：关键词**打乱一次**后按平台展开——
       抖音网页版不支持排序切换，固定综合排序单组合；
       小红书按 ``sort_mode`` 展开：latest/popular/general 各对应一种排序，
       **默认（未配置）只跑综合**；未知取值也只回退综合（历史配置也兼容
       time_descending / popularity_descending 原值），不再静默乘三。

    Args:
        keywords: 已清洗的关键词列表。
        platform: ``xiaohongshu`` / ``douyin``。
        config: 任务配置 dict（读 ``sort_mode``）。
        is_blogger: 是否按博主采集。
        resume: 解析后的 resume_token（可为 None）。

    Returns:
        :class:`SearchPlan`；``resumed`` 为 True 表示沿用了断点。
    """
    if is_blogger:
        return SearchPlan(plan=[], done=0, items_found=0, items_added=0)

    if resume and isinstance(resume.get("plan"), list) and resume["plan"]:
        return SearchPlan(
            plan=resume["plan"],
            done=int(resume.get("done", 0)),
            items_found=int(resume.get("items_found", 0)),
            items_added=int(resume.get("items_added", 0)),
            resumed=True,
        )

    shuffled = list(keywords)
    random.shuffle(shuffled)
    if platform == "douyin":
        # 抖音网页版不支持排序切换：固定综合排序单组合
        plan = [{"k": kw, "s": "general"} for kw in shuffled]
    else:
        sort_mode = config.get("sort_mode") or "general"
        sorts = {
            "latest": ["time_descending"],
            "popular": ["popularity_descending"],
            "general": ["general"],
            "time_descending": ["time_descending"],
            "popularity_descending": ["popularity_descending"],
        }.get(sort_mode, ["general"])
        plan = [{"k": kw, "s": s} for kw in shuffled for s in sorts]
    return SearchPlan(plan=plan, done=0, items_found=0, items_added=0)


def diagnose_empty_result(
    *,
    platform: str,
    items_found: int,
    per_search: list[dict],
    login_ok: bool,
) -> str | None:
    """颗粒无收时给出可读的失败原因（纯函数；有收获或没有搜索明细就返回 None）。

    三条口径（与改造前的内联实现逐字一致）：

    - 搜索明细里带 error → 拼成「A | B」并截断到 500 字；
    - 其中抖音 + 未登录 + 「导航失败」→ 补一句**可操作**指引（真实案例：任务 #43，
      只写「导航失败」让人无从下手）；
    - 抖音无显式 error 但提取为 0 → 只陈述事实与排查方向，不臆测原因。

    为什么抽出来：这段文案会直接进 `scraper_tasks.error` 并在前端任务详情展示，
    「登录墙」那句尤其关键——它决定用户下一步是去登录还是去查选择器。
    """
    if items_found != 0 or not per_search:
        return None

    errors = [s.get("error", "") for s in per_search if s.get("error")]
    if errors:
        error_msg = " | ".join(errors)[:500]
        # 抖音未登录时导航失败几乎必然是登录墙：给出可操作指引
        if platform == "douyin" and not login_ok and "导航失败" in error_msg:
            error_msg = f"{error_msg}（检测到抖音未登录：请在调试 Chrome 中登录抖音后重试）"[:500]
        return error_msg

    if platform == "douyin":
        # 搜索路径的所有失败模式均已带明确漏斗 error，此处仅为兜底
        return "抖音采集提取 0 个作品链接（具体原因见任务日志与漏斗明细）"[:500]
    return None


def run_blogger_batch(
    targets: list[dict],
    run_one: Callable[[dict, int], tuple[int, int, list[dict]]],
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> tuple[int, int, int, list[dict], int]:
    """串行执行多博主采集：非致命错误按博主记录并继续，致命风控才停止。

    Returns:
        ``(items_found, items_added, notes_processed, summaries, failed_bloggers)``；
        summaries 仅保留每个博主的聚合与最近 5 条笔记日志，避免全量历史把
        诊断 JSON 撑爆。``run_one`` 出错时由本函数按博主隔离。
    """
    total_found = 0
    total_added = 0
    notes_processed = 0
    failed_bloggers = 0
    summaries: list[dict] = []
    for idx, target in enumerate(targets, 1):
        target_id = int(target.get("blogger_id") or 0)
        profile_url = str(target.get("profile_url") or "")
        print(f"\n[{idx}/{len(targets)}] 按博主采集：blogger_id={target_id}")
        try:
            found, added, notes = run_one(target, target_id)
        except ScraperBlockedError as exc:
            if exc.is_fatal:
                raise
            failed_bloggers += 1
            summaries.append(
                {
                    "keyword": f"博主 #{target_id}",
                    "blogger_id": target_id,
                    "profile_url": profile_url,
                    "items_found": 0,
                    "items_added": 0,
                    "notes_processed": 0,
                    "error": str(exc)[:300],
                }
            )
            print(f"  [跳过博主] {target_id}：{exc}")
            continue
        except Exception as exc:  # noqa: BLE001 单博主失败不拖垮整批
            failed_bloggers += 1
            summaries.append(
                {
                    "keyword": f"博主 #{target_id}",
                    "blogger_id": target_id,
                    "profile_url": profile_url,
                    "items_found": 0,
                    "items_added": 0,
                    "notes_processed": 0,
                    "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                }
            )
            print(f"  [跳过博主] {target_id}：{type(exc).__name__}: {exc}")
            continue
        total_found += found
        total_added += added
        notes_processed += len(notes)
        summaries.append(
            {
                "keyword": f"博主 #{target_id}",
                "blogger_id": target_id,
                "profile_url": profile_url,
                "items_found": found,
                "items_added": added,
                "notes_processed": len(notes),
                # 只保留最近 5 条笔记日志作为样本，不把全历史写进 diagnostics
                "notes_sample": notes[-5:],
            }
        )
        if on_progress is not None:
            on_progress(total_found, total_added)
    return total_found, total_added, notes_processed, summaries, failed_bloggers
