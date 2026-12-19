"""LanceDB 向量存储模块（原 app.services.vector_store，已迁入 vector 子包）。

文本向量表与图像向量表：

- 文本向量表：inspiration_id + 384 维文本向量（Ollama all-minilm）
- 图像向量表：inspiration_id + 512 维图像向量（CLIP ViT-B/32）

LanceDB 为嵌入式向量数据库，数据落盘到 ``backend/storage/lancedb/``，
无需独立服务，目录文件可随项目迁移。所有文件 I/O 放入线程池执行，
避免阻塞事件循环。

依赖：``pip install lancedb``（轻量，不含 torch）。
"""

import asyncio
import logging
import math
import os
import shutil
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, UTC
from typing import Any
from collections.abc import Iterator

from app.config import settings

logger = logging.getLogger(__name__)

# 连接缓存（模块级单例，懒加载）；加锁防止线程池并发首屏重复连接
_db = None
_db_lock = threading.Lock()
# 线程写锁的可重入标记（threading.local 按线程隔离）：同线程嵌套获取写锁
# 直接放行；跨线程/跨进程仍严格互斥（见 _vector_write_lock）
_lock_held_by_thread = threading.local()


@contextmanager
def _vector_write_lock() -> Iterator[None]:
    """跨进程向量写互斥：线程锁 + 文件锁双层（同线程可重入）。

    背景：LanceDB 是嵌入式单目录存储，**多进程基于各自缓存的旧版本并发提交
    写操作会互相覆盖**（后提交者以旧版本为基线，丢弃先提交者的新数据）。
    实测表现：批量回填 955 条后，worker 基于旧版本单条写入即把整批覆盖丢失。

    方案：所有向量写入口（upsert / batch / delete）串行化——
    - 线程锁：保证同一进程内多线程（asyncio.to_thread）不并发写同一 fd
    - 文件锁：跨进程互斥（Windows 用 msvcrt，POSIX 用 fcntl），锁文件位于
      ``storage/lancedb/.vector-write.lock``，API / worker / 脚本共用
    读操作（搜索/查询）不持锁，不受影响。

    可重入：同一线程已持锁时（如损坏表自愈重建时复用已持有的锁）直接放行，
    不再重复加锁——外层持锁期间文件锁保持有效，不产生并发窗口；跨线程 /
    跨进程仍严格互斥（threading.local 按线程隔离）。

    目录重置特例（Windows）：锁文件位于 lancedb 目录内，而该目录在数据重置
    时会被整体 rmtree——Windows 不允许删除仍打开的文件句柄。因此上下文内
    需要删除目录时（如 _reset_storage_sync），应先调用 ``release_for_dir_reset``
    提前关闭锁文件句柄（文件锁随句柄关闭由 OS 释放；线程锁仍由重入标记保护，
    本线程后续嵌套获取直接放行，跨线程/跨进程的线程锁本就已在本线程手中）。
    """
    if getattr(_lock_held_by_thread, "held", False):
        # 可重入：外层持锁期间直接放行。释放函数由外层持锁时挂到标记上，
        # 内层（如 _reset_storage_sync）同样可用它关闭锁文件句柄。
        yield
        return

    def _release_for_dir_reset() -> None:
        """关闭当前线程持有的锁文件句柄（仅供持锁内 rmtree 目录前调用）。

        Windows 下锁文件随目录一起删除，打开的句柄会让 rmtree 报
        PermissionError；句柄关闭后文件锁由 OS 释放。线程锁无需释放——
        本线程仍在持锁临界区内（重入标记保持 True），其它线程拿不到
        _thread_write_lock；跨进程方在目录被删后也只会在重建目录上重新
        抢锁，不存在竞争窗口。
        """
        fh = getattr(_lock_held_by_thread, "fh", None)
        if fh is not None:
            try:
                fh.close()
            except OSError as exc:
                logger.debug("_release_for_dir_reset: 忽略异常（预期降级）：%s", exc)
                pass
            _lock_held_by_thread.fh = None

    _lock_held_by_thread.release_for_dir_reset = _release_for_dir_reset

    with _thread_write_lock:
        lock_path = settings.lancedb_dir / ".vector-write.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a+", encoding="utf-8") as f:
            _lock_held_by_thread.fh = f
            if os.name == "nt":
                import msvcrt

                f.seek(0)
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)  # 阻塞等待（内部重试约 10 秒）
                except OSError as e:
                    # 锁超时通常意味着另一进程持有写锁过久（大批量回填），
                    # 转成带说明的异常，与普通向量写失败区分开便于排查
                    raise RuntimeError(
                        f"向量写锁获取超时（其它进程持锁过久，通常为大批量回填中）: {e}"
                    ) from e
                try:
                    _lock_held_by_thread.held = True
                    yield
                finally:
                    _lock_held_by_thread.held = False
                    _lock_held_by_thread.fh = None
                    if not f.closed:
                        f.seek(0)
                        try:
                            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                        except OSError as exc:
                            logger.debug("_vector_write_lock: 忽略异常（预期降级）：%s", exc)
                            pass
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                try:
                    _lock_held_by_thread.held = True
                    yield
                finally:
                    _lock_held_by_thread.held = False
                    _lock_held_by_thread.fh = None
                    if not f.closed:
                        fcntl.flock(f.fileno(), fcntl.LOCK_UN)


