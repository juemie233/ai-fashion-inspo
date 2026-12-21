"""向量编码模块：生成文本向量与图像向量，供语义搜索、以图搜图使用。

两条链路：
1. 文本向量：通过 Ollama /api/embeddings 使用 all-minilm 模型生成（384 维）。
2. 图像向量：优先使用本地 CLIP 模型（sentence-transformers 的 clip-ViT-B-32，
   512 维）。CLIP 依赖 torch / sentence-transformers 较重，项目默认不强制安装；
   当依赖缺失或模型未下载时，图像向量能力自动降级（返回 None / 明确的状态说明），
   不会导致其他功能崩溃。

安装方式（需用户手动执行，见 README / TODO）：
    pip install sentence-transformers
    # 首次使用时自动下载 clip-ViT-B-32 模型（约 600MB，需科学上网或离线放置）

说明：相似度计算（``cosine_similarity``）与标签兜底检索（``find_similar_images``）
已迁移至本包的 ``similarity`` 模块。
"""

import asyncio
import json
import logging
import math
import threading
import time
from pathlib import Path

import httpx

from app.config import settings
from app.models.inspiration import Inspiration

logger = logging.getLogger(__name__)

# 文本向量维度（取决于 Ollama embedding 模型）
TEXT_EMBEDDING_DIM = settings.lancedb_text_dim
# 图像向量维度（取决于 CLIP 模型）
IMAGE_EMBEDDING_DIM = settings.lancedb_image_dim

# CLIP 模型缓存与加载错误状态（模块级单例，避免重复加载）
_image_model = None
_image_model_error: str | None = None
# 加载失败的时间戳：失败被缓存，但带时效——超过 _CLIP_RETRY_AFTER_SECONDS
# 后允许重新尝试加载。否则一次临时性失败（如 CUDA 显存被其它进程占满、
# 模型文件读取抖动）会让整个进程后续所有图像向量永久失败，批量回填任务
# 整体被标记失败，用户视角即为「新素材向量几乎全部缺失」。
_image_model_error_at: float | None = None
# CLIP 模型懒加载锁：_encode_image_sync 在 asyncio.to_thread 线程池中调用，
# 并发首屏可能重复加载（模型约 600MB），加锁 + 双重检查保证只初始化一次。
_clip_model_lock = threading.Lock()
# 加载失败后的重试间隔（秒）：模型加载是重操作（约 600MB），失败后不宜
# 每次调用都重试；间隔过后才清除错误重新尝试，兼顾自愈与开销。
_CLIP_RETRY_AFTER_SECONDS = 60

# 文本向量缓存（进程内，按 query 文本缓存，避免相同文本重复调用 Ollama）。
# generate_text_embedding 为 async 函数、仅事件循环内调用，无跨线程竞争。
_text_cache: dict[str, list[float]] = {}
_TEXT_CACHE_MAX = 500

# 图像向量缓存（按图片文件路径缓存；_encode_image_sync 在线程池运行，需加锁）
_image_cache: dict[str, list[float]] = {}
_IMAGE_CACHE_MAX = 300
_image_cache_lock = threading.Lock()


def _cache_text_embedding(text: str, vec: list[float]) -> None:
    """写入文本向量缓存，超过上限时淘汰最旧条目。"""
    if len(_text_cache) >= _TEXT_CACHE_MAX:
        try:
            _text_cache.pop(next(iter(_text_cache)))
        except StopIteration as exc:
            logger.debug("_cache_text_embedding: 忽略异常（预期降级）：%s", exc)
            pass
    _text_cache[text] = list(vec)


def _image_cache_key(file_path: str) -> str:
    """图像向量缓存 key：路径 + 文件大小 + mtime_ns。

    关键帧按固定文件名（frame_001.jpg）重抽替换后路径不变但内容已变；
    只按路径缓存会把旧帧向量套到新帧上，纳入 stat 指纹即可让旧条目自然失效。
    """
    try:
        stat = Path(file_path).stat()
    except OSError as exc:
        logger.debug("读取图像缓存指纹失败（退回路径 key）: %s — %s", file_path, exc)
        return file_path
    return f"{file_path}|{stat.st_size}|{stat.st_mtime_ns}"


