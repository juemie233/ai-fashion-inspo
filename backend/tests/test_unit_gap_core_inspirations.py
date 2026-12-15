"""素材路由（`routers/inspirations.py`）与素材写入/更新服务的未覆盖分支补测。

`test_inspirations.py` 主要走 HTTP 端到端；本项目的 TestClient 跑在 anyio portal
线程里，pytest-cov 追踪不到路由函数体——所以这里**直接 await handler**，把路由
里那些只在异常/边界才走的行覆盖掉：

- 查重（存在/不存在）、人脸检测列表/手动指派/删除、上传、URL 导入（非法 source_type、
  参数透传）；
- 列表/垃圾桶/收藏历史（不存在、已进垃圾桶、有事件流水）、详情（标签+博主+模特+
  分析日志聚合与状态推断）、更新、批量收藏；
- 人物关联：博主/模特的关联 404 与成功、解除关联 404 与成功；
- 服务层：`inspiration_create` 的路径越界、标签冲突、向量回填降级、URL 下载
  `aclose`/重定向上限/别名归一化去重；`inspiration_update` 的色情标记、垃圾桶禁止
  收藏、批量收藏/批量编辑空列表与幂等；`audit_service` 的查询与写失败降级。

所有用例不触真实网络；上传/URL 导入用真实 JPEG 字节，重定向/下载用假 httpx。
"""

import io
import json
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException, UploadFile
from PIL import Image
from sqlalchemy import select

from app.config import settings
from app.database import async_session
from app.exceptions import ValidationException
from app.models.audit import AuditLog
from app.models.face import InspirationFaceDetection
from app.models.inspiration import (
    AIAnalysisLog,
    FavoriteEvent,
    Inspiration,
)
from app.models.person import (
    Blogger,
    InspirationBlogger,
    InspirationModel,
    Model,
)
from app.models.tag import InspirationTag, Tag
from app.routers import inspirations as rt
from app.schemas.inspiration import (
    BatchAddTagsRequest,
    BatchFavoriteRequest,
    BatchTrashRequest,
    BatchUpdateRequest,
    CropRequest,
    InspirationUpdate,
    MoveToTrashRequest,
    TagCorrectionRequest,
)
from app.schemas.person import BatchPersonLinkRequest, PersonLinkRequest
from app.services import (
    audit_service,
    inspiration_create,
    inspiration_service,
    inspiration_update,
)


# ═══════════════════════════════════════════════════════════════
#  造数辅助
# ═══════════════════════════════════════════════════════════════


def _jpeg_bytes(color: tuple[int, int, int] = (20, 40, 60), size: int = 32) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (size, size), color).save(buf, format="JPEG")
    return buf.getvalue()


def _upload_file(color=(10, 20, 30)) -> UploadFile:
    return UploadFile(
        file=io.BytesIO(_jpeg_bytes(color)),
        filename="gap.jpg",
        headers={"content-type": "image/jpeg"},  # type: ignore[arg-type]
    )


async def _insp(
    insp_id: str,
    *,
    source_platform_id: str | None = None,
    deleted: bool = False,
    is_ai_generated: bool = False,
    source_type: str = "douyin",
) -> str:
    async with async_session() as db:
        db.add(
            Inspiration(
                id=insp_id,
                source_type=source_type,
                file_path=f"images/gap/{insp_id}.jpg",
                media_type="image",
                source_platform_id=source_platform_id,
                is_ai_generated=is_ai_generated,
                deleted_at=datetime(2026, 12, 1) if deleted else None,
                trash_reason="质量差" if deleted else None,
                trash_source="manual" if deleted else None,
            )
        )
        await db.commit()
    return insp_id


async def _blogger(name: str = "关联博主") -> int:
    async with async_session() as db:
        row = Blogger(name=name, platform="douyin", source="manual")
        db.add(row)
        await db.commit()
        return row.id


async def _model(name: str = "关联模特") -> int:
    async with async_session() as db:
        row = Model(name=name, platform="other", source="manual")
        db.add(row)
        await db.commit()
        return row.id


async def _list_inspirations(db, **kwargs) -> dict:
    """直接调用 handler 时 Query 默认值不会被注入，这里补齐。"""
    params = dict(
        page=1,
        size=50,
        source_type=None,
        is_favorite=None,
        media_type=None,
        analysis_status=None,
        tag_status=None,
        quality_status=None,
        quality_reason_code=None,
        is_ai_generated=None,
        ai_suspected=None,
        include_tags=None,
        dominant_color=None,
        date_from=None,
        date_to=None,
        ids=None,
        generation_run_id=None,
        rating_min=None,
        unrated=False,
        sort="newest",
    )
    params.update(kwargs)
    return await rt.list_inspirations(**params, db=db)


# ═══════════════════════════════════════════════════════════════
#  routers/inspirations.py
# ═══════════════════════════════════════════════════════════════


