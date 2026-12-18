"""
接口自动化路由（接口测试 / 压测 / 代码分析 / 全局变量 / 测试计划）
  - /api-test/*
  - /global-vars/*
  - /test-plans/*
"""
import asyncio
import time

from fastapi import APIRouter, HTTPException, Depends, BackgroundTasks, UploadFile, File, Form
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import List, Optional
from loguru import logger

from tools.database import (
    get_db, ApiProject, ApiCase, ApiLoadConfig, ApiTestReport,
    CustomScript, GlobalVariable, TestPlan, TestPlanStep, TestPlanReport, User,
    ApiAttachment, ApiDataset,
)
from api.auth import get_current_user, owner_filter, check_owner, workspace_filter, check_workspace_member, check_access
from api.websocket_manager import ws_manager
from tools.config import settings

router = APIRouter()


def _md_to_html(text: str) -> str:
    """将 AI 返回的 Markdown 文本转换为带样式的 HTML，用于 PDF 报告。

    支持：
      - # / ## / ### 标题
      - **bold**、*italic*、`code`
      - 数字列表（1. / 1、）、无序列表（- / * / •）含缩进嵌套
      - > 引用块
      - | 表格（含表头分隔行）
      - --- 分割线
      - 空行分段
    """
    import re, html as _html

    def fmt_inline(s: str) -> str:
        """行内格式：**bold**、*italic*、`code`。先转义再替换。"""
        s = _html.escape(s)
        s = re.sub(r'\*\*(.+?)\*\*', r'<strong style="color:#1a1a2e">\1</strong>', s)
        s = re.sub(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)',
                   r'<em style="color:#555;font-style:italic">\1</em>', s)
        s = re.sub(r'`(.+?)`',
                   r'<code style="background:#eef0f8;padding:1px 6px;border-radius:3px;'
                   r'font-size:11.5px;color:#0958d9;font-family:Consolas,monospace">\1</code>', s)
        return s

    def parse_table_row(line: str) -> list[str]:
        """把 | a | b | c | 拆成 ['a','b','c']，去掉首尾空管道符。"""
        cells = [c.strip() for c in line.strip().split('|')]
        # 去掉首尾空字符串（行首/行尾的 |）
        if cells and cells[0] == '':
            cells = cells[1:]
        if cells and cells[-1] == '':
            cells = cells[:-1]
        return cells

    def is_table_row(line: str) -> bool:
        return bool(re.match(r'\s*\|', line))

    def is_separator_row(line: str) -> bool:
        """表头与数据之间的分隔行，如 |---|:---:|---:|"""
        return bool(re.match(r'\s*\|[\s\-:|]+\|\s*$', line))

    def render_table(raw_rows: list[str]) -> str:
        """将连续的表格行渲染成 HTML <table>。"""
        rows   = [parse_table_row(r) for r in raw_rows if not is_separator_row(r)]
        if not rows:
            return ''
        thead_cells = rows[0]
        tbody_rows  = rows[1:]

        th_html = ''.join(
            f'<th style="background:#1d4ed8;color:#fff;padding:8px 12px;'
            f'text-align:left;font-size:12px;font-weight:600;'
            f'border:1px solid #2563eb;white-space:nowrap">'
            f'{fmt_inline(c)}</th>'
            for c in thead_cells
        )
        thead = f'<thead><tr>{th_html}</tr></thead>'

        tbody_html = ''
        for i, row in enumerate(tbody_rows):
            bg = '#ffffff' if i % 2 == 0 else '#f0f5ff'
            td_html = ''.join(
                f'<td style="padding:7px 12px;font-size:12px;color:#2d3748;'
                f'border:1px solid #dde8f8;background:{bg};vertical-align:top">'
                f'{fmt_inline(c)}</td>'
                for c in row
            )
            tbody_html += f'<tr>{td_html}</tr>'
        tbody = f'<tbody>{tbody_html}</tbody>'

        return (
            f'<div style="overflow-x:auto;margin:10px 0">'
            f'<table style="width:100%;border-collapse:collapse;'
            f'border-radius:6px;overflow:hidden;border:1px solid #c7d8f8">'
            f'{thead}{tbody}</table></div>'
        )

    # ── 预处理：先把原文按段落分成"表格块"和"普通块" ─────────────────────────
    lines = text.split('\n')
    out   = []
    in_ul = False
    table_buf: list[str] = []   # 正在积累的表格行

    def close_ul():
        nonlocal in_ul
        if in_ul:
            out.append('</ul>')
            in_ul = False

    def flush_table():
        nonlocal table_buf
        if table_buf:
            out.append(render_table(table_buf))
            table_buf = []

    for line in lines:
        stripped = line.rstrip()

        # ── 表格行（含分隔行）
        if is_table_row(stripped):
            close_ul()
            table_buf.append(stripped)
            continue
        else:
            flush_table()

        # ── 分割线 ---
        if re.match(r'^-{3,}$', stripped) or re.match(r'^={3,}$', stripped):
            close_ul()
            out.append('<hr style="border:none;border-top:1px solid #dde3f0;margin:12px 0">')
            continue

        # ── ATX 标题 #、##、###
        m = re.match(r'^(#{1,3})\s+(.*)', stripped)
        if m:
            close_ul()
            lvl    = len(m.group(1))
            txt    = fmt_inline(m.group(2))
            size   = {1: '15px', 2: '14px', 3: '13px'}.get(lvl, '13px')
            mt     = '18px' if lvl == 1 else '13px'
            border = 'border-left:3px solid #3a7bd5;padding-left:9px;' if lvl <= 2 else ''
            bg     = 'background:rgba(58,123,213,.06);border-radius:3px;padding:3px 9px;' if lvl == 1 else ''
            out.append(
                f'<div style="margin:{mt} 0 6px;font-size:{size};font-weight:700;'
                f'color:#1a1a2e;{border}{bg}">{txt}</div>'
            )
            continue

        # ── 引用块 >
        m = re.match(r'^>\s?(.*)', stripped)
        if m:
            close_ul()
            txt = fmt_inline(m.group(1))
            out.append(
                f'<div style="border-left:3px solid #3a7bd5;background:#f0f5ff;'
                f'padding:6px 12px;margin:6px 0;border-radius:0 4px 4px 0;'
                f'font-size:13px;color:#3a4a6b;line-height:1.65">{txt}</div>'
            )
            continue

        # ── 数字列表 1. / 1、
        m = re.match(r'^(\s*)(\d+)[.、．\)]\s+(.*)', stripped)
        if m:
            close_ul()
            indent = len(m.group(1))
            num    = m.group(2)
            txt    = fmt_inline(m.group(3))
            ml     = 8 + indent * 16
            out.append(
                f'<div style="display:flex;align-items:flex-start;gap:8px;margin:5px 0 5px {ml}px">'
                f'<span style="min-width:20px;height:20px;border-radius:50%;background:#3a7bd5;color:#fff;'
                f'font-size:10px;font-weight:700;display:inline-flex;align-items:center;'
                f'justify-content:center;flex-shrink:0;margin-top:2px">{num}</span>'
                f'<span style="font-size:13px;line-height:1.7;color:#2d3748">{txt}</span></div>'
            )
            continue

        # ── 无序列表 - / * / •（含缩进嵌套）
        m = re.match(r'^(\s*)[-*•]\s+(.*)', stripped)
        if m:
            indent = len(m.group(1))
            txt    = fmt_inline(m.group(2))
            if not in_ul:
                out.append('<ul style="margin:4px 0 4px 24px;padding:0;list-style:none">')
                in_ul = True
            bullet_color = '#3a7bd5' if indent == 0 else '#84a4d4'
            pl = indent * 14
            out.append(
                f'<li style="display:flex;align-items:flex-start;gap:6px;'
                f'font-size:13px;line-height:1.7;color:#2d3748;margin:3px 0;padding-left:{pl}px">'
                f'<span style="color:{bullet_color};font-size:16px;line-height:1.4;flex-shrink:0">•</span>'
                f'<span>{txt}</span></li>'
            )
            continue

        close_ul()

        # ── 空行
        if not stripped:
            out.append('<div style="height:7px"></div>')
            continue

        # ── 普通段落
        out.append(
            f'<p style="margin:5px 0;font-size:13px;line-height:1.75;color:#2d3748">'
            f'{fmt_inline(stripped)}</p>'
        )

    flush_table()
    close_ul()
    return '\n'.join(out)

def _clean_setup_list(raw) -> list:
    """前置用例引用清洗：剔掉没有 case_id 的脏数据，以及 label 残留 "undefined" 的旧条目。

    项目级与用例级前置共用一套形态，前端会按实时数据重建 label。
    """
    return [
        sc for sc in (raw or [])
        if isinstance(sc, dict)
        and sc.get("case_id") is not None
        and "undefined" not in str(sc.get("label", ""))
    ]


def _proj_dict(p: ApiProject) -> dict:
    # 清洗旧数据中 label 含 "undefined" 的前置用例条目，避免前端显示乱码
    clean_setup = _clean_setup_list(p.setup_cases)
    return {
        "id": p.id, "name": p.name, "base_url": p.base_url,
        "description": p.description, "auth_type": p.auth_type,
        "auth_config": p.auth_config, "global_headers": p.global_headers,
        "setup_cases": clean_setup, "auth_error_patterns": p.auth_error_patterns or [],
        "proxy_url": p.proxy_url or "", "hosts_map": p.hosts_map or "",
        "environments": p.environments or [],  # [{name, base_url}]
        "workspace_id": p.workspace_id,
        "created_at": p.created_at.isoformat() if p.created_at else "",
    }


def _case_dict(c: ApiCase) -> dict:
    return {
        "id": c.id, "project_id": c.project_id, "name": c.name, "module": c.module,
        "method": c.method, "path": c.path, "headers": c.headers, "params": c.params,
        "body_type": c.body_type or "json", "body": c.body, "body_raw": c.body_raw or "",
        "assertions": c.assertions, "var_extracts": c.var_extracts or [],
        "priority": c.priority, "enabled": c.enabled, "description": c.description or "",
        "sort_order": c.sort_order,  # 手动排序序号，None=未排过序
        "timeout_ms": c.timeout_ms,  # None=使用执行引擎默认值(30s)
        "dataset_id": c.dataset_id,  # 默认数据集，不传文件也能跑数据驱动
        "setup_cases": _clean_setup_list(c.setup_cases),  # 用例级前置，执行本条前先跑这些
        "poll_config": c.poll_config,  # 轮询等待配置（异步任务查询结果接口用）
        "env_name": c.env_name or "",  # 用例级环境绑定（空=跟随项目/批次环境）
        "created_at": c.created_at.isoformat() if c.created_at else "",
    }


def _script_dict(s: CustomScript) -> dict:
    return {
        "id": s.id, "project_id": s.project_id, "name": s.name,
        "description": s.description, "code": s.code,
        "created_at": s.created_at.isoformat() if s.created_at else "",
    }


def _case_order_clause():
    """用例列表序：手动排过序的按 sort_order 在前，未排序（NULL，含新建用例）
    按 created_at 追加在后。旧库全 NULL 时等价于旧的 created_at 序，行为零变化。"""
    return (ApiCase.sort_order.is_(None), ApiCase.sort_order, ApiCase.created_at)


def _case_order_map(existing_ids: list, ordered_ids: list) -> dict:
    """校验重排请求：必须不重不漏覆盖项目全部用例，返回 {id: 新序号}。
    缺漏/重复/外来 id 一律拒绝，避免写半截顺序把列表搞乱。"""
    if len(ordered_ids) != len(existing_ids) or set(ordered_ids) != set(existing_ids):
        raise ValueError("case_ids 必须不重不漏包含该项目全部用例")
    return {cid: i for i, cid in enumerate(ordered_ids)}


def _order_cases_by_selection(cases: list, case_ids: list) -> list:
    """按前端勾选顺序重排执行序：SQL IN 不保序，不重排的话执行顺序是数据库
    物理序，结果表/报告的接口排列就和界面勾选顺序对不上。未选中的 id 排末尾。"""
    if not case_ids:
        return cases
    order = {cid: i for i, cid in enumerate(case_ids)}
    return sorted(cases, key=lambda c: order.get(c.get("id"), len(order)))


def _build_exec_segments(selected: list, datasets: dict) -> list:
    """把单测执行拆成执行段：绑了数据集的用例原地按行展开（勾选内的下游依赖链
    每行串跑、变量行内接力），连续未绑定的用例合并成一段保留批次共享变量旧语义。

    datasets: {dataset_id: {"rows": [...], "columns": [...], ...}}；
    返回 [(case_dicts, row_or_None, dataset_id_or_None), ...]，段序即执行序。
    数据集被删/空行时回退单跑，不让绑定配置把执行搞挂。
    """
    from skills.api_executor import build_downstream_chain
    selected_ids = {c.get("id") for c in selected}
    consumed, segments, plain = set(), [], []

    def _flush():
        if plain:
            segments.append((list(plain), None, None))
            plain.clear()

    for c in selected:
        cid = c.get("id")
        if cid in consumed:
            continue
        rows = (datasets.get(c.get("dataset_id")) or {}).get("rows") or []
        if not rows:
            plain.append(c)
            continue
        _flush()
        chain = [x for x in build_downstream_chain(selected, cid)
                 if x.get("id") in selected_ids]
        consumed.update(x.get("id") for x in chain)
        for row in rows:
            segments.append((chain, row, c.get("dataset_id")))
    _flush()
    return segments


def _exec_blocks(segments: list) -> list:
    """把执行段分成运行块：连续行段一块（行间无依赖可并行），普通段各自一块
    （批次共享变量语义须串行）。块序即段序，返回 [[段下标, ...], ...]。"""
    blocks, cur = [], []
    for i, seg in enumerate(segments):
        if seg[1] is not None:
            cur.append(i)
            continue
        if cur:
            blocks.append(cur)
            cur = []
        blocks.append([i])
    if cur:
        blocks.append(cur)
    return blocks