_thread_write_lock = threading.Lock()


def _utc_str() -> str:
    """返回当前 UTC 时间的 ISO 字符串。"""
    return datetime.now(UTC).isoformat()


def _sql_quote(value: str) -> str:
    """对 SQL 字符串字面量做单引号转义（防止注入）。"""
    return value.replace("'", "''")


def is_lancedb_available() -> bool:
    """检测 lancedb 是否已安装。"""
    try:
        import lancedb  # noqa: F401
        return True
    except ImportError as exc:
        logger.debug("is_lancedb_available: 忽略异常（预期降级）：%s", exc)
        return False


def reset_connection() -> None:
    """丢弃缓存的 LanceDB 连接（数据重置等场景在删除目录前调用）。

    下次任何向量操作会自动重新连接（懒加载），目录被删除后重建。
    """
    global _db
    with _db_lock:
        _db = None


def _reset_storage_sync() -> None:
    """同步执行向量库存储重置：丢连接缓存 + 删除数据目录（跨进程写锁内）。"""
    with _vector_write_lock():
        # 先丢缓存连接：旧连接指向将被删除的目录（及其旧表对象/版本基线），
        # 不丢弃的话删目录后旧表对象仍尝试向已删除的路径写数据
        reset_connection()
        if settings.lancedb_dir.exists():
            # Windows：锁文件 .vector-write.lock 在待删目录内且句柄仍打开，
            # 不先关闭会让 rmtree 报 PermissionError。句柄关闭后文件锁由 OS
            # 释放；本线程仍持线程锁与重入标记，其它写入方进不来，无竞争窗口。
            release = getattr(_lock_held_by_thread, "release_for_dir_reset", None)
            if release is not None:
                release()
            shutil.rmtree(settings.lancedb_dir)


async def reset_lancedb_storage() -> None:
    """重置向量库存储：跨进程写锁内先丢连接缓存再删除数据目录。

    供「数据重置」（ai_reset）等高危流程调用。删除与向量写入共用同一把
    跨进程写锁串行化，否则删除会把正在写入的 LanceDB 数据集删成「空骨架」
    （表注册存在但 _versions/data 全空），之后所有向量操作报
    "Table exists but could not be loaded"，管理页显示「几乎全部向量缺失」
    ——历史事故根因。删除后进程内后续向量操作懒加载重建连接与空表。
    """
    await asyncio.to_thread(_reset_storage_sync)


def _connect() -> object:
    """连接 LanceDB 数据目录（懒加载并缓存连接，线程安全）。

    加锁 + 双重检查：首次从多个线程池线程并发触发时只初始化一次。
    """
    global _db
    if _db is not None:
        return _db
    with _db_lock:
        # 双重检查，避免线程池并发首屏重复连接
        if _db is not None:
            return _db
        import lancedb

        settings.lancedb_dir.mkdir(parents=True, exist_ok=True)
        _db = lancedb.connect(str(settings.lancedb_dir))
        return _db


