"""
测试计划路由
  - /test-plans/*
"""
from fastapi import APIRouter, HTTPException, Depends, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from typing import List, Optional
from loguru import logger

from tools.database import (
    get_db, ApiCase, ApiProject, ApiTestReport,
    TestPlan, TestPlanStep, TestPlanReport, User, CustomScript,
)
from api.auth import get_current_user, check_workspace_member, check_access
from api.websocket_manager import ws_manager
from tools.alerter import fire_alert
# 辅助函数由 api_test.py 提供（避免重复定义）
from api.routes.api_test import (
    _plan_dict, _step_dict, _plan_report_dict, _md_to_html,
)

router = APIRouter()

@router.get("/test-plans")
async def list_test_plans(workspace_id: int = None, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    stmt = select(TestPlan).order_by(TestPlan.created_at.desc())
    if current_user.role != "admin":
        from sqlalchemy import false as sql_false
        from tools.database import ProjectMember
        from sqlalchemy import select as _sel
        if workspace_id is None:
            stmt = stmt.where(sql_false())
        else:
            m = await db.execute(_sel(ProjectMember).where(
                ProjectMember.project_id == workspace_id,
                ProjectMember.username == current_user.username,
            ))
            if not m.scalar_one_or_none():
                stmt = stmt.where(sql_false())
            else:
                stmt = stmt.where(TestPlan.workspace_id == workspace_id)
    plans = (await db.execute(stmt)).scalars().all()
    if not plans:
        return []
    # 一次 GROUP BY 查询所有计划的步骤数，避免 N+1
    from sqlalchemy import func
    plan_ids = [p.id for p in plans]
    step_counts_rows = (await db.execute(
        select(TestPlanStep.plan_id, func.count(TestPlanStep.id).label("cnt"))
        .where(TestPlanStep.plan_id.in_(plan_ids))
        .group_by(TestPlanStep.plan_id)
    )).all()
    step_count_map = {row.plan_id: row.cnt for row in step_counts_rows}
    result = []
    for p in plans:
        d = _plan_dict(p)
        d["step_count"] = step_count_map.get(p.id, 0)
        result.append(d)
    return result


@router.post("/test-plans")
async def create_test_plan(data: dict, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    name = (data.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="计划名称不能为空")
    ws_id = data.get("workspace_id")
    if ws_id:
        await check_workspace_member(db, ws_id, current_user, "创建测试计划")
    plan = TestPlan(
        name=name, description=data.get("description", ""),
        project_id=data.get("project_id"), proxy_url=data.get("proxy_url", ""),
        hosts_map=data.get("hosts_map", ""), status="pending",
        workspace_id=data.get("workspace_id"),
        created_by=current_user.username,
    )
    db.add(plan)
    await db.flush()
    for idx, s in enumerate(data.get("steps") or []):
        db.add(TestPlanStep(
            plan_id=plan.id, case_id=s.get("case_id"), case_project_id=s.get("case_project_id"),
            sort_order=s.get("sort_order", idx), enabled=s.get("enabled", True),
            dataset_id=s.get("dataset_id"),
        ))
    await db.commit()
    await db.refresh(plan)
    return _plan_dict(plan)


@router.get("/test-plans/{plan_id}")
async def get_test_plan(plan_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    plan = (await db.execute(select(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="测试计划不存在")
    await check_access(db, plan, current_user, "测试计划")
    steps_rows = (await db.execute(
        select(TestPlanStep).where(TestPlanStep.plan_id == plan_id).order_by(TestPlanStep.sort_order)
    )).scalars().all()
    case_ids    = [s.case_id for s in steps_rows]
    project_ids = list({s.case_project_id for s in steps_rows if s.case_project_id})
    cases_map, projects_map = {}, {}
    if case_ids:
        cases_map = {c.id: c for c in (await db.execute(select(ApiCase).where(ApiCase.id.in_(case_ids)))).scalars().all()}
    if project_ids:
        projects_map = {p.id: p for p in (await db.execute(select(ApiProject).where(ApiProject.id.in_(project_ids)))).scalars().all()}
    steps = [
        _step_dict(
            s,
            case_name=getattr(cases_map.get(s.case_id), "name", f"[用例#{s.case_id}]"),
            module=getattr(cases_map.get(s.case_id), "module", "") or "",
            project_name=getattr(projects_map.get(s.case_project_id), "name", "") or "",
        )
        for s in steps_rows
    ]
    await _attach_dataset_info(db, steps, cases_map)
    return _plan_dict(plan, steps)


async def _attach_dataset_info(db: AsyncSession, steps: List[dict], cases_map: dict) -> None:
    """把步骤绑定的数据集、以及用例默认数据集的名称与行数回填到步骤上。

    没绑数据集的步骤在执行时会回退到用例默认数据集，前端不知道这条规则就会
    把它显示成“只跑一次”；带上行数还能一眼看出这一步实际会发起多少次请求。
    """
    from tools.database import ApiDataset

    for s in steps:
        s["case_dataset_id"] = getattr(cases_map.get(s["case_id"]), "dataset_id", None)
    ids = {s["dataset_id"] for s in steps if s.get("dataset_id")}
    ids |= {s["case_dataset_id"] for s in steps if s.get("case_dataset_id")}
    info = {}
    if ids:
        rows = (await db.execute(
            select(ApiDataset).where(ApiDataset.id.in_(list(ids)))
        )).scalars().all()
        info = {d.id: d for d in rows}
    for s in steps:
        # 查不到就是已被删除，前端靠空名提示用户重选
        d = info.get(s.get("dataset_id"))
        s["dataset_name"] = (d.name if d else "") or ""
        s["dataset_rows"] = (d.row_count if d else 0) or 0
        cd = info.get(s.get("case_dataset_id"))
        s["case_dataset_name"] = (cd.name if cd else "") or ""
        s["case_dataset_rows"] = (cd.row_count if cd else 0) or 0


@router.put("/test-plans/{plan_id}")
async def update_test_plan(plan_id: int, data: dict, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    from datetime import datetime as _dt
    plan = (await db.execute(select(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="测试计划不存在")
    await check_access(db, plan, current_user, "测试计划")
    for field in ("name", "description", "project_id", "proxy_url", "hosts_map",
                  "cron_expr", "cron_enabled"):
        if field in data:
            setattr(plan, field, data[field])
    # 通知配置单独走校验：webhook 地址与事件名不能不经检查直接入库
    try:
        if "notify_enabled" in data:
            plan.notify_enabled = bool(data["notify_enabled"])
        if "notify_webhook_url" in data:
            plan.notify_webhook_url = normalize_webhook_url(data["notify_webhook_url"])
        if "notify_webhook_type" in data:
            plan.notify_webhook_type = normalize_webhook_type(data["notify_webhook_type"])
        if "notify_events" in data:
            plan.notify_events = normalize_notify_events(data["notify_events"])
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    plan.updated_at = _dt.utcnow()
    await db.commit()
    await db.refresh(plan)
    # 更新 Cron 调度（如有变化）
    from api.scheduler import refresh_plan_schedule
    await refresh_plan_schedule(plan)
    return _plan_dict(plan)


@router.delete("/test-plans/{plan_id}")
async def delete_test_plan(plan_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    from sqlalchemy import delete as sql_delete
    plan = (await db.execute(select(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="测试计划不存在")
    await check_access(db, plan, current_user, "测试计划")
    await db.execute(sql_delete(TestPlanStep).where(TestPlanStep.plan_id == plan_id))
    await db.execute(sql_delete(TestPlanReport).where(TestPlanReport.plan_id == plan_id))
    await db.delete(plan)
    await db.commit()
    return {"message": f"测试计划 '{plan.name}' 已删除"}


@router.post("/test-plans/{plan_id}/steps")
async def add_plan_steps(
    plan_id: int, data: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from sqlalchemy import delete as sql_delete
    from datetime import datetime as _dt
    plan = (await db.execute(select(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="测试计划不存在")
    await check_access(db, plan, current_user, "测试计划")
    if data.get("replace", False):
        await db.execute(sql_delete(TestPlanStep).where(TestPlanStep.plan_id == plan_id))
    for idx, s in enumerate(data.get("steps") or []):
        db.add(TestPlanStep(
            plan_id=plan_id, case_id=s.get("case_id"), case_project_id=s.get("case_project_id"),
            sort_order=s.get("sort_order", idx), enabled=s.get("enabled", True),
            dataset_id=s.get("dataset_id"),
        ))
    plan.updated_at = _dt.utcnow()
    await db.commit()
    return {"message": "步骤已保存"}


@router.delete("/test-plans/{plan_id}/steps/{step_id}")
async def delete_plan_step(
    plan_id: int, step_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    s = (await db.execute(
        select(TestPlanStep).where(TestPlanStep.id == step_id, TestPlanStep.plan_id == plan_id)
    )).scalar_one_or_none()
    if not s:
        raise HTTPException(status_code=404, detail="步骤不存在")
    # 校验对所属计划的访问权限
    plan = (await db.execute(select(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
    if plan:
        await check_access(db, plan, current_user, "测试计划")
    await db.delete(s)
    await db.commit()
    return {"message": "步骤已删除"}


@router.post("/test-plans/{plan_id}/run")
async def run_test_plan(
    plan_id: int, background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db), force: bool = False,
    current_user: User = Depends(get_current_user),
):
    from datetime import datetime as _dt
    plan = (await db.execute(select(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="测试计划不存在")
    await check_access(db, plan, current_user, "测试计划")
    if plan.status == "running" and not force:
        raise HTTPException(status_code=409, detail="计划正在执行中，如需强制重跑请传 force=true")
    plan.status = "running"
    plan.updated_at = _dt.utcnow()
    await db.commit()
    background_tasks.add_task(_execute_plan_bg, plan_id, executed_by=current_user.username)
    return {"message": "测试计划已开始执行", "plan_id": plan_id}


# ── CI/CD Webhook 触发 ────────────────────────────────────────────────────────

@router.post("/test-plans/{plan_id}/trigger")
async def trigger_test_plan(
    plan_id: int,
    background_tasks: BackgroundTasks,
    token: str,                          # ?token=xxx 查询参数，无需 JWT
    force: bool = False,
    callback_url: Optional[str] = None,  # 执行完成后回调的 URL（可选）
    db: AsyncSession = Depends(get_db),
):
    """
    CI/CD Webhook 触发接口，无需 JWT，用 token 鉴权。

    用法（Jenkins / GitHub Actions）：
        curl -X POST "http://your-host:4000/api/v1/test-plans/{plan_id}/trigger?token=xxx"
        curl -X POST "...?token=xxx&callback_url=https://ci.example.com/hook"

    token 通过 PUT /test-plans/{plan_id}/webhook-token 获取。
    """
    plan = (await db.execute(select(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="测试计划不存在")
    # token 鉴权：未配置 token 或 token 不匹配均拒绝
    if not plan.webhook_token or plan.webhook_token != token:
        raise HTTPException(status_code=401, detail="无效的 webhook token")
    if plan.status == "running" and not force:
        raise HTTPException(status_code=409, detail="计划正在执行中，如需强制重跑请传 force=true")

    from datetime import datetime as _dt
    plan.status = "running"
    plan.updated_at = _dt.utcnow()
    await db.commit()
    background_tasks.add_task(_execute_plan_bg, plan_id, callback_url=callback_url, executed_by="webhook")
    logger.info(f"[webhook] 计划 {plan_id}「{plan.name}」由 CI/CD 触发")
    return {
        "message": "测试计划已由 webhook 触发",
        "plan_id": plan_id,
        "plan_name": plan.name,
    }


@router.put("/test-plans/{plan_id}/webhook-token")
async def set_webhook_token(
    plan_id: int,
    data: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    生成或更新 webhook token。
    body: {} 表示自动生成新 token；{"token": "your-token"} 表示手动指定。
    """
    import secrets
    plan = (await db.execute(select(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="测试计划不存在")
    await check_access(db, plan, current_user, "测试计划")

    new_token = data.get("token") or secrets.token_urlsafe(32)
    if len(new_token) < 16:
        raise HTTPException(status_code=400, detail="token 长度不能少于 16 个字符")

    plan.webhook_token = new_token
    await db.commit()
    return {
        "plan_id": plan_id,
        "webhook_token": new_token,
        "trigger_url": f"/api/v1/test-plans/{plan_id}/trigger?token={new_token}",
    }


@router.delete("/test-plans/{plan_id}/webhook-token")
async def revoke_webhook_token(
    plan_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """撤销 webhook token，撤销后 CI/CD 触发将返回 401。"""
    plan = (await db.execute(select(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="测试计划不存在")
    await check_access(db, plan, current_user, "测试计划")
    plan.webhook_token = None
    await db.commit()
    return {"message": "webhook token 已撤销", "plan_id": plan_id}


@router.post("/test-plans/{plan_id}/notify-test")
async def test_plan_notify(
    plan_id: int,
    data: Optional[dict] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """真发一张测试卡片，验证 webhook 地址与机器人是否可用。

    body 可带未保存的草稿 {notify_webhook_url, notify_webhook_type}，便于“先试后存”；
    不传则用库里已保存的配置（再空则回退全局 ALERT_WEBHOOK_*）。
    卡片里附的链接用最近一份报告的真实签名令牌，顺带验证“点开能不能看”。
    """
    import asyncio
    from tools.alerter import send_card

    plan = (await db.execute(select(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="测试计划不存在")
    await check_access(db, plan, current_user, "测试计划")

    cfg = snapshot_notify_config(plan)
    draft = data or {}
    try:
        if draft.get("notify_webhook_url") is not None:
            cfg["webhook_url"] = normalize_webhook_url(draft.get("notify_webhook_url"))
        if draft.get("notify_webhook_type") is not None:
            cfg["webhook_type"] = normalize_webhook_type(draft.get("notify_webhook_type"))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

    url, wtype = resolve_notify_target(cfg)
    if not url:
        raise HTTPException(status_code=400, detail="未配置 Webhook 地址（计划级与全局 ALERT_WEBHOOK_URL 均为空）")

    latest = (await db.execute(
        select(TestPlanReport).where(TestPlanReport.plan_id == plan_id)
        .order_by(TestPlanReport.id.desc()).limit(1)
    )).scalars().first()

    card = build_plan_notify(
        "success", plan_name=f"{plan.name}（测试消息）",
        total=3, passed=3, failed=0, pass_rate=100.0,
        executed_by=current_user.username, report_id=latest.id if latest else None,
        step_results=[],
    )
    if not latest:
        card["body"] += "\n\n> 该计划还没有执行记录，本次测试消息不带报告链接"

    try:
        # send_card 会抛出真实错误（fire_alert 会把错误吐成日志），这里需要把原因回给界面
        await asyncio.to_thread(send_card, card["title"], card["body"], url, wtype,
                                buttons=card["buttons"] or None, template=card["template"])
    except Exception as e:
        logger.warning(f"[plan_notify] 计划 {plan_id} 测试推送失败 ({wtype}): {e}")
        return {"success": False, "webhook_type": wtype, "detail": str(e)[:300]}
    return {"success": True, "webhook_type": wtype, "has_report_link": bool(card["buttons"]),
            "detail": "已推送到群，请去飞书/钉钉查看卡片效果"}


# ── IM 群机器人通知（飞书 / 钉钉 / 企业微信）───────────────────────────────

_NOTIFY_TYPES = ("feishu", "dingtalk", "wecom")
_NOTIFY_EVENTS = ("start", "success", "failed", "aborted")
# 未显式配事件时只推执行结果，“开始执行”默认不打扰（CI 高频触发时会刷屏）
_DEFAULT_NOTIFY_EVENTS = ("success", "failed", "aborted")
_EVENT_BY_STATUS = {"passed": "success", "success": "success", "failed": "failed", "aborted": "aborted"}
_EVENT_LABEL = {"start": "开始执行", "success": "执行通过", "failed": "执行失败", "aborted": "执行中断"}


def normalize_notify_events(raw) -> str:
    """把前端传的事件列表（list 或逗号串）收敛为白名单内的逗号串。非法事件名直接报错。"""
    if raw is None:
        return ""
    items = [str(x) for x in raw] if isinstance(raw, (list, tuple)) else str(raw).split(",")
    out, seen = [], set()
    for item in items:
        e = item.strip().lower()
        if not e:
            continue
        if e not in _NOTIFY_EVENTS:
            raise ValueError(f"不支持的通知事件：{e}（可选 {'/'.join(_NOTIFY_EVENTS)}）")
        if e not in seen:
            seen.add(e)
            out.append(e)
    return ",".join(out)


def normalize_webhook_url(raw) -> str:
    """校验机器人地址：只允许 http(s)，限制长度（列宽度 512）。"""
    url = (raw or "").strip()
    if not url:
        return ""
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("Webhook 地址必须以 http:// 或 https:// 开头")
    if len(url) > 500:
        raise ValueError("Webhook 地址过长（上限 500 字符）")
    return url


def normalize_webhook_type(raw) -> str:
    """机器人类型只收三个已知值；空串表示“跟随全局配置”。"""
    t = (raw or "").strip().lower()
    if t and t not in _NOTIFY_TYPES:
        raise ValueError(f"不支持的通知类型：{t}（可选 {'/'.join(_NOTIFY_TYPES)}）")
    return t


def snapshot_notify_config(plan) -> dict:
    """在 ORM 会话内把通知配置取成普通字典带出——后台任务跳出一个 session 后再访问
    属性会触发懒加载并抛异常，所以必须提前取平。"""
    return {
        "enabled": True if plan.notify_enabled is None else bool(plan.notify_enabled),
        "webhook_url": plan.notify_webhook_url or "",
        "webhook_type": plan.notify_webhook_type or "",
        "events": plan.notify_events or "",
    }


def should_notify(cfg: Optional[dict], event: str) -> bool:
    """事件过滤：总开关关闭或事件未订阅则不推。"""
    if not cfg or not cfg.get("enabled", True):
        return False
    events = [e.strip() for e in (cfg.get("events") or "").split(",") if e.strip()]
    return event in (events or _DEFAULT_NOTIFY_EVENTS)


def resolve_notify_target(cfg: Optional[dict]) -> tuple:
    """计划级配置优先，留空回退全局 ALERT_WEBHOOK_*，实现“不同计划发不同群”。"""
    from tools.config import settings
    cfg = cfg or {}
    url = (cfg.get("webhook_url") or "").strip() or (settings.ALERT_WEBHOOK_URL or "")
    wtype = (cfg.get("webhook_type") or "").strip().lower() or (settings.ALERT_WEBHOOK_TYPE or "wecom").lower()
    return url, wtype


def build_report_links(report_id: Optional[int]) -> tuple:
    """返回 (只读报告页 URL, PDF 直链 URL)；未配 PUBLIC_BASE_URL 或无报告时返回空串。

    必须用 PUBLIC_BASE_URL 而不是请求里的 Host：通知卡片是在飞书里点开的，
    拼错地址（如容器内主机名、127.0.0.1）对用户就是死链。
    """
    from tools.config import settings
    from tools.share_token import RES_PLAN_REPORT, make_token
    base = (settings.PUBLIC_BASE_URL or "").rstrip("/")
    if not base or not report_id:
        return "", ""
    st = make_token(RES_PLAN_REPORT, report_id)
    return (f"{base}/share/plan-report/{report_id}?st={st}",
            f"{base}/api/v1/shared/plan-reports/{report_id}/pdf?st={st}")


def failure_lines(step_results: list, limit: int = 3) -> list:
    """卡片里只列前 N 条未通过步骤，剩下的折叠成一句；长错误切成单行防卡片膨胀。"""
    bad = [r for r in (step_results or []) if r.get("status") != "passed"]
    lines = []
    for r in bad[:limit]:
        err = " ".join(str(r.get("error") or "").split())
        seg = f"步骤{r.get('step', '?')} {r.get('case_name') or '-'}"
        if err:
            seg += f"：{err[:120]}"
        lines.append(f"- {seg}")
    if len(bad) > limit:
        lines.append(f"- …另有 {len(bad) - limit} 步未通过")
    return lines


def build_plan_notify(event: str, *, plan_name: str, total: int, passed: int, failed: int,
                      pass_rate: float, executed_by: str, report_id: Optional[int],
                      step_results: Optional[list] = None,
                      duration_ms: int = 0, with_links: bool = True) -> dict:
    """组装通知卡片内容（纯函数，不碰 DB / 不发送，便于离线回归）。

    返回 {title, body, buttons, template}；with_links=False 时不带按钮（用于共享链接
    不可用的场景），同时在正文里说明原因，别让收件人以为平台坏了。
    """
    from tools.alerter import TEMPLATE_BY_STATUS
    label = _EVENT_LABEL.get(event, event)
    icon = {"success": "✅", "failed": "❌", "aborted": "⚠️", "start": "🚀"}.get(event, "ℹ️")

    if event == "start":
        title = f"{icon} 测试计划开始执行 · {plan_name}"
        body = (
            f"> **计划**：{plan_name}\n\n"
            f"> **待执行**：共 {total} 步\n\n"
            f"> **触发者**：{executed_by or 'system'}"
        )
        return {"title": title, "body": body, "buttons": [], "template": "blue"}

    title = f"{icon} 测试计划{label} · {plan_name}"
    parts = [
        f"> **计划**：{plan_name}",
        f"> **结果**：{label}　通过率 {pass_rate}%",
        f"> **步骤**：共 {total} 步，通过 {passed}，未通过 {failed}",
    ]
    if duration_ms:
        parts.append(f"> **耗时**：{round(duration_ms / 1000, 1)}s")
    parts.append(f"> **触发者**：{executed_by or 'system'}")
    body = "\n\n".join(parts)

    bad = failure_lines(step_results or [])
    if bad:
        body += "\n\n**未通过步骤**\n" + "\n".join(bad)

    buttons = []
    if with_links and report_id:
        page_url, pdf_url = build_report_links(report_id)
        if page_url:
            buttons.append({"text": "查看报告", "url": page_url})
        if pdf_url:
            buttons.append({"text": "下载 PDF", "url": pdf_url})
        if not buttons:
            body += "\n\n> 未配置 PUBLIC_BASE_URL，本次通知不含报告直达链接"
    elif not report_id:
        body += "\n\n> 本次执行未能生成报告记录"

    return {
        "title": title, "body": body, "buttons": buttons,
        "template": TEMPLATE_BY_STATUS.get(event, "blue"),
    }


async def _notify_plan(event: str, notify_cfg: Optional[dict], **card_kwargs) -> None:
    """按计划级配置推送一张卡片；开关/事件不符则静默返回。

    fire_alert 是同步阻塞发送（最大 8s），放 to_thread 里跑，不要卡住事件循环；
    它内部失败只打日志，执行结果通知不能反过来把计划执行带崩。
    """
    import asyncio
    if not should_notify(notify_cfg, event):
        return
    url, wtype = resolve_notify_target(notify_cfg)
    if not url:
        logger.info(f"[plan_notify] 计划未配 webhook 且全局 ALERT_WEBHOOK_URL 为空，跳过 {event} 通知")
        return
    extra = dict(card_kwargs)
    link_plan_id = extra.pop("plan_id", None)
    card = build_plan_notify(event, **extra)
    # 防抖关闭（rate_limit=0）：这是每次执行的业务事件而不是重复报错，同一 report_id 不会重发；
    # 而 CI 连续失败时吞掉后几条反而会让人误判“已经修好了”
    await asyncio.to_thread(
        fire_alert, card["body"],
        title=card["title"], webhook=url, webhook_type=wtype,
        buttons=card["buttons"] or None, template=card["template"], rate_limit=0,
        fingerprint=f"plan_{event}_{link_plan_id}_{extra.get('report_id')}",
    )


async def _execute_plan_bg(plan_id: int, callback_url: Optional[str] = None, executed_by: str = ""):
    """后台执行测试计划：顺序执行 + 共享 var_store + 步骤级报告。
    callback_url：可选，执行完成后向该 URL 发送 POST 回调（用于 CI/CD 流水线状态通知）。
    """
    import httpx
    from sqlalchemy import select as _sel, or_
    from skills.api_executor import ApiExecutor
    from skills.param_resolver import flush_global_vars
    from datetime import datetime as _dt
    from tools.database import async_session_maker as _session_maker

    executor = ApiExecutor()
    step_results = []
    var_store: dict = {}
    final_status = "failed"
    plan_name = ""
    plan_workspace_id = None
    report_id = None
    plan_notify: dict = {}      # 计划级通知配置快照（session 内取好）
    aborted = False             # 执行中途抛异常，区别于“跑完了但有失败”

    try:
        steps_plain, cases_plain, projects_plain = [], {}, {}
        custom_scripts, scripts_by_project = [], {}

        async with _session_maker() as db:
            plan = (await db.execute(_sel(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
            if not plan:
                logger.warning(f"[plan_exec] 计划 {plan_id} 不存在")
                return
            plan_name           = plan.name
            plan_workspace_id   = plan.workspace_id
            plan_proxy_url      = plan.proxy_url or ""
            plan_hosts_map_text = plan.hosts_map or ""
            plan_notify         = snapshot_notify_config(plan)

            steps_rows = (await db.execute(
                _sel(TestPlanStep).where(TestPlanStep.plan_id == plan_id, TestPlanStep.enabled == True)
                .order_by(TestPlanStep.sort_order)
            )).scalars().all()

            if not steps_rows:
                plan.status = "passed"
                plan.updated_at = _dt.utcnow()
                await db.commit()
                await ws_manager.broadcast_to_workspace({"type": "plan_done", "plan_id": plan_id,
                                                "plan_name": plan_name,
                                                "total": 0, "passed": 0, "failed": 0, "pass_rate": 100, "status": "passed"},
                                                plan_workspace_id)
                return

            steps_plain = [{"case_id": s.case_id, "case_project_id": s.case_project_id,
                            "sort_order": s.sort_order, "dataset_id": s.dataset_id}
                           for s in steps_rows]
            project_ids = list({s["case_project_id"] for s in steps_plain if s["case_project_id"]})
            if project_ids:
                projs = (await db.execute(_sel(ApiProject).where(ApiProject.id.in_(project_ids)))).scalars().all()
                projects_plain = {p.id: {"id": p.id, "name": p.name, "base_url": p.base_url or "",
                                          "auth_type": p.auth_type or "none", "auth_config": p.auth_config or {},
                                          "global_headers": p.global_headers or {},
                                          "proxy_url": p.proxy_url or "", "hosts_map": p.hosts_map or ""}
                                  for p in projs}
            case_ids = [s["case_id"] for s in steps_plain]
            cases_rows = (await db.execute(_sel(ApiCase).where(ApiCase.id.in_(case_ids)))).scalars().all()
            cases_plain = {c.id: ApiExecutor._case_to_dict(c) for c in cases_rows}

            # 步骤绑了数据集就按行重复跑：这是“定时任务 / CI 也能跑参数化”的落地点 ——
            # cron 和 webhook 手上没有 multipart 文件，只能引用已入库的数据。
            # 步骤没绑时回退到用例自己的默认数据集。
            from tools.config import settings as _settings
            from skills.dataset_store import load_rows_map
            _ds_ids = []
            for st in steps_plain:
                c = cases_plain.get(st["case_id"]) or {}
                st["dataset_id"] = st.get("dataset_id") or c.get("dataset_id")
                if st["dataset_id"]:
                    _ds_ids.append(st["dataset_id"])
            _rows_map = await load_rows_map(db, _ds_ids)
            for st in steps_plain:
                _rows = _rows_map.get(st["dataset_id"]) or []
                # 入库行可能多于单次执行上限，截断保持与手动跑数据驱动一致的口径
                st["rows"] = _rows[:_settings.CSV_MAX_ROWS]

            all_pid = list({s["case_project_id"] for s in steps_plain if s["case_project_id"]})
            if plan.project_id and plan.project_id not in all_pid:
                all_pid.append(plan.project_id)
            scripts_rows = (await db.execute(
                _sel(CustomScript).where(or_(
                    CustomScript.project_id.in_(all_pid) if all_pid else False,
                    CustomScript.project_id == None,
                ))
            )).scalars().all()
            global_scripts = [{"name": s.name, "code": s.code} for s in scripts_rows if s.project_id is None]
            for s in scripts_rows:
                if s.project_id is None:
                    continue
                scripts_by_project.setdefault(s.project_id, []).append({"name": s.name, "code": s.code})
            for pid in all_pid:
                proj_scripts = scripts_by_project.get(pid, [])
                proj_names = {s["name"] for s in proj_scripts}
                scripts_by_project[pid] = proj_scripts + [s for s in global_scripts if s["name"] not in proj_names]

        total_steps = len(steps_plain)
        total_runs = sum(max(1, len(s.get("rows") or [])) for s in steps_plain)
        await _notify_plan("start", plan_notify, plan_id=plan_id, plan_name=plan_name,
                           total=total_steps, passed=0, failed=0, pass_rate=0,
                           executed_by=executed_by, report_id=None)
        for idx, step in enumerate(steps_plain):
            case_dict = cases_plain.get(step["case_id"])
            if not case_dict:
                step_results.append({"step": idx+1, "case_id": step["case_id"],
                                     "case_name": f"[用例#{step['case_id']} 不存在]",
                                     "status": "skipped", "error": "用例不存在",
                                     "duration_ms": 0, "assertions": [], "extracted_vars": {}, "response_preview": ""})
                continue
            proj           = projects_plain.get(step["case_project_id"], {})
            base_url       = (proj.get("base_url", "") or "").rstrip("/")
            auth_headers   = executor.build_auth_headers(proj) if proj else {}
            global_headers = proj.get("global_headers") or {}
            project_name   = proj.get("name", "")
            step_scripts   = scripts_by_project.get(step["case_project_id"], global_scripts)
            effective_proxy = plan_proxy_url or proj.get("proxy_url", "")
            from skills.api_executor import parse_hosts_map, make_transport, build_proxy_kwargs
            _proxy_kwargs = build_proxy_kwargs(effective_proxy)
            _hosts_map = {**parse_hosts_map(proj.get("hosts_map") or ""), **parse_hosts_map(plan_hosts_map_text)}
            _transport = make_transport(_hosts_map, verify=False)
            runs = step.get("rows") or []
            row_total = max(1, len(runs))
            await ws_manager.broadcast_all({"type": "plan_step_start", "plan_id": plan_id,
                                            "step": idx+1, "total": total_steps,
                                            "total_runs": total_runs, "row_total": row_total,
                                            "case_name": case_dict.get("name", "")})

            def _entry(result, r_i, row):
                return {"step": idx+1, "case_id": case_dict.get("id"),
                        "case_name": case_dict.get("name", ""), "module": case_dict.get("module", ""),
                        "project_name": project_name, "method": result.get("method", ""),
                        "url": result.get("url", ""), "status_code": result.get("status_code"),
                        "duration_ms": result.get("duration_ms", 0), "status": result.get("status", "failed"),
                        "assertions": result.get("assertions", []), "error": result.get("error", ""),
                        "extracted_vars": result.get("extracted_vars", {}),
                        "response_preview": result.get("response_preview", ""),
                        # 绑了数据集才有行号；单行时留 None，前端就不会多渲染一个“第 1/1 行”
                        "row_index": (r_i + 1) if row_total > 1 else None,
                        "row_total": row_total if row_total > 1 else None,
                        "dataset_id": step.get("dataset_id") if row_total > 1 else None,
                        "_csv_row": row}

            try:
                # client 放在行循环外层：一个数据集 500 行不该握 500 次手
                async with httpx.AsyncClient(transport=_transport, verify=False, timeout=30.0, **_proxy_kwargs) as client:
                    for r_i, row in enumerate(runs or [None]):
                        # 行变量只作用于本行。_run_case 会把提取的变量写回传进去的 dict，
                        # 所以给它一份副本，跑完再手动把 extracted_vars 并回共享池，
                        # 否则第 1 行提取的 userId 会漏进第 2 行，行与行就不独立了
                        scope = dict(var_store)
                        if row:
                            scope.update(row)
                        try:
                            result = await executor._run_case(
                                client, base_url, case_dict, auth_headers, global_headers,
                                var_store=scope, custom_scripts=step_scripts, project_name=project_name,
                            )
                        except Exception as row_err:
                            result = {"case_id": case_dict.get("id"), "case_name": case_dict.get("name", ""),
                                      "method": case_dict.get("method", ""), "url": base_url + case_dict.get("path", ""),
                                      "status_code": None, "duration_ms": 0, "status": "failed",
                                      "assertions": [], "error": str(row_err), "extracted_vars": {},
                                      "response_preview": ""}
                        for _k, _v in (result.get("extracted_vars") or {}).items():
                            var_store[_k] = _v
                        step_results.append(_entry(result, r_i, row))
                        await ws_manager.broadcast_all({"type": "plan_step_done", "plan_id": plan_id,
                                                        "step": idx+1, "total": total_steps,
                                                        "total_runs": total_runs,
                                                        "row": r_i + 1, "row_total": row_total,
                                                        "case_name": case_dict.get("name", ""),
                                                        "status": result.get("status"),
                                                        "duration_ms": result.get("duration_ms", 0),
                                                        "method": result.get("method", ""),
                                                        "status_code": result.get("status_code"),
                                                        "error": result.get("error", ""),
                                                        "var_store": dict(var_store)})
            except Exception as step_err:
                # 连 client 都建不起来（代理 / hosts 配置坏了等），整步记一条失败，
                # 不让一个步骤把后面的计划步骤全拖没
                logger.warning(f"[plan_exec] 步骤 {idx+1} 初始化失败: {step_err}")
                step_results.append(_entry({"status": "failed", "error": str(step_err)}, 0, None))
                await ws_manager.broadcast_all({"type": "plan_step_done", "plan_id": plan_id,
                                                "step": idx+1, "total": total_steps,
                                                "total_runs": total_runs,
                                                "row": 1, "row_total": 1,
                                                "case_name": case_dict.get("name", ""),
                                                "status": "failed", "duration_ms": 0,
                                                "method": "", "status_code": None,
                                                "error": str(step_err), "var_store": dict(var_store)})

        passed      = sum(1 for r in step_results if r["status"] == "passed")
        total       = len(step_results)
        failed_count = total - passed
        pass_rate   = round(passed / total * 100, 1) if total else 0
        final_status = "passed" if failed_count == 0 else "failed"

        async with _session_maker() as db:
            try:
                await flush_global_vars(source_project=f"plan:{plan_id}", workspace_id=plan_workspace_id)
            except Exception as fv_err:
                logger.warning(f"[plan_exec] flush_global_vars 失败: {fv_err}")
            report = TestPlanReport(plan_id=plan_id, plan_name=plan_name, total=total,
                                    passed=passed, failed=failed_count, pass_rate=pass_rate,
                                    details=step_results, var_snapshot=dict(var_store),
                                    created_by=executed_by or "")
            db.add(report)
            plan_upd = (await db.execute(_sel(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
            if plan_upd:
                plan_upd.status = final_status
                plan_upd.updated_at = _dt.utcnow()
            await db.commit()
            await db.refresh(report)
            report_id = report.id

    except Exception as e:
        logger.error(f"[plan_exec] 计划 {plan_id} 执行异常: {e}", exc_info=True)
        aborted = True
        try:
            async with _session_maker() as db:
                plan_upd = (await db.execute(_sel(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
                if plan_upd:
                    plan_upd.status = "failed"
                    plan_upd.updated_at = _dt.utcnow()
                    await db.commit()
        except Exception:
            pass

    passed      = sum(1 for r in step_results if r["status"] == "passed")
    total       = len(step_results)
    failed_count = total - passed
    pass_rate   = round(passed / total * 100, 1) if total else 0
    await ws_manager.broadcast_to_workspace({"type": "plan_done", "plan_id": plan_id, "plan_name": plan_name, "report_id": report_id,
                                    "total": total, "passed": passed, "failed": failed_count,
                                    "pass_rate": pass_rate, "status": final_status}, plan_workspace_id)

    # CI/CD 回调：执行完成后向 callback_url 发送 POST 通知
    if callback_url:
        import httpx as _httpx
        payload = {
            "plan_id": plan_id, "plan_name": plan_name,
            "status": final_status, "report_id": report_id,
            "total": total, "passed": passed, "failed": failed_count,
            "pass_rate": pass_rate,
        }
        try:
            async with _httpx.AsyncClient(timeout=10, verify=False) as _c:
                resp = await _c.post(callback_url, json=payload)
            logger.info(f"[webhook] 回调成功: {callback_url} → {resp.status_code}")
        except Exception as cb_err:
            logger.warning(f"[webhook] 回调失败: {callback_url} → {cb_err}")

    # 执行完成通知（飞书/钉钉/企微）：计划级 webhook 优先，事件开关按计划配置
    try:
        event = "aborted" if aborted else _EVENT_BY_STATUS.get(final_status, "failed")
        await _notify_plan(
            event, plan_notify,
            plan_id=plan_id, plan_name=plan_name or f"#{plan_id}",
            total=total, passed=passed, failed=failed_count, pass_rate=pass_rate,
            executed_by=executed_by, report_id=report_id, step_results=step_results,
            duration_ms=sum(int(r.get("duration_ms") or 0) for r in step_results),
        )
    except Exception as _notify_err:
        logger.warning(f"[plan_exec] 通知推送失败: {_notify_err}")


# ── 辅助：报告访问校验 ────────────────────────────────────────────────────────
async def _check_report_access(db: AsyncSession, report, current_user: User):
    """通过报告的 plan_id 追溯 TestPlan，校验工作空间访问权限。"""
    plan = (await db.execute(select(TestPlan).where(TestPlan.id == report.plan_id))).scalar_one_or_none()
    if plan:
        await check_access(db, plan, current_user, "测试报告")


@router.get("/test-plans/{plan_id}/reports")
async def list_plan_reports(plan_id: int, db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(get_current_user)):
    # 先校验计划访问权限
    plan = (await db.execute(select(TestPlan).where(TestPlan.id == plan_id))).scalar_one_or_none()
    if not plan:
        raise HTTPException(status_code=404, detail="测试计划不存在")
    await check_access(db, plan, current_user, "测试计划")
    rows = (await db.execute(
        select(TestPlanReport).where(TestPlanReport.plan_id == plan_id).order_by(TestPlanReport.id.desc())
    )).scalars().all()
    result = []
    for r in rows:
        d = _plan_report_dict(r)
        d.pop("details", None)
        result.append(d)
    return result


@router.get("/test-plans/reports/{report_id}")
async def get_plan_report(report_id: int, db: AsyncSession = Depends(get_db),
                          current_user: User = Depends(get_current_user)):
    r = (await db.execute(select(TestPlanReport).where(TestPlanReport.id == report_id))).scalar_one_or_none()
    if not r:
        raise HTTPException(status_code=404, detail="报告不存在")
    await _check_report_access(db, r, current_user)
    return _plan_report_dict(r)


@router.get("/test-plans/reports/{report_id}/pdf")
async def export_plan_report_pdf(report_id: int, db: AsyncSession = Depends(get_db),
                                 current_user: User = Depends(get_current_user)):
    """将测试计划报告导出为详细 PDF（登录态）。

    渲染逻辑在 api/report_render.py，与通知卡片里的签名直链共用；
    分享版见 GET /shared/plan-reports/{report_id}/pdf。
    """
    from api.report_render import plan_report_pdf_response

    r = (await db.execute(select(TestPlanReport).where(TestPlanReport.id == report_id))).scalar_one_or_none()
    if not r:
        raise HTTPException(status_code=404, detail="报告不存在")
    await _check_report_access(db, r, current_user)
    return await plan_report_pdf_response(_plan_report_dict(r), report_id, r.created_at)


@router.delete("/test-plans/reports/batch")
async def delete_plan_reports_batch(ids: List[int], db: AsyncSession = Depends(get_db),
                                   current_user: User = Depends(get_current_user)):
    from sqlalchemy import delete as sql_del
    if not ids:
        raise HTTPException(status_code=400, detail="未提供报告ID")
    # 校验所有报告所属计划的工作空间权限
    reports = (await db.execute(select(TestPlanReport).where(TestPlanReport.id.in_(ids)))).scalars().all()
    for r in reports:
        await _check_report_access(db, r, current_user)
    await db.execute(sql_del(TestPlanReport).where(TestPlanReport.id.in_(ids)))
    await db.commit()
    return {"message": f"已删除 {len(ids)} 条报告"}


@router.post("/test-plans/reports/{report_id}/analyze")
async def analyze_plan_report(report_id: int, db: AsyncSession = Depends(get_db),
                              current_user: User = Depends(get_current_user)):
    import httpx
    r = (await db.execute(select(TestPlanReport).where(TestPlanReport.id == report_id))).scalar_one_or_none()
    if not r:
        raise HTTPException(status_code=404, detail="报告不存在")
    await _check_report_access(db, r, current_user)
    rdict    = _plan_report_dict(r)
    analysis = await _ai_analyze_plan_report(rdict)
    r.analysis = analysis
    await db.commit()
    return {"analysis": analysis}


async def _ai_analyze_plan_report(report: dict) -> str:
    import httpx
    total     = report.get("total", 0)
    passed    = report.get("passed", 0)
    failed    = report.get("failed", 0)
    pass_rate = report.get("pass_rate", 0)
    plan_name = report.get("plan_name", "")
    details   = report.get("details") or []
    failed_steps = [d for d in details if d.get("status") == "failed"]
    failed_summary = "\n".join(
        f"- 步骤 {d.get('step')} [{d.get('method','')} {d.get('url','')}] {d.get('case_name','')}: "
        f"{d.get('error') or '断言失败'}"
        for d in failed_steps[:20]
    )
    prompt = (
        f"以下是接口测试计划「{plan_name}」的执行报告，请分析失败原因并给出改进建议。\n\n"
        f"执行概况：共 {total} 个步骤，通过 {passed}，失败 {failed}，通过率 {pass_rate}%\n\n"
        + (f"失败步骤明细：\n{failed_summary}\n\n" if failed_steps else "所有步骤均通过。\n\n")
        + "请输出：\n1. 失败原因分析\n2. 修复建议\n3. 测试质量总结"
    )
    sys_msg = "你是一名资深测试工程师，擅长分析接口测试报告，给出精准、可操作的建议。用中文回答，使用 Markdown 格式输出。"
    from tools.llm_client import call_llm
    return await call_llm(sys_msg, prompt, max_tokens=2048, timeout_secs=90)


@router.delete("/test-plans/reports/{report_id}")
async def delete_plan_report(report_id: int, db: AsyncSession = Depends(get_db),
                            current_user: User = Depends(get_current_user)):
    from sqlalchemy import delete as sql_del
    r = (await db.execute(select(TestPlanReport).where(TestPlanReport.id == report_id))).scalar_one_or_none()
    if not r:
        raise HTTPException(status_code=404, detail="报告不存在")
    await _check_report_access(db, r, current_user)
    await db.execute(sql_del(TestPlanReport).where(TestPlanReport.id == report_id))
    await db.commit()
    return {"message": "报告已删除"}
