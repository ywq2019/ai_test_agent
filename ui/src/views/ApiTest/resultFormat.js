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
