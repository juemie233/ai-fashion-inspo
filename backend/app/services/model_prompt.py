"""AI 标签分析 Prompt 库：全局命名提示词、隐藏内容快照与模型当前绑定。

存储于运行时文件 ``backend/prompt_library.json``（不入库）：

- ``prompts``：用户可见的命名提示词模板（稳定整数 id / 名称 / 备注 / 正文 / hash / 时间）；
- ``revisions``：隐藏的不可变内容快照（首次创建、每次正文修改、旧版历史版本迁移）；
  供旧分析日志与对比弹窗按内容 hash 还原当时提示词原文，主界面不显示版本号；
- ``bindings``：模型名 → 当前绑定的提示词模板 id；未绑定则使用只读系统默认 Prompt。

旧版 ``prompt_configs.json`` / ``prompt_versions.json`` 会在首次读取时一次性迁移：
当前模型 Prompt 转成命名模板并绑定该模型，旧版本转成隐藏快照；旧文件保留不动。
"""

import asyncio
import copy
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from app.config import settings
from app.utils.time import format_utc, utcnow

logger = logging.getLogger(__name__)

# 新提示词库（运行时文件，gitignore）
_LIBRARY_FILE = Path(__file__).resolve().parent.parent.parent / "prompt_library.json"
# 旧版运行时文件：只用于迁移读取，保留以兼容已有用户数据
_PROMPT_FILE = Path(__file__).resolve().parent.parent.parent / "prompt_configs.json"
_VERSIONS_FILE = Path(__file__).resolve().parent.parent.parent / "prompt_versions.json"

# 串行化读-改-写，避免并发更新互相覆盖
_write_lock = asyncio.Lock()
# 首次懒迁移的线程锁（同进程并发调用只迁一次）
_migrate_lock = threading.Lock()

# 读缓存（按文件 mtime 失效重载）：get_model_prompt 位于 AI 分析高频路径
_cache: dict = {"mtime": None, "data": None}


class PromptLibraryError(ValueError):
    """提示词库校验/业务错误基类。"""


class PromptNotFoundError(PromptLibraryError):
    """提示词模板不存在。"""


class PromptNameConflictError(PromptLibraryError):
    """提示词名称已存在。"""


class PromptInUseError(PromptLibraryError):
    """提示词仍被模型绑定为当前提示词。"""


class PromptValidationError(PromptLibraryError):
    """提示词字段非法。"""


class PromptLibraryCorruptError(PromptLibraryError):
    """提示词库文件损坏：读取可降级，但拒绝写入以避免覆盖损坏数据。"""


def prompt_version(prompt: str) -> str:
    """计算 Prompt 的内容版本（SHA-256 前 8 位），用于追溯分析所用 Prompt。

    prompt 为空时返回空串，避免把 `sha256("")` 的假版本写入日志。
    """
    if not prompt:
        return ""
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:8]


def atomic_write_json(path: Path, data: object) -> None:
    """原子写 JSON 配置：同目录临时文件 + fsync + os.replace。

    分析进程随时会读 Prompt 库；直接 write_text 在 Windows 上可能截断/半写，
    读取侧只能静默回退默认 Prompt，导致分析口径悄悄漂移。临时文件写完后
    os.replace，读者要么看到旧完整文件、要么看到新完整文件。
    """
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception as exc:
        logger.debug("atomic_write_json: 清理临时文件前忽略异常（预期降级）：%s", exc)
        try:
            os.unlink(tmp_name)
        except OSError as cleanup_exc:
            logger.debug("atomic_write_json: 删除临时文件失败（预期降级）：%s", cleanup_exc)
        raise


def _now_iso() -> str:
    return format_utc(utcnow()) or ""


def _empty_library() -> dict[str, Any]:
    return {"version": 1, "next_id": 1, "prompts": [], "revisions": [], "bindings": {}}


