<template>
  <div class="ce" :style="{ '--ce-h': height }">
    <div class="ce-toolbar">
      <template v-if="mode === 'json'">
        <el-button size="small" text :disabled="isEmpty" @click="doFormat">格式化</el-button>
        <el-button size="small" text :disabled="isEmpty" @click="doMinify">压缩</el-button>
        <span class="ce-status" :class="statusClass">{{ statusText }}</span>
        <span class="ce-sep"></span>
        <el-button size="small" text @click="toggleView">
          <el-icon style="margin-right:3px"><component :is="view === 'text' ? Share : Document" /></el-icon>
          {{ view === 'text' ? '结构视图' : '文本编辑' }}
        </el-button>
        <template v-if="view === 'tree'">
          <el-button size="small" text @click="expandAll">展开全部</el-button>
          <el-button size="small" text @click="collapseAll">折叠全部</el-button>
        </template>
      </template>
      <el-button size="small" text class="ce-copy" @click="doCopy">
        <el-icon style="margin-right:3px"><CopyDocument /></el-icon>复制
      </el-button>
    </div>

    <!-- 文本编辑：行号 + 语法高亮叠加层 + 透明 textarea -->
    <div v-show="view === 'text'" class="ce-area">
      <div class="ce-gutter">
        <div class="ce-gutter-inner" ref="gutterInnerRef">
          <div v-for="n in lineCount" :key="n" class="ce-ln">{{ n }}</div>
        </div>
      </div>
      <div class="ce-scroll">
        <pre class="ce-hl" ref="hlRef" aria-hidden="true" v-html="highlightedHtml + '\n'"></pre>
        <textarea
          class="ce-ta" ref="taRef" :value="modelValue" @input="onInput" @scroll="syncScroll"
          spellcheck="false" wrap="off" :placeholder="placeholder"
        ></textarea>
      </div>
    </div>

    <!-- 结构视图：可折叠 JSON 树（只读） -->
    <div v-if="view === 'tree'" class="ce-tree">
      <JsonTree v-if="parseOk" :data="parsed" path="$" :depth="0" />
      <div v-else class="ce-tree-err">JSON 解析失败，无法显示结构视图，请切回「文本编辑」修正。</div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, reactive, provide, nextTick } from 'vue'
import { ElMessage } from 'element-plus'
import { CopyDocument, Share, Document } from '@element-plus/icons-vue'
import { highlightCode } from './resultFormat'
import JsonTree from './JsonTree.vue'

// 无第三方依赖的轻量代码编辑器外观组件：
// - 行号槽 + 深色主题 + JSON 语法高亮（叠加层与透明 textarea 逐字符对齐）
// - JSON 模式：格式化 / 压缩 / 实时校验 / 可折叠结构树（自动收纳展开）
// - raw 模式：同样的高亮编辑器外观，但不做 JSON 折叠（内容未必是 JSON）
const props = defineProps({
  modelValue: { type: String, default: '' },
  mode: { type: String, default: 'json' },        // 'json' | 'raw'
  height: { type: String, default: '240px' },
  placeholder: { type: String, default: '' },
})
const emit = defineEmits(['update:modelValue'])

const view = ref('text')
const taRef = ref(null)
const hlRef = ref(null)
const gutterInnerRef = ref(null)

// 折叠状态：响应式 Set，按节点 path 记录被折叠的容器，provide 给 JsonTree 递归共享
const collapsed = reactive(new Set())
provide('jtCollapsed', collapsed)

const isEmpty = computed(() => !(props.modelValue || '').trim())
const lineCount = computed(() => (props.modelValue || '').split('\n').length)
const highlightedHtml = computed(() => highlightCode(props.modelValue))

const parseResult = computed(() => {
  if (props.mode !== 'json') return { ok: false, value: null, empty: isEmpty.value }
  const v = (props.modelValue || '').trim()
  if (!v) return { ok: false, value: null, empty: true }
  try { return { ok: true, value: JSON.parse(v), empty: false } }
  catch (e) { return { ok: false, value: null, empty: false, err: e.message } }
})
const parseOk = computed(() => parseResult.value.ok)
const parsed = computed(() => parseResult.value.value)

const statusText = computed(() => {
  if (props.mode !== 'json') return ''
  if (parseResult.value.empty) return '空'
  return parseOk.value ? 'JSON 有效' : '语法错误'
})
const statusClass = computed(() => {
  if (parseResult.value.empty) return 'muted'
  return parseOk.value ? 'ok' : 'err'
})

const onInput = (e) => { emit('update:modelValue', e.target.value); nextTick(syncScroll) }

const syncScroll = () => {
  const ta = taRef.value
  if (!ta) return
  if (hlRef.value) { hlRef.value.scrollTop = ta.scrollTop; hlRef.value.scrollLeft = ta.scrollLeft }
  if (gutterInnerRef.value) gutterInnerRef.value.style.transform = `translateY(${-ta.scrollTop}px)`
}

const toggleView = () => {
  if (view.value === 'text' && !parseOk.value) {
    return ElMessage.warning('JSON 语法有误，先修正后再看结构视图')
  }
  view.value = view.value === 'text' ? 'tree' : 'text'
}

