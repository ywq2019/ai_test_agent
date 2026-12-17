"""
用例级前置用例（setup_cases）的离线回归。

背景：状态依赖接口（action=true 先点赞、action=false 再取消点赞）在单独执行时
必然拿到失败态。项目级前置会污染整批用例，这里把作用域收窄到单条用例。

覆盖：ensure_case_setup 的引用过滤与本批幂等、execute_cases 的接线（前置失败不拦
主用例、明细挂进结果、只记通过用例）、_run_setup_cases 只展开一层不递归、
执行链透传 owner、DTO 层带出 setup_cases 字段。

纯函数 + asyncio.run + 打桩，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import asyncio
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tools.database as dbmod
from skills.api_executor import ApiExecutor


def _ref(case_id, project_id=1, label=None):
    return {"case_id": case_id, "project_id": project_id,
            "label": label or f"前置#{case_id}"}


class _SetupSpy:
    """替掉 _run_setup_cases，记录每次被要求跑哪些引用。"""

    def __init__(self, results=None):
        self.calls = []
        self.results = results or []

    async def __call__(self, client, refs, scripts, var_store, cb, owner_name=""):
        self.calls.append({"refs": list(refs), "owner": owner_name,
                           "var_store": var_store, "cb": cb})
        # 默认按引用顺序回 passed，除非测试指定了明细
        return [self.results[i] if i < len(self.results) else
                {"case_id": r.get("case_id"), "label": r.get("label"), "status": "passed",
                 "error": "", "extracted_vars": {}}
                for i, r in enumerate(refs)]


def _executor_with_spy(spy):
    ex = ApiExecutor()
    ex._run_setup_cases = spy
    return ex


# ── ensure_case_setup：引用过滤 ───────────────────────────────────────────────

def test_no_setup_refs_returns_empty_without_calling():
    spy = _SetupSpy()
    ex = _executor_with_spy(spy)
    out = asyncio.run(ex.ensure_case_setup(None, {"name": "c", "setup_cases": []}, None, {}, None))
    assert out == []
    assert spy.calls == []          # 没配置就一次都不该进前置逻辑


def test_dirty_refs_are_filtered():
    spy = _SetupSpy()
    ex = _executor_with_spy(spy)
    case = {"name": "c", "setup_cases": [None, {"label": "缺 id"}, {"case_id": None}, _ref(7)]}
    out = asyncio.run(ex.ensure_case_setup(None, case, None, {}, None))
    assert len(out) == 1
    assert [r["case_id"] for r in spy.calls[0]["refs"]] == [7]


def test_all_dirty_refs_short_circuits():
    spy = _SetupSpy()
    ex = _executor_with_spy(spy)
    out = asyncio.run(ex.ensure_case_setup(
        None, {"name": "c", "setup_cases": [None, {"label": "x"}]}, None, {}, None))
    assert out == [] and spy.calls == []


def test_owner_name_passed_for_progress_attribution():
    spy = _SetupSpy()
    ex = _executor_with_spy(spy)
    asyncio.run(ex.ensure_case_setup(None, {"name": "取消点赞", "setup_cases": [_ref(1)]},
                                     None, {}, None))
    assert spy.calls[0]["owner"] == "取消点赞"


# ── ensure_case_setup：同批次幂等 ─────────────────────────────────────────────

def test_done_ids_skip_already_run_prerequisite():
    spy = _SetupSpy()
    ex = _executor_with_spy(spy)
    out = asyncio.run(ex.ensure_case_setup(
        None, {"name": "取消点赞", "setup_cases": [_ref(1)]}, None, {}, None, done_ids={1}))
    assert spy.calls == []                       # 点赞刚在同一个批次跑过，不该再打一次
    assert out[0]["status"] == "skipped"
    assert "不重复调用" in out[0]["error"]
    assert out[0]["case_id"] == 1


def test_done_ids_partial_hit_runs_remaining():
    spy = _SetupSpy()
    ex = _executor_with_spy(spy)
    out = asyncio.run(ex.ensure_case_setup(
        None, {"name": "c", "setup_cases": [_ref(1), _ref(2)]}, None, {}, None, done_ids={1}))
    assert [r["case_id"] for r in spy.calls[0]["refs"]] == [2]   # 只跑没跑过的
    statuses = {o["case_id"]: o["status"] for o in out}
    assert statuses == {2: "passed", 1: "skipped"}               # 明细要齐全，报告才不缺行


def test_empty_done_ids_falls_back_to_running_all():
    spy = _SetupSpy()
    ex = _executor_with_spy(spy)
    asyncio.run(ex.ensure_case_setup(
        None, {"name": "c", "setup_cases": [_ref(1)]}, None, {}, None, done_ids=set()))
    assert len(spy.calls) == 1                   # 单独跑一条时 done_ids 为空 → 前置必须补跑


# ── execute_cases 接线 ────────────────────────────────────────────────────────

class _FakeClient:
    async def aclose(self):
        pass


def _patch_module_flush():
    import skills.api_executor as exmod
    calls = []

    async def fake_flush(source_project="", **kw):
        calls.append(source_project)

    original = exmod.flush_global_vars
    exmod.flush_global_vars = fake_flush
    return original, calls


def _run_batch(cases, setup_provider, project=None):
    """跑一次 execute_cases，返回 (summary, 主用例调用记录, setup 调用记录)。"""
    ex = ApiExecutor()
    main_calls = []
    setup_calls = []

    async def fake_run_case(client, base_url, case, auth_headers, global_headers,
                            var_store=None, custom_scripts=None, project_name=""):
        main_calls.append(case.get("name"))
        return {"case_id": case.get("id"), "case_name": case.get("name"),
                "method": case.get("method", "GET"), "url": base_url + case.get("path", ""),
                "status_code": 200, "duration_ms": 5, "status": "passed",
                "assertions": [], "error": "", "extracted_vars": {}, "response_preview": ""}

    async def fake_setup(client, case, scripts, var_store, cb, done_ids=None):
        setup_calls.append({"case": case.get("name"), "done": set(done_ids or set())})
        return setup_provider(case, set(done_ids or set()))

    ex._client_for = lambda p, ctx=None: _noop_cm()
    ex._run_case = fake_run_case
    ex.ensure_case_setup = fake_setup
    original, flush_calls = _patch_module_flush()
    try:
        summary = asyncio.run(ex.execute_cases(
            project or {"name": "p", "base_url": "http://x", "setup_cases": []},
            cases, None, custom_scripts=None))
    finally:
        import skills.api_executor as exmod
        exmod.flush_global_vars = original
    return summary, main_calls, setup_calls


class _noop_cm:
    def __enter__(self):
        return _FakeClient()

    def __exit__(self, *a):
        return False

    async def __aenter__(self):
        return _FakeClient()

    async def __aexit__(self, *a):
        return False


def _like_case():
    return {"id": 1, "name": "点赞", "method": "POST", "path": "/like", "setup_cases": []}


def _unlike_case(refs):
    return {"id": 2, "name": "取消点赞", "method": "POST", "path": "/like", "setup_cases": refs}


def test_setup_results_attached_only_when_present():
    def provider(case, done):
        return [{"case_id": 1, "label": "前置#1", "status": "passed", "error": ""}] \
            if case["id"] == 2 else []

    summary, main_calls, setup_calls = _run_batch([_like_case(), _unlike_case([_ref(1)])], provider)
    assert main_calls == ["点赞", "取消点赞"]
    res_unlike = next(r for r in summary["results"] if r["case_name"] == "取消点赞")
    res_like = next(r for r in summary["results"] if r["case_name"] == "点赞")
    assert res_unlike["setup_results"][0]["status"] == "passed"
    assert "setup_results" not in res_like        # 没前置的用例结构保持原样，报告不多噪音


def test_failed_prerequisite_does_not_block_main_case():
    """前置失败照常执行主用例：失败原因留在各自那一行，比整条被跳过好定位。"""
    def provider(case, done):
        return [{"case_id": 1, "label": "前置#1", "status": "failed", "error": "json_path 期望 0 实际 502"}]

    summary, main_calls, _ = _run_batch([_unlike_case([_ref(1)])], provider)
    assert main_calls == ["取消点赞"]
    assert summary["results"][0]["setup_results"][0]["status"] == "failed"
    assert summary["results"][0]["status"] == "passed"   # 主用例结果不被前置改写


def test_batch_dedupe_feeds_done_ids():
    seen = []

    def provider(case, done):
        seen.append((case["name"], sorted(done)))
        return []

    _run_batch([_like_case(), _unlike_case([_ref(1)])], provider)
    assert seen == [("点赞", []), ("取消点赞", [1])]      # 点赞通过后立刻进入 done_ids


def test_failed_case_not_recorded_in_done_ids():
    """点赞自己没跑通，取消点赞仍要再跑一次前置，否则会拿着不存在的状态去断言。"""
    ex = ApiExecutor()
    main_calls = []

    async def fake_run_case(client, base_url, case, auth_headers, global_headers,
                            var_store=None, custom_scripts=None, project_name=""):
        main_calls.append(case.get("name"))
        return {"case_id": case.get("id"), "case_name": case.get("name"), "method": "POST",
                "url": "", "status_code": 200, "duration_ms": 1,
                "status": "failed" if case.get("id") == 1 else "passed",
                "assertions": [], "error": "x" if case.get("id") == 1 else "",
                "extracted_vars": {}, "response_preview": ""}

    done_snapshot = {}

    async def fake_setup(client, case, scripts, var_store, cb, done_ids=None):
        done_snapshot[case["name"]] = sorted(done_ids or set())
        return []

    ex._client_for = lambda p, ctx=None: _noop_cm()
    ex._run_case = fake_run_case
    ex.ensure_case_setup = fake_setup
    original, _ = _patch_module_flush()
    try:
        asyncio.run(ex.execute_cases({"name": "p", "base_url": "http://x"},
                                     [_like_case(), _unlike_case([_ref(1)])], None))
    finally:
        import skills.api_executor as exmod
        exmod.flush_global_vars = original
    assert done_snapshot["取消点赞"] == []               # 失败的点赞不算“已造好状态”


# ── 只展开一层：前置用例自己的前置不再递归 ────────────────────────────────────

class _FakeQueryResult:
    def __init__(self, obj, many=()):
        self._obj, self._many = obj, list(many)

    def scalar_one_or_none(self):
        return self._obj

    def scalars(self):
        return self

    def all(self):
        return self._many


class _FakeSession:
    """按调用顺序回放 project / case / scripts 三次查询结果。"""

    def __init__(self, proj, case, scripts=()):
        self._answers = [
            _FakeQueryResult(proj), _FakeQueryResult(case),
            _FakeQueryResult(None, scripts),
        ]
        self._i = 0

    async def execute(self, _stmt):
        ans = self._answers[min(self._i, len(self._answers) - 1)]
        self._i += 1
        return ans

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _fake_case(case_id, setup_refs=None):
    return SimpleNamespace(
        id=case_id, project_id=1, name=f"用例{case_id}", module="通用", method="POST", path="/like",
        headers=None, params=None, body_type="json", body=None, body_raw="",
        assertions=None, var_extracts=None, priority="P1", enabled=True,
        description="", dataset_id=None, timeout_ms=None, created_at=None,
        sort_order=None,
        setup_cases=setup_refs or [], poll_config=None)


def _patch_session_maker(session_cls):
    original = dbmod.async_session_maker
    dbmod.async_session_maker = lambda *a, **kw: session_cls()
    return original


def test_run_setup_cases_does_not_expand_nested_setup():
    """前置用例自己也配了前置时不能递归展开，否则 A↔B 互相引用会无限调用。"""
    proj = SimpleNamespace(name="p", base_url="http://x", auth_type="none",
                           auth_config={}, global_headers={})
    inner_refs = [_ref(99, 1)]
    nested_case = _fake_case(1, setup_refs=inner_refs)
    ex = ApiExecutor()
    seen_cases = []

    async def fake_run_case(client, base_url, case, auth_headers, global_headers,
                            var_store=None, custom_scripts=None, project_name=""):
        seen_cases.append(case["id"])
        return {"status": "passed", "error": "", "extracted_vars": {"likedId": "L1"},
                "status_code": 200, "duration_ms": 3, "response_preview": "{}"}

    ex._run_case = fake_run_case
    original = _patch_session_maker(lambda: _FakeSession(proj, nested_case))
    try:
        out = asyncio.run(ex._run_setup_cases(None, [_ref(1, 1)], None, {}, None,
                                              owner_name="取消点赞"))
    finally:
        dbmod.async_session_maker = original
    assert seen_cases == [1]                       # 只跑了被引用的 1，没有继续跑它自己的 99
    assert out[0]["status"] == "passed"
    assert out[0]["extracted_vars"] == {"likedId": "L1"}


def test_run_setup_cases_progress_carries_owner():
    """进度消息必须带 owner，否则前端分不清这条前置是为哪条主用例跑的。"""
    proj = SimpleNamespace(name="p", base_url="http://x", auth_type="none",
                           auth_config={}, global_headers={})
    ex = ApiExecutor()
    events = []

    async def fake_run_case(*a, **kw):
        return {"status": "passed", "error": "", "extracted_vars": {},
                "status_code": 200, "duration_ms": 1, "response_preview": ""}

    async def cb(payload):
        events.append(payload)

    ex._run_case = fake_run_case
    original = _patch_session_maker(lambda: _FakeSession(proj, _fake_case(1)))
    try:
        asyncio.run(ex._run_setup_cases(None, [_ref(1, 1)], None, {}, cb,
                                        owner_name="取消点赞"))
    finally:
        dbmod.async_session_maker = original
    assert [e["status"] for e in events] == ["running", "passed"]
    assert all(e["owner"] == "取消点赞" for e in events)


def test_run_setup_cases_reports_missing_reference():
    """引用指向已被删除的用例时给出可读明细，而不是静默少一行。"""
    ex = ApiExecutor()
    original = _patch_session_maker(lambda: _FakeSession(None, None))
    try:
        out = asyncio.run(ex._run_setup_cases(None, [_ref(404, 7)], None, {}, None))
    finally:
        dbmod.async_session_maker = original
    assert out[0]["status"] == "missing"
    assert "删除" in out[0]["error"]


def test_run_setup_cases_catches_exception_into_summary():
    ex = ApiExecutor()

    async def boom(*a, **kw):
        raise RuntimeError("连接被拒绝")

    ex._run_case = boom
    proj = SimpleNamespace(name="p", base_url="http://x", auth_type="none",
                           auth_config={}, global_headers={})
    original = _patch_session_maker(lambda: _FakeSession(proj, _fake_case(1)))
    try:
        out = asyncio.run(ex._run_setup_cases(None, [_ref(1, 1)], None, {}, None))
    finally:
        dbmod.async_session_maker = original
    assert out[0]["status"] == "error"
    assert "连接被拒绝" in out[0]["error"]


def test_ensure_case_setup_forwards_progress_callback():
    spy = _SetupSpy()
    ex = _executor_with_spy(spy)
    progress = []

    async def cb(payload):
        progress.append(payload)

    # 直接跑真实 _run_setup_cases 的进度分支需要假 db，这里先保证 cb 一帧不透地递下去
    asyncio.run(ex.ensure_case_setup(None, {"name": "取消点赞", "setup_cases": [_ref(1)]},
                                     None, {}, cb))
    assert spy.calls[0]["cb"] is cb


# ── DTO / 模型字段 ────────────────────────────────────────────────────────────

def test_case_to_dict_carries_setup_cases():
    d = ApiExecutor._case_to_dict(_fake_case(3, setup_refs=[_ref(1)]))
    assert d["setup_cases"] == [_ref(1)]
    assert ApiExecutor._case_to_dict(_fake_case(3))["setup_cases"] == []


def test_route_clean_setup_list_drops_dirty_entries():
    from api.routes.api_test import _clean_setup_list
    raw = [None, "字符串脏数据", {"label": "[POST] None - undefined"},
           {"case_id": None, "label": "x"}, {"case_id": 5, "project_id": 1, "label": "[POST] /a - 点赞"}]
    assert _clean_setup_list(raw) == [{"case_id": 5, "project_id": 1, "label": "[POST] /a - 点赞"}]
    assert _clean_setup_list(None) == []


def test_case_dict_exposes_setup_cases_to_frontend():
    from api.routes.api_test import _case_dict
    d = _case_dict(_fake_case(8, setup_refs=[_ref(1, 1, "[POST] /like - 点赞")]))
    assert d["setup_cases"][0]["case_id"] == 1
    assert d["setup_cases"][0]["label"] == "[POST] /like - 点赞"


def test_api_case_model_has_setup_cases_column():
    from tools.database import ApiCase
    assert "setup_cases" in ApiCase.__table__.columns
    col = ApiCase.__table__.columns["setup_cases"]
    assert col.nullable is True                    # 老用例没配前置必须是 NULL，不能影响现有行为
