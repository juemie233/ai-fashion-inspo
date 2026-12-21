"""``routers/ai_settings.py`` 接口测试（2026-12-15 参数调优重构第一批）。

覆盖 ``docs/features/参数调优重构.md`` §5 的新契约：

- ``GET/PUT /api/ai/config``：全局默认 + 模型覆盖、单次写入、等于默认剔除、
  模型无覆盖时删除条目、未知模型 404、无参数 400、范围/未知字段 422；
- ``GET /api/ai/model-config/overview``：全部可用模型（激活优先/名称排序）、
  Ollama 离线降级、覆盖项/字段/Prompt 长度；
- ``DELETE /api/ai/model-config?model=``：只清参数不动 Prompt、缺省 active、幂等、未知 404；
- ``POST /api/ai/model-config/copy``：可用模型校验、同模型/缺参/无覆盖 400、整份覆盖复制；
- ``GET/PUT/DELETE /api/ai/prompt?model=``：模型当前提示词绑定/恢复系统默认；
- ``/api/ai/prompts`` 命名提示词模板 CRUD、隐藏内容快照与删除保护；
- 人物简介 Prompt：保留原行为（非字符串/全空白 400、恢复默认）。
"""

import hashlib
import json

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.config import settings
from app.routers import ai_settings, ai_shared
from app.schemas.ai_settings import (
    AIConfigUpdate,
    ModelConfigCopyRequest,
    PromptBindRequest,
    PromptCreateRequest,
    PromptDuplicateRequest,
    PromptUpdateRequest,
)
from app.services import model_config, model_prompt
from app.services import person_bio_prompt as pbp

_ACTIVE = "test-active"
_OTHER = "other-model"
_DEFAULT_CFG = {
    "timeout": 300,
    "temperature": 0.7,
    "top_p": 0.9,
    "top_k": 40,
    "num_predict": 4096,
    "num_ctx": 16384,
    "think": False,
}
_DEFAULT_PROMPT = "默认分析 Prompt"