def _normalize_prompt(raw: object) -> dict[str, Any] | None:
    """清洗单条提示词记录；损坏/缺 id/content 的条目丢弃。"""
    if not isinstance(raw, dict):
        return None
    raw_id = raw.get("id")
    if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0:
        return None
    content = raw.get("content")
    if not isinstance(content, str) or not content:
        return None
    name = str(raw.get("name") or "").strip()
    if not name:
        name = f"提示词 #{raw_id}"
    note = raw.get("note")
    created_at = raw.get("created_at")
    updated_at = raw.get("updated_at")
    return {
        "id": raw_id,
        "name": name,
        "note": note if isinstance(note, str) else "",
        "content": content,
        "content_hash": prompt_version(content),
        "created_at": created_at if isinstance(created_at, str) and created_at else _now_iso(),
        "updated_at": updated_at if isinstance(updated_at, str) and updated_at else _now_iso(),
    }


def _normalize_revision(raw: object) -> dict[str, Any] | None:
    """清洗隐藏内容快照；旧版本记录缺字段时尽量保留。"""
    if not isinstance(raw, dict):
        return None
    content = raw.get("content")
    if not isinstance(content, str) or not content:
        return None
    raw_pid = raw.get("prompt_id")
    prompt_id = raw_pid if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and raw_pid > 0 else None
    name = str(raw.get("name") or "").strip() or "历史提示词"
    created_at = raw.get("created_at")
    return {
        "prompt_id": prompt_id,
        "name": name,
        "content": content,
        "content_hash": prompt_version(content),
        "created_at": created_at if isinstance(created_at, str) and created_at else "",
    }


def _normalize_library(raw: object) -> dict[str, Any]:
    """把磁盘 JSON 清洗成稳定结构；损坏字段降级但不影响默认 Prompt。"""
    if not isinstance(raw, dict):
        return _empty_library()
    prompts: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    raw_prompts = raw.get("prompts")
    if isinstance(raw_prompts, list):
        for item in raw_prompts:
            normalized = _normalize_prompt(item)
            if normalized and normalized["id"] not in seen_ids:
                seen_ids.add(normalized["id"])
                prompts.append(normalized)

    revisions: list[dict[str, Any]] = []
    raw_revisions = raw.get("revisions")
    if isinstance(raw_revisions, list):
        for item in raw_revisions:
            normalized = _normalize_revision(item)
            if normalized:
                revisions.append(normalized)

    bindings: dict[str, int] = {}
    raw_bindings = raw.get("bindings")
    if isinstance(raw_bindings, dict):
        for model, prompt_id in raw_bindings.items():
            if (
                isinstance(model, str)
                and model
                and isinstance(prompt_id, int)
                and not isinstance(prompt_id, bool)
                and prompt_id in seen_ids
            ):
                bindings[model] = prompt_id

    raw_next = raw.get("next_id")
    max_id = max(seen_ids) if seen_ids else 0
    next_id = raw_next if isinstance(raw_next, int) and not isinstance(raw_next, bool) else 1
    next_id = max(next_id, max_id + 1, 1)
    return {
        "version": 1,
        "next_id": next_id,
        "prompts": prompts,
        "revisions": revisions,
        "bindings": bindings,
    }


