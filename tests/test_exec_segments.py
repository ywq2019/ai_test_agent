"""
单测执行自动按绑定数据集展开（_build_exec_segments）与行间并行执行的离线回归。

背景：CSV 驱动简化后，数据集绑在用例上，单测执行勾选即自动按行遍历；
行内下游依赖链串跑（变量行内接力），行与行无依赖可按并发数并行；
未绑定用例保持批次共享变量旧语义（串行）。

纯函数 / asyncio 直跑，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.routes.api_test import _build_exec_segments, _exec_blocks, _run_exec_blocks


def _c(cid, dataset_id=None, deps=(), extracts=(), body=None):
    """deps: 前置引用的用例 id 列表（谁的前置引用链内用例谁入链）。

    extracts: 提取的变量名（str）或完整 dict（可指定 scope）；
    body: 请求体，{{var:x}} 消费链内变量也算依赖边。
    """
    return {
        "id": cid, "name": f"用例{cid}", "dataset_id": dataset_id,
        "setup_cases": [{"case_id": d, "project_id": 1} for d in deps],
        "var_extracts": [{"name": n, "path": "$.x", "scope": "local"}
                         if isinstance(n, str) else n for n in extracts],
        "body": body,
    }


def _ds(*rows):
    return {7: {"name": "ds7", "rows": list(rows), "columns": ["q"]}}


def test_no_binding_single_plain_segment():
    """没有任何绑定：整批一段，保持批次共享变量旧语义。"""
    cases = [_c(1), _c(2, deps=(1,))]
    segs = _build_exec_segments(cases, {})
    assert len(segs) == 1
    seg_cases, row, ds_id = segs[0]
    assert [c["id"] for c in seg_cases] == [1, 2]
    assert row is None and ds_id is None


def test_bound_root_expands_rows_with_chain():
    """绑定根按行展开，勾选内的下游链每行整链串跑、依赖序排列。"""
    cases = [_c(1, dataset_id=7), _c(2, deps=(1,)), _c(3, deps=(2,))]
    segs = _build_exec_segments(cases, _ds({"q": "a"}, {"q": "b"}))
    assert len(segs) == 2
    for i, (seg_cases, row, ds_id) in enumerate(segs):
        assert [c["id"] for c in seg_cases] == [1, 2, 3]
        assert row == {"q": "ab"[i]}
        assert ds_id == 7


def test_downstream_not_selected_not_in_chain():
    """下游没被勾选就不入链：勾选即边界，不偷偷多跑接口。"""
    cases = [_c(1, dataset_id=7)]   # 用例 2 依赖 1 但未勾选
    segs = _build_exec_segments(cases, _ds({"q": "a"}))
    assert len(segs) == 1
    assert [c["id"] for c in segs[0][0]] == [1]


def test_plain_cases_keep_selection_order_around_rows():
    """普通用例夹在绑定用例前后：前段合并、行段展开、后段合并，段序即勾选序。"""
    cases = [_c(1), _c(2, dataset_id=7), _c(3)]
    segs = _build_exec_segments(cases, _ds({"q": "a"}, {"q": "b"}))
    assert len(segs) == 4
    assert [c["id"] for c in segs[0][0]] == [1] and segs[0][1] is None
    assert segs[1][1] == {"q": "a"} and segs[2][1] == {"q": "b"}
    assert [c["id"] for c in segs[3][0]] == [3] and segs[3][1] is None


def test_missing_or_empty_dataset_falls_back_to_plain():
    """数据集被删 / 空行：回退普通单跑，不让绑定配置把执行搞挂。"""
    cases = [_c(1, dataset_id=99), _c(2, dataset_id=7)]
    segs = _build_exec_segments(cases, {7: {"name": "空", "rows": []}})
    assert len(segs) == 1
    assert [c["id"] for c in segs[0][0]] == [1, 2]
    assert segs[0][1] is None


def test_two_bound_roots_expand_independently():
    """两个绑定根各自展开，互不吞并；链内已 consumed 的下游不重复跑。"""
    cases = [_c(1, dataset_id=7), _c(2, deps=(1,)), _c(3, dataset_id=8)]
    datasets = {7: {"name": "ds7", "rows": [{"q": "a"}]},
                8: {"name": "ds8", "rows": [{"q": "x"}, {"q": "y"}]}}
    segs = _build_exec_segments(cases, datasets)
    assert len(segs) == 3
    assert [c["id"] for c in segs[0][0]] == [1, 2] and segs[0][2] == 7
    assert [c["id"] for c in segs[1][0]] == [3] and segs[1][1] == {"q": "x"}
    assert [c["id"] for c in segs[2][0]] == [3] and segs[2][1] == {"q": "y"}


def test_var_relay_chain_without_setup():
    """真实流程常不配前置、靠 {{var:x}} 接力（创建→查询→再加工）：
    变量消费必须算依赖边，否则下游漏成普通段只跑一遍、拿最后一行漏的变量。"""
    cases = [
        _c(1, dataset_id=7, extracts=("taskId",), body={"q": "{{var:userPrompt}}"}),
        _c(2, extracts=("content",), body={"taskId": "{{var:taskId}}"}),
        _c(3, body={"taskId": "{{var:content}}"}),
    ]
    segs = _build_exec_segments(cases, _ds({"userPrompt": "a"}, {"userPrompt": "b"}))
    assert len(segs) == 2
    for i, (seg_cases, row, ds_id) in enumerate(segs):
        assert [c["id"] for c in seg_cases] == [1, 2, 3]
        assert row == {"userPrompt": "ab"[i]} and ds_id == 7


def test_global_extract_not_a_relay_edge():
    """global scope 提取住跨行共享的全局池，不算行内接力，
    不能把消费它的用例拖进每行重跑（如登录 token）。"""
    cases = [
        _c(1, dataset_id=7, extracts=({"name": "token", "scope": "global"},)),
        _c(2, body={"t": "{{var:token}}"}),
    ]
    segs = _build_exec_segments(cases, _ds({"q": "a"}))
    assert len(segs) == 2
    assert [c["id"] for c in segs[0][0]] == [1] and segs[0][1] == {"q": "a"}
    assert [c["id"] for c in segs[1][0]] == [2] and segs[1][1] is None


# ── 行间并行：分块规则与运行行为 ────────────────────────────────────────

def test_exec_blocks_groups_consecutive_rows():
    """连续行段归一块可并行，普通段各自一块且把行段隔开（段序不变）。"""
    cases = [_c(1), _c(2, dataset_id=7), _c(3)]
    segs = _build_exec_segments(cases, _ds({"q": "a"}, {"q": "b"}))
    # 段序：[普通1] [行a] [行b] [普通3]
    assert _exec_blocks(segs) == [[0], [1, 2], [3]]


def test_exec_blocks_all_rows_one_block():
    segs = _build_exec_segments([_c(1, dataset_id=7)], _ds({"q": "a"}, {"q": "b"}, {"q": "c"}))
    assert _exec_blocks(segs) == [[0, 1, 2]]


def test_exec_blocks_plain_only_all_singletons():
    segs = _build_exec_segments([_c(1), _c(2)], {})
    assert _exec_blocks(segs) == [[0]]


def _parallel_probe(segs, concurrency):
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

        await _run_exec_blocks(segs, run_seg, concurrency)
        return peak, starts, finishes
    return asyncio.run(main())


def test_run_exec_blocks_rows_really_parallel():
    """并发 3：4 个行段最大同时在跑 > 1（真并行，不是换皮串行）。"""
    segs = _build_exec_segments([_c(1, dataset_id=7)],
                                _ds({"q": "a"}, {"q": "b"}, {"q": "c"}, {"q": "d"}))
    peak, starts, _ = _parallel_probe(segs, 3)
    assert peak == 3
    assert starts[:3] == [0, 1, 2]   # 信号量 FIFO：行号小的先开跑


def test_run_exec_blocks_serial_matches_legacy_order():
    """并发 1：开始序 = 完成序 = 段序，与旧版串行行为完全一致。"""
    segs = _build_exec_segments([_c(1), _c(2, dataset_id=7), _c(3)],
                                _ds({"q": "a"}, {"q": "b"}))
    peak, starts, finishes = _parallel_probe(segs, 1)
    assert peak == 1
    assert starts == [0, 1, 2, 3] and finishes == [0, 1, 2, 3]


def test_run_exec_blocks_plain_waits_for_row_block():
    """普通段必须等前面行块全部跑完才开跑（批次共享变量可能依赖行段产出）。"""
    segs = _build_exec_segments([_c(1, dataset_id=7), _c(2)],
                                _ds({"q": "a"}, {"q": "b"}))
    _, starts, finishes = _parallel_probe(segs, 5)
    assert starts[-1] == 2               # 普通段最后开跑
    assert set(finishes[:2]) == {0, 1}   # 且开跑时两个行段都已完成


def test_parallel_results_keep_segment_order():
    """完成序与段序相反时，按段下标收结果再拉平，报告顺序/行号仍照段序。"""
    segs = _build_exec_segments([_c(1, dataset_id=7)],
                                _ds({"q": "a"}, {"q": "b"}, {"q": "c"}))

    async def main():
        slots = [None] * len(segs)

        async def run_seg(i):
            await asyncio.sleep(0.01 * (len(segs) - i))   # 后面的行先完成
            slots[i] = [segs[i][1]["q"]]

        await _run_exec_blocks(segs, run_seg, 3)
        return [x for slot in slots for x in slot]
    assert asyncio.run(main()) == ["a", "b", "c"]


def test_shared_setup_runs_once_under_parallel_rows():
    """4 行并发进 execute_cases，共享 ctx 的前置登录只跑一次，
    且每行都拿到 token + 自己的行变量（行变量不互串）。"""
    from contextlib import asynccontextmanager
    import skills.api_executor as ae

    async def main():
        ex = ae.ApiExecutor()
        calls = {"setup": 0}
        seen_vars = []

        async def fake_setup(client, refs, scripts, store, cb=None, **kw):
            calls["setup"] += 1
            await asyncio.sleep(0.01)   # 给并发行同时撞到前置分支的机会
            store["token"] = "T"
            return []

        async def fake_run_case(client, base_url, case, auth_headers, global_headers,
                                var_store=None, **kw):
            seen_vars.append(dict(var_store or {}))
            return {"case_id": case.get("id"), "status": "passed"}

        @asynccontextmanager
        async def fake_client_for(project, ctx):
            yield object()

        ex._run_setup_cases = fake_setup
        ex._run_case = fake_run_case
        ex._client_for = fake_client_for
        ex.build_auth_headers = lambda p: {}
        orig_flush = ae.flush_global_vars
        ae.flush_global_vars = lambda **kw: asyncio.sleep(0)
        try:
            ctx = ae.ExecContext(object(), "p")
            project = {"name": "p", "setup_cases": [{"case_id": 9}]}
            rows = [{"q": str(i)} for i in range(4)]
            summaries = await asyncio.gather(*(
                ex.execute_cases(project, [{"id": 1, "name": "c"}],
                                 extra_var_store=r, ctx=ctx)
                for r in rows))
            assert calls["setup"] == 1
            assert all(s["passed"] == 1 for s in summaries)
            assert all(v.get("token") == "T" for v in seen_vars)
            assert sorted(v["q"] for v in seen_vars) == ["0", "1", "2", "3"]
        finally:
            ae.flush_global_vars = orig_flush
    asyncio.run(main())