def _table_name(kind: str) -> str:
    """返回指定类型（text/image）对应的表名。"""
    return (
        settings.lancedb_text_table if kind == "text" else settings.lancedb_image_table
    )


def _dim(kind: str) -> int:
    """返回指定类型的向量维度。"""
    return (
        settings.lancedb_text_dim if kind == "text" else settings.lancedb_image_dim
    )


class _CorruptTableError(Exception):
    """表注册存在但数据集无法加载（空骨架：_versions/data 缺失/不可读）。

    读路径（_table）捕获后按「无数据」降级返回空结果；写路径改用
    _table_for_write（须已在跨进程写锁内）触发「先备份后重建」自愈。
    """


def _schema_for(kind: str):
    """返回指定类型向量表的 pyarrow schema。"""
    import pyarrow as pa

    return pa.schema([
        pa.field("id", pa.string()),
        pa.field("inspiration_id", pa.string()),
        pa.field("vector", pa.list_(pa.float32(), _dim(kind))),
        pa.field("created_at", pa.string()),
    ])


def _create_table(db: object, kind: str, name: str) -> object:
    """按 schema 创建空表；并发首建（already exists）时回退 open_table。"""
    logger.info(f"创建 LanceDB 表: {name} (维度 {_dim(kind)})")
    try:
        return db.create_table(name, schema=_schema_for(kind))
    except Exception as e:
        # 多进程并发首建表：另一进程已抢先创建，回退 open_table 而非让写失败
        if "already exists" in str(e).lower():
            logger.warning(f"LanceDB 表已存在（并发建表），回退 open_table: {name}")
            return db.open_table(name)
        raise


def _table(kind: str) -> object:
    """打开表；不存在时按 schema 创建；**损坏（空骨架）时抛 _CorruptTableError**。

    LanceDB 表结构（两张表共用）：
        id             string    行主键（uuid）
        inspiration_id string    素材 UUID（业务唯一键）
        vector         float32[]  向量（定长，维度随表类型而定）
        created_at     string    写入时间（ISO）

    重要：本函数是锁内外双向调用的底层函数，**绝不在内部获取写锁**——
    compact 等路径在事件循环线程持锁后 await to_thread 到工作线程执行，
    工作线程若在此再取跨线程线程锁会与循环线程死锁（线程锁不可跨线程
    重入）。损坏表的「备份重建」自愈由写路径的 _table_for_write 在调用方
    已持有的写锁内完成；读路径遇到损坏按空结果降级（不建表、不破坏证据）。
    """
    db = _connect()
    name = _table_name(kind)
    try:
        tables = db.list_tables()
    except Exception as e:
        # 目录异常连表列表都读不出：按表不存在处理，交由下方 create 重建
        logger.warning(f"向量表列表读取失败，按表不存在处理 ({name}): {e}")
        tables = []
    # LanceDB 新版 list_tables() 返回 TableNames 命名元组（含 .tables 列表），
    # 旧版返回 list[str]；统一取表名列表，否则 `name in 对象` 恒为 False，
    # 导致每次都对已存在的表重复 create_table 抛「Table already exists」。
    table_names = tables.tables if hasattr(tables, "tables") else tables
    if name in table_names:
        try:
            return db.open_table(name)
        except Exception as e:
            # 数据集损坏（空骨架：表注册存在但 _versions/data 缺失/不可读）。
            # 不在此自愈（本函数可能在无锁读路径调用）：抛专用异常，由写路径
            # _table_for_write 捕获后在写锁内「先备份后重建」；读路径捕获后
            # 降级为空结果。损坏证据（目录）保留，绝不静默销毁。
            raise _CorruptTableError(
                f"向量表 {name} 数据集无法加载（疑似损坏/空骨架）: {e}"
            ) from e
    # 表不存在：创建空表
    return _create_table(db, kind, name)


