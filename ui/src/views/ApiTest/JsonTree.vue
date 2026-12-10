<template>
  <div class="jt-node">
    <div class="jt-line">
      <template v-if="isContainer">
        <span class="jt-toggle" @click="toggle">
          <el-icon :size="11"><component :is="open ? CaretBottom : CaretRight" /></el-icon>
        </span>
        <template v-if="nodeKey !== null">
          <span class="jt-key">{{ nodeKey }}</span><span class="jt-colon">:</span>
        </template>
        <span class="jt-brace">{{ isArray ? '[' : '{' }}</span>
        <span v-if="!open" class="jt-ellipsis" @click="toggle">
          {{ count }} 项 {{ isArray ? ']' : '}' }}
        </span>
      </template>

      <template v-else>
        <span class="jt-spacer"></span>
        <template v-if="nodeKey !== null">
          <span class="jt-key">{{ nodeKey }}</span><span class="jt-colon">:</span>
        </template>
        <span :class="'jt-leaf jt-' + leafType">{{ leafText }}</span>
      </template>
    </div>

    <div v-if="isContainer && open" class="jt-children">
      <JsonTree
        v-for="(v, i) in childEntries" :key="i"
        :data="v.value" :node-key="v.key" :path="childPath(v.key)" :depth="depth + 1"
      />
    </div>
  </div>
</template>

<script setup>
import { computed, inject } from 'vue'
import { CaretRight, CaretBottom } from '@element-plus/icons-vue'

// 可折叠的 JSON 结构树（只读检视用，编辑仍在文本视图）。
// 折叠状态由外层 CodeEditorBox 提供一个响应式 Set（collapsed），按节点 path 记录，
// 这样「展开全部 / 折叠全部」能一次性操作整棵树。
const props = defineProps({
  data: { type: null, default: null },
  nodeKey: { type: String, default: null },
  path: { type: String, required: true },
  depth: { type: Number, default: 0 },
})

const collapsed = inject('jtCollapsed', null)

const isArray = computed(() => Array.isArray(props.data))
const isContainer = computed(() =>
  props.data !== null && typeof props.data === 'object'
)
const open = computed(() => (collapsed ? !collapsed.has(props.path) : true))

const toggle = () => {
  if (!collapsed) return
  if (collapsed.has(props.path)) collapsed.delete(props.path)
  else collapsed.add(props.path)
}

const childEntries = computed(() => {
  if (!isContainer.value) return []
  if (isArray.value) return props.data.map((v, i) => ({ key: String(i), value: v }))
  return Object.entries(props.data).map(([key, value]) => ({ key, value }))
})

const childPath = (key) =>
  isArray.value ? `${props.path}[${key}]` : `${props.path}.${key}`

const count = computed(() => childEntries.value.length)

const leafType = computed(() => {
  const v = props.data
  if (v === null) return 'null'
  if (typeof v === 'string') return 'str'
  if (typeof v === 'number') return 'num'
  if (typeof v === 'boolean') return 'bool'
  return 'str'
})
const leafText = computed(() => {
  const v = props.data
  if (typeof v === 'string') return `"${v}"`
  if (v === null) return 'null'
  return String(v)
})
</script>

<style scoped>
.jt-node { font-family: 'SFMono-Regular', Consolas, Menlo, monospace; font-size: 12px; line-height: 20px; }
.jt-line { display: flex; align-items: center; white-space: nowrap; }
.jt-toggle { cursor: pointer; color: #909399; width: 14px; display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0; }
.jt-toggle:hover { color: #409eff; }
.jt-spacer { width: 14px; flex-shrink: 0; display: inline-block; }
.jt-children { margin-left: 14px; padding-left: 6px; border-left: 1px dashed #ebeef5; }
.jt-key { color: #8796c9; }
.jt-colon { color: #909399; margin: 0 4px 0 1px; }
.jt-brace { color: #909399; }
.jt-ellipsis { color: #b0b3b8; margin-left: 4px; cursor: pointer; font-style: italic; }
.jt-ellipsis:hover { color: #409eff; }
.jt-leaf { word-break: break-all; }
.jt-str { color: #6a9955; }
.jt-num { color: #b5cea8; }
.jt-bool { color: #569cd6; }
.jt-null { color: #808080; }
</style>