def _get_cached_image_embedding(file_path: str) -> list[float] | None:
    """读取图像向量缓存（命中时返回副本，避免调用方修改缓存内容）。"""
    key = _image_cache_key(file_path)
    with _image_cache_lock:
        cached = _image_cache.get(key)
        if cached is None:
            return None
        return list(cached)


def _cache_image_embedding(file_path: str, vec: list[float]) -> None:
    """写入图像向量缓存，超过上限时淘汰最旧条目。"""
    key = _image_cache_key(file_path)
    with _image_cache_lock:
        if len(_image_cache) >= _IMAGE_CACHE_MAX:
            try:
                _image_cache.pop(next(iter(_image_cache)))
            except StopIteration as exc:
                logger.debug("_cache_image_embedding: 忽略异常（预期降级）：%s", exc)
                pass
        _image_cache[key] = list(vec)


# ==================== 文本向量（Ollama all-minilm） ====================

# 文本嵌入的超时与重试：Ollama 被 VLM（质量审核 / AI 分析）或人脸任务抢占时，
# 单次嵌入请求可能整体卡住——2026-09-27 实测连续 27 分钟内每条都卡满 30 秒才超时，
# 期间文本向量被静默跳过（只计 text_skipped），任务照样报成功。
# 正常响应约 0.15 秒、冷加载模型约 3 秒，15 秒已是 100 倍余量；2 次尝试加 1.5 秒
# 退避，最坏约 31 秒/条，与旧行为（单次 30 秒超时后放弃）持平，但瞬时抖动可自愈。
# 取舍（2026-09-27 审查确认保留）：超长卡顿场景下，旧的 30 秒单次可能成功、这里会
# 判失败——但失败已不再静默（计入 text_failed、重新登记待回填、全失败则任务失败），
# 属安全失败。若日志里出现 text_failed 尖峰，第一动作是把这里调回 20~30 秒。
_TEXT_TIMEOUT_S = 15.0
_TEXT_ATTEMPTS = 2
_TEXT_RETRY_BACKOFF_S = 1.5

# 「Ollama 连接不可达」熔断（2026-11-02 卡死事故复盘）：
# 现场 Ollama 未启动，6 个素材在「每条文本 × 多档截断 × 2 次尝试」上耗了数分钟，
# 期间 worker 单并发槽位被占死，后续出图任务一直排队。连接类异常（拒绝连接/连接
# 超时）不是几秒内能自愈的瞬时抖动，因此：**判一次即熔断**，期间的后续嵌入直接
# 返回 None（计入 text_failed，由任务收尾统一登记），不再逐条等超时。
#
# 2026-11-03 评审 P2-2：原实现固定 60s、且只认 ConnectError/ConnectTimeout；
# 现在时长走 `OLLAMA_EMBED_DOWN_COOLDOWN_SECONDS`（默认 30s），读超时/协议错误
# 也触发（用 1/3 时长，因为模型加载慢/服务端重启可能较快恢复），成功响应仍立即解除。
_OLLAMA_READ_TIMEOUT_COOLDOWN_RATIO = 1.0 / 3.0
_ollama_down_until = 0.0


def _ollama_cooldown_seconds() -> float:
    return max(1.0, float(settings.ollama_embed_down_cooldown_seconds or 30.0))


def _mark_ollama_unreachable(*, read_timeout: bool = False) -> float:
    """记录 Ollama 连接不可达，进入冷却；返回本次冷却秒数。"""
    global _ollama_down_until
    seconds = _ollama_cooldown_seconds()
    if read_timeout:
        seconds = max(5.0, seconds * _OLLAMA_READ_TIMEOUT_COOLDOWN_RATIO)
    _ollama_down_until = time.monotonic() + seconds
    return seconds


def _ollama_in_cooldown() -> bool:
    """Ollama 是否处于「刚判定不可达」的冷却窗口。"""
    return time.monotonic() < _ollama_down_until


def ollama_unreachable_recent() -> bool:
    """对外只读查询：最近是否因连接类错误进入冷却（向量回填日志区分原因用）。"""
    return _ollama_in_cooldown()


