<template>
  <div class="share-page">
    <div class="share-card">
      <!-- 封面 -->
      <header class="sc-head" :class="headClass">
        <div class="sc-kicker">TEST PLAN REPORT · 只读分享</div>
        <h1>{{ report?.plan_name || '测试计划执行报告' }}</h1>
        <div class="sc-meta" v-if="report">
          <span>执行时间 {{ fmtTime(report.created_at) }}</span>
          <span class="dot">·</span>
          <span>执行者 {{ report.created_by || '—' }}</span>
          <span class="dot">·</span>
          <span>通过率 <b :class="rateClass">{{ report.pass_rate ?? 0 }}%</b></span>
        </div>
        <div class="sc-badge" v-if="report">{{ statusText }}</div>
      </header>

      <!-- 加载中 -->
      <div v-if="loading" class="sc-state">
        <el-icon class="is-loading" size="22"><Loading /></el-icon>
        <span>正在读取报告…</span>
      </div>

      <!-- 令牌无效 / 报告不存在 -->
      <div v-else-if="error" class="sc-state sc-error">
        <el-icon size="26"><CircleCloseFilled /></el-icon>
        <div class="se-title">{{ error }}</div>
        <div class="se-sub">
          这是一条只读分享链接，有有效期（通常 7 天）。若已过期，请到平台的
          「接口自动化 → 测试计划 → 执行报告」中查看历史报告，或让计划负责人重新触发一次执行。
        </div>
      </div>

      <template v-else-if="report">
        <!-- 统计 -->
        <section class="stats">
          <div class="stat">
            <div class="n n-total">{{ report.total ?? 0 }}</div>
            <div class="l">{{ hasDataRow ? '总执行次数' : '总步骤数' }}</div>
          </div>
          <div class="stat">
            <div class="n n-pass">{{ report.passed ?? 0 }}</div>
            <div class="l">通过</div>
          </div>
          <div class="stat">
            <div class="n n-fail">{{ report.failed ?? 0 }}</div>
            <div class="l">未通过</div>
          </div>
          <div class="stat">
            <div class="n" :class="rateClass">{{ report.pass_rate ?? 0 }}%</div>
            <div class="l">通过率</div>
          </div>
        </section>

        <!-- 参数 ↔ 结果对照（CSV 传参时才显示，与接口测试报告同款） -->
        <section class="sec" v-if="rowGroups.length">
          <h2>参数 ↔ 结果对照
            <span class="sec-sub">每行数据与该行执行链的结果一一对应，展开看每步的响应与提取变量</span>
          </h2>
          <div v-if="rowChain.length" class="cmp-chain">
            行内执行顺序：
            <span v-for="(n, i) in rowChain" :key="i" class="chain-tag">{{ i + 1 }}. {{ n }}</span>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th class="col-row">数据行</th>
                  <th v-for="col in paramColumns" :key="col">{{ col }}</th>
                  <th>结果对应（执行顺序）</th>
                  <th class="col-result">通过/总</th>
                  <th class="col-resp">详情</th>
                </tr>
              </thead>
              <tbody>
                <template v-for="(g, gi) in rowGroups" :key="gi">
                  <tr>
                    <td class="col-row txt-center"><span class="cmp-row-badge">#{{ g.row_index }}</span></td>
                    <td v-for="col in paramColumns" :key="col" class="txt-sub">
                      <div class="clamp-3 cmp-param">
                        <a v-if="cmpCellLink(g.params[col])" class="cmp-link" :href="cmpCellLink(g.params[col])"
                           target="_blank" rel="noopener noreferrer">{{ cmpCellText(g.params[col]) }}</a>
                        <template v-else>{{ cmpCellText(g.params[col]) }}</template>
                      </div>
                    </td>
                    <td>
                      <span v-for="(r, i) in g.results" :key="i" class="pill" :class="'pill-' + (r.status || 'other')"
                            style="margin:0 4px 2px 0">{{ i + 1 }}.{{ r.case_name }}</span>
                    </td>
                    <td class="txt-center">{{ g.results.filter(r => r.status === 'passed').length }}/{{ g.results.length }}</td>
                    <td class="txt-center">
                      <button class="resp-toggle" :class="{ open: cmpExpanded.has(gi) }" @click="toggleCmp(gi)">
                        <span class="rt-arrow">{{ cmpExpanded.has(gi) ? '▾' : '▸' }}</span>{{ cmpExpanded.has(gi) ? '收起' : '展开' }}
                      </button>
                    </td>
                  </tr>
                  <tr v-if="cmpExpanded.has(gi)" class="resp-detail">
                    <td :colspan="paramColumns.length + 4">
                      <table class="cmp-inner">
                        <thead>
                          <tr>
                            <th class="col-idx">序</th>
                            <th>用例</th>
                            <th class="col-code">状态码</th>
                            <th class="col-dur">耗时</th>
                            <th class="col-result">结果</th>
                            <th>断言</th>
                            <th>提取变量</th>
                            <th>响应预览</th>
                            <th>错误</th>
                          </tr>
                        </thead>
                        <tbody>
                          <template v-for="(r, ri) in g.results" :key="ri">
                            <tr>
                              <td class="col-idx txt-mute">{{ ri + 1 }}</td>
                              <td class="cell-name">{{ r.case_name || '-' }}</td>
                              <td class="txt-center">{{ r.status_code ?? '—' }}</td>
                              <td class="txt-right txt-sub">{{ r.duration_ms || 0 }} ms</td>
                              <td><span class="pill" :class="'pill-' + (r.status || 'other')">{{ stepLabel(r.status) }}</span></td>
                              <td class="cell-assert">
                                <template v-if="assertionsOf(r).length">
                                  <div v-for="(a, ai) in assertionsOf(r)" :key="ai"
                                       class="assert-line" :class="a.passed === false ? 'as-bad' : 'as-ok'">
                                    {{ a.passed === false ? '✗' : '✓' }} {{ assertionText(a) }}
                                  </div>
                                </template>
                                <span v-else class="txt-mute">—</span>
                              </td>
                              <td class="txt-sub cmp-vars-cell">{{ cmpClip(cmpVarsText(r.extracted_vars)) }}</td>
                              <td class="col-resp txt-center">
                                <button v-if="r.response_preview" class="resp-toggle" :class="{ open: cmpRespOpen.has(gi + ':' + ri) }"
                                        @click="toggleCmpResp(gi, ri)">
                                  <span class="rt-arrow">{{ cmpRespOpen.has(gi + ':' + ri) ? '▾' : '▸' }}</span>{{ cmpRespOpen.has(gi + ':' + ri) ? '收起' : '查看' }}
                                </button>
                                <span v-else class="txt-mute">—</span>
                              </td>
                              <td class="cell-err">{{ r.error || '—' }}</td>
                            </tr>
                            <tr v-if="cmpRespOpen.has(gi + ':' + ri)" class="resp-detail">
                              <td colspan="9">
                                <div class="resp-box">
                                  <div class="resp-head">
                                    <span class="resp-url">
                                      <span class="method">{{ r.method }}</span>
                                      <span class="resp-u">{{ r.url }}</span>
                                    </span>
                                    <span class="resp-tools">
                                      <span v-if="isJsonResponse(r.response_preview)" class="sp-tag sp-tag-json">JSON</span>
                                      <span v-else class="sp-tag sp-tag-text">Text</span>
                                      <button class="resp-copy" @click="copyResponseText(r.response_preview)">复制</button>
                                    </span>
                                  </div>
                                  <pre class="resp-pre" v-html="formatResponsePreview(r.response_preview)"></pre>
                                </div>
                              </td>
                            </tr>
                          </template>
                        </tbody>
                      </table>
                      <!-- 行变量：并行时共享池同名变量互相覆盖，每行自己的变量在这里看 -->
                      <div v-if="Object.keys(rowVarsOf(g)).length" class="cmp-rowvars">
                        <div class="cmp-rowvars-title">本行变量（行内接力后的最终值，点击值可展开/收起）</div>
                        <div v-for="(v, k) in rowVarsOf(g)" :key="k" class="rv-item">
                          <span class="rv-k">{{ k }}</span>
                          <span class="rv-v" :class="{ open: varOpen.has('row' + gi + ':' + k) }"
                                @click="toggleVar('row' + gi + ':' + k)">{{ varOpen.has('row' + gi + ':' + k) ? prettyVar(v) : cmpClip(v, 160) }}</span>
                        </div>
                      </div>
                    </td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
        </section>

        <!-- 步骤明细 -->
        <section class="sec">
          <h2>步骤详情
            <span v-if="hasDataRow" class="sec-sub">按数据行展开，共 {{ steps.length }} 次执行</span>
          </h2>
          <div class="table-wrap" v-if="steps.length">
            <table>
              <thead>
                <tr>
                  <th class="col-idx">#</th>
                  <th>用例名称</th>
                  <th v-if="hasDataRow" class="col-row">数据行</th>
                  <th>所属项目</th>
                  <th class="col-method">方法</th>
                  <th class="col-code">状态码</th>
                  <th class="col-result">结果</th>
                  <th class="col-dur">耗时</th>
                  <th>错误信息</th>
                  <th>断言</th>
                  <th class="col-resp">响应</th>
                </tr>
              </thead>
              <tbody>
                <template v-for="(s, i) in steps" :key="i">
                  <tr>
                    <td class="col-idx txt-mute">{{ s.step }}</td>
                    <td class="cell-name">{{ s.case_name || '-' }}</td>
                    <td v-if="hasDataRow" class="col-row txt-center txt-sub">
                      <template v-if="s.row_index">{{ s.row_index }}/{{ s.row_total }}</template>
                      <template v-else>—</template>
                    </td>
                    <td class="txt-sub">{{ s.project_name || '' }}</td>
                    <td class="col-method"><span class="method">{{ s.method || '' }}</span></td>
                    <td class="col-code txt-center">{{ s.status_code ?? '—' }}</td>
                    <td class="col-result">
                      <span class="pill" :class="'pill-' + (s.status || 'other')">{{ stepLabel(s.status) }}</span>
                    </td>
                    <td class="col-dur txt-right txt-sub">{{ s.duration_ms || 0 }} ms</td>
                    <td class="cell-err">{{ s.error || '—' }}</td>
                    <td class="cell-assert">
                      <template v-if="assertionsOf(s).length">
                        <div v-for="(a, ai) in assertionsOf(s)" :key="ai"
                             class="assert-line" :class="a.passed === false ? 'as-bad' : 'as-ok'">
                          {{ a.passed === false ? '✗' : '✓' }} {{ assertionText(a) }}
                        </div>
                      </template>
                      <span v-else class="txt-mute">—</span>
                    </td>
                    <td class="col-resp txt-center">
                      <button v-if="s.response_preview" class="resp-toggle" :class="{ open: expanded.has(i) }"
                              @click="toggleResp(i)">
                        <span class="rt-arrow">{{ expanded.has(i) ? '▾' : '▸' }}</span>{{ expanded.has(i) ? '收起' : '查看' }}
                      </button>
                      <span v-else class="txt-mute">—</span>
                    </td>
                  </tr>
                  <tr v-if="expanded.has(i)" class="resp-detail">
                    <td :colspan="hasDataRow ? 11 : 10">
                      <div class="resp-box">
                        <div class="resp-head">
                          <span class="resp-url">
                            <span class="method">{{ s.method }}</span>
                            <span class="resp-u">{{ s.url }}</span>
                          </span>
                          <span class="resp-tools">
                            <span v-if="isJsonResponse(s.response_preview)" class="sp-tag sp-tag-json">JSON</span>
                            <span v-else class="sp-tag sp-tag-text">Text</span>
                            <button class="resp-copy" @click="copyResponseText(s.response_preview)">复制</button>
                          </span>
                        </div>
                        <pre class="resp-pre" v-html="formatResponsePreview(s.response_preview)"></pre>
                      </div>
                    </td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
          <div v-else class="empty-inline">本次执行没有步骤记录</div>
        </section>

        <!-- AI 分析 -->
        <section class="sec" v-if="analysisHtml">
          <h2>AI 智能分析结论</h2>
          <div class="analysis" v-html="analysisHtml"></div>
        </section>

        <footer class="sc-foot">
          <el-button type="primary" plain :loading="pdfLoading" @click="downloadPdf">下载 PDF</el-button>
          <span class="expire">{{ expireText }}</span>
        </footer>
      </template>
    </div>

    <p class="share-note">
      本页由 AI 测试平台自动渲染，内容为测试计划的执行结果；链接凭签名令牌访问，过期后需重新获取。
    </p>
  </div>
