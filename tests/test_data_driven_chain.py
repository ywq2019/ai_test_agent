"""
数据驱动「联动下游依赖链」的离线回归。

背景：①创建→②查询→③加工→④查结果 四条用例靠前置引用串成链，CSV 只参数化 ①。
开启 include_downstream 后每行数据按依赖序串跑整链，提取变量行内接力、行间隔离。

覆盖：build_downstream_chain 的依赖序收集（线性/分支/环/无关用例/脏引用）、
execute_cases + shared_context 的整链端到端（请求体变量接力、前置同批幂等 skipped、
行间提取隔离、ctx.var_store 不残留局部变量、进度消息带真实用例名）。

纯函数 + asyncio.run + 打桩，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import asyncio
import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import skills.api_executor as _exec_mod
from skills.api_executor import ApiExecutor, build_downstream_chain


def _ref(case_id, project_id=1):
    return {"case_id": case_id, "project_id": project_id, "label": f"前置#{case_id}"}


def _case(cid, name, setup_refs=None):
    return {"id": cid, "name": name, "method": "POST", "path": f"/api/{cid}",
            "enabled": True, "setup_cases": setup_refs or []}


# ── build_downstream_chain：链收集 ────────────────────────────────────────────

def test_chain_linear_dependency_order():
    """②依赖①、③依赖②、④依赖③：即使输入乱序，链也按依赖序输出。"""
    c1, c2, c3, c4 = (_case(1, "创建"), _case(2, "查询", [_ref(1)]),
                      _case(3, "加工", [_ref(2)]), _case(4, "查结果", [_ref(3)]))
    chain = build_downstream_chain([c4, c2, c1, c3], 1)
    assert [c["id"] for c in chain] == [1, 2, 3, 4]


def test_chain_branch_collects_all_dependents():
    """① 有两个直接下游 ②③，④ 依赖 ②：全部入链且依赖者排在被依赖者之后。"""
    c1 = _case(1, "创建")
    c2, c3 = _case(2, "查询A", [_ref(1)]), _case(3, "查询B", [_ref(1)])
    c4 = _case(4, "加工", [_ref(2)])
    chain = build_downstream_chain([c1, c2, c3, c4], 1)
    ids = [c["id"] for c in chain]
    assert set(ids) == {1, 2, 3, 4}
    assert ids.index(1) < ids.index(2) < ids.index(4)
    assert ids.index(1) < ids.index(3)


def test_chain_cycle_is_truncated():
    """①↔② 互相引用不能死循环，各入链一次即止。"""
    c1, c2 = _case(1, "A", [_ref(2)]), _case(2, "B", [_ref(1)])
    chain = build_downstream_chain([c1, c2], 1)
    assert [c["id"] for c in chain] == [1, 2]


def test_chain_missing_root_returns_empty():
    assert build_downstream_chain([_case(1, "A")], 99) == []
    assert build_downstream_chain([], 1) == []


def test_chain_no_downstream_returns_root_only():
    """没有下游时只返回 root，路由据此回退单用例，行为与旧版一致。"""
    c1, other = _case(1, "创建"), _case(2, "无关用例")
    chain = build_downstream_chain([c1, other], 1)
    assert [c["id"] for c in chain] == [1]


def test_chain_unrelated_cases_excluded():
    """前置指向链外用例的不会被误收：③ 依赖的是 ⑤ 而不是链内的 ①②。"""
    c1, c2 = _case(1, "创建"), _case(2, "查询", [_ref(1)])
    c3, c5 = _case(3, "别的链", [_ref(5)]), _case(5, "外部用例")
    chain = build_downstream_chain([c1, c2, c3, c5], 1)
    assert [c["id"] for c in chain] == [1, 2]


def test_chain_tolerates_dirty_setup_entries():
    """setup_cases 里混入 None / 缺 case_id 的脏数据不能炸，正常引用照常入链。"""
    c1 = _case(1, "创建")
    c2 = _case(2, "查询", [None, "脏字符串", {"label": "缺id"}, _ref(1)])
    chain = build_downstream_chain([c1, c2], 1)
    assert [c["id"] for c in chain] == [1, 2]


# ── 端到端：shared_context + 整链逐行执行 ─────────────────────────────────────

def _make_resp(json_data):
    resp = MagicMock()
    resp.status_code = 200
    resp.text = str(json_data)
    resp.json.return_value = json_data
    return resp


class _SeqClient:
    """按调用顺序回放响应，并记录每次请求的 method/url/json，供断言变量接力。"""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []
        self.closed = False

    async def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, "json": kwargs.get("json")})
        return self._responses.pop(0)

    async def aclose(self):
        self.closed = True


def _chain_cases():
    """①创建(CSV prompt)→②查询(taskId)→③加工(genId)→④查结果(resultId)。"""
    c1 = _case(1, "创建任务")
    c1.update(body={"userPrompt": "{{var:prompt}}"}, body_type="json",
              var_extracts=[{"name": "taskId", "path": "$.data.taskId"}])
    c2 = _case(2, "查询任务", [_ref(1)])
    c2.update(body={"taskId": "{{var:taskId}}"}, body_type="json",
              var_extracts=[{"name": "genId", "path": "$.data.genId"}])
    c3 = _case(3, "加工内容", [_ref(2)])
    c3.update(body={"genId": "{{var:genId}}"}, body_type="json",
              var_extracts=[{"name": "resultId", "path": "$.data.resultId"}])
    c4 = _case(4, "查询结果", [_ref(3)])
    c4.update(body={"resultId": "{{var:resultId}}"}, body_type="json")
    return [c1, c2, c3, c4]


def _run_rows(rows):
    """模拟路由 _bg：共享 ctx 下每行跑一次整链，返回 (client, 每行 results, 进度消息, ctx)。"""
    chain = build_downstream_chain(_chain_cases()[::-1], 1)   # 故意乱序输入
    responses = []
    for r in ("r1", "r2"):
        responses += [_make_resp({"data": {"taskId": f"T-{r}"}}),
                      _make_resp({"data": {"genId": f"G-{r}"}}),
                      _make_resp({"data": {"resultId": f"R-{r}"}}),
                      _make_resp({"data": {"content": f"ok-{r}"}})]
    client = _SeqClient(responses[:len(rows) * 4])
    ex = ApiExecutor()
    proj = {"name": "p", "base_url": "http://x", "setup_cases": []}
    progress = []
    row_results = []

    async def cb(p):
        progress.append(p)

    async def _flush(source_project="", **kw):
        pass

    async def run():
        with patch.object(ex, "_build_client", return_value=client), \
                patch.object(_exec_mod, "flush_global_vars", _flush):
            async with ex.shared_context(proj) as ctx:
                for row in rows:
                    summary = await ex.execute_cases(
                        proj, chain, progress_cb=cb, extra_var_store=row, ctx=ctx)
                    row_results.append(summary["results"])
                return ctx

    ctx = asyncio.run(run())
    return client, row_results, progress, ctx


def test_chain_e2e_variable_relay_per_row():
    """每行 4 次请求：②③④ 的请求体拿到的是同一行上游刚提取的值。"""
    rows = [{"prompt": "写周报"}, {"prompt": "写月报"}]
    client, row_results, _, _ = _run_rows(rows)
    assert len(client.calls) == 8
    bodies = [c["json"] for c in client.calls]
    assert bodies[0] == {"userPrompt": "写周报"}
    assert bodies[1] == {"taskId": "T-r1"}
    assert bodies[2] == {"genId": "G-r1"}
    assert bodies[3] == {"resultId": "R-r1"}
    # 第二行拿到的是第二行自己的提取值，不是第一行残留
    assert bodies[4] == {"userPrompt": "写月报"}
    assert bodies[5] == {"taskId": "T-r2"}
    assert bodies[6] == {"genId": "G-r2"}
    assert bodies[7] == {"resultId": "R-r2"}
    assert all(r["status"] == "passed" for rr in row_results for r in rr)
    assert [len(rr) for rr in row_results] == [4, 4]


def test_chain_e2e_setup_skipped_within_batch():
    """链内前置刚在本批跑过，②③④ 的 setup_results 应为 skipped 而非重打接口。"""
    _, row_results, _, _ = _run_rows([{"prompt": "a"}, {"prompt": "b"}])
    for rr in row_results:
        assert "setup_results" not in rr[0]              # ① 无前置
        for r in rr[1:]:
            assert r["setup_results"][0]["status"] == "skipped"


def test_chain_e2e_no_local_vars_leak_into_ctx():
    """行内提取的 taskId/genId/resultId 是局部变量，不能残留进共享 ctx。"""
    _, _, _, ctx = _run_rows([{"prompt": "a"}, {"prompt": "b"}])
    for k in ("taskId", "genId", "resultId", "prompt"):
        assert k not in ctx.var_store


def test_chain_e2e_progress_carries_real_case_name():
    """进度消息必须带链内真实用例名，前端才能显示「第 N 行 · 查询任务」。"""
    _, _, progress, _ = _run_rows([{"prompt": "a"}])
    names = [p["case_name"] for p in progress if "case_name" in p]
    assert names == ["创建任务", "查询任务", "加工内容", "查询结果"]