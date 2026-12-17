"""
模块完整转移包（skills/module_transfer.py）离线单测。

钉死的行为：
  - 引用收集只认执行器真会当占位符/文件引用的形态（内置函数、裸数字、gen: 不算）
  - 导出带全字段与前置依赖闭包；导入把 dataset/att/setup 全部重映射成目标库新 id
  - 同模块同名用例按出现序配对复用不重建（幂等，同名多条不吞第二条）；目标端已有脚本/全局变量不被覆盖
纯函数直接测；导出/导入链路用内存 sqlite + 临时 UPLOAD_DIR，不碰真实库。
"""
import asyncio
import contextlib
import tempfile
import shutil
from unittest.mock import patch

from skills.module_transfer import (
    BUNDLE_FORMAT, is_module_bundle, collect_fn_names, collect_gvar_names,
    collect_att_ids, remap_att_refs, build_module_bundle, import_module_bundle,
)


def _run(coro):
    return asyncio.run(coro)


@contextlib.contextmanager
def _upload_sandbox():
    """把 UPLOAD_DIR 指到临时目录：种子附件/导入落盘都不能碰真实 uploads/。"""
    from tools.config import settings
    td = tempfile.mkdtemp()
    try:
        with patch.object(settings, "UPLOAD_DIR", td):
            yield td
    finally:
        shutil.rmtree(td, ignore_errors=True)


# ── 纯函数：识别与引用收集 ────────────────────────────────────────────────────

def test_is_module_bundle_detects_format():
    assert is_module_bundle({"format": BUNDLE_FORMAT, "version": 1}) is True
    assert is_module_bundle({"info": {"schema": "postman"}, "item": []}) is False
    assert is_module_bundle(None) is False
    assert is_module_bundle([]) is False
    assert is_module_bundle({"format": "别的格式"}) is False


def test_collect_fn_names_excludes_builtins_and_vars():
    obj = {
        "a": "{{md5({{var:x}})}}",
        "b": "{{case_to_images({{var:pre}})}}",
        "c": "{{timestamp()}} {{uuid()}}",
        "d": ["{{mk_prompt({{gvar:token}})}}", "{{var:plain}}"],
    }
    assert collect_fn_names(obj) == {"case_to_images", "mk_prompt"}


def test_collect_gvar_names():
    obj = {"h": {"X": "{{gvar:token}}"}, "p": ["{{gvar:uid}}", "{{var:local}}"]}
    assert collect_gvar_names(obj) == {"token", "uid"}


def test_collect_att_ids_only_whole_value_refs():
    obj = {
        "f": {"__file__": "att:3"},
        "g": "att:7:名.pdf",
        "h": "gen:1024",          # 生成式引用不需要导出字节
        "i": "3",                 # 裸数字是普通文本字段
        "j": "前缀 att:9 后缀",    # 嵌在长文本里的不算引用
    }
    assert collect_att_ids(obj) == {3, 7}


def test_remap_att_refs_keeps_suffix_and_unknown_ids():
    body = {"f": {"__file__": "att:3"}, "g": "att:7:名.pdf", "k": "att:99", "t": "普通文本"}
    out = remap_att_refs(body, {3: 30, 7: 70})
    assert out == {"f": {"__file__": "att:30"}, "g": "att:70:名.pdf", "k": "att:99", "t": "普通文本"}
    # 不改原对象（导入时源包可能还要复用）
    assert body["f"]["__file__"] == "att:3"


def test_remap_att_refs_raw_string():
    assert remap_att_refs("att:3", {3: 9}) == "att:9"
    assert remap_att_refs("不是引用", {3: 9}) == "不是引用"


# ── 导出/导入链路：内存 sqlite ────────────────────────────────────────────────