</template>

<script setup>
import { ref, computed, reactive, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { marked } from 'marked'
import { ElMessage } from 'element-plus'
import { Loading, CircleCloseFilled } from '@element-plus/icons-vue'
import { shareApi, readApiError } from '../api'
import { formatResponsePreview, isJsonResponse, assertionText } from './ApiTest/resultFormat'

const route = useRoute()

const report = ref(null)
const loading = ref(true)
const error = ref('')
const pdfLoading = ref(false)

// 每个接口响应预览的展开状态：按步骤行下标记录（数据驱动同一步骤会有多行，用下标而非 step 号）
const expanded = reactive(new Set())
const toggleResp = (i) => { if (expanded.has(i)) expanded.delete(i); else expanded.add(i) }
const copyResponseText = (text) => {
  navigator.clipboard.writeText(text || '')
    .then(() => ElMessage.success('已复制'))
    .catch(() => ElMessage.error('复制失败'))
}

const reportId = computed(() => route.params.id)
const token = computed(() => String(route.query.st || ''))

const pad = (n) => String(n).padStart(2, '0')
const fmtTime = (iso) => {
  if (!iso) return '—'
  const d = new Date(iso.includes('Z') ? iso : iso + 'Z')
  if (isNaN(d.getTime())) return iso
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

// details 在库里可能为空对象，先归一成数组，否则 v-for 会直接报错
const steps = computed(() => {
  const d = report.value?.details
  return Array.isArray(d) ? d : []
})
const assertionsOf = (s) => (Array.isArray(s?.assertions) ? s.assertions : [])

// 绑了数据集的步骤会按行展开多条明细（row_index 从 1 起）；
// 有数据行才加「数据行」列，纯单行报告不多占一列宽度
const hasDataRow = computed(() => steps.value.some(s => s.row_index))

// 参数 ↔ 结果对照：按数据行（dataset_id + row_index）分组，首现序即执行序；
// 组内明细保持后端「行×链」拉平的执行顺序；无 CSV 行时整块不渲染
const rowGroups = computed(() => {
  const groups = []
  const map = new Map()
  for (const s of steps.value) {
    if (!s.row_index) continue
    const key = `${s.dataset_id ?? ''}_${s.row_index}`
    let g = map.get(key)
    if (!g) {
      g = { row_index: s.row_index, params: s._csv_row || {}, results: [] }
      map.set(key, g)
      groups.push(g)
    }
    g.results.push(s)
  }
  return groups
})
// 计划报告没有 summary.columns，参数列取各行 _csv_row 键的并集（按首现序）
const paramColumns = computed(() => {
  const cols = []
  for (const g of rowGroups.value)
    for (const k of Object.keys(g.params))
      if (!cols.includes(k)) cols.push(k)
  return cols
})
// 行内执行顺序：取首组的用例名序列（每行跑的是同一条链，顺序一致）
const rowChain = computed(() => (rowGroups.value[0]?.results || []).map(r => r.case_name))
const cmpExpanded = reactive(new Set())
const toggleCmp = (i) => { if (cmpExpanded.has(i)) cmpExpanded.delete(i); else cmpExpanded.add(i) }
const cmpCellText = (v) => {
  if (v === null || v === undefined || v === '') return '—'
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}
// 单元格整值是 http(s) 链接时给超链（新标签打开）；只认协议头，防 javascript: 之类注入
const cmpCellLink = (v) => {
  const s = cmpCellText(v).trim()
  return /^https?:\/\/\S+$/i.test(s) ? s : ''
}
const cmpVarsText = (vars) =>
  Object.entries(vars || {}).map(([k, v]) => `${k}=${cmpCellText(v)}`).join('、') || '—'

// 长文本截断：响应预览/变量值可能是大段 JSON，默认截断，点击才看全量
const cmpClip = (v, n = 120) => {
  const s = typeof v === 'object' ? JSON.stringify(v) : String(v ?? '')
  return s.length > n ? s.slice(0, n) + '…' : s
}
// 展开时尝试把字符串化 JSON 格式化，可读性更好
const prettyVar = (v) => {
  const s = typeof v === 'object' ? JSON.stringify(v, null, 2) : String(v ?? '')
  try { return JSON.stringify(JSON.parse(s), null, 2) } catch { return s }
}
// 本行变量：按执行顺序聚合该行各步 extracted_vars（后覆盖前，与行内接力语义一致）
const rowVarsOf = (g) => g.results.reduce((m, r) => Object.assign(m, r.extracted_vars || {}), {})
// 内层响应预览展开态：key = 组下标:步下标
const cmpRespOpen = reactive(new Set())
const toggleCmpResp = (gi, ri) => {
  const k = gi + ':' + ri
  if (cmpRespOpen.has(k)) cmpRespOpen.delete(k); else cmpRespOpen.add(k)
}
// 长变量展开态（对照里的本行变量）
const varOpen = reactive(new Set())
const toggleVar = (k) => { if (varOpen.has(k)) varOpen.delete(k); else varOpen.add(k) }

const analysisHtml = computed(() =>
  report.value?.analysis ? marked.parse(String(report.value.analysis)) : ''
)

const stepLabel = (st) => ({ passed: '✓ 通过', failed: '✗ 失败', skipped: '跳过' }[st] || st || '—')

const statusText = computed(() => {
  const r = report.value
  if (!r) return ''
  if (!r.failed && r.total) return '全部通过'
  if (!r.total) return '无执行记录'
  return `${r.failed} ${hasDataRow.value ? '次执行' : '步'}未通过`
})
const headClass = computed(() => {
  const r = report.value
  if (!r) return ''
  if (!r.total) return 'head-none'
  return r.failed ? 'head-bad' : 'head-ok'
})
const rateClass = computed(() => {
  const p = report.value?.pass_rate ?? 0
  return p >= 100 ? 'n-pass' : p >= 80 ? 'n-warn' : 'n-fail'
})

const expireText = computed(() => {
  const exp = report.value?.share_expires_at
  if (!exp) return '链接有效期由服务端签发'
  const d = new Date(exp * 1000)
  return `本链接 ${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())} 后失效`
})

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    report.value = await shareApi.planReport(reportId.value, token.value)
  } catch (e) {
    error.value = await readApiError(e)
  } finally {
    loading.value = false
  }
}

