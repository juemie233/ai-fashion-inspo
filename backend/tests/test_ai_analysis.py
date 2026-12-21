"""AI 分析与质量审核核心链路集成测试（模拟 Ollama，不依赖本地模型）。

复用 test_ai_models 的 FakeAsyncClient 思路，但按 /api/chat 的 prompt 内容
路由到不同预设输出，覆盖：
- 完整穿搭分析（analyze_image 保存标签 + 写日志）
- 质量审核二分类（approved / rejected）
- 穿搭大标签建议（只建议不入库）
- 质量统计口径、批量审核/重审任务创建
"""

import httpx
import pytest

from app.config import settings

from app.database import async_session
from app.models.inspiration import Inspiration
from app.models.tag import InspirationTag, Tag


class FakeResponse:
    """模拟 httpx.Response 的最小接口。"""

    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        # httpx.Response.text 的最小模拟：非 200 时调用方要读它判断错误类型
        # （如 Ollama 的 "context length" 超长提示）。缺这个属性会让请求路径抛
        # AttributeError，而不是走「降级返回 None」的分支。
        self.text = ""

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"http {self.status_code}")


class FakeOllamaClient:
    """模拟 httpx.AsyncClient：按 /api/chat 的 prompt 内容返回预设模型输出。"""

    # 穿搭二分类结果，测试可覆盖（rejected 用例置为 False）
    outfit_is_outfit = True
    # 穿搭分析输出覆盖（重分析测试用）；None 时用内置默认
    analysis_override: str | None = None
    # 袜类二次验证判定（leg 裁剪定向提问的响应），默认连裤袜
    sock_verdict: str = "连裤袜"

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def post(self, url, json=None, **kwargs):
        if url.endswith("/api/chat"):
            content = self._content_for(json or {})
            return FakeResponse(
                200, {"message": {"content": content}, "done_reason": "stop"}
            )
        return FakeResponse(404, {})

    @classmethod
    def _content_for(cls, body):
        try:
            prompt = body["messages"][0]["content"]
        except (KeyError, IndexError, TypeError):
            prompt = ""
        if "穿搭标签总结" in prompt:
            return '{"outfit_tags": ["法式连衣裙穿搭", "白色系穿搭"]}'
        if "完整的真人穿搭照片" in prompt:
            verdict = "true" if cls.outfit_is_outfit else "false"
            return f'{{"is_outfit": {verdict}, "reason": "穿搭照片"}}'
        if "疑似由 AI 生成" in prompt:
            return '{"is_ai_generated": false, "confidence": 0.1}'
        # 袜类二次验证（腿部放大裁剪定向提问）：返回配置的判定
        if "腿部放大裁剪" in prompt:
            return f'{{"sock": "{cls.sock_verdict}"}}'
        # 默认：完整穿搭分析（测试可覆盖 analysis_override 返回不同标签集）
        if cls.analysis_override is not None:
            return cls.analysis_override
        return '{"style": ["法式"], "items": [{"type": "连衣裙"}], "dominant_colors": ["#FFFFFF"]}'


@pytest.fixture
def fake_ollama(monkeypatch):
    """把 httpx.AsyncClient 替换为 FakeOllamaClient（服务内函数均运行时 import httpx）。"""
    monkeypatch.setattr(httpx, "AsyncClient", FakeOllamaClient)
    FakeOllamaClient.outfit_is_outfit = True  # 每个用例重置
    FakeOllamaClient.analysis_override = None


async def _inspiration_tags(inspiration_id: str) -> dict[str, str]:
    """返回素材当前标签 {标签名: 关联 source}。"""
    async with async_session() as db:
        from sqlalchemy import select

        rows = await db.execute(
            select(Tag.name, InspirationTag.source)
            .join(Tag, Tag.id == InspirationTag.tag_id)
            .where(InspirationTag.inspiration_id == inspiration_id)
        )
        return {name: source for name, source in rows.all()}


