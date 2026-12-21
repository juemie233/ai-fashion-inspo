#!/usr/bin/env python3
"""门禁影响图：用静态依赖图和反向可达选择受影响的测试文件。

为什么需要
----------
路径作用域只能回答「要不要跑后端/前端门禁」，但只要改了一个后端 service，
现有门禁仍会跑完整 6000+ 条 pytest（约 10 分钟），改一个前端组件也会跑完
3000+ 条 vitest。这里把仓库源码的「导入关系」建成有向图：

- 顶点：后端 Python 文件、前端 TS/Vue 文件（含测试文件）；
- 边：``文件 A 导入 文件 B``，因此反向边 ``B → A`` 表示「B 改变会影响 A」；
- 查询：从改动文件沿反向边做 BFS/DFS 闭包，再取闭包中的测试文件。

为了不因动态依赖漏测，后端还会把测试里的 ``/api/...`` 请求路径映射到
``APIRouter`` 模块（图上的另一层关系），并把使用 ``client`` 却解析不出
URL 的测试作为保守集合加入；核心文件（main/config/database/models/worker/
conftest 等）或影响测试超过阈值时，仍回退全量测试。

本模块只做静态分析（Python AST + 简单 TS/Vue import 正则），不导入后端应用、
不执行测试、不写文件；由 ``gate_scope.py`` 调用，结果用于本地门禁和 CI
选择「受影响测试子集」。分析失败一律由调用方回退全量，绝不静默放行。
"""

from __future__ import annotations

import ast
import posixpath
import re
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]

# 改动这些后端文件时，依赖图无法证明影响范围足够小：强制全量 pytest + 覆盖率。
BACKEND_FULL_SUITE_FILES: frozenset[str] = frozenset(
    {
        "backend/app/main.py",
        "backend/app/config.py",
        "backend/app/config_constants.py",
        "backend/app/background_tasks.py",
        "backend/app/logging_config.py",
        "backend/app/database.py",
        "backend/app/db_migrations.py",
        "backend/app/exceptions.py",
        "backend/app/utils/auth.py",
        "backend/app/worker.py",
        "backend/app/worker_claim.py",
        "backend/app/worker_heartbeat.py",
        "backend/app/routers/__init__.py",
        "backend/app/services/__init__.py",
        "backend/app/services/model_prompt.py",
        "backend/app/services/inspiration_query.py",
        "backend/app/services/person/base.py",
        "backend/app/services/vector/store.py",
        "backend/app/services/vector/embedding.py",
        "backend/app/services/f2/common.py",
        "backend/app/services/scraper/cookie_verify.py",
        "backend/app/services/task_runner.py",
        "backend/app/routers/ai.py",
        "backend/tests/conftest.py",
        "backend/pytest.ini",
        "backend/.coveragerc",
        "backend/requirements.txt",
        "backend/requirements-dev.txt",
        "backend/pyproject.toml",
    }
)
BACKEND_FULL_SUITE_PREFIXES: tuple[str, ...] = (
    "backend/app/models/",
    "backend/alembic/",
)

# 影响测试数达到该比例时回退全量：此时精确执行省不了多少时间，反而增加漏测风险。
BACKEND_TARGETED_MAX_RATIO = 0.55
WEB_TARGETED_MAX_RATIO = 0.6

# 前端覆盖率门槛只统计这些目录（见 web/vitest.config.ts）。改动它们必须跑全量
# vitest + 覆盖率，不能用子集测试绕开门槛。
WEB_COVERAGE_PREFIXES: tuple[str, ...] = (
    "web/src/utils/",
    "web/src/composables/",
    "web/src/stores/",
    "web/src/api/",
)
# 只有纯 UI/类型常量等「不进入覆盖率分母」的目录允许精确跑相关测试。
WEB_SAFE_PREFIXES: tuple[str, ...] = (
    "web/src/components/",
    "web/src/views/",
    "web/src/constants/",
    "web/src/styles/",
    "web/src/types/",
    "web/src/router/",
    "web/src/assets/",
)

_IMPORT_RE = re.compile(
    r"""(?:import|export)\s+(?:[^'"]*?\s+from\s+)?['"]([^'"]+)['"]""",
    re.S,
)
_DYNAMIC_IMPORT_RE = re.compile(r"""import\s*\(\s*['"]([^'"]+)['"]\s*\)""")


