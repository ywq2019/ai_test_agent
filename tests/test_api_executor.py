"""
api_executor 单元测试
覆盖：断言逻辑（_run_assertions / _eval_json_path / _flexible_equal / _jsonpath_get）
"""
import pytest
from unittest.mock import MagicMock


# ── 工具：构造假 Response ──────────────────────────────────────────────────────

def _make_resp(status_code: int, json_data: dict = None, text: str = ""):
    """构造一个最小化的模拟 httpx.Response。"""
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = Exception("not json")
    return resp


def _executor():
    from skills.api_executor import ApiExecutor
    return ApiExecutor()


def test_jsonpath_get_strips_markdown_code_fences():
    """模型把 JSON 包进 ```json 围栏时，下钻断言仍应可用（实测事故回归）。"""
    ex = _executor()
    fenced = '```json\n{"pass": true, "field_results": {}}\n```'
    assert ex._jsonpath_get({"result": {"content": fenced}}, "$.result.content.pass") is True
    # 干净 JSON 串语义不变
    assert ex._jsonpath_get({"result": {"content": '{"pass": false}'}}, "$.result.content.pass") is False
    # 不钻取时仍返回原字符串（变量提取语义不变）
    assert ex._jsonpath_get({"result": {"content": fenced}}, "$.result.content") == fenced
    # 非 JSON 字符串保持"路径不存在"语义
    with pytest.raises(TypeError):
        ex._jsonpath_get({"result": {"content": "hello"}}, "$.result.content.pass")


# ── _flexible_equal ───────────────────────────────────────────────────────────

def test_flexible_equal_exact():
    ex = _executor()
    assert ex._flexible_equal(1, 1)
    assert ex._flexible_equal("a", "a")


def test_flexible_equal_str_vs_int():
    ex = _executor()
    assert ex._flexible_equal(0, "0")
    assert ex._flexible_equal("1", 1)


def test_flexible_equal_float_str():
    ex = _executor()
    assert ex._flexible_equal(1.5, "1.5")
    assert ex._flexible_equal("2.0", 2.0)


def test_flexible_equal_mismatch():
    ex = _executor()
    assert not ex._flexible_equal(1, 2)
    assert not ex._flexible_equal("a", "b")


# ── _jsonpath_get ─────────────────────────────────────────────────────────────

def test_jsonpath_get_simple():
    ex = _executor()
    data = {"code": 0, "msg": "ok"}
    assert ex._jsonpath_get(data, "$.code") == 0
    assert ex._jsonpath_get(data, "$.msg") == "ok"


def test_jsonpath_get_nested():
    ex = _executor()
    data = {"data": {"user": {"id": 42}}}
    assert ex._jsonpath_get(data, "$.data.user.id") == 42


def test_jsonpath_get_array_index():
    ex = _executor()
    data = {"items": [10, 20, 30]}
    assert ex._jsonpath_get(data, "$.items[0]") == 10
    assert ex._jsonpath_get(data, "$.items[2]") == 30


def test_jsonpath_get_missing_key():
    ex = _executor()
    data = {"code": 0}
    with pytest.raises((KeyError, TypeError)):
        ex._jsonpath_get(data, "$.missing")


def test_jsonpath_get_descends_stringified_json():
    """异步任务结果常把 JSON 塞在 content 字符串里：$.result.content.pass 要能下钻解包。"""
    ex = _executor()
    data = {"result": {"content": '{"pass": true, "items": [{"n": 1}]}'}}
    assert ex._jsonpath_get(data, "$.result.content.pass") is True
    assert ex._jsonpath_get(data, "$.result.content.items[0].n") == 1


def test_jsonpath_get_string_terminal_unchanged():
    """路径终点是字符串节点时返回原字符串：变量提取语义不变。"""
    ex = _executor()
    raw = '{"pass": true}'
    data = {"result": {"content": raw}}
    assert ex._jsonpath_get(data, "$.result.content") == raw


def test_jsonpath_get_non_json_string_still_missing():
    """非 JSON 字符串保持原路径不存在语义，不吞错假命中。"""
    ex = _executor()
    data = {"result": {"content": "plain text"}}
    with pytest.raises((KeyError, TypeError)):
        ex._jsonpath_get(data, "$.result.content.pass")