async def test_reanalysis_replaces_ai_tags_keeps_tag_rows(
    client, upload, fake_ollama
):
    """重新分析：旧 AI 标签关联被清除、新 AI 标签生效；标签本身不删除。"""
    from app.services.ai_service.analyze import analyze_image

    insp = upload().json()
    # 第一次分析：法式 + 连衣裙
    async with async_session() as db:
        assert await analyze_image(db, insp["id"], insp["file_path"]) is True
    tags1 = await _inspiration_tags(insp["id"])
    assert {"法式", "连衣裙"} <= set(tags1)
    assert all(s == "ai_generated" for s in tags1.values())

    # 第二次分析：日系 + 百褶裙（完全不同的标签集）
    FakeOllamaClient.analysis_override = (
        '{"style": ["日系"], "items": [{"type": "百褶裙"}]}'
    )
    async with async_session() as db:
        assert await analyze_image(db, insp["id"], insp["file_path"]) is True

    tags2 = await _inspiration_tags(insp["id"])
    # 旧 AI 关联消失，新 AI 关联出现
    assert "法式" not in tags2 and "连衣裙" not in tags2
    assert "日系" in tags2 and "百褶裙" in tags2
    assert all(s == "ai_generated" for s in tags2.values())

    # 旧标签本身仍保留在 tags 表中（未被删除，仅解除关联）
    async with async_session() as db:
        from sqlalchemy import func, select

        orphan = await db.execute(
            select(func.count()).select_from(Tag).where(Tag.name.in_(["法式", "连衣裙"]))
        )
        assert orphan.scalar() == 2


async def test_reanalysis_preserves_manual_and_seed_tags(
    client, upload, fake_ollama
):
    """重新分析只清 AI 关联：手动标签与种子标签关联保留。"""
    from app.services.ai_service.analyze import analyze_image

    insp = upload().json()
    # 首次分析产生 AI 标签
    async with async_session() as db:
        await analyze_image(db, insp["id"], insp["file_path"])
    # 手动添加一个标签（source=manual 关联）
    client.post(f"/api/inspirations/{insp['id']}/tags", json={"names": ["手动标签"]})
    # 预置一个种子标签并关联（模拟种子标签关联 source=manual）
    async with async_session() as db:
        from app.models.tag import InspirationTag

        # 法式 已作为 AI 关联存在；额外造一个种子标签并手动关联
        # （这里原先还有个未使用的 `seed =` 查询，ruff 报未用变量，已删）
        seed_tag = Tag(name="种子测试标签", category="free", source="seed")
        db.add(seed_tag)
        await db.flush()
        db.add(
            InspirationTag(
                inspiration_id=insp["id"], tag_id=seed_tag.id, confidence=1.0,
                source="manual",
            )
        )
        await db.commit()

    before = await _inspiration_tags(insp["id"])
    assert "手动标签" in before and "种子测试标签" in before

    # 重新分析
    FakeOllamaClient.analysis_override = '{"style": ["街头"]}'
    async with async_session() as db:
        await analyze_image(db, insp["id"], insp["file_path"])

    after = await _inspiration_tags(insp["id"])
    # 手动标签与种子标签关联保留
    assert "手动标签" in after and after["手动标签"] == "manual"
    assert "种子测试标签" in after and after["种子测试标签"] == "manual"
    # 旧 AI 标签 法式/连衣裙 被替换
    assert "法式" not in after
    # 新 AI 标签生效
    assert after.get("街头") == "ai_generated"


async def test_reanalysis_manual_same_name_not_overwritten(
    client, upload, fake_ollama
):
    """手动关联与 AI 同名标签时，该关联保持 manual，重分析不被误删为 AI。"""
    from app.services.ai_service.analyze import analyze_image

    insp = upload().json()
    # 先手动关联「法式」（此时标签由 get_or_create_tag 以 manual 创建）
    client.post(f"/api/inspirations/{insp['id']}/tags", json={"names": ["法式"]})
    before = await _inspiration_tags(insp["id"])
    assert before.get("法式") == "manual"

    # AI 分析也产出「法式」：既有 manual 关联不应被覆盖成 ai_generated，
    # 且由于 clear_ai_tags 只删 AI 关联，手动关联保留
    async with async_session() as db:
        await analyze_image(db, insp["id"], insp["file_path"])
    after = await _inspiration_tags(insp["id"])
    assert after.get("法式") == "manual"  # 仍是手动，不被覆盖/删除


async def test_multiple_reanalyses_keep_only_latest(client, upload, fake_ollama):
    """多次重新分析：每次只保留最后一次的 AI 标签（幂等替换，不累积）。"""
    from app.services.ai_service.analyze import analyze_image

    insp = upload().json()
    outputs = [
        '{"style": ["法式"]}',
        '{"style": ["日系"]}',
        '{"style": ["街头"]}',
    ]
    for out in outputs:
        FakeOllamaClient.analysis_override = out
        async with async_session() as db:
            await analyze_image(db, insp["id"], insp["file_path"])

    after = await _inspiration_tags(insp["id"])
    assert after == {"街头": "ai_generated"}  # 只留最后一次，无累积