@dataclass(frozen=True)
class TestSelection:
    """一次测试选择结果。"""

    mode: str  # "full" | "targeted"
    files: list[str]  # 仓库相对路径；full 时为空
    reason: str
    selected: int = 0
    total: int = 0


@dataclass(frozen=True)
class _BackendIndex:
    """后端静态依赖索引。"""

    reverse: dict[str, set[str]]
    tests: frozenset[str]
    router_tests: dict[str, set[str]]
    unmapped_client_tests: frozenset[str]
    nodes: frozenset[str]
    parse_errors: frozenset[str]


@dataclass(frozen=True)
class _WebIndex:
    """前端静态依赖索引。"""

    reverse: dict[str, set[str]]
    tests: frozenset[str]
    nodes: frozenset[str]


def _rel_posix(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _reverse_reachable(reverse: dict[str, set[str]], changed: list[str]) -> set[str]:
    """从改动节点沿反向边求可达闭包（含改动节点自身）。"""
    seen: set[str] = set()
    queue: deque[str] = deque()
    for node in changed:
        if node not in seen:
            seen.add(node)
            queue.append(node)
    while queue:
        current = queue.popleft()
        for dependent in reverse.get(current, ()):
            if dependent not in seen:
                seen.add(dependent)
                queue.append(dependent)
    return seen


# ── 后端 Python 导入图 ──────────────────────────────────────────────────


def _backend_module_name(rel_to_backend: Path) -> str:
    """把 backend 下的相对路径转成模块名（__init__.py 用包名）。"""
    parts = list(rel_to_backend.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _iter_backend_python(root: Path) -> list[Path]:
    files: list[Path] = []
    for sub in ("app", "tests", "scripts"):
        base = root / "backend" / sub
        if base.is_dir():
            files.extend(
                p for p in base.rglob("*.py") if "__pycache__" not in p.parts
            )
    return sorted(files)


def _extract_python_import_names(tree: ast.AST, module: str, is_package: bool) -> set[str]:
    """从 AST 提取候选模块名（含相对导入与 from-import 的子模块候选）。"""
    names: set[str] = set()
    if is_package:
        package = module
    else:
        package = module.rsplit(".", 1)[0] if "." in module else ""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name)
                # Python 导入子模块会先导入父包；父包初始化改变也可能影响调用方
                parts = alias.name.split(".")
                for idx in range(1, len(parts)):
                    names.add(".".join(parts[:idx]))
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                package_parts = package.split(".") if package else []
                if node.level > 1:
                    package_parts = package_parts[: max(0, len(package_parts) - (node.level - 1))]
                base = ".".join([*package_parts, *([base] if base else [])])
            if base:
                names.add(base)
                parts = base.split(".")
                for idx in range(1, len(parts)):
                    names.add(".".join(parts[:idx]))
            for alias in node.names:
                if alias.name == "*":
                    continue
                child = f"{base}.{alias.name}" if base else alias.name
                names.add(child)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            # monkeypatch.setattr("app.services.x.attr", ...) / __import__("app.mod")
            # 这类字符串形式的模块引用无法被 Import 节点捕获，按模块前缀补依赖。
            text = node.value.strip()
            if text.startswith(("app.", "scripts.")) and not any(
                ch.isspace() for ch in text
            ):
                parts = text.split(".")
                for idx in range(2, len(parts) + 1):
                    names.add(".".join(parts[:idx]))
    return names


def _build_backend_index(root: Path) -> _BackendIndex:
    files = _iter_backend_python(root)
    module_to_path: dict[str, str] = {}
    path_to_module: dict[str, str] = {}
    node_modules: list[tuple[Path, str, str]] = []
    for path in files:
        rel_backend = path.relative_to(root / "backend")
        module = _backend_module_name(rel_backend)
        rel = _rel_posix(path, root)
        module_to_path[module] = rel
        # pytest 会把 backend/tests 加入 sys.path，测试文件里常用
        # ``from f2_import_fixtures import ...`` 这种不带 tests. 前缀的导入。
        if rel_backend.parts and rel_backend.parts[0] == "tests":
            test_module = _backend_module_name(Path(*rel_backend.parts[1:]))
            if test_module:
                module_to_path.setdefault(test_module, rel)
        path_to_module[rel] = module
        node_modules.append((path, rel, module))

    reverse: dict[str, set[str]] = {}
    parse_errors: set[str] = set()
    for path, rel, module in node_modules:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            parse_errors.add(rel)
            continue
        candidates = _extract_python_import_names(
            tree, module, path.name == "__init__.py"
        )
        for candidate in candidates:
            resolved = candidate
            while resolved and resolved not in module_to_path:
                if "." not in resolved:
                    resolved = ""
                    break
                resolved = resolved.rsplit(".", 1)[0]
            if not resolved:
                continue
            dependency = module_to_path[resolved]
            if dependency == rel:
                continue
            reverse.setdefault(dependency, set()).add(rel)

    tests = frozenset(
        rel
        for rel in path_to_module
        if rel.startswith("backend/tests/")
        and not rel.startswith("backend/tests/system/")
        and Path(rel).name.startswith("test_")
        and rel.endswith(".py")
    )
    router_tests, unmapped_client = _build_router_test_map(root, tests)
    return _BackendIndex(
        reverse=reverse,
        tests=tests,
        router_tests=router_tests,
        unmapped_client_tests=unmapped_client,
        nodes=frozenset(path_to_module),
        parse_errors=frozenset(parse_errors),
    )


def _router_alias_map(tree: ast.AST, module_prefix: str) -> dict[str, str]:
    """提取 ``from app.routers import x`` / ``import app.routers.x`` 的本地别名。"""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == module_prefix:
            for alias in node.names:
                aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(module_prefix + "."):
                    leaf = alias.name.rsplit(".", 1)[-1]
                    aliases[alias.asname or leaf] = leaf
    return aliases


def _build_router_test_map(
    root: Path, tests: frozenset[str]
) -> tuple[dict[str, set[str]], frozenset[str]]:
    """把测试文件里的 ``/api/...`` 请求路径映射到 APIRouter 模块。

    静态遍历 ``APIRouter(prefix=...)``、``include_router`` 挂载关系与路由装饰器，
    得到每个 router 模块的完整路径，再按 URL 模式匹配测试文件。这样改一个
    service 时，除了直接 import 它的测试，还能找到通过 TestClient 打 HTTP
    接口间接覆盖它的测试。
    """
    router_dir = root / "backend" / "app" / "routers"
    router_files = {
        p.stem: p for p in sorted(router_dir.glob("*.py")) if p.name != "__init__.py"
    }
    if not router_files:
        return {}, frozenset()

    router_objs: dict[str, dict[str, str]] = {}
    router_routes: dict[str, list[tuple[str, str]]] = {}
    router_includes: dict[str, list[tuple[str, str, str, str]]] = {}
    for mod, path in router_files.items():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue
        aliases = _router_alias_map(tree, "app.routers")
        objs: dict[str, str] = {}
        includes: list[tuple[str, str, str, str]] = []
        routes: list[tuple[str, str]] = []
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "APIRouter"
            ):
                prefix = ""
                for kw in node.value.keywords:
                    if (
                        kw.arg == "prefix"
                        and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)
                    ):
                        prefix = kw.value.value
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        objs[target.id] = prefix
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for decorator in node.decorator_list:
                    if not (
                        isinstance(decorator, ast.Call)
                        and isinstance(decorator.func, ast.Attribute)
                        and isinstance(decorator.func.value, ast.Name)
                    ):
                        continue
                    if decorator.func.attr not in {
                        "get",
                        "post",
                        "put",
                        "patch",
                        "delete",
                        "websocket",
                        "api_route",
                    }:
                        continue
                    route_path = ""
                    if (
                        decorator.args
                        and isinstance(decorator.args[0], ast.Constant)
                        and isinstance(decorator.args[0].value, str)
                    ):
                        route_path = decorator.args[0].value
                    routes.append((decorator.func.value.id, route_path))
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "include_router"
                and isinstance(node.func.value, ast.Name)
            ):
                child = node.args[0] if node.args else None
                mount = ""
                for kw in node.keywords:
                    if (
                        kw.arg == "prefix"
                        and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)
                    ):
                        mount = kw.value.value
                if isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name):
                    child_mod = aliases.get(child.value.id)
                    if child_mod in router_files:
                        includes.append(
                            (node.func.value.id, child_mod, child.attr, mount)
                        )
        router_objs[mod] = objs
        router_routes[mod] = routes
        router_includes[mod] = includes

    # 从 app.main 的 include_router 出发，递归计算每个 router 对象的有效前缀
    main_path = root / "backend" / "app" / "main.py"
    if not main_path.is_file():
        return {}, frozenset()
    try:
        main_tree = ast.parse(main_path.read_text(encoding="utf-8", errors="ignore"))
    except SyntaxError:
        return {}, frozenset()
    main_aliases = _router_alias_map(main_tree, "app.routers")
    roots: list[tuple[str, str, str]] = []
    for node in ast.walk(main_tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "include_router"
            and node.args
        ):
            continue
        child = node.args[0]
        mount = ""
        for kw in node.keywords:
            if (
                kw.arg == "prefix"
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
            ):
                mount = kw.value.value
        if isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name):
            child_mod = main_aliases.get(child.value.id)
            if child_mod in router_files:
                roots.append((child_mod, child.attr, mount))

    effective: dict[tuple[str, str], set[str]] = {}
    queue: deque[tuple[str, str]] = deque()
    for mod, var, mount in roots:
        prefix = mount + router_objs[mod].get(var, "")
        key = (mod, var)
        effective.setdefault(key, set()).add(prefix.rstrip("/") or "/")
        queue.append(key)
    while queue:
        mod, var = queue.popleft()
        for parent_var, child_mod, child_var, mount in router_includes.get(mod, ()):
            if parent_var != var:
                continue
            child_prefix = router_objs.get(child_mod, {}).get(child_var, "")
            for prefix in list(effective.get((mod, var), ())):
                full = prefix + (f"/{mount.strip('/')}" if mount else "")
                full += f"/{child_prefix.strip('/')}" if child_prefix else ""
                full = full.rstrip("/") or "/"
                key = (child_mod, child_var)
                bucket = effective.setdefault(key, set())
                if full not in bucket:
                    bucket.add(full)
                    queue.append(key)

    route_patterns: dict[str, list[re.Pattern[str]]] = {}
    for mod, routes in router_routes.items():
        patterns: list[re.Pattern[str]] = []
        for var, path in routes:
            for prefix in effective.get((mod, var), ()):
                full = f"{prefix.rstrip('/')}/{path.lstrip('/')}".rstrip("/") or "/"
                regex = _route_to_regex(full)
                if regex is not None:
                    patterns.append(regex)
        if patterns:
            route_patterns[mod] = patterns

    router_tests: dict[str, set[str]] = {}
    mapped_tests: set[str] = set()
    unmapped_client: set[str] = set()
    router_path_by_mod = {
        mod: _rel_posix(path, root) for mod, path in router_files.items()
    }
    for test_rel in sorted(tests):
        test_path = root / test_rel
        try:
            text = test_path.read_text(encoding="utf-8", errors="ignore")
            tree = ast.parse(text)
        except (OSError, SyntaxError):
            continue
        url_patterns = _extract_test_url_patterns(tree)
        matched_any = False
        for url in url_patterns:
            for mod, patterns in route_patterns.items():
                if any(_test_url_matches_pattern(url, pattern) for pattern in patterns):
                    router_tests.setdefault(router_path_by_mod[mod], set()).add(test_rel)
                    mapped_tests.add(test_rel)
                    matched_any = True
        # 解析不出 URL 的真正 TestClient 用例保守兜底；只是注释里出现 client 的不算
        uses_client = any(
            isinstance(node, ast.Name) and node.id == "client"
            for node in ast.walk(tree)
        )
        has_app_import = any(
            name.startswith("app.")
            for name in _extract_python_import_names(tree, "", False)
        )
        if not matched_any and uses_client and not has_app_import:
            unmapped_client.add(test_rel)
    return router_tests, frozenset(unmapped_client)


