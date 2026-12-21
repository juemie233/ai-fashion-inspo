"""pytest 全局配置：临时数据库/存储 + TestClient fixture。

关键点：settings 是模块级单例（import app.config 时从环境变量/.env 加载），
因此必须在导入任何 app.* 模块之前设置测试环境变量（临时库 + 关闭 API Key）。
"""

import asyncio
import atexit
import os
import shutil
import tempfile

# ── 测试环境变量（必须在 import app.* 之前设置）──
_TMP = tempfile.mkdtemp(prefix="pytest_fashion_")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP}/fashion_inspo.db"
os.environ["STORAGE_ROOT"] = f"{_TMP}/storage"
# 注意：images_dir 等派生字段是 Settings 类的默认值（类定义时用默认 storage_root 计算），
# 仅覆盖 STORAGE_ROOT 不会让它们跟着变，必须逐项覆盖，否则测试文件会写入真实 backend/storage/！
for _sub in (
    "images",
    "thumbnails",
    "videos",
    "trash",
    "person_photos",
    "person_thumbnails",
):
    os.environ[f"{_sub.upper()}_DIR"] = f"{_TMP}/storage/{_sub}"
# lancedb_dir 同为类字段默认值（storage_root/"lancedb"），必须显式覆盖，
# 否则测试会读写/清空真实 backend/storage/lancedb（历史事故：向量「几乎全部缺失」）
os.environ["LANCEDB_DIR"] = f"{_TMP}/storage/lancedb"
os.environ["API_KEY"] = ""  # 显式空值覆盖本机 backend/.env 的真实密钥；认证测试自行设置
# 本机调高文本嵌入并发不能污染测试默认值（测试固定断言默认顺序执行）
os.environ["VECTOR_EMBED_CONCURRENCY"] = "1"
# 外部若设置了 ALEMBIC_DB_URL（如本地排查/临时库验证），alembic 会优先用它而不是
# 测试临时库，导致测试库走 create_all、缺迁移里的 server_default 并污染真实排查库；
# 测试一律以 DATABASE_URL 指向的临时库为准。
os.environ.pop("ALEMBIC_DB_URL", None)

atexit.register(lambda: shutil.rmtree(_TMP, ignore_errors=True))

import pytest  # noqa: E402
from hypothesis import HealthCheck, settings as hypothesis_settings  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

# ── 属性测试（Hypothesis）全局配置 ──
# 纯函数属性测试在 Windows/CI 慢机器上偶有秒级抖动，不按墙钟 deadline 判失败；
# 本地默认 project=100 例，HYPOTHESIS_PROFILE=fast 降到 25 例快速反馈；
# CI 使用 --hypothesis-profile=ci（50 例；固定 @example 回归种子仍每次先回放）；
# 失败复现：pytest --hypothesis-seed=<seed>；失败样例库落在 .hypothesis/（gitignore）。
hypothesis_settings.register_profile(
    "project",
    deadline=None,
    max_examples=100,
    print_blob=True,
    suppress_health_check=[HealthCheck.too_slow],
)
hypothesis_settings.register_profile("fast", deadline=None, max_examples=25)
hypothesis_settings.register_profile(
    "ci",
    deadline=None,
    max_examples=50,
    print_blob=True,
    suppress_health_check=[HealthCheck.too_slow],
)
_hypothesis_profile = os.environ.get("HYPOTHESIS_PROFILE", "project").strip() or "project"
if _hypothesis_profile not in ("project", "fast", "ci"):
    _hypothesis_profile = "project"
hypothesis_settings.load_profile(_hypothesis_profile)

