"""
接口用例手动排序（模块内上移/下移）离线回归。

背景：用例列表原先只按 created_at 排，模块内顺序调不了；执行序=勾选序=列表序，
状态依赖链（先造数据再查询）只能靠创建时间碰运气。新增 sort_order 列 +
PUT /cases/order 全量重编号接口，这里覆盖排序语义与重排校验。

纯函数 + 内存 sqlite，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from tools.database import ApiCase
from api.routes.api_test import _case_order_clause, _case_order_map


# ── 重排请求校验：不重不漏 ────────────────────────────────────────────────────

def test_case_order_map_full_permutation():
    assert _case_order_map([1, 2, 3], [3, 1, 2]) == {3: 0, 1: 1, 2: 2}
    assert _case_order_map([], []) == {}          # 空项目允许空序


def test_case_order_map_rejects_partial_dup_or_foreign():
    for bad in ([1, 2], [1, 2, 3, 4], [1, 1, 2], [], [2, 3, 9]):
        try:
            _case_order_map([1, 2, 3], bad)
        except ValueError:
            continue
        raise AssertionError(f"非法序未被拒绝: {bad}")


# ── 列表排序语义：已排序在前按序号，未排序(NULL)按 created_at 追加在后 ─────────

def _seed(s, rows):
    for cid, sort_order, day in rows:
        s.add(ApiCase(id=cid, project_id=1, name=f"c{cid}", path="/",
                      sort_order=sort_order, created_at=datetime(2026, 1, day)))
    s.commit()


def _ids(s):
    return [c.id for c in s.execute(
        select(ApiCase).where(ApiCase.project_id == 1).order_by(*_case_order_clause())
    ).scalars()]


def test_order_clause_legacy_all_null_keeps_created_at_order():
    engine = create_engine("sqlite://")
    ApiCase.__table__.create(engine)
    with Session(engine) as s:
        _seed(s, [(1, None, 1), (2, None, 2), (3, None, 3)])
        assert _ids(s) == [1, 2, 3]               # 旧库行为零变化
    engine.dispose()


def test_order_clause_sorted_first_and_new_cases_append_tail():
    engine = create_engine("sqlite://")
    ApiCase.__table__.create(engine)
    with Session(engine) as s:
        _seed(s, [(1, None, 1), (2, None, 2), (3, None, 3)])
        for i, cid in enumerate([3, 1, 2]):       # 模拟一次上移/下移后的全量重编号
            s.get(ApiCase, cid).sort_order = i
        s.commit()
        assert _ids(s) == [3, 1, 2]
        # 新建用例 sort_order=NULL：追加到已排序用例之后，不插队到最前
        _seed(s, [(4, None, 4)])
        assert _ids(s) == [3, 1, 2, 4]
        # 再排一次把新用例纳入序号后，顺序完全由序号决定
        for i, cid in enumerate([4, 3, 1, 2]):
            s.get(ApiCase, cid).sort_order = i
        s.commit()
        assert _ids(s) == [4, 3, 1, 2]
    engine.dispose()