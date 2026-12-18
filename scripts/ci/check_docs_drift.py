#!/usr/bin/env python
"""文档漂移检查：把手写文档里「可验证的事实」当断言，与代码对账。

背景
    docs/overview 下的 API参考/数据模型/配置项参考 由代码生成（gen_docs_from_code.py），
    但另外 60+ 篇是手写的。手写文档最容易的腐烂方式不是「写得不好」，而是
    **引用了已经不存在的文件 / 端点**，而没人会去逐条核对。

检查什么（只报「可证明不一致」的，不猜）
    1. 文件路径：反引号里形如 `backend/app/services/x.py` 的仓库相对路径 → 必须存在；
    2. HTTP 端点：同一行里的方法（GET/POST/…）+ `/api/...` 路径 → 必须能在路由代码里
       解析出同一条（参数 `{id}` 归一化为 `{}`，忽略 query）；
    3. 相对链接：`](xxx.md)` 指向的文档必须存在（防改名/移动后留下死链）；
    4. 索引覆盖：docs 下每篇 markdown（含 archive）都要在 docs/文档索引.md 里有链接；
    5. 状态标注：门禁范围内的文档（不含 archive）文首 15 行内必须有「状态」字样。
    其他（配置项、前端路由、表名）暂不检查：误报率高，误报一次就会被整体关掉。

    存在性口径：路径断言与相对链接都以「干净 checkout 会有的文件」为准——
    git 已跟踪且工作区未删的文件 + 未跟踪但未被 .gitignore 排除的文件。
    被 gitignore 的本地私有文件（含真实统计的归档文档、运行时 DB 等）不算通过：
    本机存在不代表 CI 干净 checkout 存在，否则会出现「本机绿、CI 断链」。

范围
    docs/**/*.md（排除 docs/archive 与 docs/decisions：前者是历史快照、按约定不维护）
    + README.md + CLAUDE.md。

用法
    python scripts/ci/check_docs_drift.py            # 门禁模式：不一致 → 退出码 1
    python scripts/ci/check_docs_drift.py --list     # 只打印统计与解析到的端点总数
    python scripts/ci/check_docs_drift.py --stale    # 报告模式：列出「引用代码比文档新」的文档

豁免
    scripts/ci/docs_drift_allowlist.txt，每行 `<kind>\t<claim>\t<原因>`，
    kind ∈ {path, endpoint, doc, index, status}（doc 表示整篇跳过；index/status 的 claim 是文档相对路径）。
原因必填 —— 豁免必须留痕。
"""

from __future__ import annotations

import argparse
from functools import lru_cache
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = Path(__file__).resolve().parent / "docs_drift_allowlist.txt"

# ── 文档集 ──
DOC_GLOBS = ["docs/**/*.md"]
EXTRA_DOCS = ["README.md", "CLAUDE.md"]
EXCLUDED_PARTS = {("docs", "archive"), ("docs", "decisions")}

DOCS_DIR = ROOT / "docs"
INDEX_FILE = DOCS_DIR / "文档索引.md"
STATUS_HEAD_LINES = 15
MD_LINK_RE = re.compile(r"\]\(([^)\s]+?\.md)(?:#[^)]*)?\)")

# ── 文件路径断言 ──
PATH_EXTS = (
    "py|ts|tsx|vue|js|mjs|cjs|sh|bat|ps1|json|md|css|scss|sql|toml|yml|yaml|txt|db|exe"
)
PATH_RE = re.compile(
    rf"(?<![\w\-/])(?P<p>(?:backend|web|mobile|scripts|browser-extension|shared|face-service|docs)"
    rf"/[A-Za-z0-9_./\-]*[A-Za-z0-9_\-]\.(?:{PATH_EXTS}))\b"
)

# ── 端点断言 ──
METHOD_RE = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE)\b")
API_PATH_RE = re.compile(r"(?<![\w/])(?P<p>/api/[A-Za-z0-9_/{}:.\-]*(?:\?[^\s`'\"|)]*)?)")
PARAM_RE = re.compile(r"\{[^{}]*\}")
INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


# ────────────────────────── 干净 checkout 口径 ──────────────────────────


def _git_paths(args: list[str]) -> set[str]:
    """执行 `git ls-files` 类命令，返回 NUL 分隔的仓库相对路径集合。"""
    out = subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, check=True, timeout=20
    )
    return {p for p in out.stdout.decode("utf-8", "replace").split("\0") if p}


