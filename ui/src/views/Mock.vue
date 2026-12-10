<template>
  <div class="mock-page">
    <div class="page-header">
      <el-button type="primary" :icon="Plus" @click="showDialog(null)">新建规则</el-button>
      <el-button type="success" :icon="MagicStick" @click="openAiDialog">AI 生成</el-button>
      <span style="font-size:13px;color:#909399;margin-left:12px">
        Mock 服务地址：<code style="background:#f0f0f0;padding:2px 6px;border-radius:4px">{{ mockBaseUrl }}/mock/your/path</code>
      </span>
    </div>

    <el-table :data="rules" stripe v-loading="loading" style="margin-top:12px">
      <el-table-column label="启用" width="65" align="center">
        <template #default="{ row }">
          <el-switch v-model="row.enabled" @change="toggleRule(row)" />
        </template>
      </el-table-column>
      <el-table-column label="名称" prop="name" min-width="140" show-overflow-tooltip>
        <template #default="{ row }">
          <span>{{ row.name }}</span>
          <el-tag v-if="row.source === 'ai'" size="small" type="warning" effect="plain" style="margin-left:6px">AI</el-tag>
          <el-tag v-else-if="row.source === 'from_case'" size="small" type="success" effect="plain" style="margin-left:6px">用例</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="方法" width="80" align="center">
        <template #default="{ row }">
          <el-tag :type="methodColor(row.method)" size="small">{{ row.method }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="路径" prop="path" min-width="200" show-overflow-tooltip>
        <template #default="{ row }">
          <code style="font-size:12px">/mock{{ row.path }}</code>
        </template>
      </el-table-column>
      <el-table-column label="状态码" width="80" align="center" prop="status_code" />
      <el-table-column label="延迟" width="80" align="center">
        <template #default="{ row }">{{ row.delay_ms ? `${row.delay_ms}ms` : '—' }}</template>
      </el-table-column>
      <el-table-column label="操作" width="120" align="center">
        <template #default="{ row }">
          <el-button size="small" text type="primary" @click="showDialog(row)">编辑</el-button>
          <el-button size="small" text type="danger" @click="deleteRule(row.id)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <!-- 新建/编辑 Dialog -->
    <el-dialog v-model="dialogVisible" :title="editing ? '编辑规则' : '新建规则'" width="640px">
      <el-form :model="form" label-width="90px" size="small">
        <el-form-item label="名称" required>
          <el-input v-model="form.name" />
        </el-form-item>
        <el-row :gutter="12">
          <el-col :span="8">
            <el-form-item label="HTTP 方法">
              <el-select v-model="form.method" style="width:100%">
                <el-option v-for="m in ['GET','POST','PUT','DELETE','PATCH','ANY']" :key="m" :label="m" :value="m" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="16">
            <el-form-item label="路径">
              <el-input v-model="form.path" placeholder="/api/users/{id}">
                <template #prepend>/mock</template>
              </el-input>
            </el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="12">
          <el-col :span="8">
            <el-form-item label="状态码">
              <el-input-number v-model="form.status_code" :min="100" :max="599" controls-position="right" style="width:100%" />
            </el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="延迟(ms)">
              <el-input-number v-model="form.delay_ms" :min="0" :max="30000" controls-position="right" style="width:100%" />
            </el-form-item>
          </el-col>
          <el-col :span="8">
            <el-form-item label="启用">
              <el-switch v-model="form.enabled" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="匹配参数">
          <div style="width:100%">
            <div style="font-size:12px;color:#909399;margin-bottom:6px">
              GET：填 Query 参数；POST/PUT：填 Body 字段名。留空则匹配所有请求，填了则仅当请求包含这些字段时命中。
            </div>
            <div v-for="(row, i) in form.matchParamRows" :key="i"
              style="display:flex;gap:6px;margin-bottom:6px;align-items:center">
              <el-input v-model="row.key" placeholder="参数名" style="flex:1" size="small" />
              <el-input v-model="row.value" placeholder="期望值（留空=仅要求字段存在）" style="flex:2" size="small" />
              <el-button size="small" text type="danger" @click="form.matchParamRows.splice(i,1)">
                <el-icon><Delete /></el-icon>
              </el-button>
            </div>
            <el-button size="small" @click="form.matchParamRows.push({key:'',value:''})">+ 添加匹配参数</el-button>
          </div>
        </el-form-item>
        <el-form-item label="响应头">
          <div style="width:100%">
            <div v-for="(row, i) in form.headerRows" :key="i"
              style="display:flex;gap:6px;margin-bottom:6px;align-items:center">
              <el-input v-model="row.key" placeholder="Header 名" style="flex:1" size="small" />
              <el-input v-model="row.value" placeholder="值" style="flex:2" size="small" />
              <el-button size="small" text type="danger" @click="form.headerRows.splice(i,1)">
                <el-icon><Delete /></el-icon>
              </el-button>
            </div>
            <el-button size="small" @click="form.headerRows.push({key:'',value:''})">+ 添加</el-button>
          </div>
        </el-form-item>
        <el-form-item label="响应体">
          <el-input v-model="form.response_body" type="textarea" :rows="8"
            placeholder='{"code": 0, "data": {"id": "{{param0}}"}, "message": "success"}'
            style="font-family:monospace;font-size:12px" />
          <div style="font-size:12px;color:#909399;margin-top:4px">
            路径参数可用 <code>&#123;&#123;param0&#125;&#125;</code>、<code>&#123;&#123;param1&#125;&#125;</code> 引用；查询参数用 <code>&#123;&#123;key_name&#125;&#125;</code>
          </div>
          <div style="margin-top:6px;display:flex;align-items:center;gap:10px">
            <el-input v-model="previewQuery" size="small" placeholder='样例 Query JSON，如 {"id":"7"}（供 {{var}} 替换）' style="flex:1" />
            <el-button size="small" :icon="View" :loading="previewing" @click="doPreview">试渲染</el-button>
            <el-button size="small" text type="primary" @click="legendVisible = !legendVisible">
              {{ legendVisible ? '收起' : '展开' }}动态语法图例
            </el-button>
          </div>
          <el-collapse-transition>
            <div v-show="legendVisible" style="margin-top:6px;background:#fafafa;border:1px solid #ebeef5;border-radius:4px;padding:8px 10px;font-size:12px;line-height:1.7">
              <div>支持 Mock.js 子集（每次请求动态生成，无需 <code>@</code> 以外的运行时）：</div>
              <div>整字段：<code>@cname</code> <code>@integer(1,100)</code> <code>@float(1,99,2)</code> <code>@boolean</code> <code>@id</code> <code>@guid</code> <code>@email</code> <code>@url</code> <code>@ip</code> <code>@mobile</code> <code>@datetime</code> <code>@date</code> <code>@time</code> <code>@csentence</code> <code>@ctitle</code> <code>@image('200x200')</code></div>
              <div>内嵌：<code>"msg": "共 @integer(1,9) 条"</code></div>
              <div>数组重复：<code>"list|3": [ 单条模板 ]</code> → 生成 3 条逐条不同；<code>"list|1-5": [...]</code> 随机条数</div>
              <div>数值区间：<code>"total|10-200": 1</code></div>
              <div style="color:#909399">不含以上语法的模板按普通静态 JSON 处理，与旧规则完全兼容。</div>
            </div>
          </el-collapse-transition>
          <el-input v-if="previewResult" v-model="previewResult" type="textarea" :rows="6" readonly
            style="font-family:monospace;font-size:12px;margin-top:8px" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="form.description" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" @click="saveRule" :loading="saving">保存</el-button>
      </template>
    </el-dialog>

    <!-- AI 生成 Mock 对话框 -->
    <el-dialog v-model="aiDialogVisible" title="AI 生成 Mock 接口" width="820px" :close-on-click-modal="false">
      <el-form label-width="80px" size="small">
        <el-form-item label="输入类型">
          <el-radio-group v-model="aiForm.kind" :disabled="aiCaseMode">
            <el-radio-button value="description">接口描述</el-radio-button>
            <el-radio-button value="swagger">Swagger / OpenAPI</el-radio-button>
            <el-radio-button value="curl">curl 命令</el-radio-button>
            <el-radio-button value="case" v-if="aiCaseMode">从接口用例</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="接口内容">
          <el-input v-model="aiForm.text" type="textarea" :rows="7" :readonly="aiCaseMode"
            :placeholder="aiPlaceholder" style="font-family:monospace;font-size:12px" />
        </el-form-item>
        <el-row :gutter="12">
          <el-col :span="14">
            <el-form-item label="Base URL">
              <el-input v-model="aiForm.base_url" placeholder="可选，仅参考，如 https://api.example.com" />
            </el-form-item>
          </el-col>
          <el-col :span="10">
            <el-form-item label="项目ID">
              <el-input-number v-model="aiForm.project_id" :min="0" controls-position="right" placeholder="可选" style="width:100%" />
            </el-form-item>
          </el-col>
        </el-row>
      </el-form>

      <div v-if="aiGenerating" style="text-align:center;padding:20px 0">
        <el-icon class="is-loading" :size="22"><Loading /></el-icon>
        <div style="margin-top:8px;color:#909399;font-size:13px">正在调用 AI 生成多场景 Mock 规则…</div>
      </div>

      <div v-if="aiRules.length" style="margin-top:6px">
        <div style="font-size:13px;color:#606266;margin-bottom:8px">
          共生成 <b>{{ aiRules.length }}</b> 条，可逐条编辑、勾选后批量保存：
        </div>
        <div v-for="(r, i) in aiRules" :key="i"
          style="border:1px solid #ebeef5;border-radius:6px;padding:10px 12px;margin-bottom:10px">
          <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px">
            <el-checkbox v-model="r._checked" />
            <el-input v-model="r.name" size="small" style="width:200px" placeholder="规则名" />
            <el-tag size="small" :type="scenarioColor(r.scenario)">{{ r.scenario }}</el-tag>
            <el-select v-model="r.method" size="small" style="width:90px">
              <el-option v-for="m in ['GET','POST','PUT','DELETE','PATCH','ANY']" :key="m" :label="m" :value="m" />
            </el-select>
            <el-input v-model="r.path" size="small" style="flex:1" placeholder="/api/users/{id}" />
            <span style="font-size:12px;color:#909399">状态码</span>
            <el-input-number v-model="r.status_code" size="small" :min="100" :max="599" controls-position="right" style="width:100px" />
          </div>
          <div v-if="r._warnings && r._warnings.length" style="margin-bottom:6px">
            <el-alert v-for="(w, wi) in r._warnings" :key="wi" :title="w" type="warning" :closable="false" show-icon style="margin-bottom:4px" />
          </div>
          <div style="font-size:12px;color:#909399;margin-bottom:4px">响应体模板</div>
          <el-input v-model="r.response_body" type="textarea" :rows="5" style="font-family:monospace;font-size:12px" />
        </div>
      </div>

      <template #footer>
        <el-button @click="aiDialogVisible = false">取消</el-button>
        <el-button type="success" :loading="aiGenerating" @click="runAiGenerate">
          {{ aiRules.length ? '重新生成' : '生成' }}
        </el-button>
        <el-button type="primary" :disabled="!aiRules.length" :loading="aiSaving" @click="saveAiSelected">
          保存选中（{{ aiSelectedCount }}）
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Delete, MagicStick, View, Loading } from '@element-plus/icons-vue'
import api, { mockApi } from '../api'
import { useWorkspaceStore } from '../stores/workspace'

