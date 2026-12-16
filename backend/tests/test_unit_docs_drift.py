"""文档漂移检查（``scripts/ci/check_docs_drift.py``）的单元测试。

这一项门禁决定「文档能不能在改代码后保持可信」：判太松等于没有，判太严会误报→
整项被关掉。所以把三件事固化成用例：
1. 端点解析（前缀聚合链、一个文件多个 router、路径参数归一化）；
2. 文档断言提取（同一行方法+路径、跨句不配对、带连字符的路径不误判）；
3. 豁免清单解析（缺原因的行不静默吞掉）。

注意：不在这里跑全量扫描（那会依赖仓库当前状态、也慢）；全量由门禁本身执行。
"""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "check_docs_drift", ROOT / "scripts" / "ci" / "check_docs_drift.py"
)
assert _SPEC is not None and _SPEC.loader is not None
check_docs_drift = importlib.util.module_from_spec(_SPEC)
sys.modules["check_docs_drift"] = check_docs_drift
_SPEC.loader.exec_module(check_docs_drift)


def test_normalize_endpoint_unifies_params_and_query():
    assert (
        check_docs_drift.normalize_endpoint("post", "/api/bloggers/{blogger_id}/random?x=1")
        == "POST /api/bloggers/{}/random"
    )
    assert check_docs_drift.normalize_endpoint("GET", "/api/tasks/") == "GET /api/tasks"
    assert (
        check_docs_drift.normalize_endpoint("get", "/api/ai/models/{model_name:path}/detail")
        == "GET /api/ai/models/{}/detail"
    )


def test_collect_endpoints_resolves_nested_prefixes():
    """聚合链：main → ai（/api/ai）→ quality_learner（/quality-learner）。"""
    endpoints = check_docs_drift.collect_endpoints()
    assert "GET /api/ai/quality-learner/status" in endpoints
    # 一个文件里两个 router（face_scan / match_router）都要解析到
    assert "POST /api/face-scan/start" in endpoints
    assert any(ep.startswith("POST /api/face-match/") for ep in endpoints)
    # 路径参数已归一化
    assert "GET /api/tasks/{}" in endpoints
    # websocket 按 GET 归并
    assert "GET /ws" in endpoints


def test_extract_claims_pairs_method_with_nearest_path():
    text = (
        "> 重型任务：`POST` 提交秒回 task_id，前端轮询 `GET /api/tasks/{id}` 读取结果。",
        "- `POST /api/bloggers/{id}/face-candidates` 触发候选",
    )
    _, endpoints = check_docs_drift.extract_claims(text[0])
    # 只有 GET 在路径前 60 字符内：POST 不能被错配到这个路径
    assert endpoints == [(1, "GET", "/api/tasks/{id}")]

    _, endpoints2 = check_docs_drift.extract_claims(text[1])
    assert endpoints2 == [(1, "POST", "/api/bloggers/{id}/face-candidates")]


def test_extract_claims_ignores_paths_glued_to_words_and_ignores_globs():
    paths, _ = check_docs_drift.extract_claims(
        "插件用 `content-scripts/extract-images.js`；通配 `backend/app/services/*.py` 不算断言"
    )
    assert paths == []


def test_extract_claims_finds_repo_paths_but_not_docs_links():
    paths, _ = check_docs_drift.extract_claims(
        "改 `backend/app/services/video_service.py`；见 [索引](../文档索引.md)。"
    )
    assert ("backend/app/services/video_service.py" in [p for _, p in paths]) is True


def test_load_allowlist_requires_reason(tmp_path, capsys):
    allow = tmp_path / "allow.txt"
    allow.write_text(
        "# 注释\n"
        "path\tmobile/utils/theme.ts\t假设性表述\n"
        "endpoint\tGET /api/ps\tOllama 原生接口\n"
        "path\tbroken/line-without-reason\n",
        encoding="utf-8",
    )
    original = check_docs_drift.ALLOWLIST
    try:
        check_docs_drift.ALLOWLIST = allow
        paths, endpoints, docs, allow_index, allow_status = check_docs_drift.load_allowlist()
    finally:
        check_docs_drift.ALLOWLIST = original

    assert "mobile/utils/theme.ts" in paths
    assert "GET /api/ps" in endpoints
    assert docs == set()
    assert allow_index == set()
    assert allow_status == set()
    # 缺原因的行既不吞掉也不生效，且要有警告（否则豁免会悄悄失效）
    assert "格式不对" in capsys.readouterr().err


