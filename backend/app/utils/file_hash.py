"""文件哈希工具：MD5 计算与哈希分组，用于重复检测与智能去重。

被 admin 路由（重复预览）与任务队列（去重执行）共用，
避免在两处重复实现 MD5 扫描逻辑。
"""

import hashlib
from pathlib import Path
import logging

logger = logging.getLogger(__name__)


def _digest(path: Path, factory: callable) -> str | None:
    """分块读取文件并计算指定算法的摘要；文件不可读时返回 None。"""
    try:
        h = factory()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception as exc:
        logger.debug("_digest: 忽略异常（预期降级）：%s", exc)
        return None


def file_hash(path: Path) -> str | None:
    """计算文件的 MD5 哈希，用于后台全库重复检测。"""
    return _digest(path, hashlib.md5)


def file_sha256(path: Path) -> str | None:
    """计算文件的 SHA-256 哈希，用于上传前/入库时内容去重。

    与 file_hash（MD5）并存：MD5 用于后台全库去重，SHA-256 用于上传去重，
    后者与前端 Web Crypto 的原生 SHA-256 保持一致，避免引入额外依赖。
    """
    return _digest(path, hashlib.sha256)


def build_hash_map(
    db_records: list[tuple],
    storage_root: Path,
    include_meta: bool = False,
) -> dict[str, list[dict]]:
    """根据数据库记录构建「文件哈希 → 文件列表」映射。

    参数:
        db_records: 查询结果行，首列为素材 ID，第二列为 file_path
            （include_meta=True 时后续依次为 thumbnail_path、is_favorite、created_at、
            source_url）
        storage_root: 存储根目录
        include_meta: 是否附带缩略图路径、收藏、创建时间等元数据

    返回:
        {hash: [{id, file_path, size_bytes, ...}]}
    """
    hash_map: dict[str, list[dict]] = {}
    for row in db_records:
        rid = row[0]
        fpath = row[1]
        if not fpath:
            continue
        full = storage_root / fpath
        if not full.exists():
            continue
        fhash = file_hash(full)
        if fhash is None:
            continue
        entry: dict = {
            "id": rid,
            "file_path": fpath,
            "size_bytes": full.stat().st_size,
        }
        if include_meta and len(row) >= 5:
            entry["thumbnail_path"] = row[2]
            entry["is_favorite"] = row[3]
            entry["created_at"] = row[4]
            if len(row) >= 6:
                # 去重时用于「优先保留能点回原帖的那条」（见 _score_groups）
                entry["source_url"] = row[5]
        hash_map.setdefault(fhash, []).append(entry)
    return hash_map


def build_hash_map_prefer_content_hash(
    db_records: list[tuple],
    storage_root: Path,
) -> dict[str, list[dict]]:
    """优先用数据库 ``content_hash`` 构建「哈希 → 文件列表」映射（重复检测快路径）。

    为什么单独写：
    - ``build_hash_map`` 会逐文件重新读取并计算 MD5，3.8 万张素材/数十 GB 时
      请求会超过前端 30 秒超时（实测 90 秒仍未完成）；
    - ``inspirations.content_hash`` 是入库时已算好的 SHA-256，完全相同内容分组
      与 MD5 等价，只需对文件做一次 ``stat``（3.8 万条约 0.9 秒）；
    - 少数历史行缺少 ``content_hash`` 时才回退 ``file_hash`` 读文件，保持兼容。
    - 文件缺失/不可读的行仍跳过，与 ``build_hash_map`` 口径一致。

    参数:
        db_records: 查询结果行，依次为 ``(id, file_path, content_hash)``。
        storage_root: 存储根目录。

    返回:
        ``{hash: [{id, file_path, size_bytes}]}``；hash 优先为 SHA-256，回退行为 MD5。
    """
    hash_map: dict[str, list[dict]] = {}
    for row in db_records:
        rid = row[0]
        fpath = row[1]
        content_hash = row[2] if len(row) > 2 else None
        if not fpath:
            continue
        full = storage_root / fpath
        try:
            size_bytes = full.stat().st_size
        except OSError as exc:
            # 文件缺失/不可访问：与 build_hash_map 的 exists() 跳过口径一致
            logger.debug("build_hash_map_prefer_content_hash: 忽略异常（预期降级）：%s", exc)
            continue
        if content_hash:
            fhash = content_hash
        else:
            fhash = file_hash(full)
            if fhash is None:
                continue
        hash_map.setdefault(fhash, []).append(
            {"id": rid, "file_path": fpath, "size_bytes": size_bytes}
        )
    return hash_map
