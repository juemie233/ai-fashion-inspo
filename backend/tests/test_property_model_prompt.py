"""提示词库（``services.model_prompt``）纯函数归一/版本计算属性测试（Hypothesis）。

覆盖 prompt_version 空值与哈希、提示词/历史版本/整库的容错归一、去重与幂等。
"""

from __future__ import annotations

import hashlib

from hypothesis import example, given, strategies as st

from app.services.model_prompt import (
    _empty_library,
    _normalize_library,
    _normalize_prompt,
    _normalize_revision,
    prompt_version,
)
from property_strategies import json_value


@given(st.text(max_size=200))
@example("")
@example("白色衬衫")
def test_prompt_version_contract(prompt: str):
    out = prompt_version(prompt)
    if not prompt:
        assert out == ""
        return
    assert out == hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:8]
    assert len(out) == 8
    assert all(char in "0123456789abcdef" for char in out)
    assert prompt_version(prompt) == out


@given(json_value)
@example({"id": 1, "content": "白色衬衫"})
@example({"id": 2, "name": "  ", "content": "法式穿搭", "note": 3})
@example({"id": 3, "content": ""})
@example({"id": True, "content": "x"})
def test_normalize_prompt_contract(raw: object):
    out = _normalize_prompt(raw)
    if out is None:
        if isinstance(raw, dict):
            raw_id = raw.get("id")
            content = raw.get("content")
            assert not (
                isinstance(raw_id, int)
                and not isinstance(raw_id, bool)
                and raw_id > 0
                and isinstance(content, str)
                and content
            )
        return
    assert isinstance(out["id"], int) and not isinstance(out["id"], bool)
    assert out["id"] > 0
    assert isinstance(out["content"], str) and out["content"]
    assert out["name"].strip() == out["name"] and out["name"]
    assert out["name"] != ""
    assert isinstance(out["note"], str)
    assert out["content_hash"] == prompt_version(out["content"])
    assert isinstance(out["created_at"], str) and out["created_at"]
    assert isinstance(out["updated_at"], str) and out["updated_at"]
    assert _normalize_prompt(out) == out


@given(json_value)
@example({"content": "历史提示词"})
@example({"prompt_id": 2, "name": "旧版", "content": "旧内容"})
@example({"prompt_id": True, "content": "x"})
@example({"content": ""})
def test_normalize_revision_contract(raw: object):
    out = _normalize_revision(raw)
    if out is None:
        return
    assert isinstance(out["content"], str) and out["content"]
    assert out["prompt_id"] is None or (
        isinstance(out["prompt_id"], int) and not isinstance(out["prompt_id"], bool) and out["prompt_id"] > 0
    )
    assert isinstance(out["name"], str) and out["name"]
    assert out["content_hash"] == prompt_version(out["content"])
    assert isinstance(out["created_at"], str)
    assert _normalize_revision(out) == out


@given(json_value)
@example(
    {
        "version": 99,
        "next_id": 1,
        "prompts": [
            {"id": 1, "content": "提示词一"},
            {"id": 1, "content": "重复 id"},
            {"id": 2, "content": "提示词二"},
        ],
        "revisions": [{"content": "历史"}],
        "bindings": {"m1": 1, "m2": 999, "": 1, 3: 1},
    }
)
def test_normalize_library_contract_and_idempotence(raw: object):
    out = _normalize_library(raw)
    assert isinstance(out, dict)
    assert set(out) == {"version", "next_id", "prompts", "revisions", "bindings"}
    assert out["version"] == 1
    ids = [prompt["id"] for prompt in out["prompts"]]
    assert len(ids) == len(set(ids))
    assert all(isinstance(prompt_id, int) and prompt_id > 0 for prompt_id in ids)
    assert out["next_id"] >= max(ids, default=0) + 1
    assert out["next_id"] >= 1
    assert isinstance(out["revisions"], list)
    assert isinstance(out["bindings"], dict)
    for model, prompt_id in out["bindings"].items():
        assert isinstance(model, str) and model
        assert prompt_id in ids
    assert _normalize_library(out) == out


def test_normalize_library_fixed_cases():
    for raw in (None, [], "not a dict", {}):
        assert _normalize_library(raw) == _empty_library()
    raw = {
        "next_id": 1,
        "prompts": [{"id": 5, "content": "x"}],
        "bindings": {"m": 5, "bad": 6},
    }
    out = _normalize_library(raw)
    assert [prompt["id"] for prompt in out["prompts"]] == [5]
    assert out["next_id"] == 6
    assert out["bindings"] == {"m": 5}