@lru_cache(maxsize=1)
def clean_checkout_paths() -> frozenset[str] | None:
    """干净 checkout 会存在的仓库路径（含隐含目录）；git 不可用时返回 None。

    组成：tracked 且工作区未删的文件 + 未跟踪但未被 .gitignore 排除的文件。
    gitignore 的本地私有文件（含真实统计的归档文档、运行时 DB 等）不算——
    本机存在不能代表 CI 干净 checkout 能通过。
    """
    try:
        tracked = _git_paths(["ls-files", "-z"])
        deleted = _git_paths(["ls-files", "-z", "--deleted"])
        untracked = _git_paths(["ls-files", "-z", "--others", "--exclude-standard"])
    except (OSError, subprocess.SubprocessError):
        return None
    files = (tracked - deleted) | untracked
    paths = set(files)
    for rel in files:
        parts = rel.split("/")
        for i in range(1, len(parts)):
            paths.add("/".join(parts[:i]))
    return frozenset(paths)


def path_in_clean_checkout(path: Path, clean: frozenset[str] | None = None) -> bool:
    """路径是否会在干净 checkout 存在；仓库外路径退回 filesystem 判断。"""
    if clean is None:
        clean = clean_checkout_paths()
    if clean is None:
        return path.exists()
    try:
        rel = path.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return path.exists()
    return rel in clean


def normalize_endpoint(method: str, path: str) -> str:
    """归一化端点：去 query、去尾斜杠、路径参数统一成 {}。"""
    path = path.split("?", 1)[0].rstrip("/")
    path = PARAM_RE.sub("{}", path)
    if not path.startswith("/"):
        path = "/" + path
    return f"{method.upper()} {path}"


# ────────────────────────── 从代码解析端点 ──────────────────────────

ROUTER_DECL_RE = re.compile(
    r"^(?P<var>\w+)\s*=\s*APIRouter\(\s*(?:[^)]*?prefix\s*=\s*[\"'](?P<prefix>[^\"']*)[\"'])?",
    re.MULTILINE,
)
ROUTE_DECORATOR_RE = re.compile(
    r"@(?P<var>\w+)\.(?P<method>get|post|put|patch|delete|websocket)\(\s*[\"'](?P<path>[^\"']*)[\"']"
)
INCLUDE_RE = re.compile(
    r"(?P<outer>\w+)\.include_router\(\s*(?P<mod>\w+)\.(?P<var>\w+)"
    r"(?:\s*,\s*prefix\s*=\s*[\"'](?P<prefix>[^\"']*)[\"'])?"
)


def _router_decls(path: Path) -> dict[str, str]:
    """文件内每个 router 变量的自身前缀（无 prefix → 空串）。"""
    out: dict[str, str] = {}
    text = path.read_text(encoding="utf-8", errors="replace")
    for m in ROUTER_DECL_RE.finditer(text):
        out[m.group("var")] = m.group("prefix") or ""
    return out


def _enclosing_prefixes() -> dict[str, str]:
    """模块 → 被聚合时额外加在前面的前缀（依赖 include 链，按 BFS 逐层传递）。

    例：main 包含 ai（ai 自己声明 /api/ai），ai 又包含 ai_models（自身无前缀）
        → ai_models 的路由前缀是 /api/ai；quality_learner 自身声明 /quality-learner
        → 最终 /api/ai/quality-learner（聚合前缀在前，自身前缀在后）。
    """
    routers_dir = ROOT / "backend/app/routers"
    enclosing: dict[str, str] = {}
    edges: list[tuple[str, str, str, str]] = []  # (父文件stem, 外层var, 子模块, 参数prefix)
    for path in list(routers_dir.glob("*.py")) + [ROOT / "backend/app/main.py"]:
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in INCLUDE_RE.finditer(text):
            edges.append((path.stem, m.group("outer"), m.group("mod"), m.group("prefix") or ""))

    decls = {p.stem: _router_decls(p) for p in routers_dir.glob("*.py")}
    decls["main"] = {"app": ""}
    changed = True
    while changed:  # 迭代到稳定：链深只有 1~2 层，循环次数极少
        changed = False
        for parent, outer, child, arg_prefix in edges:
            base = enclosing.get(parent, "") + decls.get(parent, {}).get(outer, "") + arg_prefix
            if enclosing.get(child) != base:
                enclosing[child] = base
                changed = True
    return enclosing