# 数据库表清空顺序（按外键依赖：先子表后主表）
# 注意：ai_extracted_tags / ai_quality_review 是 ai_analysis_log 的结构化快照子表，
# 缺失会导致 AI 分析用例写入的快照跨用例残留，污染 model-stats 等聚合口径
_ALL_TABLES = [
    "collection_items",
    "collections",
    "ai_extracted_tags",
    "ai_quality_review",
    "quality_corrections",  # 质量审核误判反馈：引用 ai_analysis_log/inspirations，须先于二者删除
    "tag_corrections",  # 引用 inspirations/tags/ai_analysis_log，须先于三者删除
    "inspiration_bloggers",
    "inspiration_models",
    "inspiration_tags",
    "inspiration_face_detections",
    "ai_analysis_log",
    "tag_aliases",
    "scraper_seen_urls",
    "scraper_schedules",
    "f2_author_schedules",
    "xhs_author_schedules",
    "scraper_tasks",
    "scraper_hashtags",
    "f2_hashtag_works",
    # 出图批次：清表隔离「姿势使用次数」等聚合口径（generation_runs 只记历史，
    # 不参与其它用例的前置依赖；候选图目录由下面 storage 清理负责）
    "generation_runs",
    # 服饰单品提取：garment_items 引用 garment_extraction_jobs / inspirations / bloggers，
    # 须先于它们清空（2026-12-18）
    "garment_items",
    "garment_extraction_jobs",
    "analysis_apply_batches",  # 组合分析批量应用批次：清表隔离快照/计数
    "task_queue",
    "pending_vector_backfills",
    # 任务运行台账：task_queue 的 id 在清表后会被 SQLite 复用，不一起清会让
    # 上一用例的台账行挂到下一用例同 id 的任务上（test_task_runs_api 踩到过）
    "task_run_logs",
    "service_heartbeats",
    "audit_logs",
    "model_photos",
    "model_photo_sets",
    "model_face_embeddings",
    "blogger_face_embeddings",  # 博主人脸特征（与 model_face_embeddings 对称，清表防跨用例 face_registered 串扰）
    "blogger_enrichment_skips",
    "person_groups",
    # 收藏事件流水（2026-11-19 收藏增强）：引用 inspirations，须先于它清空
    "favorite_events",
    "inspirations",
    "bloggers",
    "models",
    "tag_history",
    # 抖音收藏夹 → 大标签映射（2026-11-24）：引用 tags，须先于 tags 清空；
    # 不清理会让映射类用例跨用例残留（此前仅靠唯一夹名规避，新增用例容易串扰）
    "douyin_folder_tag_map",
    "tags",
]


@pytest.fixture(scope="session")
def client():
    """会话级 TestClient：以 context manager 触发 lifespan（建表 + 预设标签导入）。"""
    import app.main as main_module

    # 测试环境禁用后台「定时采集调度循环」：该循环每 30s 触发一次
    # run_due_schedules，会在用例的 await 窗口内并发抢跑（例如「立即执行」
    # 推进 next_run_at 的用例，可能被调度循环抢先多创建一个采集任务），
    # 造成平台相关的偶发失败。测试需要调度行为时显式调用对应函数即可。
    async def _noop_schedule_loop() -> None:
        while True:
            await asyncio.sleep(3600)

    main_module._scraper_schedule_loop = _noop_schedule_loop

    from app.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def _isolate_prompt_library(tmp_path, monkeypatch):
    """每个用例隔离提示词库/旧版 Prompt 文件，避免读写本机真实运行时数据。"""
    from app.services import model_prompt as mp

    monkeypatch.setattr(mp, "_LIBRARY_FILE", tmp_path / "prompt_library.json")
    monkeypatch.setattr(mp, "_PROMPT_FILE", tmp_path / "prompt_configs.json")
    monkeypatch.setattr(mp, "_VERSIONS_FILE", tmp_path / "prompt_versions.json")
    monkeypatch.setattr(mp, "_cache", {"mtime": None, "data": None})


