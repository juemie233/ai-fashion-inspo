"""采集模块集成测试：插件任务记录、任务分页/筛选/统计、定时计划、Cookie 管理。

统一 monkeypatch 采集子进程启动，避免测试中拉起真实 Playwright。
"""

import json

import pytest


@pytest.fixture(autouse=True)
def no_scraper_subprocess(monkeypatch):
    """禁用采集子进程启动（测试不运行真实爬虫）。

    patch 真正的定义点 ``app.services.scraper.process``：若只 patch
    ``scraper_service`` 薄壳 re-export 层的同名符号，``_safe_launch`` 内部
    引用的仍是 process 模块自身的 ``_launch_scraper_process``，测试会真实
    拉起 Playwright 采集子进程，污染测试环境并拖慢用例。
    """
    from app.services.scraper import process

    monkeypatch.setattr(process, "_launch_scraper_process", lambda task_id: None)


def _create_task(client, platform="douyin", keywords=("穿搭",)):
    """创建采集任务（douyin 不触发 CDP 预检，xiaohongshu 需 cdp_port=None）。"""
    r = client.post(
        "/api/scraper/tasks",
        json={"platform": platform, "keywords": list(keywords), "max_count": 5},
    )
    assert r.status_code == 201, r.text
    return r.json()


class TestExtensionTaskFlow:
    """浏览器插件采集会话：任务记录创建 → 素材关联 → 汇总完成 → 结果查看/删除。"""

    def test_full_flow(self, client, upload):
        r = client.post(
            "/api/scraper/extension-tasks",
            json={"platform": "xiaohongshu", "source_url": "https://www.xiaohongshu.com/explore/abc"},
        )
        assert r.status_code == 201
        task_id = r.json()["id"]

        # 素材上传关联任务（带来源 URL，用于验证删除后写入采集墓碑）
        up = upload(
            scraper_task_id=str(task_id),
            source_type="browser_extension",
            source_url="https://www.xiaohongshu.com/explore/abc",
        )
        assert up.status_code == 201, up.text

        # 汇总完成
        r = client.post(
            f"/api/scraper/extension-tasks/{task_id}/complete",
            json={"items_found": 3, "items_added": 1},
        )
        assert r.status_code == 200

        tasks = client.get("/api/scraper/tasks").json()
        t = next(x for x in tasks["items"] if x["id"] == task_id)
        assert t["status"] == "completed"
        assert t["platform"] == "browser_extension"
        assert t["items_found"] == 3
        assert t["items_added"] == 1
        assert t["diagnostics"]  # 有漏斗数据，前端可展示

        # 结果预览能查到该素材
        res = client.get(f"/api/scraper/tasks/{task_id}/results").json()
        assert res["total"] == 1
        assert len(res["items"]) == 1

        # 批量删除结果 → 软删除进入垃圾桶（而非物理删除），任务结果计数同步
        del_res = client.post(
            f"/api/scraper/tasks/{task_id}/results/batch-delete",
            json={"ids": [res["items"][0]["id"]]},
        )
        assert del_res.status_code == 200
        body = del_res.json()
        assert body["trashed_count"] == 1
        assert body["skipped"] == 0
        assert client.get(f"/api/scraper/tasks/{task_id}/results").json()["total"] == 0

        # 软删除即写入采集墓碑，采集器后续不再重复采集该 URL
        assert client.get("/api/scraper/sources").json()["tombstone_count"] == 1

        # 素材进入全局垃圾桶，可恢复
        trash = client.get("/api/inspirations/trash").json()
        assert trash["total"] == 1
        assert trash["items"][0]["id"] == res["items"][0]["id"]

        # 从垃圾桶恢复后重新出现在任务结果中
        r = client.post(f"/api/inspirations/{res['items'][0]['id']}/restore")
        assert r.status_code == 200
        assert client.get(f"/api/scraper/tasks/{task_id}/results").json()["total"] == 1

        # 已在垃圾桶中的素材重复删除：计入 skipped，不报错
        client.post(f"/api/inspirations/{res['items'][0]['id']}/trash")
        del_res2 = client.post(
            f"/api/scraper/tasks/{task_id}/results/batch-delete",
            json={"ids": [res["items"][0]["id"]]},
        )
        assert del_res2.json()["trashed_count"] == 0
        assert del_res2.json()["skipped"] == 1

    def test_upload_with_unknown_task_id(self, client, upload):
        up = upload(scraper_task_id="99999")
        assert up.status_code == 400
        assert "采集任务不存在" in up.json()["detail"]

    def test_complete_unknown_task(self, client):
        r = client.post("/api/scraper/extension-tasks/99999/complete", json={"items_found": 1, "items_added": 1})
        assert r.status_code == 404

    def test_complete_non_extension_task(self, client):
        task = _create_task(client)
        r = client.post(f"/api/scraper/extension-tasks/{task['id']}/complete", json={"items_found": 1, "items_added": 1})
        assert r.status_code == 400