async def _mk_maker():
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from sqlalchemy.pool import StaticPool
    from tools.database import Base

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool, connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _seed_source(db, workspace_id=1, dst_workspace=None):
    """造一个配置齐全的源项目：数据集/附件/脚本/全局变量/跨模块前置。

    dst_workspace 默认与源同空间（同空间数据集/全局变量应直接复用），
    传不同值模拟导入到另一个环境（全部新建重映射）。
    """
    from tools.database import (
        ApiProject, ApiCase, CustomScript, ApiDataset, ApiAttachment, GlobalVariable,
    )
    from skills.attachment_store import relative_path, resolve_abs

    src = ApiProject(name="源项目", base_url="http://src", workspace_id=workspace_id)
    dst = ApiProject(name="目标项目", base_url="http://dst",
                     workspace_id=workspace_id if dst_workspace is None else dst_workspace)
    db.add_all([src, dst])
    await db.flush()

    ds = ApiDataset(name="用户表", project_id=src.id, workspace_id=workspace_id,
                    columns=["uid"], types={"uid": "int"},
                    rows=[{"uid": 1}, {"uid": 2}], row_count=2, source_rows=2)
    db.add(ds)
    await db.flush()

    att = ApiAttachment(name="头像", filename="a.png", content_type="image/png",
                        size=7, storage_path="", checksum="",
                        project_id=src.id, workspace_id=workspace_id)
    db.add(att)
    await db.flush()
    rel = relative_path(att.id, "a.png")
    p = resolve_abs(rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"pngdata")
    att.storage_path = rel

    db.add(CustomScript(project_id=src.id, name="mk_prompt", description="d",
                        code="def f():\n    return 'x'"))
    db.add(GlobalVariable(name="token", value="abc", workspace_id=workspace_id))

    login = ApiCase(project_id=src.id, name="登录", module="登录模块", method="POST",
                    path="/login", var_extracts=[{"name": "tk", "path": "$.token"}], priority="P0")
    db.add(login)
    await db.flush()

    main = ApiCase(
        project_id=src.id, name="上传", module="海外模型调试", method="POST", path="/up",
        body_type="multipart",
        body={"file": {"__file__": f"att:{att.id}"},
              "p": "{{mk_prompt({{var:tk}})}}", "t": "{{gvar:token}}"},
        headers={"X-A": "1"}, params={"q": "2"},
        assertions=[{"type": "status_code", "expected": 200}],
        var_extracts=[{"name": "r", "path": "$.r"}], priority="P0", enabled=False,
        description="说明", timeout_ms=12345, dataset_id=ds.id,
        poll_config={"path": "$.status", "expect": "done", "mode": "equals",
                     "interval_ms": 100, "max_wait_ms": 2000},
        setup_cases=[{"project_id": src.id, "case_id": login.id, "label": "登录"}],
    )
    db.add(main)
    await db.commit()
    return src, dst, ds, att, login, main


def test_roundtrip_full_config():
    async def scenario():
        from sqlalchemy import select
        from tools.config import settings
        from tools.database import ApiCase, ApiDataset, ApiAttachment, CustomScript, GlobalVariable
        from skills.attachment_store import parse_ref, resolve_abs

        engine, maker = await _mk_maker()
        td = tempfile.mkdtemp()
        try:
            with patch.object(settings, "UPLOAD_DIR", td):
                async with maker() as db:
                    # 目标项目在另一个空间：模拟跨环境导入，数据集/附件/全局变量全部新建重映射
                    src, dst, ds, att, login, main = await _seed_source(db, dst_workspace=2)
                    bundle = await build_module_bundle(db, src, "海外模型调试")

                    assert bundle["format"] == BUNDLE_FORMAT
                    assert len(bundle["cases"]) == 1
                    assert len(bundle["dependency_cases"]) == 1   # 跨模块前置「登录」被带走
                    assert bundle["scripts"][0]["name"] == "mk_prompt"
                    assert bundle["datasets"][0]["rows"] == [{"uid": 1}, {"uid": 2}]
                    assert bundle["attachments"][0]["data"]
                    assert bundle["global_vars"][0]["name"] == "token"
                    assert bundle["warnings"] == []

                    res = await import_module_bundle(db, dst, bundle, username="tester")
                    assert res["imported"] == 2 and res["skipped"] == 0

                    rows = (await db.execute(
                        select(ApiCase).where(ApiCase.project_id == dst.id)
                    )).scalars().all()
                    by_name = {c.name: c for c in rows}
                    m = by_name["上传"]
                    # 全字段还原
                    assert m.timeout_ms == 12345 and m.enabled is False and m.priority == "P0"
                    assert m.headers == {"X-A": "1"} and m.params == {"q": "2"}
                    assert m.poll_config["expect"] == "done"
                    assert m.description == "说明" and m.body_type == "multipart"
                    # 前置重映射到目标项目新 id（平台字典格式，带 project_id）
                    assert m.setup_cases == [{"case_id": by_name["登录"].id, "project_id": dst.id}]
                    # 数据集重映射且行数据完整
                    assert m.dataset_id and m.dataset_id != ds.id
                    nds = (await db.execute(select(ApiDataset).where(ApiDataset.id == m.dataset_id))).scalar_one()
                    assert nds.rows == [{"uid": 1}, {"uid": 2}] and nds.types == {"uid": "int"}
                    # 附件引用重映射且字节落盘
                    new_aid = parse_ref(m.body["file"]["__file__"])
                    assert new_aid and new_aid != att.id
                    natt = (await db.execute(select(ApiAttachment).where(ApiAttachment.id == new_aid))).scalar_one()
                    assert resolve_abs(natt.storage_path).read_bytes() == b"pngdata"
                    # 脚本/全局变量落地
                    sc = (await db.execute(select(CustomScript).where(
                        CustomScript.project_id == dst.id, CustomScript.name == "mk_prompt"))).scalar_one()
                    assert "def f()" in sc.code
                    gcnt = len((await db.execute(select(GlobalVariable).where(
                        GlobalVariable.name == "token", GlobalVariable.workspace_id == 2))).scalars().all())
                    assert gcnt == 1   # 目标空间缺名才补，不碰源空间的值

                    # 幂等：重复导入不产生重复用例/附件
                    res2 = await import_module_bundle(db, dst, bundle, username="tester")
                    assert res2["imported"] == 0 and res2["skipped"] == 2
                    cnt = len((await db.execute(select(ApiCase).where(ApiCase.project_id == dst.id))).scalars().all())
                    assert cnt == 2
                    acnt = len((await db.execute(select(ApiAttachment))).scalars().all())
                    assert acnt == 2   # 源 1 + 目标 1，checksum 去重
        finally:
            shutil.rmtree(td, ignore_errors=True)
            await engine.dispose()

    _run(scenario())


