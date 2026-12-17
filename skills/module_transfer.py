"""
模块完整转移包：按模块把接口用例连同全部配套配置导出成一个 JSON，导入时完整还原。

与 Postman/HAR 导入的区别：那是"把外部请求搬进来"，只带请求本身；这里是
"把平台里调好的一整个模块搬到另一个项目/环境"，必须连带：
  - 用例全字段（断言/变量提取/前置/轮询/超时/排序/启用状态/数据集绑定）
  - 前置依赖闭包（跨模块的前置用例一起带走，递归收集）
  - 引用到的自定义脚本函数（按占位符 {{fn(...)}} 扫描）
  - 绑定的数据集（含全部行数据与列类型）
  - 附件（元信息 + base64 字节，导入侧按 checksum 去重落盘）
  - 引用到的全局变量 {{gvar:name}}（目标端缺名才补，不覆盖已有值）

设计取舍：
  - 源 id 只作映射键（source_id / dataset_ref / att:<id>），导入时全部重映射成
    目标库新 id，绝不假设两边 id 空间一致。
  - 同模块同名的已存在用例按出现序配对复用不重建（幂等：重复导入不产生重复用例；
    同名多条时逐条配对，不会吞掉第二条），其配置以目标端为准——用户可能已在目标端改过，不能拿旧包覆盖。
  - 跨项目前置引用无法带走（目标环境未必有那个项目），只警告不阻断。
  - 不导出项目级鉴权配置（auth_config 常含密钥），Base URL 由目标项目自己定。
"""
import base64
import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Set

from loguru import logger

BUNDLE_FORMAT = "ai-test-agent.module-bundle"
BUNDLE_VERSION = 1

# 与 param_resolver 的占位符语法对齐：{{fn( / {{gvar:name}}
_FN_RE = re.compile(r'\{\{(\w+)\(')
_GVAR_RE = re.compile(r'\{\{gvar:(\w+)\}\}')
# 整值文件引用（与 attachment_store.is_file_ref 的 att: 形态一致，含 :文件名 后缀）
_ATT_STR_RE = re.compile(r'^att:(\d+)(:.*)?$', re.IGNORECASE | re.DOTALL)

# 用例上会参与占位符解析的字段（description 不参与执行，不扫）
_TEMPLATE_FIELDS = ("headers", "params", "body", "body_raw", "assertions",
                    "var_extracts", "poll_config")


def is_module_bundle(data: Any) -> bool:
    """判断解析后的 JSON 是不是本平台模块转移包（导入端点据此分流）。"""
    return isinstance(data, dict) and data.get("format") == BUNDLE_FORMAT


def _walk_strings(obj: Any):
    """递归产出所有字符串值（dict 只走 value：resolve_obj 不解析 key）。"""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _walk_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_strings(v)


def _builtin_fn_names() -> Set[str]:
    from skills.param_resolver import BUILTIN_FUNCTIONS
    names = set()
    for b in BUILTIN_FUNCTIONS:
        m = re.match(r'\{\{(\w+)', b.get("value", ""))
        if m:
            names.add(m.group(1))
    names |= {"var", "gvar"}
    return names


def collect_fn_names(obj: Any) -> Set[str]:
    """收集配置里引用到的自定义脚本函数名（剔除内置函数与变量占位符）。"""
    names: Set[str] = set()
    for s in _walk_strings(obj):
        names.update(_FN_RE.findall(s))
    return names - _builtin_fn_names()


def collect_gvar_names(obj: Any) -> Set[str]:
    names: Set[str] = set()
    for s in _walk_strings(obj):
        names.update(_GVAR_RE.findall(s))
    return names


def collect_att_ids(obj: Any) -> Set[int]:
    """收集整值 att:<id> 文件引用（含 {"__file__": "att:3"} 与纯字符串两种形态）。

    只看整值引用：执行器也只把整值当文件引用，嵌在长文本里的 att:3 是普通文本。
    """
    ids: Set[int] = set()
    for s in _walk_strings(obj):
        m = _ATT_STR_RE.match(s.strip())
        if m:
            ids.add(int(m.group(1)))
    return ids


def remap_att_refs(obj: Any, id_map: Dict[int, int]) -> Any:
    """把配置里的 att:<旧id> 引用换成 att:<新id>，保留 :文件名 后缀；返回新对象不改原值。"""
    if isinstance(obj, str):
        m = _ATT_STR_RE.match(obj.strip())
        if m:
            old = int(m.group(1))
            if old in id_map:
                return f"att:{id_map[old]}{m.group(2) or ''}"
        return obj
    if isinstance(obj, dict):
        return {k: remap_att_refs(v, id_map) for k, v in obj.items()}
    if isinstance(obj, list):
        return [remap_att_refs(v, id_map) for v in obj]
    return obj


