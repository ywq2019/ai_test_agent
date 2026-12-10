"""
Mock 服务路由

提供两类端点：
1. CRUD 管理接口（/api/v1/mock/*）— 管理 Mock 规则
2. Mock 匹配器（/mock/*）— 动态匹配请求并返回预设响应

Mock 匹配逻辑：
  - 按 method + path 精确匹配（路径支持 {param} 占位符）
  - 多条规则命中时取最先创建的（id 最小）
  - 支持 delay_ms 模拟延迟
  - response_body 支持简单 {{var}} 模板（从请求参数/路径提取）
"""
import asyncio
import json
import re
import time
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from loguru import logger

from tools.database import get_db, MockRule, User
from api.auth import get_current_user, check_access

router = APIRouter()

# ── Mock 规则 CRUD ─────────────────────────────────────────────────────────────

def _rule_dict(r: MockRule) -> dict:
    return {
        "id": r.id, "project_id": r.project_id, "name": r.name,
        "method": r.method, "path": r.path,
        "status_code": r.status_code,
        "response_headers": r.response_headers or {},
        "response_body": r.response_body or "",
        "match_params": r.match_params or {},   # 请求参数匹配条件
        "delay_ms": r.delay_ms or 0,
        "enabled": r.enabled, "description": r.description or "",
        "source": r.source or "manual",       # manual / ai / from_case
        "ai_prompt": r.ai_prompt or "",        # AI 生成时的输入文本
        "workspace_id": r.workspace_id,
        "created_at": r.created_at.isoformat() if r.created_at else "",
    }