async def test_check_platform_id_reports_exists_and_missing():
    """平台 ID 查重：命中未删除素材返回 id；不存在/已进垃圾桶视为不存在。"""
    await _insp("pid-hit", source_platform_id="xhs:abc#image_1")
    await _insp("pid-trash", source_platform_id="xhs:gone#image_1", deleted=True)

    async with async_session() as db:
        hit = await rt.check_platform_id(platform_id="xhs:abc#image_1", platform=None, db=db)
        trash = await rt.check_platform_id(platform_id="xhs:gone#image_1", platform=None, db=db)
        miss = await rt.check_platform_id(platform_id="xhs:none#image_1", platform=None, db=db)

    assert hit == {"exists": True, "inspiration_id": "pid-hit"}
    assert trash == {"exists": False, "inspiration_id": None}
    assert miss == {"exists": False, "inspiration_id": None}


async def test_face_detections_route_lists_items(monkeypatch):
    """素材人脸检测列表路由：把服务返回项原样组装（含 face_count）。"""
    await _insp("fd-list")

    async def _fake_list(db, inspiration_id):
        return [{"id": 1, "matched_blogger_id": None}]

    monkeypatch.setattr(rt, "list_inspiration_detections", _fake_list)
    async with async_session() as db:
        out = await rt.face_detections_api("fd-list", db=db)

    assert out == {
        "inspiration_id": "fd-list",
        "face_count": 1,
        "detections": [{"id": 1, "matched_blogger_id": None}],
    }


async def test_face_detection_update_rejects_non_int_ids():
    """旧/新两种 body 的非法 ID 类型都在路由层拦成 422（不落到 SQLAlchemy 查询）。"""
    async with async_session() as db:
        with pytest.raises(HTTPException) as old_exc:
            await rt.face_detection_update_api(
                "x", 1, {"blogger_id": "not-int"}, db=db
            )
        assert old_exc.value.status_code == 422

        with pytest.raises(HTTPException) as new_exc:
            await rt.face_detection_update_api(
                "x", 1, {"person_type": "model", "person_id": "abc"}, db=db
            )
        assert new_exc.value.status_code == 422


async def test_face_detection_update_and_delete_roundtrip():
    """手动指派（旧 blogger_id 格式）→ 详情列表可见 → 删除记录成功。"""
    await _insp("fd-manual")
    bid = await _blogger("指派博主")
    async with async_session() as db:
        det = InspirationFaceDetection(
            inspiration_id="fd-manual",
            face_index=0,
            embedding=b"\x00" * 8,
            match_status=None,
        )
        db.add(det)
        await db.commit()
        det_id = det.id

    async with async_session() as db:
        updated = await rt.face_detection_update_api(
            "fd-manual", det_id, {"blogger_id": bid}, db=db
        )
        det_row = await db.get(InspirationFaceDetection, det_id)
        assert det_row.match_status == "manual"
        listed = await rt.face_detections_api("fd-manual", db=db)
        deleted = await rt.face_detection_delete_api("fd-manual", det_id, db=db)

    assert updated["matched_blogger_id"] == bid
    assert listed["face_count"] == 1
    assert deleted == {"deleted": True, "detection_id": det_id}
    async with async_session() as db:
        assert await db.get(InspirationFaceDetection, det_id) is None


async def test_create_inspiration_route_returns_out():
    """上传路由：真实落盘入库并返回序列化结果。"""
    async with async_session() as db:
        out = await rt.create_inspiration(
            _upload_file(),
            source_type="manual_upload",
            source_url=None,
            source_author="路由作者",
            source_platform_id=None,
            scraper_task_id=None,
            db=db,
        )
    assert out.source_author == "路由作者"
    assert out.source_type == "manual_upload"


async def test_create_inspiration_route_generated_source_sets_ai_flag():
    """上传入口即使传 source_type=generated，也必须同时打上 AI 生成标记（不变量）。"""
    async with async_session() as db:
        out = await rt.create_inspiration(
            _upload_file(),
            source_type="generated",
            source_url=None,
            source_author=None,
            source_platform_id=None,
            scraper_task_id=None,
            db=db,
        )
        await db.commit()
    assert out.source_type == "generated"
    assert out.is_ai_generated is True


async def test_create_from_url_rejects_illegal_source_type():
    """source_type 超长/非字符串：400（防止脏值写入枚举字段）。"""
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.create_from_url(
                {"url": "https://cdn.example.com/a.jpg", "source_type": "x" * 40}, db
            )
    assert exc.value.status_code == 400
    assert "source_type 非法" in exc.value.detail


async def test_create_from_url_normalizes_null_fields_and_forwards(monkeypatch):
    """URL 导入：JSON null 防御 + 可空字段统一转 None + scraper_task_id 数字化透传。"""
    captured: dict = {}

    async def _fake_from_url(db, url, **kwargs):
        captured.update(url=url, **kwargs)
        return Inspiration(id="fake-url-import")

    monkeypatch.setattr(
        rt.inspiration_service, "create_inspiration_from_url", _fake_from_url
    )
    monkeypatch.setattr(rt, "inspiration_to_out", lambda insp: {"id": insp.id})

    async with async_session() as db:
        out = await rt.create_from_url(
            {
                "url": "  https://cdn.example.com/a.jpg  ",
                "source_author": None,
                "source_url": None,
                "source_platform_id": "  ",
                "source_type": "browser_extension",
                "scraper_task_id": "7",
                "tags": [" 白色 ", "白色"],
            },
            db,
        )

    assert out == {"id": "fake-url-import"}
    assert captured["url"] == "https://cdn.example.com/a.jpg"
    assert captured["source_author"] is None
    assert captured["source_url"] is None
    assert captured["source_platform_id"] is None
    assert captured["scraper_task_id"] == 7
    assert captured["source_type"] == "browser_extension"