@pytest.fixture(scope="session", autouse=True)
def _mock_clip_image_encoding():
    """全局 mock CLIP 图像向量编码，避免测试真实加载 600MB 模型（约 8s/会话）。

    背景：测试环境装有 sentence-transformers/torch 且 clip-ViT-B-32 权重已
    下载，首个触发图像向量的用例会真实加载模型（import torch + 读权重 +
    CUDA 初始化约 6~8 秒），进程内只加载一次但全部计入该用例。测试关注的是
    向量链路（登记/落库/回填/搜索）而非 CLIP 编码本身，故 patch
    ``embedding._encode_image_sync``——它是所有图像向量路径（单条重建、
    回填、以图搜图）经 ``asyncio.to_thread`` 调用的唯一同步入口，patch 后
    返回正确维度（lancedb_image_dim）的确定性假向量，跳过模型加载。

    需要真实 CLIP 的用例（如 test_clip_load_retries 直接测 _load_clip_model，
    不经过本函数）不受影响；确需真实编码的用例可在自身 monkeypatch 中还原。
    """
    from app.config import settings
    from app.services.vector import embedding as emb_module

    original = emb_module._encode_image_sync

    def _fake_encode(file_path=None, image_bytes=None):  # noqa: ANN001
        # 与 LanceDB 图像表 schema 同维度，batch/upsert 维度校验通过
        return [0.2] * settings.lancedb_image_dim

    emb_module._encode_image_sync = _fake_encode
    yield
    emb_module._encode_image_sync = original


@pytest.fixture(autouse=True)
def clean_state(client):
    """每个测试前清空数据库表与存储目录，保证用例相互隔离。

    同步 sqlite3 连接访问同一数据库文件（TestClient 请求结束后无持锁连接）。
    """
    from app.config import settings

    # 主色调统计缓存是模块级全局，跨用例清理数据后必须失效，
    # 否则「空库」用例可能读到上一个用例的结果。
    from app.services.inspiration_query import invalidate_dominant_color_cache

    invalidate_dominant_color_cache()

    db_path = settings.storage_root.parent / "fashion_inspo.db"
    conn = sqlite3_connect(str(db_path))
    try:
        for table in _ALL_TABLES:
            conn.execute(f"DELETE FROM {table}")
        conn.commit()
    finally:
        conn.close()

    for dir_path in [
        settings.images_dir,
        settings.thumbnails_dir,
        settings.videos_dir,
        settings.person_photos_dir,
        settings.person_thumbnails_dir,
        settings.storage_root / "avatars",  # 人物头像（手动设置）
        settings.storage_root / "quality_classifier",  # 负样本初筛器训练产物
        settings.storage_root / "_crop_backup",  # 裁剪原图备份（按时间戳分目录）
        settings.storage_root / "_crop_dups",  # 裁剪重复对比预览（按批次分目录）
        settings.storage_root / "cookies",  # 平台 Cookie 文件（防跨用例污染，见下）
        # 出图候选目录 generated/<run_id>/：generation_runs 清表后 run id 会从头复用，
        # 不一起清会让上一用例的候选图出现在新用例同 id 的批次里（seed 断言串味）
        settings.storage_root / "generated",
        # 服饰单品提取候选与正式单品图目录（2026-12-18）
        settings.storage_root / "garment_jobs",
        settings.storage_root / "garments",
        # 合集导出产物（2026-11-20 P2）：token 目录按用例隔离，避免跨用例残留
        settings.storage_root / "exports",
        # 采集批次清单（f2 / Spider_XHS 历史结果）：临时库清表后 id 会复用，
        # 不清理会让上一个用例的批次文件挂到下一个用例同 id 的任务上
        settings.storage_root / "import_batches",
        settings.lancedb_dir,  # 向量库（LanceDB 落盘目录，含 .text-formula-version 标记）
    ]:
        if dir_path.exists():
            # 递归清理子目录文件：素材按「年月」子目录落盘（images/2026-08/xxx.jpg），
            # 仅清空顶层 iterdir() 会残留子目录文件，导致跨用例状态污染
            for f in dir_path.rglob("*"):
                if f.is_file():
                    f.unlink()

    # Cookie 校验缓存为进程内 dict（cookie_verify._verify_cache）：多个用例共享，
    # `test_blogger_enrichment` / `test_cookie_verify` 等写入/残留的 Cookie 文件与
    # 校验结果若不清空，会让 test_scraper 的建任务前置校验命中 invalid 或让
    # `cookie-status` 读到残留 exists=True（此前靠各模块自清，遗留顺序污染）。
    # 在全局 clean_state 收敛，_verify_cache 无文件 mtime 依赖时也一并清空。
    clear_cookie_verify_cache()

    # 向量库连接缓存重置：LanceDB 连接/表对象持有目录与版本基线，目录被清空后
    # 旧连接指向已删除的数据，必须丢弃缓存让下一次操作懒加载重新连接建空表，
    # 否则本用例与后续用例共享同一连接的陈旧视图（向量写入/读取相互污染）
    from app.services.vector import store as vector_store

    vector_store.reset_connection()

    # Ollama 熔断状态是模块级全局：上一个用例模拟「连接不可达」后，若不重置会让
    # 后续用例的文本嵌入直接走冷却快速失败（测试之间相互污染）
    from app.services.vector import embedding as embedding_module

    embedding_module.reset_ollama_cooldown()

    # worker 的看门狗标记/台账缓存也是模块级全局（2026-11-03 评审 P2-12）：
    # 上一个用例留下的 id 会让下一个用例的收尾逻辑误处理别人的任务。
    from app import worker as worker_module

    worker_module._WATCHDOG_CANCELLED.clear()
    worker_module._RUN_LOG_IDS.clear()
    yield


