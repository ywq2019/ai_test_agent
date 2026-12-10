<template>
  <el-tooltip placement="top" effect="dark" :show-after="80" :popper-style="popperStyle">
    <template #content>
      <div class="help-tip-content"><slot /></div>
    </template>
    <el-icon class="help-tip-icon" :size="14"><QuestionFilled /></el-icon>
  </el-tooltip>
</template>

<script setup>
import { QuestionFilled } from '@element-plus/icons-vue'

// 把冗长的字段说明收进一个「?」图标，hover 才展开，精简弹窗。
// 具体说明文字通过默认插槽传入（可含 code / 换行等富内容）。
defineProps({
  popperStyle: { type: Object, default: () => ({ maxWidth: '320px', lineHeight: '1.7', fontSize: '12px' }) },
})
</script>

<style scoped>
.help-tip-icon {
  color: #b0b3b8;
  cursor: help;
  vertical-align: -2px;
  margin-left: 4px;
  transition: color 0.15s;
}
.help-tip-icon:hover { color: #409eff; }
</style>

<style>
/* tooltip 内容走 popper，作用域外，需全局样式 */
.help-tip-content code {
  background: rgba(255, 255, 255, 0.16);
  padding: 1px 5px;
  border-radius: 3px;
  font-family: 'SFMono-Regular', Consolas, Menlo, monospace;
  font-size: 11px;
}
.help-tip-content b { font-weight: 600; }
</style>
