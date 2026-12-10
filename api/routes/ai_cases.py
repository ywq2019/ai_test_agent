"""
AI 文档驱动用例生成路由
  - /ai-cases/*  含 CRUD、diff-check、incremental-update、coverage
"""
import shutil

from fastapi import APIRouter, HTTPException, Depends, BackgroundTasks, Request, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import List, Dict, Any, Optional, Tuple
from pathlib import Path
from api.limiter import limiter
from api.auth import get_current_user, owner_filter, check_owner, workspace_filter, workspace_filter_members, check_workspace_member, check_access
from loguru import logger

from tools.database import get_db, AICaseFile, User
from api.websocket_manager import ws_manager
from api.schemas import (
    AICaseGenerateRequest, AICaseFileResponse,
    DiffCheckRequest, IncrementalUpdateRequest,
)

router = APIRouter()

# ── 需求追踪并发控制：(record_id, username) 粒度，支持多用户并发 ─────────────
import asyncio as _trac_asyncio
_trac_running: dict[tuple, str] = {}   # (record_id, username) → 'extract' | 'map'
_trac_lock = _trac_asyncio.Lock()


# ── 公共响应构建 ──────────────────────────────────────────────────────────────

import re as _re_step
_step_prefix = _re_step.compile(r'^\s*\d+\.\s*')


def _clean_steps(modules):
    cleaned = []
    for mod in (modules or []):
        mod = dict(mod)
        cases = []
        for case in mod.get("cases", []):
            case = dict(case)
            steps = case.get("steps", [])
            if isinstance(steps, list):
                case["steps"] = [_step_prefix.sub('', str(s)) for s in steps]
            cases.append(case)
        mod["cases"] = cases
        cleaned.append(mod)
    return cleaned


def _ai_case_response(record) -> AICaseFileResponse:
    _cd = record.cases_data or {}
    modules = _clean_steps(_cd.get("modules", []))
    return AICaseFileResponse(
        id=record.id,
        task_name=record.task_name,
        case_count=record.case_count,
        has_md=bool(record.md_path),
        has_xmind=bool(record.xmind_path),
        has_xlsx=bool(getattr(record, "xlsx_path", None)),
        modules=modules,
        created_at=record.created_at.isoformat() if record.created_at else "",
        doc_hash=record.doc_hash,
        parent_id=record.parent_id,
        diff_summary=record.diff_summary,
        record_status=getattr(record, "record_status", "active") or "active",
        gen_status=getattr(record, "gen_status", "done") or "done",
        gen_progress=getattr(record, "gen_progress", 0) or 0,
        gen_mode=_cd.get("gen_mode", "cases") or "cases",
    )


# ── Excel 文件生成工具函数 ────────────────────────────────────────────────────