async def _run_exec_blocks(segments: list, run_seg, concurrency: int) -> None:
    """按块序运行：块内连续行段按 concurrency 并行（行内串跑由 run_seg 保证），
    普通段块等前块跑完再跑，共享变量批次语义与报告段序都不变。
    concurrency=1 时信号量 FIFO，执行序与旧版串行完全一致。"""
    sem = asyncio.Semaphore(max(1, int(concurrency or 1)))

    async def _guarded(i):
        async with sem:
            await run_seg(i)

    for block in _exec_blocks(segments):
        if len(block) == 1:
            await _guarded(block[0])
        else:
            await asyncio.gather(*(_guarded(i) for i in block))


def _report_dict(r: ApiTestReport) -> dict:
    return {
        "id": r.id, "project_id": r.project_id, "project_name": r.project_name,
        "report_type": r.report_type, "total": r.total, "passed": r.passed,
        "failed": r.failed, "summary": r.summary, "details": r.details,
        "analysis": r.analysis or "",
        "created_by": r.created_by or "",
        "created_at": r.created_at.isoformat() if r.created_at else "",
    }


def _plan_dict(p: TestPlan, steps: list = None) -> dict:
    return {
        "id": p.id, "name": p.name, "description": p.description or "",
        "project_id": p.project_id, "status": p.status or "pending",
        "proxy_url": p.proxy_url or "", "hosts_map": p.hosts_map or "",
        "webhook_token": p.webhook_token or "",   # 供前端展示触发 URL
        "cron_expr": p.cron_expr or "",
        "cron_enabled": bool(p.cron_enabled),
        # IM 通知配置（webhook 地址含密钥，仅计划成员可通过本接口拿到，前端默认打码展示）
        "notify_enabled": bool(p.notify_enabled) if p.notify_enabled is not None else True,
        "notify_webhook_url": p.notify_webhook_url or "",
        "notify_webhook_type": p.notify_webhook_type or "",
        "notify_events": p.notify_events or "",
        "steps": steps or [],
        "created_at": p.created_at.isoformat() if p.created_at else "",
        "updated_at": p.updated_at.isoformat() if p.updated_at else "",
    }


def _step_dict(s: TestPlanStep, case_name: str = "", module: str = "", project_name: str = "") -> dict:
    return {
        "id": s.id, "plan_id": s.plan_id, "case_id": s.case_id,
        "case_project_id": s.case_project_id, "case_name": case_name,
        "module": module, "project_name": project_name,
        "sort_order": s.sort_order, "enabled": s.enabled,
        "dataset_id": s.dataset_id,   # 绑了数据集的步骤执行时按行重复跑
        "created_at": s.created_at.isoformat() if s.created_at else "",
    }


def _plan_report_dict(r: TestPlanReport) -> dict:
    return {
        "id": r.id, "plan_id": r.plan_id, "plan_name": r.plan_name or "",
        "total": r.total, "passed": r.passed, "failed": r.failed,
        "pass_rate": r.pass_rate, "details": r.details or {},
        "var_snapshot": r.var_snapshot or {}, "analysis": r.analysis or "",
        "created_by": r.created_by or "",
        "created_at": r.created_at.isoformat() if r.created_at else "",
    }


# ── 调试端点 ──────────────────────────────────────────────────────────────────

@router.get("/api-test/debug/claude")
async def debug_claude_subprocess(
    current_user: User = Depends(get_current_user),
):
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可访问调试接口")
    import asyncio, subprocess, shutil, os
    claude_bin = shutil.which("claude") or shutil.which("claude.cmd")
    if not claude_bin:
        npm_bin = os.path.join(os.path.expanduser("~"), "AppData", "Roaming", "npm")
        for name in ("claude.cmd", "claude"):
            c = os.path.join(npm_bin, name)
            if os.path.exists(c):
                claude_bin = c
                break
    if not claude_bin:
        return {"error": "claude not found"}

    def _run():
        try:
            r = subprocess.run(
                [claude_bin, "--output-format", "text", "--no-session-persistence",
                 "--input-format", "text", "--system-prompt", "output JSON only", "-p"],
                input=b'output [{"test":1}]', capture_output=True, timeout=60, env=os.environ.copy(),
            )
            return {"rc": r.returncode,
                    "out": r.stdout.decode("utf-8", errors="replace")[:300],
                    "err": r.stderr.decode("utf-8", errors="replace")[:200]}
        except subprocess.TimeoutExpired:
            return {"error": "timeout"}
        except Exception as e:
            return {"error": str(e)}

    return await asyncio.to_thread(_run)


# ── 项目管理 ──────────────────────────────────────────────────────────────────