async def test_list_inspirations_route_serializes_items():
    await _insp("list-1")
    async with async_session() as db:
        data = await _list_inspirations(db, unrated=True)
    assert data.total == 1
    assert data.items[0].id == "list-1"
    assert data.page == 1 and data.size == 50


async def test_list_trash_route_returns_deleted_with_retention():
    await _insp("trash-1", deleted=True)
    await _insp("alive-1")
    async with async_session() as db:
        data = await rt.list_trash(page=1, size=50, reason=None, db=db)
    assert data.total == 1
    assert [i.id for i in data.items] == ["trash-1"]
    assert data.trash_retention_days == settings.trash_retention_days


async def test_favorite_history_returns_empty_for_missing_or_trashed():
    """不存在 / 已进垃圾桶的素材都返回空历史（不 404，与收藏中心同口径）。"""
    await _insp("fav-trash", deleted=True)
    async with async_session() as db:
        missing = await rt.favorite_history("no-such", limit=50, db=db)
        trashed = await rt.favorite_history("fav-trash", limit=50, db=db)
    assert missing == {"items": [], "total": 0}
    assert trashed == {"items": [], "total": 0}


async def test_favorite_history_returns_events_newest_first():
    await _insp("fav-1")
    async with async_session() as db:
        db.add(FavoriteEvent(inspiration_id="fav-1", action="favorite", source="web"))
        await db.commit()
        db.add(FavoriteEvent(inspiration_id="fav-1", action="unfavorite", source="batch"))
        await db.commit()

    async with async_session() as db:
        out = await rt.favorite_history("fav-1", limit=50, db=db)

    assert out["total"] == 2
    # 最新的取消收藏排在前面
    assert out["items"][0]["action"] == "unfavorite"
    assert out["items"][0]["source"] == "batch"
    assert out["items"][0]["created_at"].endswith("Z")


async def test_get_inspiration_detail_aggregates_relations_and_status():
    """详情：标签/博主/模特/分析日志聚合 + analysis_status 推断（done）。"""
    await _insp("detail-1")
    async with async_session() as db:
        tag = Tag(name="白色", category="color", source="manual")
        db.add(tag)
        await db.flush()
        db.add(
            InspirationTag(
                inspiration_id="detail-1", tag_id=tag.id, confidence=0.9, source="ai"
            )
        )
        blogger = Blogger(name="详情博主", platform="douyin", source="manual")
        model = Model(name="详情模特", platform="other", source="manual")
        db.add_all([blogger, model])
        await db.flush()
        db.add(InspirationBlogger(inspiration_id="detail-1", blogger_id=blogger.id))
        db.add(InspirationModel(inspiration_id="detail-1", model_id=model.id))
        db.add(
            AIAnalysisLog(
                inspiration_id="detail-1",
                model_name="qwen-vl",
                log_type="analysis",
                error=None,
            )
        )
        await db.commit()

    async with async_session() as db:
        detail = await rt.get_inspiration("detail-1", db=db)

    assert detail.id == "detail-1"
    assert [t.tag.name for t in detail.tags] == ["白色"]
    assert [b.name for b in detail.bloggers] == ["详情博主"]
    assert [m.name for m in detail.models] == ["详情模特"]
    assert len(detail.analysis_logs) == 1
    assert detail.analysis_status == "done"


async def test_update_inspiration_route_marks_pornographic():
    """PATCH 路由透传色情标记（模糊提示依赖该字段）。"""
    await _insp("patch-porn")
    async with async_session() as db:
        out = await rt.update_inspiration(
            "patch-porn", InspirationUpdate(is_pornographic=True), db=db
        )
        await db.commit()  # 真实请求由 get_db 在请求结束时提交
    assert out.is_pornographic is True
    async with async_session() as db:
        assert (await db.get(Inspiration, "patch-porn")).is_pornographic is True


async def test_batch_favorite_route_returns_updated_count():
    await _insp("bf-1")
    await _insp("bf-2")
    async with async_session() as db:
        out = await rt.batch_favorite(
            BatchFavoriteRequest(ids=["bf-1", "bf-2"], is_favorite=True), db=db
        )
    assert out == {"updated": 2}
    async with async_session() as db:
        rows = (await db.execute(select(Inspiration))).scalars().all()
    assert all(row.is_favorite for row in rows)