const wsStore = useWorkspaceStore()

const rules = ref([])
const loading = ref(false)
const dialogVisible = ref(false)
const editing = ref(null)
const saving = ref(false)

// 试渲染 / 图例
const legendVisible = ref(false)
const previewing = ref(false)
const previewResult = ref('')
const previewQuery = ref('')

// AI 生成
const aiDialogVisible = ref(false)
const aiGenerating = ref(false)
const aiSaving = ref(false)
const aiRules = ref([])
const aiCaseMode = ref(false)
const aiForm = reactive({ kind: 'description', text: '', base_url: '', project_id: undefined })
let aiCaseContext = null  // kind=case 时传给后端的用例上下文

const aiSelectedCount = computed(() => aiRules.value.filter(r => r._checked).length)
const aiPlaceholder = computed(() => {
  if (aiForm.kind === 'curl') return "curl -X GET 'https://api.example.com/users/1' -H 'Authorization: Bearer xxx'"
  if (aiForm.kind === 'swagger') return "粘贴 Swagger / OpenAPI 片段（paths 定义）"
  if (aiForm.kind === 'case') return '（从接口用例转入，内容已预填）'
  return '例：用户详情接口 GET /api/users/{id}，返回 {code, data:{id, name, email, createdAt}, message}，需要正常、参数错误、未登录三种场景'
})