def reset_ollama_cooldown() -> None:
    """清除熔断状态（Ollama 恢复/测试隔离用）。"""
    global _ollama_down_until
    _ollama_down_until = 0.0


async def generate_text_embedding(text: str) -> list[float] | None:
    """通过 Ollama embedding 模型生成文本向量（带进程内缓存）。

    Ollama 的 all-minilm 等模型有 context 上限，超长文本会返回 HTTP 500
    （"the input length exceeds the context length"），导致「文本太长 →
    嵌入失败 → 向量永久缺失」。本函数按 1024/512/256 字符逐级截断重试，
    保证长文本素材也能得到向量（语义损失可接受，优于直接缺失）。

    瞬时故障（请求异常 / 5xx / 429）按 :data:`_TEXT_ATTEMPTS` 次重试，全部失败
    才返回 None——调用方据此区分「无文本可嵌入」与「编码失败」，不能把后者当
    前者静默跳过（否则任务报成功、文本向量却缺了一片）。

    参数:
        text: 待嵌入的文本

    返回:
        向量列表；Ollama 未启动、模型缺失、请求超时或调用失败时返回 None
    """
    text = (text or "").strip()
    if not text:
        return None
    cached = _text_cache.get(text)
    if cached is not None:
        return list(cached)
    if _ollama_in_cooldown():
        # 刚判定 Ollama 连不上（连接错误/读超时）：直接失败，别让每条文本都等一次超时
        logger.debug("Ollama 连接不可达（熔断冷却中），跳过文本嵌入: %s", text[:50])
        return None
    # 逐级截断重试：None=全文，超长报 context 错误时依次减半
    # 中文标签串的 token 密度远高于英文：256 字符仍可能超过 all-minilm 的
    # context（实测 283~370 字的标签串在 256 档仍返回 500）；补 128/64 两档
    # 兜底，宁可有损截断也不能让整条素材永久没有文本向量。
    for limit in (None, 1024, 512, 256, 128, 64):
        payload = text if limit is None else text[:limit]
        for attempt in range(1, _TEXT_ATTEMPTS + 1):
            try:
                async with httpx.AsyncClient(timeout=_TEXT_TIMEOUT_S) as client:
                    resp = await client.post(
                        f"{settings.ollama_base_url}/api/embeddings",
                        json={
                            "model": settings.ollama_embedding_model,
                            "prompt": payload,
                        },
                    )
            except Exception as e:
                # httpx 超时异常的 str() 是空串，必须带上类型名——否则日志里
                # 只剩「生成文本向量失败: 」，2026-09-27 那 27 分钟的故障就是
                # 因为这行空日志而难以定位。
                detail = f"{type(e).__name__}: {e or '无详情'}"
                if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
                    # Ollama 没启动 / 端口不通：不是秒级自愈的抖动，判一次即熔断，
                    # 不再重试（重试只会让每条文本再等一次超时，白白占住任务槽位）
                    seconds = _mark_ollama_unreachable()
                    logger.warning(
                        "Ollama 连接不可达（%s），熔断 %ss：后续文本嵌入直接失败",
                        detail,
                        int(seconds),
                    )
                    return None
                if isinstance(e, (httpx.ReadTimeout, httpx.RemoteProtocolError)):
                    # 2026-11-03 评审 P2-2：读超时/协议错误同样进入冷却（更短），
                    # 避免每条文本反复等 15s；成功响应会立即解除。
                    seconds = _mark_ollama_unreachable(read_timeout=True)
                    logger.warning(
                        "Ollama 响应超时/协议异常（%s），短暂熔断 %ss：后续文本嵌入先快速失败",
                        detail,
                        int(seconds),
                    )
                    return None
                if attempt < _TEXT_ATTEMPTS:
                    logger.warning(
                        f"文本嵌入请求异常（{detail}），{_TEXT_RETRY_BACKOFF_S}s 后重试: "
                        f"{payload[:50]}"
                    )
                    await asyncio.sleep(_TEXT_RETRY_BACKOFF_S)
                    continue
                logger.exception(
                    f"生成文本向量失败（已尝试 {_TEXT_ATTEMPTS} 次）: {detail}"
                )
                return None
            if resp.status_code == 200:
                reset_ollama_cooldown()  # 成功响应说明 Ollama 已恢复
                embedding = resp.json().get("embedding")
                if not embedding:
                    logger.warning(f"文本嵌入返回空结果: {payload[:50]}")
                    return None
                result = list(embedding)
                _cache_text_embedding(text, result)
                if limit is not None:
                    # 只记一次「实际用了哪个档位」，避免每档重复刷同一条事实
                    logger.info(
                        "文本嵌入截断至 %s 字符（原文 %s 字符）",
                        limit,
                        len(text),
                    )
                return result
            body = resp.text or ""
            if "context length" in body.lower():
                # 历史文案 bug：第一档 limit=None 会打出「截断到 None 字符」，且每档
                # 重复 4 次（2026-11-02 扫描 P2-2）。改为成功时只记一次实际档位，
                # 见上面 limit is not None 的分支。
                break  # 跳出尝试循环，换下一个更短的截断档
            if resp.status_code >= 500 or resp.status_code == 429:
                if attempt < _TEXT_ATTEMPTS:
                    logger.warning(
                        f"文本嵌入服务端错误 (HTTP {resp.status_code})，"
                        f"{_TEXT_RETRY_BACKOFF_S}s 后重试"
                    )
                    await asyncio.sleep(_TEXT_RETRY_BACKOFF_S)
                    continue
            logger.error(f"文本嵌入模型失败 (HTTP {resp.status_code}): {body[:200]}")
            return None
    return None