@pytest.fixture(autouse=True)
def guard_f2_merge_off_real_roots(tmp_path, monkeypatch):
    """禁止测试让「跨模式重复合并」碰到真实下载目录（越界即失败）。

    为什么需要（实测踩坑）：个人列表模式（like / collection）下载结束后会自动跑一次
    跨模式重复合并（``app.services.f2.common.merge_personal_duplicates``），它按**默认值**
    读 ``DEFAULT_F2_LIKE_ROOT`` / ``DEFAULT_F2_COLLECT_ROOT``。用例只 patch 一侧
    （「我的喜欢」的用例都只 patch like 根）时，另一侧就指向用户**真实的**
    ``Download/douyin`` —— 测试会去扫真实目录（慢），并在名字、大小、内容恰好相同时
    **改动真实文件**（硬链接替换）。这里给合并函数套一层断言：任何越出 ``tmp_path``
    的根目录立刻让用例失败；根目录本身由各测试模块自己 patch 到临时目录。
    """
    from app.services.f2 import common as f2_common
    from scripts import import_f2_downloads as f2_shell

    real_merge = f2_common.merge_personal_duplicates
    allowed = str(tmp_path)

    def guarded(roots=None):
        requested = (
            list(roots)
            if roots is not None
            else [f2_common.DEFAULT_F2_LIKE_ROOT, f2_common.DEFAULT_F2_COLLECT_ROOT]
        )
        for root in requested:
            if not str(root).startswith(allowed):
                raise AssertionError(
                    f"跨模式重复合并越界到真实目录：{root}。"
                    "请把「我的列表」两个根目录都 patch 到 tmp_path（见本 fixture 注释）"
                )
        return real_merge(requested)

    monkeypatch.setattr(f2_common, "merge_personal_duplicates", guarded)
    monkeypatch.setattr(f2_shell, "merge_personal_duplicates", guarded)


def clear_cookie_verify_cache() -> None:
    """清空 Cookie 校验进程内缓存（供 clean_state 与测试自助调用）。"""
    try:
        from app.services.scraper import cookie_verify as _cv

        _cv._verify_cache.clear()
    except Exception:
        # 依赖可导入时清理；导入失败（如未装 scrapers 依赖）则忽略
        pass


def sqlite3_connect(path: str):
    """延迟导入 sqlite3，避免在环境变量设置前引入其他依赖。"""
    import sqlite3

    return sqlite3.connect(path)


# 生成图片的序列号：默认每次生成不同颜色，避免同一测试内多次上传内容相同被内容去重拦截
_image_seq = [0]