class TestTaskListPagination:
    """任务列表分页、筛选与后端聚合统计。"""

    def test_pagination_and_stats(self, client):
        for i in range(3):
            _create_task(client, keywords=(f"关键词{i}",))
        _create_task(client, platform="xiaohongshu")

        page1 = client.get("/api/scraper/tasks", params={"size": 2}).json()
        assert page1["total"] == 4
        assert len(page1["items"]) == 2
        assert page1["stats"]["pending"] == 4  # 统计覆盖全部筛选结果而非当前页

        page2 = client.get("/api/scraper/tasks", params={"size": 2, "page": 2}).json()
        assert len(page2["items"]) == 2

        dy = client.get("/api/scraper/tasks", params={"platform": "douyin"}).json()
        assert dy["total"] == 3
        xhs = client.get("/api/scraper/tasks", params={"platform": "xiaohongshu"}).json()
        assert xhs["total"] == 1

    def test_sort_modes(self, client):
        _create_task(client, keywords=("a",))
        _create_task(client, keywords=("b",))
        newest = client.get("/api/scraper/tasks", params={"sort": "newest"}).json()
        oldest = client.get("/api/scraper/tasks", params={"sort": "oldest"}).json()
        assert [t["id"] for t in newest["items"]] == list(reversed([t["id"] for t in oldest["items"]]))


