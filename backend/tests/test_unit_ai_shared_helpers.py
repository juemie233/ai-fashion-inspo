"""`routers/ai_shared.py` 辅助函数测试。

- `_update_env_file`：新增键 / 覆盖已有键，且不动其它配置。用 monkeypatch 把
  `Path` 指到临时目录，**绝不写真实 backend/.env**；
- `_format_size`：0 / 字节 / KB / MB / GB / TB 的换算边界；
- 可用模型口径（2026-12-15 参数调优重构）：Ollama `/api/tags` 查询与错误分类日志、
  `normalize_model_name`、`collect_available_models` 并集/排除嵌入模型/排序/离线降级、
  `resolve_model` 校验（缺省 active、已知模型免网络、未知 404）。
"""

import logging

import httpx
import pytest
from fastapi import HTTPException

from app.config import settings
from app.routers import ai_shared


async def test_update_env_file_creates_and_replaces_keys(tmp_path, monkeypatch):
    """覆盖已有键 + 追加新键，且保留其它行。"""
    # _update_env_file 内部用 Path(__file__).parent.parent.parent / ".env"；
    # 替换 Path 返回 tmp/a/b/c，让三级 parent 恰好落到 tmp_path，从而只写临时文件。
    fake_base = tmp_path / "a" / "b" / "c"
    monkeypatch.setattr(ai_shared, "Path", lambda _file: fake_base)
    env_path = tmp_path / ".env"
    env_path.write_text("EXISTING=1\nOTHER=keep\n", encoding="utf-8")

    await ai_shared._update_env_file({"EXISTING": "2", "NEW_KEY": "值"})

    content = env_path.read_text(encoding="utf-8")
    assert "EXISTING=2" in content
    assert content.count("EXISTING=") == 1
    assert "OTHER=keep" in content
    assert "NEW_KEY=值" in content


async def test_update_env_file_from_empty(tmp_path, monkeypatch):
    """文件不存在时从零创建。"""
    fake_base = tmp_path / "a" / "b" / "c"
    monkeypatch.setattr(ai_shared, "Path", lambda _file: fake_base)

    await ai_shared._update_env_file({"ONLY": "x"})

    assert (tmp_path / ".env").read_text(encoding="utf-8") == "ONLY=x\n"


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        (0, "0 B"),
        (512, "512.0 B"),
        (1024, "1.0 KB"),
        (1536, "1.5 KB"),
        (1024 * 1024, "1.0 MB"),
        (1024**3, "1.0 GB"),
        (1024**4, "1.0 TB"),
        (1024**5, "1024.0 TB"),  # 超出单位表后按最大单位继续放大（既有行为）
    ],
)
def test_format_size(size, expected):
    assert ai_shared._format_size(size) == expected


# ═══════════════════════════════════════════════════════════════
#  可用模型：Ollama 查询、并集、校验
# ═══════════════════════════════════════════════════════════════


class _TagsResponse:
    """httpx.Response 的最小替身（/api/tags 用）。"""

    def __init__(self, status_code: int = 200, payload: dict | None = None) -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("GET", "http://ollama.local/api/tags")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("boom", request=request, response=response)

    def json(self) -> dict:
        return self._payload


class _TagsClient:
    """httpx.AsyncClient 替身：记录构造参数，按类属性返回成功/异常。"""

    status_code = 200
    payload: dict = {"models": []}
    exc: Exception | None = None
    calls: list[dict] = []

    def __init__(self, **kwargs) -> None:
        type(self).calls.append(kwargs)

    async def __aenter__(self) -> "_TagsClient":
        return self

    async def __aexit__(self, *_args) -> bool:
        return False

    async def get(self, url: str) -> _TagsResponse:
        type(self).calls.append({"url": url})
        if type(self).exc is not None:
            raise type(self).exc
        return _TagsResponse(type(self).status_code, type(self).payload)