async def test_failed_analysis_keeps_existing_ai_tags(client, upload, fake_ollama):
    """分析失败（无法解析）时不清除既有 AI 标签，避免半更新/误删。"""
    from app.services.ai_service.analyze import analyze_image

    insp = upload().json()
    async with async_session() as db:
        await analyze_image(db, insp["id"], insp["file_path"])
    assert "法式" in await _inspiration_tags(insp["id"])

    # 返回无法解析为分析 JSON 的内容（保存路径不进入，旧标签保留）
    FakeOllamaClient.analysis_override = "抱歉，我无法分析这张图片。"
    async with async_session() as db:
        success = await analyze_image(db, insp["id"], insp["file_path"])

    assert success is False
    after = await _inspiration_tags(insp["id"])
    assert "法式" in after  # 既有 AI 标签未被清空


async def test_analyze_image_saves_tags(client, upload, fake_ollama):
    """完整分析：调用（模拟）视觉模型后保存标签并写分析日志。"""
    from app.services.ai_service.analyze import analyze_image

    insp = upload().json()
    async with async_session() as db:
        success = await analyze_image(db, insp["id"], insp["file_path"])

    assert success is True
    detail = client.get(f"/api/inspirations/{insp['id']}").json()
    names = {t["tag"]["name"] for t in detail["tags"]}
    assert "法式" in names
    assert detail["analysis_status"] == "done"


async def test_check_image_quality_approves(client, upload, fake_ollama):
    """质量审核：穿搭二分类通过 → approved，非 AI。"""
    from app.services.ai_service.quality import check_image_quality

    insp = upload().json()
    client.patch(f"/api/inspirations/{insp['id']}", json={"quality_status": "pending"})

    async with async_session() as db:
        status, _reason, ai = await check_image_quality(
            db, insp["id"], insp["file_path"]
        )

    assert status == "approved"
    assert ai is False
    async with async_session() as db:
        saved = await db.get(Inspiration, insp["id"])
        assert saved.quality_status == "approved"


async def test_check_image_quality_rejects(client, upload, fake_ollama):
    """质量审核：非穿搭内容 → rejected。"""
    from app.services.ai_service.quality import check_image_quality

    FakeOllamaClient.outfit_is_outfit = False
    insp = upload().json()
    client.patch(f"/api/inspirations/{insp['id']}", json={"quality_status": "pending"})

    async with async_session() as db:
        status, _reason, _ai = await check_image_quality(
            db, insp["id"], insp["file_path"]
        )

    assert status == "rejected"
    async with async_session() as db:
        saved = await db.get(Inspiration, insp["id"])
        assert saved.quality_status == "rejected"


def test_outfit_tags_suggest(client, upload, fake_ollama):
    """大标签建议：根据小标签调用（模拟）模型，返回建议（只建议不入库）。"""
    insp = upload().json()
    client.post(f"/api/inspirations/{insp['id']}/tags", json={"names": ["法式", "白色"]})

    r = client.post("/api/ai/outfit-tags/suggest", params={"inspiration_id": insp["id"]})
    assert r.status_code == 200
    data = r.json()
    assert "法式连衣裙穿搭" in data["suggestions"]
    assert set(data["small_tags"]) == {"法式", "白色"}


def test_outfit_tags_suggest_no_tags(client, upload, fake_ollama):
    """无小标签时直接返回空建议，不调用模型。"""
    insp = upload().json()
    r = client.post("/api/ai/outfit-tags/suggest", params={"inspiration_id": insp["id"]})
    assert r.status_code == 200
    assert r.json()["suggestions"] == []


def test_quality_stats(client, upload, monkeypatch):
    """质量审核统计口径：pending/approved/rejected 计数与通过率。"""
    # 依赖「手动上传默认免审核」这条默认行为：界面能改且会写进真实 .env，显式固定住
    monkeypatch.setattr(settings, "manual_upload_auto_approve", True)
    upload()  # manual_upload 默认 approved
    b = upload().json()["id"]
    c = upload().json()["id"]
    client.patch(f"/api/inspirations/{b}", json={"quality_status": "pending"})
    client.patch(f"/api/inspirations/{c}", json={"quality_status": "rejected"})

    data = client.get("/api/ai/quality-stats").json()
    assert data["approved"] == 1
    assert data["pending"] == 1
    assert data["rejected"] == 1
    assert data["total"] == 3
    assert data["pass_rate"] == 50.0