async def probe_text_embedding(timeout: float = 5.0) -> bool:
    """真实探测 Ollama 文本嵌入链路是否可用。

    仅检查 ``/api/version`` 只能回答「Ollama 进程在跑」，无法发现嵌入模型未安装、
    模型加载卡死或被 VLM 任务长时间抢占：此时 worker 若据此每分钟创建回填重试
    任务，会形成「失败 → 重新登记 → 建任务 → 再失败」的无限循环。本函数发一条
    最小嵌入请求验证模型可实际响应，探测失败时不改熔断状态（由后续执行器按原
    规则处理），避免在 worker 主循环里产生额外副作用。
    """
    if _ollama_in_cooldown():
        return False
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                f"{settings.ollama_base_url}/api/embeddings",
                json={
                    "model": settings.ollama_embedding_model,
                    "prompt": "ping",
                },
            )
    except Exception as exc:
        logger.debug("Ollama 嵌入探测失败：%s: %s", type(exc).__name__, exc)
        return False
    if resp.status_code != 200:
        logger.debug(
            "Ollama 嵌入探测返回 HTTP %s：%s",
            resp.status_code,
            (resp.text or "")[:200],
        )
        return False
    try:
        embedding = resp.json().get("embedding")
    except Exception as exc:
        logger.debug("Ollama 嵌入探测响应解析失败：%s", exc)
        return False
    if not embedding:
        logger.debug("Ollama 嵌入探测返回空向量")
        return False
    reset_ollama_cooldown()
    return True


def get_text_embedding_status() -> dict:
    """返回文本向量能力状态（供 /api/search/vector/status 使用）。"""
    return {
        "model": settings.ollama_embedding_model,
        "dim": TEXT_EMBEDDING_DIM,
        "note": "使用 Ollama /api/embeddings 生成文本向量，需已安装 all-minilm 模型",
    }


# ==================== 图像向量（CLIP） ====================


def _check_clip_dependency() -> str | None:
    """检测 CLIP 依赖是否可用，返回错误原因（可用时返回 None）。"""
    try:
        import torch  # noqa: F401
        import sentence_transformers  # noqa: F401
        return None
    except ImportError as e:
        logger.debug("_check_clip_dependency: 忽略异常（预期降级）：%s", e)
        return (
            "图像向量不可用：缺少 CLIP 依赖（sentence-transformers / torch）。"
            f"请手动安装：pip install sentence-transformers。({e})"
        )


def get_image_embedding_status() -> dict:
    """返回图像向量能力状态（CLIP 是否可用，供前端提示与 /vector/status 使用）。"""
    reason = _check_clip_dependency()
    available = reason is None
    return {
        "available": available,
        "model": settings.clip_model_name,
        "dim": IMAGE_EMBEDDING_DIM,
        "reason": reason or "图像向量可用（CLIP 已安装）",
    }