@pytest.fixture
def tags_client(monkeypatch):
    """替换 ai_shared 的 httpx.AsyncClient 并重置类级状态。"""
    _TagsClient.status_code = 200
    _TagsClient.payload = {"models": []}
    _TagsClient.exc = None
    _TagsClient.calls = []
    monkeypatch.setattr(ai_shared.httpx, "AsyncClient", _TagsClient)
    return _TagsClient


def test_normalize_model_name():
    """无 tag 补 :latest，已有 tag 原样保留（与模型管理页同口径）。"""
    assert ai_shared.normalize_model_name("all-minilm") == "all-minilm:latest"
    assert ai_shared.normalize_model_name("qwen3-vl:8b-instruct") == "qwen3-vl:8b-instruct"
    assert ai_shared.normalize_model_name("") == ""


async def test_fetch_installed_models_success_and_timeout(tags_client):
    """成功时过滤非法条目；HTTP 超时使用 5 秒并返回离线结果。"""
    tags_client.payload = {
        "models": [
            {"name": "qwen3-vl:8b-instruct"},
            {"name": ""},
            {"size": 1},
            "not-a-dict",
        ]
    }

    connected, names = await ai_shared._fetch_installed_models()

    assert connected is True
    assert names == ["qwen3-vl:8b-instruct"]
    assert tags_client.calls[0] == {"timeout": 5.0}
    assert tags_client.calls[1]["url"].endswith("/api/tags")


@pytest.mark.parametrize(
    ("exc", "level", "keyword"),
    [
        (httpx.TimeoutException("timeout"), logging.WARNING, "超时"),
        (httpx.ConnectError("refused"), logging.INFO, "不可用"),
        (httpx.HTTPStatusError("bad", request=httpx.Request("GET", "http://x"), response=httpx.Response(500)), logging.WARNING, "HTTP"),
        (ValueError("bad json"), logging.ERROR, "非预期"),
    ],
)
async def test_fetch_installed_models_classifies_errors(
    tags_client, caplog, exc, level, keyword
):
    """网络/协议/非预期异常都不抛错，且按类型记录到对应级别日志。"""
    tags_client.exc = exc
    caplog.set_level(logging.DEBUG, logger="app.routers.ai_shared")

    connected, names = await ai_shared._fetch_installed_models()

    assert connected is False
    assert names == []
    matched = [r for r in caplog.records if r.name == "app.routers.ai_shared"]
    assert any(r.levelno == level and keyword in r.getMessage() for r in matched)


async def test_fetch_installed_models_http_status_error(tags_client, caplog):
    """Ollama 返回 5xx：raise_for_status 抛 HTTPStatusError，降级为离线。"""
    tags_client.status_code = 500
    caplog.set_level(logging.WARNING, logger="app.routers.ai_shared")

    connected, names = await ai_shared._fetch_installed_models()

    assert (connected, names) == (False, [])
    assert any("HTTP 500" in r.getMessage() for r in caplog.records)


def _stub_available_sources(monkeypatch, configs, prompts):
    """打桩配置/Prompt 来源，避免读真实运行时文件。"""
    monkeypatch.setattr(ai_shared, "get_all_model_configs", lambda: dict(configs))
    monkeypatch.setattr(ai_shared, "get_all_model_prompts", lambda: dict(prompts))


async def test_collect_available_models_union_exclusion_and_order(monkeypatch):
    """并集 = 已安装（排除嵌入模型）∪ 配置键 ∪ Prompt 键 ∪ active；激活优先+名称排序。"""
    monkeypatch.setattr(settings, "ollama_vision_model", "test-active")
    monkeypatch.setattr(settings, "ollama_embedding_model", "all-minilm")
    _stub_available_sources(
        monkeypatch,
        configs={"cfg-only": {"timeout": 10}, "all-minilm": {"timeout": 10}},
        prompts={"prompt-only": "P", "installed-a": "A"},
    )

    async def _fetch():
        return True, ["installed-b", "installed-a", "all-minilm:latest", "test-active"]

    monkeypatch.setattr(ai_shared, "_fetch_installed_models", _fetch)

    result = await ai_shared.collect_available_models()

    assert result.ollama_connected is True
    # 嵌入模型 all-minilm:latest 从已安装列表排除
    assert result.installed == ["installed-b", "installed-a", "test-active"]
    # all-minilm 即使出现在 model_configs.json 也不作为分析模型出现
    assert result.names == [
        "test-active",
        "cfg-only",
        "installed-a",
        "installed-b",
        "prompt-only",
    ]


