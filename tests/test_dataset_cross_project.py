"""
数据集跨项目共享的离线回归：A 项目上传 → B 项目绑定 → 正常执行。

背景：数据集按工作空间共享（list 的 workspace 分支不按 project 过滤），
权限校验 check_access 走空间成员而非来源项目创建者；执行 / 计划链路按 id
直取数据集行，不做来源项目门槛。用户实测「海外项目绑国内项目上传的 CSV」
必须能逐行跑通，这里把整条链钉死防回退。

SQLite in-memory + 直调路由协程 + 打桩 HTTP，不依赖 pytest，
由 tests/run_offline.py 反射调用所有 test_*。
"""
import asyncio
import os
import sys
import types
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from tools.database import ApiCase, ApiDataset, ApiProject, Base, ProjectMember
from api.routes.api_test import list_datasets, get_dataset, _build_exec_segments
from api.routes.test_plans import _attach_dataset_info
from skills.dataset_store import describe_for_run
import skills.api_executor as _exec_mod
from skills.api_executor import ApiExecutor

# 空间 1 的成员（非来源项目创建者）：共享与执行权限都该对他生效
_MEMBER = types.SimpleNamespace(username="colleague", role="user")
_OUTSIDER = types.SimpleNamespace(username="outsider", role="user")

_ROWS = [{"userPrompt": f"https://x/cases/{i}"} for i in range(4)]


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
                await _seed(db)
                await body(db)
        finally:
            await engine.dispose()
    asyncio.run(main())


async def _seed(db):
    db.add_all([
        ApiProject(id=9, name="国内扫描仪云接口", base_url="http://cn",
                   workspace_id=1, created_by="yangwenqi"),
        ApiProject(id=11, name="海外扫描云接口", base_url="http://oversea",
                   workspace_id=1, created_by="yangwenqi"),
        ApiDataset(id=1, name="test.csv", project_id=9, workspace_id=1,
                   columns=["userPrompt"], rows=list(_ROWS), row_count=4,
                   created_by="yangwenqi"),
        ApiCase(id=101, project_id=11, name="海外模型获取taskid接口", method="POST",
                path="/api/promptTest", body_type="json",
                body={"userPrompt": "{{var:userPrompt}}"}, dataset_id=1),
        ProjectMember(project_id=1, username="colleague", role="member"),
    ])
    await db.commit()


def test_list_workspace_branch_sees_other_project_dataset():
    """编辑弹窗按空间拉候选：A 项目上传的数据集在 B 项目可见（成员即可）。"""
    async def body(db):
        out = await list_datasets(project_id=None, workspace_id=1, db=db, current_user=_MEMBER)
        assert [d["id"] for d in out] == [1]
    _run(body)


def test_list_denied_for_non_member():
    """非空间成员拿不到：共享范围止于空间边界，不能全站枚举。"""
    async def body(db):
        out = await list_datasets(project_id=None, workspace_id=1, db=db, current_user=_OUTSIDER)
        assert out == []
    _run(body)


def test_dataset_detail_allowed_for_workspace_member():
    """详情/预览走 check_access：认空间成员，不认来源项目创建者。"""
    async def body(db):
        out = await get_dataset(1, preview_rows=None, db=db, current_user=_MEMBER)
        assert out["name"] == "test.csv" and out["row_count"] == 4
    _run(body)


def test_exec_segments_expand_cross_project_dataset():
    """B 项目用例绑 A 项目数据集：单测执行按 4 行展开成 4 个行段。"""
    async def body(db):
        from sqlalchemy import select
        ds = (await db.execute(select(ApiDataset).where(ApiDataset.id == 1))).scalar_one()
        rows, _cap = describe_for_run(ds)
        datasets = {1: {"name": ds.name, "rows": rows, "columns": ds.columns}}
        cases = [{"id": 101, "name": "海外模型获取taskid接口", "dataset_id": 1,
                  "setup_cases": [], "var_extracts": [],
                  "body": {"userPrompt": "{{var:userPrompt}}"}}]
        segs = _build_exec_segments(cases, datasets)
        assert len(segs) == 4
        for i, (seg_cases, row, ds_id) in enumerate(segs):
            assert [c["id"] for c in seg_cases] == [101]
            assert row == _ROWS[i] and ds_id == 1
    _run(body)


class _SeqClient:
    """记录每次请求体，供断言逐行拿到自己那行的 CSV 值。"""

    def __init__(self, n):
        self.calls = []
        self._n = n

    async def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, "json": kwargs.get("json")})
        resp = MagicMock()
        resp.status_code = 200
        resp.text = '{"code": 0}'
        resp.json.return_value = {"code": 0}
        return resp

    async def aclose(self):
        pass


def test_exec_e2e_cross_project_rows_resolve():
    """端到端：共享 ctx 下逐行执行，请求体逐行替换 {{var:userPrompt}}，全通过。"""
    async def body(db):
        from sqlalchemy import select
        ds = (await db.execute(select(ApiDataset).where(ApiDataset.id == 1))).scalar_one()
        rows, _cap = describe_for_run(ds)
        datasets = {1: {"name": ds.name, "rows": rows, "columns": ds.columns}}
        cases = [{"id": 101, "name": "海外模型获取taskid接口", "method": "POST",
                  "path": "/api/promptTest", "enabled": True, "dataset_id": 1,
                  "setup_cases": [], "var_extracts": [], "assertions": [],
                  "body": {"userPrompt": "{{var:userPrompt}}"}, "body_type": "json"}]
        segs = _build_exec_segments(cases, datasets)
        client = _SeqClient(len(segs))
        ex = ApiExecutor()
        proj = {"name": "海外扫描云接口", "base_url": "http://oversea", "setup_cases": []}

        async def _flush(source_project="", **kw):
            pass

        results = []
        with patch.object(ex, "_build_client", return_value=client), \
                patch.object(_exec_mod, "flush_global_vars", _flush):
            async with ex.shared_context(proj) as ctx:
                for seg_cases, row, ds_id in segs:
                    summary = await ex.execute_cases(
                        proj, seg_cases, extra_var_store=row, ctx=ctx)
                    for r in summary["results"]:
                        r["row_index"] = len(results) + 1
                        r["dataset_id"] = ds_id
                        r["_csv_row"] = row
                    results.extend(summary["results"])
        assert len(client.calls) == 4
        assert [c["json"] for c in client.calls] == _ROWS
        assert all(r["status"] == "passed" for r in results)
        assert [r["row_index"] for r in results] == [1, 2, 3, 4]
        assert all(r["dataset_id"] == 1 for r in results)
    _run(body)


def test_plan_step_attach_cross_project_dataset_info():
    """计划步骤回退用例默认数据集：名称/行数照常回填，不因来源项目不同而空。"""
    async def body(db):
        from sqlalchemy import select
        case = (await db.execute(select(ApiCase).where(ApiCase.id == 101))).scalar_one()
        steps = [{"case_id": 101, "dataset_id": None}]
        await _attach_dataset_info(db, steps, {101: case})
        assert steps[0]["case_dataset_id"] == 1
        assert steps[0]["case_dataset_name"] == "test.csv"
        assert steps[0]["case_dataset_rows"] == 4
    _run(body)