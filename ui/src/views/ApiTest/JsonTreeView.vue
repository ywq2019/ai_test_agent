<template>
  <div class="json-tree-view">
    <div class="jt-toolbar">
      <el-button size="small" text class="jt-btn" @click="expandAll">全部展开</el-button>
      <el-button size="small" text class="jt-btn" @click="collapseAll">全部收起</el-button>
    </div>
    <div class="jt-body" :style="{ maxHeight: maxHeight + 'px' }">
      <div v-for="(ln, i) in visible" :key="i" class="jt-line" :style="{ paddingLeft: ln.depth * 14 + 10 + 'px' }">
        <span v-if="ln.kind === 'open' && ln.count" class="jt-toggle" @click="toggle(ln.fold)">{{ collapsed.has(ln.fold) ? '▸' : '▾' }}</span>
        <span v-else class="jt-spacer"></span>
        <template v-if="ln.key !== null && ln.key !== undefined">
          <span class="rp-key">"{{ ln.key }}"</span><span class="jt-punc">: </span>
        </template>
        <template v-if="ln.kind === 'open'">
          <span class="jt-punc">{{ ln.open }}</span>
          <template v-if="!ln.count">
            <span class="jt-punc">{{ ln.close }}</span><span v-if="!ln.last" class="jt-punc">,</span>
          </template>
          <template v-else-if="collapsed.has(ln.fold)">
            <span class="jt-sum" @click="toggle(ln.fold)">… {{ ln.count }} {{ ln.isArr ? '项' : '键' }}</span>
            <span class="jt-punc">{{ ln.close }}</span><span v-if="!ln.last" class="jt-punc">,</span>
          </template>
        </template>
        <template v-else-if="ln.kind === 'close'">
          <span class="jt-punc">{{ ln.close }}</span><span v-if="!ln.last" class="jt-punc">,</span>
        </template>
        <template v-else>
          <span :class="ln.cls">{{ ln.text }}</span><span v-if="!ln.last" class="jt-punc">,</span>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'

// JSON 节点级折叠树：每个对象/数组节点可单独收起展开，收起时显示「… N 键/项」。
// 仅接收能完整 parse 的 JSON 文本（截断预览由调用方回退到文本高亮 pre）。
const props = defineProps({
  text: { type: String, required: true },
  maxHeight: { type: Number, default: 460 },
})

const parsed = computed(() => {
  try { return JSON.parse(props.text) } catch { return null }
})

// 拍平成 open/leaf/close 三种行，带祖先链供折叠可见性判断；
// 比递归组件好做「全部展开/收起」和按行渲染，大 JSON 也只遍历一次。
const build = (value, depth, key, last, path, ancestors, out, folds) => {
  if (value !== null && typeof value === 'object') {
    const isArr = Array.isArray(value)
    const entries = isArr ? value.map((v) => [null, v]) : Object.entries(value)
    out.push({
      kind: 'open', depth, key, last, fold: path, isArr, count: entries.length,
      open: isArr ? '[' : '{', close: isArr ? ']' : '}', ancestors,
    })
    folds.push({ id: path, depth })
    const childAnc = [...ancestors, path]
    entries.forEach(([k, v], i) => build(
      v, depth + 1, k, i === entries.length - 1,
      path + '/' + (isArr ? i : k), childAnc, out, folds,
    ))
    // 空容器在 open 行内联闭合，不再产出 close 行，避免多渲染一个 }
    if (entries.length) {
      out.push({ kind: 'close', depth, last, close: isArr ? ']' : '}', foldOf: path, ancestors })
    }
  } else {
    let cls = 'rp-null', text = 'null'
    if (typeof value === 'string') { cls = 'rp-str'; text = JSON.stringify(value) }
    else if (typeof value === 'number') { cls = 'rp-num'; text = String(value) }
    else if (typeof value === 'boolean') { cls = 'rp-bool'; text = String(value) }
    out.push({ kind: 'leaf', depth, key, last, cls, text, ancestors })
  }
}

const model = computed(() => {
  const out = [], folds = []
  build(parsed.value, 0, null, true, '$', [], out, folds)
  return { out, folds }
})

// 深层节点（depth>=2）默认收起：长数组/嵌套对象不撑屏，浅层结构一眼可见
const defaultCollapsed = () => new Set(model.value.folds.filter((f) => f.depth >= 2).map((f) => f.id))
const collapsed = ref(defaultCollapsed())
watch(() => props.text, () => { collapsed.value = defaultCollapsed() })

const visible = computed(() => model.value.out.filter((ln) => {
  if (ln.kind === 'close') {
    return !collapsed.value.has(ln.foldOf) && !ln.ancestors.some((a) => collapsed.value.has(a))
  }
  return !ln.ancestors.some((a) => collapsed.value.has(a))
}))

const toggle = (id) => {
  const s = new Set(collapsed.value)
  if (s.has(id)) s.delete(id); else s.add(id)
  collapsed.value = s
}
const expandAll = () => { collapsed.value = new Set() }
const collapseAll = () => { collapsed.value = new Set(model.value.folds.map((f) => f.id)) }
</script>

<style scoped>
.json-tree-view {
  background: #1e1e2e;
  border-radius: 6px;
  overflow: hidden;
}

.jt-toolbar { display: flex; gap: 4px; padding: 4px 8px 0; }
.jt-btn { height: 18px; font-size: 11px; color: #89b4fa; padding: 0 4px; }

.jt-body {
  overflow-y: auto;
  padding: 6px 0 10px;
  color: #cdd6f4;
  font-family: 'SFMono-Regular', Consolas, 'Courier New', monospace;
  font-size: 11.5px;
  line-height: 1.65;
}

.jt-line { white-space: pre-wrap; word-break: break-word; overflow-wrap: anywhere; }

.jt-toggle {
  cursor: pointer;
  color: #6c7086;
  width: 12px;
  display: inline-block;
  user-select: none;
}
.jt-toggle:hover { color: #cdd6f4; }
.jt-spacer { display: inline-block; width: 12px; }

.jt-sum { cursor: pointer; color: #6c7086; font-style: italic; padding: 0 4px; }
.jt-sum:hover { color: #cdd6f4; }

.jt-punc { color: #cdd6f4; }
.rp-key  { color: #89b4fa; }
.rp-str  { color: #a6e3a1; }
.rp-num  { color: #fab387; }
.rp-bool { color: #cba6f7; }
.rp-null { color: #6c7086; font-style: italic; }
</style>