async def test_link_bloggers_route_404_and_success():
    """素材↔博主关联：素材不存在 404；成功返回 added + count 且关联落库。"""
    await _insp("lb-1")
    bid = await _blogger("关联博主甲")

    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.link_inspiration_bloggers(
                "no-such", PersonLinkRequest(person_ids=[bid]), db=db
            )
        assert exc.value.status_code == 404
        assert "素材未找到" in exc.value.detail

    async with async_session() as db:
        out = await rt.link_inspiration_bloggers(
            "lb-1", PersonLinkRequest(person_ids=[bid]), db=db
        )
    assert out["count"] == 1
    assert out["added"][0]["id"] == bid
    assert out["added"][0]["name"] == "关联博主甲"


async def test_unlink_blogger_route_404_and_success():
    await _insp("ub-1")
    bid = await _blogger("解除博主")
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.unlink_inspiration_blogger("ub-1", bid, db=db)
        assert exc.value.status_code == 404
        assert "未找到该博主关联" in exc.value.detail

        db.add(InspirationBlogger(inspiration_id="ub-1", blogger_id=bid))
        await db.commit()

    async with async_session() as db:
        out = await rt.unlink_inspiration_blogger("ub-1", bid, db=db)
    assert out == {"removed": 1}


async def test_link_models_route_404_and_success():
    await _insp("lm-1")
    mid = await _model("关联模特甲")
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.link_inspiration_models(
                "no-such", PersonLinkRequest(person_ids=[mid]), db=db
            )
        assert exc.value.status_code == 404
        assert "素材未找到" in exc.value.detail

    async with async_session() as db:
        out = await rt.link_inspiration_models(
            "lm-1", PersonLinkRequest(person_ids=[mid]), db=db
        )
    assert out["count"] == 1
    assert out["added"][0]["id"] == mid
    assert out["added"][0]["name"] == "关联模特甲"


async def test_unlink_model_route_404_and_success():
    await _insp("um-1")
    mid = await _model("解除模特")
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.unlink_inspiration_model("um-1", mid, db=db)
        assert exc.value.status_code == 404
        assert "未找到该模特关联" in exc.value.detail

        db.add(InspirationModel(inspiration_id="um-1", model_id=mid))
        await db.commit()

    async with async_session() as db:
        out = await rt.unlink_inspiration_model("um-1", mid, db=db)
    assert out == {"removed": 1}


# ═══════════════════════════════════════════════════════════════
#  inspiration_create：文件路径 / 标签冲突 / 回填降级 / 重定向
# ═══════════════════════════════════════════════════════════════


def test_file_size_returns_none_on_missing_file(tmp_path):
    """文件不存在/无权限：_file_size 返回 None，不阻塞入库。"""
    assert inspiration_create._file_size(tmp_path / "nope.jpg") is None


async def test_open_checked_redirect_without_target_rejected(no_dns):
    """重定向响应没有 next_request：按「缺少目标」拒绝（防绕过 SSRF 校验）。"""

    class _Resp:
        is_redirect = True
        next_request = None

    class _Ctx:
        async def __aenter__(self):
            return _Resp()

        async def __aexit__(self, *_args):
            return False

    class _Client:
        def stream(self, *_args, **_kwargs):
            return _Ctx()

    with pytest.raises(ValidationException) as exc:
        await inspiration_create._open_checked(_Client(), "https://public.example.com/a.jpg")
    assert "重定向缺少目标" in str(exc.value)


async def test_open_checked_too_many_redirects_rejected(no_dns):
    """超过最大重定向次数：拒绝（防止无限跳转拖死请求）。"""

    class _Resp:
        is_redirect = True

        def __init__(self, url: str):
            self.next_request = type("_Next", (), {"url": url})()

    class _Ctx:
        def __init__(self, url: str):
            self._url = url

        async def __aenter__(self):
            return _Resp(self._url)

        async def __aexit__(self, *_args):
            return False

    class _Client:
        def stream(self, _method, url):
            return _Ctx(url)

    with pytest.raises(ValidationException) as exc:
        await inspiration_create._open_checked(
            _Client(), "https://public.example.com/a.jpg"
        )
    assert "重定向次数过多" in str(exc.value)


async def _place_source_image(name: str = "src.jpg", color=(33, 44, 55)) -> Path:
    path = settings.storage_root / "generated" / "_gap_src" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_jpeg_bytes(color))
    return path


async def test_create_from_file_rejects_path_outside_storage(tmp_path):
    """源文件不在 storage_root 内（越界路径）：400，且不复制文件。"""
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(_jpeg_bytes())
    async with async_session() as db:
        with pytest.raises(ValidationException) as exc:
            await inspiration_create.create_inspiration_from_file(db, src_path=outside)
    assert "不在素材存储目录内" in str(exc.value)


async def test_create_from_file_unknown_tag_returns_400_and_cleans_files():
    """tag_ids 指向不存在的标签：flush 撞外键 → 400，并清理已复制文件。"""
    src = await _place_source_image("tag-bad.jpg", (44, 55, 66))
    images_before = [p for p in settings.images_dir.rglob("*") if p.is_file()]
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await inspiration_create.create_inspiration_from_file(
                db, src_path=src, tag_ids=[999999]
            )
    assert exc.value.status_code == 400
    assert "标签不存在或重复" in exc.value.detail
    images_after = [p for p in settings.images_dir.rglob("*") if p.is_file()]
    assert len(images_after) == len(images_before)  # 无孤儿文件


