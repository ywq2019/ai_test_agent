"""
单测执行自动按绑定数据集展开（_build_exec_segments）的离线回归。

背景：CSV 驱动简化后，数据集绑在用例上，单测执行勾选即自动按行遍历；
勾选内的下游依赖链每行串跑（变量行内接力），未绑定用例保持批次共享变量旧语义。

纯函数，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.routes.api_test import _build_exec_segments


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