def collect_endpoints() -> set[str]:
    """解析全部已注册端点（含 websocket 与 main.py 上的 app 路由），归一化 `METHOD /path`。"""
    enclosing = _enclosing_prefixes()
    routers_dir = ROOT / "backend/app/routers"
    found: set[str] = set()

    def add(base: str, method: str, route_path: str) -> None:
        method = method.upper()
        if method == "WEBSOCKET":
            method = "GET"  # 文档里写 /ws 不带方法，按 GET 归并
        full = (base + route_path) or "/"
        full = re.sub(r"/{2,}", "/", full)
        found.add(normalize_endpoint(method, full))

    for path in routers_dir.glob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        decls = _router_decls(path)
        base_of = enclosing.get(path.stem, "")
        for m in ROUTE_DECORATOR_RE.finditer(text):
            var = m.group("var")
            if var not in decls and var != "app":
                continue
            add(base_of + decls.get(var, ""), m.group("method"), m.group("path"))

    # main.py 上直接挂在 app 的路由（如 @app.get("/api/health")）
    main = (ROOT / "backend/app/main.py").read_text(encoding="utf-8", errors="replace")
    for m in ROUTE_DECORATOR_RE.finditer(main):
        if m.group("var") == "app":
            add("", m.group("method"), m.group("path"))
    return found


# ────────────────────────── 扫描文档 ──────────────────────────


def iter_docs() -> list[Path]:
    clean = clean_checkout_paths()
    docs: list[Path] = []
    for pattern in DOC_GLOBS:
        for p in ROOT.glob(pattern):
            rel_parts = p.relative_to(ROOT).parts
            if any(rel_parts[:2] == excluded for excluded in EXCLUDED_PARTS):
                continue
            docs.append(p)
    for rel in EXTRA_DOCS:
        p = ROOT / rel
        if p.exists():
            docs.append(p)
    return sorted({p for p in docs if path_in_clean_checkout(p, clean)})


def extract_md_links(text: str) -> list[str]:
    """提取 markdown 里的相对 .md 链接目标（原样，未解析）。"""
    return MD_LINK_RE.findall(text)


def has_status_header(text: str) -> bool:
    """文首 STATUS_HEAD_LINES 行内是否有「状态」字样（状态标注约定）。"""
    return "状态" in "\n".join(text.splitlines()[:STATUS_HEAD_LINES])


def iter_all_doc_files() -> list[Path]:
    """docs 下全部 markdown（含 archive；排除 decisions 与索引自身）。"""
    clean = clean_checkout_paths()
    out: list[Path] = []
    for p in DOCS_DIR.rglob("*.md"):
        rel = p.relative_to(ROOT).parts
        if rel[:2] == ("docs", "decisions"):
            continue
        if p == INDEX_FILE:
            continue
        out.append(p)
    return sorted(p for p in out if path_in_clean_checkout(p, clean))


def find_broken_links(docs: list[Path]) -> list[str]:
    bad: list[str] = []
    for doc in docs:
        for tgt in extract_md_links(doc.read_text(encoding="utf-8", errors="replace")):
            if tgt.startswith(("http://", "https://", "/", "mailto:")):
                continue
            # Markdown 链接里的中文/空格可能被 URL 编码（%E6%96%87），按解码后的路径判断
            resolved = (doc.parent / unquote(tgt)).resolve()
            if not path_in_clean_checkout(resolved):
                bad.append(f"{doc.relative_to(ROOT).as_posix()} -> {tgt}")
    return sorted(set(bad))


def find_index_gaps(skip_docs: set[str], allow_index: set[str]) -> list[str]:
    """docs 下每篇文档（含 archive）都必须在 docs/文档索引.md 中有链接。"""
    index_text = INDEX_FILE.read_text(encoding="utf-8", errors="replace") if INDEX_FILE.exists() else ""
    targets = {(INDEX_FILE.parent / tgt).resolve() for tgt in extract_md_links(index_text)}
    gaps: list[str] = []
    for doc in iter_all_doc_files():
        rel = doc.relative_to(ROOT).as_posix()
        if rel in skip_docs or rel in allow_index:
            continue
        if doc.resolve() not in targets:
            gaps.append(rel)
    return gaps