def _load_clip_model() -> object | None:
    """懒加载 CLIP 模型（仅在调用图像向量时加载一次，线程安全）。

    返回:
        模型对象；依赖缺失或加载失败时返回 None（并记录错误原因）。
        失败为「带时效缓存」：超过 _CLIP_RETRY_AFTER_SECONDS 后清除错误
        重新尝试，临时性故障（CUDA 显存被占等）可自动恢复，而非永久降级。
    """
    global _image_model, _image_model_error, _image_model_error_at
    if _image_model is not None:
        return _image_model
    if _image_model_error is not None:
        if _image_model_error_at is None or time.monotonic() - _image_model_error_at < _CLIP_RETRY_AFTER_SECONDS:
            return None
        # 重试窗口已过：清除错误，本调用重新尝试加载
        _image_model_error = None
        _image_model_error_at = None

    with _clip_model_lock:
        # 双重检查：避免线程池并发首屏重复加载（CLIP 模型约 600MB）
        if _image_model is not None:
            return _image_model
        if _image_model_error is not None and (
            _image_model_error_at is None or time.monotonic() - _image_model_error_at < _CLIP_RETRY_AFTER_SECONDS
        ):
            return None
        if _image_model_error is not None:
            # 另一线程刚清除但尚未成功：本次直接尝试（不提前返回）
            _image_model_error = None
            _image_model_error_at = None

        reason = _check_clip_dependency()
        if reason:
            _image_model_error = reason
            _image_model_error_at = time.monotonic()
            logger.warning(reason)
            return None

        try:
            from sentence_transformers import SentenceTransformer

            # local_files_only=True：仅从本地缓存加载，禁止联网检查/下载。
            # 默认行为会向 huggingface 发 HEAD 请求校验版本，无网络时按重试
            # 退避阻塞数分钟，导致详情页「相似推荐」请求卡死。本地已缓存时直接
            # 加载（毫秒级），未缓存时快速失败并降级到标签匹配兜底。
            logger.info(f"正在加载 CLIP 图像模型: {settings.clip_model_name}")
            # device="cuda"：CLIP 图像编码走 GPU（RTX 5060 Ti，CUDA 13.2）。
            # 显式指定避免默认回落到 CPU；若 CUDA 不可用则加载失败，交由下方
            # except 记录错误并降级到标签匹配兜底，不影响其他功能。
            _image_model = SentenceTransformer(
                settings.clip_model_name, local_files_only=True, device="cuda"
            )
            return _image_model
        except Exception as e:
            _image_model_error = (
                f"图像向量不可用：CLIP 模型未下载或加载失败（本地无缓存）。"
                f"请先离线放置或联网下载模型 {settings.clip_model_name}。({e})"
            )
            _image_model_error_at = time.monotonic()
            logger.exception(_image_model_error)
            return None


def _encode_image_sync(file_path: str | None, image_bytes: bytes | None) -> list[float] | None:
    """同步执行图像向量编码（CPU 密集，调用方需放入线程池）。

    参数:
        file_path: 图片文件绝对路径（与 image_bytes 二选一）
        image_bytes: 图片原始字节（与 file_path 二选一）

    返回:
        512 维向量列表；失败返回 None
    """
    # 仅文件路径输入时可走缓存（按路径缓存，避免重复编码）
    if file_path is not None and image_bytes is None:
        cached = _get_cached_image_embedding(file_path)
        if cached is not None:
            return cached

    model = _load_clip_model()
    if model is None:
        return None

    try:
        from PIL import Image

        if image_bytes is not None:
            from io import BytesIO

            img = Image.open(BytesIO(image_bytes))
        else:
            if not file_path or not Path(file_path).exists():
                logger.warning(f"图片不存在，无法生成图像向量: {file_path}")
                return None
            img = Image.open(file_path)

        if img.mode != "RGB":
            img = img.convert("RGB")

        embedding = model.encode(img)
        result = [float(x) for x in embedding.tolist()]
        if file_path is not None and image_bytes is None:
            _cache_image_embedding(file_path, result)
        return result
    except Exception as e:
        logger.exception(f"生成图像向量失败: {type(e).__name__}: {e or '无详情'}")
        return None


