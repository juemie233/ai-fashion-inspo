"""门禁影响图（``scripts/ci/gate_graph.py``）与精确测试选择测试。

图筛选一旦误判，可能让本应被影响的测试没跑；所以这里覆盖：
- 后端叶子 service 变更只选相关测试，且 TestClient 的路由测试能被 URL 映射找到；
- 测试 helper 变更通过反向导入边传播到真实测试文件；
- 核心/模型/conftest/配置/缺失文件一律回退全量；
- 前端组件/视图按 import 图选相关测试，覆盖率目录与非 UI 目录回退全量；
- gate_scope 的计划字段、bash/json/github 输出会携带精确测试列表。
"""

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CI_DIR = ROOT / "scripts" / "ci"
if str(CI_DIR) not in sys.path:
    sys.path.insert(0, str(CI_DIR))


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gate_graph = _load_module("gate_graph", CI_DIR / "gate_graph.py")
gate_scope = _load_module("gate_scope", CI_DIR / "gate_scope.py")


def test_graph_index_covers_backend_and_web_tests():
    stats = gate_graph.graph_stats()

    assert stats["backend_nodes"] > 500
    assert stats["backend_tests"] > 300
    assert stats["web_nodes"] > 500
    assert stats["web_tests"] > 250


def test_backend_leaf_service_selects_targeted_tests():
    selection = gate_graph.select_backend_tests(
        ["backend/app/services/task_center_service.py"]
    )

    assert selection.mode == "targeted"
    assert selection.files
    assert "backend/tests/test_unit_tasks_router.py" in selection.files
    assert selection.selected == len(selection.files)
    assert selection.selected < selection.total


def test_backend_router_change_maps_http_test_files():
    selection = gate_graph.select_backend_tests(["backend/app/routers/tasks.py"])

    assert selection.mode == "targeted"
    assert "backend/tests/test_tasks.py" in selection.files


def test_backend_test_helper_propagates_reverse_imports():
    selection = gate_graph.select_backend_tests(
        ["backend/tests/f2_import_fixtures.py"]
    )

    assert selection.mode == "targeted"
    assert "backend/tests/test_f2_import_api.py" in selection.files
    assert "backend/tests/test_f2_import_auto.py" in selection.files


def test_backend_monkeypatch_string_module_reference_is_tracked():
    selection = gate_graph.select_backend_tests(["backend/app/services/blogger_face.py"])

    assert selection.mode == "targeted"
    # test_face_match 没有直接 import blogger_face，只通过 monkeypatch 字符串引用
    assert "backend/tests/test_face_match.py" in selection.files


def test_backend_test_only_change_runs_itself():
    path = "backend/tests/test_unit_gate_graph.py"
    selection = gate_graph.select_backend_tests([path])

    assert selection.mode == "targeted"
    assert selection.files == [path]


def test_backend_core_files_force_full_suite():
    for path in (
        "backend/app/config.py",
        "backend/app/worker.py",
        "backend/app/models/inspiration.py",
        "backend/tests/conftest.py",
        "backend/pytest.ini",
    ):
        selection = gate_graph.select_backend_tests([path])
        assert selection.mode == "full", path
        assert selection.reason


def test_backend_fixture_and_conftest_dependencies_force_full_suite():
    """conftest 自动 fixture / app.main 直接依赖变更必须跑全量。"""
    for path in (
        "backend/app/background_tasks.py",
        "backend/app/logging_config.py",
        "backend/app/services/model_prompt.py",
        "backend/app/services/vector/embedding.py",
        "backend/app/services/f2/common.py",
        "backend/app/services/scraper/cookie_verify.py",
    ):
        selection = gate_graph.select_backend_tests([path])
        assert selection.mode == "full", path
        assert selection.reason


def test_backend_missing_files_force_full_suite():
    selection = gate_graph.select_backend_tests(
        ["backend/app/services/__no_such_module__.py"]
    )

    assert selection.mode == "full"


def test_web_component_selects_related_test_files():
    selection = gate_graph.select_web_tests(
        ["web/src/components/model/AnalysisDetailModal.vue"]
    )

    assert selection.mode == "targeted"
    assert (
        "web/src/components/model/__tests__/AnalysisDetailModal.tags.test.ts"
        in selection.files
    )
    assert (
        "web/src/components/model/__tests__/AnalysisDetailModal.frames.test.ts"
        in selection.files
    )
    assert selection.selected < selection.total


def test_web_test_only_change_selects_itself():
    path = "web/src/components/model/__tests__/AnalysisDetailModal.tags.test.ts"
    selection = gate_graph.select_web_tests([path])

    assert selection.mode == "targeted"
    assert path in selection.files


def test_web_coverage_dirs_force_full_vitest():
    for path in (
        "web/src/utils/tagSort.ts",
        "web/src/composables/useTaskCenter.ts",
        "web/src/stores/tags.ts",
        "web/src/api/tasks.ts",
    ):
        selection = gate_graph.select_web_tests([path])
        assert selection.mode == "full", path


def test_web_non_ui_and_shared_changes_force_full_vitest():
    for path in (
        "web/src/App.vue",
        "web/package.json",
        "shared/types/inspiration.ts",
    ):
        selection = gate_graph.select_web_tests([path])
        assert selection.mode == "full", path


def test_plan_carries_targeted_modes_and_outputs():
    backend_plan = gate_scope.build_plan(
        ["backend/app/services/task_center_service.py"]
    )
    assert backend_plan.backend_test_mode == "targeted"
    assert backend_plan.backend_tests
    assert backend_plan.web_test_mode == "full"
    assert backend_plan.github_outputs()["backend_targeted"] is True
    assert backend_plan.github_outputs()["backend_tests"].startswith("tests/")

    web_plan = gate_scope.build_plan(
        ["web/src/components/model/AnalysisDetailModal.vue"]
    )
    assert web_plan.web_test_mode == "targeted"
    assert web_plan.web_tests
    assert web_plan.github_outputs()["web_targeted"] is True

    bash = gate_scope.render_bash(backend_plan)
    assert "GATE_BACKEND_TEST_MODE='targeted'" in bash
    assert "GATE_BACKEND_TEST_ARGS='tests/" in bash

    payload = json.loads(gate_scope.render_json(backend_plan))
    assert payload["backend_test_mode"] == "targeted"
    assert payload["backend_tests"] == backend_plan.backend_tests


def test_full_and_gate_impl_plans_keep_full_test_mode():
    forced = gate_scope.build_plan(
        ["backend/app/services/task_center_service.py"], force_all=True
    )
    assert forced.backend_test_mode == "full"
    assert forced.web_test_mode == "full"
    assert forced.github_outputs()["backend_targeted"] is False

    impl = gate_scope.build_plan(["scripts/ci/gate_scope.py"])
    assert impl.backend_test_mode == "full"
    assert impl.web_test_mode == "full"
    assert impl.github_outputs()["full"] is True


def test_github_output_does_not_lowercase_paths():
    plan = gate_scope.build_plan(
        ["backend/app/services/task_center_service.py"]
    )
    rendered = gate_scope.render_github_output(plan)

    assert "backend_targeted=true" in rendered
    assert "backend_tests=tests/" in rendered
