#!/usr/bin/env python
"""文档漂移检查：把手写文档里「可验证的事实」当断言，与代码对账。

背景
    docs/overview 下的 API参考/数据模型/配置项参考 由代码生成（gen_docs_from_code.py），
    但另外 60+ 篇是手写的。手写文档最容易的腐烂方式不是「写得不好」，而是
    **引用了已经不存在的文件 / 端点**，而没人会去逐条核对。

检查什么（只报「可证明不一致」的，不猜）
    1. 文件路径：反引号里形如 `backend/app/services/x.py` 的仓库相对路径 → 必须存在；
    2. HTTP 端点：同一行里的方法（GET/POST/…）+ `/api/...` 路径 → 必须能在路由代码里
       解析出同一条（路径参数 `{id}` 归一化为 `{}`，忽略 query）。
    其他（配置项、前端路由、表名）暂不检查：误报率高，误报一次就会被整体关掉。

范围
    docs/**/*.md（排除 docs/archive 与 docs/decisions：前者是历史快照、按约定不维护）
    + README.md + CLAUDE.md。

用法
    python scripts/ci/check_docs_drift.py            # 门禁模式：不一致 → 退出码 1
    python scripts/ci/check_docs_drift.py --list     # 只打印统计与解析到的端点总数
    python scripts/ci/check_docs_drift.py --stale    # 报告模式：列出「引用代码比文档新」的文档

豁免
    scripts/ci/docs_drift_allowlist.txt，每行 `<kind>\t<claim>\t<原因>`，
    kind ∈ {path, endpoint, doc}（doc 表示整篇跳过）。原因必填 —— 豁免必须留痕。
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = Path(__file__).resolve().parent / "docs_drift_allowlist.txt"

# ── 文档集 ──
DOC_GLOBS = ["docs/**/*.md"]
EXTRA_DOCS = ["README.md", "CLAUDE.md"]
EXCLUDED_PARTS = {("docs", "archive"), ("docs", "decisions")}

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
    return sorted(set(docs))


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


def load_allowlist() -> tuple[set[str], set[str], set[str]]:
    """返回 (路径豁免, 端点豁免, 整篇跳过文档)；文件不存在等于无豁免。"""
    paths: set[str] = set()
    endpoints: set[str] = set()
    docs: set[str] = set()
    if not ALLOWLIST.exists():
        return paths, endpoints, docs
    for raw in ALLOWLIST.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            print(f"[warn] 豁免行格式不对（需 kind/claim/原因 三段）：{line}", file=sys.stderr)
            continue
        kind, claim = parts[0].strip(), parts[1].strip()
        if kind == "path":
            paths.add(claim)
        elif kind == "endpoint":
            endpoints.add(claim)
        elif kind == "doc":
            docs.add(claim.replace("\\", "/"))
        else:
            print(f"[warn] 未知豁免类型 {kind}：{line}", file=sys.stderr)
    return paths, endpoints, docs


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

    allow_paths, allow_endpoints, skip_docs = load_allowlist()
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
            if not (ROOT / claim).exists():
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
    total = len(missing_paths) + len(missing_endpoints)

    if total:
        print(f"[FAIL] 文档与代码不一致 {total} 处（路径 {path_claims} 条断言 / 端点 {endpoint_claims} 条断言）")
        if missing_paths:
            print(f"\n引用了不存在的文件（{len(missing_paths)}）：")
            for row in missing_paths:
                print(f"  {row}")
        if missing_endpoints:
            print(f"\n引用了不存在的端点（{len(missing_endpoints)}）：")
            for row in missing_endpoints:
                print(f"  {row}")
        print(
            "\n处理方式：改文档指向真实文件/端点；确实有意保留的（历史说明、已下线能力）"
            f"写入 {ALLOWLIST.relative_to(ROOT)} 并写清原因。"
        )
        return 1

    if not args.quiet:
        print(
            f"文档漂移检查通过：{len(docs)} 篇文档，路径断言 {path_claims} 条、"
            f"端点断言 {endpoint_claims} 条，全部命中代码。"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