def _read_json_dict(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.debug("_read_json_dict: 忽略异常（预期降级）：%s", exc)
        return None
    return data if isinstance(data, dict) else None


def _read_json_any(path: Path) -> Any:
    """读取旧版 JSON（兼容历史平铺 list 与常规 dict；损坏返回 None）。"""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.debug("_read_json_any: 忽略异常（预期降级）：%s", exc)
        return None


def _append_revision(
    library: dict[str, Any],
    *,
    prompt_id: int | None,
    name: str,
    content: str,
    created_at: str | None = None,
) -> None:
    """追加隐藏快照；同模板同内容不重复写。"""
    content_hash = prompt_version(content)
    for revision in library["revisions"]:
        if revision.get("content_hash") == content_hash and revision.get("prompt_id") == prompt_id:
            return
    library["revisions"].append(
        {
            "prompt_id": prompt_id,
            "name": name,
            "content": content,
            "content_hash": content_hash,
            "created_at": created_at or _now_iso(),
        }
    )


def _migrate_legacy_files() -> dict[str, Any]:
    """把旧版 prompt_configs / prompt_versions 转成提示词库结构。

    当前自定义 Prompt → 命名模板 + 模型绑定；旧版本 → 隐藏快照（不进入主列表）。
    所有数据只读不删旧文件，后续若删除新库文件可再次迁移恢复。
    """
    library = _empty_library()
    legacy_prompts = _read_json_dict(_PROMPT_FILE) or {}
    legacy_versions = _read_json_any(_VERSIONS_FILE)

    models = sorted(
        {
            str(name)
            for name in legacy_prompts
            if isinstance(name, str) and name and isinstance(legacy_prompts.get(name), str) and legacy_prompts[name]
        }
    )
    for model in models:
        content = legacy_prompts[model]
        now = _now_iso()
        prompt_id = int(library["next_id"])
        library["next_id"] = prompt_id + 1
        name = f"{model} 当前提示词"
        library["prompts"].append(
            {
                "id": prompt_id,
                "name": name,
                "note": "由旧版模型级 Prompt 迁移",
                "content": content,
                "content_hash": prompt_version(content),
                "created_at": now,
                "updated_at": now,
            }
        )
        library["bindings"][model] = prompt_id
        _append_revision(library, prompt_id=prompt_id, name=name, content=content, created_at=now)

    def _migrate_version_items(model_label: str, prompt_id: int | None, items: list) -> None:
        for item in items:
            if not isinstance(item, dict):
                continue
            content = item.get("prompt")
            if not isinstance(content, str) or not content:
                continue
            saved_at = item.get("saved_at")
            _append_revision(
                library,
                prompt_id=prompt_id,
                name=model_label,
                content=content,
                created_at=str(saved_at) if saved_at else _now_iso(),
            )

    # 旧版本历史：全部进入隐藏快照；有当前模板的模型挂到该模板，未绑定模型的仍保留。
    # 兼容早期顶层直接是 list 的平铺格式（无模型归属，按通用历史快照保存）。
    if isinstance(legacy_versions, dict):
        for model in sorted(legacy_versions):
            raw_versions = legacy_versions.get(model)
            if isinstance(raw_versions, list):
                _migrate_version_items(
                    f"{model} 历史版本",
                    library["bindings"].get(model),
                    raw_versions,
                )
    elif isinstance(legacy_versions, list):
        _migrate_version_items("旧版历史提示词", None, legacy_versions)
    return library


def _load() -> dict[str, Any]:
    """读取提示词库（按 mtime 缓存）；文件不存在时尝试迁移旧版文件。

    损坏文件降级为空库，不抛异常打断 AI 分析；同时记录 corrupt 标记，写操作
    看到该标记会拒绝覆盖原文件。返回内部缓存对象，调用方修改前必须 deepcopy。
    """
    if _LIBRARY_FILE.exists():
        try:
            mtime = _LIBRARY_FILE.stat().st_mtime
        except OSError as exc:
            logger.debug("_load: 忽略异常（预期降级）：%s", exc)
            return _cache.get("data") or _empty_library()
        if _cache.get("mtime") == mtime and _cache.get("data") is not None:
            return _cache["data"]
        corrupt = False
        try:
            raw = json.loads(_LIBRARY_FILE.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("提示词库顶层不是 JSON 对象")
        except Exception as exc:
            logger.warning(
                "提示词库文件损坏，读取降级为空库并拒绝写入以保护原文件: %s", exc
            )
            raw = {}
            corrupt = True
        data = _normalize_library(raw)
        _cache["mtime"] = mtime
        _cache["data"] = data
        _cache["corrupt"] = corrupt
        return data

    # 文件不存在：先尝试旧版迁移（加线程锁并二次检查，避免并发重复写）
    with _migrate_lock:
        if _LIBRARY_FILE.exists():
            return _load()
        migrated = _migrate_legacy_files()
        has_data = bool(migrated["prompts"] or migrated["revisions"] or migrated["bindings"])
        if has_data:
            try:
                atomic_write_json(_LIBRARY_FILE, migrated)
            except Exception as exc:
                logger.warning("提示词库迁移写盘失败（本次仅内存使用）：%s", exc)
            data = _normalize_library(migrated)
            _cache["mtime"] = None
            _cache["data"] = data
            _cache["corrupt"] = False
            return data
        _cache["mtime"] = None
        _cache["data"] = _empty_library()
        _cache["corrupt"] = False
        return _cache["data"]


def is_prompt_library_corrupt() -> bool:
    """当前提示词库文件是否损坏（损坏时读取降级，写操作被拒绝）。"""
    _load()
    return bool(_cache.get("corrupt", False))


def _ensure_writable() -> dict[str, Any]:
    """读取提示词库供写操作使用；损坏时抛错拒绝覆盖原文件。"""
    library = _load()
    if _cache.get("corrupt"):
        raise PromptLibraryCorruptError(
            "提示词库文件 backend/prompt_library.json 无法解析，已拒绝写入以避免覆盖损坏数据；"
            "请先备份并检查/修复该文件后再试"
        )
    return library


def _invalidate_cache() -> None:
    """清空读缓存：任何写入后调用，保证下一次读取拿到磁盘上的最新内容。"""
    _cache["mtime"] = None
    _cache["data"] = None
    _cache["corrupt"] = False


# 跨进程写锁：锁文件放系统临时目录并以库文件绝对路径哈希命名，避免在仓库内
# 产生运行时锁文件；Windows 用 msvcrt，POSIX 用 fcntl。API 多进程/脚本同时写
# 提示词库时串行化「读-改-写」，超时抛出中文错误而不是后写覆盖前写。
_WRITE_LOCK_TIMEOUT = 10.0


def _write_lock_path() -> Path:
    key = hashlib.sha256(str(_LIBRARY_FILE.resolve()).encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"fashion-inspo-prompt-library-{key}.lock"


def _try_acquire_file_lock(handle: Any) -> bool:
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        logger.debug("提示词库文件锁获取失败（预期降级）：%s", exc)
        return False


def _release_file_lock(handle: Any) -> None:
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError as exc:
        logger.debug("提示词库文件锁释放失败（预期降级）：%s", exc)
    finally:
        try:
            handle.close()
        except OSError as exc:
            logger.debug("提示词库文件锁句柄关闭失败（预期降级）：%s", exc)


def _open_and_lock_file() -> Any:
    path = _write_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    if os.name == "nt":
        # msvcrt.locking 需要锁定 1 个字节，空文件先补一个字节
        handle.seek(0)
        if not handle.read(1):
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
    deadline = time.monotonic() + _WRITE_LOCK_TIMEOUT
    while True:
        if _try_acquire_file_lock(handle):
            return handle
        if time.monotonic() >= deadline:
            handle.close()
            raise PromptLibraryError("提示词库正被其他进程写入，请稍后重试")
        time.sleep(0.05)


@asynccontextmanager
async def _write_guard():
    """进程内 asyncio 锁 + 跨进程文件锁，覆盖整个读-改-写临界区。"""
    async with _write_lock:
        handle = await asyncio.to_thread(_open_and_lock_file)
        try:
            yield
        finally:
            await asyncio.to_thread(_release_file_lock, handle)


async def _save(library: dict[str, Any]) -> None:
    """原子写回提示词库并清缓存（调用方必须已持有 _write_guard）。"""
    if _cache.get("corrupt"):
        raise PromptLibraryCorruptError(
            "提示词库文件 backend/prompt_library.json 无法解析，已拒绝写入以避免覆盖损坏数据；"
            "请先备份并检查/修复该文件后再试"
        )
    normalized = _normalize_library(library)

    def _write() -> None:
        atomic_write_json(_LIBRARY_FILE, normalized)

    await asyncio.to_thread(_write)
    _invalidate_cache()


def _find_prompt(library: dict[str, Any], prompt_id: int) -> dict[str, Any] | None:
    return next((item for item in library["prompts"] if item["id"] == prompt_id), None)


def _validate_name(library: dict[str, Any], name: object, *, exclude_id: int | None = None) -> str:
    if not isinstance(name, str) or not name.strip():
        raise PromptValidationError("提示词名称不能为空")
    cleaned = name.strip()
    if len(cleaned) > 100:
        raise PromptValidationError("提示词名称不能超过 100 个字符")
    folded = cleaned.casefold()
    for item in library["prompts"]:
        if item["id"] != exclude_id and item["name"].casefold() == folded:
            raise PromptNameConflictError(f"提示词名称已存在：{cleaned}")
    return cleaned


def _validate_content(content: object) -> str:
    if not isinstance(content, str) or not content.strip():
        raise PromptValidationError("提示词正文不能为空")
    if len(content) > 100_000:
        raise PromptValidationError("提示词正文不能超过 100000 个字符")
    return content


def _validate_note(note: object) -> str:
    if note is None:
        return ""
    if not isinstance(note, str):
        raise PromptValidationError("备注必须为文本")
    return note.strip()


def list_prompts() -> list[dict[str, Any]]:
    """列出全部命名提示词（按 id 升序），附当前绑定的模型列表。"""
    library = _load()
    used_by: dict[int, list[str]] = {}
    for model, prompt_id in library["bindings"].items():
        used_by.setdefault(prompt_id, []).append(model)
    result: list[dict[str, Any]] = []
    for item in sorted(library["prompts"], key=lambda record: record["id"]):
        record = copy.deepcopy(item)
        record["used_by_models"] = sorted(used_by.get(item["id"], []))
        result.append(record)
    return result


def get_prompt(prompt_id: int) -> dict[str, Any] | None:
    """按 id 读取命名提示词；不存在返回 None。"""
    library = _load()
    item = _find_prompt(library, prompt_id)
    if item is None:
        return None
    record = copy.deepcopy(item)
    record["used_by_models"] = sorted(
        model for model, pid in library["bindings"].items() if pid == prompt_id
    )
    return record


async def create_prompt(name: str, note: str = "", content: str = "") -> dict[str, Any]:
    """新建命名提示词并写入隐藏内容快照。"""
    async with _write_guard():
        library = copy.deepcopy(_ensure_writable())
        cleaned_name = _validate_name(library, name)
        cleaned_note = _validate_note(note)
        cleaned_content = _validate_content(content)
        prompt_id = int(library["next_id"])
        library["next_id"] = prompt_id + 1
        now = _now_iso()
        record = {
            "id": prompt_id,
            "name": cleaned_name,
            "note": cleaned_note,
            "content": cleaned_content,
            "content_hash": prompt_version(cleaned_content),
            "created_at": now,
            "updated_at": now,
        }
        library["prompts"].append(record)
        _append_revision(library, prompt_id=prompt_id, name=cleaned_name, content=cleaned_content, created_at=now)
        await _save(library)
        result = copy.deepcopy(record)
        result["used_by_models"] = []
        return result


async def update_prompt(
    prompt_id: int,
    *,
    name: str | None = None,
    note: str | None = None,
    content: str | None = None,
) -> dict[str, Any]:
    """修改命名提示词；正文变化时自动追加隐藏内容快照。"""
    async with _write_guard():
        library = copy.deepcopy(_ensure_writable())
        record = _find_prompt(library, prompt_id)
        if record is None:
            raise PromptNotFoundError(f"提示词 #{prompt_id} 不存在")
        changed = False
        if name is not None:
            cleaned_name = _validate_name(library, name, exclude_id=prompt_id)
            if cleaned_name != record["name"]:
                record["name"] = cleaned_name
                changed = True
        if note is not None:
            cleaned_note = _validate_note(note)
            if cleaned_note != record["note"]:
                record["note"] = cleaned_note
                changed = True
        if content is not None:
            cleaned_content = _validate_content(content)
            new_hash = prompt_version(cleaned_content)
            if new_hash != record["content_hash"]:
                record["content"] = cleaned_content
                record["content_hash"] = new_hash
                _append_revision(
                    library,
                    prompt_id=prompt_id,
                    name=record["name"],
                    content=cleaned_content,
                )
                changed = True
        if changed:
            record["updated_at"] = _now_iso()
            await _save(library)
        result = copy.deepcopy(record)
        result["used_by_models"] = sorted(
            model for model, pid in library["bindings"].items() if pid == prompt_id
        )
        return result


async def duplicate_prompt(prompt_id: int, name: str | None = None) -> dict[str, Any]:
    """复制一条提示词为新模板（正文相同也生成独立模板与快照）。

    显式传入名称时按名称唯一规则校验（重名抛 PromptNameConflictError）；未传名称
    时自动生成「原名 副本」（冲突时追加序号），并保证总长度不超过 100 字。
    """
    async with _write_guard():
        library = copy.deepcopy(_ensure_writable())
        source = _find_prompt(library, prompt_id)
        if source is None:
            raise PromptNotFoundError(f"提示词 #{prompt_id} 不存在")
        explicit_name = name.strip() if isinstance(name, str) and name.strip() else ""
        if explicit_name:
            cleaned_name = _validate_name(library, explicit_name)
        else:
            max_len = 100
            suffix = " 副本"
            base_core = source["name"]
            if len(base_core) + len(suffix) > max_len:
                base_core = base_core[: max(1, max_len - len(suffix))]
            existing_names = {item["name"].casefold() for item in library["prompts"]}
            candidate = f"{base_core}{suffix}"
            index = 2
            while candidate.casefold() in existing_names:
                num_suffix = f" 副本 {index}"
                trimmed = base_core
                if len(trimmed) + len(num_suffix) > max_len:
                    trimmed = trimmed[: max(1, max_len - len(num_suffix))]
                candidate = f"{trimmed}{num_suffix}"
                index += 1
            cleaned_name = _validate_name(library, candidate)
        new_id = int(library["next_id"])
        library["next_id"] = new_id + 1
        now = _now_iso()
        record = {
            "id": new_id,
            "name": cleaned_name,
            "note": source["note"],
            "content": source["content"],
            "content_hash": source["content_hash"],
            "created_at": now,
            "updated_at": now,
        }
        library["prompts"].append(record)
        _append_revision(library, prompt_id=new_id, name=cleaned_name, content=source["content"], created_at=now)
        await _save(library)
        result = copy.deepcopy(record)
        result["used_by_models"] = []
        return result


async def delete_prompt(prompt_id: int) -> None:
    """删除未被任何模型绑定的提示词；历史快照保留供旧日志还原。"""
    async with _write_guard():
        library = copy.deepcopy(_ensure_writable())
        record = _find_prompt(library, prompt_id)
        if record is None:
            raise PromptNotFoundError(f"提示词 #{prompt_id} 不存在")
        used_by = sorted(model for model, pid in library["bindings"].items() if pid == prompt_id)
        if used_by:
            raise PromptInUseError(
                "提示词仍被模型使用，不能删除：" + "、".join(used_by) + "；请先切换为其他提示词或系统默认"
            )
        library["prompts"] = [item for item in library["prompts"] if item["id"] != prompt_id]
        await _save(library)


async def bind_model_prompt(model_name: str, prompt_id: int | None) -> None:
    """把模型的当前提示词绑定到指定模板；None 表示回退系统默认。"""
    async with _write_guard():
        library = copy.deepcopy(_ensure_writable())
        if prompt_id is None:
            if model_name in library["bindings"]:
                del library["bindings"][model_name]
                await _save(library)
            return
        if _find_prompt(library, prompt_id) is None:
            raise PromptNotFoundError(f"提示词 #{prompt_id} 不存在")
        if library["bindings"].get(model_name) == prompt_id:
            return
        library["bindings"][model_name] = prompt_id
        await _save(library)


def get_model_prompt_binding(model_name: str) -> dict[str, Any] | None:
    """返回模型当前绑定的提示词记录（含内容）；未绑定返回 None。"""
    library = _load()
    prompt_id = library["bindings"].get(model_name)
    if prompt_id is None:
        return None
    record = _find_prompt(library, prompt_id)
    return copy.deepcopy(record) if record else None


def get_model_prompt(model_name: str) -> str:
    """返回指定模型当前生效提示词（绑定模板优先，否则系统默认）。"""
    binding = get_model_prompt_binding(model_name)
    if binding and isinstance(binding.get("content"), str) and binding["content"]:
        return binding["content"]
    return settings.ai_analysis_prompt


def is_model_prompt_custom(model_name: str) -> bool:
    """返回指定模型是否绑定了命名提示词模板（空内容等同未绑定，回退默认）。"""
    return get_model_prompt_binding(model_name) is not None


def get_all_model_prompts() -> dict[str, str]:
    """返回所有绑定了自定义提示词的模型 → 当前生效正文。"""
    library = _load()
    result: dict[str, str] = {}
    for model, prompt_id in library["bindings"].items():
        record = _find_prompt(library, prompt_id)
        if record and isinstance(record.get("content"), str) and record["content"]:
            result[model] = record["content"]
    return result


async def copy_model_prompt(source: str, destination: str) -> None:
    """把源模型当前绑定的提示词共享绑定给目标模型；源未绑定则不动目标。"""
    async with _write_guard():
        library = copy.deepcopy(_ensure_writable())
        source_id = library["bindings"].get(source)
        if source_id is None:
            return
        if library["bindings"].get(destination) == source_id:
            return
        library["bindings"][destination] = source_id
        await _save(library)


def resolve_prompt_text_by_hash(prompt_version_value: str | None) -> str | None:
    """按内容 hash 在提示词库/隐藏快照中还原当时提示词原文；找不到返回 None。"""
    if not prompt_version_value:
        return None
    library = _load()
    for item in library["prompts"]:
        if item.get("content_hash") == prompt_version_value:
            return item["content"]
    for revision in library["revisions"]:
        if revision.get("content_hash") == prompt_version_value:
            return revision["content"]
    if prompt_version(settings.ai_analysis_prompt) == prompt_version_value:
        return settings.ai_analysis_prompt
    return None


def resolve_prompt_metadata(model_name: str, prompt_text: str) -> dict[str, Any]:
    """解析一次分析实际使用的 Prompt 对应的 prompt_id / prompt_name。

    优先匹配模型当前绑定；其次匹配命名模板/隐藏快照；与系统默认一致时
    prompt_id=None、name=系统默认提示词；找不到任何归属时两者为 None。
    """
    if prompt_text == settings.ai_analysis_prompt:
        binding = get_model_prompt_binding(model_name)
        if binding and binding.get("content") == prompt_text:
            return {"prompt_id": binding["id"], "prompt_name": binding["name"]}
        return {"prompt_id": None, "prompt_name": "系统默认提示词"}
    binding = get_model_prompt_binding(model_name)
    if binding and binding.get("content") == prompt_text:
        return {"prompt_id": binding["id"], "prompt_name": binding["name"]}
    content_hash = prompt_version(prompt_text)
    library = _load()
    for item in library["prompts"]:
        if item.get("content_hash") == content_hash:
            return {"prompt_id": item["id"], "prompt_name": item["name"]}
    for revision in library["revisions"]:
        if revision.get("content_hash") == content_hash:
            raw_pid = revision.get("prompt_id")
            prompt_id = raw_pid if isinstance(raw_pid, int) and _find_prompt(library, raw_pid) else None
            return {"prompt_id": prompt_id, "prompt_name": revision.get("name") or "历史提示词"}
    return {"prompt_id": None, "prompt_name": None}


def list_prompt_options() -> list[dict[str, Any]]:
    """组合分析可选提示词（不含 0 默认项；id 为稳定模板 id）。"""
    return [
        {
            "id": item["id"],
            "name": item["name"],
            "label": item["name"],
            "note": item["note"],
            "content_hash": item["content_hash"],
            "length": len(item["content"]),
            "updated_at": item["updated_at"],
            "source": "template",
        }
        for item in list_prompts()
    ]


def prompt_label_map() -> dict[str, str]:
    """返回内容 hash → 可读提示词名称映射（当前模板优先，其次隐藏快照）。"""
    library = _load()
    labels: dict[str, str] = {}
    for item in library["prompts"]:
        labels.setdefault(item["content_hash"], item["name"])
    for revision in library["revisions"]:
        labels.setdefault(revision["content_hash"], revision.get("name") or "历史提示词")
    default_hash = prompt_version(settings.ai_analysis_prompt)
    if default_hash:
        labels.setdefault(default_hash, "系统默认提示词")
    return labels


def list_prompt_revision_texts() -> list[str]:
    """返回隐藏内容快照正文列表（供评估脚本等只读场景还原历史 Prompt）。"""
    return [
        revision["content"]
        for revision in _load()["revisions"]
        if isinstance(revision.get("content"), str) and revision["content"]
    ]