def test_export_empty_module_raises():
    async def scenario():
        engine, maker = await _mk_maker()
        try:
            with _upload_sandbox():
                async with maker() as db:
                    src, dst, *_ = await _seed_source(db)
                    try:
                        await build_module_bundle(db, src, "不存在的模块")
                        raise AssertionError("空模块应抛 ValueError")
                    except ValueError as e:
                        assert "没有用例" in str(e)
        finally:
            await engine.dispose()

    _run(scenario())


def test_cross_project_setup_warns_not_exported():
    async def scenario():
        from tools.database import ApiCase
        from sqlalchemy import select

        engine, maker = await _mk_maker()
        try:
            with _upload_sandbox():
                async with maker() as db:
                    src, dst, ds, att, login, main = await _seed_source(db)
                    main.setup_cases = [{"project_id": 999, "case_id": 5, "label": "别的项目的用例"}]
                    await db.commit()
                    bundle = await build_module_bundle(db, src, "海外模型调试")
                    assert bundle["dependency_cases"] == []
                    assert bundle["cases"][0]["setup"] == []
                    assert any("跨项目" in w for w in bundle["warnings"])
        finally:
            await engine.dispose()

    _run(scenario())


def test_missing_script_warns():
    async def scenario():
        engine, maker = await _mk_maker()
        try:
            with _upload_sandbox():
                async with maker() as db:
                    src, dst, ds, att, login, main = await _seed_source(db)
                    main.body = {"p": "{{no_such_fn()}}"}
                    await db.commit()
                    bundle = await build_module_bundle(db, src, "海外模型调试")
                    assert bundle["scripts"] == []
                    assert any("no_such_fn" in w for w in bundle["warnings"])
        finally:
            await engine.dispose()

    _run(scenario())


def test_import_rejects_bad_format_and_newer_version():
    async def scenario():
        engine, maker = await _mk_maker()
        try:
            with _upload_sandbox():
                async with maker() as db:
                    src, dst, *_ = await _seed_source(db)
                    try:
                        await import_module_bundle(db, dst, {"cases": []})
                        raise AssertionError("缺 format 应拒绝")
                    except ValueError as e:
                        assert "转移包" in str(e)
                    try:
                        await import_module_bundle(db, dst, {"format": BUNDLE_FORMAT, "version": 99, "cases": [{}]})
                        raise AssertionError("高版本应拒绝")
                    except ValueError as e:
                        assert "版本" in str(e)
        finally:
            await engine.dispose()

    _run(scenario())


def test_import_reuses_existing_case_without_overwrite():
    async def scenario():
        from sqlalchemy import select
        from tools.database import ApiCase

        engine, maker = await _mk_maker()
        td = tempfile.mkdtemp()
        try:
            from tools.config import settings
            with patch.object(settings, "UPLOAD_DIR", td):
                async with maker() as db:
                    src, dst, *_ = await _seed_source(db)
                    # 目标端已有同名用例但路径已被用户改过：不能被旧包覆盖
                    exist = ApiCase(project_id=dst.id, name="上传", module="海外模型调试",
                                    method="POST", path="/changed-by-user")
                    db.add(exist)
                    await db.commit()
                    bundle = await build_module_bundle(db, src, "海外模型调试")
                    res = await import_module_bundle(db, dst, bundle, username="tester")
                    assert res["skipped"] == 1
                    await db.refresh(exist)
                    assert exist.path == "/changed-by-user"
        finally:
            shutil.rmtree(td, ignore_errors=True)
            await engine.dispose()

    _run(scenario())


