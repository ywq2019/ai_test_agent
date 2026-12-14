"""
数据集删除离线回归：默认拦引用、强删同步解绑。

背景：数据集绑在用例 / 计划步骤上后，普通删除 409 并列出引用去处；
force=true 必须同步解绑 ApiCase / TestPlanStep，否则悬空 dataset_id
会让执行静默退化成“无数据单跑”，比报错更难查。

SQLite in-memory + 直调路由协程，不依赖 pytest，由 tests/run_offline.py 反射调用。
"""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from tools.database import ApiCase, ApiDataset, Base, TestPlan, TestPlanStep
from api.routes.api_test import delete_dataset

_USER = types.SimpleNamespace(username="tester", role="admin")


def _run(body):
    async def main():
        engine = create_async_engine(
            "sqlite+aiosqlite:///:memory:",
            connect_args={"check_same_thread": False}, poolclass=StaticPool)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session_cls = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        try:
            async with session_cls() as db:
                await body(db)
        finally:
            await engine.dispose()
    asyncio.run(main())


async def _seed(db, with_refs=False):
    ds = ApiDataset(name="users.csv", columns=["uid"], rows=[{"uid": "1"}], row_count=1)
    db.add(ds)
    await db.commit()
    await db.refresh(ds)
    if not with_refs:
        return ds, None, None
    case = ApiCase(project_id=1, name="用例1", method="GET", path="/", dataset_id=ds.id)
    plan = TestPlan(name="计划1")
    db.add_all([case, plan])
    await db.commit()
    await db.refresh(case)
    await db.refresh(plan)
    step = TestPlanStep(plan_id=plan.id, case_id=case.id, dataset_id=ds.id)
    db.add(step)
    await db.commit()
    await db.refresh(step)
    return ds, case, step


def test_delete_unreferenced_ok():
    async def body(db):
        ds, _, _ = await _seed(db)
        out = await delete_dataset(ds.id, force=False, db=db, current_user=_USER)
        assert out["unbound"] == 0
        left = (await db.execute(select(ApiDataset).where(ApiDataset.id == ds.id))).scalar_one_or_none()
        assert left is None
    _run(body)


def test_delete_referenced_blocked_409():
    """被引用时默认拦下并点名去处，且不动任何数据。"""
    async def body(db):
        ds, case, _ = await _seed(db, with_refs=True)
        try:
            await delete_dataset(ds.id, force=False, db=db, current_user=_USER)
            assert False, "被引用应当 409 拦下"
        except HTTPException as e:
            assert e.status_code == 409
            assert "用例1" in e.detail and "计划1" in e.detail
        left = (await db.execute(select(ApiDataset).where(ApiDataset.id == ds.id))).scalar_one_or_none()
        assert left is not None
        await db.refresh(case)
        assert case.dataset_id == ds.id
    _run(body)


def test_force_delete_unbinds_case_and_step():
    """强删同步解绑：用例与计划步骤恢复无绑定，不留悬空 dataset_id。"""
    async def body(db):
        ds, case, step = await _seed(db, with_refs=True)
        out = await delete_dataset(ds.id, force=True, db=db, current_user=_USER)
        assert out["unbound"] == 2
        left = (await db.execute(select(ApiDataset).where(ApiDataset.id == ds.id))).scalar_one_or_none()
        assert left is None
        await db.refresh(case)
        await db.refresh(step)
        assert case.dataset_id is None and step.dataset_id is None
    _run(body)