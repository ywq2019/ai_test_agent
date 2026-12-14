"""
单测执行序 = 勾选序 的离线回归。

背景：执行路由用 SQL IN 捞用例，IN 不保序 → 执行顺序是数据库物理序，
结果表/报告的接口排列和界面勾选顺序对不上。_order_cases_by_selection
按前端传来的 case_ids 顺序重排，展示序（数组序）即执行序。

纯函数，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.routes.api_test import _order_cases_by_selection


def _c(cid):
    return {"id": cid, "name": f"用例{cid}"}


def test_order_follows_selection_not_db_order():
    """数据库捞回来是 1,2,4，勾选序是 4,2,1 → 执行序必须是 4,2,1。"""
    cases = [_c(1), _c(2), _c(4)]
    out = _order_cases_by_selection(cases, [4, 2, 1])
    assert [c["id"] for c in out] == [4, 2, 1]


def test_order_without_selection_passthrough():
    """全量执行（不传 case_ids）保持查询序（created_at），不做多余重排。"""
    cases = [_c(3), _c(1), _c(2)]
    assert _order_cases_by_selection(cases, None) is cases
    assert _order_cases_by_selection(cases, []) is cases


def test_order_unselected_ids_go_last():
    """case_ids 里没覆盖到的用例排末尾，不能丢也不能插队。"""
    cases = [_c(1), _c(2), _c(3)]
    out = _order_cases_by_selection(cases, [3])
    assert [c["id"] for c in out] == [3, 1, 2]


def test_order_stable_for_equal_rank():
    """同排名（都不在勾选序里）保持原有相对顺序，排序必须稳定。"""
    cases = [_c(5), _c(6), _c(7)]
    out = _order_cases_by_selection(cases, [9])
    assert [c["id"] for c in out] == [5, 6, 7]