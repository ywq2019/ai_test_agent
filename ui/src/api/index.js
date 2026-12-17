import axios from 'axios'
import { ElMessage } from 'element-plus'

const api = axios.create({
  baseURL: '/api/v1',
  timeout: 30000,
  headers: {
    'Content-Type': 'application/json'
  }
})

// ── 请求拦截器：自动附加 token ────────────────────────────────────────────────
api.interceptors.request.use(config => {
  const token = localStorage.getItem('token')
  if (token) config.headers['Authorization'] = `Bearer ${token}`
  return config
})

// ── 响应拦截器：401 跳登录页，其他错误统一提示 ───────────────────────────────
api.interceptors.response.use(
  response => response.data,
  error => {
    if (error.response?.status === 401) {
      localStorage.removeItem('token')
      localStorage.removeItem('username')
      localStorage.removeItem('role')
      // 用 import 动态拿 router，避免循环依赖；用 router.replace 而非 window.location.href，
      // 防止页面重载触发 App.vue onMounted 再次发请求造成死循环
      const currentPath = window.location.pathname
      if (currentPath !== '/login') {
        import('../router').then(({ default: router }) => {
          router.replace({ path: '/login', query: { redirect: currentPath } })
        })
      }
      return Promise.reject(error)
    }
    // 如果请求配置了 skipGlobalError，不展示全局错误提示（由调用方自行处理）
    if (error.config?.skipGlobalError) {
      return Promise.reject(error)
    }
    // 其他错误：取后端 detail 字段展示，没有则用通用提示
    const msg = error.response?.data?.detail || error.message || '请求失败，请稍后重试'
    // 不在登录页时才弹提示（避免循环）
    if (!window.location.pathname.includes('/login')) {
      ElMessage.error(msg)
    }
    return Promise.reject(error)
  }
)

export default api

/**
 * 读取接口错误信息。responseType=blob 的请求（下载类）失败时，
 * 错误体也是 Blob，需先转文本再解出后端 detail，否则只能看到「Request failed with status code 401」。
 * @param {Error} e axios 异常
 */
export async function readApiError(e) {
  const data = e?.response?.data
  if (data instanceof Blob) {
    try {
      return JSON.parse(await data.text())?.detail || e.message || '请求失败'
    } catch { return e.message || '请求失败' }
  }
  return data?.detail || e?.message || '请求失败'
}

/**
 * 通用 PDF 下载辅助：用 axios（携带 Authorization）fetch 二进制流，
 * 再以 <a> blob URL 触发下载，避免 window.open 丢失 token 的问题。
 * @param {string} url      后端 PDF 路径，如 /api/v1/pentest/tasks/1/pdf
 * @param {string} filename 下载文件名，如 report.pdf
 */
export async function downloadPdf(url, filename) {
  try {
    const blob = await api.get(url, { responseType: 'blob', timeout: 120000 })
    // 注意：axios 拦截器已 unwrap response.data，此处 blob 本身就是 Blob 对象
    const blobUrl = URL.createObjectURL(new Blob([blob], { type: 'application/pdf' }))
    const a = document.createElement('a')
    a.href = blobUrl
    a.download = filename || 'report.pdf'
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    setTimeout(() => URL.revokeObjectURL(blobUrl), 10000)
  } catch (e) {
    const msg = e.response?.data
      ? await e.response.data.text?.().catch(() => '') || e.message
      : e.message
    ElMessage.error('PDF 导出失败：' + msg)
  }
}

export const documentApi = {
  upload: (file) => {
    const formData = new FormData()
    formData.append('file', file)
    return api.post('/upload/document', formData, {
      headers: { 'Content-Type': 'multipart/form-data' }
    })
  },
  // 上传整个需求文件夹：files 为原生 File 数组，relPaths 是同序的 webkitRelativePath
  uploadFolder: (files, relPaths, batchId = '') => {
    const formData = new FormData()
    files.forEach((f) => formData.append('files', f))
    relPaths.forEach((rp) => formData.append('rel_paths', rp || ''))
    if (batchId) formData.append('batch_id', batchId)
    return api.post('/upload/documents', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 300000,
    })
  },
  // 直接引用本机需求文件夹 / 文档（服务与文档同机的本地部署场景）
  fromPath: (path) => api.post('/upload/document-from-path', { path }),
  // 上传需求图片（原型图 / 界面截图 / 流程图）：与文档共用 /upload/documents，
  // 服务端把图片统一落到批次目录的 images/ 子目录，返回 image_paths 供视觉模型解读
  uploadImages: (files, batchId = '') => {
    const formData = new FormData()
    files.forEach((f) => formData.append('files', f))
    files.forEach((f) => formData.append('rel_paths', `images/${f.name}`))
    if (batchId) formData.append('batch_id', batchId)
    return api.post('/upload/documents', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 300000,
    })
  },
  parse: (path) => api.post('/parse/document', { document_path: path })
}