def _route_to_regex(path: str) -> re.Pattern[str] | None:
    """把含 ``{param}`` 的路由路径转成正则；``{param:path}`` 允许跨段。"""
    parts = re.split(r"(\{[^}]+\})", path)
    regex_parts: list[str] = []
    for part in parts:
        if part.startswith("{") and part.endswith("}"):
            regex_parts.append(r".+" if ":path" in part else r"[^/]+")
        else:
            regex_parts.append(re.escape(part))
    try:
        return re.compile("^" + "".join(regex_parts).rstrip("/") + "/?$")
    except re.error:
        return None


def _extract_test_url_patterns(tree: ast.AST) -> list[str]:
    """从测试 AST 提取以 ``/`` 开头的字符串/格式化字符串 URL 模式。"""
    urls: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
        elif isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            for value_node in node.values:
                if isinstance(value_node, ast.Constant) and isinstance(value_node.value, str):
                    parts.append(value_node.value)
                else:
                    parts.append("[W]")
            value = "".join(parts)
        else:
            continue
        if not value.startswith("/"):
            continue
        value = value.split("?", 1)[0].split("#", 1)[0]
        if value.startswith("/api"):
            urls.append(value)
    return urls


def _test_url_matches_pattern(url: str, pattern: re.Pattern[str]) -> bool:
    """测试 URL（可能含 ``[W]`` 通配段）是否匹配路由正则。"""
    if "[W]" not in url and "{" not in url:
        return bool(pattern.match(url))
    # 测试侧是 f-string / 模板模式：通配部分换成任意一段非空占位，再交给路由正则匹配
    probe = re.sub(r"\[W\]|\{[^}]*\}", "__gate_wild__", url)
    return bool(pattern.match(probe))