@router.post("/api-test/projects")
async def create_api_project(data: dict, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    ws_id = data.get("workspace_id")
    if ws_id:
        await check_workspace_member(db, ws_id, current_user, "创建接口项目")
    proj = ApiProject(
        name=data.get("name", "未命名项目"), base_url=data.get("base_url", ""),
        description=data.get("description", ""), auth_type=data.get("auth_type", "none"),
        auth_config=data.get("auth_config"), global_headers=data.get("global_headers"),
        proxy_url=data.get("proxy_url", ""), hosts_map=data.get("hosts_map", ""),
        environments=data.get("environments"),
        workspace_id=data.get("workspace_id"),
        created_by=current_user.username,
    )
    db.add(proj)
    await db.commit()
    await db.refresh(proj)
    return _proj_dict(proj)


@router.get("/api-test/projects")
async def list_api_projects(workspace_id: int = None, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    stmt = select(ApiProject).order_by(ApiProject.created_at.desc())
    if current_user.role != "admin":
        from sqlalchemy import false as sql_false
        from tools.database import ProjectMember
        from sqlalchemy import select as _sel
        if workspace_id is None:
            stmt = stmt.where(sql_false())
        else:
            # 验证用户是该空间成员
            m = await db.execute(_sel(ProjectMember).where(
                ProjectMember.project_id == workspace_id,
                ProjectMember.username == current_user.username,
            ))
            if not m.scalar_one_or_none():
                stmt = stmt.where(sql_false())
            else:
                stmt = stmt.where(ApiProject.workspace_id == workspace_id)
    result = await db.execute(stmt)
    return [_proj_dict(p) for p in result.scalars().all()]


@router.get("/api-test/all-cases")
async def list_all_cases_grouped(
    workspace_id: int = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """返回用于前置用例选择、测试计划步骤添加的所有项目用例。
    admin：不传 workspace_id 返回全部，传了只返回该空间。
    普通用户：返回其所有成员空间的项目（不限定单个空间），前置用例选择需要跨空间。
    """
    stmt = select(ApiProject).order_by(ApiProject.created_at.desc())
    if current_user.role != "admin":
        from tools.database import ProjectMember
        from sqlalchemy import select as _sel
        if workspace_id is not None:
            # 指定了空间：验证成员身份后过滤
            m = await db.execute(_sel(ProjectMember).where(
                ProjectMember.project_id == workspace_id,
                ProjectMember.username == current_user.username,
            ))
            if not m.scalar_one_or_none():
                from sqlalchemy import false as sql_false
                stmt = stmt.where(sql_false())
            else:
                stmt = stmt.where(ApiProject.workspace_id == workspace_id)
        else:
            # 未指定空间：返回该用户所有成员空间的项目
            my_workspaces = (await db.execute(
                _sel(ProjectMember.project_id).where(
                    ProjectMember.username == current_user.username
                )
            )).scalars().all()
            if my_workspaces:
                stmt = stmt.where(ApiProject.workspace_id.in_(my_workspaces))
            else:
                from sqlalchemy import false as sql_false
                stmt = stmt.where(sql_false())
    elif workspace_id is not None:
        # admin 指定了空间：只返回该空间
        stmt = stmt.where(ApiProject.workspace_id == workspace_id)
    projects = (await db.execute(stmt)).scalars().all()
    if not projects:
        return []
    # 一次性批量查询所有项目的用例，避免 N+1
    project_ids = [p.id for p in projects]
    all_cases = (await db.execute(
        select(ApiCase)
        .where(ApiCase.project_id.in_(project_ids))
        .order_by(ApiCase.project_id, *_case_order_clause())
    )).scalars().all()
    # Python 端按 project_id 分组
    from collections import defaultdict
    cases_by_project: dict = defaultdict(list)
    for c in all_cases:
        cases_by_project[c.project_id].append(_case_dict(c))
    return [
        {"project_id": p.id, "project_name": p.name, "cases": cases_by_project[p.id]}
        for p in projects
    ]


@router.put("/api-test/projects/{project_id}")
async def update_api_project(project_id: int, data: dict, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = await db.execute(select(ApiProject).where(ApiProject.id == project_id))
    proj = result.scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    for field in ("name", "base_url", "description", "auth_type", "auth_config", "global_headers",
                  "setup_cases", "auth_error_patterns", "proxy_url", "hosts_map", "environments"):
        if field in data:
            setattr(proj, field, data[field])
    await db.commit()
    await db.refresh(proj)
    return _proj_dict(proj)


@router.delete("/api-test/projects/{project_id}")
async def delete_api_project(project_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    from sqlalchemy import delete as sql_del
    result = await db.execute(select(ApiProject).where(ApiProject.id == project_id))
    proj = result.scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    await db.execute(sql_del(ApiCase).where(ApiCase.project_id == project_id))
    await db.execute(sql_del(ApiLoadConfig).where(ApiLoadConfig.project_id == project_id))
    await db.execute(sql_del(ApiTestReport).where(ApiTestReport.project_id == project_id))
    await db.execute(sql_del(ApiProject).where(ApiProject.id == project_id))
    await db.commit()
    return {"message": "删除成功"}


# ── 用例管理 ──────────────────────────────────────────────────────────────────

@router.get("/api-test/projects/{project_id}/cases")
async def list_api_cases(project_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    proj_result = await db.execute(select(ApiProject).where(ApiProject.id == project_id))
    proj = proj_result.scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    result = await db.execute(
        select(ApiCase).where(ApiCase.project_id == project_id).order_by(*_case_order_clause())
    )
    return [_case_dict(c) for c in result.scalars().all()]


@router.post("/api-test/cases")
async def create_api_case(data: dict, db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(get_current_user)):
    project_id = data.get("project_id")
    if not project_id:
        raise HTTPException(status_code=400, detail="project_id 不能为空")
    # 校验项目存在且用户是 workspace 成员
    proj = (await db.execute(select(ApiProject).where(ApiProject.id == project_id))).scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    case = ApiCase(
        project_id=data["project_id"], name=data.get("name", "未命名用例"),
        module=data.get("module", "通用"), method=data.get("method", "GET"),
        path=data.get("path", "/"), headers=data.get("headers"), params=data.get("params"),
        body=data.get("body"), assertions=data.get("assertions"),
        var_extracts=data.get("var_extracts"), priority=data.get("priority", "P1"),
        enabled=data.get("enabled", True), body_type=data.get("body_type", "json"),
        body_raw=data.get("body_raw"), description=data.get("description", ""),
        dataset_id=data.get("dataset_id"),
        setup_cases=_clean_setup_list(data.get("setup_cases")),
        poll_config=data.get("poll_config"),
        env_name=data.get("env_name") or None,
    )
    db.add(case)
    await db.commit()
    await db.refresh(case)
    return _case_dict(case)


@router.put("/api-test/cases/{case_id}")
async def update_api_case(case_id: int, data: dict, db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(get_current_user)):
    result = await db.execute(select(ApiCase).where(ApiCase.id == case_id))
    case = result.scalar_one_or_none()
    if not case:
        raise HTTPException(status_code=404, detail="用例不存在")
    # 校验用例所属项目的访问权限
    proj = (await db.execute(select(ApiProject).where(ApiProject.id == case.project_id))).scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    for field in ("name", "module", "method", "path", "headers", "params", "body", "body_type",
                  "body_raw", "assertions", "var_extracts", "priority", "enabled", "description",
                  "timeout_ms", "dataset_id", "setup_cases", "poll_config", "env_name"):
        if field == "setup_cases" and field in data:
            # 自己不能是自己的前置：真跑起来就是无条件多打一次同一个接口，
            # 而且看起来像“前置失败”很难查，这里直接静剔掉自己的引用
            setattr(case, field, [
                sc for sc in _clean_setup_list(data[field]) if sc.get("case_id") != case_id
            ])
            continue
        if field in data:
            setattr(case, field, data[field])
    await db.commit()
    await db.refresh(case)
    return _case_dict(case)


@router.delete("/api-test/cases")
async def delete_api_cases(ids: List[int], db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(get_current_user)):
    # 校验所有用例属于同一 workspace 且用户有权访问
    cases = (await db.execute(select(ApiCase).where(ApiCase.id.in_(ids)))).scalars().all()
    if not cases:
        raise HTTPException(status_code=404, detail="未找到指定用例")
    project_ids = set(c.project_id for c in cases)
    # 确保所有用例属于同一项目
    if len(project_ids) > 1:
        raise HTTPException(status_code=400, detail="只能批量删除同一项目的用例")
    proj_id = project_ids.pop()
    proj = (await db.execute(select(ApiProject).where(ApiProject.id == proj_id))).scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    from sqlalchemy import delete as sql_del
    await db.execute(sql_del(ApiCase).where(ApiCase.id.in_(ids)))
    await db.commit()
    return {"message": f"已删除 {len(ids)} 条用例"}


@router.put("/api-test/projects/{project_id}/cases/order")
async def reorder_api_cases(project_id: int, data: dict, db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(get_current_user)):
    """保存用例手动顺序（模块内上移/下移）：前端传分组平铺后的全量 id 序，
    后端全量重编号，保证模块间相对顺序与组内顺序都按界面所见落库。"""
    proj = (await db.execute(select(ApiProject).where(ApiProject.id == project_id))).scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    rows = (await db.execute(select(ApiCase).where(ApiCase.project_id == project_id))).scalars().all()
    try:
        order_map = _case_order_map([c.id for c in rows], data.get("case_ids") or [])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    for c in rows:
        c.sort_order = order_map[c.id]
    await db.commit()
    return {"message": "顺序已保存"}


# ── AI 生成用例 ───────────────────────────────────────────────────────────────

_API_STAGE_LABELS = {
    "api_scope": "接口文档 → 接口分组",
    "api_scene_planning": "接口 → 测试场景规划",
    "api_case_design": "场景 → 用例与断言设计",
}


@router.get("/api-test/generation-skills")
async def get_api_generation_skills():
    """返回作用于接口用例生成的技能及其生效状态。

    接口自动化的三个 AI 生成入口（文档/curl/URL 生成、代码分析生成、需求 vs 代码差异补用例）
    共用同一套技能方法论，因此这里给出的是整条接口生成链路的生效清单。
    """
    from skills.case_skill_bridge import (
        APPLIES_TO_API, API_STAGES, applied_summary, list_generation_skills,
    )
    return {
        "skills": list_generation_skills(APPLIES_TO_API),
        "applied": applied_summary(API_STAGES),
        "stages": [{"key": s, "label": _API_STAGE_LABELS.get(s, s)} for s in API_STAGES],
    }


@router.put("/api-test/generation-skills/{skill_name}")
async def set_api_generation_skill_enabled(
    skill_name: str, data: dict, current_user: User = Depends(get_current_user),
):
    """启用/禁用某个接口用例生成技能：写回 skills/<技能>/metadata.yaml，服务端全局生效。

    只接受声明了 applies_to=api_case_generation 的技能，其余返回 404。
    """
    from skills.case_skill_bridge import (
        APPLIES_TO_API, API_STAGES, applied_summary, list_generation_skills,
        set_skill_enabled,
    )
    enabled = bool((data or {}).get("enabled", True))
    try:
        item = set_skill_enabled(skill_name, enabled, APPLIES_TO_API)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"写入接口生成技能启用状态失败 {skill_name}: {type(e).__name__}: {e}")
        raise HTTPException(status_code=500, detail="启用状态写入失败，请稍后重试")
    logger.info(
        f"用户 {current_user.username} 将接口生成技能「{item.get('name')}」设为"
        f"{'启用' if enabled else '禁用'}"
    )
    return {
        "message": f"技能「{item.get('name')}」已{'启用' if enabled else '禁用'}",
        "skill": item,
        "skills": list_generation_skills(APPLIES_TO_API),
        "applied": applied_summary(API_STAGES),
    }


# ── 接口用例生成任务状态 ────────────────────────────────────────────
# 生成跑在 BackgroundTasks 里：客户端断开（切菜单、关页面）不会取消它，
# 但 ws_manager.broadcast 对没连接的目标是直接丢消息的，进度与结果就看不见了。
# 所以留一份可查的状态，回到页面能接着看。
# 只用进程内字典：进程一停任务本身也没了，落库反而会留下骗人的 running。
_gen_tasks: dict[int, dict] = {}
_GEN_DONE_KEEP_SECS = 600     # 结束后保留 10 分钟，给回到页面的人补看结果
_GEN_STALE_SECS = 30 * 60     # running 但半小时没任何进度 → 视为已死，不能把项目锁住


def _gen_task_start(project_id: int, source: str):
    _gen_tasks[project_id] = {
        "status": "running", "source": source, "percent": 0, "stage": "任务已排队",
        "count": None, "error": "",
        "started_at": time.time(), "updated_at": time.time(), "finished_at": None,
    }


def _gen_task_update(project_id: int, **kw):
    task = _gen_tasks.get(project_id)
    if not task:
        return
    task.update(kw)
    task["updated_at"] = time.time()


def _gen_task_finish(project_id: int, status: str, *, count=None, error: str = ""):
    _gen_task_update(
        project_id, status=status, count=count, error=(error or "")[:300],
        percent=100 if status == "done" else _gen_tasks.get(project_id, {}).get("percent", 0),
        finished_at=time.time(),
    )


def _gen_task_view(project_id: int) -> Optional[dict]:
    """对外快照：顺手清掉过期的已结束任务，不另外起定时清理。"""
    task = _gen_tasks.get(project_id)
    if not task:
        return None
    now = time.time()

    if task["status"] == "running":
        # 卡死兜底：单次 LLM 调用最长 120s，半小时没一次进度回调就是死了。
        # 不兜住的话，一个已经不存在的任务会把这个项目永久锁在 running 拒新提交。
        if now - task.get("updated_at", task["started_at"]) > _GEN_STALE_SECS:
            task.update(status="failed", error="任务超时未响应，可能已随进程中断", finished_at=now)
        else:
            return dict(task)

    if task.get("finished_at") and now - task["finished_at"] > _GEN_DONE_KEEP_SECS:
        _gen_tasks.pop(project_id, None)
        return None
    return dict(task)


def _gen_task_public(project_id: int) -> dict:
    """/gen-status 的响应体：无任务回 idle，有任务则把时间戳换成已耗时。"""
    task = _gen_task_view(project_id)
    if not task:
        return {"status": "idle"}
    started = task.pop("started_at", None)
    ended = task.pop("finished_at", None)
    task.pop("updated_at", None)
    task["elapsed_ms"] = int(((ended or time.time()) - started) * 1000) if started else 0
    return task


def _guard_no_running_gen(project_id: int):
    """同项目并发生成拦下：两批同时跑会落出一堆重复用例，比报错更难收拾。"""
    running = _gen_task_view(project_id)
    if running and running["status"] == "running":
        raise HTTPException(
            status_code=409,
            detail="该项目已有生成任务在进行中，切到其他菜单不会中断；重复提交会生成一批重复用例",
        )


@router.get("/api-test/projects/{project_id}/gen-status")
async def get_api_gen_status(
    project_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    """生成任务状态：页面卸载会把 WS 关掉、进度全丢，回来靠这个接口接回现场。"""
    result = await db.execute(select(ApiProject).where(ApiProject.id == project_id))
    proj = result.scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")

    return _gen_task_public(project_id)


@router.post("/api-test/projects/{project_id}/cases/generate")
async def generate_api_cases(
    project_id: int, data: dict, background_tasks: BackgroundTasks, db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(ApiProject).where(ApiProject.id == project_id))
    proj = result.scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")

    swagger_text = data.get("swagger_text", "")
    description  = data.get("description", "")
    curl_text    = data.get("curl_text", "")
    proj_dict    = _proj_dict(proj)

    _guard_no_running_gen(project_id)
    _gen_task_start(project_id, "doc")

    async def _bg():
        ws_cid = f"api_gen_{project_id}"

        async def progress_cb(pct, stage):
            _gen_task_update(project_id, percent=pct, stage=stage)
            await ws_manager.broadcast(
                {"type": "api_gen_progress", "percent": pct, "stage": stage}, client_id=ws_cid,
            )

        try:
            # 导入放在 try 里：放外面一旦失败，状态就永远停在 running 把项目锁死
            from skills.api_case_generator import api_case_generator
            from tools.database import async_session_maker

            cases = await api_case_generator.generate_cases(
                base_url=proj.base_url, swagger_text=swagger_text,
                description=description, curl_text=curl_text, progress_cb=progress_cb,
                project={"base_url": proj.base_url, "auth_type": proj.auth_type or "none",
                         "auth_config": proj.auth_config or {}, "global_headers": proj.global_headers or {}},
            )
            async with async_session_maker() as s:
                for c in cases:
                    s.add(ApiCase(
                        project_id=project_id, name=c.get("name", ""), module=c.get("module", "通用"),
                        method=c.get("method", "GET"), path=c.get("path", "/"),
                        headers=c.get("headers"), params=c.get("params"), body=c.get("body"),
                        body_type=c.get("body_type", "json"), body_raw=c.get("body_raw"),
                        assertions=c.get("assertions"), var_extracts=c.get("var_extracts"),
                        priority=c.get("priority", "P1"), description=c.get("description", ""), enabled=True,
                    ))
                await s.commit()
            _gen_task_finish(
                project_id, "done", count=len(cases),
                error="" if cases else "所有用例生成失败，请检查大模型配置（AI_API_KEY/AI_API_URL）是否正确，或尝试更换模型",
            )
            await ws_manager.broadcast({"type": "api_gen_done", "count": len(cases),
                                        "error": "所有用例生成失败，请检查大模型配置（AI_API_KEY/AI_API_URL）是否正确，或尝试更换模型" if len(cases) == 0 else None},
                                       client_id=ws_cid)
            # 全局铃铛通知
            await ws_manager.broadcast_to_workspace(
                {"type": "cases_generated", "case_count": len(cases), "source": "api_test",
                 "message": f"接口用例生成完成，共 {len(cases)} 条"},
                workspace_id=proj.workspace_id,
            )
        except Exception as e:
            logger.error(f"API case generation failed: {e}", exc_info=True)
            _gen_task_finish(project_id, "failed", error=f"{type(e).__name__}: {e}")
            await ws_manager.broadcast({"type": "api_gen_error", "message": "接口用例生成失败，请稍后重试"}, client_id=ws_cid)

    background_tasks.add_task(_bg)
    return {"message": "AI生成任务已启动，请通过 WebSocket 接收进度", "project_id": project_id, "ws_client_id": f"api_gen_{project_id}"}


@router.get("/api-test/projects/{project_id}/modules/export")
async def export_module(
    project_id: int,
    module: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """按模块完整导出：用例全字段 + 前置依赖闭包 + 脚本/数据集/附件/全局变量。

    产物是一个 JSON 转移包，走现有「导入」入口即可在别的项目完整还原。
    不导出项目级鉴权配置（auth_config 常含密钥），Base URL 由目标项目自己定。
    """
    proj = (await db.execute(select(ApiProject).where(ApiProject.id == project_id))).scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")

    from skills.module_transfer import build_module_bundle
    try:
        bundle = await build_module_bundle(db, proj, module)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    import json as _json
    from urllib.parse import quote
    from fastapi import Response
    fname = f"module_{module}_{time.strftime('%Y%m%d_%H%M%S')}.json"
    return Response(
        content=_json.dumps(bundle, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


@router.post("/api-test/projects/{project_id}/cases/import")
async def import_cases(
    project_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """导入接口用例：Postman Collection v2.1 / HAR / 本平台模块转移包（自动识别）。"""
    proj_r = await db.execute(select(ApiProject).where(ApiProject.id == project_id))
    proj = proj_r.scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")

    content_bytes = await file.read()
    try:
        content = content_bytes.decode("utf-8")
    except UnicodeDecodeError:
        content = content_bytes.decode("utf-8-sig", errors="replace")

    # 模块转移包分流：带 format 标识的走完整还原链路（脚本/数据集/附件/前置重映射）
    from skills.module_transfer import is_module_bundle, import_module_bundle
    try:
        import json as _json
        maybe_bundle = _json.loads(content)
    except Exception:
        maybe_bundle = None
    if is_module_bundle(maybe_bundle):
        try:
            return await import_module_bundle(db, proj, maybe_bundle, username=current_user.username)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            logger.error(f"[module_transfer] 导入失败: {e}", exc_info=True)
            raise HTTPException(status_code=500, detail=f"模块转移包导入失败: {e}")

    try:
        from skills.import_parser import parse_import_file
        cases = parse_import_file(content, file.filename or "", proj.base_url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"[import] 解析失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"解析失败: {e}")

    if not cases:
        raise HTTPException(status_code=400, detail="文件中没有解析到任何请求，请检查文件内容")

    created = []
    for c in cases:
        case = ApiCase(
            project_id=project_id,
            name=c.get("name", "未命名"),
            module=c.get("module", "导入"),
            method=c.get("method", "GET"),
            path=c.get("path", "/"),
            headers=c.get("headers"),
            params=c.get("params"),
            body=c.get("body"),
            body_type=c.get("body_type", "json"),
            body_raw=c.get("body_raw", ""),
            assertions=c.get("assertions"),
            var_extracts=c.get("var_extracts"),
            poll_config=c.get("poll_config"),
            env_name=c.get("env_name") or None,
            setup_cases=None,
            priority=c.get("priority", "P1"),
            description=c.get("description", ""),
            enabled=True,
        )
        db.add(case)
        created.append(case)
    await db.commit()
    for case in created:
        await db.refresh(case)

    # 前置用例引用按「模块+用例名」在项目内解析（含本次新导入用例），
    # 支持跨导入包的链式引用；解析不到的引用只警告不阻断导入
    from skills.import_parser import resolve_setup_refs
    rows = (await db.execute(
        select(ApiCase.id, ApiCase.name, ApiCase.module).where(ApiCase.project_id == project_id)
    )).all()
    candidates = [{"id": r.id, "name": r.name, "module": r.module} for r in rows]
    warnings = []
    changed = False
    for c, case in zip(cases, created):
        refs = c.get("setup_refs") or []
        if not refs:
            continue
        ids, missing = resolve_setup_refs(
            refs, [x for x in candidates if x["id"] != case.id], own_module=case.module,
        )
        if ids:
            case.setup_cases = ids
            changed = True
        for m in missing:
            warnings.append(f"用例「{case.name}」的前置用例「{m}」在本项目未找到，已跳过，请在编辑页手动配置")
    if changed:
        await db.commit()

    message = f"成功导入 {len(created)} 条用例"
    if warnings:
        message += "。注意：" + "；".join(warnings)
    return {"imported": len(created), "message": message, "warnings": warnings}


@router.post("/api-test/projects/{project_id}/cases/generate-from-code")
async def generate_cases_from_code(
    project_id: int, data: dict, background_tasks: BackgroundTasks, db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(ApiProject).where(ApiProject.id == project_id))
    proj = result.scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    code = (data.get("code") or "").strip()
    lang = data.get("lang", "python")
    if not code:
        raise HTTPException(status_code=400, detail="请提供接口代码")

    _guard_no_running_gen(project_id)
    _gen_task_start(project_id, "code")

    async def _bg():
        ws_cid = f"api_gen_{project_id}"

        async def progress_cb(pct, stage):
            _gen_task_update(project_id, percent=pct, stage=stage)
            await ws_manager.broadcast(
                {"type": "api_gen_progress", "percent": pct, "stage": stage}, client_id=ws_cid,
            )

        try:
            # 同上：导入失败不能把状态留在 running
            from skills.api_case_generator import api_code_analyzer
            from tools.database import async_session_maker

            cases = await api_code_analyzer.generate_from_code(
                code=code, lang=lang, base_url=proj.base_url or "", progress_cb=progress_cb,
            )
            async with async_session_maker() as s:
                for c in cases:
                    s.add(ApiCase(
                        project_id=project_id, name=c.get("name", ""), module=c.get("module", "代码分析"),
                        method=c.get("method", "POST"), path=c.get("path", "/"),
                        headers=c.get("headers") or {}, params=c.get("params") or {},
                        body=c.get("body"), assertions=c.get("assertions"),
                        var_extracts=c.get("var_extracts"), priority=c.get("priority", "P1"),
                        description=c.get("description", ""), enabled=True,
                    ))
                await s.commit()
            _gen_task_finish(
                project_id, "done", count=len(cases),
                error="" if cases else "未从代码里分析出可用用例",
            )
            await ws_manager.broadcast({"type": "api_gen_done", "count": len(cases)}, client_id=ws_cid)
            # 全局铃铛通知
            await ws_manager.broadcast_to_workspace(
                {"type": "cases_generated", "case_count": len(cases), "source": "api_test",
                 "message": f"接口用例生成完成，共 {len(cases)} 条"},
                workspace_id=proj.workspace_id,
            )
        except Exception as e:
            logger.error(f"代码用例生成失败: {e}", exc_info=True)
            _gen_task_finish(project_id, "failed", error=f"{type(e).__name__}: {e}")
            await ws_manager.broadcast({"type": "api_gen_error", "message": "代码用例生成失败，请稍后重试"}, client_id=ws_cid)

    background_tasks.add_task(_bg)
    return {"message": "代码分析任务已启动", "project_id": project_id, "ws_client_id": f"api_gen_{project_id}"}


@router.post("/api-test/projects/{project_id}/code-analyze")
async def analyze_code_vs_requirement(project_id: int, data: dict, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = await db.execute(select(ApiProject).where(ApiProject.id == project_id))
    proj = result.scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    requirement = (data.get("requirement") or "").strip()
    code = (data.get("code") or "").strip()
    lang = data.get("lang", "python")
    if not code:
        raise HTTPException(status_code=400, detail="请提供接口代码")
    if not requirement:
        raise HTTPException(status_code=400, detail="请提供需求文档或功能描述")
    from skills.api_case_generator import api_code_analyzer
    try:
        report = await api_code_analyzer.analyze_vs_requirement(requirement=requirement, code=code, lang=lang)
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("代码可行性分析失败: {}", repr(e))
        raise HTTPException(status_code=500, detail="代码可行性分析失败，请稍后重试")
    return report


@router.post("/api-test/projects/{project_id}/code-analyze/save-cases")
async def save_analyze_cases(
    project_id: int, data: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(select(ApiProject).where(ApiProject.id == project_id))
    proj = result.scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    cases = data.get("cases", [])
    if not cases:
        raise HTTPException(status_code=400, detail="没有可保存的用例")
    for c in cases:
        db.add(ApiCase(
            project_id=project_id, name=c.get("name", "差异验证用例"),
            module=c.get("module", "差异验证"), method=c.get("method", "POST"),
            path=c.get("path", "/"), headers=c.get("headers") or {},
            params=c.get("params") or {}, body=c.get("body"),
            assertions=c.get("assertions") or [{"type": "status_code", "expected": 200}],
            var_extracts=c.get("var_extracts"), priority=c.get("priority", "P1"),
            description=c.get("description", ""), enabled=True,
        ))
    await db.commit()
    logger.info(f"保存差异验证用例: {len(cases)} 条 → project_id={project_id}")
    return {"message": f"已保存 {len(cases)} 条差异验证用例", "saved": len(cases)}


# ── 内置函数 & 自定义脚本 ─────────────────────────────────────────────────────

@router.get("/api-test/builtin-functions")
async def list_builtin_functions():
    from skills.param_resolver import BUILTIN_FUNCTIONS
    return BUILTIN_FUNCTIONS


@router.get("/api-test/scripts")
async def list_scripts(project_id: int = None, db: AsyncSession = Depends(get_db),
                       current_user: User = Depends(get_current_user)):
    from sqlalchemy import or_
    stmt = select(CustomScript).order_by(CustomScript.id)
    if project_id is not None:
        # 校验用户有权访问该项目
        proj = (await db.execute(select(ApiProject).where(ApiProject.id == project_id))).scalar_one_or_none()
        if not proj:
            raise HTTPException(status_code=404, detail="项目不存在")
        await check_access(db, proj, current_user, "接口项目")
        stmt = stmt.where(or_(CustomScript.project_id == project_id, CustomScript.project_id == None))
    result = await db.execute(stmt)
    return [_script_dict(s) for s in result.scalars()]


@router.post("/api-test/scripts")
async def create_script(data: dict, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(get_current_user)):
    pid = data.get("project_id")
    if pid:
        proj = (await db.execute(select(ApiProject).where(ApiProject.id == pid))).scalar_one_or_none()
        if not proj:
            raise HTTPException(status_code=404, detail="项目不存在")
        await check_access(db, proj, current_user, "接口项目")
    s = CustomScript(
        project_id=data.get("project_id"), name=data.get("name", "my_func"),
        description=data.get("description", ""), code=data.get("code", ""),
    )
    db.add(s)
    await db.commit()
    await db.refresh(s)
    return _script_dict(s)


# 静态子路由必须在 {script_id} 动态路由之前

@router.post("/api-test/scripts/test")
async def test_script(data: dict):
    from skills.param_resolver import _exec_custom_fn_core
    name   = data.get("name", "test_fn")
    code   = data.get("code", "")
    args_str = data.get("args", "")
    r = _exec_custom_fn_core(name, args_str, [{"name": name, "code": code}])
    if not r["ok"]:
        return {"ok": False, "error": f"脚本执行失败：{r['error']}"}
    return {"ok": True, "result": r["result"]}


@router.post("/api-test/scripts/ai-generate")
async def ai_generate_script(data: dict):
    import re as _re
    from tools.llm_client import call_llm
    prompt    = (data.get("prompt") or "").strip()
    func_name = (data.get("func_name") or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt 不能为空")
    from tools.llm_client import get_llm_credentials
    if not get_llm_credentials()[0]:
        raise HTTPException(status_code=400, detail="未配置 AI API Key，请先在 LLM 配置页面填写")
    available_modules = "hashlib, json, time, random, string, uuid, base64, re, requests, urllib.parse"
    system_prompt = (
        f"你是一个资深 Python 工程师，专门为 API 接口测试框架编写参数生成脚本。\n\n"
        f"## 执行环境约束\n- 可用模块：{available_modules}\n- 函数接收可变参数 `*args`\n"
        "- 函数必须有返回值（return）\n- 禁止文件 IO、系统调用等危险操作\n\n"
        "## 代码规范\n1. 所有 import 写在函数内部\n2. 只输出纯 Python 代码\n3. 不要输出解释说明"
    )
    temperature = float(getattr(settings, "AI_TEMPERATURE", 0.3))
    try:
        code = await call_llm(
            system_prompt, prompt,
            max_tokens=1024, temperature=temperature, timeout_secs=60,
        )
        code = code.strip()
        if code.startswith("```"):
            lines = code.splitlines()
            code = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:]).strip()
        m = _re.search(r"^def\s+(\w+)\s*\(", code, _re.MULTILINE)
        final_name = (m.group(1) if m else None) or func_name or "custom_func"
        return {"ok": True, "code": code, "func_name": final_name, "description": prompt[:60].rstrip("，。,.")}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"AI 生成失败：{str(e)}")


@router.put("/api-test/scripts/{script_id}")
async def update_script(script_id: int, data: dict, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(get_current_user)):
    result = await db.execute(select(CustomScript).where(CustomScript.id == script_id))
    s = result.scalar_one_or_none()
    if not s:
        raise HTTPException(status_code=404, detail="脚本不存在")
    if s.project_id:
        proj = (await db.execute(select(ApiProject).where(ApiProject.id == s.project_id))).scalar_one_or_none()
        if proj:
            await check_access(db, proj, current_user, "接口项目")
    for field in ("name", "description", "code", "project_id"):
        if field in data:
            setattr(s, field, data[field])
    await db.commit()
    await db.refresh(s)
    return _script_dict(s)


@router.delete("/api-test/scripts/{script_id}")
async def delete_script(script_id: int, db: AsyncSession = Depends(get_db),
                        current_user: User = Depends(get_current_user)):
    result = await db.execute(select(CustomScript).where(CustomScript.id == script_id))
    s = result.scalar_one_or_none()
    if not s:
        raise HTTPException(status_code=404, detail="脚本不存在")
    if s.project_id:
        proj = (await db.execute(select(ApiProject).where(ApiProject.id == s.project_id))).scalar_one_or_none()
        if proj:
            await check_access(db, proj, current_user, "接口项目")
    await db.delete(s)
    await db.commit()
    return {"message": "已删除"}


# ── 单测执行 ──────────────────────────────────────────────────────────────────

@router.post("/api-test/projects/{project_id}/cases/{case_id}/data-driven")
async def execute_data_driven(
    project_id: int,
    case_id: int,
    file: Optional[UploadFile] = File(None),
    dataset_id: Optional[int] = Form(None),
    delay_ms: int = Form(0),
    keep_spaces: bool = Form(False),
    include_downstream: bool = Form(False),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    background_tasks: BackgroundTasks = None,
):
    """
    CSV 数据驱动执行：每个数据行作为一组参数执行同一个用例。
    首行为列名，对应用例 path/params/headers/body 中的 {{var:列名}} 占位符。

    数据源三选一（优先级从左到右）：直接上传 CSV / 指定已入库的数据集 /
    用例自带的默认数据集。绑数据集是为了让定时任务和 CI webhook 也能跑参数化，
    它们手上没有一个 multipart 文件。

    - delay_ms：行与行之间的间隔（毫秒），打限流严格的接口时用，0=不等待
    - keep_spaces：保留数据首尾空格（测 " admin" 这类边界值时打开），仅对上传文件生效
    - include_downstream：联动下游依赖链。每行数据先跑本用例，再按依赖顺序串跑
      前置引用了它的下游用例（①→②→③→④），提取变量在行内接力、行与行之间隔离
    """
    from skills.dataset_store import describe_for_run, load_dataset

    proj_r = await db.execute(select(ApiProject).where(ApiProject.id == project_id))
    proj = proj_r.scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")

    case_r = await db.execute(select(ApiCase).where(ApiCase.id == case_id, ApiCase.project_id == project_id))
    case = case_r.scalar_one_or_none()
    if not case:
        raise HTTPException(status_code=404, detail="用例不存在")

    # 前端不选文件时根本不会带 file 部分，靠 filename 判空比读一次流干净
    has_file = bool(file is not None and (file.filename or "").strip())
    if has_file and dataset_id:
        raise HTTPException(status_code=400, detail="上传文件与已存数据集只能选一个")

    ds = None
    rows: list = []
    dataset_meta: dict = {}

    if has_file:
        content_bytes = await file.read()
        if len(content_bytes) > settings.MAX_UPLOAD_SIZE:
            raise HTTPException(
                status_code=400,
                detail=f"CSV 文件超过 {settings.MAX_UPLOAD_SIZE // 1024 // 1024}MB 上限",
            )
        # 多编码探测：中文版 Excel 导出的「CSV(逗号分隔)」是 GBK，旧实现按 utf-8 硬解会乱码
        from skills.csv_driver import decode_csv_bytes, parse_csv_dataset
        try:
            content, encoding = decode_csv_bytes(content_bytes)
            parsed = parse_csv_dataset(content, keep_spaces=bool(keep_spaces),
                                       max_rows=settings.CSV_MAX_ROWS)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"CSV 解析失败: {e}")
        rows = parsed["rows"]
        dataset_meta = {
            "source": "upload",
            "source_file": file.filename or "",
            "columns": parsed["columns"],
            "types": parsed.get("types", {}),
            "renamed": parsed["renamed"],
            "skipped_empty": parsed["skipped_empty"],
            "truncated": parsed["truncated"],
            "encoding": encoding,
        }
    else:
        target_id = dataset_id or case.dataset_id
        if not target_id:
            raise HTTPException(status_code=400, detail="请上传 CSV 文件，或选择一个已入库的数据集")
        ds = await load_dataset(db, target_id)
        if not ds:
            raise HTTPException(status_code=404, detail=f"数据集 #{target_id} 不存在，可能已被删除")
        rows, cap_note = describe_for_run(ds)
        dataset_meta = {
            "source": "dataset",
            "dataset_id": ds.id,
            "dataset_name": ds.name,
            "source_file": ds.source_file or "",
            "columns": ds.columns or [],
            "types": getattr(ds, "types", None) or {},
            "renamed": ds.renamed or {},
            "encoding": ds.encoding or "",
            "row_count": ds.row_count or 0,
            "source_rows": ds.source_rows or 0,
            "oversize": bool(ds.oversize),
            "truncated": bool(ds.truncated),
        }
        if cap_note:
            dataset_meta["cap_note"] = cap_note

    if not rows:
        raise HTTPException(
            status_code=400,
            detail="数据源里没有可用数据行（首行是列名，至少需要一行数据；全空行会被跳过）",
        )

    delay_ms = max(0, min(int(delay_ms or 0), settings.CSV_MAX_DELAY_MS))

    proj_dict = _proj_dict(proj)
    case_dict = _case_dict(case)
    # 联动下游：从本用例出发收集传递依赖者（谁的前置引用了链内用例谁就入链），
    # 天然按依赖序排列；无下游时回退单用例，行为与旧版完全一致
    chain_dicts = [case_dict]
    if include_downstream:
        from skills.api_executor import build_downstream_chain
        all_r = await db.execute(select(ApiCase).where(ApiCase.project_id == project_id))
        chain = build_downstream_chain([_case_dict(c) for c in all_r.scalars()], case_id)
        if len(chain) > 1:
            chain_dicts = chain
    chain_names = [c.get("name") or "" for c in chain_dicts]
    # 后台任务跑在请求结束后，那时 db session 已关闭，再访问 ORM 属性会懒加载报错，
    # 所以需要用到的字段全部在请求内取成纯 dict / 标量
    project_name = proj.name
    username = current_user.username
    case_name = case_dict.get("name") or ""
    total_rows = len(rows)
    dataset_meta["delay_ms"] = delay_ms

    async def _bg():
        from skills.api_executor import api_executor
        from tools.database import async_session_maker
        from sqlalchemy import or_ as _or

        ws_cid = f"api_exec_{project_id}"

        try:
            async with async_session_maker() as s:
                sq = select(CustomScript).where(
                    _or(CustomScript.project_id == project_id, CustomScript.project_id == None)
                )
                custom_scripts = [_script_dict(sc) for sc in (await s.execute(sq)).scalars()]

            # 共享 ctx：整个数据集复用一个 HTTP 客户端、前置登录只跑一次。
            # 旧写法每行调一次 execute_cases，会每行重连 + 重新登录（500 行 = 500 次登录）。
            all_results = []
            async with api_executor.shared_context(proj_dict) as ctx:
                for i, row in enumerate(rows):
                    if delay_ms and i:
                        await asyncio.sleep(delay_ms / 1000.0)

                    async def row_cb(p, _i=i):
                        # 执行器给的是「本次调用内第几条用例」，数据驱动要展示「第几行数据」；
                        # 前置 / 重试消息保留原 type，前端按类型分别渲染
                        if p.get("type") in ("setup", "retry"):
                            payload = dict(p)
                            payload["row"] = _i + 1
                        else:
                            payload = {
                                "type": "api_exec_progress",
                                "current": _i + 1,
                                "total": total_rows,
                                "progress": int((_i + 1) / total_rows * 100),
                                "case_name": f"第 {_i + 1}/{total_rows} 行 · {p.get('case_name') or case_name}",
                                "status": p.get("status"),
                            }
                        await ws_manager.broadcast(payload, client_id=ws_cid)

                    summary = await api_executor.execute_cases(
                        proj_dict, chain_dicts,
                        progress_cb=row_cb,
                        custom_scripts=custom_scripts,
                        extra_var_store=row,   # CSV 行数据注入
                        ctx=ctx,
                    )
                    # 联动模式下每行产出整链 N 条结果，逐条打标行号；单用例时仍是 1 条
                    for result in summary["results"]:
                        result["_csv_row"] = row
                        result["row_index"] = i + 1
                        result["_row_index"] = i + 1   # 保留旧字段，已存报告的前端不报错
                        all_results.append(result)

            passed = sum(1 for r in all_results if r.get("status") == "passed")
            pass_rate = round(passed / len(all_results) * 100, 1) if all_results else 0
            async with async_session_maker() as s:
                report = ApiTestReport(
                    project_id=project_id, project_name=project_name, report_type="data_driven",
                    total=len(all_results), passed=passed, failed=len(all_results) - passed,
                    summary={"pass_rate": pass_rate, "rows": len(rows),
                             **({"chain": chain_names} if len(chain_dicts) > 1 else {}),
                             **dataset_meta},
                    details=all_results,
                    created_by=username,
                )
                s.add(report)
                await s.commit()
                await s.refresh(report)

            await ws_manager.broadcast(
                {"type": "api_exec_done", "report_type": "data_driven",
                 "total": len(all_results), "passed": passed,
                 "failed": len(all_results) - passed,
                 "pass_rate": pass_rate,
                 "columns": dataset_meta["columns"],
                 "types": dataset_meta.get("types") or {},
                 "renamed": dataset_meta["renamed"],
                 "results": all_results, "report_id": report.id},
                client_id=ws_cid,
            )
        except Exception as e:
            # 任何异常都必须通知前端结束"执行中"状态，避免页面永久卡住
            logger.error(f"[exec] 数据驱动执行异常: {e}", exc_info=True)
            try:
                await ws_manager.broadcast(
                    {"type": "api_exec_error", "message": f"执行异常: {e}"},
                    client_id=ws_cid,
                )
            except Exception:
                pass

    background_tasks.add_task(_bg)
    label = f"数据集「{dataset_meta['dataset_name']}」" if dataset_meta["source"] == "dataset" \
        else (dataset_meta.get("source_file") or "上传的 CSV")
    hint = f"数据驱动执行已启动，{label} 共 {total_rows} 行数据"
    if len(chain_dicts) > 1:
        hint += f"；已联动下游依赖链：{' → '.join(chain_names)}（每行按序串跑，变量行内接力）"
    if dataset_meta.get("cap_note"):
        hint += f"（{dataset_meta['cap_note']}）"
    elif dataset_meta["truncated"]:
        hint += f"（超出上限，仅执行前 {total_rows} 行）"
    if dataset_meta["renamed"]:
        pairs = "、".join(f"{k}→{v}" for k, v in list(dataset_meta["renamed"].items())[:5])
        hint += f"；列名已规范化：{pairs}"
    cast_bad = parsed.get("cast_error_total", 0) if dataset_meta["source"] == "upload" else 0
    if cast_bad:
        # 转型失败的格子会照原文本发出去，不提醒的话用户会以为数据已经被转成 int 了
        hint += f"；{cast_bad} 个单元格按列类型转型失败，已保留原文本"
        if dataset_meta["source"] == "upload":
            hint += "（先看一眼 CSV 表头的类型后缀写对了没）"
    return {
        "message": hint,
        "rows": total_rows,
        "source": dataset_meta["source"],
        "dataset_id": dataset_meta.get("dataset_id"),
        "columns": dataset_meta["columns"],
        "types": dataset_meta.get("types") or {},
        "renamed": dataset_meta["renamed"],
        "skipped_empty": dataset_meta.get("skipped_empty", 0),
        "truncated": dataset_meta["truncated"],
        "ws_client_id": f"api_exec_{project_id}",
    }


# ── 附件库（文件参数）────────────────────────────────────────────────────────

async def _attachment_refs(db: AsyncSession, att_id: int) -> list:
    """找出引用了这个附件的 multipart 用例，用于删除前拦截。"""
    from skills.attachment_store import parse_ref

    rows = (await db.execute(
        select(ApiCase).where(ApiCase.body_type == "multipart")
    )).scalars().all()
    refs = []
    for c in rows:
        for field, val in (c.body or {}).items():
            if isinstance(val, dict) and parse_ref(val.get("__file__")) == att_id:
                refs.append({"case_id": c.id, "case_name": c.name, "field": field})
    return refs


@router.post("/api-test/attachments")
async def upload_attachment(
    file: UploadFile = File(...),
    project_id: Optional[int] = Form(None),
    name: str = Form(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """上传一个可被多个用例引用的文件参数。

    字节落盘到 uploads/attachments/，库里只存元信息；同内容（sha256 相同）且同项目
    的重复上传直接复用已有记录，不占第二份空间。
    """
    from skills.attachment_store import (
        sanitize_filename, relative_path, resolve_abs, checksum_of, attachment_dict,
    )

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="文件内容为空")
    if len(raw) > settings.MAX_UPLOAD_SIZE:
        raise HTTPException(
            status_code=400,
            detail=f"附件超过 {settings.MAX_UPLOAD_SIZE // 1024 // 1024}MB 上限",
        )

    filename = sanitize_filename(file.filename or "")
    ck = checksum_of(raw)

    workspace_id = None
    if project_id:
        proj = (await db.execute(select(ApiProject).where(ApiProject.id == project_id))).scalar_one_or_none()
        if not proj:
            raise HTTPException(status_code=404, detail="项目不存在")
        await check_access(db, proj, current_user, "接口项目")
        workspace_id = proj.workspace_id

    dup_cond = (ApiAttachment.project_id == project_id if project_id
                else ApiAttachment.project_id == None)      # noqa: E711
    dup = (await db.execute(
        select(ApiAttachment).where(ApiAttachment.checksum == ck, dup_cond)
    )).scalars().first()
    if dup:
        return {**attachment_dict(dup), "deduplicated": True}

    att = ApiAttachment(
        name=(name or "").strip() or filename,
        filename=filename,
        content_type=file.content_type or "application/octet-stream",
        size=len(raw),
        storage_path="",
        checksum=ck,
        project_id=project_id,
        workspace_id=workspace_id,
        created_by=current_user.username,
    )
    db.add(att)
    target = None
    try:
        await db.flush()                      # 先拿 id 才能为存储文件命名
        rel = relative_path(att.id, filename)
        target = resolve_abs(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        att.storage_path = rel
        await db.commit()
        await db.refresh(att)
    except Exception as e:
        await db.rollback()
        if target is not None:
            try:
                target.unlink(missing_ok=True)   # 元数据回滚了，落盘文件不能留成孤儿
            except OSError:
                pass
        logger.error(f"[attachment] 保存失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"附件保存失败：{e}")
    return {**attachment_dict(att), "deduplicated": False}


@router.get("/api-test/attachments")
async def list_attachments(
    project_id: Optional[int] = None,
    workspace_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """附件列表：本项目附件 + 全局附件（project_id 为空）。"""
    from sqlalchemy import or_, false as sql_false
    from skills.attachment_store import attachment_dict

    conds = [ApiAttachment.project_id == None]          # noqa: E711 全局附件
    if project_id:
        conds.append(ApiAttachment.project_id == project_id)
    stmt = select(ApiAttachment).where(or_(*conds)).order_by(ApiAttachment.created_at.desc())

    if current_user.role != "admin":
        if workspace_id is None:
            stmt = stmt.where(sql_false())
        else:
            from tools.database import ProjectMember
            m = await db.execute(select(ProjectMember).where(
                ProjectMember.project_id == workspace_id,
                ProjectMember.username == current_user.username,
            ))
            if not m.scalar_one_or_none():
                stmt = stmt.where(sql_false())
            else:
                stmt = stmt.where(or_(ApiAttachment.workspace_id == workspace_id,
                                      ApiAttachment.workspace_id == None))   # noqa: E711
    elif workspace_id is not None:
        stmt = stmt.where(or_(ApiAttachment.workspace_id == workspace_id,
                              ApiAttachment.workspace_id == None))           # noqa: E711

    rows = (await db.execute(stmt)).scalars().all()
    return [attachment_dict(a) for a in rows]


@router.delete("/api-test/attachments/{att_id}")
async def delete_attachment(
    att_id: int,
    force: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """删除附件。被用例引用时默认拦下，否则用例会从“能跑”变成“报附件不存在”。"""
    from skills.attachment_store import attachment_dict, delete_storage

    att = (await db.execute(
        select(ApiAttachment).where(ApiAttachment.id == att_id)
    )).scalar_one_or_none()
    if not att:
        raise HTTPException(status_code=404, detail="附件不存在")
    if current_user.role != "admin" and att.created_by and att.created_by != current_user.username:
        raise HTTPException(status_code=403, detail="只能删除自己上传的附件")

    if not force:
        refs = await _attachment_refs(db, att_id)
        if refs:
            names = "、".join(f"{r['case_name']}({r['field']})" for r in refs[:5])
            raise HTTPException(
                status_code=409,
                detail=f"该附件被 {len(refs)} 个用例引用：{names}；确认要删请传 force=true",
            )

    meta = attachment_dict(att)
    await db.delete(att)
    await db.commit()
    removed = await delete_storage(meta)
    return {"message": "已删除", "file_removed": removed}


# ── 数据集（CSV 参数化入库）────────────────────────────────────────────────────

async def _dataset_refs(db: AsyncSession, ds_id: int) -> list:
    """找出引用了这个数据集的用例与计划步骤，删除前拦下来。

    绑了数据集的用例被卸掉数据后不会报错，只会“只跑一行空数据”，
    很难查，所以宁可直接拦在删除这一步。
    """
    refs = []
    cases = (await db.execute(
        select(ApiCase).where(ApiCase.dataset_id == ds_id)
    )).scalars().all()
    for c in cases:
        refs.append({"kind": "case", "id": c.id, "name": c.name, "where": "用例默认数据集"})
    steps = (await db.execute(
        select(TestPlanStep, TestPlan.name, ApiCase.name)
        .join(TestPlan, TestPlan.id == TestPlanStep.plan_id)
        .outerjoin(ApiCase, ApiCase.id == TestPlanStep.case_id)
        .where(TestPlanStep.dataset_id == ds_id)
    )).all()
    for step, plan_name, case_name in steps:
        refs.append({
            "kind": "plan_step", "id": step.id,
            "name": plan_name or f"计划#{step.plan_id}",
            "where": f"步骤「{case_name or step.case_id}」",
        })
    return refs


@router.post("/api-test/datasets")
async def upload_dataset(
    file: UploadFile = File(...),
    name: str = Form(""),
    project_id: Optional[int] = Form(None),
    keep_spaces: bool = Form(False),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """把 CSV 解成行数据入库，之后多次执行、定时任务、计划步骤都能直接引用。

    存的是“解析后的行”而不是原始字节：列名规范化与编码探测在上传时就地定下来，
    执行时不必再解一遍，也不必把文件留在磁盘上。
    """
    from skills.csv_driver import decode_csv_bytes, parse_csv_dataset
    from skills.attachment_store import sanitize_filename
    from skills.dataset_store import trim_rows, dataset_dict, rows_hint

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="文件内容为空")
    if len(raw) > settings.MAX_UPLOAD_SIZE:
        raise HTTPException(
            status_code=400,
            detail=f"CSV 超过 {settings.MAX_UPLOAD_SIZE // 1024 // 1024}MB 上限",
        )

    try:
        content, encoding = decode_csv_bytes(raw)
        parsed = parse_csv_dataset(content, keep_spaces=bool(keep_spaces),
                                   max_rows=settings.CSV_MAX_ROWS)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"CSV 解析失败: {e}")

    if not parsed["rows"]:
        raise HTTPException(
            status_code=400,
            detail="CSV 里没有可用数据行（首行是列名，至少需要一行数据；全空行会被跳过）",
        )

    kept, oversize = trim_rows(parsed["rows"])

    workspace_id = None
    if project_id:
        proj = (await db.execute(select(ApiProject).where(ApiProject.id == project_id))).scalar_one_or_none()
        if not proj:
            raise HTTPException(status_code=404, detail="项目不存在")
        await check_access(db, proj, current_user, "接口项目")
        workspace_id = proj.workspace_id

    source_file = sanitize_filename(file.filename or "", fallback="dataset.csv")[:512]
    ds = ApiDataset(
        name=(name or "").strip() or source_file,
        project_id=project_id,
        workspace_id=workspace_id,
        columns=parsed["columns"],
        types=parsed.get("types") or {},
        rows=kept,
        source_file=source_file,
        encoding=encoding,
        renamed=parsed["renamed"],
        row_count=len(kept),
        source_rows=parsed["total_parsed"],
        truncated=bool(parsed["truncated"]),
        oversize=bool(oversize),
        created_by=current_user.username,
    )
    db.add(ds)
    await db.commit()
    await db.refresh(ds)
    out = dataset_dict(ds, preview_rows=settings.DATASET_PREVIEW_ROWS)
    typed = out["types"]
    out["cast_errors"] = parsed.get("cast_errors", [])
    out["cast_error_total"] = parsed.get("cast_error_total", 0)
    out["message"] = f"数据集已保存：{rows_hint(ds)}、{len(ds.columns)} 列"
    if typed:
        pairs = "、".join(f"{c}:{t}" for c, t in list(typed.items())[:5])
        out["message"] += f"；已按类型后缀转型：{pairs}"
        if len(typed) > 5:
            out["message"] += f" 等 {len(typed)} 列"
    if out["cast_error_total"]:
        out["message"] += (f"；⚠ {out['cast_error_total']} 个单元格转型失败，已保留原文本"
                           "（执行时会按字符串发出）")
    if ds.renamed:
        pairs = "、".join(f"{k}→{v}" for k, v in list(ds.renamed.items())[:5])
        out["message"] += f"；列名已规范化：{pairs}"
    return out


@router.get("/api-test/datasets")
async def list_datasets(
    project_id: Optional[int] = None,
    workspace_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """数据集列表，只回元信息。

    不传 project_id 时返回整个空间的可选数据集（测试计划步骤跨项目选数据）；
    传了则只给“本项目 + 未绑项目”那部分。
    """
    from sqlalchemy import or_, and_, false as sql_false
    from tools.database import ProjectMember
    from skills.dataset_store import dataset_dict

    stmt = select(ApiDataset).order_by(ApiDataset.created_at.desc())
    scope = None

    def _deny():
        nonlocal scope
        scope = sql_false() if scope is None else and_(scope, sql_false())

    async def _is_member(ws_id: int) -> bool:
        return bool((await db.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == ws_id,
                ProjectMember.username == current_user.username,
            )
        )).scalar_one_or_none())

    if project_id:
        proj = (await db.execute(select(ApiProject).where(ApiProject.id == project_id))).scalar_one_or_none()
        if not proj:
            raise HTTPException(status_code=404, detail="项目不存在")
        # 项目都要先过权限，否则拿别人的 project_id 就能探到它绑定的数据集名
        await check_access(db, proj, current_user, "接口项目")
        scope = or_(ApiDataset.project_id == project_id, ApiDataset.project_id == None)  # noqa: E711
    if workspace_id is not None:
        if current_user.role != "admin" and not await _is_member(workspace_id):
            _deny()
        else:
            ws_scope = or_(ApiDataset.workspace_id == workspace_id, ApiDataset.workspace_id == None)  # noqa: E711
            scope = ws_scope if scope is None else and_(scope, ws_scope)
    elif current_user.role != "admin" and not project_id:
        # 普通用户不给空间也不给项目时一律不给看，否则一个请求枚举全站数据集名
        _deny()
    if scope is not None:
        stmt = stmt.where(scope)

    rows = (await db.execute(stmt)).scalars().all()
    return [dataset_dict(d) for d in rows]


@router.get("/api-test/datasets/{dataset_id}")
async def get_dataset(
    dataset_id: int,
    preview_rows: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """数据集详情，带前 N 行预览，用于确认列名与数据内容。"""
    from skills.dataset_store import dataset_dict, rows_hint

    ds = (await db.execute(
        select(ApiDataset).where(ApiDataset.id == dataset_id)
    )).scalar_one_or_none()
    if not ds:
        raise HTTPException(status_code=404, detail="数据集不存在")
    await _require_dataset_access(db, ds, current_user, "查看数据集")
    n = preview_rows if preview_rows else settings.DATASET_PREVIEW_ROWS
    out = dataset_dict(ds, preview_rows=min(max(int(n), 0), 200))
    out["hint"] = rows_hint(ds)
    return out


@router.delete("/api-test/datasets/{dataset_id}")
async def delete_dataset(
    dataset_id: int,
    force: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """删除数据集。被用例或计划步骤引用时默认拦下，force=true 强删并同步解绑。"""
    ds = (await db.execute(
        select(ApiDataset).where(ApiDataset.id == dataset_id)
    )).scalar_one_or_none()
    if not ds:
        raise HTTPException(status_code=404, detail="数据集不存在")
    await _require_dataset_access(db, ds, current_user, "删除数据集")

    unbound = 0
    if not force:
        refs = await _dataset_refs(db, dataset_id)
        if refs:
            names = "、".join(f"{r['name']}({r['where']})" for r in refs[:5])
            raise HTTPException(
                status_code=409,
                detail=f"该数据集被 {len(refs)} 处引用：{names}",
            )
    else:
        # 强删同步解绑：留着悬空 dataset_id 会让执行静默退化成“无数据单跑”，
        # 用例看起来还绑着却跑不出行，比报错更难查
        from sqlalchemy import update as sql_update
        r1 = await db.execute(
            sql_update(ApiCase).where(ApiCase.dataset_id == dataset_id).values(dataset_id=None))
        r2 = await db.execute(
            sql_update(TestPlanStep).where(TestPlanStep.dataset_id == dataset_id).values(dataset_id=None))
        unbound = (r1.rowcount or 0) + (r2.rowcount or 0)

    await db.delete(ds)
    await db.commit()
    msg = "已删除"
    if unbound:
        msg += f"，并解除 {unbound} 处用例/步骤绑定"
    return {"message": msg, "unbound": unbound}


async def _require_dataset_access(db: AsyncSession, ds, current_user: User, action: str) -> None:
    """数据集权限：绑了项目的走项目校验，未绑项目的只让所属空间成员动。"""
    if ds.project_id:
        proj = (await db.execute(select(ApiProject).where(ApiProject.id == ds.project_id))).scalar_one_or_none()
        if proj:
            await check_access(db, proj, current_user, "数据集")
        return
    if current_user.role == "admin" or not ds.workspace_id:
        return
    await check_workspace_member(db, ds.workspace_id, current_user, action)


# ── 单测执行任务状态 ────────────────────────────────────────────────
# 与生成任务同理：执行跑在 BackgroundTasks 里，切菜单不会中断它，
# 但页面卸载会把 WS 关掉、进度全丢。留一份可查的状态，回到页面能接着看。
_exec_tasks: dict[int, dict] = {}
_EXEC_DONE_KEEP_SECS = 600    # 结束后保留 10 分钟，给回到页面的人补看结果
_EXEC_STALE_SECS = 10 * 60    # running 但 10 分钟没任何进度 → 视为已死（单条请求最长也就几十秒）


def _exec_task_start(project_id: int, total: int):
    _exec_tasks[project_id] = {
        "status": "running", "percent": 0, "stage": "任务已排队",
        "current": 0, "total": total,
        "results": None, "passed": 0, "failed": 0, "pass_rate": 0, "error": "",
        "started_at": time.time(), "updated_at": time.time(), "finished_at": None,
    }


def _exec_task_update(project_id: int, **kw):
    task = _exec_tasks.get(project_id)
    if not task:
        return
    task.update(kw)
    task["updated_at"] = time.time()


def _exec_task_finish(project_id: int, status: str, **kw):
    if kw.get("error"):
        kw["error"] = str(kw["error"])[:300]
    _exec_task_update(
        project_id, status=status, finished_at=time.time(),
        percent=100 if status == "done" else _exec_tasks.get(project_id, {}).get("percent", 0),
        **kw,
    )


def _exec_task_view(project_id: int) -> Optional[dict]:
    """对外快照：顺手清掉过期的已结束任务；running 卡死兜底判 failed。"""
    task = _exec_tasks.get(project_id)
    if not task:
        return None
    now = time.time()
    if task["status"] == "running":
        if now - task.get("updated_at", task["started_at"]) > _EXEC_STALE_SECS:
            task.update(status="failed", error="任务超时未响应，可能已随进程中断", finished_at=now)
        else:
            return dict(task)
    if task.get("finished_at") and now - task["finished_at"] > _EXEC_DONE_KEEP_SECS:
        _exec_tasks.pop(project_id, None)
        return None
    return dict(task)


def _exec_task_public(project_id: int) -> dict:
    """/exec-status 的响应体：无任务回 idle，有任务则把时间戳换成已耗时。"""
    task = _exec_task_view(project_id)
    if not task:
        return {"status": "idle"}
    started = task.pop("started_at", None)
    ended = task.pop("finished_at", None)
    task.pop("updated_at", None)
    task["elapsed_ms"] = int(((ended or time.time()) - started) * 1000) if started else 0
    return task


@router.get("/api-test/projects/{project_id}/exec-status")
async def get_api_exec_status(
    project_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    """执行任务状态：页面卸载会把 WS 关掉、进度全丢，回来靠这个接口接回现场。"""
    proj = (await db.execute(select(ApiProject).where(ApiProject.id == project_id))).scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    return _exec_task_public(project_id)


@router.post("/api-test/projects/{project_id}/execute")
async def execute_api_cases(
    project_id: int, data: dict, background_tasks: BackgroundTasks, db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    proj_r = await db.execute(select(ApiProject).where(ApiProject.id == project_id))
    proj = proj_r.scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    case_ids = data.get("case_ids")
    env_base_url = data.get("env_base_url", "")  # 环境切换：覆盖项目 Base URL
    proj_dict = _proj_dict(proj)
    if env_base_url:
        proj_dict["base_url"] = env_base_url  # 执行时覆盖，不修改数据库

    # 用例 / 脚本 / 绑定数据集全部在请求内取成纯 dict：后台任务跑在请求结束后，
    # 那时 db session 已关闭，再访问 ORM 懒加载属性会报错；hint 也要在请求内算好
    from sqlalchemy import or_ as _or
    q = select(ApiCase).where(ApiCase.project_id == project_id)
    if case_ids:
        q = q.where(ApiCase.id.in_(case_ids))
    q = q.order_by(*_case_order_clause())
    cases = [_case_dict(c) for c in (await db.execute(q)).scalars().all()]
    # 执行序 = 勾选序：结果表与报告按执行顺序排列，序号列才对得上界面
    cases = _order_cases_by_selection(cases, case_ids)
    sq = select(CustomScript).where(
        _or(CustomScript.project_id == project_id, CustomScript.project_id == None)
    )
    custom_scripts = [_script_dict(sc) for sc in (await db.execute(sq)).scalars()]

    # 绑了数据集的用例：单测执行自动按行遍历这些变量，勾选内的下游依赖链每行串跑
    datasets = {}
    ds_ids = {c.get("dataset_id") for c in cases if c.get("dataset_id")}
    if ds_ids:
        from skills.dataset_store import describe_for_run
        for ds in (await db.execute(
            select(ApiDataset).where(ApiDataset.id.in_(ds_ids))
        )).scalars().all():
            rows, cap_note = describe_for_run(ds)
            datasets[ds.id] = {
                "name": ds.name or "", "rows": rows,
                "columns": ds.columns or [], "types": getattr(ds, "types", None) or {},
                "cap_note": cap_note,
            }
    segments = _build_exec_segments(cases, datasets)
    row_segments = [s for s in segments if s[1] is not None]
    # 行间并发：行内下游链仍串跑（变量接力是硬依赖），行与行变量池独立可并行；
    # 默认 1 保持旧串行行为，前端传 row_concurrency 提升，上限 10 防把靶机打挂
    row_concurrency = max(1, min(int(data.get("row_concurrency") or 1), 10))
    project_name = proj.name
    username = current_user.username
    # 执行前登记状态：切菜单再回来时靠 exec-status 把进度接回来
    _exec_task_start(project_id, sum(
        1 for seg in segments for c in seg[0] if c.get("enabled", True)))

    async def _bg():
        from skills.api_executor import api_executor
        from tools.database import async_session_maker

        ws_cid = f"api_exec_{project_id}"

        try:
            sum_meta = {}
            if not row_segments:
                # 没有任何绑定数据集：保持旧单批语义（批次内共享变量）
                async def progress_cb(p):
                    pct = int((p.get("current") or 0) / (p.get("total") or 1) * 100)
                    _exec_task_update(project_id, percent=pct, current=p.get("current") or 0,
                                      total=p.get("total") or 0,
                                      stage=f"{p.get('current')}/{p.get('total')} {p.get('case_name') or ''}")
                    await ws_manager.broadcast({"type": "api_exec_progress", "project_id": project_id, **p}, client_id=ws_cid)

                summary = await api_executor.execute_cases(
                    proj_dict, cases, progress_cb, custom_scripts=custom_scripts)
                all_results = summary["results"]
                total, passed = summary["total"], summary["passed"]
                failed, pass_rate = summary["failed"], summary["pass_rate"]
            else:
                # 共享 ctx：整个执行复用一个 HTTP 客户端、前置登录只跑一次，
                # 行与行之间局部变量互不串（第 1 行提取的 taskId 不会漏进第 2 行）；
                # 连续行段按 row_concurrency 行间并行，普通段原位串行
                total_units = sum(1 for seg in segments for c in seg[0] if c.get("enabled", True))
                done = 0
                slot_results = [None] * len(segments)   # 按段下标收结果：并行完成序不定，报告仍按段序
                # 行号按段序预分配：并行时第 2 行可能先跑完，行号不能靠完成序计数
                row_seen = {}
                seg_meta = []
                for seg_cases, row, ds_id in segments:
                    ri, n_rows = 0, 0
                    if row is not None:
                        key = (ds_id, seg_cases[0].get("id"))
                        ri = row_seen.get(key, 0) + 1
                        row_seen[key] = ri
                        n_rows = len(datasets[ds_id]["rows"])
                    seg_meta.append((ri, n_rows))

                async with api_executor.shared_context(proj_dict) as ctx:
                    async def _run_seg(idx):
                        seg_cases, row, ds_id = segments[idx]
                        ri, n_rows = seg_meta[idx]

                        async def seg_cb(p, _ri=ri, _n=n_rows):
                            nonlocal done
                            # 前置 / 重试消息保留原 type，前端按类型分别渲染
                            if p.get("type") in ("setup", "retry"):
                                payload = dict(p)
                                if _ri:
                                    payload["row"] = _ri
                                _exec_task_update(project_id, stage=f"[{'前置' if p.get('type') == 'setup' else '重试'}] {p.get('label') or p.get('case_name') or ''}")
                            else:
                                done += 1
                                label = p.get("case_name") or ""
                                if _ri:
                                    label = f"第 {_ri}/{_n} 行 · {label}"
                                payload = {
                                    "type": "api_exec_progress",
                                    "current": done, "total": total_units,
                                    "progress": int(done / total_units * 100) if total_units else 100,
                                    "case_name": label, "status": p.get("status"),
                                }
                                _exec_task_update(project_id, percent=payload["progress"],
                                                  current=done, stage=f"{done}/{total_units} {label}")
                            await ws_manager.broadcast({**payload, "project_id": project_id}, client_id=ws_cid)

                        summary = await api_executor.execute_cases(
                            proj_dict, seg_cases,
                            progress_cb=seg_cb,
                            custom_scripts=custom_scripts,
                            extra_var_store=row,   # CSV 行数据注入（未绑定段为 None）
                            ctx=ctx,
                        )
                        # 行段每条结果打标行号 / 数据集，报告对照模块按此分组
                        tagged = []
                        for result in summary["results"]:
                            if row is not None:
                                result["_csv_row"] = row
                                result["row_index"] = ri
                                result["_row_index"] = ri   # 保留旧字段，已存报告的前端不报错
                                result["dataset_id"] = ds_id
                                result["row_total"] = n_rows
                            tagged.append(result)
                        slot_results[idx] = tagged

                    await _run_exec_blocks(segments, _run_seg, row_concurrency)
                all_results = [r for slot in slot_results for r in (slot or [])]

                total = len(all_results)
                passed = sum(1 for r in all_results if r.get("status") == "passed")
                failed = total - passed
                pass_rate = round(passed / total * 100, 1) if total else 0
                # 对照模块的列信息：多数据集时取并集（保持首次出现序）
                used_ids = list(dict.fromkeys(s[2] for s in row_segments))
                columns, types = [], {}
                for did in used_ids:
                    for col in datasets[did]["columns"]:
                        if col not in columns:
                            columns.append(col)
                    types.update(datasets[did]["types"])
                sum_meta = {
                    "source": "dataset",
                    "dataset_id": used_ids[0],
                    "dataset_name": datasets[used_ids[0]]["name"],
                    "columns": columns, "types": types,
                    "rows": sum(len(datasets[d]["rows"]) for d in used_ids),
                }
                if len(used_ids) > 1:
                    sum_meta["dataset_ids"] = used_ids
                chain_seg = next((s for s in row_segments if len(s[0]) > 1), None)
                if chain_seg:
                    sum_meta["chain"] = [c.get("name") or "" for c in chain_seg[0]]

            # 持久化执行链中提取的全局变量，归属到当前项目的工作空间
            try:
                from skills.param_resolver import flush_global_vars
                await flush_global_vars(source_project=project_name, workspace_id=proj.workspace_id)
            except Exception as _fe:
                logger.warning(f"[exec] flush_global_vars 失败: {_fe}")

            report_summary = {"pass_rate": pass_rate, **sum_meta}
            async with async_session_maker() as s:
                report = ApiTestReport(
                    project_id=project_id, project_name=project_name, report_type="unit",
                    total=total, passed=passed, failed=failed,
                    summary=report_summary, details=all_results,
                    created_by=username,
                )
                s.add(report)
                await s.commit()
                await s.refresh(report)

            _exec_task_finish(project_id, "done", results=all_results,
                              passed=passed, failed=failed, pass_rate=pass_rate)
            await ws_manager.broadcast(
                {"type": "api_exec_done", "report_id": report.id, "project_id": project_id,
                 "total": total, "passed": passed, "failed": failed,
                 "pass_rate": pass_rate, "results": all_results,
                 "summary": report_summary},
                client_id=ws_cid,
            )

            # 执行完成通知
            try:
                from tools.config import settings
                if settings.ALERT_WEBHOOK_URL:
                    from tools.alerter import fire_alert
                    icon = "✅" if failed == 0 else "⚠️"
                    fire_alert(
                        f"> **项目**：{project_name}\n\n"
                        f"> **结果**：通过率 {pass_rate}%（{passed}/{total}）",
                        title=f"{icon} 接口测试执行完成",
                        fingerprint=f"api_exec_{report.id}",
                    )
            except Exception as _ne:
                logger.warning(f"[exec] 通知失败: {_ne}")
        except Exception as e:
            # 任何异常都必须通知前端结束"执行中"状态，避免页面永久卡住
            logger.error(f"[exec] 接口测试执行异常: {e}", exc_info=True)
            _exec_task_finish(project_id, "failed", error=f"{type(e).__name__}: {e}"[:300])
            try:
                await ws_manager.broadcast(
                    {"type": "api_exec_error", "project_id": project_id, "message": f"执行异常: {e}"},
                    client_id=ws_cid,
                )
            except Exception:
                pass

    background_tasks.add_task(_bg)
    # hint 只给关键数字：链名拼接会让横幅长到横跨整屏，接口链明细界面提示框/报告里都有
    hint = "执行任务已启动"
    if row_segments:
        parts = []
        seen_roots = set()
        for seg_cases, row, ds_id in row_segments:
            root = seg_cases[0]
            if root.get("id") in seen_roots:
                continue
            seen_roots.add(root.get("id"))
            ds = datasets[ds_id]
            part = f"「{ds['name']}」{len(ds['rows'])} 行"
            if len(seg_cases) > 1:
                part += f" × {len(seg_cases)} 接口整链"
            if row_concurrency > 1:
                part += f"，行间并发 {row_concurrency}"
            if ds.get("cap_note"):
                part += f"（{ds['cap_note']}）"
            parts.append(part)
        hint += "：" + "；".join(parts)
    return {"message": hint, "project_id": project_id, "ws_client_id": f"api_exec_{project_id}"}


# ── 压力测试 ──────────────────────────────────────────────────────────────────

@router.post("/api-test/projects/{project_id}/load")
async def run_load_test(
    project_id: int, data: dict, background_tasks: BackgroundTasks, db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    proj_r = await db.execute(select(ApiProject).where(ApiProject.id == project_id))
    proj = proj_r.scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    config   = {"concurrent_users": data.get("concurrent_users", 10),
                "duration": data.get("duration", 60), "ramp_up": data.get("ramp_up", 10)}
    case_ids = data.get("case_ids")
    proj_dict = _proj_dict(proj)

    async def _bg():
        from skills.api_load_tester import api_load_tester
        from tools.database import async_session_maker

        ws_cid = f"api_load_{project_id}"

        async with async_session_maker() as s:
            q = select(ApiCase).where(ApiCase.project_id == project_id, ApiCase.enabled == True)
            if case_ids:
                q = q.where(ApiCase.id.in_(case_ids))
            q = q.order_by(*_case_order_clause())
            cases = [_case_dict(c) for c in (await s.execute(q)).scalars().all()]

        async def metrics_cb(m):
            await ws_manager.broadcast({"type": "load_metrics", **m}, client_id=ws_cid)

        summary = await api_load_tester.run(proj_dict, cases, config, metrics_cb)

        async with async_session_maker() as s:
            report = ApiTestReport(
                project_id=project_id, project_name=proj.name, report_type="load",
                total=summary.get("total_requests", 0), passed=summary.get("passed", 0),
                failed=summary.get("failed", 0), summary=summary, details=cases,
                created_by=current_user.username,
            )
            s.add(report)
            await s.commit()
            await s.refresh(report)

        await ws_manager.broadcast(
            {"type": "load_done", "report_id": report.id, **summary}, client_id=ws_cid,
        )

    background_tasks.add_task(_bg)
    return {"message": "压测任务已启动", "project_id": project_id, "ws_client_id": f"api_load_{project_id}"}


@router.post("/api-test/load/stop")
async def stop_load_test():
    from skills.api_load_tester import api_load_tester
    api_load_tester.stop()
    return {"message": "停止信号已发送"}


# ── 接口测试报告 ──────────────────────────────────────────────────────────────

@router.get("/api-test/projects/{project_id}/reports")
async def list_api_reports(project_id: int, db: AsyncSession = Depends(get_db),
                           current_user: User = Depends(get_current_user)):
    # 校验项目访问权限
    proj = (await db.execute(select(ApiProject).where(ApiProject.id == project_id))).scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    result = await db.execute(
        select(ApiTestReport).where(ApiTestReport.project_id == project_id)
        .order_by(ApiTestReport.created_at.desc())
    )
    return [_report_dict(r) for r in result.scalars().all()]


@router.post("/api-test/reports/{report_id}/analyze")
async def analyze_api_report(report_id: int, db: AsyncSession = Depends(get_db),
                             current_user: User = Depends(get_current_user)):
    result = await db.execute(select(ApiTestReport).where(ApiTestReport.id == report_id))
    report = result.scalar_one_or_none()
    if not report:
        raise HTTPException(status_code=404, detail="报告不存在")
    # 校验报告所属项目的访问权限
    proj = (await db.execute(select(ApiProject).where(ApiProject.id == report.project_id))).scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    rdict    = _report_dict(report)
    analysis = await _ai_analyze_report(rdict)
    report.analysis = analysis
    await db.commit()
    return {"analysis": analysis}


async def _ai_analyze_report(report: dict) -> str:
    import httpx
    rtype     = report.get("report_type", "unit")
    total     = report.get("total", 0)
    passed    = report.get("passed", 0)
    failed    = report.get("failed", 0)
    pass_rate = round(passed / total * 100, 1) if total else 0
    if rtype == "unit":
        details = report.get("details") or []
        failed_cases = [d for d in details if d.get("status") == "failed"]
        failed_summary = "\n".join(
            f"- [{d.get('method')} {d.get('url')}] {d.get('case_name')}: {d.get('error') or '断言失败'}"
            + (f"\n  响应预览: {d.get('response_preview', '')[:200]}" if d.get("response_preview") else "")
            for d in failed_cases[:20]
        )
        prompt = (
            f"以下是接口单元测试报告，请分析失败原因并给出修复建议。\n\n"
            f"测试概况：共 {total} 条，通过 {passed} 条，失败 {failed} 条，通过率 {pass_rate}%\n\n"
            + (f"失败用例明细：\n{failed_summary}\n\n" if failed_cases else "所有用例均通过。\n\n")
            + "请输出：\n1. 失败原因分析\n2. 修复建议\n3. 测试质量总结"
        )
    else:
        summary = report.get("summary") or {}
        prompt = (
            f"以下是接口压力测试报告，请分析性能瓶颈并给出优化建议。\n\n"
            f"压测结果：总请求 {summary.get('total_requests')}, 成功率 {summary.get('success_rate')}%, "
            f"平均TPS {summary.get('avg_tps')}, 平均耗时 {summary.get('avg_ms')}ms, "
            f"P95 {summary.get('p95_ms')}ms, P99 {summary.get('p99_ms')}ms\n\n"
            "请输出：\n1. 性能评估\n2. 潜在瓶颈分析\n3. 优化建议"
        )
    sys_msg = "你是一名资深测试工程师，擅长分析接口测试报告，给出精准、可操作的建议。用中文回答，使用 Markdown 格式输出。"
    from tools.llm_client import call_llm
    return await call_llm(sys_msg, prompt, max_tokens=2048, timeout_secs=60)


@router.get("/api-test/reports/{report_id}/pdf")
async def export_api_report_pdf(report_id: int, db: AsyncSession = Depends(get_db),
                                current_user: User = Depends(get_current_user)):
    """将接口测试报告导出为详细 PDF（单测 / 压测自动分支）。"""
    from fastapi.responses import Response
    from urllib.parse import quote
    from datetime import timezone, timedelta
    from tools.pdf_exporter import html_to_pdf

    r = (await db.execute(select(ApiTestReport).where(ApiTestReport.id == report_id))).scalar_one_or_none()
    if not r:
        raise HTTPException(status_code=404, detail="报告不存在")
    # 校验报告所属项目的访问权限
    proj = (await db.execute(select(ApiProject).where(ApiProject.id == r.project_id))).scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")

    _TZ = timezone(timedelta(hours=8))
    def _fmt(dt):
        if not dt: return "—"
        if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_TZ).strftime("%Y-%m-%d %H:%M:%S")

    rdict    = _report_dict(r)
    summary  = rdict.get("summary") or {}
    details  = rdict.get("details") or []
    title    = f"{r.project_name or '接口测试'} 报告"
    created  = _fmt(r.created_at)
    now      = __import__('datetime').datetime.now(_TZ).strftime("%Y-%m-%d %H:%M:%S")
    analysis = rdict.get("analysis", "")
    executor = rdict.get("created_by") or "—"

    # ── 公共 CSS ────────────────────────────────────────────────────────────
    common_css = """
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Arial,sans-serif;color:#1a1a1a;font-size:13px;line-height:1.6}
.cover{background:linear-gradient(135deg,#0f2027 0%,#203a43 50%,#2c5364 100%);color:#fff;padding:48px}
.cover h1{font-size:28px;font-weight:700;margin-bottom:6px}
.cover .sub{font-size:14px;opacity:.65;margin-bottom:24px}
.cover .meta{font-size:12px;opacity:.5;margin-top:16px}
.body{padding:32px 48px}
.section{margin-bottom:32px}
.section h2{font-size:17px;font-weight:700;padding-bottom:8px;border-bottom:2px solid #e8e8e8;margin-bottom:16px;color:#1a1a1a}
.stats{display:flex;gap:14px;margin-bottom:4px}
.stat{flex:1;background:#fafafa;border:1px solid #e8e8e8;border-radius:8px;padding:14px;text-align:center}
.stat .n{font-size:28px;font-weight:700}.stat .l{font-size:11px;color:#888;margin-top:2px}
table{width:100%;border-collapse:collapse}
th,td{padding:8px 10px;border:1px solid #e8e8e8;text-align:left;font-size:12px;vertical-align:top}
th{background:#f5f7fa;font-weight:600;color:#555}
tr:nth-child(even) td{background:#fafbff}
.method{display:inline-block;padding:1px 7px;border-radius:3px;font-size:11px;font-weight:700;background:#e6f4ff;color:#0958d9}
.kv-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:4px}
.kv-card{background:#fafafa;border:1px solid #e8e8e8;border-radius:8px;padding:14px;text-align:center}
.kv-card .kv-v{font-size:24px;font-weight:700;margin-bottom:4px}
.kv-card .kv-l{font-size:11px;color:#888}
.kv-grid-3{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-bottom:4px}
.badge-ok{display:inline-block;padding:2px 8px;border-radius:10px;font-size:11px;background:#f6ffed;color:#389e0d}
.badge-fail{display:inline-block;padding:2px 8px;border-radius:10px;font-size:11px;background:#fff1f0;color:#cf1322}
.footer{text-align:center;color:#bbb;font-size:11px;padding:20px 48px;border-top:1px solid #eee;margin-top:16px}
@media print{body{-webkit-print-color-adjust:exact;print-color-adjust:exact}}"""

    # ── AI 分析块（两种报告共用）────────────────────────────────────────────
    analysis_block = ""
    if analysis:
        analysis_html = _md_to_html(analysis)
        analysis_block = f"""
<div class="section" style="page-break-inside:avoid">
  <div style="display:flex;align-items:center;gap:10px;margin-bottom:16px;
              padding:10px 16px;border-radius:8px 8px 0 0;
              background:linear-gradient(90deg,#1d4ed8 0%,#3a7bd5 100%);color:#fff">
    <span style="font-size:18px">🤖</span>
    <span style="font-size:15px;font-weight:700;letter-spacing:.3px">AI 智能分析结论</span>
  </div>
  <div style="border:1px solid #c7d8f8;border-top:none;border-radius:0 0 8px 8px;
              padding:20px 24px;background:#f8fbff;line-height:1.75">
    {analysis_html}
  </div>
</div>"""

    # ════════════════════════════════════════════════════════════════════════
    # 压测报告
    # ════════════════════════════════════════════════════════════════════════
    if r.report_type == "load":
        total_req    = summary.get("total_requests", 0)
        passed_req   = summary.get("passed", 0)
        failed_req   = summary.get("failed", 0)
        success_rate = summary.get("success_rate", 0)
        avg_tps      = summary.get("avg_tps", 0)
        avg_ms       = summary.get("avg_ms", 0)
        min_ms       = summary.get("min_ms", 0)
        max_ms       = summary.get("max_ms", 0)
        p50_ms       = summary.get("p50_ms", 0)
        p95_ms       = summary.get("p95_ms", 0)
        p99_ms       = summary.get("p99_ms", 0)
        duration_s   = summary.get("duration_secs", 0)
        cfg          = summary.get("config") or {}
        concurrent   = cfg.get("concurrent_users", "—")
        duration_cfg = cfg.get("duration", "—")
        ramp_up      = cfg.get("ramp_up", "—")

        sr_color = "#52c41a" if success_rate >= 95 else ("#faad14" if success_rate >= 80 else "#ff4d4f")

        # 参与压测的用例列表
        case_rows = ""
        for i, c in enumerate(details, 1):
            case_rows += (
                f"<tr>"
                f"<td style='color:#aaa;text-align:center'>{i}</td>"
                f"<td style='font-weight:500'>{c.get('name', '-')}</td>"
                f"<td><span class='method'>{c.get('method','')}</span></td>"
                f"<td style='font-size:11px;color:#555;word-break:break-all'>{c.get('path','')}</td>"
                f"</tr>"
            )

        body_content = f"""
<div class="section">
  <h2>📊 压测概览</h2>
  <div class="kv-grid" style="margin-bottom:14px">
    <div class="kv-card"><div class="kv-v" style="color:#1890ff">{total_req}</div><div class="kv-l">总请求数</div></div>
    <div class="kv-card"><div class="kv-v" style="color:#52c41a">{passed_req}</div><div class="kv-l">成功</div></div>
    <div class="kv-card"><div class="kv-v" style="color:#ff4d4f">{failed_req}</div><div class="kv-l">失败</div></div>
    <div class="kv-card"><div class="kv-v" style="color:{sr_color}">{success_rate}%</div><div class="kv-l">成功率</div></div>
  </div>
</div>

<div class="section">
  <h2>⚡ 性能指标</h2>
  <div class="kv-grid" style="margin-bottom:14px">
    <div class="kv-card"><div class="kv-v" style="color:#722ed1">{avg_tps}</div><div class="kv-l">平均 TPS（请求/秒）</div></div>
    <div class="kv-card"><div class="kv-v" style="color:#1890ff">{avg_ms} ms</div><div class="kv-l">平均响应时间</div></div>
    <div class="kv-card"><div class="kv-v" style="color:#13c2c2">{p50_ms} ms</div><div class="kv-l">P50 响应时间</div></div>
    <div class="kv-card"><div class="kv-v" style="color:#faad14">{p95_ms} ms</div><div class="kv-l">P95 响应时间</div></div>
  </div>
  <div class="kv-grid-3">
    <div class="kv-card"><div class="kv-v" style="color:#ff4d4f">{p99_ms} ms</div><div class="kv-l">P99 响应时间</div></div>
    <div class="kv-card"><div class="kv-v" style="color:#52c41a">{min_ms} ms</div><div class="kv-l">最小响应时间</div></div>
    <div class="kv-card"><div class="kv-v" style="color:#ff7a45">{max_ms} ms</div><div class="kv-l">最大响应时间</div></div>
  </div>
</div>

<div class="section">
  <h2>⚙️ 压测配置</h2>
  <table style="width:auto;min-width:400px">
    <tbody>
      <tr><th style="width:140px">并发用户数</th><td>{concurrent}</td></tr>
      <tr><th>持续时长</th><td>{duration_cfg} 秒</td></tr>
      <tr><th>爬坡时长</th><td>{ramp_up} 秒</td></tr>
      <tr><th>实际执行时长</th><td>{duration_s} 秒</td></tr>
    </tbody>
  </table>
</div>

<div class="section">
  <h2>📋 参与压测用例（共 {len(details)} 条）</h2>
  <table>
    <thead><tr><th style="width:36px">#</th><th>用例名称</th><th style="width:60px">方法</th><th>路径</th></tr></thead>
    <tbody>{case_rows if case_rows else '<tr><td colspan="4" style="text-align:center;color:#aaa;padding:24px">无用例数据</td></tr>'}</tbody>
  </table>
</div>
{analysis_block}"""

        report_type_label = "接口压力测试报告"
        cover_sub = f"并发：{concurrent} 用户 &nbsp;·&nbsp; 时长：{duration_cfg}s &nbsp;·&nbsp; 成功率：<b style=\"color:{sr_color}\">{success_rate}%</b>"

    # ════════════════════════════════════════════════════════════════════════
    # 单元测试报告
    # ════════════════════════════════════════════════════════════════════════
    else:
        total     = rdict.get("total", 0)
        passed    = rdict.get("passed", 0)
        failed    = rdict.get("failed", 0)
        pass_rate = round(passed / total * 100, 1) if total else 0
        pr_color  = "#52c41a" if pass_rate >= 80 else "#ff4d4f"

        rows = ""
        for i, d in enumerate(details, 1):
            st  = d.get("status", "")
            sty = {"passed": "background:#f6ffed;color:#389e0d", "failed": "background:#fff1f0;color:#cf1322"}.get(st, "background:#fffbe6;color:#ad6800")
            lbl = {"passed": "✓ 通过", "failed": "✗ 失败"}.get(st, st)
            err = str(d.get("error") or d.get("error_message") or "—")[:300]
            url = (d.get("url") or "")[:100]
            rows += (
                f"<tr>"
                f"<td style='color:#aaa;text-align:center'>{i}</td>"
                f"<td style='font-weight:500'>{d.get('case_name','-')}</td>"
                f"<td><span class='method'>{d.get('method','')}</span></td>"
                f"<td style='font-size:11px;color:#555;word-break:break-all'>{url}</td>"
                f"<td style='text-align:center'>{d.get('status_code','—')}</td>"
                f"<td><span style='padding:2px 8px;border-radius:10px;font-size:11px;{sty}'>{lbl}</span></td>"
                f"<td style='text-align:right;color:#666'>{d.get('duration_ms',0)} ms</td>"
                f"<td style='font-size:11px;color:#888;word-break:break-all'>{err}</td>"
                f"</tr>"
            )

        body_content = f"""
<div class="section">
  <h2>📊 执行统计</h2>
  <div class="stats">
    <div class="stat"><div class="n" style="color:#1890ff">{total}</div><div class="l">总用例数</div></div>
    <div class="stat"><div class="n" style="color:#52c41a">{passed}</div><div class="l">通过</div></div>
    <div class="stat"><div class="n" style="color:#ff4d4f">{failed}</div><div class="l">失败</div></div>
    <div class="stat"><div class="n" style="color:{pr_color}">{pass_rate}%</div><div class="l">通过率</div></div>
  </div>
</div>
<div class="section">
  <h2>📋 用例详情</h2>
  <table>
    <thead><tr><th style="width:36px">#</th><th>用例名称</th><th style="width:60px">方法</th><th>请求 URL</th><th style="width:60px">状态码</th><th style="width:72px">结果</th><th style="width:72px">耗时</th><th>错误信息</th></tr></thead>
    <tbody>{rows if rows else '<tr><td colspan="8" style="text-align:center;color:#aaa;padding:24px">暂无执行数据</td></tr>'}</tbody>
  </table>
</div>
{analysis_block}"""

        report_type_label = "接口自动化测试报告"
        cover_sub = f"通过率：<b style=\"color:{'#52c41a' if pass_rate>=80 else '#ff4d4f'}\">{pass_rate}%</b>"

    # ── 最终拼 HTML ──────────────────────────────────────────────────────────
    html_str = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><title>{title}</title>
<style>{common_css}</style></head><body>
<div class="cover">
  <div style="font-size:11px;opacity:.4;margin-bottom:10px;letter-spacing:2px">API TEST REPORT</div>
  <h1>{title}</h1>
  <div class="sub">{report_type_label}</div>
  <div style="display:flex;gap:24px;font-size:13px;flex-wrap:wrap">
    <span>执行时间：{created}</span>
    <span>执行者：{executor}</span>
    <span>{cover_sub}</span>
  </div>
  <div class="meta">导出时间：{now}</div>
</div>
<div class="body">
{body_content}
</div>
<div class="footer">本报告由 AI 测试平台自动生成 · {now}</div>
</body></html>"""

    try:
        pdf_bytes = await html_to_pdf(html_str=html_str)
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))

    encoded = quote(f"{r.project_name or 'api_report'}_{report_id}.pdf", safe="")
    return Response(
        content=pdf_bytes, media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"},
    )


@router.delete("/api-test/reports/batch")
async def delete_api_reports_batch(
    ids: List[int],
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from sqlalchemy import delete as sql_del
    if not ids:
        raise HTTPException(status_code=400, detail="未提供报告ID")
    # 校验所有报告属于同一 workspace 且用户有权访问
    reports = (await db.execute(select(ApiTestReport).where(ApiTestReport.id.in_(ids)))).scalars().all()
    if not reports:
        raise HTTPException(status_code=404, detail="未找到指定报告")
    project_ids = set(r.project_id for r in reports)
    if len(project_ids) > 1:
        raise HTTPException(status_code=400, detail="只能批量删除同一项目的报告")
    proj_id = project_ids.pop()
    proj = (await db.execute(select(ApiProject).where(ApiProject.id == proj_id))).scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    await db.execute(sql_del(ApiTestReport).where(ApiTestReport.id.in_(ids)))
    await db.commit()
    return {"message": f"已删除 {len(ids)} 条报告"}


@router.delete("/api-test/reports/{report_id}")
async def delete_api_report(report_id: int, db: AsyncSession = Depends(get_db),
                           current_user: User = Depends(get_current_user)):
    from sqlalchemy import delete as sql_del
    result = await db.execute(select(ApiTestReport).where(ApiTestReport.id == report_id))
    report = result.scalar_one_or_none()
    if not report:
        raise HTTPException(status_code=404, detail="报告不存在")
    # 校验报告所属项目的访问权限
    proj = (await db.execute(select(ApiProject).where(ApiProject.id == report.project_id))).scalar_one_or_none()
    if not proj:
        raise HTTPException(status_code=404, detail="项目不存在")
    await check_access(db, proj, current_user, "接口项目")
    await db.execute(sql_del(ApiTestReport).where(ApiTestReport.id == report_id))
    await db.commit()
    return {"message": "已删除"}