def _hash(text: str) -> str:
    """与 ``_prompt_version`` 同口径的 sha256 前 8 位。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    """隔离所有运行时文件，固定全局默认与 Ollama 已安装模型列表。"""
    paths = {
        "configs": tmp_path / "model_configs.json",
        "library": tmp_path / "prompt_library.json",
    }
    monkeypatch.setattr(pbp, "_PROMPT_FILE", tmp_path / "person_bio_prompt.json")
    monkeypatch.setattr(model_config, "_CONFIG_FILE", paths["configs"])
    monkeypatch.setattr(model_config, "_cache", {"mtime": None, "data": None})
    monkeypatch.setattr(model_prompt, "_LIBRARY_FILE", paths["library"])
    monkeypatch.setattr(model_prompt, "_cache", {"mtime": None, "data": None})
    for key, value in {
        "ollama_vision_model": _ACTIVE,
        "ollama_embedding_model": "all-minilm",
        "ollama_base_url": "http://127.0.0.1:11434",
        "ai_analysis_timeout": _DEFAULT_CFG["timeout"],
        "ai_temperature": _DEFAULT_CFG["temperature"],
        "ai_top_p": _DEFAULT_CFG["top_p"],
        "ai_top_k": _DEFAULT_CFG["top_k"],
        "ai_num_predict": _DEFAULT_CFG["num_predict"],
        "ai_num_ctx": _DEFAULT_CFG["num_ctx"],
        "ai_analysis_prompt": _DEFAULT_PROMPT,
    }.items():
        monkeypatch.setattr(settings, key, value)

    state = {"connected": True, "installed": ["installed-a", "installed-b", _OTHER]}

    async def _fake_fetch() -> tuple[bool, list[str]]:
        return state["connected"], list(state["installed"])

    monkeypatch.setattr(ai_shared, "_fetch_installed_models", _fake_fetch)
    return {"paths": paths, "ollama": state}


def _write_configs(env, data: dict) -> None:
    env["paths"]["configs"].write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    model_config._cache["mtime"] = None
    model_config._cache["data"] = None


def _read_configs(env) -> dict:
    path = env["paths"]["configs"]
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_prompts(env, data: dict) -> None:
    """按模型绑定写入提示词库（测试用便捷入口；空汇总为默认 Prompt 不建记录）。"""
    library = {
        "version": 1,
        "next_id": 1,
        "prompts": [],
        "revisions": [],
        "bindings": {},
    }
    for model, content in data.items():
        if not isinstance(content, str) or not content:
            continue
        prompt_id = library["next_id"]
        library["next_id"] = prompt_id + 1
        content_hash = model_prompt.prompt_version(content)
        library["prompts"].append(
            {
                "id": prompt_id,
                "name": f"测试提示词 #{prompt_id}",
                "note": "",
                "content": content,
                "content_hash": content_hash,
                "created_at": "2026-12-21T00:00:00Z",
                "updated_at": "2026-12-21T00:00:00Z",
            }
        )
        library["revisions"].append(
            {
                "prompt_id": prompt_id,
                "name": f"测试提示词 #{prompt_id}",
                "content": content,
                "content_hash": content_hash,
                "created_at": "2026-12-21T00:00:00Z",
            }
        )
        library["bindings"][model] = prompt_id
    model_prompt.atomic_write_json(env["paths"]["library"], library)
    model_prompt._cache["mtime"] = None
    model_prompt._cache["data"] = None


def _read_prompts(env) -> dict:
    path = env["paths"]["library"]
    if not path.exists():
        return {}
    library = json.loads(path.read_text(encoding="utf-8"))
    by_id = {item["id"]: item for item in library.get("prompts", [])}
    return {
        model: by_id[prompt_id]["content"]
        for model, prompt_id in library.get("bindings", {}).items()
        if prompt_id in by_id
    }


# ═══════════════════════════════════════════════════════════════
#  GET/PUT /api/ai/config
# ═══════════════════════════════════════════════════════════════


class TestConfigGet:
    async def test_get_config_defaults_and_overrides(self, env):
        _write_configs(
            env, {_ACTIVE: {"timeout": 180, "num_predict": 2048, "think": True}}
        )

        result = await ai_settings.get_ai_config(model=None)

        assert result["active_model"] == _ACTIVE
        assert result["model"] == _ACTIVE
        assert result["ollama_base_url"] == settings.ollama_base_url
        assert result["defaults"] == _DEFAULT_CFG
        assert result["values"] == {**_DEFAULT_CFG, "timeout": 180, "num_predict": 2048, "think": True}
        assert result["overrides"] == {"timeout": 180, "num_predict": 2048, "think": True}
        # 规范字段顺序：timeout → num_predict → think
        assert list(result["overrides"]) == ["timeout", "num_predict", "think"]

    async def test_get_config_model_param_selects_other_model(self, env):
        _write_configs(env, {_OTHER: {"temperature": 1.2}})

        result = await ai_settings.get_ai_config(model=_OTHER)

        assert result["active_model"] == _ACTIVE
        assert result["model"] == _OTHER
        assert result["overrides"] == {"temperature": 1.2}
        assert result["values"]["temperature"] == 1.2
        # 其它模型配置不串味
        assert (await ai_settings.get_ai_config(model=None))["overrides"] == {}

    async def test_get_config_keeps_legacy_default_valued_file_keys(self, env):
        """旧文件里等于默认值的键：保存前仍按文件原始覆盖返回（下次保存清理）。"""
        _write_configs(env, {_ACTIVE: {"temperature": 0.7}})

        result = await ai_settings.get_ai_config(model=None)

        assert result["overrides"] == {"temperature": 0.7}
        assert result["values"]["temperature"] == 0.7

    async def test_get_config_unknown_model_404(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.get_ai_config(model="ghost")

        assert exc_info.value.status_code == 404
        assert "ghost" in exc_info.value.detail
        assert "不存在或不可用" in exc_info.value.detail

    async def test_get_config_installed_only_model_uses_defaults(self, env):
        """已安装但无覆盖的模型也可编辑：values 全为默认、overrides 为空。"""
        result = await ai_settings.get_ai_config(model="installed-a")

        assert result["model"] == "installed-a"
        assert result["overrides"] == {}
        assert result["values"] == _DEFAULT_CFG


class TestConfigPut:
    async def test_put_config_single_atomic_write(self, env, monkeypatch):
        calls: list[tuple] = []
        real_update = model_config.update_model_config

        async def _spy(model, updates):
            calls.append((model, updates))
            return await real_update(model, updates)

        monkeypatch.setattr(ai_settings, "update_model_config", _spy)

        result = await ai_settings.update_ai_config(
            AIConfigUpdate(timeout=180, num_predict=2048)
        )

        assert calls == [(_ACTIVE, {"timeout": 180, "num_predict": 2048})]  # 一次写入，不拆请求
        assert result["model"] == _ACTIVE
        assert result["overrides"] == {"timeout": 180, "num_predict": 2048}
        assert result["values"] == {**_DEFAULT_CFG, "timeout": 180, "num_predict": 2048}
        assert result["defaults"] == _DEFAULT_CFG
        assert _ACTIVE in result["message"]
        assert _read_configs(env) == {_ACTIVE: {"timeout": 180, "num_predict": 2048}}

    async def test_put_config_explicit_model(self, env):
        result = await ai_settings.update_ai_config(
            AIConfigUpdate(model=_OTHER, temperature=0.2)
        )

        assert result["model"] == _OTHER
        assert result["overrides"] == {"temperature": 0.2}
        assert _read_configs(env) == {_OTHER: {"temperature": 0.2}}
        assert settings.ollama_vision_model == _ACTIVE  # 编辑不切换激活模型

    async def test_put_config_equal_to_default_prunes_and_removes_entry(self, env):
        await ai_settings.update_ai_config(AIConfigUpdate(timeout=180, num_predict=2048))
        assert _read_configs(env) == {_ACTIVE: {"timeout": 180, "num_predict": 2048}}

        # 把两项都写回默认值 → 覆盖被剔除、模型条目从文件删除
        result = await ai_settings.update_ai_config(
            AIConfigUpdate(timeout=300, num_predict=4096)
        )

        assert result["overrides"] == {}
        assert result["values"] == _DEFAULT_CFG
        assert _read_configs(env) == {}
        assert "无覆盖项" in result["message"]

    async def test_put_config_partial_default_prunes_only_that_key(self, env):
        await ai_settings.update_ai_config(AIConfigUpdate(timeout=180, num_predict=2048))

        result = await ai_settings.update_ai_config(AIConfigUpdate(timeout=300))

        assert result["overrides"] == {"num_predict": 2048}
        assert _read_configs(env) == {_ACTIVE: {"num_predict": 2048}}

    async def test_put_config_think_false_is_a_real_param_and_removes_override(self, env):
        """``think=False`` 是合法参数（不能被当成「没给参数」），且等于默认值会撤销覆盖。"""
        await ai_settings.update_ai_config(AIConfigUpdate(think=True))
        assert _read_configs(env) == {_ACTIVE: {"think": True}}

        result = await ai_settings.update_ai_config(AIConfigUpdate(think=False))

        assert result["overrides"] == {}
        assert _read_configs(env) == {}

    async def test_put_config_cleans_legacy_default_keys(self, env):
        _write_configs(env, {_ACTIVE: {"timeout": 180, "temperature": 0.7, "think": False}})

        result = await ai_settings.update_ai_config(AIConfigUpdate(num_predict=2048))

        assert result["overrides"] == {"timeout": 180, "num_predict": 2048}
        assert _read_configs(env) == {_ACTIVE: {"timeout": 180, "num_predict": 2048}}

    async def test_put_config_keeps_other_models(self, env):
        _write_configs(env, {_OTHER: {"timeout": 120}})

        await ai_settings.update_ai_config(AIConfigUpdate(timeout=60))

        assert _read_configs(env) == {
            _OTHER: {"timeout": 120},
            _ACTIVE: {"timeout": 60},
        }

    async def test_put_config_without_params_400(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.update_ai_config(AIConfigUpdate(model=_ACTIVE))

        assert exc_info.value.status_code == 400
        assert "至少" in exc_info.value.detail
        assert not env["paths"]["configs"].exists()

    async def test_put_config_unknown_model_404(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.update_ai_config(AIConfigUpdate(model="ghost", timeout=120))

        assert exc_info.value.status_code == 404
        assert "ghost" in exc_info.value.detail
        assert not env["paths"]["configs"].exists()

    async def test_put_config_installed_only_model_creates_override(self, env):
        """已安装但尚无配置的模型：可写入覆盖（通过 /api/tags 校验可用性）。"""
        result = await ai_settings.update_ai_config(
            AIConfigUpdate(model="installed-a", timeout=120, think=True)
        )

        assert result["model"] == "installed-a"
        assert result["overrides"] == {"timeout": 120, "think": True}
        assert _read_configs(env) == {"installed-a": {"timeout": 120, "think": True}}

    async def test_put_config_blank_model_targets_active(self, env):
        result = await ai_settings.update_ai_config(AIConfigUpdate(model="   ", timeout=120))

        assert result["model"] == _ACTIVE
        assert _read_configs(env) == {_ACTIVE: {"timeout": 120}}

    async def test_put_config_validates_ranges_and_forbids_extra(self, env):
        """范围校验与未知字段由 Pydantic 拦截（HTTP 层 422）。"""
        bad_payloads = [
            {"timeout": 9},
            {"timeout": 301},
            {"temperature": -0.1},
            {"temperature": 2.1},
            {"top_p": 1.1},
            {"top_k": 0},
            {"num_predict": 63},
            {"num_predict": 8193},
            {"num_ctx": 1023},
            {"num_ctx": 131073},
            {"confidence_threshold": 0.6},
            {"unknown": 1},
        ]
        for payload in bad_payloads:
            with pytest.raises(ValidationError):
                AIConfigUpdate(**payload)

        # 边界值与 think bool 合法
        ok = AIConfigUpdate(
            timeout=10, temperature=0, top_p=1, top_k=100,
            num_predict=64, num_ctx=131072, think=True,
        )
        assert ok.provided_updates() == {
            "timeout": 10,
            "temperature": 0.0,
            "top_p": 1.0,
            "top_k": 100,
            "num_predict": 64,
            "num_ctx": 131072,
            "think": True,
        }


# ═══════════════════════════════════════════════════════════════
#  按模型 Prompt：绑定 / 恢复系统默认
# ═══════════════════════════════════════════════════════════════


class TestPromptEndpoints:
    async def test_get_prompt_default_state(self, env):
        result = await ai_settings.get_prompt(model=None)

        assert result == {
            "prompt": _DEFAULT_PROMPT,
            "default_prompt": _DEFAULT_PROMPT,
            "length": len(_DEFAULT_PROMPT),
            "model": _ACTIVE,
            "is_custom": False,
            "prompt_version": _hash(_DEFAULT_PROMPT),
            "default_prompt_version": _hash(_DEFAULT_PROMPT),
            "prompt_id": None,
            "prompt_name": "系统默认提示词",
        }

    async def test_bind_prompt_and_custom_model_isolated(self, env):
        record = await model_prompt.create_prompt("其他模型模板", content="自定义 Prompt")
        result = await ai_settings.update_prompt(
            PromptBindRequest(prompt_id=record["id"]), model=_OTHER
        )

        assert result["is_custom"] is True
        assert result["prompt_id"] == record["id"]
        assert result["prompt_name"] == "其他模型模板"
        assert result["prompt"] == "自定义 Prompt"
        assert _read_prompts(env) == {_OTHER: "自定义 Prompt"}
        active = await ai_settings.get_prompt(model=None)
        assert active["is_custom"] is False
        assert active["prompt"] == _DEFAULT_PROMPT

    async def test_get_prompt_unknown_model_404(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.get_prompt(model="ghost")
        assert exc_info.value.status_code == 404

    async def test_bind_unknown_prompt_404(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.update_prompt(PromptBindRequest(prompt_id=999), model=None)
        assert exc_info.value.status_code == 404
        assert _read_prompts(env) == {}

    async def test_bind_unknown_model_404(self, env):
        record = await model_prompt.create_prompt("模板", content="x")
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.update_prompt(PromptBindRequest(prompt_id=record["id"]), model="ghost")
        assert exc_info.value.status_code == 404

    async def test_delete_prompt_binding_restores_default_and_is_idempotent(self, env):
        _write_prompts(env, {_ACTIVE: "自定义 Prompt", _OTHER: "别的 Prompt"})

        result = await ai_settings.reset_prompt(model=None)

        assert result["is_custom"] is False
        assert result["prompt"] == _DEFAULT_PROMPT
        assert result["prompt_id"] is None
        assert result["prompt_name"] == "系统默认提示词"
        assert _read_prompts(env) == {_OTHER: "别的 Prompt"}

        # 幂等：再删一次仍 200 且其它模型绑定不受影响
        again = await ai_settings.reset_prompt(model=None)
        assert again["is_custom"] is False
        assert _read_prompts(env) == {_OTHER: "别的 Prompt"}

    async def test_delete_prompt_explicit_model(self, env):
        _write_prompts(env, {_ACTIVE: "激活 Prompt", _OTHER: "其他 Prompt"})

        result = await ai_settings.reset_prompt(model=_OTHER)

        assert result["model"] == _OTHER
        assert result["prompt"] == _DEFAULT_PROMPT
        assert _read_prompts(env) == {_ACTIVE: "激活 Prompt"}

    async def test_delete_prompt_unknown_model_404(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.reset_prompt(model="ghost")
        assert exc_info.value.status_code == 404


# ═══════════════════════════════════════════════════════════════
#  命名提示词库 CRUD
# ═══════════════════════════════════════════════════════════════


class TestPromptLibraryEndpoints:
    async def test_crud_and_hidden_snapshots(self, env):
        created = await ai_settings.create_prompt_endpoint(
            PromptCreateRequest(name="标准分析", note="日常", content="第一版正文")
        )
        assert created["id"] == 1
        listed = await ai_settings.list_prompts_endpoint()
        assert listed["total"] == 1
        assert listed["items"][0]["used_by_models"] == []
        detail = await ai_settings.get_prompt_endpoint(1)
        assert detail["content"] == "第一版正文"

        updated = await ai_settings.update_prompt_endpoint(
            1, PromptUpdateRequest(name="标准分析改名", note="新备注", content="第二版正文")
        )
        assert updated["name"] == "标准分析改名"
        assert updated["content_hash"] == _hash("第二版正文")
        assert model_prompt.resolve_prompt_text_by_hash(_hash("第一版正文")) == "第一版正文"

        copied = await ai_settings.duplicate_prompt_endpoint(1, PromptDuplicateRequest())
        assert copied["name"] == "标准分析改名 副本"
        assert copied["content"] == "第二版正文"

        # 未被绑定：可删除；隐藏快照仍保留且 id 不复用
        await ai_settings.delete_prompt_endpoint(copied["id"])
        assert model_prompt.get_prompt(copied["id"]) is None
        assert model_prompt.resolve_prompt_text_by_hash(_hash("第一版正文")) == "第一版正文"
        later = await model_prompt.create_prompt("新模板", content="新正文")
        assert later["id"] > copied["id"]

    async def test_name_conflict_and_delete_bound_guard(self, env):
        first = await ai_settings.create_prompt_endpoint(
            PromptCreateRequest(name="模板 A", content="正文 A")
        )
        with pytest.raises(HTTPException) as conflict:
            await ai_settings.create_prompt_endpoint(
                PromptCreateRequest(name="模板 a", content="正文 B")
            )
        assert conflict.value.status_code == 409

        await ai_settings.update_prompt(PromptBindRequest(prompt_id=first["id"]), model=None)
        with pytest.raises(HTTPException) as in_use:
            await ai_settings.delete_prompt_endpoint(first["id"])
        assert in_use.value.status_code == 409
        assert "仍被模型使用" in in_use.value.detail

        await ai_settings.reset_prompt(model=None)
        await ai_settings.delete_prompt_endpoint(first["id"])
        assert (await ai_settings.list_prompts_endpoint())["total"] == 0

    async def test_unknown_prompt_404(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.get_prompt_endpoint(999)
        assert exc_info.value.status_code == 404
        with pytest.raises(HTTPException) as exc_info2:
            await ai_settings.update_prompt_endpoint(999, PromptUpdateRequest(name="x"))
        assert exc_info2.value.status_code == 404
        with pytest.raises(HTTPException) as exc_info3:
            await ai_settings.delete_prompt_endpoint(999)
        assert exc_info3.value.status_code == 404

    async def test_corrupt_library_reports_409_and_refuses_write(self, env):
        corrupt_text = "{broken"
        env["paths"]["library"].write_text(corrupt_text, encoding="utf-8")
        model_prompt._invalidate_cache()

        with pytest.raises(HTTPException) as list_exc:
            await ai_settings.list_prompts_endpoint()
        assert list_exc.value.status_code == 409
        assert "损坏" in list_exc.value.detail or "无法解析" in list_exc.value.detail

        with pytest.raises(HTTPException) as create_exc:
            await ai_settings.create_prompt_endpoint(
                PromptCreateRequest(name="新模板", content="正文")
            )
        assert create_exc.value.status_code == 409
        assert env["paths"]["library"].read_text(encoding="utf-8") == corrupt_text


# ═══════════════════════════════════════════════════════════════
#  GET /api/ai/model-config/overview
# ═══════════════════════════════════════════════════════════════


class TestModelConfigOverview:
    async def test_overview_lists_all_available_models(self, env):
        env["ollama"]["installed"] = [_ACTIVE, "installed-a", "all-minilm:latest"]
        _write_configs(
            env,
            {
                _ACTIVE: {"timeout": 180, "num_predict": 2048},
                "cfg-only": {"temperature": 1.2},
                "all-minilm": {"timeout": 60},  # 嵌入模型，不应作为分析模型出现
            },
        )
        _write_prompts(
            env,
            {
                "installed-a": "Prompt A",
                "prompt-only": "Prompt B",
                _ACTIVE: "",  # 空串等于未配置，不算自定义 Prompt
            },
        )

        result = await ai_settings.model_config_overview()

        assert result["ollama_connected"] is True
        assert result["defaults"] == _DEFAULT_CFG
        names = [item["name"] for item in result["models"]]
        # 激活优先，其余按名称升序；嵌入模型与空 Prompt 键的处理见下
        assert names == [_ACTIVE, "cfg-only", "installed-a", "prompt-only"]
        by_name = {item["name"]: item for item in result["models"]}

        assert by_name[_ACTIVE] == {
            "name": _ACTIVE,
            "is_active": True,
            "installed": True,
            "has_config": True,
            "config_fields": ["timeout", "num_predict"],  # 规范字段顺序
            "overrides": {"timeout": 180, "num_predict": 2048},
            "has_prompt": False,
            "prompt_length": 0,
        }
        assert by_name["cfg-only"] == {
            "name": "cfg-only",
            "is_active": False,
            "installed": False,
            "has_config": True,
            "config_fields": ["temperature"],
            "overrides": {"temperature": 1.2},
            "has_prompt": False,
            "prompt_length": 0,
        }
        assert by_name["installed-a"] == {
            "name": "installed-a",
            "is_active": False,
            "installed": True,
            "has_config": False,
            "config_fields": [],
            "overrides": {},
            "has_prompt": True,
            "prompt_length": len("Prompt A"),
        }
        assert by_name["prompt-only"] == {
            "name": "prompt-only",
            "is_active": False,
            "installed": False,
            "has_config": False,
            "config_fields": [],
            "overrides": {},
            "has_prompt": True,
            "prompt_length": len("Prompt B"),
        }

    async def test_overview_offline_still_lists_configured_and_active(self, env):
        env["ollama"]["connected"] = False
        env["ollama"]["installed"] = []
        _write_configs(
            env,
            {
                _ACTIVE: {"timeout": 180},
                "cfg-only": {"top_p": 0.5},
            },
        )
        _write_prompts(env, {"prompt-only": "P"})

        result = await ai_settings.model_config_overview()

        assert result["ollama_connected"] is False
        names = [item["name"] for item in result["models"]]
        assert names == [_ACTIVE, "cfg-only", "prompt-only"]
        assert all(item["installed"] is False for item in result["models"])
        by_name = {item["name"]: item for item in result["models"]}
        assert by_name[_ACTIVE]["is_active"] is True
        assert by_name[_ACTIVE]["has_config"] is True
        assert by_name["cfg-only"]["has_config"] is True
        assert by_name["prompt-only"]["has_prompt"] is True

    async def test_overview_active_installed_matching_with_latest_tag(self, env, monkeypatch):
        """激活模型无 tag、Ollama 返回 :latest 时，规范化后仍标记 installed=True。"""
        env["ollama"]["installed"] = ["latest-model:latest", "installed-a"]
        monkeypatch.setattr(settings, "ollama_vision_model", "latest-model")

        result = await ai_settings.model_config_overview()

        by_name = {item["name"]: item for item in result["models"]}
        assert by_name["latest-model"]["is_active"] is True
        assert by_name["latest-model"]["installed"] is True
        # 精确名只有一个条目带 is_active 标记
        assert by_name["latest-model:latest"]["is_active"] is False
        assert by_name["latest-model:latest"]["installed"] is True

    async def test_overview_config_fields_canonical_order(self, env):
        env["ollama"]["installed"] = []
        _write_configs(
            env,
            {
                "m": {
                    "think": True,
                    "num_ctx": 8192,
                    "top_k": 5,
                    "timeout": 60,
                }
            },
        )

        result = await ai_settings.model_config_overview()

        by_name = {item["name"]: item for item in result["models"]}
        item = by_name["m"]
        assert item["config_fields"] == ["timeout", "top_k", "num_ctx", "think"]
        assert list(item["overrides"]) == ["timeout", "top_k", "num_ctx", "think"]


# ═══════════════════════════════════════════════════════════════
#  DELETE /api/ai/model-config
# ═══════════════════════════════════════════════════════════════


class TestModelConfigDelete:
    async def test_delete_clears_params_only_and_keeps_prompt(self, env):
        _write_configs(env, {_ACTIVE: {"timeout": 180}, _OTHER: {"top_k": 5}})
        _write_prompts(env, {_ACTIVE: "自定义 Prompt"})

        result = await ai_settings.reset_model_config_endpoint(model=None)

        assert result == {
            "message": f"已清除模型 '{_ACTIVE}' 的参数覆盖，恢复全局默认值",
            "model": _ACTIVE,
            "values": _DEFAULT_CFG,
            "overrides": {},
        }
        assert _read_configs(env) == {_OTHER: {"top_k": 5}}
        assert _read_prompts(env) == {_ACTIVE: "自定义 Prompt"}  # Prompt 不受影响

    async def test_delete_is_idempotent(self, env):
        first = await ai_settings.reset_model_config_endpoint(model=None)
        second = await ai_settings.reset_model_config_endpoint(model=None)
        assert first == second
        assert _read_configs(env) == {}

    async def test_delete_explicit_model(self, env):
        _write_configs(env, {_ACTIVE: {"timeout": 180}, _OTHER: {"top_k": 5}})

        result = await ai_settings.reset_model_config_endpoint(model=_OTHER)

        assert result["model"] == _OTHER
        assert result["overrides"] == {}
        assert _read_configs(env) == {_ACTIVE: {"timeout": 180}}

    async def test_delete_unknown_model_404(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.reset_model_config_endpoint(model="ghost")
        assert exc_info.value.status_code == 404


# ═══════════════════════════════════════════════════════════════
#  POST /api/ai/model-config/copy
# ═══════════════════════════════════════════════════════════════


class TestModelConfigCopy:
    async def test_copy_config_and_prompt_overwrites_destination(self, env):
        _write_configs(
            env,
            {
                "installed-a": {"timeout": 180, "num_predict": 2048},
                "installed-b": {"temperature": 1.5},
            },
        )
        _write_prompts(env, {"installed-a": "源 Prompt", "installed-b": "旧 Prompt"})

        result = await ai_settings.copy_model_config_endpoint(
            ModelConfigCopyRequest(source="installed-a", destination="installed-b")
        )

        assert result["source"] == "installed-a"
        assert result["destination"] == "installed-b"
        assert result["copied_config"] is True
        assert result["copied_prompt"] is True
        assert "installed-a" in result["message"] and "installed-b" in result["message"]
        assert _read_configs(env)["installed-b"] == {"timeout": 180, "num_predict": 2048}
        assert _read_configs(env)["installed-a"] == {"timeout": 180, "num_predict": 2048}
        assert _read_prompts(env)["installed-b"] == "源 Prompt"

    async def test_copy_source_only_config_keeps_destination_prompt(self, env):
        _write_configs(env, {"installed-a": {"timeout": 180}, "installed-b": {"top_k": 5}})
        _write_prompts(env, {"installed-b": "目标自己的 Prompt"})

        result = await ai_settings.copy_model_config_endpoint(
            ModelConfigCopyRequest(source="installed-a", destination="installed-b")
        )

        assert result["copied_config"] is True
        assert result["copied_prompt"] is False
        assert _read_configs(env)["installed-b"] == {"timeout": 180}
        assert _read_prompts(env)["installed-b"] == "目标自己的 Prompt"

    async def test_copy_source_only_prompt_keeps_destination_config(self, env):
        _write_configs(env, {"installed-b": {"top_k": 5}})
        _write_prompts(env, {"installed-a": "源 Prompt"})

        result = await ai_settings.copy_model_config_endpoint(
            ModelConfigCopyRequest(source="installed-a", destination="installed-b")
        )

        assert result["copied_config"] is False
        assert result["copied_prompt"] is True
        assert _read_configs(env)["installed-b"] == {"top_k": 5}
        assert _read_prompts(env)["installed-b"] == "源 Prompt"

    @pytest.mark.parametrize(
        "payload",
        [
            ModelConfigCopyRequest(),
            ModelConfigCopyRequest(source="installed-a"),
            ModelConfigCopyRequest(destination="installed-b"),
            ModelConfigCopyRequest(source="   ", destination="installed-b"),
        ],
    )
    async def test_copy_requires_both_names(self, env, payload):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.copy_model_config_endpoint(payload)
        assert exc_info.value.status_code == 400
        assert "source" in exc_info.value.detail

    async def test_copy_rejects_same_model(self, env):
        _write_configs(env, {"installed-a": {"timeout": 180}})

        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.copy_model_config_endpoint(
                ModelConfigCopyRequest(source="installed-a", destination="installed-a")
            )
        assert exc_info.value.status_code == 400
        assert "不能相同" in exc_info.value.detail

    async def test_copy_rejects_unknown_or_embedding_models(self, env):
        _write_configs(env, {"installed-a": {"timeout": 180}})

        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.copy_model_config_endpoint(
                ModelConfigCopyRequest(source="ghost", destination="installed-b")
            )
        assert exc_info.value.status_code == 404

        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.copy_model_config_endpoint(
                ModelConfigCopyRequest(source="installed-a", destination="ghost")
            )
        assert exc_info.value.status_code == 404
        assert "ghost" in exc_info.value.detail

        # 文本嵌入模型不是可用分析模型
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.copy_model_config_endpoint(
                ModelConfigCopyRequest(source="all-minilm:latest", destination="installed-b")
            )
        assert exc_info.value.status_code == 404

    async def test_copy_source_without_overrides_400(self, env):
        _write_configs(env, {"installed-b": {"top_k": 5}})

        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.copy_model_config_endpoint(
                ModelConfigCopyRequest(source="installed-a", destination="installed-b")
            )

        assert exc_info.value.status_code == 400
        assert "没有可复制" in exc_info.value.detail
        assert _read_configs(env) == {"installed-b": {"top_k": 5}}  # 目标未被改动


# ═══════════════════════════════════════════════════════════════
#  HTTP 层：Pydantic 校验 / 状态码 / 响应字段
# ═══════════════════════════════════════════════════════════════


class TestHttpContract:
    async def test_config_get_http(self, client, env):
        _write_configs(env, {_ACTIVE: {"timeout": 180}})

        resp = client.get("/api/ai/config")

        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"active_model", "model", "ollama_base_url", "defaults", "values", "overrides"}
        assert body["model"] == _ACTIVE
        assert body["overrides"] == {"timeout": 180}

        resp = client.get("/api/ai/config", params={"model": _OTHER})
        assert resp.status_code == 200
        assert resp.json()["model"] == _OTHER
        assert resp.json()["overrides"] == {}

        resp = client.get("/api/ai/config", params={"model": "ghost"})
        assert resp.status_code == 404
        assert "ghost" in resp.json()["detail"]

    async def test_config_put_http_validation_and_flow(self, client, env):
        # 无参数 → 400
        resp = client.put("/api/ai/config", json={"model": _ACTIVE})
        assert resp.status_code == 400
        assert "至少" in resp.json()["detail"]

        # 范围越界 / 未知字段 → 422
        resp = client.put("/api/ai/config", json={"timeout": 5})
        assert resp.status_code == 422
        resp = client.put("/api/ai/config", json={"confidence_threshold": 0.6})
        assert resp.status_code == 422

        # 未知模型 → 404
        resp = client.put("/api/ai/config", json={"model": "ghost", "timeout": 120})
        assert resp.status_code == 404

        # 正常保存 + 等于默认值剔除
        resp = client.put(
            "/api/ai/config",
            json={"model": _ACTIVE, "timeout": 180, "num_predict": 2048, "temperature": 0.7},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert set(body) == {"message", "model", "values", "overrides", "defaults"}
        assert body["overrides"] == {"timeout": 180, "num_predict": 2048}
        assert body["values"]["timeout"] == 180
        assert body["defaults"] == _DEFAULT_CFG

        # 一次请求把全部字段写回默认 → 条目被删除
        resp = client.put(
            "/api/ai/config",
            json={"model": _ACTIVE, "timeout": 300, "num_predict": 4096},
        )
        assert resp.status_code == 200
        assert resp.json()["overrides"] == {}
        assert _read_configs(env) == {}

    async def test_model_config_http_flow(self, client, env):
        _write_configs(env, {_ACTIVE: {"timeout": 180}})
        _write_prompts(env, {_ACTIVE: "自定义 Prompt"})

        # 复制到已安装但无覆盖的模型
        resp = client.post(
            "/api/ai/model-config/copy",
            json={"source": _ACTIVE, "destination": "installed-a"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["copied_config"] is True and body["copied_prompt"] is True
        assert body["source"] == _ACTIVE and body["destination"] == "installed-a"

        overview = client.get("/api/ai/model-config/overview").json()
        by_name = {item["name"]: item for item in overview["models"]}
        assert by_name["installed-a"]["has_config"] is True
        assert by_name["installed-a"]["has_prompt"] is True
        assert by_name["installed-a"]["overrides"] == {"timeout": 180}

        # 清除复制目标的参数覆盖（不动 Prompt）
        resp = client.delete("/api/ai/model-config", params={"model": "installed-a"})
        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"message", "model", "values", "overrides"}
        assert body["model"] == "installed-a"
        assert body["overrides"] == {}
        assert body["values"] == _DEFAULT_CFG
        assert _read_prompts(env)["installed-a"] == "自定义 Prompt"

        # 未知模型 / 缺参 / 同模型 / 无覆盖 的状态码
        assert client.delete("/api/ai/model-config", params={"model": "ghost"}).status_code == 404
        assert client.post("/api/ai/model-config/copy", json={}).status_code == 400
        assert (
            client.post(
                "/api/ai/model-config/copy",
                json={"source": _ACTIVE, "destination": _ACTIVE},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/ai/model-config/copy",
                json={"source": "installed-b", "destination": "installed-a"},
            ).status_code
            == 400
        )

    async def test_prompt_http_flow(self, client, env):
        # GET 默认：模型绑定为空、使用系统默认 Prompt
        resp = client.get("/api/ai/prompt")
        assert resp.status_code == 200
        assert resp.json()["is_custom"] is False
        assert resp.json()["prompt_id"] is None
        assert resp.json()["prompt_name"] == "系统默认提示词"
        assert resp.json()["prompt_version"] == _hash(_DEFAULT_PROMPT)

        # 新建提示词 → 列表 / 详情
        resp = client.post(
            "/api/ai/prompts",
            json={"name": "命名模板", "note": "备注", "content": "模板正文"},
        )
        assert resp.status_code == 200, resp.text
        created = resp.json()
        prompt_id = created["id"]
        assert created["name"] == "命名模板"
        assert created["content_hash"] == _hash("模板正文")

        resp = client.get("/api/ai/prompts")
        assert resp.status_code == 200
        assert resp.json()["total"] == 1
        assert client.get(f"/api/ai/prompts/{prompt_id}").status_code == 200

        # 修改正文：旧内容仍能还原（隐藏快照）
        resp = client.put(
            f"/api/ai/prompts/{prompt_id}",
            json={"name": "命名模板 2", "note": "新备注", "content": "更新后的正文"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["content"] == "更新后的正文"
        assert model_prompt.resolve_prompt_text_by_hash(_hash("模板正文")) == "模板正文"

        # 绑定模型
        resp = client.put(
            "/api/ai/prompt", params={"model": _ACTIVE}, json={"prompt_id": prompt_id}
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["is_custom"] is True
        assert body["prompt_id"] == prompt_id
        assert body["prompt_name"] == "命名模板 2"
        assert body["prompt"] == "更新后的正文"
        assert body["prompt_version"] == _hash("更新后的正文")

        # 复制提示词
        resp = client.post(f"/api/ai/prompts/{prompt_id}/copy", json={})
        assert resp.status_code == 200
        copy_id = resp.json()["id"]
        assert resp.json()["name"] == "命名模板 2 副本"

        # 被绑定的提示词不能删除 → 409；未被绑定的副本可删除
        assert client.delete(f"/api/ai/prompts/{prompt_id}").status_code == 409
        assert client.delete(f"/api/ai/prompts/{copy_id}").status_code == 200

        # 未知字段 → 422；未知模型 / 未知提示词 → 404
        assert (
            client.put(
                "/api/ai/prompt", params={"model": _ACTIVE}, json={"prompt_id": prompt_id, "extra": 1}
            ).status_code
            == 422
        )
        assert (
            client.put("/api/ai/prompt", params={"model": "ghost"}, json={"prompt_id": prompt_id}).status_code
            == 404
        )
        assert (
            client.put(
                "/api/ai/prompt", params={"model": _ACTIVE}, json={"prompt_id": 99999}
            ).status_code
            == 404
        )

        # DELETE 恢复系统默认 + 幂等 + 未知模型 404
        resp = client.delete("/api/ai/prompt", params={"model": _ACTIVE})
        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {
            "message",
            "model",
            "prompt",
            "default_prompt",
            "is_custom",
            "prompt_version",
            "default_prompt_version",
            "prompt_id",
            "prompt_name",
            "length",
        }
        assert body["is_custom"] is False
        assert body["prompt"] == _DEFAULT_PROMPT
        assert body["prompt_version"] == _hash(_DEFAULT_PROMPT)
        assert client.delete("/api/ai/prompt", params={"model": _ACTIVE}).status_code == 200
        assert client.delete("/api/ai/prompt", params={"model": "ghost"}).status_code == 404

        # 绑定解除后可删除
        assert client.delete(f"/api/ai/prompts/{prompt_id}").status_code == 200


# ═══════════════════════════════════════════════════════════════
#  人物简介 Prompt（保留原行为，前端迁到人物管理）
# ═══════════════════════════════════════════════════════════════


class TestPersonBioPrompt:
    async def test_get_default_state(self):
        result = await ai_settings.get_person_bio_prompt_endpoint()
        assert result["is_default"] is True
        assert result["prompt"] == ai_settings.DEFAULT_PERSON_BIO_PROMPT
        assert result["length"] == len(ai_settings.DEFAULT_PERSON_BIO_PROMPT)

    async def test_update_persists_and_get_reports_custom(self):
        await ai_settings.update_person_bio_prompt_endpoint({"prompt": "  自定义简介模板  "})

        result = await ai_settings.get_person_bio_prompt_endpoint()
        assert result["prompt"] == "自定义简介模板"  # 去首尾空白
        assert result["is_default"] is False

    @pytest.mark.parametrize("payload", [{}, {"prompt": ""}, {"prompt": "   "}, {"prompt": 123}])
    async def test_update_rejects_empty_or_non_string(self, payload):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.update_person_bio_prompt_endpoint(payload)
        assert exc_info.value.status_code == 400

    async def test_update_maps_setter_value_error_to_400(self, monkeypatch):
        async def _raise(_prompt):
            raise ValueError("Prompt 不能为空")

        monkeypatch.setattr(ai_settings, "set_person_bio_prompt", _raise)

        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.update_person_bio_prompt_endpoint({"prompt": "x"})

        assert exc_info.value.status_code == 400
        assert "Prompt 不能为空" in exc_info.value.detail

    async def test_reset_restores_default(self):
        await ai_settings.update_person_bio_prompt_endpoint({"prompt": "自定义"})
        result = await ai_settings.reset_person_bio_prompt_endpoint()

        assert result["prompt"] == ai_settings.DEFAULT_PERSON_BIO_PROMPT
        assert (await ai_settings.get_person_bio_prompt_endpoint())["is_default"] is True