const mockBaseUrl = computed(() => window.location.origin)

const form = reactive({
  name: '', method: 'GET', path: '/', status_code: 200, delay_ms: 0,
  enabled: true, description: '', response_body: '{"code": 0, "data": {}}',
  headerRows: [{ key: 'Content-Type', value: 'application/json' }],
  matchParamRows: [],  // [{key, value}] 请求匹配参数
})

const methodColor = (m) => ({
  GET: 'success', POST: 'primary', PUT: 'warning', DELETE: 'danger', PATCH: 'warning', ANY: 'info'
}[m] || 'info')

const loadRules = async () => {
  loading.value = true
  try {
    const params = wsStore.currentId ? { workspace_id: wsStore.currentId } : {}
    const res = await api.get('/mock/rules', { params })
    rules.value = res
  } finally {
    loading.value = false
  }
}

const showDialog = (rule) => {
  editing.value = rule
  previewResult.value = ''
  legendVisible.value = false
  if (rule) {
    Object.assign(form, {
      name: rule.name, method: rule.method, path: rule.path,
      status_code: rule.status_code, delay_ms: rule.delay_ms || 0,
      enabled: rule.enabled, description: rule.description || '',
      response_body: rule.response_body || '',
      headerRows: Object.entries(rule.response_headers || {}).map(([k, v]) => ({ key: k, value: v })),
      matchParamRows: Object.entries(rule.match_params || {}).map(([k, v]) => ({ key: k, value: v })),
    })
  } else {
    Object.assign(form, {
      name: '', method: 'GET', path: '/', status_code: 200, delay_ms: 0,
      enabled: true, description: '', response_body: '{"code": 0, "data": {}}',
      headerRows: [{ key: 'Content-Type', value: 'application/json' }],
      matchParamRows: [],
    })
  }
  dialogVisible.value = true
}