async def generate_image_embedding(
    file_path: str | None = None, image_bytes: bytes | None = None
) -> list[float] | None:
    """为图片生成 CLIP 图像向量（自动降级）。

    参数:
        file_path: 图片文件绝对路径（与 image_bytes 二选一）
        image_bytes: 图片原始字节（与 file_path 二选一）

    返回:
        512 维向量列表；CLIP 依赖缺失、模型未下载或图片无效时返回 None
    """
    if file_path is None and image_bytes is None:
        return None
    return await asyncio.to_thread(_encode_image_sync, file_path, image_bytes)


def aggregate_image_embeddings(
    vectors: list[list[float] | None],
) -> list[float] | None:
    """聚合多帧图像向量：过滤无效项后求均值并做 L2 归一化。

    单帧/全部同向时等价于原向量；跨帧穿搭的视频用多帧质心作为视频级视觉向量，
    比只看首帧更能覆盖换装与后段镜头。全部无效或零向量返回 None。
    """
    valid: list[list[float]] = []
    for vec in vectors:
        if not isinstance(vec, list) or not vec:
            continue
        try:
            floats = [float(x) for x in vec]
        except (TypeError, ValueError) as exc:
            logger.debug("跳过非法图像向量（聚合忽略）: %s", exc)
            continue
        if all(math.isfinite(x) for x in floats):
            valid.append(floats)
    if not valid:
        return None
    dim = len(valid[0])
    same_dim = [vec for vec in valid if len(vec) == dim]
    if not same_dim:
        return None
    if len(same_dim) == 1:
        return same_dim[0]
    sums = [0.0] * dim
    for vec in same_dim:
        for i, value in enumerate(vec):
            sums[i] += value
    mean = [value / len(same_dim) for value in sums]
    norm = math.sqrt(sum(value * value for value in mean))
    if norm <= 0 or not math.isfinite(norm):
        return None
    return [value / norm for value in mean]


async def generate_image_embedding_aggregate(
    file_paths: list[str],
) -> list[float] | None:
    """为同一素材的多帧图像生成聚合向量（单帧走原路径，多帧均值+归一化）。"""
    paths = [path for path in file_paths if path]
    if not paths:
        return None
    if len(paths) == 1:
        return await generate_image_embedding(file_path=paths[0])
    vectors = await generate_image_embeddings(paths)
    return aggregate_image_embeddings(vectors)


async def generate_image_embeddings(file_paths: list[str]) -> list[list[float] | None]:
    """批量生成图像向量：一次 CLIP 前向处理多张图。

    为什么要批量：CLIP 在单卡上逐张 encode（batch=1）时 GPU 大部分时间在等数据
    搬运，向量回填这类「同一批素材一起编码」的场景批量做能快数倍；sentence-transformers
    的 encode 内部按 batch_size 组批（默认 32，≥ 调用方的窗口大小），因此这里把整窗
    一次性交给它即可，无需自己拼 tensor。

    参数:
        file_paths: 图片文件绝对路径列表

    返回:
        与入参**等长**的列表，逐槽位对应；某项为 None 表示该素材编码失败
        （图片缺失/损坏、CLIP 不可用、显存不足等），不影响同批其它素材。
    """
    if not file_paths:
        return []
    return await asyncio.to_thread(_encode_images_sync, file_paths)