async def test_create_from_file_tolerates_vector_backfill_failure(monkeypatch):
    """向量回填登记失败只告警：入库本身已经成功（不能被拖成失败）。"""
    src = await _place_source_image("backfill-fail.jpg", (77, 88, 99))
    import app.services.task_runners.vector_backfill as vb

    async def _boom(db, ids):
        raise RuntimeError("任务表不可用")

    monkeypatch.setattr(vb, "enqueue_vector_backfills", _boom)
    async with async_session() as db:
        insp = await inspiration_create.create_inspiration_from_file(db, src_path=src)
        await db.commit()
    assert insp.id and insp.source_type == "generated"


async def test_create_from_file_defaults_generated_source_to_ai_flagged():
    """from_file 默认 source_type=generated、is_ai_generated=False：必须兜底为 AI 生成。

    回归：函数默认值组合本身就会落出「generated + 非 AI」非法行，调用方漏传即中招。
    """
    src = await _place_source_image("default-gen.jpg", (91, 92, 93))
    async with async_session() as db:
        insp = await inspiration_create.create_inspiration_from_file(db, src_path=src)
        await db.commit()
    assert insp.source_type == "generated"
    assert insp.is_ai_generated is True


async def test_create_from_file_flush_conflict_returns_409(monkeypatch):
    """查重通过但 flush 撞唯一约束（并发抢跑）：转 409 并清理副本。"""
    from sqlalchemy.exc import IntegrityError

    src = await _place_source_image("flush-conflict.jpg", (11, 22, 33))
    images_before = [p for p in settings.images_dir.rglob("*") if p.is_file()]
    async with async_session() as db:
        async def _conflict():
            raise IntegrityError("INSERT", {}, Exception("unique constraint"))

        monkeypatch.setattr(db, "flush", _conflict)
        with pytest.raises(HTTPException) as exc:
            await inspiration_create.create_inspiration_from_file(db, src_path=src)
    assert exc.value.status_code == 409
    assert "已存在" in exc.value.detail
    images_after = [p for p in settings.images_dir.rglob("*") if p.is_file()]
    assert len(images_after) == len(images_before)


# ── URL 导入：下载收尾分支（假 httpx）──


class _UrlResp:
    """URL 下载响应替身：支持 headers / raise_for_status / aiter_bytes / aclose。"""

    def __init__(self, payload: bytes, *, content_type: str = "image/jpeg"):
        self._payload = payload
        self.headers = {"content-type": content_type}
        self.closed = False

    def raise_for_status(self):
        return None

    async def aiter_bytes(self, _n: int):
        yield self._payload

    async def aclose(self):
        self.closed = True


class _UrlStream:
    def __init__(self, resp: _UrlResp):
        self._resp = resp

    async def __aenter__(self):
        return self._resp

    async def __aexit__(self, *args):
        return False


class _UrlClient:
    def __init__(self, resp: _UrlResp, **_kwargs):
        self.resp = resp

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def stream(self, _method, _url):
        return _UrlStream(self.resp)


@pytest.fixture
def no_dns(monkeypatch):
    monkeypatch.setattr(inspiration_create, "_validate_download_url", lambda _url: None)


async def test_url_import_closes_response_and_dedupes_aliased_tags(monkeypatch, no_dns):
    """下载成功：响应体 aclose 被调用；别名归一后落到同一标签只关联一次。"""
    resp = _UrlResp(_jpeg_bytes((55, 66, 77)))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: _UrlClient(resp, **kwargs))

    async with async_session() as db:
        insp = await inspiration_create.create_inspiration_from_url(
            db,
            "https://cdn.example.com/a.jpg",
            tag_names=["纯白", "白色"],  # 归一化后都是「白色」
        )
        await db.commit()

    assert resp.closed is True
    links = (
        await db.execute(
            select(InspirationTag).where(InspirationTag.inspiration_id == insp.id)
        )
    ).scalars().all()
    assert len(links) == 1  # 别名归一后只关联一次


async def test_url_import_generated_source_forces_ai_flag(monkeypatch, no_dns):
    """URL 导入即使传 source_type=generated，也必须标记为 AI 生成（不变量）。"""
    resp = _UrlResp(_jpeg_bytes((14, 25, 36)))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: _UrlClient(resp, **kwargs))

    async with async_session() as db:
        insp = await inspiration_create.create_inspiration_from_url(
            db, "https://cdn.example.com/gen.jpg", source_type="generated"
        )
        await db.commit()

    assert insp.source_type == "generated"
    assert insp.is_ai_generated is True