export const aiCaseApi = {
  generate: (data, signal) => api.post('/ai-cases/generate', data, { timeout: 420000, signal }),
  // 取消生成：后端只把状态置为 cancelling 并立即返回，真正停下靠生成侧协作式探针；
  // 已生成的部分照常保留入库，最终状态 cancelled（等 ai_gen_cancelled 推送或轮询确认）
  cancelGenerate: (id) => api.post(`/ai-cases/${id}/cancel`),
  coverage: (id) => api.get(`/ai-cases/${id}/coverage`),
  list: (workspaceId = null) => api.get('/ai-cases', { params: workspaceId ? { workspace_id: workspaceId } : {} }),
  getById: (id) => api.get(`/ai-cases/${id}`),
  // 下载必须走 axios：后端 /download 要求登录，window.open 不会带 Authorization 头会被 401 拦下
  // skipGlobalError：blob 请求的错误体是 Blob，全局提示会弹出二进制对象，交由调用方解出 detail
  downloadBlob: (id, format) => api.get(`/ai-cases/${id}/download`, {
    params: { format }, responseType: 'blob', timeout: 120000, skipGlobalError: true,
  }),
  exportExcel: (id) => api.get(`/ai-cases/${id}/export-excel`, {
    responseType: 'blob', timeout: 60000, skipGlobalError: true,
  }),
  delete: (id) => api.delete(`/ai-cases/${id}`),
  // 单条用例 CRUD
  addCase: (recordId, data) => api.post(`/ai-cases/${recordId}/cases`, data),
  updateCase: (recordId, caseId, data) => api.put(`/ai-cases/${recordId}/cases/${caseId}`, data),
  deleteCase: (recordId, caseId) => api.delete(`/ai-cases/${recordId}/cases/${caseId}`),
  // 测试点 CRUD：编号按模块独立，编辑/删除必须带 module 定位；新增小点传 parent_id
  addPoint: (recordId, data) => api.post(`/ai-cases/${recordId}/points`, data),
  updatePoint: (recordId, pointId, data, module) => api.put(`/ai-cases/${recordId}/points/${pointId}`, data, { params: { module } }),
  deletePoint: (recordId, pointId, module) => api.delete(`/ai-cases/${recordId}/points/${pointId}`, { params: { module } }),
  // 文档变更检测与增量更新
  diffCheck: (id, data) => api.post(`/ai-cases/${id}/diff-check`, data, { timeout: 120000 }),
  incrementalUpdate: (id, data, signal) => api.post(`/ai-cases/${id}/incremental-update`, data, { timeout: 420000, signal }),
  // 需求追踪矩阵
  extractRequirements: (id) => api.post(`/ai-cases/${id}/extract-requirements`, {}, { timeout: 180000 }),
  mapCasesToReqs: (id) => api.post(`/ai-cases/${id}/map-cases-to-reqs`, {}, { timeout: 300000 }),
  getTraceability: (id) => api.get(`/ai-cases/${id}/traceability`),
  analyzeGap: (id, data) => api.post(`/ai-cases/${id}/analyze-gap`, data, { timeout: 120000 }),
  supplementCases: (id, data) => api.post(`/ai-cases/${id}/supplement-cases`, data, { timeout: 30000 }),
}

