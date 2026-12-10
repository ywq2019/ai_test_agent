"""
只读分享路由（免 JWT）
  - /shared/plan-reports/{report_id}          报告数据（凭签名令牌）
  - /shared/plan-reports/{report_id}/pdf      报告 PDF

存在的原因：IM 通知卡片里的链接是在收件人浏览器里打开的，他们没有平台登录态，
走 /test-plans/reports/* 必然 401。访问控制靠 tools/share_token 的 HMAC 签名与过期时间，
不是靠"路径猜不到"。

注意边界：报告内容包含响应预览与变量快照，可能含令牌一类的敏感值 ——
一条分享链接等同于"能看这份报告"的凭据，只应发到项目群，不要转发到外部。
"""
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from loguru import logger

from api.limiter import limiter
from tools.database import get_db, TestPlanReport
from tools.share_token import RES_PLAN_REPORT, verify_token, expires_at
# 与登录态用同一个 dict 构造器，避免分享版少字段
from api.routes.api_test import _plan_report_dict

router = APIRouter()


def _check_share_token(report_id: int, st: str) -> None:
    ok, reason = verify_token(RES_PLAN_REPORT, report_id, st or "")
    if not ok:
        # 403 而不是 401：访问者没有"登录"这回事，401 会让前端拦截器把人家踢去登录页
        raise HTTPException(status_code=403, detail=reason)


@router.get("/shared/plan-reports/{report_id}")
@limiter.limit("30/minute")
async def shared_plan_report(
    report_id: int,
    request: Request,
    st: str = Query("", description="分享令牌，通知卡片链接自带"),
    db: AsyncSession = Depends(get_db),
):
    """免登录读取测试计划执行报告。"""
    _check_share_token(report_id, st)
    r = (await db.execute(select(TestPlanReport).where(TestPlanReport.id == report_id))).scalar_one_or_none()
    if not r:
        raise HTTPException(status_code=404, detail="报告不存在")
    d = _plan_report_dict(r)
    exp = expires_at(st)
    d["share_expires_at"] = exp
    logger.info(f"[share] 只读访问报告 {report_id}（来源 IP {request.client.host if request.client else '?'}）")
    return d


@router.get("/shared/plan-reports/{report_id}/pdf")
@limiter.limit("10/minute")
async def shared_plan_report_pdf(
    report_id: int,
    request: Request,
    st: str = Query("", description="分享令牌，通知卡片链接自带"),
    db: AsyncSession = Depends(get_db),
):
    """免登录下载 PDF。限流比数据接口更严：每次都要起一次浏览器渲染。"""
    from api.report_render import plan_report_pdf_response

    _check_share_token(report_id, st)
    r = (await db.execute(select(TestPlanReport).where(TestPlanReport.id == report_id))).scalar_one_or_none()
    if not r:
        raise HTTPException(status_code=404, detail="报告不存在")
    return await plan_report_pdf_response(_plan_report_dict(r), report_id, r.created_at)
