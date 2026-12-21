"""全局提示词库（`services/model_prompt.py`）单测。

覆盖：旧版 prompt_configs/prompt_versions 迁移、命名模板 CRUD、稳定 id、
隐藏内容快照、模型绑定/解绑、跨模型共享绑定与 hash 反查。
"""

import asyncio
import json

import pytest

from app.services import model_prompt as mp


@pytest.fixture(autouse=True)
def _isolated_files(tmp_path, monkeypatch):
    """提示词库与旧版文件都指到临时目录，并清空模块级缓存。"""
    monkeypatch.setattr(mp, "_LIBRARY_FILE", tmp_path / "prompt_library.json")
    monkeypatch.setattr(mp, "_PROMPT_FILE", tmp_path / "prompt_configs.json")
    monkeypatch.setattr(mp, "_VERSIONS_FILE", tmp_path / "prompt_versions.json")
    monkeypatch.setattr(mp, "_cache", {"mtime": None, "data": None})
    monkeypatch.setattr(mp.settings, "ai_analysis_prompt", "系统默认 Prompt")
    return tmp_path


def _write(path, payload) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _read_library() -> dict:
    return json.loads(mp._LIBRARY_FILE.read_text(encoding="utf-8"))


class TestLegacyMigration:
    def test_migrates_current_prompts_and_old_versions_to_hidden_snapshots(self):
        _write(mp._PROMPT_FILE, {"model-a": "模型 A 当前 Prompt", "empty": ""})
        _write(
            mp._VERSIONS_FILE,
            {
                "model-a": [
                    {"prompt": "模型 A 旧版 Prompt", "saved_at": "2026-09-05T22:23:29", "length": 9},
                    {"prompt": "模型 A 当前 Prompt", "saved_at": "2026-12-15T20:37:24", "length": 11},
                ]
            },
        )

        assert mp.get_model_prompt("model-a") == "模型 A 当前 Prompt"
        assert mp._LIBRARY_FILE.exists()

        library = _read_library()
        assert [item["name"] for item in library["prompts"]] == ["model-a 当前提示词"]
        assert library["bindings"] == {"model-a": 1}
        # 旧版 Prompt 与当前 Prompt 均进入隐藏快照；重复内容不重复写
        hashes = {item["content_hash"] for item in library["revisions"]}
        assert hashes == {
            mp.prompt_version("模型 A 当前 Prompt"),
            mp.prompt_version("模型 A 旧版 Prompt"),
        }
        assert mp.resolve_prompt_text_by_hash(mp.prompt_version("模型 A 旧版 Prompt")) == "模型 A 旧版 Prompt"
        # 旧文件保持原样（不破坏用户数据，便于回滚/排查）
        assert json.loads(mp._PROMPT_FILE.read_text(encoding="utf-8")) == {
            "model-a": "模型 A 当前 Prompt",
            "empty": "",
        }

    def test_missing_legacy_files_falls_back_to_system_default(self):
        assert mp.get_model_prompt("missing-model") == "系统默认 Prompt"
        assert mp.is_model_prompt_custom("missing-model") is False
        assert mp.list_prompts() == []
        assert not mp._LIBRARY_FILE.exists()

    def test_corrupt_legacy_files_are_ignored(self):
        mp._PROMPT_FILE.write_text("{坏掉的 JSON", encoding="utf-8")
        mp._VERSIONS_FILE.write_text("not json", encoding="utf-8")
        assert mp.get_model_prompt("m") == "系统默认 Prompt"
        assert mp.list_prompts() == []