def _generate_excel_file(cases_data: dict, task_name: str, output_dir: str = None) -> str:
    """从 cases_data 生成 Excel 文件，保存到磁盘，返回文件路径。"""
    import os
    from datetime import datetime
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    if output_dir is None:
        output_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "ai_cases", "output")
        os.makedirs(output_dir, exist_ok=True)

    modules = (cases_data or {}).get("modules", [])

    rows = []
    for mod in modules:
        mod_name = mod.get("name", "通用")
        for case in mod.get("cases", []):
            if case.get("status") == "deprecated":
                continue
            steps = case.get("steps", [])
            steps_text = "\n".join(
                f"{i+1}. {s}" for i, s in enumerate(steps)
            ) if isinstance(steps, list) else str(steps)
            rows.append({
                "用例编号":   case.get("id", ""),
                "所属模块":   mod_name,
                "用例名称":   case.get("name", ""),
                "优先级":     case.get("priority", "P1"),
                "用例类型":   case.get("type", "功能测试"),
                "测试方法":   case.get("test_method", ""),
                "前置条件":   case.get("preconditions", ""),
                "测试步骤":   steps_text,
                "预期结果":   case.get("expected", ""),
                "测试结果":   "",
                "备注":       "",
            })

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "测试用例"

    HEADERS = ["用例编号", "所属模块", "用例名称", "优先级", "用例类型",
               "测试方法", "前置条件", "测试步骤", "预期结果", "测试结果", "备注"]

    from openpyxl.styles import Color as _Color
    HEADER_BG   = "FF1D4ED8"
    HEADER_FONT = Font(name="微软雅黑", bold=True, color=_Color(rgb="FFFFFFFF"), size=11)
    CELL_FONT   = Font(name="微软雅黑", size=10)
    ALT_BG      = PatternFill("solid", fgColor=_Color(rgb="FFEEF2FF"))
    RESULT_BG   = PatternFill("solid", fgColor=_Color(rgb="FFFFF9E6"))
    NOTE_BG     = PatternFill("solid", fgColor=_Color(rgb="FFF0FDF4"))

    PRIORITY_COLOR = {
        "P0": ("FFFF4D4F", "FFFFFFFF"),
        "P1": ("FFFA8C16", "FFFFFFFF"),
        "P2": ("FF52C41A", "FFFFFFFF"),
    }

    thin = Side(style="thin", color="FFC7D2FE")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    wrap   = Alignment(horizontal="left",   vertical="center", wrap_text=True)

    ws.append(HEADERS)
    for col_idx, header in enumerate(HEADERS, 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.value = header
        cell.font = HEADER_FONT
        cell.fill = PatternFill("solid", fgColor=_Color(rgb=HEADER_BG))
        cell.alignment = center
        cell.border = border
    ws.row_dimensions[1].height = 28

    for row_idx, data in enumerate(rows, 2):
        is_alt = (row_idx % 2 == 0)
        for col_idx, key in enumerate(HEADERS, 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            cell.value = data[key]
            cell.font = CELL_FONT
            cell.border = border
            if key == "优先级":
                pval = data[key]
                if pval in PRIORITY_COLOR:
                    bg, fg = PRIORITY_COLOR[pval]
                    cell.fill = PatternFill("solid", fgColor=_Color(rgb=bg))
                    cell.font = Font(name="微软雅黑", bold=True, color=_Color(rgb=fg), size=10)
                cell.alignment = center
            elif key == "测试结果":
                cell.fill = RESULT_BG
                cell.alignment = center
            elif key == "备注":
                cell.fill = NOTE_BG
                cell.alignment = wrap
            elif key in ("用例编号", "所属模块", "用例类型", "测试方法"):
                cell.alignment = center
                if is_alt:
                    cell.fill = ALT_BG
            else:
                cell.alignment = wrap
                if is_alt:
                    cell.fill = ALT_BG
        step_lines = data["测试步骤"].count("\n") + 1
        ws.row_dimensions[row_idx].height = max(20, min(step_lines * 16, 120))

    result_col_letter = get_column_letter(HEADERS.index("测试结果") + 1)
    data_end_row = max(len(rows) + 1, 2)
    result_range = f"{result_col_letter}2:{result_col_letter}{data_end_row}"
    dv = DataValidation(
        type="list",
        formula1='"Pass,Fail,NT,NA,Block"',
        allow_blank=True,
        showDropDown=False,
        showErrorMessage=True,
        errorTitle="输入无效",
        error="请从下拉列表中选择：Pass / Fail / NT / NA / Block",
    )
    dv.sqref = result_range
    ws.add_data_validation(dv)

    last_col_letter = get_column_letter(len(HEADERS))
    ws.auto_filter.ref = f"A1:{last_col_letter}1"
    ws.freeze_panes = "A2"

    COL_WIDTHS = {
        "用例编号": 12, "所属模块": 14, "用例名称": 30, "优先级": 8,
        "用例类型": 12, "测试方法": 14, "前置条件": 22, "测试步骤": 45,
        "预期结果": 35, "测试结果": 12, "备注": 20,
    }
    for col_idx, header in enumerate(HEADERS, 1):
        ws.column_dimensions[get_column_letter(col_idx)].width = COL_WIDTHS.get(header, 14)

    # 说明 Sheet
    ws_legend = wb.create_sheet(title="测试结果说明")
    legend_items = [
        ("Pass",  "FFFFFFFF", "FF389E0D", "通过"),
        ("Fail",  "FFFFFFFF", "FFF5222D", "失败"),
        ("NT",    "FFFFFFFF", "FFD48806", "未测试"),
        ("NA",    "FFFFFFFF", "FF8C8C8C", "不适用"),
        ("Block", "FFFFFFFF", "FFD46B08", "阻塞"),
    ]
    ws_legend.merge_cells("A1:C1")
    title_cell = ws_legend["A1"]
    title_cell.value = "测试结果颜色说明"
    title_cell.font = Font(name="微软雅黑", bold=True, size=13, color=_Color(rgb="FFFFFFFF"))
    title_cell.fill = PatternFill("solid", fgColor=_Color(rgb="FF1D4ED8"))
    title_cell.alignment = Alignment(horizontal="center", vertical="center")
    ws_legend.row_dimensions[1].height = 30
    for ci, h in enumerate(["结果值", "含义", "颜色预览"], 1):
        c = ws_legend.cell(row=2, column=ci)
        c.value = h
        c.font = Font(name="微软雅黑", bold=True, size=10, color=_Color(rgb="FF333333"))
        c.fill = PatternFill("solid", fgColor=_Color(rgb="FFE8EFFE"))
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = border
    ws_legend.row_dimensions[2].height = 22
    for ri, (val, bg, fg, meaning) in enumerate(legend_items, 3):
        c_val = ws_legend.cell(row=ri, column=1, value=val)
        c_val.font = Font(name="微软雅黑", bold=True, size=13, color=_Color(rgb=fg))
        c_val.fill = PatternFill("solid", fgColor=_Color(rgb=bg))
        c_val.alignment = Alignment(horizontal="center", vertical="center")
        c_val.border = border
        c_mean = ws_legend.cell(row=ri, column=2, value=meaning)
        c_mean.font = Font(name="微软雅黑", size=10)
        c_mean.alignment = Alignment(horizontal="center", vertical="center")
        c_mean.border = border
        c_preview = ws_legend.cell(row=ri, column=3, value="")
        c_preview.fill = PatternFill("solid", fgColor=_Color(rgb=bg))
        c_preview.border = border
        ws_legend.row_dimensions[ri].height = 28
    ws_legend.column_dimensions["A"].width = 12
    ws_legend.column_dimensions["B"].width = 12
    ws_legend.column_dimensions["C"].width = 18

    ts = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
    safe_name = task_name.replace("/", "_").replace("\\", "_").replace(":", "_")
    filepath = os.path.join(output_dir, f"cases_{safe_name}_{ts}.xlsx")
    wb.save(filepath)
    logger.info(f"Excel 文件已生成: {filepath}")
    return filepath


# ── 生成任务取消 ─────────────────────────────────────────────────────
# 生成任务可能跑在 ARQ worker（独立进程），进程内的内存标记传不过去，
# 所以取消信号统一走数据库 gen_status：cancel 接口写 cancelling，
# 生成侧按阶段 / 每个模块开跑前查库命中后协作式停下，已完成的部分照常入库。

_CANCEL_POLL_SECS = 5.0   # 探针查库节流：模块生成动辄十几秒，5s 粒度足够及时


def _resolve_cancel(gen_status: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """取消状态机：返回 (要写入的新状态, 错误信息)，两者必有一个为 None。

    只有 generating 能取消；cancelling 幂等返回 None/None（重复点不报错）；
    其余状态给出用户能看懂的理由。抽成纯函数便于离线测试穷举。
    """
    status = gen_status or "done"
    if status == "cancelling":
        return None, None
    if status != "generating":
        return None, f"当前状态「{status}」无法取消，只有生成中的任务可以取消"
    return "cancelling", None


# ── 后台生成任务 ──────────────────────────────────────────────────────────────

async def _do_generate_bg(
    record_id: int,
    task_name: str,
    document_path: Optional[str],
    content: Optional[str],
    formats: List[str],
    images: Optional[List[str]] = None,
    auto_coverage_check: bool = True,
    scope_instruction: Optional[str] = None,
    gen_mode: str = "cases",
) -> None:
    """AI 用例后台生成任务：生成完成后写库并通过 WebSocket 推送结果。

    images 为需求图片路径列表（上传批次内文件或随需求文件夹自动收集）。
    取消：通过 cancel 接口把 gen_status 写成 cancelling，本函数里的探针
    查到后让生成器在阶段边界停下，已生成的模块照常入库（gen_status=cancelled）。
    """
    import time as _time
    from tools.database import async_session_maker
    from skills.ai_case_generator import ai_case_generator, release_generate_slot

    async with async_session_maker() as bg_db:
        res = await bg_db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
        record = res.scalar_one_or_none()
        if not record:
            logger.error(f"_do_generate_bg: record_id={record_id} 不存在，任务中止")
            await release_generate_slot()
            return

        async def _progress(pct: int, stage: str):
            # 同步写库，前端重连后可从 GET /ai-cases/{id} 拿到当前进度
            try:
                record.gen_progress = pct
                await bg_db.commit()
            except Exception:
                pass  # 进度写库失败不阻断主流程
            await ws_manager.broadcast(
                {"type": "ai_gen_progress", "percent": pct, "stage": stage},
                client_id="ai_gen",
            )

        # 取消探针：用独立会话查库，不碰 bg_db（避免与生成主流程的事务互干）。
        # 命中一次后就短路；查库失败一律当作“没取消”，不能因探针异常把任务搞挂。
        _cancel_state = {"flag": False, "checked_at": 0.0}

        async def _cancel_check() -> bool:
            if _cancel_state["flag"]:
                return True
            now = _time.monotonic()
            if now - _cancel_state["checked_at"] < _CANCEL_POLL_SECS:
                return False
            _cancel_state["checked_at"] = now
            try:
                async with async_session_maker() as probe_db:
                    _r = await probe_db.execute(
                        select(AICaseFile.gen_status).where(AICaseFile.id == record_id)
                    )
                    if _r.scalar_one_or_none() == "cancelling":
                        _cancel_state["flag"] = True
                        return True
            except Exception as _ce:
                logger.warning(f"取消状态查询失败（忽略，继续生成）: {_ce}")
            return False

        try:
            result = await ai_case_generator.generate(
                task_name=task_name,
                document_path=document_path,
                content=content,
                formats=formats,
                progress_cb=_progress,
                rag_source_id=record_id,
                images=images,
                auto_coverage_check=auto_coverage_check,
                scope_instruction=scope_instruction,
                gen_mode=gen_mode,
                cancel_check=_cancel_check,
            )
            # 取消与完成共用同一套入库逻辑：已生成的模块 / 文件 / Excel 都保留，
            # 区别只在 gen_status（done / cancelled）与推送的事件类型。
            cancelled = bool(result.get("cancelled"))
            record.case_count  = result.get("case_count", 0)
            record.md_path     = result["files"].get("md")
            record.xmind_path  = result["files"].get("xmind")
            record.cases_data  = result.get("cases_data")
            record.doc_hash    = result.get("doc_hash")
            record.doc_content = result.get("doc_content")
            record.gen_status  = "cancelled" if cancelled else "done"

            # Excel 格式：生成时勾选则产出 Excel 文件（测试点模式不产 Excel）
            if "excel" in (formats or []) and gen_mode != "points":
                try:
                    record.xlsx_path = _generate_excel_file(
                        cases_data=result.get("cases_data") or {},
                        task_name=task_name,
                    )
                except Exception as _xe:
                    logger.warning(f"Excel 生成失败（非致命）: {_xe}")

            await bg_db.commit()
            await bg_db.refresh(record)
            if cancelled:
                await ws_manager.broadcast(
                    {"type": "ai_gen_cancelled", "record_id": record_id,
                     "case_count": record.case_count, "task_name": task_name,
                     "note": result.get("cancel_note") or ""},
                    client_id="ai_gen",
                )
                logger.warning(
                    f"AI 用例生成已取消，保留已生成部分: record_id={record_id}，"
                    f"{record.case_count} 条"
                )
                return
            await ws_manager.broadcast(
                {"type": "ai_gen_done", "record_id": record_id,
                 "case_count": record.case_count, "task_name": task_name,
                 "image_note": result.get("image_note") or "",
                 "skipped_files": result.get("skipped_files") or []},
                client_id="ai_gen",
            )
            logger.info(f"AI 用例后台生成完成: record_id={record_id}，{record.case_count} 条")
        except Exception as e:
            # 取消中抛异常（如已飞出的 LLM 调用超时）：不能把 cancelled 覆写成 failed，
            # 否则用户明明点了取消却看到“生成失败”。
            if _cancel_state["flag"]:
                record.gen_status = "cancelled"
                await bg_db.commit()
                logger.warning(
                    f"AI 用例生成取消过程中出错，已标记为已取消: record_id={record_id}, err={e!r}"
                )
                await ws_manager.broadcast(
                    {"type": "ai_gen_cancelled", "record_id": record_id,
                     "case_count": record.case_count or 0, "task_name": task_name,
                     "note": "已取消（停止时未得到新的用例）"},
                    client_id="ai_gen",
                )
                return
            record.gen_status = "failed"
            await bg_db.commit()
            logger.exception("AI 用例后台生成失败: record_id={}, err={}", record_id, repr(e))
            await ws_manager.broadcast(
                {"type": "ai_gen_progress", "percent": 0,
                 "stage": f"生成失败: {type(e).__name__}: {e}", "error": True},
                client_id="ai_gen",
            )
        finally:
            await release_generate_slot()


# ── 生成 / 列表 / 详情 / 下载 ─────────────────────────────────────────────────

@router.post("/ai-cases/generate", response_model=AICaseFileResponse)
@limiter.limit("5/minute")
async def generate_ai_cases(
    request: Request,
    body: AICaseGenerateRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from skills.ai_case_generator import acquire_generate_slot, get_active_generate_count, _MAX_ACTIVE_GENERATE
    if not body.document_path and not body.content and not body.image_paths:
        raise HTTPException(status_code=400, detail="请提供文档路径、需求文本或需求图片")
    # 校验工作空间成员身份
    if body.workspace_id:
        await check_workspace_member(db, body.workspace_id, current_user, "生成AI用例")
    # 并发任务上限检查
    if not await acquire_generate_slot():
        raise HTTPException(
            status_code=429,
            detail=f"当前已有 {get_active_generate_count()} 个生成任务进行中（上限 {_MAX_ACTIVE_GENERATE}），请稍后再试"
        )
    placeholder = AICaseFile(
        task_name=body.task_name, case_count=0, cases_data=None, gen_status="generating",
        created_by=current_user.username,
        project_id=body.workspace_id,
    )
    db.add(placeholder)
    await db.commit()
    await db.refresh(placeholder)

    # 优先走 ARQ（Redis 已配置且连接正常），否则降级为 BackgroundTasks
    from worker.arq_worker import get_arq_pool, task_generate_ai_cases
    arq_pool = get_arq_pool()
    if arq_pool:
        await arq_pool.enqueue_job(
            task_generate_ai_cases.__name__,
            record_id=placeholder.id, task_name=body.task_name,
            document_path=body.document_path, content=body.content, formats=body.formats,
            images=body.image_paths, auto_coverage_check=body.auto_coverage_check,
            scope_instruction=body.scope_instruction, gen_mode=body.gen_mode,
        )
        logger.info(f"[ARQ] AI 用例生成任务已入队: record_id={placeholder.id}")
    else:
        background_tasks.add_task(
            _do_generate_bg,
            record_id=placeholder.id, task_name=body.task_name,
            document_path=body.document_path, content=body.content, formats=body.formats,
            images=body.image_paths, auto_coverage_check=body.auto_coverage_check,
            scope_instruction=body.scope_instruction, gen_mode=body.gen_mode,
        )

    return _ai_case_response(placeholder)


@router.post("/ai-cases/{record_id}/cancel", response_model=AICaseFileResponse)
async def cancel_ai_case_generation(
    record_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """请求取消正在生成的 AI 用例任务。

    协作式取消：接口只把 gen_status 置为 cancelling 并立即返回，
    生成侧在阶段边界与「每个模块开跑前」查到后停下，已经飞出去的
    LLM 调用等它自然返回（强行打断会留下半截 JSON）。已生成的模块与
    导出文件照常保留入库，最终状态置 cancelled。因此本接口返回后任务
    并不会立刻停，前端需等 ai_gen_cancelled 推送或轮询 gen_status。
    """
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")

    new_status, err = _resolve_cancel(record.gen_status)
    if err:
        raise HTTPException(status_code=409, detail=err)
    if new_status is None:
        # 已经在取消中：幂等返回，重复点击不报错
        return _ai_case_response(record)

    record.gen_status = new_status
    await db.commit()
    await db.refresh(record)
    logger.info(f"用户 {current_user.username} 请求取消 AI 用例生成: record_id={record_id}")
    # 进度条不抬到 100：任务还没真的停，抬满会和“取消中”文案矛盾
    await ws_manager.broadcast(
        {"type": "ai_gen_progress",
         "percent": getattr(record, "gen_progress", 0) or 0,
         "stage": "已收到取消请求，正在等当前模块跑完后停止...",
         "cancelling": True},
        client_id="ai_gen",
    )
    return _ai_case_response(record)


@router.get("/ai-cases", response_model=List[AICaseFileResponse])
async def list_ai_cases(workspace_id: int = None, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    stmt = select(AICaseFile).order_by(AICaseFile.created_at.desc())
    stmt = stmt.where(AICaseFile.record_status == "active")
    f = await workspace_filter_members(db, AICaseFile, workspace_id, current_user)
    if f is not None:
        stmt = stmt.where(f)
    result = await db.execute(stmt)
    return [_ai_case_response(r) for r in result.scalars().all()]


# ── 用例生成技能（方法论注入）可观测与启停 ────────────────────────────────────
# 注意：以下两个路径必须注册在 /ai-cases/{record_id} 之前，否则会被动态路由吃掉。

_STAGE_LABELS = {
    "module_extraction": "需求 → 功能模块拆解",
    "case_generation": "单模块 → 用例设计",
}


@router.get("/ai-cases/generation-skills")
async def get_generation_skills():
    """返回作用于 AI 用例生成的技能及其生效状态。

    skills[].active 表示方法论确实会进入提示词（启用 + stage 合法 + 有内容），
    applied 给出各阶段当前生效的技能名，供用户确认「菜单看到 = 生成用到」。
    """
    from skills.case_skill_bridge import (
        APPLIES_TO, STAGES, applied_summary, list_generation_skills,
    )
    return {
        "skills": list_generation_skills(APPLIES_TO),
        "applied": applied_summary(STAGES),
        "stages": [{"key": s, "label": _STAGE_LABELS.get(s, s)} for s in STAGES],
    }


@router.put("/ai-cases/generation-skills/{skill_name}")
async def set_generation_skill_enabled(skill_name: str, data: dict,
                                       current_user: User = Depends(get_current_user)):
    """启用/禁用某个用例生成技能：写回 skills/<技能>/metadata.yaml，服务端全局生效。

    只接受声明了 applies_to=ai_case_generation 的技能，其余返回 404。
    """
    from skills.case_skill_bridge import (
        APPLIES_TO, STAGES, applied_summary, list_generation_skills, set_skill_enabled,
    )
    enabled = bool((data or {}).get("enabled", True))
    try:
        item = set_skill_enabled(skill_name, enabled, APPLIES_TO)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"写入技能启用状态失败 {skill_name}: {type(e).__name__}: {e}")
        raise HTTPException(status_code=500, detail="启用状态写入失败，请稍后重试")
    logger.info(
        f"用户 {current_user.username} 将生成技能「{item.get('name')}」设为"
        f"{'启用' if enabled else '禁用'}"
    )
    return {
        "message": f"技能「{item.get('name')}」已{'启用' if enabled else '禁用'}",
        "skill": item,
        "skills": list_generation_skills(APPLIES_TO),
        "applied": applied_summary(STAGES),
    }


@router.get("/ai-cases/{record_id}", response_model=AICaseFileResponse)
async def get_ai_case(record_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")
    return _ai_case_response(record)


@router.get("/ai-cases/{record_id}/download")
async def download_ai_case(record_id: int, format: str = "md", db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(get_current_user)):
    from fastapi.responses import FileResponse
    from urllib.parse import quote
    from datetime import datetime
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")
    if format == "md":
        file_path, media_type, ext = record.md_path, "text/markdown", ".md"
    elif format == "xmind":
        file_path, media_type, ext = record.xmind_path, "application/octet-stream", ".xmind"
    elif format == "xlsx":
        file_path = getattr(record, "xlsx_path", None)
        media_type, ext = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"
    else:
        raise HTTPException(status_code=400, detail="不支持的格式，请使用 md、xmind 或 xlsx")
    if not file_path:
        raise HTTPException(status_code=404, detail=f"该记录未生成 {format} 文件")

    # 解析路径
    p = Path(file_path)
    if not p.is_absolute():
        p = Path(__file__).parent.parent.parent / file_path

    # XMind 旧布局缓存自愈：升级前的「单链横铺」包不带思维导图布局属性，
    # 下载时识别出来就从 cases_data 重生成，历史记录也能拿到分支树新布局
    stale_xmind = False
    if format == "xmind" and p.exists():
        try:
            import zipfile
            with zipfile.ZipFile(p) as zf:
                stale_xmind = b"org.xmind.ui.map.unbalanced" not in zf.read("content.xml")
        except Exception:
            stale_xmind = True   # 包损坏视同缺失，走重生成
    _can_regen = bool((record.cases_data or {}).get("modules"))

    # 文件不存在（或旧布局且可重生成）时，从 cases_data 重新生成
    if not p.exists() or (stale_xmind and _can_regen):
        cases_data = record.cases_data
        if not cases_data or not cases_data.get("modules"):
            raise HTTPException(status_code=404, detail="文件已丢失且无法重新生成（用例数据为空）")
        try:
            from skills.ai_case_generator import ai_case_generator
            ts = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
            if format == "md":
                from skills.ai_case_generator import ai_case_generator
                p = await ai_case_generator._save_markdown(cases_data, record.task_name, ts)
                record.md_path = str(p)
            elif format == "xmind":
                from skills.ai_case_generator import ai_case_generator
                p = await ai_case_generator._save_xmind(cases_data, record.task_name, ts)
                record.xmind_path = str(p)
            else:
                p = Path(_generate_excel_file(cases_data=cases_data, task_name=record.task_name))
                record.xlsx_path = str(p)
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(record, f"{'md' if format == 'md' else 'xmind' if format == 'xmind' else 'xlsx'}_path")
            await db.commit()
            logger.info(f"下载时文件不存在，已重新生成: record_id={record_id}, format={format}, path={p}")
        except Exception as e:
            logger.error(f"重新生成下载文件失败: record_id={record_id}, err={e}")
            raise HTTPException(status_code=500, detail="文件已丢失，重新生成失败，请联系管理员")

    encoded = quote(record.task_name.replace("/", "_") + ext, safe="")
    return FileResponse(path=str(p), media_type=media_type,
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"})


@router.get("/ai-cases/{record_id}/export-excel")
async def export_ai_case_excel(
    record_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """将 AI 用例导出为 Excel，含完整用例字段 + 测试结果下拉列 + 备注列。"""
    from fastapi.responses import Response
    from urllib.parse import quote
    import io, openpyxl
    from openpyxl.styles import (
        Font, PatternFill, Alignment, Border, Side, GradientFill
    )
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")

    cases_data = record.cases_data or {}
    modules = cases_data.get("modules", [])

    # ── 收集所有有效用例（排除废弃）────────────────────────────────────────────
    rows = []
    for mod in modules:
        mod_name = mod.get("name", "通用")
        for case in mod.get("cases", []):
            if case.get("status") == "deprecated":
                continue
            steps = case.get("steps", [])
            steps_text = "\n".join(
                f"{i+1}. {s}" for i, s in enumerate(steps)
            ) if isinstance(steps, list) else str(steps)
            rows.append({
                "用例编号":   case.get("id", ""),
                "所属模块":   mod_name,
                "用例名称":   case.get("name", ""),
                "优先级":     case.get("priority", "P1"),
                "用例类型":   case.get("type", "功能测试"),
                "测试方法":   case.get("test_method", ""),
                "前置条件":   case.get("preconditions", ""),
                "测试步骤":   steps_text,
                "预期结果":   case.get("expected", ""),
                "测试结果":   "",   # 下拉列：Pass / Fail / NT / Block / NA
                "备注":       "",
            })

    # ── 创建工作簿 ──────────────────────────────────────────────────────────────
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "测试用例"

    HEADERS = ["用例编号", "所属模块", "用例名称", "优先级", "用例类型",
               "测试方法", "前置条件", "测试步骤", "预期结果", "测试结果", "备注"]

    # ── 颜色和样式定义（颜色统一用 FFRRGGBB，避免 openpyxl 补 00 导致透明）────
    from openpyxl.styles import Color as _Color
    HEADER_BG   = "FF1D4ED8"   # 深蓝
    HEADER_FONT = Font(name="微软雅黑", bold=True, color=_Color(rgb="FFFFFFFF"), size=11)
    CELL_FONT   = Font(name="微软雅黑", size=10)
    ALT_BG      = PatternFill("solid", fgColor=_Color(rgb="FFEEF2FF"))   # 隔行浅蓝
    RESULT_BG   = PatternFill("solid", fgColor=_Color(rgb="FFFFF9E6"))   # 测试结果列淡黄
    NOTE_BG     = PatternFill("solid", fgColor=_Color(rgb="FFF0FDF4"))   # 备注列淡绿

    # 优先级色标（ARGB）
    PRIORITY_COLOR = {
        "P0": ("FFFF4D4F", "FFFFFFFF"),  # 红底白字
        "P1": ("FFFA8C16", "FFFFFFFF"),  # 橙底白字
        "P2": ("FF52C41A", "FFFFFFFF"),  # 绿底白字
    }

    thin = Side(style="thin", color="FFC7D2FE")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    wrap   = Alignment(horizontal="left",   vertical="center", wrap_text=True)

    # ── 写表头 ──────────────────────────────────────────────────────────────────
    ws.append(HEADERS)
    for col_idx, header in enumerate(HEADERS, 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.value = header
        cell.font = HEADER_FONT
        cell.fill = PatternFill("solid", fgColor=_Color(rgb=HEADER_BG))
        cell.alignment = center
        cell.border = border
    ws.row_dimensions[1].height = 28

    # ── 写数据行（从第2行开始）───────────────────────────────────────────────
    for row_idx, data in enumerate(rows, 2):
        is_alt = (row_idx % 2 == 0)
        for col_idx, key in enumerate(HEADERS, 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            cell.value = data[key]
            cell.font = CELL_FONT
            cell.border = border

            # 优先级列特殊着色
            if key == "优先级":
                pval = data[key]
                if pval in PRIORITY_COLOR:
                    bg, fg = PRIORITY_COLOR[pval]
                    cell.fill = PatternFill("solid", fgColor=_Color(rgb=bg))
                    cell.font = Font(name="微软雅黑", bold=True, color=_Color(rgb=fg), size=10)
                cell.alignment = center
            elif key == "测试结果":
                cell.fill = RESULT_BG
                cell.alignment = center
            elif key == "备注":
                cell.fill = NOTE_BG
                cell.alignment = wrap
            elif key in ("用例编号", "所属模块", "用例类型", "测试方法"):
                cell.alignment = center
                if is_alt:
                    cell.fill = ALT_BG
            else:
                cell.alignment = wrap
                if is_alt:
                    cell.fill = ALT_BG

        # 自动行高：按步骤行数估算
        step_lines = data["测试步骤"].count("\n") + 1
        ws.row_dimensions[row_idx].height = max(20, min(step_lines * 16, 120))

    # ── 测试结果列下拉验证（Pass / Fail / NT / NA / Block 五项）─────────────────
    result_col_letter = get_column_letter(HEADERS.index("测试结果") + 1)
    data_end_row = max(len(rows) + 1, 2)
    result_range = f"{result_col_letter}2:{result_col_letter}{data_end_row}"
    dv = DataValidation(
        type="list",
        formula1='"Pass,Fail,NT,NA,Block"',
        allow_blank=True,
        showDropDown=False,
        showErrorMessage=True,
        errorTitle="输入无效",
        error="请从下拉列表中选择：Pass / Fail / NT / NA / Block",
    )
    dv.sqref = result_range
    ws.add_data_validation(dv)

    # ── 测试结果单元格按值条件格式着色 ────────────────────────────────────────
    # 颜色统一用 FFRRGGBB，深背景+白字，醒目易读
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.styles import PatternFill as _PF, Font as _Ft, Color as _Color

    RESULT_STYLES = {
        "Pass":  {"bg": "FFFFFFFF", "fg": "FF389E0D"},   # 白底绿字
        "Fail":  {"bg": "FFFFFFFF", "fg": "FFF5222D"},   # 白底红字
        "NT":    {"bg": "FFFFFFFF", "fg": "FFD48806"},   # 白底黄字
        "NA":    {"bg": "FFFFFFFF", "fg": "FF8C8C8C"},   # 白底灰字
        "Block": {"bg": "FFFFFFFF", "fg": "FFD46B08"},   # 白底橙字
    }
    for val, style in RESULT_STYLES.items():
        fill = _PF("solid", fgColor=_Color(rgb=style["bg"]))
        font = _Ft(name="微软雅黑", bold=True, color=_Color(rgb=style["fg"]), size=13)
        rule = CellIsRule(
            operator="equal",
            formula=[f'"{val}"'],
            fill=fill,
            font=font,
        )
        ws.conditional_formatting.add(result_range, rule)

    # ── 自动筛选（AutoFilter）覆盖全部列 ──────────────────────────────────────
    last_col_letter = get_column_letter(len(HEADERS))
    ws.auto_filter.ref = f"A1:{last_col_letter}1"

    # ── 冻结首行 ────────────────────────────────────────────────────────────────
    ws.freeze_panes = "A2"

    # ── 列宽 ────────────────────────────────────────────────────────────────────
    COL_WIDTHS = {
        "用例编号": 12, "所属模块": 14, "用例名称": 30, "优先级": 8,
        "用例类型": 12, "测试方法": 14, "前置条件": 22, "测试步骤": 45,
        "预期结果": 35, "测试结果": 12, "备注": 20,
    }
    for col_idx, header in enumerate(HEADERS, 1):
        ws.column_dimensions[get_column_letter(col_idx)].width = COL_WIDTHS.get(header, 14)

    # ── 说明 Sheet：测试结果颜色图例（静态着色，让用户一眼看清颜色对应关系）────
    ws_legend = wb.create_sheet(title="测试结果说明")
    legend_items = [
        ("Pass",  "FFFFFFFF", "FF389E0D", "通过"),
        ("Fail",  "FFFFFFFF", "FFF5222D", "失败"),
        ("NT",    "FFFFFFFF", "FFD48806", "未测试"),
        ("NA",    "FFFFFFFF", "FF8C8C8C", "不适用"),
        ("Block", "FFFFFFFF", "FFD46B08", "阻塞"),
    ]
    # 标题行
    ws_legend.merge_cells("A1:C1")
    title_cell = ws_legend["A1"]
    title_cell.value = "测试结果颜色说明"
    title_cell.font = Font(name="微软雅黑", bold=True, size=13, color=_Color(rgb="FFFFFFFF"))
    title_cell.fill = PatternFill("solid", fgColor=_Color(rgb="FF1D4ED8"))
    title_cell.alignment = Alignment(horizontal="center", vertical="center")
    ws_legend.row_dimensions[1].height = 30

    # 列头
    for ci, h in enumerate(["结果值", "含义", "颜色预览"], 1):
        c = ws_legend.cell(row=2, column=ci)
        c.value = h
        c.font = Font(name="微软雅黑", bold=True, size=10, color=_Color(rgb="FF333333"))
        c.fill = PatternFill("solid", fgColor=_Color(rgb="FFE8EFFE"))
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = border
    ws_legend.row_dimensions[2].height = 22

    for ri, (val, bg, fg, meaning) in enumerate(legend_items, 3):
        # 结果值（带背景色）
        c_val = ws_legend.cell(row=ri, column=1, value=val)
        c_val.font = Font(name="微软雅黑", bold=True, size=13, color=_Color(rgb=fg))
        c_val.fill = PatternFill("solid", fgColor=_Color(rgb=bg))
        c_val.alignment = Alignment(horizontal="center", vertical="center")
        c_val.border = border

        # 含义
        c_mean = ws_legend.cell(row=ri, column=2, value=meaning)
        c_mean.font = Font(name="微软雅黑", size=10)
        c_mean.alignment = Alignment(horizontal="center", vertical="center")
        c_mean.border = border

        # 颜色预览（整格填色）
        c_preview = ws_legend.cell(row=ri, column=3, value="")
        c_preview.fill = PatternFill("solid", fgColor=_Color(rgb=bg))
        c_preview.border = border

        ws_legend.row_dimensions[ri].height = 28

    ws_legend.column_dimensions["A"].width = 12
    ws_legend.column_dimensions["B"].width = 12
    ws_legend.column_dimensions["C"].width = 18

    # ── 输出字节流 ──────────────────────────────────────────────────────────────
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    filename = quote(record.task_name.replace("/", "_") + ".xlsx", safe="")
    return Response(
        content=buf.read(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


# ── 覆盖度分析 ────────────────────────────────────────────────────────────────

@router.get("/ai-cases/{record_id}/coverage")
async def get_ai_case_coverage(record_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")
    modules_data = (record.cases_data or {}).get("modules", [])
    all_cases = []
    for mod in modules_data:
        if all(c.get("status") == "deprecated" for c in mod.get("cases", []) if mod.get("cases")):
            continue
        for case in mod.get("cases", []):
            if case.get("status") != "deprecated":
                all_cases.append({**case, "_module": mod.get("name", "通用")})
    total = len(all_cases)
    if total == 0:
        return {"score": 0, "total": 0, "suggestions": ["当前无测试用例"]}
    priority_count = {"P0": 0, "P1": 0, "P2": 0}
    for c in all_cases:
        p = c.get("priority", "P1")
        priority_count[p] = priority_count.get(p, 0) + 1
    module_map: Dict[str, Dict] = {}
    for c in all_cases:
        m = c.get("_module", "通用")
        if m not in module_map:
            module_map[m] = {"total": 0, "P0": 0, "P1": 0, "P2": 0}
        p = c.get("priority", "P1")
        module_map[m]["total"] += 1
        module_map[m][p] = module_map[m].get(p, 0) + 1
    STANDARD_METHODS = ["等价类划分", "边界值分析", "判定表", "场景法", "错误推测", "状态转换"]
    used_methods = {m for c in all_cases for m in STANDARD_METHODS if m in (c.get("test_method") or "")}
    method_coverage = [{"name": m, "covered": m in used_methods} for m in STANDARD_METHODS]
    method_rate = round(len(used_methods) / len(STANDARD_METHODS) * 100)
    # 用例类型分布只统计本轮生成真正输出的维度：性能/兼容/安全已整体停用
    # （既不单列专项模块，也不融入功能用例），继续预置这三行 0 值只会白扣
    # 评分、并每次都产出「建议补充性能/兼容/安全用例」这种没法执行的建议。
    TYPES = ["功能测试", "冒烟测试"]
    type_count = {t: 0 for t in TYPES}
    for c in all_cases:
        tag = f"{c.get('type') or ''}|{c.get('test_method') or ''}"
        for key in TYPES:
            if key in tag:
                type_count[key] += 1
    # 场景类型（case_type）分布：正向/异常/边界/规则/回归，缺省按「正向」归类，
    # 与导出 md 的统计口径一致，供前端展示需求点是否被多场景类型铺满。
    SCENE_TYPES = ["正向", "异常", "边界", "规则", "回归"]
    scene_count = {s: 0 for s in SCENE_TYPES}
    for c in all_cases:
        sc = (c.get("case_type") or "正向").strip() or "正向"
        scene_count[sc] = scene_count.get(sc, 0) + 1
    p0_ratio = priority_count["P0"] / total
    score = max(0, min(100, round(
        len(used_methods) / len(STANDARD_METHODS) * 40
        + min(p0_ratio * 200, 30)
        + min(len(module_map) * 4, 20)
        + sum(1 for v in type_count.values() if v > 0) / len(TYPES) * 10
    )))
    suggestions = []
    missing = [m["name"] for m in method_coverage if not m["covered"]]
    if missing:
        suggestions.append(f"缺少测试方法：{'、'.join(missing)}，建议补充覆盖")
    if priority_count["P0"] == 0:
        suggestions.append("缺少 P0 核心用例，建议补充关键业务流程的主路径用例")
    elif p0_ratio < 0.1:
        suggestions.append(f"P0 用例仅占 {round(p0_ratio*100)}%，建议提升至 15% 以上")
    if priority_count["P2"] == 0:
        suggestions.append("缺少 P2 边界/异常用例，建议运用边界值分析和错误推测法补充")
    if type_count["冒烟测试"] == 0:
        suggestions.append("缺少冒烟测试模块，建议补充一份跨模块主流程的 P0 快速验证用例")
    for m_name, m_data in module_map.items():
        if m_data["P0"] == 0:
            suggestions.append(f"模块「{m_name}」无 P0 用例，建议补充核心流程")
    missing_scenes = [s for s in ("异常", "边界", "规则") if scene_count.get(s, 0) == 0]
    if missing_scenes:
        suggestions.append(f"缺少 {'、'.join(missing_scenes)} 类场景用例，建议对核心需求点补充多场景覆盖")
    if not suggestions:
        suggestions.append("测试覆盖良好！可进一步增加状态转换和边界组合场景")
    return {
        "score": score, "total": total,
        "priority_distribution": priority_count,
        "module_distribution": [{"name": k, **v} for k, v in module_map.items()],
        "method_coverage": method_coverage, "method_rate": method_rate,
        "type_distribution": type_count, "suggestions": suggestions,
        "scene_distribution": scene_count,
    }


# ── 单条用例 CRUD ─────────────────────────────────────────────────────────────

@router.post("/ai-cases/{record_id}/cases", response_model=AICaseFileResponse)
async def add_ai_case_item(record_id: int, data: dict, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")
    cases_data = dict(record.cases_data or {})
    modules = list(cases_data.get("modules", []))
    module_name = (data.get("module") or "通用").strip()
    target_mod = next((m for m in modules if m["name"] == module_name), None)
    if target_mod is None:
        target_mod = {"name": module_name, "cases": []}
        modules.append(target_mod)
    all_nums = []
    for mod in modules:
        for c in mod.get("cases", []):
            cid = c.get("id", "")
            if cid.upper().startswith("TC"):
                try:
                    all_nums.append(int(cid[2:]))
                except ValueError:
                    pass
    new_id = f"TC{max(all_nums, default=0) + 1:03d}"
    target_mod["cases"].append({
        "id": new_id, "name": data.get("name", "新用例"),
        "priority": data.get("priority", "P1"), "type": data.get("type", "功能测试"),
        "case_type": data.get("case_type", "正向"),
        "test_method": data.get("test_method", ""), "preconditions": data.get("preconditions", ""),
        "steps": data.get("steps", []), "expected": data.get("expected", ""),
    })
    cases_data["modules"] = modules
    record.cases_data = cases_data
    record.case_count = sum(len(m.get("cases", [])) for m in modules)
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(record, "cases_data")
    await db.commit()
    await db.refresh(record)
    return _ai_case_response(record)


@router.put("/ai-cases/{record_id}/cases/{case_id}", response_model=AICaseFileResponse)
async def update_ai_case_item(record_id: int, case_id: str, data: dict, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")
    cases_data = dict(record.cases_data or {})
    modules = list(cases_data.get("modules", []))
    found_mod_idx = found_case_idx = None
    for mi, mod in enumerate(modules):
        for ci, case in enumerate(mod.get("cases", [])):
            if case.get("id") == case_id:
                found_mod_idx, found_case_idx = mi, ci
                break
        if found_mod_idx is not None:
            break
    if found_mod_idx is None:
        raise HTTPException(status_code=404, detail=f"用例 {case_id} 不存在")
    updated_case = dict(modules[found_mod_idx]["cases"][found_case_idx])
    for field in ("name", "priority", "type", "case_type", "test_method", "preconditions", "steps", "expected"):
        if field in data:
            updated_case[field] = data[field]
    new_module = (data.get("module") or "").strip()
    if new_module and new_module != modules[found_mod_idx]["name"]:
        modules[found_mod_idx]["cases"].pop(found_case_idx)
        target_mod = next((m for m in modules if m["name"] == new_module), None)
        if target_mod is None:
            target_mod = {"name": new_module, "cases": []}
            modules.append(target_mod)
        target_mod["cases"].append(updated_case)
        modules = [m for m in modules if m.get("cases")]
    else:
        modules[found_mod_idx]["cases"][found_case_idx] = updated_case
    cases_data["modules"] = modules
    record.cases_data = cases_data
    record.case_count = sum(len(m.get("cases", [])) for m in modules)
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(record, "cases_data")
    await db.commit()
    await db.refresh(record)
    return _ai_case_response(record)


@router.delete("/ai-cases/{record_id}/cases/{case_id}", response_model=AICaseFileResponse)
async def delete_ai_case_item(record_id: int, case_id: str, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")
    cases_data = dict(record.cases_data or {})
    modules = list(cases_data.get("modules", []))
    found = False
    for mod in modules:
        for i, case in enumerate(mod.get("cases", [])):
            if case.get("id") == case_id:
                mod["cases"].pop(i)
                found = True
                break
        if found:
            break
    if not found:
        raise HTTPException(status_code=404, detail=f"用例 {case_id} 不存在")
    modules = [m for m in modules if m.get("cases")]
    cases_data["modules"] = modules
    record.cases_data = cases_data
    record.case_count = sum(len(m.get("cases", [])) for m in modules)
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(record, "cases_data")
    await db.commit()
    await db.refresh(record)
    return _ai_case_response(record)


# ── 测试点 CRUD（大点 TP001 / 小点 TP001-1）────────────────────────────────────
# 编号按模块独立（各模块都从 TP001 起），故编辑/删除必须带 module 定位；
# 变更后模块内统一重编号，case_count 按叶子口径（有小点按小点计，否则大点自身计 1）。

_POINT_SCENES = {"正向", "异常", "边界", "规则", "回归"}


def _norm_point_scene(scene) -> str:
    s = (scene or "正向").strip()
    return s if s in _POINT_SCENES else "正向"


async def _commit_points_change(record, cases_data, modules, mod, db):
    """测试点变更后的统一收尾：重编号、剔空模块、刷新叶子计数并落库。"""
    from skills.ai_case_generator import AICaseGenerator
    mod["points"] = AICaseGenerator._renumber_points(mod.get("points", []))
    modules = [m for m in modules if m.get("points")]
    cases_data["modules"] = modules
    record.cases_data = cases_data
    record.case_count = sum(
        AICaseGenerator._point_leaf_count(m.get("points", [])) for m in modules
    )
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(record, "cases_data")
    await db.commit()
    await db.refresh(record)
    return _ai_case_response(record)


@router.post("/ai-cases/{record_id}/points", response_model=AICaseFileResponse)
async def add_ai_point_item(record_id: int, data: dict, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """新增测试点：带 parent_id 则挂小点到已有大点，否则在指定模块新建大点。"""
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")
    cases_data = dict(record.cases_data or {})
    if (cases_data.get("gen_mode") or "cases") != "points":
        raise HTTPException(status_code=400, detail="该记录不是测试点模式")
    text = (data.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="测试点内容不能为空")
    modules = list(cases_data.get("modules", []))
    module_name = (data.get("module") or "通用").strip()
    target_mod = next((m for m in modules if m["name"] == module_name), None)
    if target_mod is None:
        target_mod = {"name": module_name, "points": []}
        modules.append(target_mod)
    parent_id = (data.get("parent_id") or "").strip()
    if parent_id:
        parent = next((p for p in target_mod.get("points", []) if p.get("id") == parent_id), None)
        if parent is None:
            raise HTTPException(status_code=404, detail=f"大点 {parent_id} 不存在")
        # 历史扁平点挂上第一个小点后升级为大点：场景由小点承载
        parent.pop("scene", None)
        parent.setdefault("children", []).append(
            {"text": text, "scene": _norm_point_scene(data.get("scene"))})
    else:
        target_mod.setdefault("points", []).append(
            {"text": text, "scene": _norm_point_scene(data.get("scene"))})
    return await _commit_points_change(record, cases_data, modules, target_mod, db)


@router.put("/ai-cases/{record_id}/points/{point_id}", response_model=AICaseFileResponse)
async def update_ai_point_item(record_id: int, point_id: str, data: dict, module: str = Query(...), db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """编辑测试点：point_id 带「-」为小点（text/scene），否则为大点（text；无小点时可改 scene）。"""
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")
    cases_data = dict(record.cases_data or {})
    modules = list(cases_data.get("modules", []))
    target_mod = next((m for m in modules if m["name"] == module), None)
    if target_mod is None:
        raise HTTPException(status_code=404, detail=f"模块 {module} 不存在")
    text = (data.get("text") or "").strip()
    if "text" in data and not text:
        raise HTTPException(status_code=400, detail="测试点内容不能为空")
    if "-" in point_id:
        parent_id = point_id.rsplit("-", 1)[0]
        parent = next((p for p in target_mod.get("points", []) if p.get("id") == parent_id), None)
        child = next((c for c in (parent.get("children") or []) if c.get("id") == point_id), None) if parent else None
        if child is None:
            raise HTTPException(status_code=404, detail=f"测试点 {point_id} 不存在")
        if text:
            child["text"] = text
        if "scene" in data:
            child["scene"] = _norm_point_scene(data.get("scene"))
    else:
        p = next((p for p in target_mod.get("points", []) if p.get("id") == point_id), None)
        if p is None:
            raise HTTPException(status_code=404, detail=f"测试点 {point_id} 不存在")
        if text:
            p["text"] = text
        if "scene" in data and not (p.get("children") or []):
            p["scene"] = _norm_point_scene(data.get("scene"))
    return await _commit_points_change(record, cases_data, modules, target_mod, db)


@router.delete("/ai-cases/{record_id}/points/{point_id}", response_model=AICaseFileResponse)
async def delete_ai_point_item(record_id: int, point_id: str, module: str = Query(...), db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """删除测试点：小点只删自身；大点整组删除（含全部小点）。"""
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")
    cases_data = dict(record.cases_data or {})
    modules = list(cases_data.get("modules", []))
    target_mod = next((m for m in modules if m["name"] == module), None)
    if target_mod is None:
        raise HTTPException(status_code=404, detail=f"模块 {module} 不存在")
    points = target_mod.get("points", [])
    if "-" in point_id:
        parent_id = point_id.rsplit("-", 1)[0]
        parent = next((p for p in points if p.get("id") == parent_id), None)
        kids = parent.get("children") or [] if parent else []
        idx = next((i for i, c in enumerate(kids) if c.get("id") == point_id), None)
        if idx is None:
            raise HTTPException(status_code=404, detail=f"测试点 {point_id} 不存在")
        kids.pop(idx)
        if not kids:
            # 最后一个小点删掉后大点退回扁平形态，自身重新计 1 个测试点
            parent.pop("children", None)
            parent.setdefault("scene", "正向")
    else:
        idx = next((i for i, p in enumerate(points) if p.get("id") == point_id), None)
        if idx is None:
            raise HTTPException(status_code=404, detail=f"测试点 {point_id} 不存在")
        points.pop(idx)
    return await _commit_points_change(record, cases_data, modules, target_mod, db)


@router.delete("/ai-cases/{record_id}")
async def delete_ai_case(record_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    from sqlalchemy import delete as sql_delete
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")

    # 收集整条版本链（当前记录 + 所有 deprecated 父版本）的文件路径一并清理
    ids_to_delete = [record_id]
    parent_id = record.parent_id
    while parent_id:
        pr = await db.execute(select(AICaseFile).where(AICaseFile.id == parent_id))
        parent = pr.scalar_one_or_none()
        if not parent:
            break
        ids_to_delete.append(parent.id)
        _delete_case_files(parent)
        parent_id = parent.parent_id

    _delete_case_files(record)
    await db.execute(sql_delete(AICaseFile).where(AICaseFile.id.in_(ids_to_delete)))
    await db.commit()
    logger.info(f"删除 AI 用例记录链: ids={ids_to_delete}")
    return {"message": "删除成功"}


def _delete_case_files(record) -> None:
    """删除一条 AICaseFile 记录对应的 md/xmind 文件（文件不存在时静默忽略）。"""
    for path_str in [record.md_path, record.xmind_path]:
        if not path_str:
            continue
        p = Path(path_str)
        if not p.is_absolute():
            p = Path(__file__).parent.parent.parent / path_str
        p.unlink(missing_ok=True)


def _cleanup_temp_doc(document_path: str) -> None:
    """只清理 uploads/documents 下的临时副本（单文件或整个需求文件夹批次）。

    指向用户本机的需求目录不属于临时副本，一律保留。
    """
    try:
        p = Path(document_path)
        if "uploads" in p.parts and "documents" in p.parts:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
    except Exception as _e:
        logger.debug(f"临时文档清理失败（忽略）: {_e}")


def _cleanup_temp_images(image_paths: List[str]) -> None:
    """清理 uploads/documents 下作为需求图片上传的批次目录。

    只上传图片不上传文档时，批次目录不会被 _cleanup_temp_doc 碰到（没有
    document_path），这里按图片路径定位到 uploads/documents/{batch} 后整批删除。
    用户本机的图片一律保留。
    """
    batches = set()
    for raw in image_paths or []:
        p = Path(raw)
        parts = p.parts
        if "uploads" not in parts or "documents" not in parts:
            continue          # 本机图片不动
        i = parts.index("documents")
        if i + 1 < len(parts):
            batches.add(str(Path(*parts[: i + 2])))
    for b in batches:
        try:
            shutil.rmtree(b, ignore_errors=True)
        except Exception as _e:
            logger.debug(f"临时图片批次清理失败（忽略）: {_e}")


async def _parse_doc_source_to_text(
    document_path: Optional[str],
    cleanup: bool = True,
    images: Optional[List[str]] = None,
    base_content: str = "",
) -> Tuple[str, str]:
    """把新版需求来源解析为纯文本：文档/需求文件夹 + 需求图片视觉解读。

    document_path 可以是单文件、需求文件夹（uploads 批次目录或本机目录），也可
    以留空（此时用 base_content，适用于只改文本或只补图片的场景）。
    目录内的图片与 images 显式指定的图片合并后交给视觉模型逐张解读为文字，
    再并入需求文本；图片解读失败不阻断流程，仅返回提示语。
    返回 (需求文本, 图片提示语)。
    """
    from tools.document_parser import document_parser
    from skills.ai_case_generator import describe_requirement_images

    new_content = ""
    raw_images: List[str] = []
    if document_path:
        parsed = await document_parser.parse(document_path)
        new_content = parsed.get("content", "") or ""
        raw_images = list(parsed.get("image_paths") or [])
    else:
        new_content = base_content or ""

    if document_path:
        try:
            from bs4 import BeautifulSoup
            import re as _re
            soup = BeautifulSoup(new_content, "html.parser")
            for tag in soup(["script", "style", "head", "meta", "link"]):
                tag.decompose()
            cleaned = _re.sub(r'\n{3,}', '\n\n', soup.get_text(separator="\n", strip=True)).strip()
            if len(cleaned) >= 200:
                new_content = cleaned
        except Exception as _e:
            logger.debug(f"文档文本清洗跳过: {_e}")

    # 目录图片与显式图片合并（去重保序），必须在临时副本清理前读取
    raw_images = list(dict.fromkeys(raw_images + list(images or [])))
    image_note = ""
    if raw_images:
        payloads, img_skipped = document_parser.load_images(raw_images)
        if payloads:
            img_text, image_note = await describe_requirement_images(payloads, new_content)
            if img_text:
                new_content = (new_content + "\n\n" if new_content else "") + img_text
        else:
            image_note = f"{len(raw_images)} 张图片均未能读取（{img_skipped[0].get('reason', '')}）"
        if img_skipped:
            extra = f"另有 {len(img_skipped)} 张图片未参与分析"
            image_note = f"{image_note}；{extra}" if image_note else extra

    if len(new_content) > 100000:
        new_content = new_content[:100000]
    if cleanup:
        if document_path:
            _cleanup_temp_doc(document_path)
        _cleanup_temp_images(raw_images)
    return new_content, image_note


async def _resolve_new_doc_text(request, cleanup: bool) -> Tuple[str, str]:
    """统一解析新版需求来源（文档 / 需求文件夹 / 文本 / 图片）。

    diff-check 与增量更新共用同一入口，保证两处对图片的处理口径一致；
    返回 (需求文本, 图片提示语)。
    """
    if not request.new_content and not request.new_document_path and not request.image_paths:
        raise HTTPException(
            status_code=400, detail="请提供新版文档路径、文本内容或需求图片"
        )
    try:
        return await _parse_doc_source_to_text(
            request.new_document_path,
            cleanup=cleanup,
            images=request.image_paths,
            base_content=request.new_content or "",
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"新文档解析失败: {e}")


# ── Diff 检测 ─────────────────────────────────────────────────────────────────

@router.post("/ai-cases/{record_id}/diff-check")
async def diff_check_ai_case(record_id: int, request: DiffCheckRequest, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    from skills.ai_case_generator import ai_case_generator
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")
    if not request.new_content and not request.new_document_path and not request.image_paths:
        raise HTTPException(status_code=400, detail="请提供新版文档路径、文本内容或需求图片")
    # 单文件与需求文件夹均走同一入口，目录内图片一并解读；
    # diff 阶段不删临时副本，因为确认增量更新时还会用同一个路径再解析一次
    new_content, image_note = await _resolve_new_doc_text(request, cleanup=False)
    if not new_content.strip():
        raise HTTPException(status_code=400, detail="新文档内容为空")
    new_doc_hash = ai_case_generator._compute_doc_hash(new_content)
    old_doc_hash = record.doc_hash or ""
    if old_doc_hash and new_doc_hash == old_doc_hash:
        return {"has_change": False, "new_doc_hash": new_doc_hash, "old_doc_hash": old_doc_hash,
                "diff": None, "image_note": image_note,
                "message": "文档内容未发生变化，无需更新用例"}
    old_content = record.doc_content or ""
    if not old_content:
        return {"has_change": True, "new_doc_hash": new_doc_hash, "old_doc_hash": old_doc_hash,
                "diff": None, "image_note": image_note,
                "message": "旧版文档内容未保存，无法做精确 Diff，可直接重新生成"}
    existing_module_names = [
        m.get("name", "") for m in (record.cases_data or {}).get("modules", [])
        if m.get("name") and "废弃" not in m.get("name", "")
    ]
    try:
        diff_result = await ai_case_generator.analyze_document_diff(
            old_doc_content=old_content, new_doc_content=new_content,
            existing_module_names=existing_module_names,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))
    return {"has_change": True, "new_doc_hash": new_doc_hash, "old_doc_hash": old_doc_hash,
            "diff": diff_result, "image_note": image_note}


# ── 增量更新 ──────────────────────────────────────────────────────────────────

@router.post("/ai-cases/{record_id}/incremental-update", response_model=AICaseFileResponse)
async def incremental_update_ai_case(
    record_id: int, request: IncrementalUpdateRequest, db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from skills.ai_case_generator import ai_case_generator
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    old_record = result.scalar_one_or_none()
    if not old_record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, old_record, current_user, "AI用例")
    if not request.new_content and not request.new_document_path and not request.image_paths:
        raise HTTPException(status_code=400, detail="请提供新版文档路径、文本内容或需求图片")
    # 同样支持需求文件夹与图片；解析完清理 uploads 下的临时副本（本机路径不动）
    new_content, image_note = await _resolve_new_doc_text(request, cleanup=True)
    if not new_content.strip():
        raise HTTPException(status_code=400, detail="新文档内容为空")

    diff_result = request.diff
    existing_module_names = [
        m.get("name", "") for m in (old_record.cases_data or {}).get("modules", [])
        if m.get("name") and "废弃" not in m.get("name", "")
    ]
    if not diff_result:
        old_content = old_record.doc_content or ""
        if not old_content:
            raise HTTPException(status_code=400, detail="旧版文档内容未保存，无法做精确 Diff。请直接重新生成。")
        try:
            diff_result = await ai_case_generator.analyze_document_diff(
                old_doc_content=old_content, new_doc_content=new_content,
                existing_module_names=existing_module_names,
            )
        except RuntimeError as e:
            raise HTTPException(status_code=500, detail=str(e))

    if not (diff_result.get("changed") or diff_result.get("added") or diff_result.get("removed")):
        raise HTTPException(status_code=400, detail="Diff 分析未发现任何模块变更，无需更新")

    async def _progress(pct: int, stage: str):
        await ws_manager.broadcast(
            {"type": "ai_gen_progress", "percent": pct, "stage": stage}, client_id="ai_gen",
        )

    formats = [f for f in ["md", "xmind"]
               if (f == "md" and old_record.md_path) or (f == "xmind" and old_record.xmind_path)]
    if not formats:
        formats = ["md", "xmind"]

    try:
        upd_result = await ai_case_generator.incremental_update(
            task_name=old_record.task_name, old_cases_data=old_record.cases_data or {},
            new_doc_content=new_content, diff_result=diff_result,
            formats=formats, progress_cb=_progress,
        )
    except RuntimeError as e:
        await ws_manager.broadcast(
            {"type": "ai_gen_progress", "percent": 0, "stage": f"增量更新失败: {e}", "error": True},
            client_id="ai_gen",
        )
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("增量更新失败: {}", repr(e))
        raise HTTPException(status_code=500, detail="增量更新失败，请稍后重试")

    old_record.record_status = "deprecated"
    await db.flush()

    new_record = AICaseFile(
        task_name=old_record.task_name, case_count=upd_result.get("case_count", 0),
        md_path=upd_result["files"].get("md"), xmind_path=upd_result["files"].get("xmind"),
        cases_data=upd_result.get("cases_data"), doc_hash=upd_result.get("doc_hash"),
        doc_content=upd_result.get("doc_content"), parent_id=old_record.id,
        diff_summary=upd_result.get("diff_summary"), record_status="active",
        created_by=current_user.username,
        project_id=old_record.project_id,
    )
    db.add(new_record)
    await db.commit()
    await db.refresh(new_record)

    if new_content:
        import asyncio as _asyncio
        from skills.rag import index_document as _index_doc
        _asyncio.create_task(_index_doc(new_record.id, "ai_case", new_content))

    logger.info(f"增量更新完成: 旧记录 #{old_record.id} → 新记录 #{new_record.id}，{new_record.case_count} 条")
    if image_note:
        # 图片未能解读时要让用户知道本次更新没覆盖图片需求
        await ws_manager.broadcast(
            {"type": "ai_gen_progress", "percent": 100,
             "stage": f"增量更新完成，但需求图片：{image_note}"},
            client_id="ai_gen",
        )
    return _ai_case_response(new_record)


# ── 需求追踪：提取需求条目（后台任务） ────────────────────────────────────────

async def _do_extract_requirements_bg(record_id: int, username: str) -> None:
    """后台提取需求条目，完成后通过 WebSocket 推送结果。"""
    from datetime import datetime as _dt
    from tools.database import async_session_maker
    from skills.ai_case_generator import ai_case_generator
    from skills.prompt_loader import get_system, render_user
    import json as _json

    ws_client = f"trac_gen_{record_id}_{username}"   # 每个用户独立推送频道

    async def _push(pct: int, stage: str, **kwargs):
        await ws_manager.broadcast(
            {"type": "trac_gen_progress", "task_type": "extract",
             "percent": pct, "stage": stage, **kwargs},
            client_id=ws_client,
        )

    async with _trac_lock:
        _trac_running[(record_id, username)] = 'extract'

    try:
        async with async_session_maker() as db:
            result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
            record = result.scalar_one_or_none()
            if not record:
                await _push(0, "记录不存在", error=True)
                return

            doc_content = record.doc_content or ""
            if not doc_content.strip():
                await _push(0, "该记录未保存需求文档内容，无法提取需求", error=True)
                return

            modules = (record.cases_data or {}).get("modules", [])
            modules_hint = "\n".join(f"  - {m.get('name','')}" for m in modules) or "  （无）"

            all_cases_flat = []
            for mod in modules:
                for case in mod.get("cases", []):
                    if case.get("status") != "deprecated":
                        all_cases_flat.append(case.get("name", ""))
            cases_hint = "\n".join(f"  - {n}" for n in all_cases_flat[:80]) or "  （无）"

            await _push(20, "正在调用 AI 提取需求条目，请稍候...")

            _SEG_THRESHOLD = 15000   # 超过此字数启用分段提取，避免单次调用超时/截断（与分段批大小对齐）

            if len(doc_content) <= _SEG_THRESHOLD:
                # 小文档：单次提取，用心跳推进度条（20→88，每2s +2），避免进度卡死
                import asyncio as _asyncio
                _stop_heartbeat = _asyncio.Event()
                async def _heartbeat():
                    pct = 22
                    stages = [
                        "正在理解需求文档结构...",
                        "正在识别功能模块边界...",
                        "正在提取可测试的需求条目...",
                        "正在归类需求优先级...",
                        "正在生成需求 ID 和描述...",
                        "即将完成，请稍候...",
                    ]
                    idx = 0
                    while not _stop_heartbeat.is_set() and pct < 88:
                        await _asyncio.sleep(2)
                        if _stop_heartbeat.is_set():
                            break
                        pct = min(pct + 3, 88)
                        stage = stages[min(idx, len(stages) - 1)]
                        idx += 1
                        await _push(pct, stage)
                heartbeat_task = _asyncio.create_task(_heartbeat())

                try:
                    system_prompt = get_system("ai_case_gen.yaml", "extract_requirements")
                    # 需求拆解阶段同样注入已启用技能的方法论（与分段提取保持同一口径）
                    system_prompt = ai_case_generator._inject_methodology(
                        system_prompt, "module_extraction", ai_case_generator._HDR_MODULE
                    )
                    user_prompt = render_user("ai_case_gen.yaml", "extract_requirements",
                                              modules_hint=modules_hint,
                                              cases_hint=cases_hint,
                                              batch_hint="",
                                              content=doc_content)
                    raw = await ai_case_generator._run_claude_subprocess(
                        system_prompt, user_prompt, timeout_secs=300, retries=1
                    )
                    data = _json.loads(raw)
                    requirements = data.get("requirements", [])
                except _json.JSONDecodeError as e:
                    _stop_heartbeat.set()
                    heartbeat_task.cancel()
                    logger.error(f"需求提取返回非法 JSON: record_id={record_id}, err={e}")
                    await _push(0, "AI 返回格式异常，请稍后重试", error=True)
                    return
                except Exception as e:
                    _stop_heartbeat.set()
                    heartbeat_task.cancel()
                    logger.exception("需求提取失败: record_id={}", record_id)
                    import httpx as _httpx
                    if isinstance(e, _httpx.TimeoutException):
                        await _push(0, "AI 提取需求超时，请稍后重试，或缩小需求文档范围后重新提取", error=True)
                    else:
                        await _push(0, f"需求提取失败: {e}", error=True)
                    return
                finally:
                    _stop_heartbeat.set()
                    heartbeat_task.cancel()
                    try:
                        await heartbeat_task
                    except _asyncio.CancelledError:
                        pass
            else:
                # 大文档：分段并发提取（内部按批次推送真实进度）
                try:
                    requirements = await ai_case_generator.extract_requirements_segmented(
                        content=doc_content,
                        modules_hint=modules_hint,
                        cases_hint=cases_hint,
                        on_progress=_push,
                    )
                except Exception as e:
                    logger.exception("需求提取失败: record_id={}", record_id)
                    import httpx as _httpx
                    if isinstance(e, _httpx.TimeoutException):
                        await _push(0, "AI 提取需求超时，请稍后重试，或缩小需求文档范围后重新提取", error=True)
                    else:
                        await _push(0, f"需求提取失败: {e}", error=True)
                    return

            if not requirements:
                await _push(0, "AI 未能从文档中提取到需求条目，请检查文档内容", error=True)
                return

            await _push(95, f"提取完成，共 {len(requirements)} 条需求，正在保存...")
            extracted_at = _dt.utcnow().isoformat() + "Z"
            record.requirements_data = {"extracted_at": extracted_at, "requirements": requirements}
            record.traceability_data = None
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(record, "requirements_data")
            flag_modified(record, "traceability_data")
            await db.commit()

            logger.info(f"需求提取完成: record_id={record_id}，共 {len(requirements)} 条需求")
            await ws_manager.broadcast(
                {"type": "trac_extract_done", "record_id": record_id,
                 "count": len(requirements), "extracted_at": extracted_at,
                 "requirements": requirements},
                client_id=ws_client,
            )

    finally:
        async with _trac_lock:
            if _trac_running.get((record_id, username)) == 'extract':
                _trac_running.pop((record_id, username), None)


@router.post("/ai-cases/{record_id}/extract-requirements")
@limiter.limit("3/minute")
async def extract_requirements(
    request: Request,
    record_id: int,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """从已保存的需求文档中提取结构化需求条目（后台任务，进度通过 WebSocket trac_gen 推送）。"""
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")
    if not (record.doc_content or "").strip():
        raise HTTPException(
            status_code=400,
            detail="该记录未保存需求文档内容，无法提取需求（旧记录请重新生成用例后再使用此功能）"
        )
    async with _trac_lock:
        _trac_running[(record_id, current_user.username)] = 'extract'
    background_tasks.add_task(_do_extract_requirements_bg, record_id, current_user.username)
    return {"record_id": record_id, "status": "extracting", "message": "需求提取任务已启动，请通过 WebSocket 接收进度"}


# ── 需求追踪：用例-需求映射（后台任务） ──────────────────────────────────────

async def _do_map_cases_bg(record_id: int, username: str) -> None:
    """后台执行用例-需求映射，完成后通过 WebSocket 推送结果。"""
    from datetime import datetime as _dt
    from tools.database import async_session_maker
    from skills.ai_case_generator import ai_case_generator
    from skills.prompt_loader import get_system, render_user
    import json as _json

    ws_client = f"trac_gen_{record_id}_{username}"   # 每个用户独立推送频道

    async def _push(pct: int, stage: str, **kwargs):
        await ws_manager.broadcast(
            {"type": "trac_gen_progress", "task_type": "map",
             "percent": pct, "stage": stage, **kwargs},
            client_id=ws_client,
        )

    async with _trac_lock:
        _trac_running[(record_id, username)] = 'map'

    try:
        async with async_session_maker() as db:
            result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
            record = result.scalar_one_or_none()
            if not record:
                await _push(0, "记录不存在", error=True)
                return

            requirements = (record.requirements_data or {}).get("requirements", [])
            if not requirements:
                await _push(0, "请先提取需求条目", error=True)
                return

            modules = (record.cases_data or {}).get("modules", [])
            all_cases = []
            for mod in modules:
                for case in mod.get("cases", []):
                    if case.get("status") != "deprecated":
                        steps = case.get("steps", [])
                        steps_text = " → ".join(steps[:3]) if isinstance(steps, list) else str(steps)[:100]
                        expected = case.get("expected", case.get("expected_results", ""))
                        if isinstance(expected, list):
                            expected = "；".join(expected[:2])
                        all_cases.append({
                            "case_id": case.get("id", ""),
                            "name": case.get("name", ""),
                            "steps_summary": steps_text[:120],
                            "expected_summary": str(expected)[:80],
                        })

            if not all_cases:
                await _push(0, "该记录暂无有效用例", error=True)
                return

            requirements_text = "\n".join(
                f"  {r['id']} | {r['module']} | {r['title']} | {r.get('description','')} | 关键词：{','.join(r.get('keywords', []))}"
                for r in requirements
            )

            BATCH = 15
            total_batches = (len(all_cases) + BATCH - 1) // BATCH
            name_to_id = {c["name"]: c["case_id"] for c in all_cases}
            valid_ids = {c["case_id"] for c in all_cases}
            system_prompt = get_system("ai_case_gen.yaml", "map_cases_to_requirements")

            async def _map_batch(batch_num: int, batch: list, idx_to_id: dict):
                cases_text = "\n".join(
                    f"  {idx} | {c['name']} | {c['steps_summary']} | {c['expected_summary']}"
                    for idx, c in enumerate(batch)
                )
                user_prompt = render_user("ai_case_gen.yaml", "map_cases_to_requirements",
                                          requirements_text=requirements_text,
                                          cases_text=cases_text)
                try:
                    raw = await ai_case_generator._run_claude_subprocess(
                        system_prompt, user_prompt, timeout_secs=240)
                    data = _json.loads(raw)
                    batch_mappings = data.get("mappings", [])
                    fixed = []
                    for m in batch_mappings:
                        ai_id = str(m.get("case_id", ""))
                        real_id = (idx_to_id.get(ai_id)
                                   or (ai_id if ai_id in valid_ids else None)
                                   or name_to_id.get(ai_id))
                        if not real_id:
                            logger.debug(f"映射批次 {batch_num}: 无法匹配 case_id={ai_id!r}，跳过")
                            continue
                        raw_refs = m.get("req_refs", [])
                        req_refs = []
                        for ref in raw_refs:
                            if isinstance(ref, dict):
                                rid = ref.get("req_id", "")
                                conf = ref.get("confidence", "medium")
                                if conf != "low" and rid:
                                    req_refs.append(rid)
                            elif isinstance(ref, str) and ref:
                                req_refs.append(ref)
                        fixed.append({"case_id": real_id, "req_refs": req_refs})
                    non_empty = sum(1 for m in fixed if m.get("req_refs"))
                    logger.info(f"映射批次 {batch_num}: AI返回 {len(batch_mappings)} 条，"
                                f"有效 {len(fixed)} 条，有关联 {non_empty} 条")
                    return fixed
                except Exception as e:
                    logger.warning(f"映射批次 {batch_num} 失败（忽略）: {e}")
                    return []

            import asyncio as _asyncio
            batches = [
                (i // BATCH + 1,
                 all_cases[i:i + BATCH],
                 {str(idx): c["case_id"] for idx, c in enumerate(all_cases[i:i + BATCH])})
                for i in range(0, len(all_cases), BATCH)
            ]
            await _push(20, f"开始并行映射，共 {total_batches} 批（{len(all_cases)} 条用例）...")

            # 用 asyncio.as_completed 逐批收集结果，每完成一批实时推进度
            completed_batches = 0
            all_mappings: list = []
            tasks = {
                _asyncio.ensure_future(_map_batch(bn, b, idx)): bn
                for bn, b, idx in batches
            }
            for fut in _asyncio.as_completed(list(tasks.keys())):
                batch_result = await fut
                all_mappings.extend(batch_result)
                completed_batches += 1
                pct = 20 + int(completed_batches / total_batches * 72)
                has_refs = sum(1 for m in batch_result if m.get("req_refs"))
                await _push(
                    pct,
                    f"已完成 {completed_batches}/{total_batches} 批，"
                    f"本批 {len(batch_result)} 条用例，{has_refs} 条有关联需求"
                )
                await _push(
                    pct,
                    f"已完成 {completed_batches}/{total_batches} 批，"
                    f"本批 {len(batch_result)} 条用例，{has_refs} 条有关联需求"
                )

            if not all_mappings:
                await _push(0, "映射失败，请稍后重试", error=True)
                return

            await _push(95, f"全部 {total_batches} 批完成，正在保存映射结果...")
            mapped_at = _dt.utcnow().isoformat() + "Z"
            record.traceability_data = {"mapped_at": mapped_at, "mappings": all_mappings}
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(record, "traceability_data")
            await db.commit()

            logger.info(f"用例-需求映射完成: record_id={record_id}，{len(all_mappings)} 条用例已映射")
            await ws_manager.broadcast(
                {"type": "trac_map_done", "record_id": record_id,
                 "case_count": len(all_mappings), "req_count": len(requirements),
                 "mapped_at": mapped_at},
                client_id=ws_client,
            )

    finally:
        async with _trac_lock:
            if _trac_running.get((record_id, username)) == 'map':
                _trac_running.pop((record_id, username), None)


@router.post("/ai-cases/{record_id}/map-cases-to-reqs")
@limiter.limit("3/minute")
async def map_cases_to_requirements(
    request: Request,
    record_id: int,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """对现有用例做需求映射（后台任务，进度通过 WebSocket trac_gen 推送）。"""
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")
    if not (record.requirements_data or {}).get("requirements"):
        raise HTTPException(status_code=400, detail="请先调用「提取需求」接口，生成需求列表后再进行映射")
    async with _trac_lock:
        _trac_running[(record_id, current_user.username)] = 'map'
    background_tasks.add_task(_do_map_cases_bg, record_id, current_user.username)
    return {"record_id": record_id, "status": "mapping", "message": "映射任务已启动，请通过 WebSocket 接收进度"}


# ── 需求追踪：追踪矩阵 ───────────────────────────────────────────────────────

@router.get("/ai-cases/{record_id}/traceability")
async def get_traceability(record_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """返回完整需求-用例追踪矩阵。"""
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")

    requirements_data = record.requirements_data or {}
    traceability_data = record.traceability_data or {}
    requirements = requirements_data.get("requirements", [])
    mappings = traceability_data.get("mappings", [])

    if not requirements:
        return {
            "ready":        False,
            "extracted_at": None,
            "mapped_at":    None,
            "requirements": [],
            "message":      "请先提取需求条目",
        }

    # 有需求但尚未映射：返回需求列表让前端正确恢复状态，ready=False
    if not traceability_data.get("mapped_at"):
        return {
            "ready":        False,
            "extracted_at": requirements_data.get("extracted_at"),
            "mapped_at":    None,
            "requirements": requirements,
            "matrix":       [],
            "orphan_cases": [],
            "summary":      {"total": len(requirements), "covered": 0,
                             "insufficient": 0, "uncovered": len(requirements), "coverage_rate": 0},
        }

    # case_id → req_refs 索引
    case_to_reqs: dict = {m["case_id"]: m.get("req_refs", []) for m in mappings}

    # req_id → 覆盖用例列表 索引
    modules = (record.cases_data or {}).get("modules", [])
    all_cases: dict = {}
    for mod in modules:
        for case in mod.get("cases", []):
            if case.get("status") != "deprecated":
                cid = case.get("id", "")
                all_cases[cid] = {
                    "id":       cid,
                    "name":     case.get("name", ""),
                    "module":   mod.get("name", ""),
                    "priority": case.get("priority", "P1"),
                    "req_refs": case_to_reqs.get(cid, []),
                }

    req_to_cases: dict = {r["id"]: [] for r in requirements}
    for cid, info in all_cases.items():
        for req_id in info["req_refs"]:
            if req_id in req_to_cases:
                req_to_cases[req_id].append({
                    "case_id":  cid,
                    "name":     info["name"],
                    "priority": info["priority"],
                })

    # 构建矩阵行
    matrix_rows = []
    for req in requirements:
        req_id = req["id"]
        linked = req_to_cases.get(req_id, [])
        count  = len(linked)
        status = "uncovered" if count == 0 else ("insufficient" if count == 1 else "covered")
        matrix_rows.append({
            "req_id":      req_id,
            "module":      req.get("module", ""),
            "title":       req.get("title", ""),
            "description": req.get("description", ""),
            "priority":    req.get("priority", "P1"),
            "case_count":  count,
            "status":      status,   # covered / insufficient / uncovered
            "cases":       linked,
        })

    total        = len(requirements)
    covered      = sum(1 for r in matrix_rows if r["status"] == "covered")
    insufficient = sum(1 for r in matrix_rows if r["status"] == "insufficient")
    uncovered    = sum(1 for r in matrix_rows if r["status"] == "uncovered")

    # 用例视角：未关联任何需求的用例
    orphan_cases = [
        {"case_id": cid, "name": info["name"], "module": info["module"]}
        for cid, info in all_cases.items()
        if not info["req_refs"]
    ]

    return {
        # ready 仅当映射真正执行过（mapped_at 有值）才为 True
        # 避免前端轮询在提取完成后误判"映射完成"
        "ready":        bool(traceability_data.get("mapped_at")),
        "extracted_at": requirements_data.get("extracted_at"),
        "mapped_at":    traceability_data.get("mapped_at"),
        "requirements": requirements,
        "summary": {
            "total":         total,
            "covered":       covered,
            "insufficient":  insufficient,
            "uncovered":     uncovered,
            "coverage_rate": round((covered + insufficient) / total * 100, 1) if total else 0,
        },
        "matrix":       matrix_rows,
        "orphan_cases": orphan_cases,
    }


# ── 需求追踪：分析覆盖缺口 ───────────────────────────────────────────────────

@router.post("/ai-cases/{record_id}/analyze-gap")
async def analyze_coverage_gap(record_id: int, data: dict, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    """
    分析指定需求的测试覆盖缺口。
    body: { req_id: str }
    返回：缺失维度列表 + 补充建议
    """
    from skills.ai_case_generator import ai_case_generator
    from skills.prompt_loader import get_system, render_user
    import json as _json

    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")

    req_id = data.get("req_id", "")
    if not req_id:
        raise HTTPException(status_code=400, detail="请提供 req_id")

    # 找到需求信息
    requirements = (record.requirements_data or {}).get("requirements", [])
    req = next((r for r in requirements if r["id"] == req_id), None)
    if not req:
        raise HTTPException(status_code=404, detail=f"需求 {req_id} 不存在")

    # 找到该需求已有的用例（从 traceability 反查）
    mappings = (record.traceability_data or {}).get("mappings", [])
    covered_case_ids = {
        m["case_id"] for m in mappings
        if req_id in m.get("req_refs", [])
    }
    # 从 cases_data 里取用例详情
    modules = (record.cases_data or {}).get("modules", [])
    existing_cases = []
    for mod in modules:
        for case in mod.get("cases", []):
            if case.get("id") in covered_case_ids and case.get("status") != "deprecated":
                existing_cases.append(case)

    existing_cases_text = "\n".join(
        f"  {c.get('id')} | {c.get('name')} | {c.get('test_method','')}"
        for c in existing_cases
    ) or "  （暂无关联用例）"

    system_prompt = get_system("ai_case_gen.yaml", "analyze_coverage_gap")
    user_prompt = render_user("ai_case_gen.yaml", "analyze_coverage_gap",
                              req_id=req_id,
                              req_title=req.get("title", ""),
                              req_description=req.get("description", ""),
                              req_priority=req.get("priority", "P1"),
                              existing_cases_text=existing_cases_text)
    try:
        raw = await ai_case_generator._run_claude_subprocess(system_prompt, user_prompt, timeout_secs=90)
        gap_data = _json.loads(raw)
    except _json.JSONDecodeError as e:
        logger.error(f"缺口分析返回非法 JSON: {e}")
        raise HTTPException(status_code=500, detail="AI 返回格式异常，请稍后重试")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("缺口分析失败: record_id={}, req_id={}", record_id, req_id)
        raise HTTPException(status_code=500, detail="缺口分析失败，请稍后重试")

    return {
        "req_id":                req_id,
        "req_title":             req.get("title", ""),
        "existing_case_count":   len(existing_cases),
        "missing_dimensions":    gap_data.get("missing_dimensions", []),
        "supplement_suggestion": gap_data.get("supplement_suggestion", ""),
    }


# ── 需求追踪：生成补充用例（后台任务） ───────────────────────────────────────

async def _do_supplement_cases_bg(record_id: int, req_id: str, missing_dimensions: list, username: str = "") -> None:
    """后台生成补充用例，完成后通过 WebSocket 推送。"""
    from tools.database import async_session_maker
    from skills.ai_case_generator import ai_case_generator
    from skills.prompt_loader import get_system, render_user
    from sqlalchemy.orm.attributes import flag_modified
    import json as _json
    import re as _re
    import asyncio as _asyncio

    ws_client = f"trac_gen_{record_id}_{username}" if username else "trac_gen"

    async def _push(pct: int, stage: str, **kwargs):
        await ws_manager.broadcast(
            {"type": "trac_gen_progress", "percent": pct, "stage": stage, **kwargs},
            client_id=ws_client,
        )

    async with async_session_maker() as db:
        result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
        record = result.scalar_one_or_none()
        if not record:
            await _push(0, "记录不存在", error=True)
            return

        requirements = (record.requirements_data or {}).get("requirements", [])
        req = next((r for r in requirements if r["id"] == req_id), None)
        if not req:
            await _push(0, f"需求 {req_id} 不存在", error=True)
            return

        # 已有用例文本
        mappings = (record.traceability_data or {}).get("mappings", [])
        covered_ids = {m["case_id"] for m in mappings if req_id in m.get("req_refs", [])}
        modules = (record.cases_data or {}).get("modules", [])
        existing_cases = []
        for mod in modules:
            for case in mod.get("cases", []):
                if case.get("id") in covered_ids and case.get("status") != "deprecated":
                    existing_cases.append(case)

        existing_cases_text = "\n".join(
            f"  {c.get('id')} | {c.get('name')}"
            for c in existing_cases
        ) or "  （暂无）"

        missing_dimensions_text = "\n".join(
            f"  - {d['dimension']}：{d['reason']}\n    举例：{'; '.join(d.get('examples', []))}"
            for d in missing_dimensions
        )

        # 从 doc_content 中定位需求上下文
        doc_content = record.doc_content or ""
        doc_context = ""
        if doc_content:
            keywords = [req.get("title", ""), req_id, req.get("module", "")]
            for kw in keywords:
                if kw and len(kw) >= 2:
                    idx = doc_content.find(kw)
                    if idx != -1:
                        start = max(0, idx - 200)
                        end = min(len(doc_content), idx + 1000)
                        doc_context = doc_content[start:end]
                        break
            if not doc_context:
                doc_context = doc_content[:2000]

        await _push(30, f"正在为需求「{req.get('title', req_id)}」生成补充用例...")

        # AI 单次调用，加心跳避免进度卡死
        _stop_heartbeat = _asyncio.Event()
        async def _heartbeat():
            pct = 33
            stages = [
                "正在分析需求覆盖缺口...",
                "正在构建测试场景...",
                "正在生成测试步骤...",
                "正在完善预期结果...",
                "即将完成，请稍候...",
            ]
            idx = 0
            while not _stop_heartbeat.is_set() and pct < 88:
                await _asyncio.sleep(2)
                if _stop_heartbeat.is_set():
                    break
                pct = min(pct + 4, 88)
                await _push(pct, stages[min(idx, len(stages) - 1)])
                idx += 1
        heartbeat_task = _asyncio.create_task(_heartbeat())

        system_prompt = get_system("ai_case_gen.yaml", "generate_supplement_cases")
        # 补充用例也属于「用例设计」，必须应用已启用技能的方法论
        system_prompt = ai_case_generator._inject_methodology(
            system_prompt, "case_generation", ai_case_generator._HDR_CASE
        )
        user_prompt = render_user("ai_case_gen.yaml", "generate_supplement_cases",
                                  req_id=req_id,
                                  req_title=req.get("title", ""),
                                  req_description=req.get("description", ""),
                                  req_priority=req.get("priority", "P1"),
                                  existing_cases_text=existing_cases_text,
                                  missing_dimensions_text=missing_dimensions_text,
                                  doc_context=doc_context)
        try:
            raw = await ai_case_generator._run_claude_subprocess(system_prompt, user_prompt, timeout_secs=120)
            # 清理步骤前缀
            _step_prefix = _re.compile(r'^\s*\d+\.\s*')
            new_cases_raw = _json.loads(raw).get("cases", [])
            for case in new_cases_raw:
                if isinstance(case.get("steps"), list):
                    case["steps"] = [_step_prefix.sub('', str(s)) for s in case["steps"]]
        except Exception as e:
            logger.exception("补充用例生成失败: record_id={}, req_id={}", record_id, req_id)
            await _push(0, f"生成失败: {e}", error=True)
            return
        finally:
            _stop_heartbeat.set()
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except _asyncio.CancelledError:
                pass

        if not new_cases_raw:
            await _push(0, "AI 未能生成补充用例，请稍后重试", error=True)
            return

        # 找到目标模块（用需求的 module 字段）
        target_module_name = req.get("module", "通用")
        cases_data = dict(record.cases_data or {})
        mods = list(cases_data.get("modules", []))
        target_mod = next((m for m in mods if m["name"] == target_module_name), None)
        if not target_mod:
            target_mod = {"name": target_module_name, "cases": []}
            mods.append(target_mod)

        # 生成唯一 ID
        all_nums = []
        prefix_map = {
            "登录": "LOGIN", "注册": "REG", "用户": "USER", "权限": "AUTH",
            "支付": "PAY", "订单": "ORDER", "会员": "MEMBER", "首页": "HOME",
        }
        mod_prefix = next(
            (v for k, v in prefix_map.items() if k in target_module_name), None
        ) or "".join(c for c in target_module_name if c.strip())[:4].upper() or "SUP"

        for mod in mods:
            for c in mod.get("cases", []):
                cid = c.get("id", "")
                if cid.startswith(mod_prefix + "-"):
                    try:
                        all_nums.append(int(cid.split("-")[-1]))
                    except ValueError:
                        pass
        next_num = max(all_nums, default=0) + 1

        added_cases = []
        for case in new_cases_raw:
            case["id"] = f"{mod_prefix}-SUP-{next_num:03d}"
            case["is_supplement"] = True   # 标记为补充用例
            next_num += 1
            target_mod["cases"].append(case)
            added_cases.append({"id": case["id"], "name": case["name"]})

        cases_data["modules"] = mods
        record.cases_data = cases_data
        record.case_count = sum(len(m.get("cases", [])) for m in mods)
        flag_modified(record, "cases_data")

        # 更新 traceability_data：给新用例加映射
        trac = dict(record.traceability_data or {"mapped_at": "", "mappings": []})
        existing_mappings = list(trac.get("mappings", []))
        for case in new_cases_raw:
            existing_mappings.append({"case_id": case["id"], "req_refs": [req_id]})
        trac["mappings"] = existing_mappings
        record.traceability_data = trac
        flag_modified(record, "traceability_data")

        await db.commit()
        logger.info(f"补充用例生成完成: record_id={record_id}, req_id={req_id}, 新增 {len(added_cases)} 条")

        await _push(95, f"已生成 {len(added_cases)} 条补充用例，正在保存...")
        await ws_manager.broadcast(
            {"type": "trac_supplement_done", "record_id": record_id,
             "req_id": req_id, "added": added_cases, "count": len(added_cases)},
            client_id=ws_client,
        )


@router.post("/ai-cases/{record_id}/supplement-cases")
@limiter.limit("5/minute")
async def supplement_cases(
    request: Request,
    record_id: int,
    data: dict,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    针对覆盖不足的需求生成补充用例（后台任务）。
    body: { req_id: str, missing_dimensions: [...] }
    """
    result = await db.execute(select(AICaseFile).where(AICaseFile.id == record_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    await check_access(db, record, current_user, "AI用例")

    req_id = data.get("req_id", "")
    missing_dimensions = data.get("missing_dimensions", [])
    if not req_id:
        raise HTTPException(status_code=400, detail="请提供 req_id")

    background_tasks.add_task(_do_supplement_cases_bg, record_id, req_id, missing_dimensions, current_user.username)
    return {"record_id": record_id, "req_id": req_id, "status": "generating",
            "message": "补充用例生成任务已启动，请通过 WebSocket 接收进度"}