@router.get("/mock/rules")
async def list_mock_rules(
    project_id: int = None,
    workspace_id: int = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """列出 Mock 规则。"""
    stmt = select(MockRule).order_by(MockRule.created_at.desc())
    if project_id is not None:
        stmt = stmt.where(MockRule.project_id == project_id)
    if workspace_id is not None:
        stmt = stmt.where(MockRule.workspace_id == workspace_id)
    rules = (await db.execute(stmt)).scalars().all()
    return [_rule_dict(r) for r in rules]


@router.post("/mock/rules")
async def create_mock_rule(
    data: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """创建 Mock 规则。"""
    rule = MockRule(
        project_id=data.get("project_id"),
        name=data.get("name", "未命名规则"),
        method=(data.get("method") or "GET").upper(),
        path=data.get("path", "/"),
        status_code=data.get("status_code", 200),
        response_headers=data.get("response_headers"),
        response_body=data.get("response_body", "{}"),
        match_params=data.get("match_params"),
        delay_ms=data.get("delay_ms", 0),
        enabled=data.get("enabled", True),
        description=data.get("description", ""),
        source=data.get("source", "manual"),
        ai_prompt=data.get("ai_prompt"),
        workspace_id=data.get("workspace_id"),
        created_by=current_user.username,
    )
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    return _rule_dict(rule)


@router.put("/mock/rules/{rule_id}")
async def update_mock_rule(
    rule_id: int,
    data: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rule = (await db.execute(select(MockRule).where(MockRule.id == rule_id))).scalar_one_or_none()
    if not rule:
        raise HTTPException(status_code=404, detail="规则不存在")
    for field in ("name", "method", "path", "status_code", "response_headers",
                  "response_body", "match_params", "delay_ms", "enabled", "description",
                  "source", "ai_prompt"):
        if field in data:
            val = data[field]
            if field == "method" and val:
                val = val.upper()
            setattr(rule, field, val)
    await db.commit()
    await db.refresh(rule)
    return _rule_dict(rule)


@router.delete("/mock/rules/{rule_id}")
async def delete_mock_rule(
    rule_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rule = (await db.execute(select(MockRule).where(MockRule.id == rule_id))).scalar_one_or_none()
    if not rule:
        raise HTTPException(status_code=404, detail="规则不存在")
    await db.delete(rule)
    await db.commit()
    return {"message": "规则已删除"}


@router.post("/mock/render-preview")
async def render_mock_preview(
    data: dict,
    current_user: User = Depends(get_current_user),
):
    """试渲染：把含 Mock.js 子集语法的响应体渲染一次，供前端预览动态效果。不落库。"""
    from tools.mock_template import render_mock, supports_dynamic
    template = data.get("response_body") or ""
    query_params = data.get("query") or {}
    path_params = data.get("path_params") or {}
    raw_seed = data.get("seed")
    try:
        seed = int(raw_seed) if raw_seed is not None and str(raw_seed).strip() != "" else None
    except (TypeError, ValueError):
        seed = None
    body = render_mock(template, context={**query_params, **path_params}, seed=seed)
    body = _render_template(body, path_params, query_params)
    return {"rendered": body, "dynamic": supports_dynamic(template)}


@router.post("/mock/rules/batch")
async def batch_create_mock_rules(
    data: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """批量创建 Mock 规则（AI 生成预览确认后落库）。复用单条创建逻辑。

    body: {"rules": [ {...}, ... ]}  每条字段同 create_mock_rule。
    返回 {"created": [规则...], "failed": [{index, error}...]}
    """
    rules_in = data.get("rules")
    if not isinstance(rules_in, list) or not rules_in:
        raise HTTPException(status_code=400, detail="rules 必须是非空数组")
    created, failed = [], []
    for idx, item in enumerate(rules_in):
        if not isinstance(item, dict):
            failed.append({"index": idx, "error": "规则必须是对象"})
            continue
        try:
            rule = MockRule(
                project_id=item.get("project_id"),
                name=item.get("name", "未命名规则"),
                method=(item.get("method") or "GET").upper(),
                path=item.get("path", "/"),
                status_code=item.get("status_code", 200),
                response_headers=item.get("response_headers"),
                response_body=item.get("response_body", "{}"),
                match_params=item.get("match_params"),
                delay_ms=item.get("delay_ms", 0),
                enabled=item.get("enabled", True),
                description=item.get("description", ""),
                source=item.get("source", "ai"),
                ai_prompt=item.get("ai_prompt"),
                workspace_id=item.get("workspace_id"),
                created_by=current_user.username,
            )
            db.add(rule)
            await db.flush()
            await db.refresh(rule)
            created.append(_rule_dict(rule))
        except Exception as e:
            logger.warning(f"[mock] 批量创建第 {idx} 条失败: {type(e).__name__}: {e}")
            failed.append({"index": idx, "error": f"{type(e).__name__}: {e}"})
    await db.commit()
    return {"created": created, "failed": failed}


@router.post("/mock/ai-generate")
async def ai_generate_mock(
    data: dict,
    current_user: User = Depends(get_current_user),
):
    """AI 生成 Mock 规则预览（同步返回，不落库，前端编辑确认后再调 /mock/rules/batch）。

    body: {text, kind(description|swagger|curl|case), base_url?, project_id?, workspace_id?, case_context?}
    """
    from skills.mock_generator import MockAiGenerator
    text = data.get("text") or ""
    kind = (data.get("kind") or "description").strip().lower()
    if kind not in ("description", "swagger", "curl", "case"):
        kind = "description"
    base_url = data.get("base_url") or ""
    project_id = data.get("project_id")
    workspace_id = data.get("workspace_id")
    case_context = data.get("case_context")
    try:
        rules = await MockAiGenerator().generate(
            text=text, kind=kind, base_url=base_url, case_context=case_context,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"[mock] AI 生成失败: {type(e).__name__}: {e}")
        raise HTTPException(status_code=502, detail=f"AI 生成失败：{type(e).__name__}: {e}")
    # 为前端补上项目/工作空间绑定（生成器不关心归属，落库时才需要）
    for r in rules:
        if project_id is not None:
            r["project_id"] = project_id
        if workspace_id is not None:
            r["workspace_id"] = workspace_id
    return {"rules": rules}


# ── Mock 匹配器（动态路由） ────────────────────────────────────────────────────

def _path_to_regex(path: str) -> re.Pattern:
    """将 /users/{id}/profile 转为正则 /users/([^/]+)/profile"""
    pattern = re.sub(r'\{[^}]+\}', r'([^/]+)', re.escape(path).replace(r'\{', '{').replace(r'\}', '}'))
    # re.escape 会把 { 变成 \{，先 unescape 再替换
    pattern = re.sub(r'\\\{[^}]+\\\}', r'([^/]+)', re.escape(path))
    return re.compile(f"^{pattern}$")


def _render_template(template: str, path_params: dict, query_params: dict) -> str:
    """简单模板渲染：{{param_name}} 替换为路径/查询参数值。"""
    all_params = {**query_params, **path_params}
    def replace(m):
        key = m.group(1).strip()
        return str(all_params.get(key, m.group(0)))
    return re.sub(r'\{\{(\w+)\}\}', replace, template)


def _extract_seed(query_params: dict):
    """从查询参数 __mockseed 取确定性种子（便于可复现测试），非法/缺省返回 None。"""
    raw = (query_params or {}).get("__mockseed")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


mock_catch_router = APIRouter()

@mock_catch_router.api_route("/mock/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"])
async def mock_handler(request: Request, path: str, db: AsyncSession = Depends(get_db)):
    """
    动态 Mock 匹配器。
    按 /mock/your/api/path 访问，自动匹配已配置的 Mock 规则并返回预设响应。
    """
    req_method = request.method.upper()
    req_path = "/" + path

    # 查询所有启用的规则
    rules = (await db.execute(
        select(MockRule).where(MockRule.enabled == True).order_by(MockRule.id)
    )).scalars().all()

    matched: MockRule = None
    path_params: dict = {}

    for rule in rules:
        # method 匹配（ANY 匹配所有）
        if rule.method != "ANY" and rule.method != req_method:
            continue
        # path 匹配
        try:
            pattern = _path_to_regex(rule.path)
            m = pattern.match(req_path)
            if not m:
                continue
        except Exception:
            continue

        # 请求参数匹配（match_params 非空时校验）
        mp = rule.match_params or {}
        if mp:
            # 合并 query params 和 body（尽力解析）
            all_req_params = dict(request.query_params)
            try:
                body_bytes = await request.body()
                if body_bytes:
                    body_json = json.loads(body_bytes)
                    if isinstance(body_json, dict):
                        all_req_params.update(body_json)
            except Exception:
                pass
            # 检查每个匹配条件
            param_matched = True
            for k, v in mp.items():
                if k not in all_req_params:
                    param_matched = False
                    break
                if v and str(all_req_params[k]) != str(v):
                    param_matched = False
                    break
            if not param_matched:
                continue

        matched = rule
        path_params = {f"param{i}": v for i, v in enumerate(m.groups())}
        break

    if not matched:
        return Response(
            content=json.dumps({"error": f"No mock rule matched: {req_method} {req_path}"}, ensure_ascii=False),
            status_code=404,
            media_type="application/json",
        )

    # 模拟延迟
    if matched.delay_ms and matched.delay_ms > 0:
        await asyncio.sleep(matched.delay_ms / 1000.0)

    # 渲染响应体：先展开 Mock.js 子集动态数据，再做 {{var}} 模板替换
    from tools.mock_template import render_mock
    query_params = dict(request.query_params)
    seed = _extract_seed(query_params)
    body = render_mock(matched.response_body or "", context={**query_params, **path_params}, seed=seed)
    body = _render_template(body, path_params, query_params)

    # 响应头
    headers = dict(matched.response_headers or {})
    if "content-type" not in {k.lower() for k in headers}:
        headers["Content-Type"] = "application/json; charset=utf-8"

    logger.info(f"[mock] {req_method} {req_path} → rule={matched.id} status={matched.status_code}")
    return Response(content=body, status_code=matched.status_code, headers=headers)
