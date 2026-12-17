<template>
  <div class="case-result-expand">
    <div style="margin-bottom:6px;display:flex;align-items:flex-start">
      <strong>请求URL：</strong><code style="flex:1;word-break:break-all;margin-right:8px;font-size:12px">{{ row.url }}</code>
      <el-button size="small" text @click="copyCurlCommand(row)" style="flex-shrink:0;font-size:11px;padding:0 4px;height:20px">复制</el-button>
    </div>
    <div v-if="requestBodyText" style="margin-bottom:8px">
      <div style="display:flex;align-items:center;gap:6px;margin-bottom:5px">
        <strong style="font-size:12px;color:#555">请求参数</strong>
        <span style="background:#f0f5ff;color:#2f54eb;border-radius:3px;padding:0 5px;font-size:11px;line-height:18px">{{ bodyTypeLabel }}</span>
        <span v-if="row.body_type === 'multipart'" style="font-size:11px;color:#999">文件字段为附件库引用，发送时替换为真实字节</span>
        <el-button size="small" text style="height:18px;font-size:11px;color:#1677ff;padding:0"
          @click="reqOpen = !reqOpen">{{ reqOpen ? '收起 ▲' : `展开 ▼（${requestBodyText.length} 字符）` }}</el-button>
        <el-button size="small" text style="margin-left:auto;height:18px;font-size:11px;color:#999;padding:0"
          @click="copyResponseText(requestBodyText)">复制</el-button>
      </div>
      <template v-if="reqOpen">
        <json-tree-view v-if="isFullJson(requestBodyText)" :text="requestBodyText" :max-height="300" />
        <pre v-else class="response-preview-code request-body-code" v-html="formatResponsePreview(requestBodyText)"></pre>
      </template>
    </div>
    <div v-if="row.assertions?.length" style="margin-bottom:8px">
      <div style="font-weight:500;font-size:12px;color:#555;margin-bottom:5px">断言结果</div>
      <div class="assertion-list">
        <div v-for="(a, i) in row.assertions" :key="i"
             class="assertion-row" :class="a.passed ? 'ar-pass' : 'ar-fail'">
          <div class="ar-main">
            <span class="ar-icon">{{ a.passed ? '✓' : '✗' }}</span>
            <span class="ar-desc">
              <template v-if="a.type === 'status_code'">状态码</template>
              <template v-else-if="a.type === 'json_path'">
                <span style="color:#888;font-size:11px">JSON Path</span>
                <el-tooltip :content="a.path" placement="top" :show-after="300" :disabled="!a.path || a.path.length < 28">
                  <code class="ar-path">{{ a.path }}</code>
                </el-tooltip>
                <span class="ar-op">{{ matchTypeLabel(a.match_type || 'equals') }}</span>
              </template>
              <template v-else-if="a.type === 'response_time'">响应时间</template>
              <template v-else-if="a.type === 'header'">
                <span style="color:#888;font-size:11px">响应头</span>
                <el-tooltip :content="a.name || a.path" placement="top" :show-after="300">
                  <code class="ar-path">{{ a.name || a.path }}</code>
                </el-tooltip>
                <span class="ar-op">{{ matchTypeLabel(a.match_type || 'equals') }}</span>
              </template>
              <template v-else-if="a.type === 'response_size'">
                <span style="color:#888;font-size:11px">响应体大小</span>
                <span class="ar-op">{{ a.op || '<=' }}</span>
              </template>
              <template v-else>{{ a.type }}</template>
            </span>
            <span v-if="a.type === 'response_time'" class="ar-kv">
              <span class="ar-kv-label">限制</span><code>≤ {{ a.max_ms }}ms</code>
            </span>
            <span v-else-if="a.type === 'response_size'" class="ar-kv">
              <span class="ar-kv-label">期望</span><code>{{ a.op || '<=' }} {{ a.expected }} 字节</code>
            </span>
            <span v-else-if="!['exists','not_exists','not_empty'].includes(a.match_type) && a.expected !== undefined && a.expected !== null" class="ar-kv">
              <span class="ar-kv-label">期望</span><code>{{ a.expected }}</code>
            </span>
            <template v-if="a.type === 'response_time'">
              <span class="ar-arrow">→</span>
              <span class="ar-kv" :class="a.passed ? 'ar-actual-pass' : 'ar-actual-fail'">
                <code>{{ a.actual_ms }}ms</code>
              </span>
            </template>
            <template v-else-if="a.actual !== undefined && a.actual !== null">
              <span class="ar-arrow">→</span>
              <span class="ar-kv" :class="a.passed ? 'ar-actual-pass' : 'ar-actual-fail'">
                <span class="ar-kv-label">实际</span><code>{{ a.actual }}</code>
              </span>
            </template>
          </div>
          <div v-if="a.error" class="ar-error">{{ a.error }}</div>
        </div>
      </div>
    </div>
    <div v-if="row.setup_results?.length"
      style="margin-bottom:6px;background:#f7f9fc;border:1px solid #e3e8ef;border-radius:4px;padding:5px 8px">
      <div style="font-size:11px;color:#5b6b7f;font-weight:600;margin-bottom:3px">前置用例（本条专用）</div>
      <div v-for="(s, si) in row.setup_results" :key="si"
        style="display:flex;gap:6px;align-items:baseline;font-size:11px;line-height:1.7">
        <el-tag :type="s.status === 'passed' ? 'success' : (s.status === 'skipped' ? 'info' : 'danger')"
          size="small" effect="plain">{{ setupStatusText(s.status) }}</el-tag>
        <span style="color:#334155">{{ s.label }}</span>
        <span v-if="s.status_code" style="color:#94a3b8;font-family:monospace">{{ s.status_code }} · {{ s.duration_ms }}ms</span>
        <span v-if="s.error" style="color:#f56c6c">{{ s.error }}</span>
      </div>
    </div>
    <div v-if="row.poll"
      style="margin-bottom:6px;background:#fff7e6;border:1px solid #ffd591;border-radius:4px;padding:5px 8px">
      <div style="font-size:11px;color:#ad6800;font-weight:600;margin-bottom:2px">轮询等待</div>
      <div style="font-size:11px;color:#874d00;line-height:1.7">
        共请求 {{ row.poll.attempts }} 次
        <template v-if="row.poll.path"> · 校验 <code style="font-family:monospace">{{ row.poll.path }}</code> 期望 {{ row.poll.expect }}</template>
        <span :style="row.poll.satisfied ? 'color:#52c41a;margin-left:6px' : 'color:#f56c6c;margin-left:6px'">
          → {{ row.poll.satisfied ? '条件已满足' : `超时未满足（最长等 ${row.poll.max_wait_ms}ms）` }}
        </span>
      </div>
    </div>
    <div v-if="row.error && row.status === 'failed'" style="margin-bottom:6px;color:#f56c6c">
      <strong>错误：</strong>{{ row.error }}
    </div>
    <div v-if="row.extracted_vars && Object.keys(row.extracted_vars).length"
      style="margin-bottom:6px;background:#f0f9eb;border:1px solid #b7eb8f;border-radius:4px;padding:5px 8px">
      <div style="font-size:11px;color:#52c41a;font-weight:600;margin-bottom:3px">变量已提取</div>
      <div v-for="(val, name) in row.extracted_vars" :key="name"
        style="font-family:monospace;font-size:11px;color:#389e0d">
        {{ varRef(name) }} = {{ formatVarValue(val) }}
      </div>
    </div>
    <div v-if="row.response_preview" style="margin-top:8px">
      <div style="display:flex;align-items:center;gap:6px;margin-bottom:5px">
        <strong style="font-size:12px;color:#555">响应内容</strong>
        <span v-if="isJsonResponse(row.response_preview)"
          style="background:#e6f4ff;color:#1677ff;border-radius:3px;padding:0 5px;font-size:11px;line-height:18px">JSON</span>
        <span v-else style="background:#f0f0f0;color:#888;border-radius:3px;padding:0 5px;font-size:11px;line-height:18px">Text</span>
        <el-button size="small" text style="height:18px;font-size:11px;color:#1677ff;padding:0"
          @click="respOpen = !respOpen">{{ respOpen ? '收起 ▲' : `展开 ▼（${String(row.response_preview).length} 字符）` }}</el-button>
        <el-button size="small" text style="margin-left:auto;height:18px;font-size:11px;color:#999;padding:0"
          @click="copyResponseText(row.response_preview)">复制</el-button>
      </div>
      <template v-if="respOpen">
        <json-tree-view v-if="isFullJson(row.response_preview)" :text="row.response_preview" />
        <pre v-else class="response-preview-code" v-html="formatResponsePreview(row.response_preview)"></pre>
      </template>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import JsonTreeView from './JsonTreeView.vue'