class TestPromptCRUD:
    async def test_create_get_list_and_name_validation(self):
        record = await mp.create_prompt("标准分析", note="日常使用", content="Prompt 正文")
        assert record["id"] == 1
        assert record["name"] == "标准分析"
        assert record["content_hash"] == mp.prompt_version("Prompt 正文")
        assert mp.get_prompt(1)["note"] == "日常使用"
        assert [item["id"] for item in mp.list_prompts()] == [1]

        with pytest.raises(mp.PromptNameConflictError):
            await mp.create_prompt("标准分析", content="另一份正文")
        with pytest.raises(mp.PromptValidationError):
            await mp.create_prompt("", content="x")
        with pytest.raises(mp.PromptValidationError):
            await mp.create_prompt("新名称", content="   ")

    async def test_update_keeps_hidden_snapshot_for_old_content(self):
        created = await mp.create_prompt("模板", content="第一版正文")
        updated = await mp.update_prompt(created["id"], name="模板改名", note="新备注", content="第二版正文")

        assert updated["name"] == "模板改名"
        assert updated["note"] == "新备注"
        assert updated["content"] == "第二版正文"
        # 旧正文仍能按 hash 还原（旧分析日志对比依赖）
        assert mp.resolve_prompt_text_by_hash(mp.prompt_version("第一版正文")) == "第一版正文"
        assert mp.resolve_prompt_text_by_hash(mp.prompt_version("第二版正文")) == "第二版正文"
        # 仅改名称/备注且正文未变时不重复追加快照
        before = len(_read_library()["revisions"])
        await mp.update_prompt(created["id"], name="再改一次")
        assert len(_read_library()["revisions"]) == before

    async def test_duplicate_and_delete_guard(self):
        first = await mp.create_prompt("原始模板", content="正文")
        await mp.bind_model_prompt("model-a", first["id"])

        copy = await mp.duplicate_prompt(first["id"])
        assert copy["id"] != first["id"]
        assert copy["name"] == "原始模板 副本"
        assert copy["content"] == "正文"

        with pytest.raises(mp.PromptInUseError) as exc:
            await mp.delete_prompt(first["id"])
        assert "model-a" in str(exc.value)

        await mp.bind_model_prompt("model-a", None)
        await mp.delete_prompt(first["id"])
        assert mp.get_prompt(first["id"]) is None
        # 删除后 id 不复用，历史快照仍可还原旧正文
        later = await mp.create_prompt("新模板", content="新正文")
        assert later["id"] > copy["id"]
        assert mp.resolve_prompt_text_by_hash(mp.prompt_version("正文")) == "正文"

    async def test_delete_missing_and_unknown_binding(self):
        with pytest.raises(mp.PromptNotFoundError):
            await mp.delete_prompt(999)
        with pytest.raises(mp.PromptNotFoundError):
            await mp.bind_model_prompt("m", 999)
        assert mp.get_model_prompt("m") == "系统默认 Prompt"


class TestModelBinding:
    async def test_bind_and_reset_model_prompt(self):
        record = await mp.create_prompt("绑定模板", content="模型 Prompt")
        await mp.bind_model_prompt("model-a", record["id"])

        assert mp.get_model_prompt("model-a") == "模型 Prompt"
        assert mp.is_model_prompt_custom("model-a") is True
        assert mp.get_all_model_prompts() == {"model-a": "模型 Prompt"}
        binding = mp.get_model_prompt_binding("model-a")
        assert binding is not None and binding["id"] == record["id"]

        await mp.bind_model_prompt("model-a", None)
        assert mp.get_model_prompt("model-a") == "系统默认 Prompt"
        assert mp.is_model_prompt_custom("model-a") is False
        assert mp.get_model_prompt_binding("model-a") is None

    async def test_copy_model_prompt_shares_binding(self):
        record = await mp.create_prompt("共享模板", content="共享正文")
        await mp.bind_model_prompt("src", record["id"])
        await mp.copy_model_prompt("src", "dst")

        assert mp.get_model_prompt("dst") == "共享正文"
        assert mp.get_model_prompt_binding("dst")["id"] == record["id"]
        used = mp.list_prompts()[0]["used_by_models"]
        assert used == ["dst", "src"]

        # 源未绑定时不改目标模型
        await mp.copy_model_prompt("unbound-src", "dst2")
        assert mp.get_model_prompt("dst2") == "系统默认 Prompt"

    def test_resolve_prompt_metadata_for_default_template_and_history(self):
        # 直接构造词库，覆盖绑定模板 / 系统默认 / 隐藏快照
        library = mp._empty_library()
        library["prompts"] = [
            {
                "id": 1,
                "name": "命名模板",
                "note": "",
                "content": "模板正文",
                "content_hash": mp.prompt_version("模板正文"),
                "created_at": "t",
                "updated_at": "t",
            }
        ]
        library["revisions"] = [
            {
                "prompt_id": 1,
                "name": "命名模板",
                "content": "旧版正文",
                "content_hash": mp.prompt_version("旧版正文"),
                "created_at": "t",
            }
        ]
        library["bindings"] = {"m": 1}
        library["next_id"] = 2
        mp.atomic_write_json(mp._LIBRARY_FILE, library)
        mp._invalidate_cache()

        assert mp.resolve_prompt_metadata("m", "模板正文") == {
            "prompt_id": 1,
            "prompt_name": "命名模板",
        }
        assert mp.resolve_prompt_metadata("other", "系统默认 Prompt") == {
            "prompt_id": None,
            "prompt_name": "系统默认提示词",
        }
        old_meta = mp.resolve_prompt_metadata("other", "旧版正文")
        assert old_meta["prompt_id"] == 1
        assert old_meta["prompt_name"] == "命名模板"
        assert mp.resolve_prompt_metadata("other", "不存在的正文") == {
            "prompt_id": None,
            "prompt_name": None,
        }

    def test_prompt_label_map_and_corrupt_library_degrade(self):
        library = mp._empty_library()
        library["prompts"] = [
            {
                "id": 1,
                "name": "当前模板",
                "note": "",
                "content": "当前正文",
                "content_hash": mp.prompt_version("当前正文"),
                "created_at": "t",
                "updated_at": "t",
            }
        ]
        library["revisions"] = [
            {
                "prompt_id": 1,
                "name": "历史快照名",
                "content": "历史正文",
                "content_hash": mp.prompt_version("历史正文"),
                "created_at": "t",
            }
        ]
        library["bindings"] = {}
        library["next_id"] = 2
        mp.atomic_write_json(mp._LIBRARY_FILE, library)
        mp._invalidate_cache()
        labels = mp.prompt_label_map()
        assert labels[mp.prompt_version("当前正文")] == "当前模板"
        assert labels[mp.prompt_version("历史正文")] == "历史快照名"
        assert labels[mp.prompt_version("系统默认 Prompt")] == "系统默认提示词"

        mp._LIBRARY_FILE.write_text("{坏掉的 JSON", encoding="utf-8")
        mp._invalidate_cache()
        assert mp.list_prompts() == []
        assert mp.get_model_prompt("m") == "系统默认 Prompt"