@lru_cache(maxsize=4)
def _get_backend_index(root_str: str) -> _BackendIndex:
    return _build_backend_index(Path(root_str))


def select_backend_tests(
    changed_paths: list[str],
    root: Path = ROOT,
) -> TestSelection:
    """按依赖图选后端 pytest 文件；无法证明安全时返回 full。"""
    root = root.resolve()
    backend_paths = [
        p for p in changed_paths if p.startswith("backend/") and not p.endswith("/")
    ]
    if not backend_paths:
        return TestSelection("full", [], "改动不涉及后端")
    for path in backend_paths:
        if path in BACKEND_FULL_SUITE_FILES or path.startswith(
            BACKEND_FULL_SUITE_PREFIXES
        ):
            return TestSelection("full", [], f"核心/基础文件改动：{path}")
    changed_app: list[str] = []
    changed_tests: list[str] = []
    changed_support: list[str] = []
    for path in backend_paths:
        if path.startswith("backend/app/"):
            changed_app.append(path)
        elif path.startswith("backend/tests/"):
            if Path(path).name.startswith("test_") and path.endswith(".py"):
                changed_tests.append(path)
            else:
                changed_support.append(path)
        elif path.startswith("backend/alembic/") or path.startswith(
            ("backend/requirements", "backend/pytest.ini", "backend/.coveragerc", "backend/pyproject")
        ):
            return TestSelection("full", [], f"配置/依赖/迁移文件改动：{path}")
        else:
            # backend/scripts 等不走 pytest；但若同批还有 app 改动，下面仍按图计算
            continue

    existing_required = changed_app + changed_tests + changed_support
    for path in existing_required:
        if not (root / path).is_file():
            return TestSelection("full", [], f"改动文件不存在（可能已删除）：{path}")
    index = _get_backend_index(str(root))
    if not index.tests:
        return TestSelection("full", [], "未找到后端测试文件")
    if any(path in index.parse_errors for path in backend_paths):
        return TestSelection("full", [], "改动文件存在语法解析失败")
    missing_nodes = [
        path
        for path in changed_app + changed_support
        if path not in index.nodes and path.endswith(".py")
    ]
    if missing_nodes:
        return TestSelection("full", [], f"改动模块不在依赖图中：{missing_nodes[0]}")

    affected_nodes = _reverse_reachable(
        index.reverse, [*changed_app, *changed_support]
    )
    affected: set[str] = set(changed_tests)
    affected.update(index.tests & affected_nodes)
    for node in affected_nodes:
        affected.update(index.router_tests.get(node, set()))
    if changed_app or changed_support:
        # 使用 TestClient 但 URL 无法静态解析的测试，面对任何 app 改动都保守纳入
        affected.update(index.unmapped_client_tests)
    affected &= set(index.tests)

    if not affected:
        return TestSelection("full", [], "依赖图未找到受影响测试，回退全量")
    if len(affected) / len(index.tests) >= BACKEND_TARGETED_MAX_RATIO:
        return TestSelection(
            "full",
            [],
            f"受影响测试 {len(affected)}/{len(index.tests)} 超过阈值",
        )
    return TestSelection(
        "targeted",
        sorted(affected),
        f"依赖图命中 {len(affected)}/{len(index.tests)} 个测试文件",
        len(affected),
        len(index.tests),
    )


