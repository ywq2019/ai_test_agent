"""
离线回归入口（不依赖 pytest）。

项目 venv 里没装 pytest，但 tests/ 下的离线用例都是纯函数 + asyncio.run + mock，
可以直接跑。用法：

    .venv\\Scripts\\python.exe tests\\run_offline.py            # 跑默认这批
    .venv\\Scripts\\python.exe tests\\run_offline.py test_csv_driver   # 只跑指定模块
"""
import contextlib
import importlib.util
import os
import sys
import traceback
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

# ── 最小 pytest 桩：现有用例只用到 pytest.raises ──────────────────────────────
try:
    import pytest  # noqa: F401
except ModuleNotFoundError:
    _stub = types.ModuleType("pytest")

    @contextlib.contextmanager
    def _raises(expected, match=None):
        try:
            yield
        except expected:
            return
        except Exception as e:
            raise AssertionError(f"expected {expected}, got {type(e).__name__}: {e}")
        raise AssertionError(f"DID NOT RAISE {expected}")

    _stub.raises = _raises
    _stub.mark = types.SimpleNamespace(
        skip=lambda *a, **k: (lambda f: f),
        skipif=lambda *a, **k: (lambda f: f),
        parametrize=lambda *a, **k: (lambda f: f),
    )
    _stub.fixtures = lambda *a, **k: (lambda f: f)
    _stub.skip = lambda *a, **k: None
    sys.modules["pytest"] = _stub

# 可纯离线跑的模块（接口测试域 + AI 用例导出域）；其它 test_*.py 依赖 pytest 插件或真实服务，不在此列
DEFAULT_MODULES = [
    "test_csv_driver",
    "test_csv_types",
    "test_param_resolver",
    "test_api_executor",
    "test_api_multipart",
    "test_attachment_store",
    "test_dataset_store",
    "test_dataset_delete",
    "test_dataset_cross_project",
    "test_mock_template",
    "test_mock_ai_parse",
    "test_gen_biz_code_assertion",
    "test_case_order",
    "test_case_setup_prerequisite",
    "test_data_driven_chain",
    "test_exec_order",
    "test_exec_segments",
    "test_gen_task_state",
    "test_exec_task_state",
    "test_plan_exec_sync",
    "test_ai_case_cancel",
    "test_pro_max_prompt",
    "test_prompt_template_braces",
    "test_llm_max_tokens_cap",
    "test_llm_runtime_config",
    "test_import_platform_ext",
    "test_module_transfer",
    "test_shard_retry",
    "test_disk_cleanup",
    "test_xmind_tree_export",
    "test_points_hierarchy",
]

modules = sys.argv[1:] or DEFAULT_MODULES
modules = [m[:-3] if m.endswith(".py") else m for m in modules]

total = passed = 0
failures = []
for name in modules:
    path = os.path.join(ROOT, "tests", name + ".py")
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    except Exception:
        failures.append((name, "IMPORT FAILED\n" + traceback.format_exc()))
        continue
    for attr in sorted(vars(mod)):
        if not attr.startswith("test_"):
            continue
        fn = vars(mod)[attr]
        if not callable(fn) or getattr(fn, "__test_skipped__", False):
            continue
        total += 1
        try:
            fn()
            passed += 1
        except Exception:
            failures.append((f"{name}::{attr}", traceback.format_exc()))

print("=" * 70)
for label, tb in failures:
    print(f"FAIL {label}")
    print(tb)
print(f"total={total} pass={passed} fail={len(failures)}")
sys.exit(1 if failures else 0)