def test_extract_md_links_and_broken_link_detection(tmp_path):
    md = tmp_path / "a.md"
    md.write_text(
        "见 [b](b.md) 与 [外链](https://example.com/x.md)、[锚](#x)、[目录](../docs/c.md)",
        encoding="utf-8",
    )
    links = check_docs_drift.extract_md_links(md.read_text(encoding="utf-8"))
    assert "b.md" in links and "../docs/c.md" in links


def test_has_status_header_only_checks_first_lines(tmp_path):
    ok = "# 标题\n\n> **状态**：现行\n"
    assert check_docs_drift.has_status_header(ok) is True
    no = "# 标题\n" + "\n" * 30 + "状态 在很后面\n"
    assert check_docs_drift.has_status_header(no) is False


def test_clean_checkout_paths_excludes_gitignored_local_files():
    """干净 checkout 口径：tracked 文件/目录在，gitignore 的本地私有文件不在。"""
    clean = check_docs_drift.clean_checkout_paths()
    assert clean is not None, "测试必须在 git 仓库内运行"
    assert "docs/文档索引.md" in clean
    assert "docs" in clean
    # 运行时 SQLite 主库在 .gitignore 里：本机可能存在，但 CI clean checkout 没有
    assert "backend/fashion_inspo.db" not in clean


def test_iter_docs_excludes_gitignored_local_docs(tmp_path, monkeypatch):
    """本机 ignored 的私有文档不参与扫描（CI 干净 checkout 里它不存在）。"""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("# 公开\n", encoding="utf-8")
    (docs / "private.md").write_text("# 私有\n", encoding="utf-8")
    monkeypatch.setattr(check_docs_drift, "ROOT", tmp_path)
    monkeypatch.setattr(
        check_docs_drift,
        "clean_checkout_paths",
        lambda: frozenset({"docs", "docs/a.md"}),
    )

    rels = [p.relative_to(tmp_path).as_posix() for p in check_docs_drift.iter_docs()]

    assert rels == ["docs/a.md"]


def test_broken_links_treat_gitignored_local_files_as_missing(tmp_path, monkeypatch):
    """回归 2026-12-16 run #49799313728：链接到 gitignore 的本地私有文档必须报断链。

    本机文件还在所以旧逻辑会假绿，CI 干净 checkout 没有该文件 → 断链失败。
    """
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "private.md").write_text("# 私有\n", encoding="utf-8")
    doc = docs / "a.md"
    doc.write_text("依据见 [数据库容量评估](private.md)。\n", encoding="utf-8")
    monkeypatch.setattr(check_docs_drift, "ROOT", tmp_path)
    monkeypatch.setattr(
        check_docs_drift,
        "clean_checkout_paths",
        lambda: frozenset({"docs", "docs/a.md"}),
    )

    assert check_docs_drift.find_broken_links([doc]) == ["docs/a.md -> private.md"]

    # 目标在干净 checkout 里（tracked 或未忽略的新文件）→ 不误报
    (docs / "b.md").write_text("# 公开\n", encoding="utf-8")
    doc.write_text("见 [公开](b.md)。\n", encoding="utf-8")
    monkeypatch.setattr(
        check_docs_drift,
        "clean_checkout_paths",
        lambda: frozenset({"docs", "docs/a.md", "docs/b.md"}),
    )
    assert check_docs_drift.find_broken_links([doc]) == []


def test_path_in_clean_checkout_falls_back_for_external_paths(tmp_path):
    """仓库外路径（如临时目录产物）仍按 filesystem 判断，不因 clean 集合而误报。"""
    outside = tmp_path / "note.md"
    outside.write_text("# x\n", encoding="utf-8")
    assert check_docs_drift.path_in_clean_checkout(outside) is True
    assert check_docs_drift.path_in_clean_checkout(tmp_path / "missing.md") is False