# ── 前端 TypeScript / Vue 导入图 ────────────────────────────────────────


def _iter_web_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for sub in ("web/src", "shared/types"):
        base = root / sub
        if not base.is_dir():
            continue
        files.extend(
            p
            for p in base.rglob("*")
            if p.is_file()
            and p.suffix in {".ts", ".tsx", ".vue"}
            and "node_modules" not in p.parts
        )
    return sorted(files)


def _resolve_web_import(current: str, specifier: str, known: set[str]) -> str | None:
    """把 import 说明符解析成仓库相对 .ts/.vue 路径。"""
    specifier = specifier.split("?", 1)[0].split("#", 1)[0]
    if not specifier:
        return None
    if specifier.startswith("@shared/"):
        raw = "shared/" + specifier[len("@shared/") :]
    elif specifier.startswith("@/"):
        raw = "web/src/" + specifier[len("@/") :]
    elif specifier.startswith("."):
        raw = str(PurePosixPath(current).parent.joinpath(specifier))
    else:
        return None
    # 规范化 . 与 ..
    normalized = posixpath.normpath(raw)
    if normalized.startswith("../"):
        return None
    candidates: list[str] = []
    suffix = PurePosixPath(normalized).suffix
    if suffix in {".ts", ".tsx", ".vue"}:
        candidates.append(normalized)
    candidates.extend(
        [
            normalized + ".ts",
            normalized + ".tsx",
            normalized + ".vue",
            normalized + "/index.ts",
            normalized + "/index.tsx",
            normalized + "/index.vue",
        ]
    )
    for candidate in candidates:
        if candidate in known:
            return candidate
    return None


