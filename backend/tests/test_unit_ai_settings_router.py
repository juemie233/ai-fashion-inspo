"""``routers/ai_settings.py`` 接口测试（2026-12-15 参数调优重构第一批）。

覆盖 ``docs/features/参数调优重构.md`` §5 的新契约：

- ``GET/PUT /api/ai/config``：全局默认 + 模型覆盖、单次写入、等于默认剔除、
  模型无覆盖时删除条目、未知模型 404、无参数 400、范围/未知字段 422；
- ``GET /api/ai/model-config/overview``：全部可用模型（激活优先/名称排序）、
  Ollama 离线降级、覆盖项/字段/Prompt 长度；
- ``DELETE /api/ai/model-config?model=``：只清参数不动 Prompt、缺省 active、幂等、未知 404；
- ``POST /api/ai/model-config/copy``：可用模型校验、同模型/缺参/无覆盖 400、整份覆盖复制；
- ``GET/PUT/DELETE /api/ai/prompt?model=``：按模型读写、``is_custom``、内容 hash、
  回退默认 Prompt、幂等；
- Prompt 版本：按模型读写、最新在前、``save-version`` 保存当前生效 Prompt、
  ``rollback`` 支持 ``model``；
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
    PromptRollbackRequest,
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
        "versions": tmp_path / "prompt_versions.json",
        "configs": tmp_path / "model_configs.json",
        "prompts": tmp_path / "prompt_configs.json",
    }
    monkeypatch.setattr(ai_settings, "_prompt_versions_file", paths["versions"])
    monkeypatch.setattr(pbp, "_PROMPT_FILE", tmp_path / "person_bio_prompt.json")
    monkeypatch.setattr(model_config, "_CONFIG_FILE", paths["configs"])
    monkeypatch.setattr(model_config, "_cache", {"mtime": None, "data": None})
    monkeypatch.setattr(model_prompt, "_PROMPT_FILE", paths["prompts"])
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
    env["paths"]["prompts"].write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    model_prompt._cache["mtime"] = None
    model_prompt._cache["data"] = None


def _read_prompts(env) -> dict:
    path = env["paths"]["prompts"]
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_versions(env, data) -> None:
    env["paths"]["versions"].write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _read_versions(env):
    path = env["paths"]["versions"]
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


# ═══════════════════════════════════════════════════════════════
#  Prompt 版本历史存储（路由层保留旧版平铺格式兼容）
# ═══════════════════════════════════════════════════════════════


class TestPromptVersionsStorage:
    def test_load_missing_file_returns_empty(self, env):
        assert ai_settings._load_prompt_versions(_ACTIVE) == []

    def test_load_model_isolated_versions(self, env):
        versions = [{"prompt": "v1"}]
        _write_versions(env, {_ACTIVE: versions, "other-model": [{"prompt": "o"}]})
        assert ai_settings._load_prompt_versions(_ACTIVE) == versions
        assert ai_settings._load_prompt_versions("other-model") == [{"prompt": "o"}]
        assert ai_settings._load_prompt_versions("missing") == []

    def test_load_legacy_flat_list(self, env):
        """旧格式（顶层直接是列表）仍要读出来，不能让老用户的版本历史消失。"""
        versions = [{"prompt": "old"}]
        _write_versions(env, versions)
        assert ai_settings._load_prompt_versions(_ACTIVE) == versions

    def test_load_corrupt_file_returns_empty(self, env):
        env["paths"]["versions"].write_text("{坏掉的", encoding="utf-8")
        assert ai_settings._load_prompt_versions(_ACTIVE) == []

    def test_save_keeps_only_last_50(self, env):
        versions = [{"prompt": f"v{i}"} for i in range(60)]
        ai_settings._save_prompt_versions(_ACTIVE, versions)

        saved = _read_versions(env)
        assert len(saved[_ACTIVE]) == 50
        assert saved[_ACTIVE][0] == {"prompt": "v10"}  # 最早的 10 条被丢弃

    def test_save_resets_non_dict_or_corrupt_file(self, env):
        env["paths"]["versions"].write_text(json.dumps(["旧格式"]), encoding="utf-8")
        ai_settings._save_prompt_versions(_ACTIVE, [{"prompt": "new"}])
        assert _read_versions(env) == {_ACTIVE: [{"prompt": "new"}]}

        env["paths"]["versions"].write_text("{坏", encoding="utf-8")
        ai_settings._save_prompt_versions(_ACTIVE, [{"prompt": "new2"}])
        assert _read_versions(env) == {_ACTIVE: [{"prompt": "new2"}]}

    def test_save_keeps_other_models_versions(self, env):
        _write_versions(env, {"other-model": [{"prompt": "o1"}]})
        ai_settings._save_prompt_versions(_ACTIVE, [{"prompt": "a1"}])
        saved = _read_versions(env)
        assert saved == {"other-model": [{"prompt": "o1"}], _ACTIVE: [{"prompt": "a1"}]}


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
#  按模型 Prompt：GET/PUT/DELETE
# ═══════════════════════════════════════════════════════════════


class TestPromptEndpoints:
    async def test_get_prompt_default_state(self, env):
        result = await ai_settings.get_prompt(model=None)

        assert result == {
            "prompt": _DEFAULT_PROMPT,
            "length": len(_DEFAULT_PROMPT),
            "model": _ACTIVE,
            "is_custom": False,
            "prompt_version": _hash(_DEFAULT_PROMPT),
            "default_prompt_version": _hash(_DEFAULT_PROMPT),
        }

    async def test_get_prompt_custom_model_isolated(self, env):
        _write_prompts(env, {_OTHER: "自定义 Prompt"})

        other = await ai_settings.get_prompt(model=_OTHER)
        active = await ai_settings.get_prompt(model=None)

        assert other["prompt"] == "自定义 Prompt"
        assert other["length"] == len("自定义 Prompt")
        assert other["is_custom"] is True
        assert other["prompt_version"] == _hash("自定义 Prompt")
        assert other["default_prompt_version"] == _hash(_DEFAULT_PROMPT)
        assert active["prompt"] == _DEFAULT_PROMPT
        assert active["is_custom"] is False

    async def test_get_prompt_unknown_model_404(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.get_prompt(model="ghost")
        assert exc_info.value.status_code == 404

    async def test_put_prompt_persists_and_returns_hash(self, env):
        result = await ai_settings.update_prompt(PromptUpdateRequest(prompt="新 Prompt"), model=None)

        assert result["model"] == _ACTIVE
        assert result["is_custom"] is True
        assert result["prompt_version"] == _hash("新 Prompt")
        assert f"{len('新 Prompt')} 字符" in result["message"]
        assert _read_prompts(env) == {_ACTIVE: "新 Prompt"}
        assert (await ai_settings.get_prompt(model=None))["prompt"] == "新 Prompt"

    async def test_put_prompt_explicit_model_keeps_active_untouched(self, env):
        await ai_settings.update_prompt(PromptUpdateRequest(prompt="其他 Prompt"), model=_OTHER)

        assert _read_prompts(env) == {_OTHER: "其他 Prompt"}
        assert (await ai_settings.get_prompt(model=None))["is_custom"] is False

    @pytest.mark.parametrize("prompt", ["", "   ", "\n\t"])
    async def test_put_prompt_rejects_empty_or_blank(self, env, prompt):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.update_prompt(PromptUpdateRequest(prompt=prompt), model=None)

        assert exc_info.value.status_code == 400
        assert "Prompt 不能为空" in exc_info.value.detail
        assert not env["paths"]["prompts"].exists()

    async def test_put_prompt_missing_field_is_400(self, env):
        """body 缺 prompt 字段（默认空串）→ 400，保持旧接口语义。"""
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.update_prompt(PromptUpdateRequest(), model=None)
        assert exc_info.value.status_code == 400

    async def test_put_prompt_unknown_model_404(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.update_prompt(
                PromptUpdateRequest(prompt="x"), model="ghost"
            )
        assert exc_info.value.status_code == 404
        assert not env["paths"]["prompts"].exists()

    async def test_delete_prompt_restores_default_and_is_idempotent(self, env):
        _write_prompts(env, {_ACTIVE: "自定义 Prompt", _OTHER: "别的 Prompt"})

        result = await ai_settings.reset_prompt(model=None)

        assert result == {
            "message": f"已清除模型 '{_ACTIVE}' 的自定义 Prompt，恢复默认 Prompt",
            "model": _ACTIVE,
            "prompt": _DEFAULT_PROMPT,
            "is_custom": False,
            "prompt_version": _hash(_DEFAULT_PROMPT),
        }
        assert _read_prompts(env) == {_OTHER: "别的 Prompt"}
        assert (await ai_settings.get_prompt(model=None))["is_custom"] is False

        # 幂等：再删一次仍 200 且响应一致
        again = await ai_settings.reset_prompt(model=None)
        assert again == result
        assert _read_prompts(env) == {_OTHER: "别的 Prompt"}

    async def test_delete_prompt_no_file_is_idempotent(self, env):
        result = await ai_settings.reset_prompt(model=None)
        assert result["is_custom"] is False
        assert result["prompt"] == _DEFAULT_PROMPT
        assert not env["paths"]["prompts"].exists()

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
#  Prompt 版本：GET versions / POST save-version / POST rollback
# ═══════════════════════════════════════════════════════════════


class TestPromptVersionEndpoints:
    async def test_prompt_versions_newest_first_and_meta(self, env):
        _write_versions(
            env,
            {
                _ACTIVE: [{"prompt": "v1"}, {"prompt": "v2"}],
                _OTHER: [{"prompt": "o1"}],
            },
        )

        result = await ai_settings.prompt_versions(model=None)

        assert result["versions"] == [{"prompt": "v2"}, {"prompt": "v1"}]  # 最新在前（旧语义）
        assert result["current"] == _DEFAULT_PROMPT[:100] + "..."
        assert result["model"] == _ACTIVE
        assert result["current_prompt_version"] == _hash(_DEFAULT_PROMPT)

        other = await ai_settings.prompt_versions(model=_OTHER)
        assert other["versions"] == [{"prompt": "o1"}]
        assert other["model"] == _OTHER

    async def test_prompt_versions_current_uses_effective_prompt(self, env):
        _write_prompts(env, {_ACTIVE: "x" * 150})
        _write_versions(env, {_ACTIVE: []})

        result = await ai_settings.prompt_versions(model=None)

        assert result["current"] == "x" * 100 + "..."
        assert result["current_prompt_version"] == _hash("x" * 150)

    async def test_prompt_versions_unknown_model_404(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.prompt_versions(model="ghost")
        assert exc_info.value.status_code == 404

    async def test_save_version_appends_current_effective_prompt_for_model(self, env):
        _write_prompts(env, {_ACTIVE: "当前 Prompt", _OTHER: "别的 Prompt"})
        _write_versions(env, {_OTHER: [{"prompt": "o1"}]})

        result = await ai_settings.save_prompt_version(model=None)

        saved = _read_versions(env)
        active_versions = saved[_ACTIVE]
        assert len(active_versions) == 1
        assert active_versions[0]["prompt"] == "当前 Prompt"
        assert active_versions[0]["length"] == len("当前 Prompt")
        assert "saved_at" in active_versions[0]
        assert active_versions[0]["saved_at"].endswith("Z")
        assert saved[_OTHER] == [{"prompt": "o1"}]  # 其它模型版本保留
        assert result == {
            "message": "已保存版本 #1",
            "total_versions": 1,
            "model": _ACTIVE,
        }

    async def test_save_version_explicit_model(self, env):
        _write_prompts(env, {_ACTIVE: "激活 Prompt", _OTHER: "其他 Prompt"})
        _write_versions(env, {_OTHER: [{"prompt": "旧版本"}]})

        result = await ai_settings.save_prompt_version(model=_OTHER)

        assert result["model"] == _OTHER
        assert result["total_versions"] == 2
        saved = _read_versions(env)
        assert saved[_OTHER][-1]["prompt"] == "其他 Prompt"
        assert _ACTIVE not in saved

    async def test_save_version_unknown_model_404(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.save_prompt_version(model="ghost")
        assert exc_info.value.status_code == 404

    async def test_rollback_to_valid_index(self, env):
        _write_versions(
            env,
            {
                _ACTIVE: [{"prompt": "旧版"}, {"prompt": "新版"}],
                _OTHER: [{"prompt": "别的版本"}],
            },
        )

        result = await ai_settings.rollback_prompt(PromptRollbackRequest(index=0))

        assert result["message"] == "已回滚到版本 #2"
        assert result["prompt"] == "新版"
        assert result["model"] == _ACTIVE
        assert result["current_prompt_version"] == _hash("新版")
        assert _read_prompts(env) == {_ACTIVE: "新版"}
        assert (await ai_settings.get_prompt(model=None))["prompt"] == "新版"

    async def test_rollback_explicit_model(self, env):
        _write_versions(
            env,
            {
                _ACTIVE: [{"prompt": "激活版本"}],
                _OTHER: [{"prompt": "旧版"}, {"prompt": "新版"}],
            },
        )

        result = await ai_settings.rollback_prompt(
            PromptRollbackRequest(index=1, model=_OTHER)  # 1 = 旧版
        )

        assert result["message"] == "已回滚到版本 #1"
        assert result["prompt"] == "旧版"
        assert result["model"] == _OTHER
        assert _read_prompts(env) == {_OTHER: "旧版"}
        # 激活模型的自定义 Prompt 不受影响
        assert (await ai_settings.get_prompt(model=None))["is_custom"] is False

    @pytest.mark.parametrize("index", [-1, 5])
    async def test_rollback_out_of_range_400(self, env, index):
        _write_versions(env, {_ACTIVE: [{"prompt": "v1"}]})

        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.rollback_prompt(PromptRollbackRequest(index=index))

        assert exc_info.value.status_code == 400
        assert "无效的版本索引" in exc_info.value.detail
        assert _read_prompts(env) == {}

    async def test_rollback_when_no_versions_returns_400(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.rollback_prompt(PromptRollbackRequest(index=0))
        assert exc_info.value.status_code == 400
        assert _read_prompts(env) == {}

    async def test_rollback_corrupt_version_record_returns_400(self, env):
        _write_versions(env, {_ACTIVE: [{"no_prompt": True}]})

        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.rollback_prompt(PromptRollbackRequest(index=0))

        assert exc_info.value.status_code == 400
        assert "损坏" in exc_info.value.detail
        assert _read_prompts(env) == {}

    async def test_rollback_unknown_model_404(self, env):
        with pytest.raises(HTTPException) as exc_info:
            await ai_settings.rollback_prompt(
                PromptRollbackRequest(index=0, model="ghost")
            )
        assert exc_info.value.status_code == 404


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
        # GET 默认
        resp = client.get("/api/ai/prompt")
        assert resp.status_code == 200
        assert resp.json()["is_custom"] is False
        assert resp.json()["prompt_version"] == _hash(_DEFAULT_PROMPT)

        # PUT 保存
        resp = client.put("/api/ai/prompt", params={"model": _ACTIVE}, json={"prompt": "自定义 Prompt"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert set(body) == {"message", "model", "is_custom", "prompt_version"}
        assert body["is_custom"] is True
        assert body["prompt_version"] == _hash("自定义 Prompt")

        # 空 Prompt → 400；未知字段 → 422；未知模型 → 404
        assert client.put("/api/ai/prompt", json={"prompt": ""}).status_code == 400
        assert client.put("/api/ai/prompt", json={"prompt": "x", "extra": 1}).status_code == 422
        assert (
            client.put("/api/ai/prompt", params={"model": "ghost"}, json={"prompt": "x"}).status_code
            == 404
        )

        # DELETE 回退默认 + 幂等 + 未知 404
        resp = client.delete("/api/ai/prompt", params={"model": _ACTIVE})
        assert resp.status_code == 200
        body = resp.json()
        assert set(body) == {"message", "model", "prompt", "is_custom", "prompt_version"}
        assert body["is_custom"] is False
        assert body["prompt"] == _DEFAULT_PROMPT
        assert body["prompt_version"] == _hash(_DEFAULT_PROMPT)
        assert client.delete("/api/ai/prompt", params={"model": _ACTIVE}).status_code == 200
        assert client.delete("/api/ai/prompt", params={"model": "ghost"}).status_code == 404

    async def test_prompt_versions_http_flow(self, client, env):
        _write_versions(env, {_ACTIVE: [{"prompt": "v1"}, {"prompt": "v2"}]})

        resp = client.get("/api/ai/prompt/versions")
        assert resp.status_code == 200
        body = resp.json()
        assert body["versions"] == [{"prompt": "v2"}, {"prompt": "v1"}]
        assert body["model"] == _ACTIVE
        assert body["current_prompt_version"] == _hash(_DEFAULT_PROMPT)

        resp = client.post("/api/ai/prompt/save-version", params={"model": _ACTIVE})
        assert resp.status_code == 200
        assert resp.json()["total_versions"] == 3
        assert resp.json()["model"] == _ACTIVE

        resp = client.post(
            "/api/ai/prompt/rollback",
            json={"index": 0, "model": _ACTIVE},
        )
        assert resp.status_code == 200
        assert resp.json()["model"] == _ACTIVE
        assert "prompt" in resp.json()

        assert client.get("/api/ai/prompt/versions", params={"model": "ghost"}).status_code == 404
        assert client.post("/api/ai/prompt/save-version", params={"model": "ghost"}).status_code == 404
        assert (
            client.post(
                "/api/ai/prompt/rollback", json={"index": 0, "model": "ghost"}
            ).status_code
            == 404
        )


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