async def test_url_import_tag_link_conflict_returns_400(monkeypatch, no_dns):
    """标签关联 flush 冲突：转 400（不 500），并清理已落盘文件。"""
    resp = _UrlResp(_jpeg_bytes((88, 99, 11)))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: _UrlClient(resp, **kwargs))

    class _TagWithoutId:
        id = None  # tag_id NOT NULL → flush 必撞约束

    async def _fake_get_or_create_tag(_db, _name, _category="free"):
        return _TagWithoutId()

    monkeypatch.setattr(inspiration_create, "get_or_create_tag", _fake_get_or_create_tag)
    images_before = [p for p in settings.images_dir.rglob("*") if p.is_file()]
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await inspiration_create.create_inspiration_from_url(
                db, "https://cdn.example.com/b.jpg", tag_names=["白色"]
            )
    assert exc.value.status_code == 400
    assert "标签关联冲突" in exc.value.detail
    images_after = [p for p in settings.images_dir.rglob("*") if p.is_file()]
    assert len(images_after) == len(images_before)


# ═══════════════════════════════════════════════════════════════
#  inspiration_update：色情标记 / 垃圾桶收藏 / 批量编辑边界
# ═══════════════════════════════════════════════════════════════


async def test_update_rejects_favorite_on_trashed_inspiration():
    """垃圾桶素材不能收藏（否则收藏合集里看不到，误导用户）。"""
    await _insp("upd-trash", deleted=True)
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await inspiration_update.update_inspiration(
                db, "upd-trash", InspirationUpdate(is_favorite=True)
            )
    assert exc.value.status_code == 400
    assert "垃圾桶" in exc.value.detail


async def test_update_pornographic_and_generated_ai_guard():
    """单条更新：色情标记可写；本地出图（generated）不允许被翻成「非 AI」。"""
    await _insp("upd-porn")
    await _insp("upd-gen", source_type="generated", is_ai_generated=True)

    async with async_session() as db:
        row = await inspiration_update.update_inspiration(
            db, "upd-porn", InspirationUpdate(is_pornographic=True)
        )
        assert row.is_pornographic is True

        gen = await inspiration_update.update_inspiration(
            db, "upd-gen", InspirationUpdate(is_ai_generated=False)
        )
        assert gen.is_ai_generated is True  # 铁律：本地出图必须是 AI 生成

        normal = await inspiration_update.update_inspiration(
            db, "upd-porn", InspirationUpdate(is_ai_generated=True)
        )
        assert normal.is_ai_generated is True


async def test_batch_favorite_ignores_empty_ids():
    async with async_session() as db:
        assert await inspiration_update.batch_favorite_inspirations(db, [], True) == 0


async def test_batch_update_pornographic_marks_all_and_appends_event():
    """批量编辑色情标记：命中未删除行；同时收藏变化单独计数并写事件。"""
    await _insp("bu-1")
    await _insp("bu-2")
    await _insp("bu-trash", deleted=True)
    async with async_session() as db:
        out = await inspiration_update.batch_update_inspirations(
            db, ["bu-1", "bu-2", "bu-trash"], is_pornographic=True, is_favorite=True
        )
    assert out == {"updated": 2, "favorite_changed": 2}
    async with async_session() as db:
        rows = {r.id: r for r in (await db.execute(select(Inspiration))).scalars().all()}
        events = (await db.execute(select(FavoriteEvent))).scalars().all()
    assert rows["bu-1"].is_pornographic is True
    assert rows["bu-2"].is_pornographic is True
    assert rows["bu-trash"].is_pornographic is False
    assert {e.inspiration_id for e in events} == {"bu-1", "bu-2"}
    assert all(e.source == "batch" for e in events)


async def test_batch_update_empty_ids_returns_zero():
    async with async_session() as db:
        assert await inspiration_update.batch_update_inspirations(
            db, [], is_pornographic=True
        ) == {"updated": 0, "favorite_changed": 0}


async def test_batch_update_only_favorite_is_idempotent():
    """只带收藏字段：逐行判断真实变化，重复调用返回 0（不重复写事件）。"""
    await _insp("bfav-1")
    async with async_session() as db:
        first = await inspiration_update.batch_update_inspirations(
            db, ["bfav-1", "bfav-1"], is_favorite=True  # 重复 id 去重
        )
        second = await inspiration_update.batch_update_inspirations(
            db, ["bfav-1"], is_favorite=True
        )
    assert first == {"updated": 1, "favorite_changed": 1}
    assert second == {"updated": 0, "favorite_changed": 0}

    async with async_session() as db:
        row = await db.get(Inspiration, "bfav-1")
        events = (await db.execute(select(FavoriteEvent))).scalars().all()
    assert row.is_favorite is True
    assert len(events) == 1 and events[0].action == "favorite"


async def test_batch_update_no_business_fields_returns_zero():
    """既无业务字段也无收藏：直接返回 0，不执行空 UPDATE。"""
    await _insp("noop-1")
    async with async_session() as db:
        assert await inspiration_update.batch_update_inspirations(db, ["noop-1"]) == {
            "updated": 0,
            "favorite_changed": 0,
        }


# ═══════════════════════════════════════════════════════════════
#  audit_service
# ═══════════════════════════════════════════════════════════════