const saveRule = async () => {
  if (!form.name || !form.path) return ElMessage.warning('名称和路径必填')
  saving.value = true
  try {
    const payload = {
      name: form.name, method: form.method, path: form.path,
      status_code: form.status_code, delay_ms: form.delay_ms,
      enabled: form.enabled, description: form.description,
      response_body: form.response_body,
      response_headers: Object.fromEntries(
        form.headerRows.filter(r => r.key.trim()).map(r => [r.key.trim(), r.value])
      ),
      match_params: Object.fromEntries(
        form.matchParamRows.filter(r => r.key.trim()).map(r => [r.key.trim(), r.value])
      ),
      workspace_id: wsStore.currentId || null,
    }
    if (editing.value) {
      const updated = await api.put(`/mock/rules/${editing.value.id}`, payload)
      const idx = rules.value.findIndex(r => r.id === updated.id)
      if (idx !== -1) rules.value[idx] = updated
      ElMessage.success('规则已更新')
    } else {
      const created = await api.post('/mock/rules', payload)
      rules.value.unshift(created)
      ElMessage.success('规则已创建')
    }
    dialogVisible.value = false
  } catch (e) {
    ElMessage.error('保存失败：' + (e?.response?.data?.detail || e?.message))
  } finally {
    saving.value = false
  }
}

const toggleRule = async (rule) => {
  try {
    await api.put(`/mock/rules/${rule.id}`, { enabled: rule.enabled })
  } catch (e) {
    rule.enabled = !rule.enabled
    ElMessage.error('更新失败')
  }
}

const deleteRule = async (id) => {
  await ElMessageBox.confirm('确定删除该规则？', '警告', { type: 'warning' })
  await api.delete(`/mock/rules/${id}`)
  rules.value = rules.value.filter(r => r.id !== id)
  ElMessage.success('已删除')
}

// ── 试渲染（动态引擎预览） ──────────────────────────────────────────────
const doPreview = async () => {
  if (!form.response_body) return ElMessage.warning('响应体为空')
  let query = {}
  if (previewQuery.value.trim()) {
    try { query = JSON.parse(previewQuery.value) }
    catch { return ElMessage.error('样例 Query 不是合法 JSON') }
  }
  previewing.value = true
  try {
    const res = await mockApi.renderPreview({
      response_body: form.response_body,
      query, path_params: {}, seed: null,
    })
    previewResult.value = res?.dynamic
      ? res.rendered
      : (res?.rendered + '\n\n（该模板不含动态语法，渲染结果与输入一致）')
    if (!res?.dynamic) ElMessage.info('该模板未使用动态语法，按静态返回')
  } catch (e) {
    ElMessage.error('试渲染失败：' + (e?.response?.data?.detail || e?.message))
  } finally {
    previewing.value = false
  }
}

// ── AI 生成 ─────────────────────────────────────────────────────────────
const scenarioColor = (s) => ({
  '成功': 'success', '参数错误': 'warning', '鉴权失败': 'danger', '空数据': 'info',
}[s] || 'info')

