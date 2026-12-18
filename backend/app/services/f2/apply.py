"""素材入库（自 scripts/import_f2_downloads.py 拆出，行为不变）。"""

import json
import logging
import os
import shutil
import sqlite3
import sys
import uuid
from pathlib import Path

# 把 backend 根加入 sys.path，便于模块方式执行与 scripts 兼容
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.config import settings  # noqa: E402
from app.services.file_service import (  # noqa: E402
    _generate_image_thumbnail_sync,
    validate_media,
)
from app.services.scraper.hashtags import upsert_hashtags  # noqa: E402
from app.utils.time import utcnow  # noqa: E402
from .video_thumbnail import extract_video_thumbnail_sync  # noqa: E402

from .plan import (  # noqa: E402
    AUTHOR_MATCH_CONFIDENCE,
    IMPORT_BATCH_DIRNAME,
    ImportDecision,
    library_db_path,
    source_url_for,
    work_hash,
)


# 列清单由 ``scripts/_inspiration_insert.py`` 统一维护（与采集路径共用同一份定义），
# 这里只做导入，避免两处手写 SQL 悄悄漂移（见该模块 docstring 的任务 #46 事故）。
from .inspiration_insert import INSERT_F2_SQL  # noqa: E402

logger = logging.getLogger(__name__)