class TestSchedules:
    """定时采集计划：CRUD、启停、立即执行。"""

    def _create(self, client, **overrides):
        body = {"platform": "douyin", "keywords": ["穿搭"], "max_count": 10, "interval_minutes": 60}
        body.update(overrides)
        r = client.post("/api/scraper/schedules", json=body)
        assert r.status_code == 201, r.text
        return r.json()

    def test_crud_and_toggle(self, client):
        s = self._create(client)
        assert s["enabled"] is True
        assert s["next_run_at"] is not None
        assert s["keywords"] == ["穿搭"]
        sid = s["id"]

        # 停用：next_run_at 清空
        r = client.patch(f"/api/scraper/schedules/{sid}", json={"enabled": False})
        assert r.json()["next_run_at"] is None

        # 重新启用并改间隔：next_run_at 重新计算
        r = client.patch(f"/api/scraper/schedules/{sid}", json={"enabled": True, "interval_minutes": 720})
        s2 = r.json()
        assert s2["next_run_at"] is not None
        assert s2["interval_minutes"] == 720

        # 列表包含该计划
        assert any(x["id"] == sid for x in client.get("/api/scraper/schedules").json())

        # 删除 + 再删 404
        assert client.delete(f"/api/scraper/schedules/{sid}").status_code == 200
        assert client.delete(f"/api/scraper/schedules/{sid}").status_code == 404

    def test_validation(self, client):
        assert client.post(
            "/api/scraper/schedules", json={"platform": "bilibili", "keywords": ["x"]}
        ).status_code == 400
        assert client.post(
            "/api/scraper/schedules", json={"platform": "douyin", "keywords": []}
        ).status_code == 400
        assert client.post(
            "/api/scraper/schedules", json={"platform": "douyin", "keywords": ["x"], "interval_minutes": 5}
        ).status_code == 422  # 间隔低于下限

    def test_update_editable_fields(self, client):
        """更新计划的关键词/数量/排序/间隔，且「综合」归一化为 None。"""
        s = self._create(client, platform="xiaohongshu", keywords=["穿搭"], sort_mode="latest")
        assert s["sort_mode"] == "latest"

        r = client.patch(
            f"/api/scraper/schedules/{s['id']}",
            json={"keywords": ["法式", "通勤"], "max_count": 50, "sort_mode": "popular", "interval_minutes": 720},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["keywords"] == ["法式", "通勤"]
        assert body["max_count"] == 50
        assert body["sort_mode"] == "popular"
        assert body["interval_minutes"] == 720

        r2 = client.patch(f"/api/scraper/schedules/{s['id']}", json={"sort_mode": "general"})
        assert r2.status_code == 200
        assert r2.json()["sort_mode"] is None

    def test_run_now_creates_task(self, client, monkeypatch):
        # 定时计划「立即执行」对小红书做 CDP 预检；测试环境无 Chrome，mock 为可用。
        # 注意 patch 实际使用点：scraper 服务已按领域拆分，_check_cdp 位于
        # app.services.scraper.schedules（薄壳路径不命中调用点）
        monkeypatch.setattr(
            "app.services.scraper.schedules._check_cdp",
            lambda port, timeout=2.0: (True, "ok", True),
        )

        s = self._create(client, platform="xiaohongshu", keywords=["法式"], sort_mode="latest")
        r = client.post(f"/api/scraper/schedules/{s['id']}/run")
        assert r.status_code == 200
        task_id = r.json()["task_id"]

        tasks = client.get("/api/scraper/tasks").json()
        t = next(x for x in tasks["items"] if x["id"] == task_id)
        assert t["platform"] == "xiaohongshu"
        import json as _json

        assert _json.loads(t["config"])["sort_mode"] == "latest"

    def test_run_now_xiaohongshu_requires_chrome(self, client, monkeypatch):
        """小红书计划「立即执行」前做 CDP 预检，Chrome 不可用时返回 400。"""
        monkeypatch.setattr(
            "app.services.scraper.schedules._check_cdp",
            lambda port, timeout=2.0: (False, "端口无响应", False),
        )
        s = self._create(client, platform="xiaohongshu", keywords=["法式"])
        r = client.post(f"/api/scraper/schedules/{s['id']}/run")
        assert r.status_code == 400
        assert "Chrome" in r.json()["detail"]

    def test_advance_next_run_keeps_rhythm(self):
        """next_run_at 从原到期点推进，而非从当前时间重置（防节奏漂移）。"""
        from datetime import datetime, timedelta, timezone

        from app.services.scraper_service import _advance_next_run

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        # 单周期内迟到：从到期点 + 一个间隔
        due = now - timedelta(minutes=30)
        assert _advance_next_run(60, due, now) == due + timedelta(minutes=60)
        # 停机超过一个周期：推进到未来的第一个执行点
        due2 = now - timedelta(hours=3)
        assert _advance_next_run(60, due2, now) == due2 + timedelta(minutes=60) * 4

    def test_keyword_rotation_by_run_count(self):
        """关键词轮换：按已执行次数轮流取用一个关键词，超过列表长度后从头再来。"""
        import json

        from app.models.scraper import ScraperSchedule
        from app.services.scraper_service import _build_schedule_task_config

        sched = ScraperSchedule(
            platform="douyin", keywords=json.dumps(["法式", "通勤", "街头"], ensure_ascii=False),
            max_count=10, enabled=True, interval_minutes=60,
        )
        # 第 0/1/2 次执行依次使用三个关键词，第 3 次回到第一个（循环）
        for idx, expected in [(0, "法式"), (1, "通勤"), (2, "街头"), (3, "法式")]:
            sched.run_count = idx
            config = _build_schedule_task_config(sched)
            assert config["keywords"] == [expected], f"run_count={idx}"

    def test_keyword_rotation_single_fallback(self):
        """关键词列表只有 1 个时退化为固定关键词（不轮换）。"""
        import json

        from app.models.scraper import ScraperSchedule
        from app.services.scraper_service import _build_schedule_task_config

        sched = ScraperSchedule(
            platform="douyin", keywords=json.dumps(["穿搭"], ensure_ascii=False),
            max_count=10, enabled=True, interval_minutes=60, run_count=7,
        )
        config = _build_schedule_task_config(sched)
        assert config["keywords"] == ["穿搭"]

    def test_run_now_rotates_keywords(self, client):
        """立即执行多次：每次任务使用轮换到的不同关键词。"""
        import json as _json

        s = self._create(client, platform="douyin", keywords=["法式", "通勤", "街头"])
        got: list[str] = []
        for _ in range(3):
            r = client.post(f"/api/scraper/schedules/{s['id']}/run")
            assert r.status_code == 200
            task_id = r.json()["task_id"]
            tasks = client.get("/api/scraper/tasks").json()
            t = next(x for x in tasks["items"] if x["id"] == task_id)
            got.append(_json.loads(t["config"])["keywords"])
        assert got == [["法式"], ["通勤"], ["街头"]]

    async def test_run_now_advances_clock_so_auto_loop_skips(self, client):
        """「立即执行」到期计划后推进 next_run_at，自动循环不再重复触发。"""
        from datetime import datetime, timedelta, timezone

        from sqlalchemy import func, select

        from app.database import async_session
        from app.models.scraper import ScraperSchedule, ScraperTask
        from app.services import scraper_service

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        due = now - timedelta(minutes=10)

        async with async_session() as db:
            sched = ScraperSchedule(
                platform="douyin", keywords='["穿搭"]', max_count=10,
                enabled=True, interval_minutes=60, next_run_at=due, run_count=0,
            )
            db.add(sched)
            await db.commit()
            await db.refresh(sched)
            sid = sched.id

        # 立即执行（douyin 无 CDP 预检）
        async with async_session() as db:
            await scraper_service.run_schedule_now(db, sid)

        # 立即执行已把 next_run_at 推进到未来，自动循环不应再触发
        async with async_session() as db:
            assert await scraper_service.run_due_schedules(db) == 0

        async with async_session() as db:
            task_count = await db.scalar(select(func.count(ScraperTask.id)))
            assert task_count == 1  # 仅「立即执行」创建的那一个任务


class TestCookieManagement:
    """Cookie 导入、状态查询与删除。"""

    def test_import_status_delete(self, client):
        st = client.get("/api/scraper/cookie-status", params={"platform": "xiaohongshu"}).json()
        assert st["exists"] is False

        r = client.post(
            "/api/scraper/cookie-import",
            json={"platform": "xiaohongshu", "cookies": [{"name": "web_session", "value": "abc"}]},
        )
        assert r.status_code == 200
        assert r.json()["imported"] == 1

        st = client.get("/api/scraper/cookie-status", params={"platform": "xiaohongshu"}).json()
        assert st["exists"] is True
        assert st["valid"] is True

        assert client.delete("/api/scraper/cookie/xiaohongshu").status_code == 200
        st = client.get("/api/scraper/cookie-status", params={"platform": "xiaohongshu"}).json()
        assert st["exists"] is False
        assert client.delete("/api/scraper/cookie/xiaohongshu").status_code == 404

    def test_import_rejects_unknown_platform(self, client):
        r = client.post(
            "/api/scraper/cookie-import",
            json={"platform": "weibo", "cookies": [{"name": "a", "value": "b"}]},
        )
        assert r.status_code == 400


class TestStats:
    """采集统计看板聚合接口。"""

    def test_stats_aggregation(self, client):
        for i in range(2):
            _create_task(client, keywords=(f"关键词{i}",))

        s = client.get("/api/scraper/stats", params={"days": 30}).json()
        assert s["total_tasks"] == 2
        assert s["success_rate"] == 0  # 均为 pending
        platforms = {p["platform"] for p in s["by_platform"]}
        assert "douyin" in platforms
        assert sum(d["tasks"] for d in s["by_day"]) == 2


class TestBloggerModeTask:
    """按博主采集任务创建（collect_mode=user）。"""

    def test_create_blogger_mode_task(self, client, create_blogger):
        """博主存在：config 带 collect_mode/blogger_id/max_notes，主页信息保留显式值。"""
        blogger = create_blogger(
            name="采集博主",
            platform_user_id="uid123",
            profile_url="https://www.xiaohongshu.com/user/profile/uid123",
        )
        r = client.post(
            "/api/scraper/tasks",
            json={
                "platform": "xiaohongshu",
                "keywords": [],
                "max_count": 5,
                "cdp_port": None,
                "collect_mode": "user",
                "blogger_id": blogger["id"],
                "max_notes": 30,
            },
        )
        assert r.status_code == 201, r.text
        config = json.loads(r.json()["config"])
        assert config["collect_mode"] == "user"
        assert config["blogger_id"] == blogger["id"]
        assert config["max_notes"] == 30
        assert config["profile_url"] == "https://www.xiaohongshu.com/user/profile/uid123"

    def test_create_blogger_mode_auto_fill_platform_user_id(self, client, create_blogger):
        """未显式传主页信息时，从博主记录自动补齐 platform_user_id。"""
        blogger = create_blogger(name="自动补博主", platform_user_id="auto_uid")
        r = client.post(
            "/api/scraper/tasks",
            json={
                "platform": "xiaohongshu",
                "keywords": [],
                "max_count": 5,
                "cdp_port": None,
                "collect_mode": "user",
                "blogger_id": blogger["id"],
            },
        )
        assert r.status_code == 201, r.text
        config = json.loads(r.json()["config"])
        assert config["platform_user_id"] == "auto_uid"

    def test_create_blogger_mode_missing_blogger_404(self, client):
        """博主不存在 → 404。"""
        r = client.post(
            "/api/scraper/tasks",
            json={
                "platform": "xiaohongshu",
                "keywords": [],
                "max_count": 5,
                "cdp_port": None,
                "collect_mode": "user",
                "blogger_id": 999999,
            },
        )
        assert r.status_code == 404
        assert "博主未找到" in r.json()["detail"]

    def test_create_blogger_mode_no_profile_400(self, client, create_blogger):
        """博主缺主页信息且未显式传 → 400。"""
        blogger = create_blogger(name="无主页博主")
        r = client.post(
            "/api/scraper/tasks",
            json={
                "platform": "xiaohongshu",
                "keywords": [],
                "max_count": 5,
                "cdp_port": None,
                "collect_mode": "user",
                "blogger_id": blogger["id"],
            },
        )
        assert r.status_code == 400
        assert "主页信息" in r.json()["detail"]


class TestDouyinPlatformRules:
    """抖音平台任务创建规则：profile_url 模板、跨平台校验、CDP 预检。"""

    def test_douyin_blogger_profile_url_auto_filled(self, client, create_blogger):
        """抖音按博主采集：仅传 platform_user_id 时自动拼接抖音主页模板。"""
        blogger = create_blogger(
            name="抖音博主", platform="douyin", platform_user_id="dy_uid_1"
        )
        r = client.post(
            "/api/scraper/tasks",
            json={
                "platform": "douyin",
                "keywords": [],
                "max_count": 5,
                "collect_mode": "user",
                "blogger_id": blogger["id"],
            },
        )
        assert r.status_code == 201, r.text
        config = json.loads(r.json()["config"])
        assert config["profile_url"] == "https://www.douyin.com/user/dy_uid_1"
        assert config["collect_mode"] == "user"

    def test_xiaohongshu_blogger_profile_url_template_kept(self, client, create_blogger):
        """小红书按博主采集：模板不变（/user/profile/{uid}），防回归。"""
        blogger = create_blogger(name="小红书博主", platform_user_id="xhs_uid_1")
        # 清空 profile_url 让自动补齐路径生效（fixture 不默认带 profile_url，此处显式留空即可）
        r = client.post(
            "/api/scraper/tasks",
            json={
                "platform": "xiaohongshu",
                "keywords": [],
                "max_count": 5,
                "cdp_port": None,
                "collect_mode": "user",
                "blogger_id": blogger["id"],
                "profile_url": None,
            },
        )
        assert r.status_code == 201, r.text
        config = json.loads(r.json()["config"])
        assert config["profile_url"] == "https://www.xiaohongshu.com/user/profile/xhs_uid_1"

    def test_cross_platform_blogger_rejected(self, client, create_blogger):
        """博主平台与任务平台不符 → 400（避免静默采错人）。"""
        blogger = create_blogger(
            name="跨平台博主", platform="douyin", platform_user_id="u1"
        )
        r = client.post(
            "/api/scraper/tasks",
            json={
                "platform": "xiaohongshu",
                "keywords": [],
                "max_count": 5,
                "cdp_port": None,
                "collect_mode": "user",
                "blogger_id": blogger["id"],
            },
        )
        assert r.status_code == 400
        assert "平台" in r.json()["detail"]

    def test_other_platform_blogger_allowed(self, client, create_blogger):
        """「other」平台博主兼容放行（历史数据无明确平台）。"""
        blogger = create_blogger(
            name="其他平台博主", platform="other", platform_user_id="o1"
        )
        r = client.post(
            "/api/scraper/tasks",
            json={
                "platform": "xiaohongshu",
                "keywords": [],
                "max_count": 5,
                "cdp_port": None,
                "collect_mode": "user",
                "blogger_id": blogger["id"],
            },
        )
        assert r.status_code == 201, r.text

    def test_sources_list_marks_douyin_available(self, client):
        """采集源清单：抖音升级为可用状态并支持 search/user 两模式。"""
        data = client.get("/api/scraper/sources").json()
        douyin = next(s for s in data["sources"] if s["platform"] == "douyin")
        assert douyin["status"] == "available"
        assert "search" in douyin["features"]
        assert "user" in douyin["features"]


async def test_scraper_hashtags_api(client):
    """话题存档接口：热度排序、min_count 过滤、来源博主名。"""
    from app.database import async_session
    from app.models.scraper import ScraperHashtag

    async with async_session() as db:
        db.add_all(
            [
                ScraperHashtag(
                    name="早秋穿搭",
                    platform="xiaohongshu",
                    seen_count=5,
                    source_kind="blogger",
                    source_id=None,
                ),
                ScraperHashtag(
                    name="OOTD",
                    platform="xiaohongshu",
                    seen_count=2,
                    source_kind="blogger",
                    source_id=None,
                ),
                ScraperHashtag(
                    name="小众设计",
                    platform="xiaohongshu",
                    seen_count=1,
                    source_kind="blogger",
                    source_id=None,
                ),
                ScraperHashtag(
                    name="早秋穿搭",
                    platform="douyin",
                    seen_count=9,
                    source_kind="f2",
                    source_id=None,
                ),
            ]
        )
        await db.commit()

    # 默认按热度降序
    r = client.get("/api/scraper/hashtags").json()
    assert [i["name"] for i in r["items"]] == ["早秋穿搭", "早秋穿搭", "OOTD", "小众设计"]
    assert r["items"][0]["seen_count"] == 9
    assert r["total"] == 4

    # min_count 过滤低频噪音
    r2 = client.get("/api/scraper/hashtags", params={"min_count": 2}).json()
    assert [i["name"] for i in r2["items"]] == ["早秋穿搭", "早秋穿搭", "OOTD"]

    # recent 排序 + limit
    r3 = client.get("/api/scraper/hashtags", params={"sort": "recent", "limit": 2}).json()
    assert len(r3["items"]) == 2

    # 无效 sort 参数 → 422
    r4 = client.get("/api/scraper/hashtags", params={"sort": "bad"})
    assert r4.status_code == 422

    # 严格平台隔离：小红书与抖音各自计数、同话题可同时存在
    r5 = client.get("/api/scraper/hashtags", params={"platform": "douyin"}).json()
    assert [(i["name"], i["platform"], i["seen_count"]) for i in r5["items"]] == [
        ("早秋穿搭", "douyin", 9)
    ]
    r6 = client.get("/api/scraper/hashtags", params={"platform": "xiaohongshu"}).json()
    assert [(i["name"], i["seen_count"]) for i in r6["items"]] == [
        ("早秋穿搭", 5),
        ("OOTD", 2),
        ("小众设计", 1),
    ]
    assert client.get(
        "/api/scraper/hashtags", params={"platform": "weibo"}
    ).status_code == 422