async def test_query_audit_logs_returns_formatted_rows():
    async with async_session() as db:
        db.add(
            AuditLog(
                action="empty_trash",
                target_type="inspirations",
                count=3,
                freed_bytes=1024,
                detail="清理垃圾桶",
            )
        )
        await db.commit()

    async with async_session() as db:
        rows = await audit_service.query_audit_logs(db, limit=10)

    assert len(rows) == 1
    assert rows[0]["action"] == "empty_trash"
    assert rows[0]["count"] == 3
    assert rows[0]["freed_bytes"] == 1024
    assert rows[0]["created_at"].endswith("Z")


async def test_query_audit_logs_empty_returns_empty_list():
    async with async_session() as db:
        assert await audit_service.query_audit_logs(db) == []


async def test_record_audit_log_swallows_session_failure(monkeypatch):
    """审计写库失败只告警、不向上抛（不能因审计把已完成的破坏性操作变成 500）。"""

    class _BoomCtx:
        async def __aenter__(self):
            raise RuntimeError("database is locked")

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(audit_service, "async_session", lambda: _BoomCtx())
    await audit_service.record_audit_log(action="reset_ai_data", count=5)  # 不抛


# ═══════════════════════════════════════════════════════════════
#  其余路由的直调覆盖（HTTP 端到端测过但覆盖率追踪不到）
# ═══════════════════════════════════════════════════════════════


def test_parse_csv_list_trims_and_skips_blanks():
    assert rt._parse_csv_list("a, b,,c") == ["a", "b", "c"]
    assert rt._parse_csv_list("") is None
    assert rt._parse_csv_list(None) is None


async def test_face_detect_route_delegates(monkeypatch):
    captured: dict = {}

    async def _fake_detect(db, inspiration_id):
        captured["inspiration_id"] = inspiration_id
        return {"face_count": 1, "faces": []}

    monkeypatch.setattr(rt, "detect_inspiration_faces", _fake_detect)
    async with async_session() as db:
        out = await rt.face_detect_api("insp-x", db=db)
    assert out == {"face_count": 1, "faces": []}
    assert captured["inspiration_id"] == "insp-x"


async def test_face_detection_update_new_format_sets_model():
    """新格式 body（person_type/person_id）也能指派，写模特字段且解除博主字段。"""
    await _insp("fd-new-format")
    mid = await _model("新格式模特")
    async with async_session() as db:
        det = InspirationFaceDetection(
            inspiration_id="fd-new-format",
            face_index=0,
            embedding=b"\x00" * 8,
            match_status=None,
        )
        db.add(det)
        await db.commit()
        det_id = det.id

    async with async_session() as db:
        out = await rt.face_detection_update_api(
            "fd-new-format",
            det_id,
            {"person_type": "model", "person_id": mid},
            db=db,
        )
    assert out["matched_model_id"] == mid
    assert out["matched_blogger_id"] is None


async def test_create_inspiration_rejects_unsupported_content_type():
    bad = UploadFile(
        file=io.BytesIO(b"%PDF-1.4"),
        filename="a.pdf",
        headers={"content-type": "application/pdf"},  # type: ignore[arg-type]
    )
    async with async_session() as db:
        with pytest.raises(HTTPException) as exc:
            await rt.create_inspiration(bad, db=db)
    assert exc.value.status_code == 400
    assert "不支持的文件类型" in exc.value.detail


async def test_create_from_url_rejects_missing_url_and_bad_task_id():
    async with async_session() as db:
        with pytest.raises(HTTPException) as no_url:
            await rt.create_from_url({"url": "   "}, db)
        assert no_url.value.status_code == 400
        assert "请提供图片 URL" in no_url.value.detail

        with pytest.raises(HTTPException) as bad_task:
            await rt.create_from_url(
                {"url": "https://cdn.example.com/a.jpg", "scraper_task_id": "abc"}, db
            )
        assert bad_task.value.status_code == 400
        assert "scraper_task_id 非法" in bad_task.value.detail


async def test_dominant_colors_route_returns_counts():
    await _insp("color-1")
    async with async_session() as db:
        row = await db.get(Inspiration, "color-1")
        row.dominant_colors = json.dumps(["#ffffff", "#000000"])
        await db.commit()

    async with async_session() as db:
        out = await rt.dominant_colors(limit=10, db=db)

    assert {"color": "#ffffff", "count": 1} in out
    assert {"color": "#000000", "count": 1} in out


async def test_delete_rejected_route_trashes_rejected_only():
    """批量移入垃圾桶：只动 rejected，其它状态与已删除素材不受影响。"""
    await _insp("rej-1")
    await _insp("ok-1")
    async with async_session() as db:
        row = await db.get(Inspiration, "rej-1")
        row.quality_status = "rejected"
        await db.commit()

    async with async_session() as db:
        out = await rt.delete_rejected_inspirations(db=db)

    assert out["trashed"] == 1
    async with async_session() as db:
        rejected = await db.get(Inspiration, "rej-1")
        ok = await db.get(Inspiration, "ok-1")
    assert rejected.deleted_at is not None
    assert rejected.trash_reason == "质量差"
    assert ok.deleted_at is None