@pytest.fixture
def make_image():
    """生成一张测试图片的 (bytes, content_type)。

    color 显式传入时内容确定（用于内容去重测试）；不传时每次生成不同颜色，
    保证同一测试内多次上传互不重复。
    """

    def _make(color: tuple[int, int, int] | None = None, size=(64, 64), fmt: str = "JPEG"):
        from io import BytesIO

        from PIL import Image

        if color is None:
            _image_seq[0] += 1
            color = (
                (_image_seq[0] * 50) % 256,
                (_image_seq[0] * 80) % 256,
                (_image_seq[0] * 30) % 256,
            )
        buf = BytesIO()
        Image.new("RGB", size, color).save(buf, format=fmt)
        buf.seek(0)
        ctype = "image/png" if fmt == "PNG" else "image/jpeg"
        return buf.getvalue(), ctype

    return _make


@pytest.fixture
def upload(client, make_image):
    """上传一张素材，返回响应对象。overrides 可传 source_type/source_author 等表单字段。"""

    def _upload(color: tuple[int, int, int] | None = None, **overrides):
        data, ctype = make_image(color=color)
        files = {"file": ("test.jpg", data, ctype)}
        return client.post("/api/inspirations", files=files, data=overrides)

    return _upload


@pytest.fixture
def create_blogger(client):
    """创建一位穿搭博主，返回响应 JSON。"""

    def _create(name: str = "测试博主", **overrides):
        body = {"name": name, "platform": "xiaohongshu"}
        body.update(overrides)
        r = client.post("/api/bloggers", json=body)
        assert r.status_code == 201, r.text
        return r.json()

    return _create


@pytest.fixture
def create_model(client):
    """创建一位职业模特，返回响应 JSON。"""

    def _create(name: str = "测试模特", **overrides):
        body = {"name": name}
        body.update(overrides)
        r = client.post("/api/models", json=body)
        assert r.status_code == 201, r.text
        return r.json()

    return _create


@pytest.fixture
def rich_inspiration(client, upload, create_blogger, create_model):
    """上传一张**关系填满**的素材：标签 + 博主 + 模特。

    为什么需要它（2026-09-27 的教训）：默认的 `upload` 造出的素材没有任何人物关联，
    而 `inspiration_to_out` 会读关联的**内层实体**（`t.tag` / `t.blogger` / `t.model`）。
    漏了链式预加载时，只有「真的带关联」的数据才会在序列化时触发异步懒加载报错
    （MissingGreenlet → 接口 500）——于是所有用 `upload` 的端到端用例都在空关系上跑，
    结构性漏测（「素材 4ee7f266 没有相似推荐」就是这么漏掉的）。
    凡是要验证「读素材 → 序列化」的端点，都该用这个夹具，**并让它充当候选**。

    返回 dict：{"id", "blogger_id", "model_id", "blogger_name", "model_name", "tag"}
    """

    def _create(
        color: tuple[int, int, int] | None = None,
        tag: str = "白色",
        tag_category: str = "color",
        **overrides,
    ) -> dict:
        r = upload(color=color, **overrides)
        assert r.status_code == 201, r.text
        insp_id = r.json()["id"]

        r = client.post(
            f"/api/inspirations/{insp_id}/tags",
            json={"names": [tag], "category": tag_category},
        )
        assert r.status_code == 200, r.text

        # 人物名带 ID 前缀：多个 rich 素材共存时便于断言「是哪一个」
        blogger_name = f"关联博主{insp_id[:6]}"
        blogger = create_blogger(name=blogger_name)
        r = client.post(
            f"/api/inspirations/{insp_id}/bloggers",
            json={"person_ids": [blogger["id"]]},
        )
        assert r.status_code == 200, r.text

        model_name = f"关联模特{insp_id[:6]}"
        model = create_model(name=model_name)
        r = client.post(
            f"/api/inspirations/{insp_id}/models",
            json={"person_ids": [model["id"]]},
        )
        assert r.status_code == 200, r.text

        return {
            "id": insp_id,
            "blogger_id": blogger["id"],
            "model_id": model["id"],
            "blogger_name": blogger_name,
            "model_name": model_name,
            "tag": tag,
        }

    return _create
