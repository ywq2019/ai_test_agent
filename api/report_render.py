"""
测试计划报告的展示层：HTML 构造 + PDF 渲染。

为什么要单独抽出来：同一份报告有两个出口 —— 平台内登录下载，以及 IM 通知卡片里的
签名只读直链。两边必须渲染出完全一样的内容，复制一份必然漂移成
「登录版详细、分享版简陋」，那种差异排查起来极其费时。
"""
from datetime import datetime, timezone, timedelta
from typing import Optional

_TZ = timezone(timedelta(hours=8))


def fmt_time(dt) -> str:
    """UTC 时间 → 东八区可读串；兼容 ORM 对象、ISO 字符串、空值。"""
    if not dt:
        return "—"
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except ValueError:
            return dt[:19].replace("T", " ")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_TZ).strftime("%Y-%m-%d %H:%M:%S")


def build_plan_report_html(rdict: dict, created_at=None) -> str:
    """把 _plan_report_dict 的结果渲染成完整可打印的 HTML 文档。"""
    from api.routes.api_test import _md_to_html   # 延迟导入，避免路由模块互相拉扯

    details   = rdict.get("details") or []
    total     = rdict.get("total", 0)
    passed    = rdict.get("passed", 0)
    failed    = rdict.get("failed", 0)
    pass_rate = rdict.get("pass_rate", 0)
    title     = f"{rdict.get('plan_name') or '测试计划'} 报告"
    created   = fmt_time(created_at if created_at is not None else rdict.get("created_at"))
    now       = datetime.now(_TZ).strftime("%Y-%m-%d %H:%M:%S")
    analysis  = rdict.get("analysis", "")
    executor  = rdict.get("created_by") or "—"
    pr_color  = "#52c41a" if pass_rate >= 80 else "#ff4d4f"

    # 变量快照
    var_snap = rdict.get("var_snapshot") or {}
    var_rows = "".join(
        f"<tr><td style='font-weight:500'>{k}</td><td style='word-break:break-all;color:#555'>{v}</td></tr>"
        for k, v in var_snap.items()
    ) if var_snap else "<tr><td colspan='2' style='color:#aaa;text-align:center'>无</td></tr>"

    rows = ""
    for d in details:
        st  = d.get("status", "")
        sty = {"passed": "background:#f6ffed;color:#389e0d", "failed": "background:#fff1f0;color:#cf1322"}.get(st, "background:#fffbe6;color:#ad6800")
        lbl = {"passed": "✓ 通过", "failed": "✗ 失败"}.get(st, st)
        err = str(d.get("error") or "—")[:300]
        # 断言详情
        assertions = d.get("assertions") or []
        asr_html = ""
        if assertions:
            asr_lines = []
            for a in assertions:
                ok = a.get("passed", True)
                ico = "✓" if ok else "✗"
                col = "#389e0d" if ok else "#cf1322"
                asr_lines.append(f"<span style='color:{col}'>{ico} {a.get('field','')} {a.get('comparator','')} {a.get('expected','')}</span>")
            asr_html = "<br>".join(asr_lines)
        rows += (
            f"<tr>"
            f"<td style='color:#aaa;text-align:center'>{d.get('step','')}</td>"
            f"<td style='font-weight:500'>{d.get('case_name','-')}</td>"
            f"<td style='font-size:11px;color:#666'>{d.get('project_name','')}</td>"
            f"<td><span class='method'>{d.get('method','')}</span></td>"
            f"<td style='text-align:center'>{d.get('status_code','—')}</td>"
            f"<td><span style='padding:2px 8px;border-radius:10px;font-size:11px;{sty}'>{lbl}</span></td>"
            f"<td style='text-align:right;color:#666'>{d.get('duration_ms',0)} ms</td>"
            f"<td style='font-size:11px;color:#888;word-break:break-all'>{err}</td>"
            f"<td style='font-size:11px;line-height:1.8'>{asr_html or '—'}</td>"
            f"</tr>"
        )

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

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><title>{title}</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Arial,sans-serif;color:#1a1a1a;font-size:13px;line-height:1.6}}
.cover{{background:linear-gradient(135deg,#1a1a2e 0%,#16213e 50%,#0f3460 100%);color:#fff;padding:48px}}
.cover h1{{font-size:28px;font-weight:700;margin-bottom:6px}}
.cover .sub{{font-size:14px;opacity:.65;margin-bottom:24px}}
.cover .meta{{font-size:12px;opacity:.5;margin-top:16px}}
.body{{padding:32px 48px}}
.section{{margin-bottom:32px}}
.section h2{{font-size:17px;font-weight:700;padding-bottom:8px;border-bottom:2px solid #e8e8e8;margin-bottom:16px}}
.stats{{display:flex;gap:14px}}
.stat{{flex:1;background:#fafafa;border:1px solid #e8e8e8;border-radius:8px;padding:14px;text-align:center}}
.stat .n{{font-size:30px;font-weight:700}}.stat .l{{font-size:11px;color:#888;margin-top:2px}}
table{{width:100%;border-collapse:collapse}}
th,td{{padding:8px 10px;border:1px solid #e8e8e8;text-align:left;font-size:12px;vertical-align:top}}
th{{background:#f5f7fa;font-weight:600;color:#555}}
tr:nth-child(even) td{{background:#fafbff}}
.method{{display:inline-block;padding:1px 7px;border-radius:3px;font-size:11px;font-weight:700;background:#e6f4ff;color:#0958d9}}
.footer{{text-align:center;color:#bbb;font-size:11px;padding:20px 48px;border-top:1px solid #eee;margin-top:16px}}
@media print{{body{{-webkit-print-color-adjust:exact;print-color-adjust:exact}}}}
</style></head><body>
<div class="cover">
  <div style="font-size:11px;opacity:.4;margin-bottom:10px;letter-spacing:2px">TEST PLAN REPORT</div>
  <h1>{title}</h1>
  <div class="sub">测试计划执行报告</div>
  <div style="display:flex;gap:24px;font-size:13px">
    <span>执行时间：{created}</span>
    <span>执行者：{executor}</span>
    <span>通过率：<b style="color:{'#52c41a' if pass_rate>=80 else '#ff4d4f'}">{pass_rate}%</b></span>
  </div>
  <div class="meta">导出时间：{now}</div>
</div>
<div class="body">
<div class="section">
  <h2>📊 执行统计</h2>
  <div class="stats">
    <div class="stat"><div class="n" style="color:#1890ff">{total}</div><div class="l">总步骤数</div></div>
    <div class="stat"><div class="n" style="color:#52c41a">{passed}</div><div class="l">通过</div></div>
    <div class="stat"><div class="n" style="color:#ff4d4f">{failed}</div><div class="l">失败</div></div>
    <div class="stat"><div class="n" style="color:{pr_color}">{pass_rate}%</div><div class="l">通过率</div></div>
  </div>
</div>
<div class="section">
  <h2>📋 步骤详情</h2>
  <table>
    <thead><tr><th style="width:36px">#</th><th>用例名称</th><th>所属项目</th><th style="width:60px">方法</th><th style="width:60px">状态码</th><th style="width:72px">结果</th><th style="width:72px">耗时</th><th>错误信息</th><th>断言结果</th></tr></thead>
    <tbody>{rows if rows else '<tr><td colspan="9" style="text-align:center;color:#aaa;padding:24px">暂无执行数据</td></tr>'}</tbody>
  </table>
</div>
<div class="section">
  <h2>🔑 变量快照</h2>
  <table>
    <thead><tr><th style="width:200px">变量名</th><th>值</th></tr></thead>
    <tbody>{var_rows}</tbody>
  </table>
</div>
{analysis_block}
</div>
<div class="footer">本报告由 AI 测试平台自动生成 · {now}</div>
</body></html>"""


async def render_plan_report_pdf(rdict: dict, created_at=None) -> bytes:
    """渲染 PDF 字节。RuntimeError（浏览器不可用等）原样抛出，由调用方转成 500。"""
    from tools.pdf_exporter import html_to_pdf
    return await html_to_pdf(html_str=build_plan_report_html(rdict, created_at))


async def plan_report_pdf_response(rdict: dict, report_id: int, created_at=None):
    """渲染 + 包装成下载响应。登录态与分享态都走这里，
    否则一边改了文件名/错误码，另一边不知道。"""
    from fastapi import HTTPException
    from fastapi.responses import Response
    from urllib.parse import quote

    try:
        pdf_bytes = await render_plan_report_pdf(rdict, created_at)
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))

    encoded = quote(f"{rdict.get('plan_name') or 'plan_report'}_{report_id}.pdf", safe="")
    return Response(
        content=pdf_bytes, media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"},
    )