const openAiDialog = () => {
  aiCaseMode.value = false
  aiCaseContext = null
  aiForm.kind = 'description'
  aiForm.text = ''
  aiForm.base_url = ''
  aiForm.project_id = undefined
  aiRules.value = []
  aiDialogVisible.value = true
}

// 从 ApiTest 用例页转入（sessionStorage 传递上下文）
const openAiDialogFromCase = (ctx) => {
  aiCaseMode.value = true
  aiCaseContext = ctx
  aiForm.kind = 'case'
  const method = (ctx.method || 'GET').toUpperCase()
  const path = ctx.path || '/'
  aiForm.text = [
    `方法：${method}`,
    `路径：${path}`,
    ctx.name ? `接口名：${ctx.name}` : '',
    ctx.description ? `接口描述：${ctx.description}` : '',
    '',
    ctx.real_response ? '真实响应体：' : '（无真实响应样本，请基于 method/path/描述推断合理的响应结构）',
    ctx.real_response ? (typeof ctx.real_response === 'string' ? ctx.real_response : JSON.stringify(ctx.real_response, null, 2)) : '',
  ].filter(Boolean).join('\n')
  aiForm.base_url = ctx.base_url || ''
  aiForm.project_id = ctx.project_id || undefined
  aiRules.value = []
  aiDialogVisible.value = true
}

const runAiGenerate = async () => {
  if (!aiForm.text.trim()) return ElMessage.warning('请先填写接口内容')
  aiGenerating.value = true
  aiRules.value = []
  try {
    const payload = {
      text: aiForm.text,
      kind: aiForm.kind,
      base_url: aiForm.base_url,
      project_id: aiForm.project_id || null,
      workspace_id: wsStore.currentId || null,
    }
    if (aiForm.kind === 'case' && aiCaseContext) payload.case_context = aiCaseContext
    const res = await mockApi.aiGenerate(payload)
    const rules = res?.rules || []
    if (!rules.length) { ElMessage.warning('未生成任何规则，请补充接口描述后重试'); return }
    aiRules.value = rules.map(r => ({ ...r, _checked: true }))
    ElMessage.success(`已生成 ${rules.length} 条，可编辑后保存`)
  } catch (e) {
    const detail = e?.response?.data?.detail || e?.message || ''
    const low = String(detail).toLowerCase()
    let tip = 'AI 生成失败：' + (detail || '未知错误')
    if (e?.response?.status === 502 || low.includes('403') || low.includes('invalid api')
        || low.includes('unauthorized') || low.includes('timeout') || low.includes('timed out')) {
      tip += '（可能是大模型未配置 / API Key 无效 / 出口 IP 未白名单 / 超时，请先到「大模型配置」核实后重试）'
    }
    ElMessage.error(tip)
  } finally {
    aiGenerating.value = false
  }
}

const saveAiSelected = async () => {
  const selected = aiRules.value.filter(r => r._checked)
  if (!selected.length) return ElMessage.warning('请至少勾选一条')
  aiSaving.value = true
  try {
    const payloadRules = selected.map(r => {
      const { _checked, _warnings, scenario, ...rest } = r
      return {
        ...rest,
        project_id: aiForm.project_id || null,
        workspace_id: wsStore.currentId || null,
      }
    })
    const res = await mockApi.batchCreate(payloadRules)
    const created = res?.created || []
    const failed = res?.failed || []
    created.forEach(c => rules.value.unshift(c))
    if (failed.length) ElMessage.warning(`已保存 ${created.length} 条，${failed.length} 条失败`)
    else ElMessage.success(`已保存 ${created.length} 条 Mock 规则`)
    aiDialogVisible.value = false
  } catch (e) {
    ElMessage.error('保存失败：' + (e?.response?.data?.detail || e?.message))
  } finally {
    aiSaving.value = false
  }
}

onMounted(() => {
  loadRules()
  // 检查是否有从 ApiTest 转入的用例上下文
  try {
    const raw = sessionStorage.getItem('mock_from_case')
    if (raw) {
      sessionStorage.removeItem('mock_from_case')
      const ctx = JSON.parse(raw)
      openAiDialogFromCase(ctx)
    }
  } catch (e) { /* 忽略解析错误 */ }
})
</script>

<style scoped>
.mock-page { padding: 0; }
.page-header { display: flex; align-items: center; margin-bottom: 4px; }
</style>