async def test_collect_available_models_offline_keeps_configured_and_active(monkeypatch):
    monkeypatch.setattr(settings, "ollama_vision_model", "test-active")
    monkeypatch.setattr(settings, "ollama_embedding_model", "all-minilm")
    _stub_available_sources(
        monkeypatch,
        configs={"cfg-only": {"timeout": 10}},
        prompts={"prompt-only": "P"},
    )

    async def _offline():
        return False, []

    monkeypatch.setattr(ai_shared, "_fetch_installed_models", _offline)

    result = await ai_shared.collect_available_models()

    assert result.ollama_connected is False
    assert result.installed == []
    assert result.names == ["test-active", "cfg-only", "prompt-only"]


async def test_resolve_model_defaults_and_known_models_skip_network(monkeypatch):
    """缺省/空白取 active；配置、Prompt、激活模型无需查 Ollama。"""
    monkeypatch.setattr(settings, "ollama_vision_model", "test-active")
    _stub_available_sources(
        monkeypatch,
        configs={"cfg-only": {"timeout": 10}},
        prompts={"prompt-only": "P"},
    )

    async def _boom():
        raise AssertionError("已知模型不应触发 /api/tags 网络请求")

    monkeypatch.setattr(ai_shared, "_fetch_installed_models", _boom)

    assert await ai_shared.resolve_model(None) == "test-active"
    assert await ai_shared.resolve_model("") == "test-active"
    assert await ai_shared.resolve_model("   ") == "test-active"
    assert await ai_shared.resolve_model("cfg-only") == "cfg-only"
    assert await ai_shared.resolve_model("prompt-only") == "prompt-only"
    assert await ai_shared.resolve_model("test-active") == "test-active"


async def test_resolve_model_validates_installed_and_rejects_unknown(monkeypatch):
    """未登记的模型查 Ollama；已安装可用，嵌入模型与未知模型 404。"""
    monkeypatch.setattr(settings, "ollama_vision_model", "test-active")
    monkeypatch.setattr(settings, "ollama_embedding_model", "all-minilm")
    _stub_available_sources(monkeypatch, configs={}, prompts={})

    async def _fetch():
        return True, ["installed-a", "all-minilm:latest"]

    monkeypatch.setattr(ai_shared, "_fetch_installed_models", _fetch)

    assert await ai_shared.resolve_model("installed-a") == "installed-a"

    with pytest.raises(HTTPException) as exc_info:
        await ai_shared.resolve_model("all-minilm:latest")
    assert exc_info.value.status_code == 404
    assert "不存在或不可用" in exc_info.value.detail

    with pytest.raises(HTTPException) as exc_info:
        await ai_shared.resolve_model("ghost")
    assert exc_info.value.status_code == 404
    assert "ghost" in exc_info.value.detail


async def test_resolve_model_offline_treats_unknown_as_404(monkeypatch):
    """Ollama 离线时无法验证未登记模型 → 404（离线可用模型只有配置/Prompt/激活）。"""
    monkeypatch.setattr(settings, "ollama_vision_model", "test-active")
    _stub_available_sources(monkeypatch, configs={}, prompts={})

    async def _offline():
        return False, []

    monkeypatch.setattr(ai_shared, "_fetch_installed_models", _offline)

    with pytest.raises(HTTPException) as exc_info:
        await ai_shared.resolve_model("installed-a")
    assert exc_info.value.status_code == 404