const downloadPdf = async () => {
  pdfLoading.value = true
  try {
    const blob = await shareApi.planReportPdf(reportId.value, token.value)
    const url = URL.createObjectURL(new Blob([blob], { type: 'application/pdf' }))
    const a = document.createElement('a')
    a.href = url
    a.download = `${report.value?.plan_name || 'plan_report'}_${reportId.value}.pdf`
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    setTimeout(() => URL.revokeObjectURL(url), 10000)
  } catch (e) {
    error.value = ''            // 内容还在，不要用整页错误态覆盖
    pdfLoading.value = false
    const msg = await readApiError(e)
    // PDF 要渲染浏览器，失败常见原因是限流或渲染器缺失
    window.alert('PDF 导出失败：' + msg)
  } finally {
    pdfLoading.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.share-page {
  min-height: 100vh;
  background: #f2f4f8;
  padding: 24px 14px 40px;
}

.share-card {
  max-width: 1080px;
  margin: 0 auto;
  background: #fff;
  border-radius: 12px;
  overflow: hidden;
  box-shadow: 0 2px 14px rgba(0, 0, 0, 0.07);
}

/* 封面 */
.sc-head {
  padding: 26px 28px;
  color: #fff;
  background: linear-gradient(135deg, #1a2332 0%, #16213e 60%, #0f3460 100%);
  position: relative;
}
.sc-head.head-ok { background: linear-gradient(135deg, #0d5b3e 0%, #15845a 100%); }
.sc-head.head-bad { background: linear-gradient(135deg, #7a1620 0%, #b3373f 100%); }
.sc-head.head-none { background: linear-gradient(135deg, #4a4f5a 0%, #6b7280 100%); }

.sc-kicker {
  font-size: 11px;
  letter-spacing: 2px;
  opacity: .5;
  margin-bottom: 8px;
}
.sc-head h1 {
  font-size: 21px;
  font-weight: 700;
  line-height: 1.35;
  word-break: break-word;
}
.sc-meta {
  margin-top: 12px;
  font-size: 13px;
  opacity: .82;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.sc-meta b { font-size: 15px; }
.sc-meta .dot { opacity: .5; }
.sc-badge {
  position: absolute;
  right: 26px;
  top: 26px;
  font-size: 12px;
  padding: 4px 12px;
  border-radius: 20px;
  background: rgba(255, 255, 255, .16);
}

/* 状态 */
.sc-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  padding: 60px 28px;
  color: #909399;
  font-size: 14px;
  text-align: center;
}
.sc-error { color: #b3373f; }
.se-title { font-size: 16px; font-weight: 600; }
.se-sub { max-width: 620px; font-size: 13px; color: #909399; line-height: 1.8; }

/* 统计 */
.stats {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 12px;
  padding: 20px 28px 4px;
}
.stat {
  background: #fafbfd;
  border: 1px solid #eef0f4;
  border-radius: 10px;
  padding: 14px;
  text-align: center;
}
.stat .n { font-size: 26px; font-weight: 700; }
.stat .l { font-size: 11px; color: #909399; margin-top: 3px; }
.n-total { color: #409eff; }
.n-pass { color: #52c41a; }
.n-fail { color: #ff4d4f; }
.n-warn { color: #e6a23c; }

/* 区块 */
.sec { padding: 20px 28px 4px; }
.sec h2 {
  font-size: 15px;
  font-weight: 700;
  color: #303133;
  padding-bottom: 8px;
  border-bottom: 2px solid #f0f2f5;
  margin-bottom: 14px;
}

/* 表格 */
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; min-width: 860px; }
th, td {
  padding: 8px 10px;
  border-bottom: 1px solid #eef0f4;
  text-align: left;
  font-size: 12px;
  vertical-align: top;
}
th { background: #f7f9fc; color: #606266; font-weight: 600; white-space: nowrap; }
tr:nth-child(even) td { background: #fafcff; }
.col-idx { width: 36px; text-align: center; }
.col-row { width: 64px; white-space: nowrap; }
.sec-sub { font-size: 11px; color: #909399; font-weight: 400; margin-left: 8px; }
.col-method { width: 62px; }
.col-code { width: 62px; }
.col-result { width: 76px; }
.col-dur { width: 76px; }
.cell-name { font-weight: 500; color: #303133; }
.cell-err { color: #909399; word-break: break-all; max-width: 260px; }
.cell-assert { max-width: 260px; }
.txt-mute { color: #c0c4cc; }
.txt-sub { color: #909399; }
.txt-center { text-align: center; }
.txt-right { text-align: right; }
.method {
  display: inline-block;
  padding: 1px 7px;
  border-radius: 3px;
  font-size: 11px;
  font-weight: 700;
  background: #e6f4ff;
  color: #0958d9;
}
.pill {
  display: inline-block;
  padding: 2px 9px;
  border-radius: 10px;
  font-size: 11px;
  white-space: nowrap;
}
.pill-passed { background: #f6ffed; color: #389e0d; }
.pill-failed { background: #fff1f0; color: #cf1322; }
.pill-skipped { background: #fffbe6; color: #ad6800; }
.pill-other { background: #f4f4f5; color: #909399; }
.assert-line { line-height: 1.7; word-break: break-all; }
.as-ok { color: #389e0d; }
.as-bad { color: #cf1322; }
.empty-inline { color: #c0c4cc; font-size: 13px; padding: 18px 0; text-align: center; }

/* 响应预览列：查看 / 收起 按钮 */
.col-resp { width: 72px; }
.resp-toggle {
  border: 1px solid #dcdfe6;
  background: #fff;
  color: #409eff;
  border-radius: 4px;
  font-size: 11px;
  padding: 2px 8px;
  cursor: pointer;
  white-space: nowrap;
  transition: background .15s, border-color .15s;
}
.resp-toggle:hover { background: #ecf5ff; border-color: #b3d8ff; }
.resp-toggle.open { background: #ecf5ff; border-color: #b3d8ff; }
.rt-arrow { margin-right: 3px; font-size: 10px; }

/* 展开的响应明细行 */
.resp-detail td { background: #f7f9fc !important; padding: 10px 14px; }
.resp-box {
  border: 1px solid #e6ebf3;
  border-radius: 8px;
  background: #fff;
  padding: 10px 12px;
}
.resp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
  flex-wrap: wrap;
}
.resp-url { display: flex; align-items: center; gap: 6px; min-width: 0; flex: 1; }
.resp-u { font-family: monospace; font-size: 12px; color: #606266; word-break: break-all; }
.resp-tools { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
.sp-tag { border-radius: 3px; padding: 0 5px; font-size: 11px; line-height: 18px; }
.sp-tag-json { background: #e6f4ff; color: #1677ff; }
.sp-tag-text { background: #f0f0f0; color: #888; }
.resp-copy {
  border: none;
  background: none;
  color: #909399;
  font-size: 11px;
  cursor: pointer;
  padding: 0;
}
.resp-copy:hover { color: #409eff; }

/* 响应内容代码块（与接口测试报告展开明细同款暗色高亮） */
.resp-pre {
  background: #1e1e2e;
  color: #cdd6f4;
  padding: 10px 14px;
  border-radius: 6px;
  margin: 0;
  max-height: 460px;
  overflow-y: auto;
  white-space: pre-wrap;
  overflow-x: hidden;
  font-family: 'SFMono-Regular', Consolas, 'Courier New', monospace;
  font-size: 11.5px;
  line-height: 1.65;
  word-break: break-word;
  overflow-wrap: anywhere;
}
.resp-pre :deep(.rp-key)  { color: #89b4fa; }
.resp-pre :deep(.rp-str)  { color: #a6e3a1; }
.resp-pre :deep(.rp-num)  { color: #fab387; }
.resp-pre :deep(.rp-bool) { color: #cba6f7; }
.resp-pre :deep(.rp-null) { color: #6c7086; font-style: italic; }

/* 分析 */
.analysis {
  font-size: 13px;
  line-height: 1.85;
  color: #4b5160;
  background: #f8fbff;
  border: 1px solid #e3ecfa;
  border-radius: 8px;
  padding: 16px 18px;
}
.analysis :deep(h1), .analysis :deep(h2), .analysis :deep(h3) {
  font-size: 14px;
  margin: 12px 0 6px;
  color: #1d4ed8;
}
.analysis :deep(ul), .analysis :deep(ol) { padding-left: 20px; }
.analysis :deep(code) {
  background: #eef2f8;
  padding: 1px 5px;
  border-radius: 3px;
  font-size: 12px;
}
.analysis :deep(table) { min-width: 0; }

/* 底部 */
.sc-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 22px 28px 26px;
  border-top: 1px solid #f0f2f5;
  margin-top: 20px;
  flex-wrap: wrap;
}
.expire { font-size: 12px; color: #c0c4cc; }

.share-note {
  max-width: 1080px;
  margin: 14px auto 0;
  text-align: center;
  font-size: 12px;
  color: #b6bac2;
  line-height: 1.7;
}

/* 参数 ↔ 结果对照 */
.cmp-chain { font-size: 12px; color: #606266; margin-bottom: 10px; }
.chain-tag {
  display: inline-block;
  margin: 0 4px 2px 0;
  padding: 1px 8px;
  border-radius: 3px;
  background: #f4f4f5;
  color: #606266;
  font-size: 11px;
}
.cmp-row-badge {
  display: inline-block;
  padding: 0 6px;
  border-radius: 9px;
  background: #ecf5ff;
  color: #409eff;
  font-size: 11px;
  font-weight: 600;
  line-height: 18px;
}
.cmp-inner { min-width: 720px; }
.cmp-param { max-width: 260px; }
.cmp-link { color: #409eff; text-decoration: underline; word-break: break-all; }
.cmp-link:hover { color: #66b1ff; }
.clamp-3 {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
  overflow: hidden;
  word-break: break-all;
}
.cmp-vars-cell { max-width: 200px; word-break: break-all; }
.cmp-rowvars { margin-top: 10px; border-top: 1px dashed #e6ebf3; padding-top: 8px; }
.cmp-rowvars-title { font-size: 11px; color: #909399; margin-bottom: 6px; }
.rv-item { display: flex; gap: 8px; font-size: 12px; padding: 3px 0; align-items: flex-start; }
.rv-k { font-weight: 600; color: #606266; flex-shrink: 0; }
.rv-v {
  color: #909399;
  font-family: monospace;
  word-break: break-all;
  white-space: pre-wrap;
  cursor: pointer;
}
.rv-v.open {
  max-height: 300px;
  overflow: auto;
  background: #fff;
  border: 1px solid #eef0f4;
  border-radius: 6px;
  padding: 6px 8px;
}

@media (max-width: 640px) {
  .share-page { padding: 12px 8px 28px; }
  .sc-head { padding: 20px 16px; }
  .sc-badge { position: static; display: inline-block; margin-top: 10px; }
  .stats { grid-template-columns: repeat(2, 1fr); padding: 16px 16px 0; }
  .sec { padding: 16px 16px 4px; }
  .sc-foot { padding: 18px 16px 22px; }
}
</style>