def test_flexible_equal_bool_vs_string():
    """UI 期望填 "true" 与 JSON 实际 True 大小写不敏感命中，与轮询口径一致。"""
    ex = _executor()
    assert ex._flexible_equal(True, "true")
    assert ex._flexible_equal(False, "FALSE")
    assert ex._flexible_equal("true", True)
    assert not ex._flexible_equal(True, "false")


def test_eval_json_path_stringified_content_bool():
    """端到端：content 字符串化 JSON + 期望 "true" 字符串，断言须判过。"""
    ex = _executor()
    resp = _make_resp(200, {"result": {"content": '{"pass": true}'}})
    a = {"type": "json_path", "path": "$.result.content.pass", "expected": "true", "match_type": "equals"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is True and r["actual"] is True


# ── _run_assertions ───────────────────────────────────────────────────────────

def test_run_assertions_status_code_pass():
    ex = _executor()
    resp = _make_resp(200)
    results = ex._run_assertions(resp, 100, [{"type": "status_code", "expected": 200}])
    assert len(results) == 1
    assert results[0]["passed"] is True


def test_run_assertions_status_code_fail():
    ex = _executor()
    resp = _make_resp(404)
    results = ex._run_assertions(resp, 100, [{"type": "status_code", "expected": 200}])
    assert results[0]["passed"] is False
    assert results[0]["actual"] == 404


def test_run_assertions_response_time_pass():
    ex = _executor()
    resp = _make_resp(200, {})
    results = ex._run_assertions(resp, 500, [{"type": "response_time", "max_ms": 1000}])
    assert results[0]["passed"] is True


def test_run_assertions_response_time_fail():
    ex = _executor()
    resp = _make_resp(200, {})
    results = ex._run_assertions(resp, 2000, [{"type": "response_time", "max_ms": 1000}])
    assert results[0]["passed"] is False


def test_run_assertions_empty_uses_2xx_fallback():
    """没有断言规则时，默认检查 2xx。"""
    ex = _executor()
    resp = _make_resp(200, {})
    results = ex._run_assertions(resp, 100, [])
    assert results[0]["passed"] is True

    resp2 = _make_resp(500, {})
    results2 = ex._run_assertions(resp2, 100, [])
    assert results2[0]["passed"] is False


# ── 断言期望值变量化（CSV 逐行对照）─────────────────────────────────────

def test_assertion_expected_var_from_csv_row_pass():
    """CSV 期望列逐行判断：该行 expect 命中下游响应即通过。"""
    ex = _executor()
    resp = _make_resp(200, {"data": {"answer": "北京"}})
    a = {"type": "json_path", "path": "$.data.answer", "expected": "{{var:expect}}", "match_type": "equals"}
    results = ex._run_assertions(resp, 100, [a], var_store={"expect": "北京"})
    assert results[0]["passed"] is True
    assert results[0]["expected"] == "北京"  # 报告里展示解析后的期望，不是占位符


def test_assertion_expected_var_from_csv_row_fail():
    """该行期望与实际不符即失败，期望/实际都落在结果里供对照展示。"""
    ex = _executor()
    resp = _make_resp(200, {"data": {"answer": "上海"}})
    a = {"type": "json_path", "path": "$.data.answer", "expected": "{{var:expect}}", "match_type": "equals"}
    results = ex._run_assertions(resp, 100, [a], var_store={"expect": "北京"})
    assert results[0]["passed"] is False
    assert results[0]["expected"] == "北京" and results[0]["actual"] == "上海"


def test_assertion_expected_var_missing_keeps_placeholder():
    """变量没接上时保留占位符原样：失败信息能直接看出是哪个变量缺了。"""
    ex = _executor()
    resp = _make_resp(200, {"code": 0})
    a = {"type": "json_path", "path": "$.code", "expected": "{{var:expect}}", "match_type": "equals"}
    results = ex._run_assertions(resp, 100, [a], var_store={})
    assert results[0]["passed"] is False
    assert results[0]["expected"] == "{{var:expect}}"


def test_assertion_expected_var_type_preserved():
    """上游提取的 int 变量整串占位符解析后保持原类型，equals 精确命中。"""
    ex = _executor()
    resp = _make_resp(200, {"count": 42})
    a = {"type": "json_path", "path": "$.count", "expected": "{{var:n}}", "match_type": "equals"}
    results = ex._run_assertions(resp, 100, [a], var_store={"n": 42})
    assert results[0]["passed"] is True
    assert results[0]["expected"] == 42 and isinstance(results[0]["expected"], int)


def test_assertion_status_code_var_string_ok():
    """CSV 行值全是字符串：状态码期望 "200" 也要判过，不能严格 == 误判。"""
    ex = _executor()
    resp = _make_resp(200, {})
    results = ex._run_assertions(resp, 100, [{"type": "status_code", "expected": "{{var:code}}"}],
                                 var_store={"code": "200"})
    assert results[0]["passed"] is True


def test_assertion_response_time_var_threshold_ok():
    """响应时间阈值也支持变量：字符串 "1000" 转数值后比较，不抛 TypeError。"""
    ex = _executor()
    resp = _make_resp(200, {})
    results = ex._run_assertions(resp, 500, [{"type": "response_time", "max_ms": "{{var:limit}}"}],
                                 var_store={"limit": "1000"})
    assert results[0]["passed"] is True


def test_assertion_expected_var_mixed_text_contains():
    """混合文本占位符：前缀-{{var:x}} 替换后走 contains 对照。"""
    ex = _executor()
    resp = _make_resp(200, {"msg": "订单号: ORD-8899 已创建"})
    a = {"type": "json_path", "path": "$.msg", "expected": "ORD-{{var:oid}}", "match_type": "contains"}
    results = ex._run_assertions(resp, 100, [a], var_store={"oid": "8899"})
    assert results[0]["passed"] is True


def test_assertion_no_var_store_static_behavior_unchanged():
    """不传 var_store（普通单跑）时静态期望行为与旧版完全一致。"""
    ex = _executor()
    resp = _make_resp(200, {"code": 0})
    a = {"type": "json_path", "path": "$.code", "expected": 0, "match_type": "equals"}
    results = ex._run_assertions(resp, 100, [a])
    assert results[0]["passed"] is True


# ── _eval_json_path ───────────────────────────────────────────────────────────

def test_eval_json_path_equals_pass():
    ex = _executor()
    resp = _make_resp(200, {"code": 0, "msg": "success"})
    a = {"type": "json_path", "path": "$.code", "expected": 0, "match_type": "equals"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is True
    assert r["actual"] == 0


def test_eval_json_path_equals_fail():
    ex = _executor()
    resp = _make_resp(200, {"code": 1})
    a = {"type": "json_path", "path": "$.code", "expected": 0, "match_type": "equals"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is False


def test_eval_json_path_contains():
    ex = _executor()
    resp = _make_resp(200, {"msg": "hello world"})
    a = {"type": "json_path", "path": "$.msg", "expected": "hello", "match_type": "contains"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is True


def test_eval_json_path_exists():
    ex = _executor()
    resp = _make_resp(200, {"token": "abc"})
    a = {"type": "json_path", "path": "$.token", "expected": None, "match_type": "exists"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is True


def test_eval_json_path_not_exists():
    ex = _executor()
    resp = _make_resp(200, {"code": 0})
    a = {"type": "json_path", "path": "$.token", "expected": None, "match_type": "not_exists"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is True


def test_eval_json_path_not_empty_pass():
    ex = _executor()
    resp = _make_resp(200, {"list": [1, 2, 3]})
    a = {"type": "json_path", "path": "$.list", "expected": None, "match_type": "not_empty"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is True


def test_eval_json_path_not_empty_fail():
    ex = _executor()
    resp = _make_resp(200, {"list": []})
    a = {"type": "json_path", "path": "$.list", "expected": None, "match_type": "not_empty"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is False


def test_eval_json_path_type_string():
    ex = _executor()
    resp = _make_resp(200, {"name": "alice"})
    a = {"type": "json_path", "path": "$.name", "expected": "string", "match_type": "type"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is True


def test_eval_json_path_type_number():
    ex = _executor()
    resp = _make_resp(200, {"count": 42})
    a = {"type": "json_path", "path": "$.count", "expected": "number", "match_type": "type"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is True


def test_eval_json_path_type_mismatch():
    ex = _executor()
    resp = _make_resp(200, {"flag": True})
    a = {"type": "json_path", "path": "$.flag", "expected": "string", "match_type": "type"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is False


def test_eval_json_path_regex_pass():
    ex = _executor()
    resp = _make_resp(200, {"phone": "13812345678"})
    a = {"type": "json_path", "path": "$.phone", "expected": r"^1\d{10}$", "match_type": "regex"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is True


def test_eval_json_path_regex_fail():
    ex = _executor()
    resp = _make_resp(200, {"phone": "not_a_phone"})
    a = {"type": "json_path", "path": "$.phone", "expected": r"^1\d{10}$", "match_type": "regex"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is False


def test_eval_json_path_non_json_response():
    ex = _executor()
    resp = _make_resp(200)   # json() 会抛 Exception
    a = {"type": "json_path", "path": "$.code", "expected": 0, "match_type": "equals"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is False
    assert "响应非JSON" in r.get("error", "")


def test_eval_json_path_missing_field():
    ex = _executor()
    resp = _make_resp(200, {"other": 1})
    a = {"type": "json_path", "path": "$.code", "expected": 0, "match_type": "equals"}
    r = ex._eval_json_path(resp, a)
    assert r["passed"] is False
    assert r["actual"] is None


# ══════════════════════════════════════════════════════════════════════════════
# 数据驱动 / 共享上下文（期 1）
#   A1 path/base_url 占位符解析
#   A2 shared_context 复用 client + 前置只跑一次 + 统一 flush
# 用 unittest.mock.patch.object 而非 pytest 夹具，保证无 pytest-asyncio 也能跑
# ══════════════════════════════════════════════════════════════════════════════

import asyncio
from unittest.mock import patch

import skills.api_executor as _exec_mod


class _FakeClient:
    """记录每次请求，替代 httpx.AsyncClient（不产生任何真实网络）。"""

    def __init__(self, json_data=None):
        self.calls = []
        self.closed = False
        self._json = json_data if json_data is not None else {"code": 0}

    async def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return _make_resp(200, self._json)

    async def aclose(self):
        self.closed = True


def _noop_flush():
    async def _flush(source_project="", workspace_id=None):
        return None
    return _flush


# ── _as_str ───────────────────────────────────────────────────────────────────

def test_as_str_passthrough_and_coerce():
    from skills.api_executor import _as_str
    assert _as_str("abc") == "abc"
    assert _as_str(42) == "42"
    assert _as_str(None) == ""
    assert _as_str(None, "/") == "/"


# ── A1：path / base_url 占位符解析 ────────────────────────────────────────────

def test_run_case_resolves_path_placeholder():
    ex = _executor()
    client = _FakeClient()
    case = {"id": 1, "name": "详情", "method": "GET", "path": "/users/{{var:uid}}/orders",
            "assertions": [{"type": "status_code", "expected": 200}]}
    asyncio.run(ex._run_case(client, "http://svc", case, {}, {},
                             var_store={"uid": "u1001"}))
    assert client.calls[0][1] == "http://svc/users/u1001/orders"


def test_run_case_path_placeholder_numeric_value_no_typeerror():
    """整个值就是占位符时 resolve_str 会做 JSON 类型推断返回 int，拼接前必须转字符串。"""
    ex = _executor()
    client = _FakeClient()
    case = {"id": 1, "name": "端口", "method": "GET", "path": "{{var:port}}",
            "assertions": [{"type": "status_code", "expected": 200}]}
    r = asyncio.run(ex._run_case(client, "http://svc:", case, {}, {},
                                 var_store={"port": "8080"}))
    assert client.calls[0][1] == "http://svc:8080"
    assert r["status"] == "passed"


def test_run_case_resolves_base_url_placeholder():
    ex = _executor()
    client = _FakeClient()
    case = {"id": 1, "name": "健康", "method": "GET", "path": "/health",
            "assertions": [{"type": "status_code", "expected": 200}]}
    asyncio.run(ex._run_case(client, "http://{{var:host}}", case, {}, {},
                             var_store={"host": "10.0.0.9"}))
    assert client.calls[0][1] == "http://10.0.0.9/health"


def test_run_case_missing_var_keeps_literal_placeholder():
    """引用不到的变量保持原文，报告里能看出是哪个占位符没被替换。"""
    ex = _executor()
    client = _FakeClient()
    case = {"id": 1, "name": "缺参", "method": "GET", "path": "/u/{{var:uid}}",
            "assertions": [{"type": "status_code", "expected": 200}]}
    asyncio.run(ex._run_case(client, "http://svc", case, {}, {}, var_store={}))
    assert client.calls[0][1] == "http://svc/u/{{var:uid}}"


# ── A2：无 ctx 时每次自建自关 client ─────────────────────────────────────────

def test_execute_cases_without_ctx_closes_own_client():
    ex = _executor()
    client = _FakeClient()
    proj = {"name": "p", "base_url": "http://svc"}
    case = {"id": 1, "name": "c", "method": "GET", "path": "/x",
            "assertions": [{"type": "status_code", "expected": 200}]}
    with patch.object(_exec_mod.ApiExecutor, "_build_client", return_value=client), \
         patch.object(_exec_mod, "flush_global_vars", _noop_flush()):
        summary = asyncio.run(ex.execute_cases(proj, [case]))
    assert summary["passed"] == 1
    assert client.closed is True


# ── A2：shared_context 复用 client、前置只跑一次 ─────────────────────────────

def test_shared_context_reuses_client_and_runs_setup_once():
    ex = _executor()
    created, setup_runs, flushes = [], [], []

    def fake_build(self, project):
        c = _FakeClient()
        created.append(c)
        return c

    async def fake_setup(self, client, setup_cases, custom_scripts, var_store, progress_cb):
        setup_runs.append(1)
        var_store["token"] = "TK"

    async def fake_flush(source_project="", workspace_id=None):
        flushes.append(source_project)

    proj = {"name": "p1", "base_url": "http://svc",
            "setup_cases": [{"case_id": 7, "project_id": 3, "label": "登录"}]}
    case = {"id": 1, "name": "c", "method": "GET", "path": "/x",
            "assertions": [{"type": "status_code", "expected": 200}]}

    async def run():
        with patch.object(_exec_mod.ApiExecutor, "_build_client", fake_build), \
             patch.object(_exec_mod.ApiExecutor, "_run_setup_cases", fake_setup), \
             patch.object(_exec_mod, "flush_global_vars", fake_flush):
            async with ex.shared_context(proj) as ctx:
                for _ in range(3):
                    await ex.execute_cases(proj, [case], ctx=ctx)
        return ctx

    ctx = asyncio.run(run())
    assert len(created) == 1, "整个数据集只应创建 1 个 client"
    assert len(created[0].calls) == 3
    assert created[0].closed is True, "退出 shared_context 必须关闭 client"
    assert len(setup_runs) == 1, "前置登录只应跑 1 次，而不是每行 1 次"
    # 1 次在前置之后，1 次在 shared_context 退出；不能每行都下库
    assert len(flushes) == 2
    assert ctx.var_store == {"token": "TK"}


def test_shared_context_isolates_row_vars_between_calls():
    """行内提取的局部变量不能漏到下一行，否则第 1 行的 userId 会污染第 2 行。"""
    ex = _executor()
    client = _FakeClient(json_data={"code": 0, "userId": "FROM_ROW_1"})
    proj = {"name": "p2", "base_url": "http://svc"}
    case = {"id": 1, "name": "c", "method": "GET", "path": "/x",
            "assertions": [{"type": "status_code", "expected": 200}],
            "var_extracts": [{"name": "uid", "path": "$.userId", "scope": "local"}]}

    async def run():
        # 必须把 client 也换成假的，否则会真的去请求 http://svc
        with patch.object(_exec_mod.ApiExecutor, "_build_client", return_value=client), \
             patch.object(_exec_mod, "flush_global_vars", _noop_flush()):
            async with ex.shared_context(proj) as ctx:
                ctx.var_store["token"] = "TK"
                r1 = await ex.execute_cases(proj, [case], ctx=ctx,
                                            extra_var_store={"row_no": "1"})
                assert r1["results"][0]["extracted_vars"]["uid"] == "FROM_ROW_1"
                # 第二行不带 row_no，若变量串了会拿到 FROM_ROW_1
                r2 = await ex.execute_cases(proj, [case], ctx=ctx)
        return ctx, r1, r2

    client = _FakeClient(json_data={"code": 0, "userId": "FROM_ROW_1"})
    ctx, r1, r2 = asyncio.run(run())
    assert r1["results"][0]["status"] == "passed", r1["results"][0].get("error")
    assert len(client.calls) == 2, "两行必须共用同一个 client，不能各建一个"
    assert "uid" not in ctx.var_store, "局部提取变量不能进入共享池"
    assert r2["results"][0]["status"] == "passed"
    assert r1["results"][0]["case_id"] == r2["results"][0]["case_id"] == 1


def test_shared_context_setup_not_rerun_on_second_call():
    """setup_done 后即便复用同一个 ctx 调第二批次，也不会重复登录。"""
    ex = _executor()
    client = _FakeClient()
    setup_runs = []

    async def fake_setup(self, client, setup_cases, custom_scripts, var_store, progress_cb):
        setup_runs.append(1)

    proj = {"name": "p3", "base_url": "http://svc",
            "setup_cases": [{"case_id": 7, "project_id": 3}]}
    case = {"id": 1, "name": "c", "method": "GET", "path": "/x",
            "assertions": [{"type": "status_code", "expected": 200}]}

    async def run():
        with patch.object(_exec_mod.ApiExecutor, "_build_client", return_value=client), \
             patch.object(_exec_mod.ApiExecutor, "_run_setup_cases", fake_setup), \
             patch.object(_exec_mod, "flush_global_vars", _noop_flush()):
            async with ex.shared_context(proj) as ctx:
                await ex.execute_cases(proj, [case], ctx=ctx)
                await ex.execute_cases(proj, [case], ctx=ctx)
                await ex.execute_cases(proj, [case], ctx=ctx)

    asyncio.run(run())
    assert len(setup_runs) == 1
    assert len(client.calls) == 3
    assert client.closed is True


# ── 容器保真端到端：JSON 文本变量进 body 仍须是字符串 ─────────────────────

def test_run_case_json_text_var_stays_string_in_body():
    """③ 的 userPrompt 整体引用 ② 提取的 JSON 文本：发出去必须仍是字符串，
    转成对象服务端必报 Invalid Parameter（实测事故回归）。"""
    ex = _executor()
    client = _FakeClient()
    content = '{\n  "seo_title": "x"\n}'
    case = {"id": 1, "name": "校验", "method": "POST", "path": "/p",
            "body_type": "json", "body": {"userPrompt": "{{var:dev_content}}"},
            "assertions": [{"type": "status_code", "expected": 200}]}
    r = asyncio.run(ex._run_case(client, "http://svc", case, {}, {},
                                 var_store={"dev_content": content}))
    sent = client.calls[0][2]["json"]
    assert isinstance(sent["userPrompt"], str)
    assert sent["userPrompt"] == content
    assert r["status"] == "passed"


# ── 轮询超时 = 用例失败（不能只写备注不改 status）─────────────────────

def test_poll_timeout_marks_case_failed():
    ex = _executor()
    client = _FakeClient(json_data={"result": {"status": "running"}})
    case = {"id": 1, "name": "等done", "method": "POST", "path": "/q",
            "assertions": [{"type": "status_code", "expected": 200}],
            "poll_config": {"path": "$.result.status", "mode": "equals",
                            "expect": "done", "interval_ms": 200, "max_wait_ms": 600}}
    r = asyncio.run(ex._run_case(client, "http://svc", case, {}, {}))
    assert r["poll"]["satisfied"] is False
    assert r["poll"]["attempts"] >= 2
    assert r["status"] == "failed"
    assert "轮询超时" in r["error"]


def test_poll_satisfied_keeps_passed():
    ex = _executor()
    client = _FakeClient(json_data={"result": {"status": "done"}})
    case = {"id": 1, "name": "等done", "method": "POST", "path": "/q",
            "assertions": [{"type": "status_code", "expected": 200}],
            "poll_config": {"path": "$.result.status", "mode": "equals",
                            "expect": "done", "interval_ms": 200, "max_wait_ms": 600}}
    r = asyncio.run(ex._run_case(client, "http://svc", case, {}, {}))
    assert r["poll"]["satisfied"] is True
    assert r["status"] == "passed"