import {
  matchTypeLabel, varRef, setupStatusText,
  isJsonResponse, isFullJson, formatResponsePreview, formatVarValue,
} from './resultFormat'

// 单条接口执行/报告结果对象：字段由执行器返回并原样入库，
// 包含 url / method / body / body_raw / body_type / assertions / setup_results /
// poll / extracted_vars / response_preview / status / error 等。
const props = defineProps({
  row: { type: Object, required: true },
})

// 请求参数展示文本：取变量替换后实际发送的内容。
// raw 类型的文本在 body_raw（body 为空）；json/form/multipart 在 body。
// GET/DELETE 无请求体时为空不展示，query 参数已拼在请求 URL 里。
const requestBodyText = computed(() => {
  const row = props.row
  if (row.body_type === 'raw') return row.body_raw || ''
  const b = row.body
  if (b === null || b === undefined || b === '') return ''
  if (typeof b === 'object') return JSON.stringify(b)
  return String(b)
})

const bodyTypeLabel = computed(() => ({
  json: 'JSON', form: 'Form', raw: 'Raw', multipart: 'Multipart',
}[props.row.body_type] || props.row.body_type || 'JSON'))

// 长文本默认收起：几千字的 prompt/响应会撑满屏，需要时再展开；短内容保持展开。
// v-if 而非 v-show：收起时不渲染高亮 HTML，大 JSON 也不白费性能。
const AUTO_COLLAPSE_CHARS = 1200
const reqOpen = ref(requestBodyText.value.length <= AUTO_COLLAPSE_CHARS)
const respOpen = ref(String(props.row.response_preview || '').length <= AUTO_COLLAPSE_CHARS)
// 同一实例被复用到另一行时重置折叠态，避免上一行的手动收起影响新行
watch(() => props.row, () => {
  reqOpen.value = requestBodyText.value.length <= AUTO_COLLAPSE_CHARS
  respOpen.value = String(props.row.response_preview || '').length <= AUTO_COLLAPSE_CHARS
})