def test_quality_check_creates_task(client, upload):
    """批量审核：创建任务记录并返回 task_id（无 Ollama 依赖）。"""
    a = upload().json()["id"]
    client.patch(f"/api/inspirations/{a}", json={"quality_status": "pending"})

    r = client.post("/api/ai/quality-check", params={"limit": 50})
    assert r.status_code == 200
    data = r.json()
    assert data["count"] == 1
    assert data["task_id"] is not None


def test_quality_recheck_resets_approved(client, upload, monkeypatch):
    """重新审核：approved 重置为 pending 后提交任务。"""
    # 同上：本用例要的是「上传即 approved」这条默认行为，显式固定开关
    monkeypatch.setattr(settings, "manual_upload_auto_approve", True)
    upload()  # approved
    r = client.post("/api/ai/quality-recheck")
    assert r.status_code == 200
    data = r.json()
    assert data["count"] >= 1
    assert data["task_id"] is not None


def test_quality_rejected_to_trash(client, upload):
    """已拒绝素材批量移入垃圾桶（软删除）：列表移除、reason=质量差、可恢复。"""
    upload()  # 造一条不影响断言的素材（原先赋给未使用的变量，ruff 报未用变量）
    b = upload().json()["id"]
    client.patch(f"/api/inspirations/{b}", json={"quality_status": "rejected"})

    # 批量移入垃圾桶
    r = client.delete("/api/inspirations/quality-rejected")
    assert r.status_code == 200
    data = r.json()
    assert data["trashed"] == 1
    assert data["message"]

    # 已拒绝素材从正常列表消失，且出现在垃圾桶中（reason=质量差，供负样本学习）
    assert client.get("/api/inspirations", params={"quality_status": "rejected"}).json()["total"] == 0
    trash = client.get("/api/inspirations/trash").json()
    assert trash["total"] == 1
    item = trash["items"][0]
    assert item["id"] == b
    assert item["trash_reason"] == "质量差"

    # 再次调用：无已拒绝素材 → trashed=0（幂等）
    r2 = client.delete("/api/inspirations/quality-rejected")
    assert r2.status_code == 200
    assert r2.json()["trashed"] == 0

    # 素材仍可恢复（非物理删除）
    r3 = client.post(f"/api/inspirations/{b}/restore")
    assert r3.status_code == 200
    assert client.get(f"/api/inspirations/{b}").status_code == 200


async def test_analysis_history_excludes_trash_materials(client, upload, fake_ollama):
    """移入垃圾桶后历史不再显示该素材日志。"""
    from app.services.ai_service.analyze import analyze_image

    # 创建素材并执行分析
    insp = upload().json()
    async with async_session() as db:
        await analyze_image(db, insp["id"], insp["file_path"])

    # 验证历史中存在该素材的分析记录
    r = client.get("/api/ai/history", params={"inspiration_id": insp["id"]})
    assert r.status_code == 200
    data = r.json()
    assert data["total"] >= 1
    assert any(log["inspiration_id"] == insp["id"] for log in data["items"])

    # 将该素材移入垃圾桶
    client.post(f"/api/inspirations/{insp['id']}/trash", json={"reason": "不喜欢"})

    # 再次查询历史：不应再显示该素材的分析记录
    r2 = client.get("/api/ai/history", params={"inspiration_id": insp["id"]})
    assert r2.status_code == 200
    data2 = r2.json()
    assert not any(log["inspiration_id"] == insp["id"] for log in data2["items"])

    # 恢复后应重新出现在历史中
    client.post(f"/api/inspirations/{insp['id']}/restore")
    r3 = client.get("/api/ai/history", params={"inspiration_id": insp["id"]})
    assert r3.status_code == 200
    data3 = r3.json()
    assert any(log["inspiration_id"] == insp["id"] for log in data3["items"])


# ═══════════════════════════════════════════════════════════════
#  失败重试与 Ollama 未连接（可恢复错误，入队而非拒绝）
# ═══════════════════════════════════════════════════════════════


