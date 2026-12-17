"""
测试计划执行链路同步的离线回归（CSV 数据行 / 进度恢复 / 分享页与 PDF 渲染）。

背景：单测执行已支持「断言期望值变量化 + 行间并行 + 切菜单进度恢复」，
计划执行链路要同步：与单测同构的段/链模型（绑数据集步骤按行展开，
有依赖的下游步骤每行整链串跑、变量行内接力，连续行段按并发数并行，
定时 / CI 保持串行）、_plan_exec_tasks 状态快照供 exec-status 回查、
分享页与 PDF 报告补「数据行」展示并修复断言渲染取 field/comparator 永远为空的既有 bug。

覆盖：_build_plan_segments 的链构建（前置引用 / 请求变量接力 / 断言变量接力 /
只向后收 / 被链步骤数据集不展开 / 用例缺失回退 / global 不接力）；
_run_exec_blocks 的串行等价 / 真并行峰值 / 普通段屏障 / 保序；
状态注册表生命周期（done 抬满进度、failed 保留原进度、
错误截断、TTL、卡死兑底写回、深副本）；run 端点并发解析与定时 / CI 串行接线；
assertion_text 各断言类型文案与 HTML 转义；前端源码接线检查。

纯函数 + 打桩，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import asyncio
import contextlib
import inspect
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.routes import test_plans as tp
from api.report_render import (assertion_text, build_plan_report_html, group_csv_rows,
                               _cell_text, _csv_compare_html)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PID = 91


def _read_ui(rel):
    with open(os.path.join(ROOT, "ui", "src", rel), encoding="utf-8") as f:
        return f.read()


# ── 段/链模型：与单测执行 _build_exec_segments 同构 ─────────────────────

def _st(case_id, rows=None, dataset_id=None):
    return {"case_id": case_id, "case_project_id": 1, "sort_order": 0,
            "dataset_id": dataset_id, "rows": rows or []}


def _case(cid, extracts=(), body=None, deps=(), assertions=None):
    return {"id": cid, "name": f"用例{cid}",
            "setup_cases": [{"case_id": d, "project_id": 1} for d in deps],
            "var_extracts": [{"name": n, "path": "$.x", "scope": "local"}
                             if isinstance(n, str) else n for n in extracts],
            "body": body, "assertions": assertions or []}


def _segs(steps, cases):
    return tp._build_plan_segments(steps, {c["id"]: c for c in cases})


def test_no_binding_single_plain_segment():
    """没有任何绑定：整批一段，保持批次共享变量旧语义。"""
    segs = _segs([_st(1), _st(2)], [_case(1), _case(2, deps=(1,))])
    assert len(segs) == 1
    chain, row, ds_id = segs[0]
    assert chain == [0, 1] and row is None and ds_id is None


def test_bound_root_expands_rows_with_chain():
    """绑定根按行展开，后续依赖步骤每行整链串跑（获取taskid→查结果→校验）。"""
    steps = [_st(1, rows=[{"q": "a"}, {"q": "b"}], dataset_id=7),
             _st(2), _st(3)]
    cases = [_case(1), _case(2, deps=(1,)), _case(3, deps=(2,))]
    segs = _segs(steps, cases)
    assert len(segs) == 2
    for i, (chain, row, ds_id) in enumerate(segs):
        assert chain == [0, 1, 2]
        assert row == {"q": "ab"[i]} and ds_id == 7


def test_var_relay_chain_without_setup():
    """不配前置、靠请求 {{var:x}} 接力也算依赖边，否则下游漏成普通段只跑一遍。"""
    steps = [_st(1, rows=[{"q": "a"}, {"q": "b"}], dataset_id=7), _st(2), _st(3)]
    cases = [_case(1, extracts=("taskId",)),
             _case(2, extracts=("content",), body={"taskId": "{{var:taskId}}"}),
             _case(3, body={"c": "{{var:content}}"})]
    segs = _segs(steps, cases)
    assert len(segs) == 2
    assert all(chain == [0, 1, 2] for chain, _, _ in segs)


def test_assertion_var_relay_joins_chain():
    """“-校验”步骤只在断言期望值里消费上游变量：不扫断言会漏成普通段，
    只跑一遍拿共享池里最后完成行的变量，逐行关联被切断。"""
    steps = [_st(1, rows=[{"q": "a"}, {"q": "b"}], dataset_id=7), _st(2)]
    cases = [_case(1, extracts=("taskId",)),
             _case(2, assertions=[{"type": "json_path", "path": "$.id",
                                   "match_type": "equals", "expected": "{{var:taskId}}"}])]
    segs = _segs(steps, cases)
    assert len(segs) == 2
    assert all(chain == [0, 1] for chain, _, _ in segs)


def test_chain_only_collects_forward_steps():
    """链只向后收：步骤顺序即前置顺序，根前面的依赖步骤不被吞进链。"""
    steps = [_st(2), _st(1, rows=[{"q": "a"}], dataset_id=7)]
    segs = _segs(steps, [_case(1), _case(2, deps=(1,))])
    assert len(segs) == 2
    assert segs[0] == ([0], None, None)
    assert segs[1][0] == [1] and segs[1][1] == {"q": "a"}


def test_chained_step_own_dataset_not_expanded():
    """被收进链的步骤自身数据集不再展开：每行只跑一遍整链，不笛卡尔积。"""
    steps = [_st(1, rows=[{"q": "a"}, {"q": "b"}], dataset_id=7),
             _st(2, rows=[{"x": "1"}, {"x": "2"}, {"x": "3"}], dataset_id=8)]
    segs = _segs(steps, [_case(1), _case(2, deps=(1,))])
    assert len(segs) == 2
    assert all(chain == [0, 1] for chain, _, _ in segs)
    assert all(ds_id == 7 for _, _, ds_id in segs)


def test_missing_case_or_empty_rows_falls_back_to_plain():
    """用例已删 / 数据集空行：回退普通步骤单跑，不让绑定配置把执行搞挂。"""
    steps = [_st(99, rows=[{"q": "a"}], dataset_id=7), _st(2, rows=[], dataset_id=8)]
    segs = _segs(steps, [_case(2)])
    assert len(segs) == 1
    assert segs[0] == ([0, 1], None, None)


def test_global_extract_not_a_relay_edge():
    """global scope 提取住跨行共享的全局池，不算行内接力，
    不能把消费它的步骤拖进每行重跑（如登录 token）。"""
    steps = [_st(1, rows=[{"q": "a"}], dataset_id=7), _st(2)]
    cases = [_case(1, extracts=({"name": "token", "scope": "global"},)),
             _case(2, body={"t": "{{var:token}}"})]
    segs = _segs(steps, cases)
    assert len(segs) == 2
    assert segs[0][0] == [0] and segs[0][1] == {"q": "a"}
    assert segs[1] == ([1], None, None)


def test_plain_steps_keep_order_around_rows():
    """普通步骤夹在绑定步骤前后：前段合并、行段展开、后段合并，段序即步骤序。"""
    steps = [_st(1), _st(2, rows=[{"q": "a"}, {"q": "b"}], dataset_id=7), _st(3)]
    segs = _segs(steps, [_case(1), _case(2), _case(3)])
    assert len(segs) == 4
    assert segs[0] == ([0], None, None)
    assert segs[1][1] == {"q": "a"} and segs[2][1] == {"q": "b"}
    assert segs[3] == ([2], None, None)


def test_two_bound_roots_expand_independently():
    """两个绑定根各自展开，互不吞并；链内已收的下游不重复跑。"""
    steps = [_st(1, rows=[{"q": "a"}], dataset_id=7), _st(2),
             _st(3, rows=[{"x": "1"}, {"x": "2"}], dataset_id=8)]
    cases = [_case(1), _case(2, deps=(1,)), _case(3)]
    segs = _segs(steps, cases)
    assert len(segs) == 3
    assert segs[0][0] == [0, 1] and segs[0][2] == 7
    assert segs[1][0] == [2] and segs[1][1] == {"x": "1"}
    assert segs[2][0] == [2] and segs[2][1] == {"x": "2"}


# ── 行间并行：分块运行行为（计划侧接线）──────────────────────────────

def _plan_probe(segs, concurrency):
    """跑一遍分块执行，返回 (最大同时在跑数, 开始序, 完成序)。"""
    async def main():
        active, peak = 0, 0
        starts, finishes = [], []

        async def run_seg(i):
            nonlocal active, peak
            starts.append(i)
            active += 1
            peak = max(peak, active)
            # 下标越大越快完成：制造完成序与段序相反，验报告保序不受影响
            await asyncio.sleep(0.02 * (len(segs) - i))
            active -= 1
            finishes.append(i)

        await tp._run_exec_blocks(segs, run_seg, concurrency)
        return peak, starts, finishes
    return asyncio.run(main())


def test_plan_rows_really_parallel_four_groups():
    """4 行并发 4：最大同时在跑 = 4（真并行 4 组，不是换皮串行）。"""
    steps = [_st(1, rows=[{"q": c} for c in "abcd"], dataset_id=7), _st(2)]
    segs = _segs(steps, [_case(1), _case(2, deps=(1,))])
    peak, starts, _ = _plan_probe(segs, 4)
    assert peak == 4
    assert starts == [0, 1, 2, 3]   # 信号量 FIFO：行号小的先开跑


def test_plan_serial_matches_legacy_order():
    """并发 1：开始序 = 完成序 = 段序，定时 / CI 与旧版串行行为完全一致。"""
    steps = [_st(1), _st(2, rows=[{"q": "a"}, {"q": "b"}], dataset_id=7), _st(3)]
    segs = _segs(steps, [_case(1), _case(2), _case(3)])
    peak, starts, finishes = _plan_probe(segs, 1)
    assert peak == 1
    assert starts == [0, 1, 2, 3] and finishes == [0, 1, 2, 3]


def test_plan_plain_waits_for_row_block():
    """普通段必须等前面行块全部跑完才开跑（批次共享变量可能依赖行段产出）。"""
    steps = [_st(1, rows=[{"q": "a"}, {"q": "b"}], dataset_id=7), _st(2)]
    segs = _segs(steps, [_case(1), _case(2)])
    _, starts, finishes = _plan_probe(segs, 5)
    assert starts[-1] == 2               # 普通段最后开跑
    assert set(finishes[:2]) == {0, 1}   # 且开跑时两个行段都已完成


def test_plan_parallel_results_keep_segment_order():
    """完成序与段序相反时，按段下标收结果再拉平，报告顺序/行号仍照段序。"""
    steps = [_st(1, rows=[{"q": c} for c in "abc"], dataset_id=7)]
    segs = _segs(steps, [_case(1)])

    async def main():
        slots = [None] * len(segs)

        async def run_seg(i):
            await asyncio.sleep(0.01 * (len(segs) - i))   # 后面的行先完成
            slots[i] = [segs[i][1]["q"]]

        await tp._run_exec_blocks(segs, run_seg, 3)
        return [x for slot in slots for x in slot]
    assert asyncio.run(main()) == ["a", "b", "c"]


# ── 状态注册表生命周期 ────────────────────────────────────────────────────────

@contextlib.contextmanager
def _clean_registry(ttl=None, stale=None):
    original_ttl = tp._PLAN_DONE_KEEP_SECS
    original_stale = tp._PLAN_STALE_SECS
    tp._plan_exec_tasks.clear()
    if ttl is not None:
        tp._PLAN_DONE_KEEP_SECS = ttl
    if stale is not None:
        tp._PLAN_STALE_SECS = stale
    try:
        yield
    finally:
        tp._PLAN_DONE_KEEP_SECS = original_ttl
        tp._PLAN_STALE_SECS = original_stale
        tp._plan_exec_tasks.clear()


def _start(steps_meta=None):
    tp._plan_task_start(PID, 2, 5, steps_meta or [
        {"case_name": "登录", "row_total": 1},
        {"case_name": "查询", "row_total": 4},
    ])


def test_start_snapshot_shape():
    with _clean_registry():
        _start()
        task = tp._plan_task_view(PID)
        assert task["status"] == "running" and task["percent"] == 0
        assert (task["total_steps"], task["total_runs"], task["done_runs"]) == (2, 5, 0)
        assert [s["rowTotal"] for s in task["steps"]] == [1, 4]
        assert all(s["status"] == "pending" for s in task["steps"])


def test_step_update_targets_only_matching_step():
    with _clean_registry():
        _start()
        tp._plan_task_step(PID, 2, status="running", rowDone=2)
        task = tp._plan_task_view(PID)
        assert task["steps"][0]["status"] == "pending"
        assert task["steps"][1]["status"] == "running" and task["steps"][1]["rowDone"] == 2


def test_update_and_step_on_unknown_plan_are_noop():
    with _clean_registry():
        tp._plan_task_update(999, percent=50)
        tp._plan_task_step(999, 1, status="running")
        assert tp._plan_task_view(999) is None


def test_finish_done_carries_summary_and_full_percent():
    with _clean_registry():
        _start()
        tp._plan_task_update(PID, percent=60, done_runs=3)
        tp._plan_task_finish(PID, "done", total=5, passed=4, failed=1,
                             pass_rate=80.0, report_id=12, result_status="failed")
        task = tp._plan_task_view(PID)
        assert task["status"] == "done" and task["percent"] == 100
        assert (task["total"], task["passed"], task["failed"]) == (5, 4, 1)
        assert task["report_id"] == 12 and task["result_status"] == "failed"
        assert task["finished_at"]


def test_finish_failed_keeps_percent_and_truncates_error():
    with _clean_registry():
        _start()
        tp._plan_task_update(PID, percent=30)
        tp._plan_task_finish(PID, "failed", error="X" * 5000)
        task = tp._plan_task_view(PID)
        assert task["status"] == "failed" and task["percent"] == 30
        assert len(task["error"]) == 300


def test_view_expires_finished_task_but_never_running():
    with _clean_registry(ttl=-1):
        _start()
        assert tp._plan_task_view(PID)["status"] == "running"
        tp._plan_task_finish(PID, "done")
        assert tp._plan_task_view(PID) is None
        assert PID not in tp._plan_exec_tasks


def test_view_marks_stale_running_as_failed_and_writes_back():
    with _clean_registry(stale=60):
        _start()
        tp._plan_exec_tasks[PID]["updated_at"] = time.time() - 61
        task = tp._plan_task_view(PID)
        assert task["status"] == "failed" and "超时未响应" in task["error"]
        assert tp._plan_exec_tasks[PID]["status"] == "failed"   # 兜底落回注册表


def test_progress_update_postpones_stale_deadline():
    with _clean_registry(stale=60):
        _start()
        tp._plan_exec_tasks[PID]["updated_at"] = time.time() - 59
        tp._plan_task_update(PID, done_runs=1)
        assert tp._plan_task_view(PID)["status"] == "running"


def test_view_returns_deep_copy_of_steps():
    with _clean_registry():
        _start()
        snap = tp._plan_task_view(PID)
        snap["percent"] = 999
        snap["steps"][0]["status"] = "failed"
        fresh = tp._plan_task_view(PID)
        assert fresh["percent"] == 0
        assert fresh["steps"][0]["status"] == "pending"


# ── 路由与执行链路接线 ────────────────────────────────────────────────────────

def test_exec_status_route_is_registered():
    paths = {r.path for r in tp.router.routes}
    assert "/test-plans/{plan_id}/exec-status" in paths


def test_run_endpoint_parses_and_clamps_row_concurrency():
    src = inspect.getsource(tp.run_test_plan)
    assert "row_concurrency" in src
    assert "max(1, min(int(" in src            # 钳到 1..10，防传 0 / 负数 / 超大
    assert "row_concurrency=row_concurrency" in src


def test_execute_bg_tracks_full_lifecycle():
    src = inspect.getsource(tp._execute_plan_bg)
    assert "_plan_task_start(plan_id," in src
    assert '_plan_task_finish(plan_id, "done"' in src
    assert '_plan_task_finish(plan_id, "failed"' in src
    assert "_build_plan_segments(" in src    # 段/链模型：逐行关联不断
    assert "_run_exec_blocks(" in src        # 连续行段按并发数并行
    assert "started_steps" in src            # plan_step_start 每步只发一次
    assert "row_concurrency: int = 1" in src   # 默认串行


def test_scheduler_and_webhook_stay_serial():
    """定时 / CI 无人值守：不传 row_concurrency，保持既有串行行为。"""
    trig = inspect.getsource(tp.trigger_test_plan)
    assert "_execute_plan_bg" in trig and "row_concurrency" not in trig
    with open(os.path.join(ROOT, "api", "scheduler.py"), encoding="utf-8") as f:
        sched = f.read()
    assert '_execute_plan_bg(plan_id, executed_by="scheduler")' in sched


# ── 断言文案（分享页 / PDF 同口径）────────────────────────────────────────────

def test_assertion_text_status_code():
    a = {"type": "status_code", "expected": 200, "actual": 404, "passed": False}
    assert assertion_text(a) == "状态码 200 → 404"


def test_assertion_text_json_path_equals():
    a = {"type": "json_path", "path": "$.data.id", "match_type": "equals",
         "expected": 5, "actual": 5, "passed": True}
    assert assertion_text(a) == "$.data.id 等于 5 → 5"


def test_assertion_text_unary_omits_expected():
    a = {"type": "json_path", "path": "$.token", "match_type": "exists",
         "expected": None, "actual": "tk", "passed": True}
    assert assertion_text(a) == "$.token 存在 → tk"


def test_assertion_text_response_time():
    a = {"type": "response_time", "max_ms": 3000, "actual_ms": 120, "passed": True}
    assert assertion_text(a) == "响应时间 ≤ 3000ms → 120ms"


def test_assertion_text_header_and_size():
    h = {"type": "header", "name": "Content-Type", "match_type": "contains",
         "expected": "json", "actual": "application/json", "passed": True}
    assert assertion_text(h) == "响应头 Content-Type 包含 json → application/json"
    s = {"type": "response_size", "op": "<=", "expected": 1024,
         "actual": 200, "actual_bytes": 200, "passed": True}
    assert assertion_text(s) == "体大小 <= 1024 字节 → 200"


def test_assertion_text_appends_error_and_truncates_long_actual():
    a = {"type": "json_path", "path": "$.x", "match_type": "equals",
         "expected": 1, "actual": "Y" * 200, "passed": False, "error": "不匹配"}
    text = assertion_text(a)
    assert "…" in text and "（不匹配）" in text
    assert len(text) < 200


def test_assertion_text_non_dict_is_empty():
    assert assertion_text(None) == "" and assertion_text("x") == ""


# ── HTML 渲染（登录 PDF 与分享页共用）─────────────────────────────────────────

def _detail(step=1, **kw):
    d = {"step": step, "case_name": "查询", "project_name": "p", "method": "GET",
         "status_code": 200, "status": "passed", "duration_ms": 10, "error": "",
         "assertions": [], "response_preview": ""}
    d.update(kw)
    return d


def test_html_adds_row_column_for_data_driven_details():
    rdict = {"plan_name": "P", "total": 3, "passed": 3, "failed": 0, "pass_rate": 100,
             "details": [_detail(row_index=i + 1, row_total=3) for i in range(3)],
             "var_snapshot": {}}
    html = build_plan_report_html(rdict)
    assert "数据行" in html and "1/3" in html and "3/3" in html
    assert "总执行次数" in html and "按数据行展开，共 3 次执行" in html


def test_html_single_run_keeps_original_columns():
    rdict = {"plan_name": "P", "total": 1, "passed": 1, "failed": 0, "pass_rate": 100,
             "details": [_detail()], "var_snapshot": {}}
    html = build_plan_report_html(rdict)
    assert "数据行" not in html and "总步骤数" in html


def test_html_empty_details_colspan_matches_columns():
    rdict = {"plan_name": "P", "total": 0, "passed": 0, "failed": 0, "pass_rate": 0,
             "details": [], "var_snapshot": {}}
    assert 'colspan="9"' in build_plan_report_html(rdict)


def test_html_renders_assertion_text_and_escapes_values():
    a = {"type": "json_path", "path": "$.name", "match_type": "equals",
         "expected": "<b>x</b>", "actual": "<b>x</b>", "passed": True}
    rdict = {"plan_name": "P", "total": 1, "passed": 1, "failed": 0, "pass_rate": 100,
             "details": [_detail(assertions=[a])], "var_snapshot": {}}
    html = build_plan_report_html(rdict)
    assert "$.name 等于" in html
    assert "&lt;b&gt;x&lt;/b&gt;" in html and "<b>x</b>" not in html


def test_report_render_no_longer_uses_field_comparator():
    import api.report_render as rr
    src = inspect.getsource(rr)
    assert "comparator" not in src.replace("旧渲染取 field/comparator 永远为空", "")


# ── CSV 参数 ↔ 结果对照（CI/CD 报告与单测执行同款）─────────────────────

def test_group_csv_rows_key_and_column_order():
    """分组键 = dataset_id + row_index：同 row 不同数据集不合并；无 row 的明细不入组；
    参数列取并集按首现序。"""
    details = [
        _detail(row_index=1, dataset_id=1, _csv_row={"a": 1}),
        _detail(row_index=1, dataset_id=2, _csv_row={"b": 2}),
        _detail(row_index=1, dataset_id=1, _csv_row={"a": 1}),
        _detail(),
    ]
    groups, cols = group_csv_rows(details)
    assert len(groups) == 2 and cols == ["a", "b"]
    assert len(groups[0]["results"]) == 2 and len(groups[1]["results"]) == 1


def test_html_csv_comparison_renders_groups_chain_and_rowvars():
    details = [
        _detail(step=1, case_name="登录", row_index=1, row_total=2, dataset_id=7,
                _csv_row={"user": "a", "pwd": "1"}, extracted_vars={"token": "t1"}),
        _detail(step=2, case_name="查询", row_index=1, row_total=2, dataset_id=7,
                _csv_row={"user": "a", "pwd": "1"}, status="failed",
                extracted_vars={"token": "t9", "id": 9}),
        _detail(step=1, case_name="登录", row_index=2, row_total=2, dataset_id=7,
                _csv_row={"user": "b", "extra": "x"}, extracted_vars={"token": "t2"}),
        _detail(step=2, case_name="查询", row_index=2, row_total=2, dataset_id=7,
                _csv_row={"user": "b", "extra": "x"}),
    ]
    rdict = {"plan_name": "P", "total": 4, "passed": 3, "failed": 1, "pass_rate": 75,
             "details": details}
    html = build_plan_report_html(rdict)
    assert "参数 ↔ 结果对照" in html
    assert "行内执行顺序" in html and "1. 登录" in html and "2. 查询" in html
    assert "#1" in html and "#2" in html
    # 通过/总：第一行 1/2（查询失败），第二行 2/2
    assert ">1/2<" in html and ">2/2<" in html
    # 参数列并集首现序：user → pwd → extra
    assert html.index(">user<") < html.index(">pwd<") < html.index(">extra<")
    # 本行变量：行内接力后覆盖前（最终值 token=t9；t1 只允许出现在第一步的提取变量列）
    assert "本行变量" in html and " = t9</span>" in html and " = t2</span>" in html
    assert " = t1</span>" not in html


def test_html_csv_comparison_escapes_param_and_var_values():
    d = _detail(row_index=1, row_total=1, _csv_row={"q": "<script>x</script>"},
                extracted_vars={"v": "<b>y</b>"})
    rdict = {"plan_name": "P", "total": 1, "passed": 1, "failed": 0, "pass_rate": 100,
             "details": [d]}
    html = build_plan_report_html(rdict)
    assert "&lt;script&gt;x&lt;/script&gt;" in html and "<script>x</script>" not in html
    assert "&lt;b&gt;y&lt;/b&gt;" in html and "<b>y</b>" not in html


def test_html_csv_comparison_hidden_without_rows():
    """无 CSV 行（空明细 / 纯单行）时对照整块不渲染，保持原报告形态。"""
    for details in ([], [_detail()]):
        rdict = {"plan_name": "P", "total": len(details), "passed": len(details),
                 "failed": 0, "pass_rate": 100 if details else 0, "details": details}
        html = build_plan_report_html(rdict)
        assert "参数 ↔ 结果对照" not in html and "行内执行顺序" not in html


def test_html_csv_comparison_group_tbody_avoids_page_split():
    """每组独立 tbody + page-break-inside:avoid，PDF 分页不拆汇总行与明细；
    斑马纹用子代选择器，避免污染内嵌子表底色。"""
    details = [_detail(row_index=i + 1, row_total=2, _csv_row={"q": i}) for i in range(2)]
    rdict = {"plan_name": "P", "total": 2, "passed": 2, "failed": 0, "pass_rate": 100,
             "details": details}
    html = build_plan_report_html(rdict)
    assert html.count("<tbody style='page-break-inside:avoid'>") == 2
    assert "tr:nth-child(even) > td" in html
    assert "tr:nth-child(even) td{" not in html


def test_cell_text_bool_matches_frontend_and_renders():
    """CSV :bool 列与提取变量里的布尔：与前端 String(bool) 同口径 true/false；0/空值不受影响。"""
    assert _cell_text(True) == "true" and _cell_text(False) == "false"
    assert _cell_text(0) == "0" and _cell_text(None) == "—" and _cell_text("") == "—"
    d = _detail(row_index=1, row_total=1, _csv_row={"flag": False}, extracted_vars={"ok": True})
    rdict = {"plan_name": "P", "total": 1, "passed": 1, "failed": 0, "pass_rate": 100,
             "details": [d]}
    html = build_plan_report_html(rdict)
    assert ">false</td>" in html and " = true</span>" in html


def test_csv_compare_pill_fallback_status_escaped():
    """状态枚举外的脏值走 pill 兜底分支时也必须转义（防御加固）。"""
    groups, cols = group_csv_rows([_detail(row_index=1, row_total=1, status="<b>x</b>")])
    html = _csv_compare_html(groups, cols)
    assert "&lt;b&gt;x&lt;/b&gt;" in html and "<b>x</b>" not in html


# ── 前端源码接线 ──────────────────────────────────────────────────────────────

def test_testplan_vue_wires_resume_and_concurrency():
    src = _read_ui(os.path.join("views", "TestPlan.vue"))
    for token in ("resumePlanExec", "exec-status", "row_concurrency",
                  "planPollActive", "finishPlanExec", "stopPlanPoll"):
        assert token in src, f"TestPlan.vue 缺少 {token}"


def test_share_vue_uses_assertion_text_and_row_column():
    src = _read_ui(os.path.join("views", "SharePlanReport.vue"))
    assert "assertionText(a)" in src and "hasDataRow" in src
    assert "a.field" not in src and "a.comparator" not in src


def test_result_format_exports_assertion_text():
    src = _read_ui(os.path.join("views", "ApiTest", "resultFormat.js"))
    assert "export const assertionText" in src


def test_plan_reports_wire_csv_comparison_module():
    """CSV 传参时，计划报告抽屉与免登录分享页都要有参数↔结果对照模块（与接口测试报告同款）。"""
    tp = _read_ui(os.path.join("views", "TestPlan.vue"))
    for token in ("参数 ↔ 结果对照", "reportRowGroups", "reportParamColumns",
                  "reportRowChain", "_csv_row", "cmpVarsText",
                  "cmpRowVars", "cmpClip", "openCmpPreview", "cmpPretty",
                  "assertionText", "cmp-assert-line"):
        assert token in tp, f"TestPlan.vue 缺少 {token}"
    sp = _read_ui(os.path.join("views", "SharePlanReport.vue"))
    for token in ("参数 ↔ 结果对照", "rowGroups", "paramColumns",
                  "rowChain", "_csv_row", "toggleCmp", "cmp-inner",
                  "rowVarsOf", "cmpRespOpen", "varOpen", "prettyVar", "cmpClip",
                  'colspan="9"'):
        assert token in sp, f"SharePlanReport.vue 缺少 {token}"
    # 无数据行时整块不渲染：两处都按 row_index 过滤后分组
    assert "if (!d.row_index) continue" in tp
    assert "if (!s.row_index) continue" in sp


def test_apitest_vue_comparison_preview_and_rowvars():
    """接口测试报告对照模块同款优化：响应预览弹窗 + 本行变量 + 长值截断。"""
    src = _read_ui(os.path.join("views", "ApiTest.vue"))
    for token in ("cmpRowVars", "cmpClip", "cmpPretty", "openCmpPreview",
                  "cmpPreviewVisible", "本行变量", "formatResponsePreview",
                  "assertionText", "cmp-assert-line"):
        assert token in src, f"ApiTest.vue 缺少 {token}"


def test_var_snapshot_module_removed_from_drawer_share_and_pdf():
    """共享变量快照整体下线：抽屉/分享页/PDF 不再渲染（每行变量走对照模块）。"""
    tp = _read_ui(os.path.join("views", "TestPlan.vue"))
    assert "共享变量快照" not in tp and "varSnapshotRows" not in tp
    sp = _read_ui(os.path.join("views", "SharePlanReport.vue"))
    assert "共享变量快照" not in sp and "varRows" not in sp
    import api.report_render as rr
    assert "变量快照" not in inspect.getsource(rr)