def _case_payload(c, setup_refs: List[Dict]) -> Dict[str, Any]:
    """ORM → 转移包用例条目。setup 用「模块+用例名+source_id」表达，导入时优先按 source_id 精确重映射。"""
    return {
        "source_id": c.id,
        "name": c.name, "module": c.module, "method": c.method, "path": c.path,
        "headers": c.headers, "params": c.params,
        "body_type": c.body_type or "json", "body": c.body, "body_raw": c.body_raw or "",
        "assertions": c.assertions, "var_extracts": c.var_extracts or [],
        "priority": c.priority or "P1", "enabled": bool(c.enabled),
        "description": c.description or "", "timeout_ms": c.timeout_ms,
        "dataset_ref": c.dataset_id, "poll_config": c.poll_config,
        "setup": setup_refs,
    }


async def build_module_bundle(db, proj, module: str) -> Dict[str, Any]:
    """导出一个模块的完整转移包。模块下没有用例时抛 ValueError。"""
    from sqlalchemy import select, or_
    from tools.database import ApiCase, CustomScript, ApiDataset, ApiAttachment, GlobalVariable
    from skills.attachment_store import resolve_abs

    rows = (await db.execute(
        select(ApiCase)
        .where(ApiCase.project_id == proj.id, ApiCase.module == module)
        .order_by(ApiCase.sort_order.is_(None), ApiCase.sort_order, ApiCase.created_at)
    )).scalars().all()
    if not rows:
        raise ValueError(f"模块「{module}」下没有用例，无需导出")

    warnings: List[str] = []
    main_ids = {c.id for c in rows}
    all_rows = list(rows)
    all_by_id = {c.id: c for c in rows}

    # 前置依赖闭包：跨模块的前置用例递归带走，跨项目/已删除的只警告
    queue = list(rows)
    while queue:
        c = queue.pop()
        for sc in c.setup_cases or []:
            if not isinstance(sc, dict) or sc.get("case_id") is None:
                continue
            if sc.get("project_id") not in (None, proj.id):
                warnings.append(f"用例「{c.name}」的跨项目前置「{sc.get('label') or sc['case_id']}」未导出，导入后请手动配置")
                continue
            cid = sc["case_id"]
            if cid in all_by_id:
                continue
            dep = (await db.execute(
                select(ApiCase).where(ApiCase.id == cid, ApiCase.project_id == proj.id)
            )).scalar_one_or_none()
            if not dep:
                warnings.append(f"用例「{c.name}」的前置用例 #{cid} 已不存在，跳过")
                continue
            all_by_id[cid] = dep
            all_rows.append(dep)
            queue.append(dep)

    def _setup_refs(c) -> List[Dict]:
        refs = []
        for sc in c.setup_cases or []:
            if not isinstance(sc, dict) or sc.get("case_id") is None:
                continue
            if sc.get("project_id") not in (None, proj.id):
                continue
            dep = all_by_id.get(sc["case_id"])
            if dep:
                # source_id 供导入端精确重映射：同名用例多条时按名字解析会接错
                refs.append({"module": dep.module, "name": dep.name, "source_id": dep.id})
        return refs

    cases = [_case_payload(c, _setup_refs(c)) for c in rows]
    dep_cases = [_case_payload(c, _setup_refs(c)) for c in all_rows if c.id not in main_ids]

    # 自定义脚本：扫全部用例模板字段里的 {{fn(...)}}，项目级优先于全局同名
    fn_names: Set[str] = set()
    gvar_names: Set[str] = set()
    att_ids: Set[int] = set()
    ds_ids: Set[int] = set()
    for c in all_rows:
        tpl = {f: getattr(c, f, None) for f in _TEMPLATE_FIELDS}
        fn_names |= collect_fn_names(tpl)
        gvar_names |= collect_gvar_names(tpl)
        att_ids |= collect_att_ids(c.body) | collect_att_ids(c.body_raw or "")
        if c.dataset_id:
            ds_ids.add(c.dataset_id)

    scripts = []
    if fn_names:
        srows = (await db.execute(
            select(CustomScript).where(
                or_(CustomScript.project_id == proj.id, CustomScript.project_id == None),  # noqa: E711
                CustomScript.name.in_(fn_names),
            )
        )).scalars().all()
        by_name: Dict[str, Any] = {}
        for s in srows:
            # 项目级覆盖全局同名（执行器按列表顺序取第一个匹配，这里保持同语义）
            if s.name not in by_name or s.project_id == proj.id:
                by_name[s.name] = s
        for name in sorted(fn_names):
            s = by_name.get(name)
            if not s:
                warnings.append(f"脚本函数「{name}」在本项目未找到，未导出；导入后需自行补齐")
                continue
            scripts.append({"name": s.name, "description": s.description or "", "code": s.code or ""})

    datasets = []
    for did in sorted(ds_ids):
        d = (await db.execute(select(ApiDataset).where(ApiDataset.id == did))).scalar_one_or_none()
        if not d:
            warnings.append(f"数据集 #{did} 已不存在，未导出；导入后请重新绑定")
            continue
        datasets.append({
            "source_id": d.id, "name": d.name,
            "columns": d.columns or [], "types": d.types or {}, "rows": d.rows or [],
            "source_file": d.source_file or "", "encoding": d.encoding or "",
            "renamed": d.renamed or {}, "row_count": d.row_count or 0,
            "source_rows": d.source_rows or 0,
            "truncated": bool(d.truncated), "oversize": bool(d.oversize),
        })

    attachments = []
    for aid in sorted(att_ids):
        a = (await db.execute(select(ApiAttachment).where(ApiAttachment.id == aid))).scalar_one_or_none()
        if not a:
            warnings.append(f"附件 #{aid} 已不存在，未导出；导入后请重新上传并改用例引用")
            continue
        try:
            path = resolve_abs(a.storage_path or "")
            raw = path.read_bytes()
        except (OSError, ValueError) as e:
            warnings.append(f"附件 #{aid}（{a.filename}）读取失败未导出：{e}")
            continue
        attachments.append({
            "source_id": a.id, "name": a.name or "", "filename": a.filename or "",
            "content_type": a.content_type or "application/octet-stream",
            "size": len(raw), "checksum": a.checksum or "",
            "data": base64.b64encode(raw).decode("ascii"),
        })

    global_vars = []
    if gvar_names:
        grows = (await db.execute(
            select(GlobalVariable).where(
                GlobalVariable.name.in_(gvar_names),
                or_(GlobalVariable.workspace_id == proj.workspace_id,
                    GlobalVariable.workspace_id == None),  # noqa: E711
            )
        )).scalars().all()
        found = {g.name for g in grows}
        for name in sorted(gvar_names - found):
            warnings.append(f"全局变量「{name}」未找到，未导出；导入后请自行补齐")
        for g in sorted(grows, key=lambda x: x.name):
            global_vars.append({"name": g.name, "value": g.value or "", "description": g.description or ""})

    bundle = {
        "format": BUNDLE_FORMAT,
        "version": BUNDLE_VERSION,
        "exported_at": datetime.utcnow().isoformat(),
        "module": module,
        "source": {"project_name": proj.name, "base_url": proj.base_url},
        "cases": cases,
        "dependency_cases": dep_cases,
        "scripts": scripts,
        "datasets": datasets,
        "attachments": attachments,
        "global_vars": global_vars,
        "warnings": warnings,
    }
    logger.info(f"[module_transfer] 导出模块「{module}」：{len(cases)} 用例 + {len(dep_cases)} 前置依赖，"
                f"脚本 {len(scripts)}、数据集 {len(datasets)}、附件 {len(attachments)}、全局变量 {len(global_vars)}")
    return bundle