export const apiTestApi = {
  listProjects: (workspaceId = null) => api.get('/api-test/projects', { params: workspaceId ? { workspace_id: workspaceId } : {} }),
  createProject: (data) => api.post('/api-test/projects', data),
  updateProject: (id, data) => api.put(`/api-test/projects/${id}`, data),
  deleteProject: (id) => api.delete(`/api-test/projects/${id}`),
  listAllCasesGrouped: (workspaceId = null) => api.get('/api-test/all-cases', {
    params: workspaceId ? { workspace_id: workspaceId } : {}
  }),
  listCases: (projectId) => api.get(`/api-test/projects/${projectId}/cases`),
  createCase: (data) => api.post('/api-test/cases', data),
  updateCase: (id, data) => api.put(`/api-test/cases/${id}`, data),
  deleteCases: (ids) => api.delete('/api-test/cases', { data: ids }),
  // 模块内上移/下移后保存全量顺序（分组平铺后的 id 序）
  reorderCases: (projectId, caseIds) => api.put(`/api-test/projects/${projectId}/cases/order`, { case_ids: caseIds }),
  generateCases: (projectId, data) => api.post(`/api-test/projects/${projectId}/cases/generate`, data, { timeout: 300000 }),
  // 生成任务状态：切菜单会把本页卸载、WS 一起关掉，回来靠它把进度与结果接回来
  genStatus: (projectId) => api.get(`/api-test/projects/${projectId}/gen-status`),
  importCases: (projectId, formData) => api.post(`/api-test/projects/${projectId}/cases/import`, formData, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 60000 }),
  // 按模块完整导出转移包（用例+前置+脚本+数据集+附件）；走现有 importCases 即可完整导入
  exportModule: (projectId, module) => api.get(`/api-test/projects/${projectId}/modules/export`, {
    params: { module }, responseType: 'blob', timeout: 120000, skipGlobalError: true,
  }),
  dataDrivenExecute: (projectId, caseId, formData) => api.post(`/api-test/projects/${projectId}/cases/${caseId}/data-driven`, formData, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 600000 }),
  // 代码分析
  generateFromCode: (projectId, data) => api.post(`/api-test/projects/${projectId}/cases/generate-from-code`, data, { timeout: 300000 }),
  codeAnalyze: (projectId, data) => api.post(`/api-test/projects/${projectId}/code-analyze`, data, { timeout: 180000 }),
  saveAnalyzeCases: (projectId, data) => api.post(`/api-test/projects/${projectId}/code-analyze/save-cases`, data),
  executeCases: (projectId, data) => api.post(`/api-test/projects/${projectId}/execute`, data, { timeout: 600000 }),
  // 执行任务状态：切菜单会把本页卸载、WS 一起关掉，回来靠它把进度与结果接回来
  execStatus: (projectId) => api.get(`/api-test/projects/${projectId}/exec-status`),
  startLoad: (projectId, data) => api.post(`/api-test/projects/${projectId}/load`, data, { timeout: 30000 }),
  stopLoad: () => api.post('/api-test/load/stop'),
  listReports: (projectId) => api.get(`/api-test/projects/${projectId}/reports`),
  analyzeReport: (reportId) => api.post(`/api-test/reports/${reportId}/analyze`, {}, { timeout: 90000 }),
  deleteReport: (reportId) => api.delete(`/api-test/reports/${reportId}`),
  deleteReportsBatch: (ids) => api.delete(`/api-test/reports/batch`, { data: ids }),
  listBuiltinFunctions: () => api.get('/api-test/builtin-functions'),
  // 附件库：multipart 用例的「文件参数」，上传一次后按 att:<id> 被多个用例引用
  listAttachments: (projectId = null, workspaceId = null) => api.get('/api-test/attachments', {
    params: { ...(projectId ? { project_id: projectId } : {}), ...(workspaceId ? { workspace_id: workspaceId } : {}) },
  }),
  uploadAttachment: (file, projectId = null, name = '') => {
    const fd = new FormData()
    fd.append('file', file)
    if (projectId) fd.append('project_id', projectId)
    if (name) fd.append('name', name)
    return api.post('/api-test/attachments', fd, {
      headers: { 'Content-Type': 'multipart/form-data' }, timeout: 120000,
    })
  },
  deleteAttachment: (id, force = false) => api.delete(`/api-test/attachments/${id}`, { params: force ? { force: true } : {} }),
  // 数据集：CSV 解析后入库，供数据驱动、测试计划步骤、定时任务复用
  listDatasets: (projectId = null, workspaceId = null) => api.get('/api-test/datasets', {
    params: { ...(projectId ? { project_id: projectId } : {}), ...(workspaceId ? { workspace_id: workspaceId } : {}) },
  }),
  uploadDataset: (file, { projectId = null, name = '', keepSpaces = false } = {}) => {
    const fd = new FormData()
    fd.append('file', file)
    if (projectId) fd.append('project_id', projectId)
    if (name) fd.append('name', name)
    fd.append('keep_spaces', keepSpaces ? 'true' : 'false')
    return api.post('/api-test/datasets', fd, {
      headers: { 'Content-Type': 'multipart/form-data' }, timeout: 120000,
    })
  },
  getDataset: (id, previewRows = null) => api.get(`/api-test/datasets/${id}`, {
    params: previewRows ? { preview_rows: previewRows } : {},
  }),
  deleteDataset: (id, force = false) => api.delete(`/api-test/datasets/${id}`, { params: force ? { force: true } : {} }),
  // 生成方法论技能：列出/启停都会影响 AI 生成用例的提示词，状态存服务端 metadata.yaml
  generationSkills: () => api.get('/api-test/generation-skills'),
  setGenerationSkill: (name, enabled) => api.put(`/api-test/generation-skills/${name}`, { enabled }),
}