async def test_retry_all_failed_enqueues_even_when_ollama_down(client, upload, monkeypatch):
    """Ollama 未连接时「一键重试失败」仍创建队列任务入队（此前直接拒绝，重试形同虚设）。

    回归：此前 retry-all-failed 前置检查 Ollama，离线即返回「请稍后重试」且不入队，
    用户点「一键重试失败」永远无法重启失败分析。修复后任务入队（带 retry 标志），
    worker 执行时「无法连接 Ollama」按可恢复错误自动退避重试，Ollama 恢复后自愈。
    """
    import app.routers.ai_analysis as router_mod
    from app.models.inspiration import AIAnalysisLog
    from app.models.task import TaskQueue

    insp_id = upload().json()["id"]
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id=insp_id,
                model_name="qwen3-vl:8b-instruct",
                log_type="analysis",
                error="无法连接 Ollama 服务，请确认 Ollama 已启动",
            )
        )
        await db.commit()

    # 模拟 Ollama 离线且自动启动失败（is_ollama_running / start_ollama 均为 async）
    async def _ollama_down():
        return False

    async def _start_fail():
        return "无法启动 Ollama"

    monkeypatch.setattr(router_mod, "is_ollama_running", _ollama_down)
    monkeypatch.setattr(router_mod, "start_ollama", _start_fail)

    r = client.post("/api/ai/retry-all-failed")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 1  # 不再 count=0 拒绝
    assert data["task_id"]  # 任务已入队
    assert data["ollama_will_start"] is True  # 仅作提示，不阻断

    async with async_session() as db:
        task = await db.get(TaskQueue, data["task_id"])
        assert task is not None
        assert task.type == "batch_analyze"
        assert task.result["retry"] is True  # 强制重跑标志（不跳过已有成功日志）
        assert task.result["inspiration_ids"] == [insp_id]
        # P0：重试入口不得自动删图
        assert task.result["auto_delete_no_content"] is False


async def test_batch_retry_logs_enqueues_when_ollama_down(client, upload, monkeypatch):
    """批量重试勾选记录：Ollama 离线同样入队（不拒绝）。"""
    import app.routers.ai_analysis as router_mod
    from app.models.inspiration import AIAnalysisLog
    from app.models.task import TaskQueue

    insp_id = upload().json()["id"]
    async with async_session() as db:
        log = AIAnalysisLog(
            inspiration_id=insp_id,
            model_name="qwen3-vl:8b-instruct",
            log_type="analysis",
            error="无法连接 Ollama 服务",
        )
        db.add(log)
        await db.commit()
        await db.refresh(log)
        log_id = log.id

    async def _ollama_down():
        return False

    async def _start_fail():
        return "无法启动 Ollama"

    monkeypatch.setattr(router_mod, "is_ollama_running", _ollama_down)
    monkeypatch.setattr(router_mod, "start_ollama", _start_fail)

    r = client.post("/api/ai/history/batch-retry", json={"ids": [log_id]})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 1
    async with async_session() as db:
        task = await db.get(TaskQueue, data["task_id"])
        assert task.result["retry"] is True
        assert task.result["auto_delete_no_content"] is False


async def test_force_retry_task_reruns_already_successful(client, upload):
    """失败重试任务（skip_analyzed=False）不跳过已有成功日志素材；普通批量仍跳过。"""
    from app.models.inspiration import AIAnalysisLog
    from app.services.task_runners.batch_analyze import _load_pending_items

    insp_id = upload().json()["id"]
    async with async_session() as db:
        db.add(
            AIAnalysisLog(
                inspiration_id=insp_id, model_name="m", log_type="analysis"
            )  # error=None → 成功日志
        )
        await db.commit()

    # 普通批量（崩溃恢复幂等）：跳过已有成功日志
    async with async_session() as db:
        items, already, _unavailable = await _load_pending_items(db, [insp_id])
    assert already == 1
    assert items == []

    # 失败重试（用户显式重跑）：不跳过，即使历史上成功过
    async with async_session() as db:
        items2, already2, _unavailable2 = await _load_pending_items(
            db, [insp_id], skip_analyzed=False
        )
    assert already2 == 0
    assert len(items2) == 1
    assert items2[0][0] == insp_id