def find_status_gaps(docs: list[Path], skip_docs: set[str], allow_status: set[str]) -> list[str]:
    """门禁范围内的 docs 文档（不含 archive/decisions/README/CLAUDE/索引）文首必须有状态标注。"""
    gaps: list[str] = []
    for doc in docs:
        parts = doc.relative_to(ROOT).parts
        if parts[0] != "docs" or parts[:2] == ("docs", "archive") or parts[:2] == ("docs", "decisions"):
            continue
        if doc == INDEX_FILE:
            continue
        rel = doc.relative_to(ROOT).as_posix()
        if rel in skip_docs or rel in allow_status:
            continue
        if not has_status_header(doc.read_text(encoding="utf-8", errors="replace")):
            gaps.append(rel)
    return sorted(gaps)


def extract_claims(text: str) -> tuple[list[tuple[int, str]], list[tuple[int, str, str]]]:
    """返回 (路径断言[(行号, 路径)], 端点断言[(行号, 方法, 路径)])。

    端点只认「同一行里方法 + /api 路径」；表格行 `| POST | /api/x |` 与
    `` `POST /api/x` `` 都满足。代码围栏内不跳过：示例里的端点同样是事实断言。
    """
    paths: list[tuple[int, str]] = []
    endpoints: list[tuple[int, str, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for code in INLINE_CODE_RE.findall(line):
            for m in PATH_RE.finditer(code):
                claim = m.group("p")
                if "*" in claim or "<" in claim or "…" in claim:
                    continue
                paths.append((lineno, claim))
        # 只认「方法出现在路径之前 60 字符内」的配对：跨句配对（POST 提交…轮询 GET /x）
        # 与把前缀当端点（`/api/ai` 前缀）都靠这条规则排除。
        for m in API_PATH_RE.finditer(line):
            window = line[: m.start()]
            method = None
            for mm in METHOD_RE.finditer(window):
                if m.start() - mm.end() <= 60:
                    method = mm.group(1)
            if method:
                endpoints.append((lineno, method, m.group("p")))
    return paths, endpoints


def load_allowlist() -> tuple[set[str], set[str], set[str], set[str], set[str]]:
    """返回 (路径豁免, 端点豁免, 整篇跳过文档, 索引豁免, 状态豁免)；文件不存在等于无豁免。"""
    paths: set[str] = set()
    endpoints: set[str] = set()
    docs: set[str] = set()
    index_allow: set[str] = set()
    status_allow: set[str] = set()
    if not ALLOWLIST.exists():
        return paths, endpoints, docs, index_allow, status_allow
    for raw in ALLOWLIST.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 3 or not parts[2].strip():
            print(f"[warn] 豁免行格式不对（需 kind/claim/原因 三段且原因非空）：{line}", file=sys.stderr)
            continue
        kind, claim = parts[0].strip(), parts[1].strip()
        if kind == "path":
            paths.add(claim)
        elif kind == "endpoint":
            endpoints.add(claim)
        elif kind == "doc":
            docs.add(claim.replace("\\", "/"))
        elif kind == "index":
            index_allow.add(claim.replace("\\", "/"))
        elif kind == "status":
            status_allow.add(claim.replace("\\", "/"))
        else:
            print(f"[warn] 未知豁免类型 {kind}：{line}", file=sys.stderr)
    return paths, endpoints, docs, index_allow, status_allow


def _last_commit_date(path: Path) -> str:
    """文件最后一次提交日期（YYYY-MM-DD）；未跟踪/无仓库返回空串。"""
    try:
        out = subprocess.run(
            ["git", "log", "-1", "--format=%cs", "--", str(path.relative_to(ROOT))],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def stale_report(docs: list[Path]) -> int:
    """报告模式：文档引用的源文件，最近提交晚于文档本身 → 可能已过期。"""
    rows: list[tuple[str, str, str]] = []
    for doc in docs:
        text = doc.read_text(encoding="utf-8", errors="replace")
        cited = {claim for _, claim in extract_claims(text)[0]}
        src = sorted(c for c in cited if not c.startswith("docs/"))
        if not src:
            continue
        doc_date = _last_commit_date(doc)
        if not doc_date:
            continue
        newest = ""
        newest_file = ""
        for rel in src:
            d = _last_commit_date(ROOT / rel)
            if d > newest:
                newest, newest_file = d, rel
        if newest and newest > doc_date:
            rows.append((str(doc.relative_to(ROOT)), doc_date, f"{newest} {newest_file}"))
    if not rows:
        print("没有「引用代码比文档新」的文档。")
        return 0
    print(f"可能过期的文档 {len(rows)} 篇（引用代码在文档之后有改动，需人工确认）：")
    for doc_rel, doc_date, src in rows:
        print(f"  {doc_rel}\n      文档最后更新 {doc_date}；引用代码最近改动 {src}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="手写文档与代码的漂移检查")
    parser.add_argument("--list", action="store_true", help="只打印统计，不做断言")
    parser.add_argument("--stale", action="store_true", help="报告可能过期的文档（不失败）")
    parser.add_argument("--quiet", action="store_true", help="成功时不打印摘要")
    args = parser.parse_args(argv)

    docs = iter_docs()
    endpoints = collect_endpoints()

    if args.list:
        print(f"文档 {len(docs)} 篇；从代码解析到端点 {len(endpoints)} 个")
        for ep in sorted(endpoints)[:10]:
            print(f"  {ep}")
        return 0

    if args.stale:
        return stale_report(docs)

    allow_paths, allow_endpoints, skip_docs, allow_index, allow_status = load_allowlist()
    missing_paths: list[str] = []
    missing_endpoints: list[str] = []
    path_claims = 0
    endpoint_claims = 0

    for doc in docs:
        rel = doc.relative_to(ROOT).as_posix()
        if rel in skip_docs:
            continue
        text = doc.read_text(encoding="utf-8", errors="replace")
        paths, eps = extract_claims(text)
        for lineno, claim in paths:
            path_claims += 1
            if claim in allow_paths:
                continue
            if not path_in_clean_checkout(ROOT / claim):
                missing_paths.append(f"{rel}:{lineno}  {claim}")
        for lineno, method, path in eps:
            endpoint_claims += 1
            norm = normalize_endpoint(method, path)
            if norm in allow_endpoints or path in allow_endpoints:
                continue
            if norm not in endpoints:
                missing_endpoints.append(f"{rel}:{lineno}  {norm}")

    missing_paths = sorted(set(missing_paths))
    missing_endpoints = sorted(set(missing_endpoints))
    broken_links = find_broken_links(docs)
    index_gaps = find_index_gaps(skip_docs, allow_index)
    status_gaps = find_status_gaps(docs, skip_docs, allow_status)
    total = (
        len(missing_paths)
        + len(missing_endpoints)
        + len(broken_links)
        + len(index_gaps)
        + len(status_gaps)
    )

    if total:
        print(
            f"[FAIL] 文档检查未通过 {total} 处（路径断言 {path_claims} / 端点断言 {endpoint_claims}；"
            f"断链 {len(broken_links)} / 未入索引 {len(index_gaps)} / 缺状态 {len(status_gaps)}）"
        )
        if missing_paths:
            print(f"\n引用了不存在的文件（{len(missing_paths)}）：")
            for row in missing_paths:
                print(f"  {row}")
        if missing_endpoints:
            print(f"\n引用了不存在的端点（{len(missing_endpoints)}）：")
            for row in missing_endpoints:
                print(f"  {row}")
        if broken_links:
            print(f"\n失效的相对链接（{len(broken_links)}）：")
            for row in broken_links:
                print(f"  {row}")
        if index_gaps:
            print(f"\n未在 docs/文档索引.md 登记的文档（{len(index_gaps)}）：")
            for row in index_gaps:
                print(f"  {row}")
        if status_gaps:
            print(f"\n文首缺「状态」标注的文档（{len(status_gaps)}）：")
            for row in status_gaps:
                print(f"  {row}")
        print(
            "\n处理方式：改文档指向真实文件/端点、补链接/索引/状态行；"
            "确实有意保留的（历史说明、已下线能力、外部服务）"
            f"写入 {ALLOWLIST.relative_to(ROOT)} 并写清原因。"
        )
        return 1

    if not args.quiet:
        print(
            f"文档检查通过：{len(docs)} 篇文档，路径断言 {path_claims} 条、端点断言 {endpoint_claims} 条，"
            f"断链 0、索引覆盖 {len(iter_all_doc_files())} 篇、状态标注齐全。"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