class TestPromptLibraryCompatibilityGuards:
    def test_migrates_legacy_flat_prompt_versions_list(self):
        """旧版 prompt_versions.json 顶层平铺 list 也要迁移进隐藏快照。"""
        _write(
            mp._VERSIONS_FILE,
            [
                {"prompt": "平铺旧版 A", "saved_at": "2026-09-01T00:00:00"},
                {"prompt": "平铺旧版 B", "saved_at": "2026-09-02T00:00:00"},
            ],
        )
        assert mp.resolve_prompt_text_by_hash(mp.prompt_version("平铺旧版 A")) == "平铺旧版 A"
        assert mp.resolve_prompt_text_by_hash(mp.prompt_version("平铺旧版 B")) == "平铺旧版 B"
        library = _read_library()
        assert library["prompts"] == []
        assert {rev["name"] for rev in library["revisions"]} == {"旧版历史提示词"}

    async def test_corrupt_library_refuses_writes_and_preserves_file(self):
        corrupt_text = '{"prompts": [{"id": 1, "name": "x", "content": "y"}'  # 截断 JSON
        mp._LIBRARY_FILE.write_text(corrupt_text, encoding="utf-8")
        mp._invalidate_cache()

        assert mp.is_prompt_library_corrupt() is True
        # 读取仍降级可用（不阻断 AI 分析）
        assert mp.list_prompts() == []
        assert mp.get_model_prompt("m") == "系统默认 Prompt"

        with pytest.raises(mp.PromptLibraryCorruptError):
            await mp.create_prompt("新模板", content="新正文")
        with pytest.raises(mp.PromptLibraryCorruptError):
            await mp.bind_model_prompt("m", None)
        with pytest.raises(mp.PromptLibraryCorruptError):
            await mp.copy_model_prompt("src", "dst")
        # 损坏原文件保持原样，未被空库覆盖
        assert mp._LIBRARY_FILE.read_text(encoding="utf-8") == corrupt_text

    async def test_duplicate_explicit_conflict_and_long_auto_name(self):
        first = await mp.create_prompt("模板", content="正文")
        with pytest.raises(mp.PromptNameConflictError):
            await mp.duplicate_prompt(first["id"], "模板")
        long_name = "长" * 100
        long_record = await mp.create_prompt(long_name, content="长模板正文")
        copy = await mp.duplicate_prompt(first["id"])
        assert copy["name"] == "模板 副本"
        second_copy = await mp.duplicate_prompt(first["id"], None)
        assert second_copy["name"] == "模板 副本 2"
        long_copy = await mp.duplicate_prompt(long_record["id"], None)
        assert len(long_copy["name"]) <= 100
        assert long_copy["name"].endswith(" 副本")

    async def test_concurrent_creates_do_not_lose_updates(self):
        results = await asyncio.gather(
            *(mp.create_prompt(f"并发模板{i}", content=f"正文{i}") for i in range(5))
        )
        assert len({item["id"] for item in results}) == 5
        assert {item["name"] for item in mp.list_prompts()} == {
            f"并发模板{i}" for i in range(5)
        }