async def test_retag_analysis_by_tag_ai_source_only(client, upload, monkeypatch):
    """按标签重分析：仅对「该标签由 AI 打标」的素材建强制重跑任务（手动打标不纳入）。"""
    import app.routers.ai_analysis as router_mod
    from app.models.tag import InspirationTag, Tag
    from app.models.task import TaskQueue

    insp_ai = upload().json()["id"]
    insp_manual = upload().json()["id"]

    async with async_session() as db:
        tag = Tag(name="重分析测试标签", category="style")
        db.add(tag)
        await db.flush()
        db.add(InspirationTag(inspiration_id=insp_ai, tag_id=tag.id, source="ai_generated"))
        db.add(InspirationTag(inspiration_id=insp_manual, tag_id=tag.id, source="manual"))
        await db.commit()
        tag_id = tag.id

    async def _ollama_up():
        return True

    monkeypatch.setattr(router_mod, "is_ollama_running", _ollama_up)

    r = client.post(f"/api/ai/retag/{tag_id}")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 1  # 仅 AI 打标素材
    assert data["task_id"]

    async with async_session() as db:
        task = await db.get(TaskQueue, data["task_id"])
        assert task.type == "batch_analyze"
        assert task.result["retry"] is True  # 强制重跑（不跳过已有成功日志）
        assert task.result["auto_delete_no_content"] is False
        assert task.result["inspiration_ids"] == [insp_ai]
        assert insp_manual not in task.result["inspiration_ids"]


async def test_retag_analysis_by_tag_excludes_jk(client, upload, monkeypatch):
    """按标签重分析 + 排除标签：带「学院风」且同时带「JK制服」的素材被剔除。"""
    import app.routers.ai_analysis as router_mod
    from app.models.tag import InspirationTag, Tag
    from app.models.task import TaskQueue

    # 素材1：学院风 + JK制服（应排除）；素材2：仅学院风（应纳入）
    insp_jk = upload().json()["id"]
    insp_pure = upload().json()["id"]

    async with async_session() as db:
        academy = Tag(name="学院风", category="style")
        jk = Tag(name="JK制服", category="style")
        db.add_all([academy, jk])
        await db.flush()
        db.add(InspirationTag(inspiration_id=insp_jk, tag_id=academy.id, source="ai_generated"))
        db.add(InspirationTag(inspiration_id=insp_jk, tag_id=jk.id, source="ai_generated"))
        db.add(InspirationTag(inspiration_id=insp_pure, tag_id=academy.id, source="ai_generated"))
        await db.commit()
        academy_id = academy.id
        jk_id = jk.id

    async def _ollama_up():
        return True

    monkeypatch.setattr(router_mod, "is_ollama_running", _ollama_up)

    r = client.post(f"/api/ai/retag/{academy_id}?exclude_tag_id={jk_id}")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 1  # 仅纯学院风素材
    assert data["task_id"]

    async with async_session() as db:
        task = await db.get(TaskQueue, data["task_id"])
        assert task.result["inspiration_ids"] == [insp_pure]
        assert insp_jk not in task.result["inspiration_ids"]


async def test_retag_analysis_by_tag_all_excluded(client, upload, monkeypatch):
    """排除后无素材：返回空态（不建任务）。"""
    import app.routers.ai_analysis as router_mod
    from app.models.tag import InspirationTag, Tag

    insp = upload().json()["id"]
    async with async_session() as db:
        academy = Tag(name="学院风", category="style")
        jk = Tag(name="JK制服", category="style")
        db.add_all([academy, jk])
        await db.flush()
        db.add(InspirationTag(inspiration_id=insp, tag_id=academy.id, source="ai_generated"))
        db.add(InspirationTag(inspiration_id=insp, tag_id=jk.id, source="ai_generated"))
        await db.commit()
        academy_id = academy.id
        jk_id = jk.id

    async def _ollama_up():
        return True

    monkeypatch.setattr(router_mod, "is_ollama_running", _ollama_up)
    r = client.post(f"/api/ai/retag/{academy_id}?exclude_tag_id={jk_id}")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 0
    assert data["task_id"] is None
    assert "没有满足条件" in data["message"]


async def test_retag_analysis_no_ai_material(client, upload, monkeypatch):
    """该标签下没有 AI 打标素材：返回空态（不建任务）。"""
    import app.routers.ai_analysis as router_mod
    from app.models.tag import InspirationTag, Tag

    insp_manual = upload().json()["id"]
    async with async_session() as db:
        tag = Tag(name="纯手动标签", category="style")
        db.add(tag)
        await db.flush()
        db.add(InspirationTag(inspiration_id=insp_manual, tag_id=tag.id, source="manual"))
        await db.commit()
        tag_id = tag.id

    async def _ollama_up():
        return True

    monkeypatch.setattr(router_mod, "is_ollama_running", _ollama_up)
    r = client.post(f"/api/ai/retag/{tag_id}")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 0
    assert data["task_id"] is None
    assert "没有由 AI 打标" in data["message"]