def _table_for_write(kind: str) -> object:
    """写路径专用：打开表，损坏（空骨架）时在**已持有的写锁内**备份重建。

    调用约定：调用方必须已持有 _vector_write_lock（所有 sync 写函数——
    _upsert_sync / _batch_add_sync / _delete_ids_locked / _compact_sync /
    _reset_storage_sync——均在锁内调用本函数；写锁同线程可重入）。

    自愈原则：**先备份后重建，绝不静默丢弃**——历史上「空骨架」多由并发
    删除/异常中断造成，目录里可能残留可抢救的数据文件；直接 drop_table 会
    把它们一并销毁，用户看到的就是「几乎全部向量缺失」。这里把损坏目录
    改名保留（.corrupt-{表名}-{时间戳}），再建新表，日志提升为 error 并
    给出可抢救位置。备份/重建不重新取锁（调用方已持锁，且线程锁不可跨
    线程重入——见 _table docstring 的死锁说明）。
    """
    try:
        return _table(kind)
    except _CorruptTableError as e:
        logger.exception(
            f"{e} —— 先备份再重建（原数据已备份，勿再写入新表覆盖同名目录）"
        )
        name = _table_name(kind)
        _backup_corrupt_table(name)
        db = _connect()  # 损坏目录已改名，重新连接（建表基于新目录）
        return _create_table(db, kind, name)


def _backup_corrupt_table(name: str) -> None:
    """把损坏的 LanceDB 表目录改名备份（保留可抢救数据），再重置连接。

    必须在跨进程写锁内调用。备份失败（如目录已被外部删除）时回退直接
    drop_table；备份目录保留在 lancedb 目录下（.corrupt-{表名}-{时间戳}），
    由用户确认数据无需抢救后手动删除，或随数据重置一并清理。
    """
    src = settings.lancedb_dir / f"{name}.lance"  # LanceDB 表目录约定：{表名}.lance
    if not src.exists():
        # 目录本身已不存在：无需备份，直接走重建
        return
    # 先丢连接缓存：缓存连接指向将被改名的旧目录，不丢弃的话后续操作
    # 仍基于旧路径（与 _reset_storage_sync 同理）
    reset_connection()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = settings.lancedb_dir / f".corrupt-{name}-{stamp}"
    try:
        shutil.move(str(src), str(backup_path))
        logger.error(
            f"损坏向量表目录已备份到: {backup_path}（确认数据无需抢救后可手动删除）"
        )
    except Exception as e:
        logger.warning(f"损坏向量表目录备份失败（回退 drop_table 重建）: {e}")
        try:
            reset_connection()
            _connect().drop_table(name)
        except Exception as exc:
            logger.debug("_backup_corrupt_table: 忽略异常（预期降级）：%s", exc)
            pass


def _upsert_sync(kind: str, inspiration_id: str, vector: list[float]) -> bool:
    """同步执行 upsert（先删除旧行再插入），保证一个素材只有一条向量。

    写入前校验向量维度与有限性（NaN/Inf），不合法时记 warning 并返回 False，
    避免 embedding 模型切换后向固定维度 schema 写入非法向量导致静默失效。
    """
    try:
        expected_dim = _dim(kind)
        vec = [float(x) for x in vector]
        if len(vec) != expected_dim:
            logger.warning(
                f"写入向量维度不匹配 (kind={kind}, id={inspiration_id}): "
                f"期望 {expected_dim}，实际 {len(vec)}，跳过写入"
            )
            return False
        if not all(math.isfinite(x) for x in vec):
            logger.warning(
                f"写入向量包含非法值（NaN/Inf）(kind={kind}, id={inspiration_id})，跳过写入"
            )
            return False

        table = None
        with _vector_write_lock():
            # 表句柄必须在锁内打开：LanceDB 表对象持有版本基线，锁外开表会
            # 以旧版本为基线提交写操作，与并发写入互相覆盖（与 _batch_add_sync
            # 锁内开表保持一致，防止单条写入复现「955 条覆盖丢失」事故）。
            # _table_for_write：已持写锁，损坏表在此先备份再重建（同线程可重入）。
            table = _table_for_write(kind)
            try:
                table.delete(f"inspiration_id = '{_sql_quote(inspiration_id)}'")
            except Exception as exc:
                logger.debug("_upsert_sync: 忽略异常（预期降级）：%s", exc)
                pass  # 无匹配行时删除可能抛错，忽略即可
            table.add([{
                "id": uuid.uuid4().hex,
                "inspiration_id": inspiration_id,
                "vector": vec,
                "created_at": _utc_str(),
            }])
        return True
    except Exception as e:
        logger.exception(f"写入向量失败 (kind={kind}, id={inspiration_id}): {e}")
        return False