def test_import_reuses_same_dataset():
    async def scenario():
        from sqlalchemy import select
        from tools.database import ApiCase, ApiDataset

        engine, maker = await _mk_maker()
        td = tempfile.mkdtemp()
        try:
            from tools.config import settings
            with patch.object(settings, "UPLOAD_DIR", td):
                async with maker() as db:
                    src, dst, ds, *_ = await _seed_source(db)
                    # 目标空间已有同名同列同行数的数据集：直接复用不新建
                    same = ApiDataset(name="用户表", project_id=dst.id, workspace_id=1,
                                      columns=["uid"], types={"uid": "int"},
                                      rows=[{"uid": 1}, {"uid": 2}], row_count=2, source_rows=2)
                    db.add(same)
                    await db.commit()
                    bundle = await build_module_bundle(db, src, "海外模型调试")
                    res = await import_module_bundle(db, dst, bundle, username="tester")
                    assert res["datasets_added"] == 0
                    m = (await db.execute(select(ApiCase).where(
                        ApiCase.project_id == dst.id, ApiCase.name == "上传"))).scalar_one()
                    # 同空间内数据集本就跨项目复用：绑到已有同内容数据集，不新建
                    assert m.dataset_id in (ds.id, same.id)
        finally:
            shutil.rmtree(td, ignore_errors=True)
            await engine.dispose()

    _run(scenario())


def test_roundtrip_duplicate_names_and_setup_target():
    """同名用例多条不被吞：导入逐条落地；setup 靠 source_id 接到同名中的指定那条。"""
    async def scenario():
        from sqlalchemy import select
        from tools.database import ApiProject, ApiCase

        engine, maker = await _mk_maker()
        try:
            with _upload_sandbox():
                async with maker() as db:
                    src = ApiProject(name="源", base_url="http://s", workspace_id=1)
                    dst = ApiProject(name="目标", base_url="http://d", workspace_id=1)
                    db.add_all([src, dst])
                    await db.flush()
                    a = ApiCase(project_id=src.id, name="获取结果", module="M",
                                method="POST", path="/a")
                    b = ApiCase(project_id=src.id, name="获取结果", module="M",
                                method="POST", path="/b")
                    db.add_all([a, b])
                    await db.flush()
                    c = ApiCase(project_id=src.id, name="消费", module="M",
                                method="GET", path="/c",
                                setup_cases=[{"project_id": src.id, "case_id": b.id,
                                              "label": "获取结果"}])
                    db.add(c)
                    await db.commit()

                    bundle = await build_module_bundle(db, src, "M")
                    assert len(bundle["cases"]) == 3   # 导出不少同名第二条
                    res = await import_module_bundle(db, dst, bundle, username="t")
                    assert res["imported"] == 3 and res["skipped"] == 0
                    rows = (await db.execute(select(ApiCase).where(
                        ApiCase.project_id == dst.id))).scalars().all()
                    by_path = {r.path: r for r in rows}
                    assert set(by_path) == {"/a", "/b", "/c"}
                    # setup 接到同名中的第二条（/b），不是按名字取首条
                    assert by_path["/c"].setup_cases == [
                        {"case_id": by_path["/b"].id, "project_id": dst.id}]
                    # 幂等：重导按出现序配对，不新增
                    res2 = await import_module_bundle(db, dst, bundle, username="t")
                    assert res2["imported"] == 0 and res2["skipped"] == 3
        finally:
            await engine.dispose()

    _run(scenario())


def test_import_same_name_pairs_with_existing_target():
    """目标端已有一条同名（用户改过路径）：包内第一条配对复用它，第二条新建，不覆盖不吞。"""
    async def scenario():
        from sqlalchemy import select
        from tools.database import ApiProject, ApiCase

        engine, maker = await _mk_maker()
        try:
            with _upload_sandbox():
                async with maker() as db:
                    src = ApiProject(name="源", base_url="http://s", workspace_id=1)
                    dst = ApiProject(name="目标", base_url="http://d", workspace_id=1)
                    db.add_all([src, dst])
                    await db.flush()
                    db.add_all([
                        ApiCase(project_id=src.id, name="获取结果", module="M",
                                method="POST", path="/a"),
                        ApiCase(project_id=src.id, name="获取结果", module="M",
                                method="POST", path="/b"),
                    ])
                    exist = ApiCase(project_id=dst.id, name="获取结果", module="M",
                                    method="POST", path="/user-changed")
                    db.add(exist)
                    await db.commit()
                    bundle = await build_module_bundle(db, src, "M")
                    res = await import_module_bundle(db, dst, bundle, username="t")
                    assert res["imported"] == 1 and res["skipped"] == 1
                    await db.refresh(exist)
                    assert exist.path == "/user-changed"   # 复用不覆盖
                    paths = {r.path for r in (await db.execute(select(ApiCase).where(
                        ApiCase.project_id == dst.id))).scalars().all()}
                    assert paths == {"/user-changed", "/b"}
        finally:
            await engine.dispose()

    _run(scenario())