async def import_module_bundle(db, proj, data: Dict[str, Any], username: str = "") -> Dict[str, Any]:
    """把转移包完整导入目标项目：脚本/数据集/附件/全局变量先落地，用例再重映射 id。

    同模块同名用例复用已有记录（幂等），返回 {imported, skipped, warnings, message, ...}。
    """
    from sqlalchemy import select, or_
    from tools.database import ApiCase, CustomScript, ApiDataset, ApiAttachment, GlobalVariable
    from skills.attachment_store import relative_path, resolve_abs, checksum_of
    from skills.import_parser import resolve_setup_refs

    if not is_module_bundle(data):
        raise ValueError("不是有效的模块转移包（缺少 format 标识）")
    if int(data.get("version") or 0) > BUNDLE_VERSION:
        raise ValueError(f"转移包版本 {data.get('version')} 高于当前支持的 {BUNDLE_VERSION}，请升级平台后再导入")
    payloads = list(data.get("dependency_cases") or []) + list(data.get("cases") or [])
    if not payloads:
        raise ValueError("转移包里没有任何用例")

    warnings: List[str] = [f"导出侧提示：{w}" for w in (data.get("warnings") or [])]
    written_files: List[Any] = []   # 导入中途失败时清掉已落盘的附件，不留孤儿文件

    try:
        # ── 全局变量：缺名才补，不覆盖目标端已有值 ──
        for g in data.get("global_vars") or []:
            name = (g.get("name") or "").strip()
            if not name:
                continue
            exists = (await db.execute(
                select(GlobalVariable).where(
                    GlobalVariable.name == name,
                    or_(GlobalVariable.workspace_id == proj.workspace_id,
                        GlobalVariable.workspace_id == None),  # noqa: E711
                )
            )).scalars().first()
            if not exists:
                db.add(GlobalVariable(name=name, value=g.get("value") or "",
                                      description=g.get("description") or "",
                                      source_project=proj.name, workspace_id=proj.workspace_id))

        # ── 脚本：同名沿用目标端版本（用户可能已改过），缺失才创建 ──
        srows = (await db.execute(
            select(CustomScript).where(
                or_(CustomScript.project_id == proj.id, CustomScript.project_id == None)  # noqa: E711
            )
        )).scalars().all()
        existing_scripts = {s.name: (s.code or "") for s in srows}
        scripts_added = 0
        for s in data.get("scripts") or []:
            name = (s.get("name") or "").strip()
            if not name:
                continue
            if name in existing_scripts:
                if existing_scripts[name] != (s.get("code") or ""):
                    warnings.append(f"脚本「{name}」目标项目已存在且内容不同，沿用现有版本")
                continue
            db.add(CustomScript(project_id=proj.id, name=name,
                                description=s.get("description") or "", code=s.get("code") or ""))
            existing_scripts[name] = s.get("code") or ""
            scripts_added += 1

        # ── 数据集：同名同列同行数视为同一份直接复用，否则整份新建 ──
        ds_map: Dict[int, int] = {}
        datasets_added = 0
        for d in data.get("datasets") or []:
            cols = d.get("columns") or []
            rows_ = d.get("rows") or []
            dup = (await db.execute(
                select(ApiDataset).where(
                    ApiDataset.name == d.get("name"),
                    or_(ApiDataset.workspace_id == proj.workspace_id,
                        ApiDataset.workspace_id == None),  # noqa: E711
                )
            )).scalars().all()
            reuse = next((x for x in dup
                          if (x.columns or []) == cols and (x.row_count or 0) == len(rows_)), None)
            if reuse:
                ds_map[d["source_id"]] = reuse.id
                continue
            ds = ApiDataset(
                name=d.get("name") or "导入数据集", project_id=proj.id,
                workspace_id=proj.workspace_id, columns=cols, types=d.get("types") or {},
                rows=rows_, source_file=d.get("source_file") or "",
                encoding=d.get("encoding") or "", renamed=d.get("renamed") or {},
                row_count=d.get("row_count") or len(rows_),
                source_rows=d.get("source_rows") or len(rows_),
                truncated=bool(d.get("truncated")), oversize=bool(d.get("oversize")),
                created_by=username,
            )
            db.add(ds)
            await db.flush()
            ds_map[d["source_id"]] = ds.id
            datasets_added += 1

        # ── 附件：checksum 相同且文件还在就复用，否则解码落盘 ──
        att_map: Dict[int, int] = {}
        attachments_added = 0
        for a in data.get("attachments") or []:
            try:
                raw = base64.b64decode(a.get("data") or "")
            except Exception:
                warnings.append(f"附件「{a.get('filename')}」数据损坏，未导入；请重新上传并改用例引用")
                continue
            if not raw:
                warnings.append(f"附件「{a.get('filename')}」内容为空，未导入")
                continue
            ck = a.get("checksum") or checksum_of(raw)
            dup = (await db.execute(
                select(ApiAttachment).where(
                    ApiAttachment.checksum == ck,
                    or_(ApiAttachment.project_id == proj.id, ApiAttachment.project_id == None),  # noqa: E711
                )
            )).scalars().all()
            reuse = None
            for x in dup:
                try:
                    if resolve_abs(x.storage_path or "").exists():
                        reuse = x
                        break
                except ValueError:
                    continue
            if reuse:
                att_map[a["source_id"]] = reuse.id
                continue
            att = ApiAttachment(
                name=a.get("name") or a.get("filename") or "导入附件",
                filename=a.get("filename") or "file.bin",
                content_type=a.get("content_type") or "application/octet-stream",
                size=len(raw), storage_path="", checksum=ck,
                project_id=proj.id, workspace_id=proj.workspace_id, created_by=username,
            )
            db.add(att)
            await db.flush()
            rel = relative_path(att.id, att.filename)
            target = resolve_abs(rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            written_files.append(target)
            att.storage_path = rel
            att_map[a["source_id"]] = att.id
            attachments_added += 1

        # ── 用例：同模块同名按出现序配对复用（幂等），否则全字段新建并重映射引用 ──
        # 同名用例可能有多条（如「获取结果-生成」两份配置），单 id 映射会把第二条吞掉
        existing = (await db.execute(
            select(ApiCase.id, ApiCase.name, ApiCase.module).where(ApiCase.project_id == proj.id)
            .order_by(ApiCase.id)
        )).all()
        reuse_queues: Dict[Any, List[int]] = {}
        for r in existing:
            reuse_queues.setdefault((r.module, r.name), []).append(r.id)
        candidates = [{"id": r.id, "name": r.name, "module": r.module} for r in existing]

        id_map: Dict[int, int] = {}
        created: List[Any] = []
        skipped = 0
        for p in payloads:
            key = (p.get("module") or "导入", p.get("name") or "未命名")
            queue = reuse_queues.get(key)
            if queue:
                id_map[p["source_id"]] = queue.pop(0)
                skipped += 1
                continue
            ds_ref = p.get("dataset_ref")
            ds_id = ds_map.get(ds_ref) if ds_ref else None
            if ds_ref and ds_id is None:
                warnings.append(f"用例「{key[1]}」绑定的数据集未能导入，已解绑；请手动重新绑定")
            case = ApiCase(
                project_id=proj.id, name=key[1], module=key[0],
                method=p.get("method") or "GET", path=p.get("path") or "/",
                headers=p.get("headers"), params=p.get("params"),
                body_type=p.get("body_type") or "json",
                body=remap_att_refs(p.get("body"), att_map),
                body_raw=remap_att_refs(p.get("body_raw") or "", att_map),
                assertions=p.get("assertions"), var_extracts=p.get("var_extracts"),
                priority=p.get("priority") or "P1",
                enabled=p.get("enabled", True), description=p.get("description") or "",
                timeout_ms=p.get("timeout_ms"), dataset_id=ds_id,
                poll_config=p.get("poll_config"),
                setup_cases=None,   # 下面按「模块+用例名」统一重解析
                sort_order=None,    # 追加到目标项目末尾，保持包内相对顺序（按插入序）
            )
            db.add(case)
            await db.flush()
            id_map[p["source_id"]] = case.id
            candidates.append({"id": case.id, "name": case.name, "module": case.module})
            created.append((case, p))

        # ── 前置引用重解析：包内引用走 source_id 精确映射（同名多条不接错），
        #    旧包无 source_id 的回退「模块+用例名」解析；候选排除自身 ──
        for case, p in created:
            refs = p.get("setup") or []
            if not refs:
                continue
            ids: List[int] = []
            legacy = []
            for r in refs:
                sid = r.get("source_id")
                tid = id_map.get(sid) if sid is not None else None
                if tid is None:
                    legacy.append(r)
                elif tid != case.id and tid not in ids:
                    ids.append(tid)
            if legacy:
                more, missing = resolve_setup_refs(
                    legacy, [x for x in candidates if x["id"] != case.id], own_module=case.module,
                )
                for tid in more:
                    if tid not in ids:
                        ids.append(tid)
                for m in missing:
                    warnings.append(f"用例「{case.name}」的前置用例「{m}」在目标项目未找到，请在编辑页手动配置")
            if ids:
                # 平台统一格式：字典带 case_id/project_id（整数条目会被清洗丢弃、执行器报错）
                case.setup_cases = [{"case_id": tid, "project_id": proj.id} for tid in ids]

        await db.commit()
    except Exception:
        await db.rollback()
        for f in written_files:
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    module = data.get("module") or ""
    message = f"模块「{module}」导入完成：新增 {len(created)} 条用例"
    if skipped:
        message += f"，{skipped} 条同名用例已存在直接复用"
    extras = []
    if scripts_added:
        extras.append(f"脚本 {scripts_added} 个")
    if datasets_added:
        extras.append(f"数据集 {datasets_added} 份")
    if attachments_added:
        extras.append(f"附件 {attachments_added} 个")
    if extras:
        message += "；同时导入" + "、".join(extras)
    if warnings:
        message += "。注意：" + "；".join(warnings)
    logger.info(f"[module_transfer] 导入模块「{module}」到项目 {proj.id}：新增 {len(created)}、复用 {skipped}")
    return {
        "imported": len(created), "skipped": skipped,
        "scripts_added": scripts_added, "datasets_added": datasets_added,
        "attachments_added": attachments_added,
        "message": message, "warnings": warnings,
    }