async def upsert_vector(kind: str, inspiration_id: str, vector: list[float]) -> bool:
    """写入（或覆盖）一条素材的向量。kind 为 text/image。"""
    return await asyncio.to_thread(_upsert_sync, kind, inspiration_id, vector)


def _delete_ids_locked(kind: str, inspiration_ids: list[str], chunk_size: int = 500) -> None:
    """无锁内部实现：分批删除指定素材的向量（调用方须已持有写锁）。"""
    if not inspiration_ids:
        return
    table = _table_for_write(kind)  # 调用方已持写锁：损坏表可安全自愈重建
    for i in range(0, len(inspiration_ids), chunk_size):
        chunk = inspiration_ids[i:i + chunk_size]
        clause = "inspiration_id IN (" + ", ".join(
            f"'{_sql_quote(x)}'" for x in chunk
        ) + ")"
        table.delete(clause)


def _delete_ids_sync(kind: str, inspiration_ids: list[str], chunk_size: int = 500) -> None:
    """分批删除指定素材的向量（分块避免 IN 子句过长）。

    与单条 ``_upsert_sync`` 的「先删后插」语义一致，但按块合并删除，
    避免逐条 delete 造成与逐条 add 同等的 manifest 版本膨胀。
    """
    if not inspiration_ids:
        return
    try:
        with _vector_write_lock():
            _delete_ids_locked(kind, inspiration_ids, chunk_size)
    except Exception as e:
        logger.warning(
            f"批量删除向量失败 (kind={kind}, count={len(inspiration_ids)}): {e}"
        )


def filter_writable_vectors(
    kind: str, items: list[tuple[str, list[float]]]
) -> tuple[list[tuple[str, list[float]]], list[str]]:
    """按写入侧同一套规则过滤向量，返回 (可写入项, 会被丢弃的 ID)。

    维度不符或含 NaN/Inf 的向量在实际写入时会被静默跳过。调用方若要判断
    「哪些 ID 真的写进去了」（典型场景：回填任务写完后抽查落库），必须先用
    本函数对齐口径——否则会把被跳过的 ID 也当成写入成功，抽查必然误报。
    """
    expected_dim = _dim(kind)
    valid: list[tuple[str, list[float]]] = []
    dropped: list[str] = []
    for inspiration_id, vector in items:
        vec = [float(x) for x in vector]
        if len(vec) != expected_dim or not all(math.isfinite(x) for x in vec):
            dropped.append(inspiration_id)
            continue
        valid.append((inspiration_id, vec))
    return valid, dropped


def _batch_add_sync(kind: str, items: list[tuple[str, list[float]]]) -> int:
    """同步批量写入多条向量（先删同批旧向量再单次 add，实现真 upsert）。

    单条写入时 LanceDB 每次 add 都会生成一个新 manifest，其大小随片段数增长，
    逐条写入 N 条会落盘约 O(N²) 字节（实测 1657 条图像向量膨胀到 524MB）。
    批量一次性插入全部行，只产生极少数 fragment 与 manifest，是回填场景的正确写法。

    返回:
        实际写入的行数（跳过维度不匹配或含 NaN/Inf 的非法向量）。
    """
    if not items:
        return 0
    expected_dim = _dim(kind)
    valid, dropped = filter_writable_vectors(kind, items)
    for inspiration_id in dropped:
        logger.warning(
            f"批量写入向量跳过 (kind={kind}, id={inspiration_id}): "
            f"维度与期望 {expected_dim} 不符，或含 NaN/Inf"
        )
    rows = []
    for inspiration_id, vec in valid:
        rows.append({
            "id": uuid.uuid4().hex,
            "inspiration_id": inspiration_id,
            "vector": vec,
            "created_at": _utc_str(),
        })
    if not rows:
        return 0
    try:
        with _vector_write_lock():
            table = _table_for_write(kind)  # 已持写锁：损坏表先备份再重建
            # 真 upsert：先删除同批素材的旧向量，再批量插入，保证一个素材只有一条
            # 向量（与单条 _upsert_sync 语义一致）。分块删除，避免 IN 子句过长。
            # 注意：此处调用无锁内部版，避免嵌套加锁死锁（写锁已由本函数持有）。
            _delete_ids_locked(kind, [row["inspiration_id"] for row in rows])
            table.add(rows)
        return len(rows)
    except Exception as e:
        logger.exception(f"批量写入向量失败 (kind={kind}, count={len(rows)}): {e}")
        return 0