const doFormat = () => {
  if (!parseOk.value) return ElMessage.error('JSON 语法有误，无法格式化')
  emit('update:modelValue', JSON.stringify(parsed.value, null, 2))
}
const doMinify = () => {
  if (!parseOk.value) return ElMessage.error('JSON 语法有误，无法压缩')
  emit('update:modelValue', JSON.stringify(parsed.value))
}

const doCopy = () => {
  const text = props.modelValue || ''
  if (!text) return ElMessage.info('内容为空')
  navigator.clipboard.writeText(text)
    .then(() => ElMessage.success('已复制'))
    .catch(() => ElMessage.error('复制失败'))
}

// 折叠全部：把所有容器节点（除根）加入 collapsed
const walkContainers = (v, p, acc) => {
  if (v && typeof v === 'object') {
    if (p !== '$') acc.push(p)
    if (Array.isArray(v)) v.forEach((x, i) => walkContainers(x, `${p}[${i}]`, acc))
    else Object.entries(v).forEach(([k, x]) => walkContainers(x, `${p}.${k}`, acc))
  }
}
const collapseAll = () => {
  if (!parseOk.value) return
  const acc = []; walkContainers(parsed.value, '$', acc)
  collapsed.clear(); acc.forEach(p => collapsed.add(p))
}
const expandAll = () => collapsed.clear()

// 供父组件在光标处插入函数占位符
const insertAtCursor = (text) => {
  view.value = 'text'
  nextTick(() => {
    const ta = taRef.value
    if (!ta || typeof ta.selectionStart !== 'number') {
      emit('update:modelValue', (props.modelValue || '') + text)
      return
    }
    const start = ta.selectionStart, end = ta.selectionEnd
    const v = ta.value || ''
    emit('update:modelValue', v.slice(0, start) + text + v.slice(end))
    nextTick(() => { ta.focus(); const pos = start + text.length; ta.setSelectionRange(pos, pos); syncScroll() })
  })
}
const focus = () => taRef.value?.focus()

defineExpose({ insertAtCursor, focus })
</script>

<style scoped>
.ce { border: 1px solid #dcdfe6; border-radius: 6px; overflow: hidden; background: #1e1e1e; }
.ce-toolbar { display: flex; align-items: center; gap: 2px; padding: 2px 6px; background: #2d2d30; border-bottom: 1px solid #3c3c3c; min-height: 30px; }
.ce-toolbar :deep(.el-button) { color: #c5c8ce; height: 24px; padding: 0 8px; }
.ce-toolbar :deep(.el-button:hover) { color: #fff; background: #3a3d41; }
.ce-toolbar :deep(.el-button.is-disabled) { color: #5a5a5a; background: transparent; }
.ce-copy { margin-left: auto; }
.ce-status { font-size: 11px; margin-left: 6px; }
.ce-status.ok { color: #67c23a; }
.ce-status.err { color: #f56c6c; }
.ce-status.muted { color: #909399; }
.ce-sep { width: 1px; height: 14px; background: #4a4a4a; margin: 0 4px; }

.ce-area { position: relative; height: var(--ce-h); }
.ce-gutter { position: absolute; left: 0; top: 0; bottom: 0; width: 44px; overflow: hidden; background: #1e1e1e; border-right: 1px solid #333; }
.ce-gutter-inner { padding: 8px 0; will-change: transform; }
.ce-ln { height: 18px; line-height: 18px; text-align: right; padding-right: 8px; color: #6a6a6a; font-family: 'SFMono-Regular', Consolas, Menlo, monospace; font-size: 12px; }
.ce-scroll { position: absolute; left: 44px; right: 0; top: 0; bottom: 0; }
.ce-hl, .ce-ta {
  margin: 0; padding: 8px; box-sizing: border-box;
  font-family: 'SFMono-Regular', Consolas, Menlo, monospace; font-size: 12px; line-height: 18px;
  tab-size: 2; letter-spacing: normal; white-space: pre; word-wrap: normal; overflow-wrap: normal; border: 0;
}
.ce-hl { position: absolute; inset: 0; overflow: hidden; pointer-events: none; color: #d4d4d4; background: transparent; }
.ce-ta { position: absolute; inset: 0; width: 100%; height: 100%; overflow: auto; resize: none; background: transparent; color: transparent; caret-color: #ffffff; outline: none; }
.ce-ta::selection { background: rgba(38, 79, 120, 0.7); }
.ce-ta::placeholder { color: #6a6a6a; }

.ce-tree { height: var(--ce-h); overflow: auto; padding: 8px 10px; background: #1e1e1e; color: #d4d4d4; }
.ce-tree-err { color: #f56c6c; font-size: 12px; padding: 8px; }
</style>

<style>
/* 高亮叠加层里的 token 颜色（v-html 注入，需全局） */
.ce-hl .rp-key { color: #9cdcfe; }
.ce-hl .rp-str { color: #ce9178; }
.ce-hl .rp-num { color: #b5cea8; }
.ce-hl .rp-bool { color: #569cd6; }
.ce-hl .rp-null { color: #7f7f7f; }
</style>