def apply_import(
    decisions: list[ImportDecision],
    db_path: Path | None = None,
    storage_root: Path | None = None,
    make_thumbnails: bool = True,
    batch_dir: Path | None = None,
    on_progress=None,
    should_stop=None,
    prune_downloads: bool = False,
) -> dict:
    """把决策为 import 的文件复制进素材库并写库——**不做标签分析、不建向量**。

    步骤：合法性校验 → 复制文件 → 生成缩略图 → INSERT（含 content_hash /
    caption / 平台 ID / 来源作者）→ 博主关联 → 作品级写入话题存档 → 落批次清单。
    话题按作品（aweme_id / work_hash）去重写入 ``f2_hashtag_works``，同一作品的多张
    图/多段视频只累计一次，重复导入/回滚后重导也不重复累计。单条失败只回滚该条（删掉已复制的文件），
    不影响整批。

    Args:
        decisions: :func:`build_import_plan` 的结果（其中 action=skip 的会被忽略）。
        db_path: 素材库路径（缺省 :func:`library_db_path`）。
        storage_root: 存储根目录（缺省 settings.storage_root）。
        make_thumbnails: 是否生成缩略图（图片走 PIL、视频走 ffmpeg 首帧）。
        batch_dir: 批次清单目录（缺省 storage/import_batches）。
        on_progress: 可选回调 ``on_progress(done, total)``，供后台任务报告进度。
        should_stop: 可选回调 ``should_stop() -> bool``，返回 True 时提前收尾
            （供任务暂停/取消；已入库的部分保留，并写入批次清单）。
        prune_downloads: 入库成功后**删除 f2 下载目录里的源文件**（默认 False）。
            f2 的 Download/ 只增不减（实测 7.28 GB 冗余），开启后不再无限增长；
            只删「本批确实入库成功」的文件——跳过/失败的保持原样（跳过可能是临时
            判重，下次还能导）。删失败只记日志，不算导入失败。

    Returns:
        统计字典：imported / failed / ids / errors / batch_file / stopped / pruned /
        hashtags_saved。
    """
    db_path = db_path or library_db_path()
    storage_root = storage_root or settings.storage_root
    batch_dir = batch_dir or (storage_root / IMPORT_BATCH_DIRNAME)
    today = utcnow().strftime("%Y-%m")
    now_str = utcnow().strftime("%Y-%m-%d %H:%M:%S")

    conn = sqlite3.connect(str(db_path))

    imported_ids: list[str] = []
    imported_rows: list[dict] = []
    errors: list[dict] = []
    total = sum(1 for d in decisions if d.action == "import")
    processed = 0
    stopped = False
    pruned = 0
    hashtags_saved = 0
    saved_work_keys: set[str] = set()

    # 作品类型判据：同一作品下只要有 video 文件就是视频作品。封面（kind=cover）
    # 单看 kind 会被误判成图集，写出打不开的 /note/ 链接。
    video_work_keys = {
        d.item.work_key for d in decisions if d.item.kind == "video"
    }

    for decision in decisions:
        if decision.action != "import":
            continue
        if should_stop is not None and should_stop():
            stopped = True
            break
        item = decision.item
        dest: Path | None = None
        thumb: str | None = None
        try:
            # 合法性/体积校验（与上传路径同一套规则），不合格的直接跳过
            validate_media(item.path)

            sub_dir = "videos" if item.media_type == "video" else "images"
            dest_dir = storage_root / sub_dir / today
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / f"{uuid.uuid4().hex[:16]}{item.path.suffix.lower()}"
            shutil.copy2(item.path, dest)
            # copy2 保留源 mtime；刷新为入库时间，孤儿清理的 10 分钟保护窗口才有效。
            os.utime(dest, None)

            if make_thumbnails:
                if item.media_type == "video":
                    # 与图片一致：显式传 storage 下的缩略图目录，避免 --storage-root
                    # 试跑时缩略图落进真实存储（DB 里的相对路径在目标根下找不到）
                    thumb = extract_video_thumbnail_sync(
                        dest, today, thumbs_dir=storage_root / "thumbnails"
                    )
                else:
                    # 显式传入 storage 下的缩略图目录：与素材文件同根，便于整体迁移/清理
                    thumb = _generate_image_thumbnail_sync(
                        dest, thumbs_dir=storage_root / "thumbnails"
                    )

            rel_path = f"{sub_dir}/{today}/{dest.name}"
            insp_id = str(uuid.uuid4())
            source_url = source_url_for(
                item, is_video_work=item.work_key in video_work_keys
            )
            conn.execute(
                INSERT_F2_SQL,
                (
                    insp_id,
                    "douyin",
                    # 无作品 ID 的历史文件留空，不造伪链接
                    source_url,
                    item.author_key or item.author_dir,
                    decision.platform_id,
                    rel_path,
                    thumb,
                    item.media_type,
                    decision.content_hash,
                    item.caption or None,
                    now_str,
                    now_str,
                ),
            )
            if decision.blogger_id:
                conn.execute(
                    "INSERT OR IGNORE INTO inspiration_bloggers "
                    "(inspiration_id, blogger_id, confidence) VALUES (?, ?, ?)",
                    (insp_id, decision.blogger_id, AUTHOR_MATCH_CONFIDENCE),
                )
            conn.commit()

            imported_ids.append(insp_id)
            imported_rows.append(
                {
                    "inspiration_id": insp_id,
                    "file_path": rel_path,
                    "thumbnail_path": thumb,
                    "source_file": str(item.path),
                    "platform_id": decision.platform_id,
                    "author_dir": item.author_dir,
                    "work_key": item.work_key,
                    "media_type": item.media_type,
                    "caption": item.caption[:200],
                    "hashtags": item.hashtags,
                    "blogger_id": decision.blogger_id,
                }
            )

            # 话题存档：按作品级持久化去重，同一作品多文件只写一次。
            # 失败只告警，不阻断素材入库（与采集脚本通道口径一致）；
            # 只有成功提交后才记入 saved_work_keys，失败时同作品后续文件可重试，
            # 且 f2_hashtag_works 标记随事务回滚，后续回填/重导不会永久漏计。
            work_key = item.aweme_id or work_hash(item.work_key)
            if work_key not in saved_work_keys and item.hashtags:
                try:
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO f2_hashtag_works "
                        "(work_key, note_url, created_at) VALUES (?, ?, ?)",
                        (work_key, source_url, now_str),
                    )
                    work_saved = 0
                    if cur.rowcount:
                        work_saved = upsert_hashtags(
                            conn,
                            item.hashtags,
                            platform="douyin",
                            source_kind="f2",
                            source_id=decision.blogger_id,
                            note_url=source_url,
                            source_meta_extra={"work_key": work_key},
                        )
                    conn.commit()
                    saved_work_keys.add(work_key)
                    hashtags_saved += work_saved
                except Exception as exc:  # noqa: BLE001 —— 话题失败不阻断素材入库
                    conn.rollback()
                    logger.warning(
                        "f2 话题写入失败（不阻断入库）work=%s: %s",
                        work_key,
                        exc,
                    )

            # 入库已提交 → 可选删除 f2 下载目录里的源文件（默认可不开）。
            # 放在 commit 之后：先保库再删盘，删失败最多留一份冗余文件，不会出现
            # 「文件没了、库里也没有」；跳过/失败的文件不进这里。
            if prune_downloads:
                try:
                    item.path.unlink(missing_ok=True)
                    pruned += 1
                except OSError as exc:
                    logger.warning(f"清理 f2 源文件失败（忽略）{item.path}: {exc}")
        except Exception as exc:  # noqa: BLE001 —— 单条失败不影响整批
            try:
                conn.rollback()
            except Exception:
                pass
            # 清理本条已落盘的文件与缩略图（缩略图是相对路径，需拼回存储根，
            # 否则每次失败都会留下一张孤儿缩略图）
            leftovers = [dest]
            if thumb:
                leftovers.append(storage_root / thumb)
            for leftover in leftovers:
                if leftover is None:
                    continue
                try:
                    leftover.unlink(missing_ok=True)
                except Exception:
                    pass
            errors.append({"source_file": str(item.path), "error": str(exc)[:200]})
        finally:
            processed += 1
            if on_progress is not None:
                on_progress(processed, total)

    # 批次清单：记录本批导入的 id 与来源，便于审计与将来一键回滚。
    # 时间戳精确到秒 + 4 位随机后缀：同秒内跑两次（CLI 与任务队列撞车）时，
    # 纯秒级 batch_id 会互相覆盖清单文件，被覆盖的那一批就再也无法回滚了。
    batch_id = f"f2-{utcnow().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
    batch_file = batch_dir / f"{batch_id}.json"
    batch_error: str | None = None
    try:
        batch_dir.mkdir(parents=True, exist_ok=True)
        batch_file.write_text(
            json.dumps(
                {
                    "batch_id": batch_id,
                    "created_at": now_str,
                    "db": str(db_path),
                    "storage_root": str(storage_root),
                    "imported": imported_rows,
                    "errors": errors,
                    "hashtags_saved": hashtags_saved,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception as exc:  # noqa: BLE001
        # 单独记录：清单写失败不影响已入库素材，但**这批将无法回滚**，
        # 必须与「素材失败」区分开并醒目提示（曾把两者混在一个 failed 计数里）
        batch_error = str(exc)[:200]
        batch_file = None  # type: ignore[assignment]
    conn.close()

    return {
        "imported": len(imported_ids),
        "failed": len(errors),
        "ids": imported_ids,
        "errors": errors,
        "batch_file": str(batch_file) if batch_file else "",
        "batch_error": batch_error,
        "stopped": stopped,
        "pruned": pruned,
        "hashtags_saved": hashtags_saved,
    }