def _encode_images_sync(file_paths: list[str]) -> list[list[float] | None]:
    """同步批量编码（CPU/GPU 密集，由调用方放入线程池）。

    先逐条查缓存，未命中的一次性交给 CLIP；整批 encode 抛错（如显存不足）时回落到
    逐张编码，避免一张坏图或一次 OOM 拖垮整个窗口。
    """
    results: list[list[float] | None] = [None] * len(file_paths)
    misses: list[tuple[int, str]] = []
    for idx, path in enumerate(file_paths):
        cached = _get_cached_image_embedding(path)
        if cached is not None:
            results[idx] = cached
        else:
            misses.append((idx, path))
    if not misses:
        return results

    model = _load_clip_model()
    if model is None:
        return results

    from PIL import Image

    images: list[object] = []
    idxs: list[int] = []
    for idx, path in misses:
        try:
            if not Path(path).exists():
                logger.warning(f"图片不存在，无法生成图像向量: {path}")
                continue
            img = Image.open(path)
            if img.mode != "RGB":
                img = img.convert("RGB")
            images.append(img)
            idxs.append(idx)
        except Exception as e:
            logger.exception(f"读取图片失败，跳过该素材: {path} ({type(e).__name__}: {e})")

    if not images:
        return results

    rows: list[object] = []
    try:
        rows = list(model.encode(images))
    except Exception as e:
        logger.warning(
            f"批量图像编码失败（{type(e).__name__}: {e or '无详情'}），"
            f"回落到逐张编码 {len(images)} 张"
        )
        for img in images:
            try:
                rows.append(model.encode(img))
            except Exception as e2:
                logger.exception(f"逐张图像编码失败: {type(e2).__name__}: {e2 or '无详情'}")
                rows.append(None)

    # 批量编码返回行数理论上与 images 等长；万一不齐（ST 内部异常丢弃），剩下的槽位
    # 保持 None = 该素材图像向量失败，由调用方按条计入失败，不让整批崩掉。
    for idx, embedding in zip(idxs, rows, strict=False):
        if embedding is None:
            continue
        vec = [float(x) for x in embedding.tolist()]
        results[idx] = vec
        _cache_image_embedding(file_paths[idx], vec)
    return results


# ==================== 工具函数 ====================

# 文本向量内容公式版本：build_inspiration_text 的拼接公式变更时递增。
# LanceDB 中只存向量不存原文，无法感知「向量是用旧公式算的」；版本号写入
# lancedb 目录的标记文件（见 store.get_stored_text_formula_version），
# 管理页据此提示「文本向量已过期，建议重建」。
TEXT_EMBEDDING_FORMULA_VERSION = 2  # v2: 正文 caption 参与嵌入
# 图像向量内容公式版本：v2 起视频不再只编码首帧，而是均匀采样多帧后均值+L2 归一化聚合。
# 与文本向量同理，LanceDB 只存向量不存原文，需要标记文件提示存量视频向量需要全量重建。
IMAGE_EMBEDDING_FORMULA_VERSION = 2

# caption 参与嵌入的最大长度（正文本身有语义价值，但过长会稀释标签信号，
# 且 Ollama 嵌入有 context 上限——generate_text_embedding 内部还有截断重试兜底）
_CAPTION_MAX_CHARS = 500


def get_text_formula_version() -> int:
    """返回当前文本向量内容公式版本号。"""
    return TEXT_EMBEDDING_FORMULA_VERSION


def get_image_formula_version() -> int:
    """返回当前图像向量内容公式版本号（视频多帧聚合口径）。"""
    return IMAGE_EMBEDDING_FORMULA_VERSION


def build_inspiration_text(inspiration: Inspiration) -> str:
    """为素材构建语义搜索用文本（标签名 + 主色调 + 作者 + 正文 caption）。

    正文 caption（笔记描述）是标签之外的重要语义来源——用户常按描述词
    （如「白色亚麻衬衫」「通勤穿搭」）搜索，而标签未必覆盖这些词。
    caption 过长时截断，避免稀释标签信号。

    返回:
        拼接后的文本，无内容时返回空字符串
    """
    parts: list[str] = [t.tag.name for t in inspiration.tags]

    if inspiration.dominant_colors:
        try:
            colors = json.loads(inspiration.dominant_colors)
            if isinstance(colors, list):
                parts.extend([f"颜色 {c}" for c in colors if isinstance(c, str)])
        except Exception as exc:
            logger.debug("build_inspiration_text: 忽略异常（预期降级）：%s", exc)
            pass

    if inspiration.source_author:
        parts.append(inspiration.source_author)

    text = "、".join(parts)

    caption = (inspiration.caption or "").strip()
    if caption:
        if len(caption) > _CAPTION_MAX_CHARS:
            caption = caption[:_CAPTION_MAX_CHARS]
        text = f"{text}\n{caption}" if text else caption

    return text