const copyResponseText = (text) => {
  navigator.clipboard.writeText(text).then(() => ElMessage.success('已复制')).catch(() => ElMessage.error('复制失败'))
}

const copyCurlCommand = (row) => {
  let parts = [`curl -X ${row.method || 'GET'}`]
  // URL 用双引号包裹，避免 shell 特殊字符问题
  const url = (row.url || '').replace(/"/g, '\\"')
  parts.push(`"${url}"`)
  // POST/PUT/PATCH 有 body 时追加请求体
  const hasBody = ['POST', 'PUT', 'PATCH'].includes(row.method) && row.body
  if (row.body_type === 'multipart') {
    // multipart 的文件参数在附件库里，命令行复现不了字节内容，只给结构提示
    parts.push('-F \'<字段见用例附件库，curl 无法直接复现文件参数>\'')
  } else if (hasBody) {
    const bodyData = typeof row.body === 'string' ? row.body : row.body
    const bodyObj = typeof bodyData === 'string' ? (() => { try { return JSON.parse(bodyData) } catch { return null } })() : bodyData
    if (bodyObj && (typeof bodyObj === 'object' ? Object.keys(bodyObj).length > 0 : true)) {
      parts.push('-H "Content-Type: application/json"')
      const bodyStr = JSON.stringify(bodyObj)
      // 单引号包裹 body，内部单引号转义
      const escaped = bodyStr.replace(/'/g, "'\\''")
      parts.push(`-d '${escaped}'`)
    }
  }
  const cmd = parts.join(' \\\n  ')
  navigator.clipboard.writeText(cmd).then(() => ElMessage.success('已复制 curl 命令')).catch(() => ElMessage.error('复制失败'))
}
</script>

<style scoped>
.case-result-expand {
  padding: 10px 24px;
  font-size: 12px;
}

/* 断言结果列表 */
.assertion-list { display: flex; flex-direction: column; gap: 3px; }

.assertion-row {
  border-left: 3px solid;
  border-radius: 0 5px 5px 0;
  padding: 5px 10px;
  font-size: 12px;
  line-height: 1.5;
}

.ar-pass { border-left-color: #52c41a; background: #f6ffed; }
.ar-fail { border-left-color: #ff4d4f; background: #fff1f0; }

.ar-main { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }

.ar-icon { font-size: 13px; font-weight: 700; flex-shrink: 0; width: 14px; text-align: center; }
.ar-pass .ar-icon { color: #52c41a; }
.ar-fail .ar-icon { color: #ff4d4f; }

.ar-desc { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; font-weight: 500; color: #333; }

.ar-path {
  background: rgba(0,0,0,.07);
  padding: 0 5px;
  border-radius: 3px;
  font-family: 'SFMono-Regular', Consolas, monospace;
  font-size: 11px;
  color: #444;
  max-width: 260px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  display: inline-block;
  vertical-align: middle;
  cursor: default;
  font-weight: 400;
}

.ar-op {
  background: #e6f4ff;
  color: #1677ff;
  border-radius: 3px;
  padding: 0 5px;
  font-size: 11px;
  font-weight: 400;
}

.ar-kv { display: flex; align-items: center; gap: 3px; }
.ar-kv-label { color: #aaa; font-size: 11px; }
.ar-kv code {
  background: rgba(0,0,0,.07);
  padding: 0 5px;
  border-radius: 3px;
  font-family: 'SFMono-Regular', Consolas, monospace;
  font-size: 11px;
  color: #555;
  max-width: 200px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  display: inline-block;
  vertical-align: middle;
}

.ar-arrow { color: #bbb; font-size: 12px; }

.ar-actual-pass code { color: #389e0d !important; background: #d9f7be !important; }
.ar-actual-fail code { color: #cf1322 !important; background: #ffccc7 !important; }

.ar-error {
  margin-top: 3px;
  padding-left: 20px;
  color: #cf1322;
  font-size: 11px;
  font-style: italic;
}

/* 请求参数代码块：长 prompt 文本限高滚动，避免把断言/响应区挤到屏外 */
.response-preview-code.request-body-code { max-height: 300px; }

/* 响应内容代码块 */
.response-preview-code {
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

.response-preview-code :deep(.rp-key)  { color: #89b4fa; }
.response-preview-code :deep(.rp-str)  { color: #a6e3a1; }
.response-preview-code :deep(.rp-num)  { color: #fab387; }
.response-preview-code :deep(.rp-bool) { color: #cba6f7; }
.response-preview-code :deep(.rp-null) { color: #6c7086; font-style: italic; }
</style>