async def test_sock_verification_downgrades_overknee_to_pantyhose(
    client, upload, fake_ollama
):
    """袜类二次验证集成：整图判「黑色过膝袜」、腿部定向验证判「连裤袜」→
    落库为「黑色连裤袜」（不再污染「黑色过膝袜」标签）。"""
    from app.services.ai_service.analyze import analyze_image

    FakeOllamaClient.analysis_override = (
        '{"style": ["学院风"], "items": ['
        '{"type": "黑色过膝袜", "color": "黑色", "features": []}, '
        '{"type": "黑色百褶短裙", "color": "黑色", "features": []}]}'
    )
    FakeOllamaClient.sock_verdict = "连裤袜"

    insp = upload().json()
    async with async_session() as db:
        assert await analyze_image(db, insp["id"], insp["file_path"]) is True

    tags = await _inspiration_tags(insp["id"])
    # 所有品类最终 item_type 保留颜色完整名（袜类二次验证改写后仍带颜色）；
    # 独立 color 关联照常产出，不再出现剥离颜色后的基础名
    assert "黑色连裤袜" in tags
    assert "黑色" in tags
    assert "连裤袜" not in tags
    assert "黑色过膝袜" not in tags
    assert "黑色百褶短裙" in tags
    assert "百褶短裙" not in tags

    # 日志保留模型原始输出（可追溯「整图判了过膝袜、验证纠正为连裤袜」）
    async with async_session() as db:
        from sqlalchemy import select

        from app.models.inspiration import AIAnalysisLog

        log = (
            await db.execute(
                select(AIAnalysisLog.raw_response)
                .where(AIAnalysisLog.inspiration_id == insp["id"])
                .order_by(AIAnalysisLog.id.desc())
                .limit(1)
            )
        ).scalar_one()
        assert "黑色过膝袜" in log


async def test_sock_verification_keep_when_verdict_knee(
    client, upload, fake_ollama
):
    """二次验证确认过膝袜（膝上袜口可见）：保持「黑色过膝袜」标签。"""
    from app.services.ai_service.analyze import analyze_image

    FakeOllamaClient.analysis_override = (
        '{"items": [{"type": "黑色过膝袜", "color": "黑色", "features": []}]}'
    )
    FakeOllamaClient.sock_verdict = "过膝袜"

    insp = upload().json()
    async with async_session() as db:
        assert await analyze_image(db, insp["id"], insp["file_path"]) is True

    tags = await _inspiration_tags(insp["id"])
    assert "黑色过膝袜" in tags
    assert "黑色" in tags
    assert "过膝袜" not in tags
    assert "黑色连裤袜" not in tags

async def test_quality_prefilter_reports_skipped_without_vector(client, upload, fake_ollama):
    """初筛器效果回报（#10）：测试环境无图像向量 → 初筛器跳过，需如实回报 skipped。"""
    from app.services.ai_service.quality import check_image_quality

    FakeOllamaClient.outfit_is_outfit = True  # 防被前面的 rejected 用例污染全局状态
    insp = upload().json()
    client.patch(f"/api/inspirations/{insp['id']}", json={"quality_status": "pending"})

    stats: dict = {}
    async with async_session() as db:
        status, _reason, _ai = await check_image_quality(
            db, insp["id"], insp["file_path"], stats=stats
        )

    assert status == "approved"
    assert stats["prefilter"] == "skipped"


async def test_quality_prefilter_reports_disabled_on_force(client, upload, fake_ollama):
    """随机复审（force=True）刻意不走初筛器 → 回报 disabled，而不是伪装成 skipped。"""
    from app.services.ai_service.quality import check_image_quality

    FakeOllamaClient.outfit_is_outfit = True
    insp = upload().json()
    client.patch(f"/api/inspirations/{insp['id']}", json={"quality_status": "pending"})

    stats: dict = {}
    async with async_session() as db:
        status, _reason, _ai = await check_image_quality(
            db, insp["id"], insp["file_path"], force=True, stats=stats
        )

    assert status == "approved"
    assert stats["prefilter"] == "disabled"


async def test_quality_stats_argument_is_optional(client, upload, fake_ollama):
    """不传 stats 时行为不变（向后兼容：其它调用方与测试无需改动）。"""
    from app.services.ai_service.quality import check_image_quality

    FakeOllamaClient.outfit_is_outfit = True
    insp = upload().json()
    client.patch(f"/api/inspirations/{insp['id']}", json={"quality_status": "pending"})

    async with async_session() as db:
        status, _reason, _ai = await check_image_quality(db, insp["id"], insp["file_path"])

    assert status == "approved"

