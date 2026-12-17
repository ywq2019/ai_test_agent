// 接口测试结果展示的共享纯格式化函数。
// 由 ApiTest.vue（用例列表 tooltip）与 CaseResultExpand.vue（展开明细）共用，
// 避免同一套格式化/高亮逻辑在两处各维护一份。

// 断言匹配方式 → 中文标签
export const matchTypeLabel = (mt) => {
  const map = { equals: '等于', contains: '包含', exists: '存在', not_exists: '不存在', not_empty: '非空', type: '类型是', regex: '正则' }
  return map[mt] || mt
}

// 变量占位符的可读形式
export const varRef = (name) => `{{var:${name}}}`

// 提取变量值展示：对象/数组走 JSON 文本，避免 String(obj) 变成 [object Object]
export const formatVarValue = (v) => {
  if (v === null || v === undefined) return ''
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

// 断言结果 → 一行可读文案（分享页表格用，与 CaseResultExpand 展开明细同口径）。
// 入库的真实字段是 type/path/match_type/expected/actual（response_time 用 max_ms/actual_ms，
// header 用 name，response_size 用 op）；旧渲染取 field/comparator 永远为空。
// 后端 report_render.assertion_text 有一份同口径实现，改文案时两边同步。
export const assertionText = (a) => {
  if (!a || typeof a !== 'object') return ''
  const val = (v) => (v == null ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v))
  const cut = (s, n = 60) => (s.length > n ? s.slice(0, n) + '…' : s)
  const mt = matchTypeLabel(a.match_type || 'equals')
  const unary = ['exists', 'not_exists', 'not_empty'].includes(a.match_type)
  const exp = unary ? '' : ' ' + val(a.expected)
  let head
  if (a.type === 'status_code') head = `状态码 ${val(a.expected)}`
  else if (a.type === 'json_path') head = `${a.path || ''} ${mt}${exp}`
  else if (a.type === 'response_time') head = `响应时间 ≤ ${val(a.max_ms)}ms`
  else if (a.type === 'header') head = `响应头 ${a.name || a.path || ''} ${mt}${exp}`
  else if (a.type === 'response_size') head = `体大小 ${a.op || '<='} ${val(a.expected)} 字节`
  else head = val(a.type) || '断言'
  const actual = a.type === 'response_time' ? `${val(a.actual_ms)}ms` : cut(val(a.actual))
  let text = actual ? `${head} → ${actual}` : head
  if (a.passed === false && a.error) text += `（${cut(String(a.error))}）`
  return text
}

// 前置用例执行状态 → 中文文案
export const setupStatusText = (s) => ({
  passed: '通过', failed: '失败', skipped: '已跳过', missing: '已删除', error: '异常',
}[s] || s || '未知')

// 是否 JSON 响应（仅看首字符，宽松判定，供高亮分支使用）
export const isJsonResponse = (text) => {
  if (!text) return false
  const t = text.trim()
  return (t.startsWith('{') || t.startsWith('['))
}

// 能否完整 parse 成 JSON：节点级折叠树渲染用；
// 后端预览有长度上限，截断的 JSON 回退到文本高亮 pre
export const isFullJson = (text) => {
  if (!isJsonResponse(text)) return false
  try { JSON.parse(text); return true } catch { return false }
}

// 被截断的 JSON（后端预览有长度上限）无法整体 parse，退回单行原文会又长又难读。
// 这里做一次"尽力美化"：按 {}[] 换行缩进、逗号后换行、冒号后补空格，
// 同时严格跟踪字符串状态，绝不把某个字符串值（如很长的 content 正文）从中间拆开。
export const prettifyPartialJson = (raw) => {
  let out = '', depth = 0, inStr = false, esc = false
  const pad = () => '\n' + '  '.repeat(depth)
  for (let i = 0; i < raw.length; i++) {
    const ch = raw[i]
    if (inStr) {
      out += ch
      if (esc) esc = false
      else if (ch === '\\') esc = true
      else if (ch === '"') inStr = false
      continue
    }
    if (ch === '"') { inStr = true; out += ch; continue }
    if (ch === '{' || ch === '[') { out += ch; depth++; out += pad(); continue }
    if (ch === '}' || ch === ']') { depth = Math.max(0, depth - 1); out += pad(); out += ch; continue }
    if (ch === ',') { out += ch; out += pad(); continue }
    if (ch === ':') { out += ':'; while (raw[i + 1] === ' ') i++; continue }
    if (ch === ' ' || ch === '\n' || ch === '\r' || ch === '\t') continue
    out += ch
  }
  return out
}

// 编辑器叠加层高亮：只做「转义 + 给 token 上色」，绝不改动任何空白/换行/缩进，
// 保证高亮 <pre> 与透明 <textarea> 逐字符对齐（CodeEditorBox 用）。
// 与 formatResponsePreview 的区别：后者会重新格式化缩进，这里必须原样保留用户输入的排版。
export const highlightCode = (text) => {
  if (text == null || text === '') return ''
  const escape = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  return escape(String(text)).replace(
    /("(?:\\u[\da-fA-F]{4}|\\[^u]|[^\\"])*"(\s*:)?|\b(?:true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)/g,
    (m) => {
      if (/^"/.test(m)) {
        return /:$/.test(m)
          ? `<span class="rp-key">${m}</span>`
          : `<span class="rp-str">${m}</span>`
      }
      if (/true|false/.test(m)) return `<span class="rp-bool">${m}</span>`
      if (/null/.test(m)) return `<span class="rp-null">${m}</span>`
      return `<span class="rp-num">${m}</span>`
    }
  )
}

// 响应预览 → 带语法高亮的 HTML 字符串（供 v-html 使用）。
// JSON 能整体 parse 就标准缩进；被截断 parse 失败则退回 prettifyPartialJson 结构化换行。
export const formatResponsePreview = (text) => {
  if (!text) return ''
  const escape = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  let source = text
  if (isJsonResponse(text)) {
    try { source = JSON.stringify(JSON.parse(text), null, 2) }
    catch { source = prettifyPartialJson(text) }  // 截断的 JSON 也尽量结构化换行
  }
  return escape(source).replace(
    /("(?:\\u[\da-fA-F]{4}|\\[^u]|[^\\"])*"(\s*:)?|\b(?:true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)/g,
    (m) => {
      if (/^"/.test(m)) {
        return /:$/.test(m)
          ? `<span class="rp-key">${m}</span>`
          : `<span class="rp-str">${m}</span>`
      }
      if (/true|false/.test(m)) return `<span class="rp-bool">${m}</span>`
      if (/null/.test(m)) return `<span class="rp-null">${m}</span>`
      return `<span class="rp-num">${m}</span>`
    }
  )
}