async def batch_upsert_vectors(
    kind: str, items: list[tuple[str, list[float]]]
) -> int:
    """批量写入（或新增）多条向量。kind 为 text/image，返回实际写入行数。"""
    return await asyncio.to_thread(_batch_add_sync, kind, items)


def _search_sync(
    kind: str, query_vector: list[float], top_k: int
) -> list[dict[str, Any]]:
    """同步执行余弦相似度 TopK 检索。

    任何异常（如 LanceDB 未安装、表缺失）都记日志并返回空列表，
    避免语义搜索接口直接 500。
    """
    try:
        table = _table(kind)
        rows = table.search(query_vector).metric("cosine").limit(top_k).to_list()
        results: list[dict[str, Any]] = []
        for r in rows:
            dist = float(r.get("_distance", 1.0))
            # LanceDB cosine 距离 = 1 - 余弦相似度
            score = max(0.0, min(1.0, 1.0 - dist))
            results.append({
                "inspiration_id": str(r["inspiration_id"]),
                "score": round(score, 4),
            })
        return results
    except Exception as e:
        logger.exception(f"向量检索失败 (kind={kind}): {e}")
        return []


async def search_vectors(
    kind: str, query_vector: list[float], top_k: int
) -> list[dict[str, Any]]:
    """按余弦相似度搜索，返回 [{inspiration_id, score}] 列表（降序）。"""
    return await asyncio.to_thread(_search_sync, kind, query_vector, top_k)


def _get_vector_sync(kind: str, inspiration_id: str) -> list[float] | None:
    """同步读取指定素材的向量；不存在时返回 None。"""
    try:
        import pyarrow.compute as pc

        table = _table(kind)
        arrow_table = table.to_arrow()
        filtered = arrow_table.filter(
            pc.equal(arrow_table["inspiration_id"], inspiration_id)
        )
        if filtered.num_rows == 0:
            return None
        vec = filtered["vector"][0].as_py()
        return [float(x) for x in vec]
    except Exception as e:
        logger.exception(f"读取向量失败 (kind={kind}, id={inspiration_id}): {e}")
        return None


async def get_vector(kind: str, inspiration_id: str) -> list[float] | None:
    """读取指定素材的向量；不存在时返回 None。"""
    return await asyncio.to_thread(_get_vector_sync, kind, inspiration_id)


def _get_vectors_sync(kind: str, inspiration_ids: list[str]) -> dict[str, list[float]]:
    """同步批量读取多个素材的向量（一次表加载，避免逐条 O(N) 全表扫描）。

    训练负样本初筛器等需要「全量样本向量」的场景应使用本函数，
    逐条 ``get_vector`` 每次都会 ``to_arrow()`` 全表加载，N 条即 O(N²)。
    """
    if not inspiration_ids:
        return {}
    try:
        table = _table(kind)
        arrow_table = table.to_arrow()
        id_set = set(inspiration_ids)
        insp_col = arrow_table["inspiration_id"].to_pylist()
        vec_col = arrow_table["vector"].to_pylist()
        result: dict[str, list[float]] = {}
        for insp_id, vec in zip(insp_col, vec_col, strict=False):
            if insp_id in id_set:
                result[str(insp_id)] = [float(x) for x in vec]
        return result
    except Exception as e:
        logger.exception(f"批量读取向量失败 (kind={kind}): {e}")
        return {}