/**
 * 只读分享接口（IM 通知卡片里的链接）：靠链接自带的签名令牌 st 鉴权。
 * skipGlobalError：令牌失效时让页面自己渲染“链接已过期”的说明，
 * 而不是弹一个全局错误框把不明情况的收件人吓退。
 */
export const shareApi = {
  planReport: (id, st) => api.get(`/shared/plan-reports/${id}`, {
    params: { st }, skipGlobalError: true,
  }),
  planReportPdf: (id, st) => api.get(`/shared/plan-reports/${id}/pdf`, {
    params: { st }, responseType: 'blob', timeout: 120000, skipGlobalError: true,
  }),
}

export const mockApi = {
  // AI 生成 Mock 规则预览（同步，不落库）；单次 LLM 调用，超时给足 90s
  aiGenerate: (data) => api.post('/mock/ai-generate', data, { timeout: 120000 }),
  // 预览确认后批量落库
  batchCreate: (rules) => api.post('/mock/rules/batch', { rules }),
  // 试渲染（把 Mock.js 子集模板渲染一次供预览）
  renderPreview: (data) => api.post('/mock/render-preview', data),
}

export const scriptApi = {
  list: (projectId) => api.get('/api-test/scripts', { params: projectId ? { project_id: projectId } : {} }),
  create: (data) => api.post('/api-test/scripts', data),
  update: (id, data) => api.put(`/api-test/scripts/${id}`, data),
  delete: (id) => api.delete(`/api-test/scripts/${id}`),
  test: (data) => api.post('/api-test/scripts/test', data),
  aiGenerate: (data) => api.post('/api-test/scripts/ai-generate', data),
}

export const gvarApi = {
  list: (workspaceId = null) => api.get('/global-vars', {
    params: workspaceId ? { workspace_id: workspaceId } : {}
  }),
  create: (data, workspaceId = null) => api.post(
    '/global-vars' + (workspaceId ? `?workspace_id=${workspaceId}` : ''), data
  ),
  update: (id, data) => api.put(`/global-vars/${id}`, data),
  delete: (id) => api.delete(`/global-vars/${id}`),
}

export const userApi = {
  list: () => api.get('/auth/users'),
  create: (data) => api.post('/auth/users', data),
  delete: (username) => api.delete(`/auth/users/${username}`),
  resetPassword: (username, newPassword) => api.put(`/auth/users/${username}/password`, { new_password: newPassword }),
  changePassword: (oldPassword, newPassword) => api.put('/auth/password', { old_password: oldPassword, new_password: newPassword }),
}

export const workspaceApi = {
  list: () => api.get('/workspaces'),
  create: (data) => api.post('/workspaces', data),
  get: (id) => api.get(`/workspaces/${id}`),
  update: (id, data) => api.put(`/workspaces/${id}`, data),
  delete: (id) => api.delete(`/workspaces/${id}`),
  listMembers: (id) => api.get(`/workspaces/${id}/members`),
  inviteMember: (id, data) => api.post(`/workspaces/${id}/members`, data),
  removeMember: (id, username) => api.delete(`/workspaces/${id}/members/${username}`),
}

export const pentestApi = {
  listTasks:    (workspaceId = null) => api.get('/pentest/tasks', { params: workspaceId ? { workspace_id: workspaceId } : {} }),
  createTask:   (data) => api.post('/pentest/tasks', data),
  updateTask:   (id, data) => api.put(`/pentest/tasks/${id}`, data),
  deleteTask:   (id) => api.delete(`/pentest/tasks/${id}`),
  runTask:      (id) => api.post(`/pentest/tasks/${id}/run`, {}, { timeout: 600000 }),
  cancelTask:   (id) => api.post(`/pentest/tasks/${id}/cancel`),
  listFindings: (id, params = {}) => api.get(`/pentest/tasks/${id}/findings`, { params }),
  exportPdf:    (id, name) => downloadPdf(`/pentest/tasks/${id}/pdf`, `${name || `pentest_${id}`}.pdf`),
}

// ── 说明：WebUI 自动化模块（录制 / 任务级环境变量 / 多浏览器 / pytest 导出）已移除