async def test_quality_ai_review_marks_source(client, upload, fake_ollama):
    """模型判定成功时，quality_reviewed_by 记为 ai（供随机复审判断是否可覆盖）。"""
    from app.services.ai_service.quality import check_image_quality

    FakeOllamaClient.outfit_is_outfit = True
    insp = upload().json()
    client.patch(f"/api/inspirations/{insp['id']}", json={"quality_status": "pending"})

    async with async_session() as db:
        status, _reason, _ai = await check_image_quality(db, insp["id"], insp["file_path"])
    assert status == "approved"

    async with async_session() as db:
        saved = await db.get(Inspiration, insp["id"])
        assert saved.quality_reviewed_by == "ai"


async def test_quality_force_review_does_not_override_human(client, upload, fake_ollama):
    """人工翻案后，随机复审（force=True）不得覆盖人工判定（老 #2）。

    复审的意义是「抽查模型判得准不准」，不是推翻人工结论；此前的 force=True 会无条件
    UPDATE，导致人工通过的素材被下一次复审改回 rejected。
    """
    from app.services.ai_service.quality import check_image_quality

    FakeOllamaClient.outfit_is_outfit = False  # 模型这次会判 rejected
    insp = upload().json()
    # 人工翻案为 approved（走 PATCH → 记 human）
    r = client.patch(f"/api/inspirations/{insp['id']}", json={"quality_status": "approved"})
    assert r.status_code == 200, r.text

    async with async_session() as db:
        status, reason, _ai = await check_image_quality(
            db, insp["id"], insp["file_path"], force=True
        )

    assert status == "pending", "人工判定未被覆盖时应回报 pending"
    assert "人工" in reason
    async with async_session() as db:
        saved = await db.get(Inspiration, insp["id"])
        assert saved.quality_status == "approved", "人工判定必须保留"
        assert saved.quality_reviewed_by == "human"

async def test_quality_review_records_prompt_hash(client, upload, fake_ollama):
    """审核日志的复盘三件套（老 #4/#5）：prompt 指纹、模型名、模型原始输出。"""
    import re

    from app.config import settings
    from app.services.ai_service.quality import check_image_quality

    FakeOllamaClient.outfit_is_outfit = True
    insp = upload().json()
    client.patch(f"/api/inspirations/{insp['id']}", json={"quality_status": "pending"})

    stats: dict = {}
    async with async_session() as db:
        await check_image_quality(db, insp["id"], insp["file_path"], stats=stats)

    assert re.fullmatch(r"[0-9a-f]{64}", stats["prompt_hash"] or ""), stats["prompt_hash"]
    assert stats["model_name"] == settings.ollama_vision_model
    assert stats["raw_output"], "应保留模型原始输出，供复盘与 prompt 调优"

async def test_quality_reason_code_set_on_reject(client, upload, fake_ollama):
    """被拒素材写入结构化原因码（P0）：模型未给合法 code 时兜底 not_outfit。"""
    from app.services.ai_service.quality import check_image_quality

    FakeOllamaClient.outfit_is_outfit = False
    insp = upload().json()
    client.patch(f"/api/inspirations/{insp['id']}", json={"quality_status": "pending"})

    async with async_session() as db:
        status, _reason, _ai = await check_image_quality(db, insp["id"], insp["file_path"])
    assert status == "rejected"

    async with async_session() as db:
        saved = await db.get(Inspiration, insp["id"])
        assert saved.quality_reason_code in {
            "not_outfit", "single_item", "partial", "low_quality", "ad", "other"
        }, saved.quality_reason_code


async def test_quality_reason_code_cleared_on_approve(client, upload, fake_ollama):
    """通过时原因码为 NULL（同时清掉上一次的结构化原因）。"""
    from app.services.ai_service.quality import check_image_quality

    FakeOllamaClient.outfit_is_outfit = True
    insp = upload().json()
    client.patch(f"/api/inspirations/{insp['id']}", json={"quality_status": "pending"})

    async with async_session() as db:
        await check_image_quality(db, insp["id"], insp["file_path"])
    async with async_session() as db:
        saved = await db.get(Inspiration, insp["id"])
        assert saved.quality_reason_code is None


def test_quality_stats_has_reason_counts(client):
    """统计接口返回按原因码分组的分布（驱动前端按原因筛选）。"""
    body = client.get("/api/ai/quality-stats").json()
    assert "reason_counts" in body
    assert isinstance(body["reason_counts"], dict)
