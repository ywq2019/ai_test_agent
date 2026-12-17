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


def _esc(s) -> str:
    """文本内容转义：断言期望/实际值来自响应与 CSV，可能含 < > &。"""
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_MATCH_LABEL = {"equals": "等于", "contains": "包含", "exists": "存在", "not_exists": "不存在",
                "not_empty": "非空", "type": "类型是", "regex": "正则"}


def _val(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        import json
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def assertion_text(a: dict) -> str:
    """断言结果 → 一行可读文案（与前端 resultFormat.assertionText 同口径）。

    入库的真实字段是 type/path/match_type/expected/actual（response_time 用
    max_ms/actual_ms，header 用 name，response_size 用 op）；
    旧渲染取 field/comparator 永远为空，改文案时两边同步。
    """
    if not isinstance(a, dict):
        return ""
    mt_raw = a.get("match_type") or "equals"
    mt = _MATCH_LABEL.get(mt_raw, mt_raw)
    unary = mt_raw in ("exists", "not_exists", "not_empty")
    exp = "" if unary else " " + _val(a.get("expected"))
    t = a.get("type")
    if t == "status_code":
        head = f"状态码 {_val(a.get('expected'))}"
    elif t == "json_path":
        head = f"{a.get('path') or ''} {mt}{exp}"
    elif t == "response_time":
        head = f"响应时间 ≤ {_val(a.get('max_ms'))}ms"
    elif t == "header":
        head = f"响应头 {a.get('name') or a.get('path') or ''} {mt}{exp}"
    elif t == "response_size":
        head = f"体大小 {a.get('op') or '<='} {_val(a.get('expected'))} 字节"
    else:
        head = _val(t) or "断言"
    if t == "response_time":
        actual = f"{_val(a.get('actual_ms'))}ms"
    else:
        actual = _val(a.get("actual"))
        if len(actual) > 60:
            actual = actual[:60] + "…"
    text = f"{head} → {actual}" if actual else head
    if a.get("passed") is False and a.get("error"):
        err = str(a["error"])
        text += f"（{err[:60]}{'…' if len(err) > 60 else ''}）"
    return text


def group_csv_rows(details: list):
    """参数 ↔ 结果对照分组：按 (dataset_id, row_index) 首现序分组，与前端 rowGroups 同口径。

    组内明细保持后端「行×链」拉平的执行顺序；参数列取各行 _csv_row 键的并集（首现序）。
    无 CSV 行时 groups 为空，对照整块不渲染。
    """
    groups, index = [], {}
    for d in details:
        if not d.get("row_index"):
            continue
        key = f"{d.get('dataset_id') or ''}_{d.get('row_index')}"
        g = index.get(key)
        if g is None:
            g = {"row_index": d.get("row_index"), "params": d.get("_csv_row") or {}, "results": []}
            index[key] = g
            groups.append(g)
        g["results"].append(d)
    cols = []
    for g in groups:
        for k in g["params"]:
            if k not in cols:
                cols.append(k)
    return groups, cols


def _cell_text(v) -> str:
    """CSV 单元格 / 变量值 → 可读文本（与前端 cmpCellText 同口径）。"""
    if v is None or v == "":
        return "—"
    if isinstance(v, bool):
        return "true" if v else "false"   # 与前端 String(bool) 同口径（CSV :bool 列）
    if isinstance(v, (dict, list)):
        import json
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def _clip(s: str, n: int = 120) -> str:
    return s[:n] + "…" if len(s) > n else s


_PILL_STY = {"passed": "background:#f6ffed;color:#389e0d",
             "failed": "background:#fff1f0;color:#cf1322"}
_PILL_LBL = {"passed": "✓ 通过", "failed": "✗ 失败"}


def _pill_html(st: str, text: str) -> str:
    sty = _PILL_STY.get(st, "background:#fffbe6;color:#ad6800")
    return (f"<span style='display:inline-block;padding:2px 8px;border-radius:10px;"
            f"font-size:11px;margin:0 4px 2px 0;{sty}'>{text}</span>")


def _csv_compare_html(groups: list, cols: list) -> str:
    """「参数 ↔ 结果对照」区块：每行数据与该行执行链的结果一一对应。

    PDF 是静态产物，没有展开交互：每组的明细子表与本行变量直接全量渲染。
    """
    if not groups:
        return ""
    # 行内执行顺序：取首组的用例名序列（每行跑的是同一条链，顺序一致）
    chain_html = "".join(
        f"<span style='display:inline-block;padding:1px 8px;border-radius:10px;background:#eef2f8;"
        f"color:#445;font-size:11px;margin:0 6px 2px 0'>{i + 1}. {_esc(r.get('case_name') or '-')}</span>"
        for i, r in enumerate(groups[0]["results"]))
    head = ("<th style='width:64px'>数据行</th>"
            + "".join(f"<th>{_esc(c)}</th>" for c in cols)
            + "<th>结果对应（执行顺序）</th><th style='width:72px'>通过/总</th>")
    body = ""
    for g in groups:
        results = g["results"]
        ok = sum(1 for r in results if r.get("status") == "passed")
        param_tds = "".join(
            f"<td style='font-size:11px;color:#555;word-break:break-all'>"
            f"{_esc(_clip(_cell_text(g['params'].get(c))))}</td>"
            for c in cols)
        pills = "".join(_pill_html(r.get("status", ""), f"{i + 1}.{_esc(r.get('case_name') or '-')}")
                        for i, r in enumerate(results))
        # 组内明细：序/用例/状态码/耗时/结果/断言/提取变量/错误
        inner_rows = ""
        row_vars = {}
        for i, r in enumerate(results, 1):
            st = r.get("status", "")
            asr_lines = []
            for a in (r.get("assertions") or []):
                ok_a = a.get("passed", True)
                col = "#389e0d" if ok_a else "#cf1322"
                asr_lines.append(f"<span style='color:{col}'>{'✓' if ok_a else '✗'} {_esc(assertion_text(a))}</span>")
            ev = r.get("extracted_vars") or {}
            row_vars.update(ev)   # 后覆盖前，与行内接力语义一致
            ev_text = _esc(_clip("、".join(f"{k}={_cell_text(v)}" for k, v in ev.items()))) if ev else "—"
            inner_rows += (
                f"<tr>"
                f"<td style='color:#aaa;text-align:center'>{i}</td>"
                f"<td style='font-weight:500'>{_esc(r.get('case_name') or '-')}</td>"
                f"<td style='text-align:center'>{r.get('status_code') if r.get('status_code') is not None else '—'}</td>"
                f"<td style='text-align:right;color:#666'>{r.get('duration_ms') or 0} ms</td>"
                f"<td>{_pill_html(st, _PILL_LBL.get(st, _esc(st) or '—'))}</td>"
                f"<td style='font-size:11px;line-height:1.8'>{'<br>'.join(asr_lines) or '—'}</td>"
                f"<td style='font-size:11px;color:#555;word-break:break-all'>{ev_text}</td>"
                f"<td style='font-size:11px;color:#888;word-break:break-all'>{_esc(str(r.get('error') or '—')[:300])}</td>"
                f"</tr>"
            )
        vars_html = ""
        if row_vars:
            items = "".join(
                f"<div style='margin:2px 0'><span style='color:#0958d9;font-weight:600'>{_esc(k)}</span>"
                f"<span style='color:#555'> = {_esc(_clip(_cell_text(v), 160))}</span></div>"
                for k, v in row_vars.items())
            vars_html = (f"<div style='margin-top:8px;padding:8px 12px;background:#f0f5ff;"
                         f"border-radius:6px;font-size:11px'>"
                         f"<div style='font-weight:700;color:#334;margin-bottom:4px'>本行变量（行内接力后的最终值）</div>"
                         f"{items}</div>")
        # 每组独立 tbody + avoid：PDF 分页不把汇总行与明细子表拦腰拆开
        # （单组超一页时 Chromium 仍会强拆，属静态产物固有限制）
        body += (
            f"<tbody style='page-break-inside:avoid'>"
            f"<tr>"
            f"<td style='text-align:center'><span style='display:inline-block;padding:1px 8px;border-radius:10px;"
            f"background:#e6f4ff;color:#0958d9;font-weight:700;font-size:11px'>#{g['row_index']}</span></td>"
            f"{param_tds}"
            f"<td>{pills}</td>"
            f"<td style='text-align:center'>{ok}/{len(results)}</td>"
            f"</tr>"
            f"<tr><td colspan='{len(cols) + 3}' style='background:#f8fafd;padding:10px 14px'>"
            f"<table><thead><tr><th style='width:36px'>序</th><th>用例</th><th style='width:60px'>状态码</th>"
            f"<th style='width:72px'>耗时</th><th style='width:72px'>结果</th><th>断言</th>"
            f"<th>提取变量</th><th>错误</th></tr></thead><tbody>{inner_rows}</tbody></table>"
            f"{vars_html}</td></tr>"
            f"</tbody>"
        )
    return f"""
<div class="section">
  <h2>🔗 参数 ↔ 结果对照<span style="font-size:11px;color:#999;font-weight:400;margin-left:8px">每行数据与该行执行链的结果一一对应</span></h2>
  <div style="margin-bottom:10px;font-size:12px;color:#666">行内执行顺序：{chain_html}</div>
  <table>
    <thead><tr>{head}</tr></thead>
    {body}
  </table>
</div>"""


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

    rows = ""
    # 绑了数据集的步骤按行展开多条明细（row_index 从 1 起）；
    # 有数据行才加「数据行」列，纯单行报告不多占一列宽度（与分享页同口径）
    has_rows = any(d.get("row_index") for d in details)
    row_th = "<th style='width:64px'>数据行</th>" if has_rows else ""
    empty_colspan = 10 if has_rows else 9
    total_label = "总执行次数" if has_rows else "总步骤数"
    steps_note = (f"<span style='font-size:11px;color:#999;font-weight:400;margin-left:8px'>"
                  f"按数据行展开，共 {len(details)} 次执行</span>") if has_rows else ""
    for d in details:
        st  = d.get("status", "")
        sty = {"passed": "background:#f6ffed;color:#389e0d", "failed": "background:#fff1f0;color:#cf1322"}.get(st, "background:#fffbe6;color:#ad6800")
        lbl = {"passed": "✓ 通过", "failed": "✗ 失败"}.get(st, st)
        err = _esc(str(d.get("error") or "—")[:300])
        # 断言详情
        assertions = d.get("assertions") or []
        asr_html = ""
        if assertions:
            asr_lines = []
            for a in assertions:
                ok = a.get("passed", True)
                ico = "✓" if ok else "✗"
                col = "#389e0d" if ok else "#cf1322"
                asr_lines.append(f"<span style='color:{col}'>{ico} {_esc(assertion_text(a))}</span>")
            asr_html = "<br>".join(asr_lines)
        row_td = ""
        if has_rows:
            row_td = (f"<td style='text-align:center;color:#666'>{d.get('row_index')}/{d.get('row_total')}</td>"
                      if d.get("row_index") else "<td style='text-align:center;color:#bbb'>—</td>")
        rows += (
            f"<tr>"
            f"<td style='color:#aaa;text-align:center'>{d.get('step','')}</td>"
            f"<td style='font-weight:500'>{d.get('case_name','-')}</td>"
            f"{row_td}"
            f"<td style='font-size:11px;color:#666'>{d.get('project_name','')}</td>"
            f"<td><span class='method'>{d.get('method','')}</span></td>"
            f"<td style='text-align:center'>{d.get('status_code','—')}</td>"
            f"<td><span style='padding:2px 8px;border-radius:10px;font-size:11px;{sty}'>{lbl}</span></td>"
            f"<td style='text-align:right;color:#666'>{d.get('duration_ms',0)} ms</td>"
            f"<td style='font-size:11px;color:#888;word-break:break-all'>{err}</td>"
            f"<td style='font-size:11px;line-height:1.8'>{asr_html or '—'}</td>"
            f"</tr>"
        )

    # CSV 传参时补「参数 ↔ 结果对照」分组区块（与单测执行 / 抽屉 / 分享页同款）
    groups, param_cols = group_csv_rows(details)
    compare_block = _csv_compare_html(groups, param_cols)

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
tr:nth-child(even) > td{{background:#fafbff}}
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
    <div class="stat"><div class="n" style="color:#1890ff">{total}</div><div class="l">{total_label}</div></div>
    <div class="stat"><div class="n" style="color:#52c41a">{passed}</div><div class="l">通过</div></div>
    <div class="stat"><div class="n" style="color:#ff4d4f">{failed}</div><div class="l">失败</div></div>
    <div class="stat"><div class="n" style="color:{pr_color}">{pass_rate}%</div><div class="l">通过率</div></div>
  </div>
</div>
{compare_block}
<div class="section">
  <h2>📋 步骤详情{steps_note}</h2>
  <table>
    <thead><tr><th style="width:36px">#</th><th>用例名称</th>{row_th}<th>所属项目</th><th style="width:60px">方法</th><th style="width:60px">状态码</th><th style="width:72px">结果</th><th style="width:72px">耗时</th><th>错误信息</th><th>断言结果</th></tr></thead>
    <tbody>{rows if rows else f'<tr><td colspan="{empty_colspan}" style="text-align:center;color:#aaa;padding:24px">暂无执行数据</td></tr>'}</tbody>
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