def _build_web_index(root: Path) -> _WebIndex:
    files = _iter_web_files(root)
    rel_paths = [_rel_posix(p, root) for p in files]
    known = set(rel_paths)
    reverse: dict[str, set[str]] = {}
    for path, rel in zip(files, rel_paths, strict=True):
        text = path.read_text(encoding="utf-8", errors="ignore")
        specifiers = set(_IMPORT_RE.findall(text)) | set(
            _DYNAMIC_IMPORT_RE.findall(text)
        )
        for specifier in specifiers:
            resolved = _resolve_web_import(rel, specifier, known)
            if resolved and resolved != rel:
                reverse.setdefault(resolved, set()).add(rel)
    tests = frozenset(rel for rel in rel_paths if rel.endswith(".test.ts"))
    return _WebIndex(reverse=reverse, tests=tests, nodes=frozenset(known))


@lru_cache(maxsize=4)
def _get_web_index_cached(root_str: str) -> _WebIndex:
    return _build_web_index(Path(root_str))


def select_web_tests(
    changed_paths: list[str],
    root: Path = ROOT,
) -> TestSelection:
    """按前端 import 图选 vitest 文件；覆盖率相关目录或无法证明安全时 full。"""
    root = root.resolve()
    web_paths = [p for p in changed_paths if p.startswith("web/")]
    if not web_paths:
        return TestSelection("full", [], "改动不涉及前端")
    if any(p.startswith("shared/") for p in changed_paths):
        return TestSelection("full", [], "共享类型改动，保守跑全量前端测试")
    for path in web_paths:
        if path.startswith(WEB_COVERAGE_PREFIXES):
            return TestSelection("full", [], f"覆盖率统计目录改动：{path}")
        if not path.startswith(WEB_SAFE_PREFIXES):
            return TestSelection("full", [], f"非安全 UI 目录改动：{path}")
        if not (root / path).is_file():
            return TestSelection("full", [], f"改动文件不存在（可能已删除）：{path}")
    index = _get_web_index_cached(str(root))
    if not index.tests:
        return TestSelection("full", [], "未找到前端测试文件")
    if any(path not in index.nodes for path in web_paths):
        return TestSelection("full", [], "改动前端文件不在导入图中")

    affected_nodes = _reverse_reachable(index.reverse, web_paths)
    affected = set(index.tests & affected_nodes)
    affected.update(path for path in web_paths if path.endswith(".test.ts"))
    if not affected:
        return TestSelection("full", [], "前端依赖图未找到相关测试，回退全量")
    if len(affected) / len(index.tests) >= WEB_TARGETED_MAX_RATIO:
        return TestSelection(
            "full",
            [],
            f"受影响前端测试 {len(affected)}/{len(index.tests)} 超过阈值",
        )
    return TestSelection(
        "targeted",
        sorted(affected),
        f"前端导入图命中 {len(affected)}/{len(index.tests)} 个测试文件",
        len(affected),
        len(index.tests),
    )


def graph_stats(root: Path = ROOT) -> dict[str, int]:
    """返回两个影响图的规模（供文档/排查）。"""
    root = root.resolve()
    backend = _get_backend_index(str(root))
    web = _get_web_index_cached(str(root))
    return {
        "backend_nodes": len(backend.nodes),
        "backend_tests": len(backend.tests),
        "web_nodes": len(web.nodes),
        "web_tests": len(web.tests),
    }