async def get_vectors_batch(
    kind: str, inspiration_ids: list[str]
) -> dict[str, list[float]]:
    """批量读取多个素材的向量；不存在或读取失败的素材不在结果中。"""
    return await asyncio.to_thread(_get_vectors_sync, kind, inspiration_ids)


def _count_sync(kind: str) -> int:
    """同步统计表中向量条数。"""
    try:
        return _table(kind).count_rows()
    except Exception as e:
        logger.exception(f"统计向量数量失败 (kind={kind}): {e}")
        return 0


async def count_vectors(kind: str) -> int:
    """统计指定表（text/image）的向量条数。"""
    return await asyncio.to_thread(_count_sync, kind)


def _list_vector_ids_sync(kind: str) -> set[str]:
    """同步读取表中全部素材 ID 集合（供回填增量判断，一次表扫描）。"""
    try:
        table = _table(kind)
        arrow_table = table.to_arrow()
        return {str(x) for x in arrow_table["inspiration_id"].to_pylist()}
    except Exception as e:
        logger.exception(f"读取向量表素材 ID 失败 (kind={kind}): {e}")
        return set()


async def list_vector_ids(kind: str) -> set[str]:
    """返回指定表中已存在向量的全部素材 ID 集合。"""
    return await asyncio.to_thread(_list_vector_ids_sync, kind)


# 文本向量公式版本标记文件（位于 lancedb 目录）。LanceDB 表只存向量不存原文，
# build_inspiration_text 公式升级（如 v2 加入正文 caption）后旧向量无法感知，
# 用该文件记录「存量文本向量是用哪个版本公式生成的」，供管理页提示重建。
_TEXT_FORMULA_MARKER = ".text-formula-version"


def get_stored_text_formula_version() -> int | None:
    """读取存量文本向量的公式版本号；标记文件缺失（从未记录/全新库）返回 None。"""
    marker = settings.lancedb_dir / _TEXT_FORMULA_MARKER
    try:
        return int(marker.read_text(encoding="utf-8").strip())
    except (OSError, ValueError) as exc:
        logger.debug("get_stored_text_formula_version: 忽略异常（预期降级）：%s", exc)
        return None


def set_stored_text_formula_version(version: int) -> None:
    """写入文本向量公式版本标记（全量文本向量重建成功后调用）。"""
    try:
        settings.lancedb_dir.mkdir(parents=True, exist_ok=True)
        (settings.lancedb_dir / _TEXT_FORMULA_MARKER).write_text(
            str(version), encoding="utf-8"
        )
    except OSError as e:
        logger.warning(f"写入文本向量公式版本标记失败: {e}")


# 图像向量公式版本标记文件（与文本向量同机制）：v2 起视频改为多帧聚合，
# 旧库没有该标记或版本号较低时，管理页提示全量重建图像向量。
_IMAGE_FORMULA_MARKER = ".image-formula-version"


def get_stored_image_formula_version() -> int | None:
    """读取存量图像向量的公式版本号；标记缺失返回 None。"""
    marker = settings.lancedb_dir / _IMAGE_FORMULA_MARKER
    try:
        return int(marker.read_text(encoding="utf-8").strip())
    except (OSError, ValueError) as exc:
        logger.debug("get_stored_image_formula_version: 忽略异常（预期降级）：%s", exc)
        return None


def set_stored_image_formula_version(version: int) -> None:
    """写入图像向量公式版本标记（全量图像向量重建成功后调用）。"""
    try:
        settings.lancedb_dir.mkdir(parents=True, exist_ok=True)
        (settings.lancedb_dir / _IMAGE_FORMULA_MARKER).write_text(
            str(version), encoding="utf-8"
        )
    except OSError as e:
        logger.warning(f"写入图像向量公式版本标记失败: {e}")