async def test_move_to_trash_restore_and_hard_delete_routes():
    """软删除 → 恢复 → 再次移入垃圾桶 → 物理删除 的完整路由链路。"""
    await _insp("life-1")

    async with async_session() as db:
        trashed = await rt.move_to_trash(
            "life-1", MoveToTrashRequest(reason="不喜欢", source="manual"), db=db
        )
        assert trashed.deleted_at is not None
        assert trashed.trash_reason == "不喜欢"
        assert trashed.trash_source == "manual"

        restored = await rt.restore_inspiration("life-1", db=db)
        assert restored.deleted_at is None
        assert restored.trash_reason is None

        await rt.move_to_trash("life-1", None, db=db)  # 不传 body 默认 manual
        assert await rt.delete_inspiration("life-1", db=db) is None

    async with async_session() as db:
        assert await db.get(Inspiration, "life-1") is None


async def test_empty_trash_route_purges():
    await _insp("purge-1", deleted=True)
    async with async_session() as db:
        out = await rt.empty_trash(only_expired=False, db=db)
    assert out["deleted"] == 1
    async with async_session() as db:
        assert await db.get(Inspiration, "purge-1") is None


async def test_crop_route_delegates_region(monkeypatch):
    await _insp("crop-route")
    captured: dict = {}

    async def _fake_crop(db, inspiration_id, y1, y2):
        captured.update(inspiration_id=inspiration_id, y1=y1, y2=y2)
        return await inspiration_service.get_inspiration(db, inspiration_id)

    monkeypatch.setattr(
        "app.services.crop_service.crop_inspiration_region", _fake_crop
    )
    async with async_session() as db:
        out = await rt.crop_inspiration(
            "crop-route", CropRequest(y1_ratio=0.1, y2_ratio=0.9), db=db
        )

    assert out.id == "crop-route"
    assert captured == {"inspiration_id": "crop-route", "y1": 0.1, "y2": 0.9}


async def test_batch_add_tags_route_links_tags():
    await _insp("btag-1")
    async with async_session() as db:
        out = await rt.batch_add_tags(
            BatchAddTagsRequest(
                inspiration_ids=["btag-1"], names=["白色"], category="color"
            ),
            db=db,
        )
    assert out["added"] == 1
    assert out["affected"] == 1


async def test_batch_trash_and_batch_update_routes():
    await _insp("bt-1")
    await _insp("bu-1")
    async with async_session() as db:
        trashed = await rt.batch_trash(
            BatchTrashRequest(ids=["bt-1"], reason="重复", source="manual"), db=db
        )
        assert trashed["trashed"] == 1

        updated = await rt.batch_update(
            BatchUpdateRequest(ids=["bu-1"], is_pornographic=True), db=db
        )
        assert updated["updated"] == 1

    async with async_session() as db:
        bt = await db.get(Inspiration, "bt-1")
        bu = await db.get(Inspiration, "bu-1")
    assert bt.deleted_at is not None and bt.trash_reason == "重复"
    assert bu.is_pornographic is True


async def test_add_and_remove_tags_routes(monkeypatch):
    """单素材加标签/解绑标签路由（向量重建打桩，避免真实 Ollama）。"""

    async def _no_vector(_db, _insp_id):
        return None

    monkeypatch.setattr(
        "app.services.vector_service.rebuild_text_vector", _no_vector
    )
    await _insp("tag-route-1")
    async with async_session() as db:
        added = await rt.add_inspiration_tags(
            "tag-route-1", {"names": ["白色"], "category": "color"}, db=db
        )
        assert added["count"] == 1
        tag_id = added["added"][0]["id"]

        removed = await rt.remove_inspiration_tag("tag-route-1", tag_id, db=db)
        assert removed == {"removed": 1}


async def test_record_tag_correction_route_delegates(monkeypatch):
    captured: dict = {}

    async def _fake_record(db, inspiration_id, tag_name, reason, *, note, category):
        captured.update(
            inspiration_id=inspiration_id,
            tag_name=tag_name,
            reason=reason,
            note=note,
            category=category,
        )
        return {"recorded": True}

    monkeypatch.setattr(
        rt.tag_correction_service, "record_tag_correction", _fake_record
    )
    async with async_session() as db:
        out = await rt.record_tag_correction(
            "tc-1",
            TagCorrectionRequest(
                tag_name="白色", reason="wrong_category", note="应为颜色", category="color"
            ),
            db=db,
        )

    assert out == {"recorded": True}
    assert captured["tag_name"] == "白色"
    assert captured["reason"] == "wrong_category"
    assert captured["category"] == "color"


async def test_batch_link_bloggers_route_message_and_counts():
    await _insp("blb-1")
    bid = await _blogger("批量关联博主")
    async with async_session() as db:
        out = await rt.batch_link_bloggers(
            BatchPersonLinkRequest(inspiration_ids=["blb-1"], person_ids=[bid]), db=db
        )
    assert out["linked"] == 1
    assert "已关联 1 条博主关联" in out["message"]