def _delete_inspiration_batch_sync(inspiration_ids: list[str]) -> None:
    """同步批量删除多个素材在两张表中的向量（素材批量删除时调用）。

    必须持有跨进程写锁：LanceDB 多进程基于旧版本并发提交会互相覆盖，
    批量删除与批量写入/单条写入必须串行化（与 _upsert_sync/_batch_add_sync
    一致），否则删掉的向量可能被旧版本「复活」或新增向量被丢弃。
    """
    if not inspiration_ids:
        return
    try:
        with _vector_write_lock():
            for kind in ("text", "image"):
                _delete_ids_locked(kind, inspiration_ids)
    except Exception as e:
        logger.warning(
            f"批量删除素材向量失败 (count={len(inspiration_ids)}): {e}"
        )


async def delete_inspiration_vectors_batch(inspiration_ids: list[str]) -> None:
    """批量删除多个素材对应的文本与图像向量（素材批量删除时调用）。

    LanceDB 未安装时静默返回（直接 return），不影响主流程。
    """
    if not is_lancedb_available():
        return
    if not inspiration_ids:
        return
    await asyncio.to_thread(_delete_inspiration_batch_sync, inspiration_ids)


async def delete_inspiration_vectors(inspiration_id: str) -> None:
    """删除素材对应的文本与图像向量（素材物理删除时调用）。"""
    await delete_inspiration_vectors_batch([inspiration_id])


async def compact_vectors() -> dict[str, bool]:
    """压缩两张向量表：合并碎片文件并清理被取代的旧版本（减少文件数）。

    背景：每次单条 upsert 都会生成新的 manifest + 数据文件，文本向量全量
    重建这类「逐条写 N 条」的操作会让目录膨胀到数千个小文件，拖慢备份与
    目录遍历。optimize(cleanup_older_than=0) 合并数据文件并清理被取代的
    旧版本文件。写入方无需感知；本函数内部加写锁。

    锁的位置（死锁规避）：写锁必须在 **to_thread 的工作线程内**获取，不能
    在事件循环线程持锁后 await to_thread——工作线程内 _table_for_write 自愈
    路径会再次取线程锁，而线程锁不可跨线程重入，循环线程持锁等待工作线程、
    工作线程阻塞等锁 → 死锁。故锁下沉到 _compact_sync 内（与其它 sync 写
    函数的「锁在 sync 层」一致），asyncio.to_thread 仅做线程派发。

    返回:
        {"text": bool, "image": bool}，True 表示该表压缩成功
    """
    from datetime import timedelta

    def _compact_sync() -> dict[str, bool]:
        stats: dict[str, bool] = {}
        # 写锁在工作线程内获取：压缩与写入/删除串行化；同线程内
        # _table_for_write 损坏自愈可重入，不跨线程取锁
        with _vector_write_lock():
            for kind in ("text", "image"):
                try:
                    table = _table_for_write(kind)
                    # optimize 合并碎片文件，cleanup_older_than=0 强制清理所有
                    # 被取代的旧版本文件（仅保留当前版本）——LanceDB 0.21+ 起
                    # 该参数并入 optimize，独立的 cleanup_old_versions 已弃用。
                    # 旧版本清理依赖 pylance（数据合并本身不需要）：缺失时回退
                    # 仅合并、不清理（不影响正确性，只保留旧版本文件）。
                    try:
                        table.optimize(cleanup_older_than=timedelta(0))
                    except ImportError:
                        logger.warning(
                            f"清理旧版本跳过 ({kind})：缺少 pylance 依赖，"
                            "请执行 pip install pylance 后重试"
                        )
                        table.optimize()
                    stats[kind] = True
                except Exception as e:
                    logger.warning(f"向量表压缩失败 ({kind}): {e}")
                    stats[kind] = False
        return stats

    return await asyncio.to_thread(_compact_sync)


def get_status() -> dict:
    """返回 LanceDB 能力状态（供 /api/search/vector/status 使用）。"""
    if not is_lancedb_available():
        return {
            "available": False,
            "dir": str(settings.lancedb_dir),
            "reason": "lancedb 未安装，请执行：pip install lancedb",
        }
    return {
        "available": True,
        "dir": str(settings.lancedb_dir),
        "tables": {
            settings.lancedb_text_table: settings.lancedb_text_dim,
            settings.lancedb_image_table: settings.lancedb_image_dim,
        },
    }
