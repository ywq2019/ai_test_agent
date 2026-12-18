<template>
  <div class="api-test">
    <WorkspaceRequired v-if="auth.role !== 'admin' && !wsStore.currentId" />
    <template v-else>
    <!-- 左侧：项目列表 -->
    <div class="project-panel">
      <div class="panel-header">
        <span>接口项目</span>
        <el-button size="small" type="primary" :icon="Plus" @click="showProjectDialog(null)">新建</el-button>
      </div>
      <div
        v-for="p in projects"
        :key="p.id"
        class="project-item"
        :class="{ active: currentProject?.id === p.id }"
        @click="selectProject(p)"
      >
        <div class="project-name">{{ p.name }}</div>
        <div class="project-url">{{ p.base_url }}</div>
        <div class="project-actions">
          <el-tooltip content="编辑" placement="top" :show-after="300">
            <el-button size="small" type="primary" link @click.stop="showProjectDialog(p)">
              <el-icon><Edit /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tooltip content="删除" placement="top" :show-after="300">
            <el-button size="small" type="danger" link @click.stop="deleteProject(p)">
              <el-icon><Delete /></el-icon>
            </el-button>
          </el-tooltip>
        </div>
      </div>
      <el-empty v-if="projects.length === 0" description="暂无项目" :image-size="60" />
    </div>

    <!-- 右侧：内容区 -->
    <div class="content-panel" v-if="currentProject">
      <el-tabs v-model="activeTab" class="content-tabs">

        <!-- ══════════════════════════════════════
             Tab 1: 接口用例（管理）
        ══════════════════════════════════════ -->
        <el-tab-pane label="接口用例" name="cases-mgmt">
          <div class="toolbar">
            <el-button type="primary" :icon="MagicStick" @click="showGenDialog" :loading="generating">AI生成用例</el-button>
            <el-button :icon="Plus" @click="showCaseDialog(null)">新建用例</el-button>
            <el-button type="warning" plain @click="showCodeAnalyzeDialog">
              <el-icon style="margin-right:4px"><Document /></el-icon>代码可行性分析
            </el-button>
            <!-- 导入按钮：Postman/HAR 与本平台模块转移包自动识别 -->
            <el-upload
              :show-file-list="false"
              accept=".json,.har"
              :before-upload="handleImportFile"
              style="display:inline-block"
            >
              <el-tooltip content="支持 Postman Collection / HAR / 本平台模块导出包（.json，自动识别）" placement="top" :show-after="300">
                <el-button :loading="importing">
                  <el-icon style="margin-right:4px"><Upload /></el-icon>导入
                </el-button>
              </el-tooltip>
            </el-upload>
            <el-button type="danger" :icon="Delete" @click="() => deleteCases()"
              :disabled="selectedCases.length === 0">删除选中({{ selectedCases.length }})</el-button>
            <el-button :icon="Refresh" @click="refreshCases" :loading="refreshing">刷新</el-button>
            <el-button style="margin-left:auto" @click="showScriptDialog">脚本函数</el-button>
            <el-button @click="showGvarDialog">全局变量</el-button>
          </div>

          <!-- 生成进度：跑完就收起，只有失败才留着（见 finishGenTask） -->
          <div v-if="generating || genError || genProgress > 0" class="gen-progress-wrap">
            <div class="gen-progress-head">
              <div style="display:flex;align-items:center;gap:8px">
                <el-icon v-if="generating" class="is-loading" style="color:#409eff;font-size:17px"><Loading /></el-icon>
                <el-icon v-else-if="genError" color="#f56c6c" style="font-size:17px"><CircleCloseFilled /></el-icon>
                <svg v-else viewBox="0 0 24 24" width="17" height="17" fill="none" style="flex-shrink:0">
                  <circle cx="12" cy="12" r="11" fill="#52c41a"/>
                  <path d="M7 12.5l3.5 3.5 6.5-7" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
                </svg>
                <span style="font-size:14px;font-weight:600;color:#1a1a1a">{{ generating ? 'AI 正在生成接口用例' : (genError ? '生成失败' : '生成完成') }}</span>
              </div>
              <span v-if="!genError" class="gen-pct-badge" :style="genProgress===100 ? 'color:#52c41a' : ''">{{ genProgress }}%</span>
            </div>

            <el-progress v-if="!genError" :percentage="genProgress" :striped="generating" :striped-flow="generating"
              :stroke-width="8" :show-text="false"
              :status="!generating && genProgress===100 ? 'success' : ''"
              style="margin:8px 0 6px" />

            <div class="gen-stage-text">
              <span class="gen-stage-dot" :class="{ pulsing: generating, error: genError, done: !generating && !genError }"></span>
              {{ genStage }}
            </div>

            <!-- 步骤条 -->
            <div v-if="!genError" class="gen-steps-row">
              <template v-for="(step, i) in genStepDefs" :key="i">
                <div class="gen-step-item" :class="{
                  'gstep-done':    genProgress >= step.end,
                  'gstep-active':  generating && genProgress >= step.start && genProgress < step.end,
                  'gstep-pending': genProgress < step.start
                }">
                  <div class="gstep-dot">
                    <span v-if="genProgress >= step.end" style="font-size:12px">✓</span>
                    <el-icon v-else-if="generating && genProgress >= step.start" class="is-loading" style="font-size:10px"><Loading /></el-icon>
                    <span v-else style="font-size:11px">{{ i + 1 }}</span>
                  </div>
                  <span class="gstep-label">{{ step.label }}</span>
                </div>
                <div v-if="i < genStepDefs.length - 1" class="gstep-connector"
                  :class="{ 'connector-done': genProgress >= step.end }"></div>
              </template>
            </div>

            <div style="font-size:12px;color:#909399;margin-top:10px;line-height:1.6">
              任务在后端运行，切到其他菜单不会中断，回来可继续看进度；期间重复提交会被后端拦下，避免落出一批重复用例
            </div>
          </div>

          <el-table :data="casesFlat"
            ref="caseTableRef"
            :row-class-name="({ row }) => row._isGroup ? 'case-group-row' : 'case-leaf-row'"
            @select="(sel, row) => handleGroupSelect(sel, row, caseTableRef)"
            @selection-change="selectedCases = $event.filter(r => !r._isGroup)"
            @row-click="(row, col, e) => handleRowClick(row, col, e, caseTableRef)"
            stripe style="margin-top:12px">
            <el-table-column type="selection" width="45" />
            <el-table-column label="用例" min-width="360">
              <template #default="{ row }">
                <template v-if="row._isGroup">
                  <div class="group-cell">
                    <div class="group-cell-header">
                      <el-icon class="group-expand-icon" :class="{ expanded: expandedGroups[row.id] }"><ArrowRight /></el-icon>
                      <span class="group-cell-path">{{ row.module }}</span>
                      <el-tag type="primary" size="small" effect="plain" style="margin-left:10px;flex-shrink:0">{{ row._count }} 个用例</el-tag>
                      <el-tooltip content="完整导出本模块：用例全部配置 + 前置用例 + 脚本/数据集/附件，到其他项目用「导入」即可完整还原" placement="top" :show-after="300">
                        <el-button size="small" text type="primary" style="margin-left:8px;flex-shrink:0;height:20px;padding:0 4px"
                          @click.stop="exportModule(row.module)">
                          <el-icon style="margin-right:2px"><Download /></el-icon>导出
                        </el-button>
                      </el-tooltip>
                    </div>
                  </div>
                </template>
                <template v-else>
                  <div class="case-cell">
                    <el-tag :type="methodColor(row.method)" size="small" class="method-tag">{{ row.method }}</el-tag>
                    <span class="case-name">{{ row.name }}</span>
                    <el-tooltip v-if="row.setup_cases?.length" placement="top">
                      <template #content>
                        <div style="max-width:260px;line-height:1.6">
                          <div>执行本用例前会先跑：</div>
                          <div v-for="sc in row.setup_cases" :key="`${sc.project_id}_${sc.case_id}`">· {{ sc.label }}</div>
                        </div>
                      </template>
                      <el-tag size="small" type="warning" effect="plain" style="margin-left:6px;flex-shrink:0">前置 {{ row.setup_cases.length }}</el-tag>
                    </el-tooltip>
                    <el-tag v-if="row.env_name" size="small" type="success" effect="plain" style="margin-left:6px;flex-shrink:0">{{ row.env_name }}</el-tag>
                    <span style="font-size:11px;color:#c0c4cc;margin-left:6px">{{ row.path }}</span>
                  </div>
                </template>
              </template>
            </el-table-column>
            <el-table-column label="优先级" width="76">
              <template #default="{ row }">
                <el-tag v-if="!row._isGroup" :type="row.priority === 'P0' ? 'danger' : row.priority === 'P1' ? 'warning' : 'info'" size="small">{{ row.priority }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="启用" width="64">
              <template #default="{ row }">
                <el-switch v-if="!row._isGroup" v-model="row.enabled" @change="toggleCase(row)" />
              </template>
            </el-table-column>
            <el-table-column label="操作" width="150" fixed="right" align="center">
              <template #default="{ row }">
                <div v-if="!row._isGroup" class="table-action-btns">
                  <el-tooltip content="编辑" placement="top" :show-after="400">
                    <el-button size="small" type="primary" plain circle @click="showCaseDialog(row)">
                      <el-icon><Edit /></el-icon>
                    </el-button>
                  </el-tooltip>
                  <el-tooltip content="复制为新用例" placement="top" :show-after="400">
                    <el-button size="small" plain circle @click="duplicateCase(row)">
                      <el-icon><CopyDocument /></el-icon>
                    </el-button>
                  </el-tooltip>
                  <el-tooltip content="删除" placement="top" :show-after="400">
                    <el-button size="small" type="danger" plain circle @click="deleteCases([row.id])">
                      <el-icon><Delete /></el-icon>
                    </el-button>
                  </el-tooltip>
                  <el-tooltip content="更多" placement="top" :show-after="400">
                    <el-dropdown trigger="click" placement="bottom-end">
                      <el-button size="small" plain circle>
                        <el-icon><More /></el-icon>
                      </el-button>
                      <template #dropdown>
                        <el-dropdown-menu>
                          <el-dropdown-item :disabled="!canMoveCase(row, -1)" @click="moveCase(row, -1)">
                            <el-icon><ArrowUp /></el-icon>上移
                          </el-dropdown-item>
                          <el-dropdown-item :disabled="!canMoveCase(row, 1)" @click="moveCase(row, 1)">
                            <el-icon><ArrowDown /></el-icon>下移
                          </el-dropdown-item>
                          <el-dropdown-item divided @click="goMockFromCase(row)">
                            <div style="display:flex;align-items:flex-start;gap:6px;padding:0 2px">
                              <el-icon style="margin-top:3px"><MagicStick /></el-icon>
                              <div style="line-height:1.35">
                                <div>转为 Mock</div>
                                <div style="font-size:11px;color:#909399">基于本用例接口定义 AI 生成 Mock</div>
                              </div>
                            </div>
                          </el-dropdown-item>
                        </el-dropdown-menu>
                      </template>
                    </el-dropdown>
                  </el-tooltip>
                </div>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

        <!-- ══════════════════════════════════════
             Tab 2: 单测执行
        ══════════════════════════════════════ -->
        <el-tab-pane label="单测执行" name="unit">
          <el-row :gutter="16">
            <!-- 左：接口选择 -->
            <el-col :span="10">
              <div class="exec-select-panel">
                <div class="exec-select-header">
                  <div class="exec-select-title">
                    <span>选择接口</span>
                    <el-tag type="primary" effect="plain" size="small" style="margin-left:8px">
                      {{ selectedUnitCases.length }} / {{ cases.length }}
                    </el-tag>
                  </div>
                  <div class="select-actions">
                    <span class="select-action-link" @click="openDatasetMgmt">数据集</span>
                    <span class="select-action-sep">|</span>
                    <span class="select-action-link" @click="selectAllUnit">全选</span>
                    <span class="select-action-sep">|</span>
                    <span class="select-action-link muted" @click="selectedUnitCases = []">清空</span>
                  </div>
                </div>
                <el-table :data="casesFlat" @selection-change="selectedUnitCases = $event.filter(r => !r._isGroup)"
                  ref="unitTableRef" size="small" max-height="380" stripe
                  :row-class-name="({ row }) => row._isGroup ? 'case-group-row' : ''"
                  @select="(sel, row) => handleGroupSelect(sel, row, unitTableRef)"
                  @row-click="(row, col, e) => handleRowClick(row, col, e, unitTableRef)">
                  <el-table-column type="selection" width="40" />
                  <el-table-column label="接口" show-overflow-tooltip>
                    <template #default="{ row }">
                      <template v-if="row._isGroup">
                        <div class="unit-group-path">
                          <el-icon class="group-expand-icon" :class="{ expanded: expandedGroups[row.id] }"><ArrowRight /></el-icon>
                          <span>{{ row.path }}</span>
                          <el-tag type="info" size="small" style="margin-left:6px;flex-shrink:0">{{ row._count }}</el-tag>
                        </div>
                        <div v-if="row.description" class="unit-group-desc">{{ row.description }}</div>
                      </template>
                      <template v-else>
                        <div class="case-cell">
                          <el-tag :type="methodColor(row.method)" size="small" class="method-tag">{{ row.method }}</el-tag>
                          <span class="case-name">{{ row.name }}</span>
                          <el-tooltip v-if="row.dataset_id" :content="dsNameOf(row.dataset_id) + '，执行时自动按行遍历'" placement="top" :show-after="200">
                            <el-tag size="small" type="success" effect="plain" style="margin-left:4px;flex-shrink:0">CSV</el-tag>
                          </el-tooltip>
                        </div>
                      </template>
                    </template>
                  </el-table-column>
                </el-table>
                <div class="exec-btn-wrap">
                  <!-- 绑定了数据集的勾选项：执行前说清会自动按行遍历，免得结果数对不上勾选数让人困惑 -->
                  <el-alert v-if="boundSelectedCases.length" type="info" :closable="false" show-icon style="margin-bottom:8px">
                    <template #title>
                      <span style="font-size:12px;font-weight:normal;line-height:1.6">
                        {{ boundSelectedCases.map(c => `「${c.name}」`).join('、') }}已绑定数据集，
                        执行时自动按行遍历；行内下游依赖串跑、变量行内接力，行与行按并发数并行
                      </span>
                    </template>
                    <div style="display:flex;align-items:center;gap:6px;margin-top:4px;flex-wrap:wrap">
                      <span style="font-size:12px;color:#909399">行间并发</span>
                      <el-select v-model="rowConcurrency" size="small" style="width:104px">
                        <el-option label="1（串行）" :value="1" />
                        <el-option v-for="n in [2, 3, 5, 8, 10]" :key="n" :label="`${n} 行并行`" :value="n" />
                      </el-select>
                      <span style="font-size:12px;color:#c0c4cc">靶接口限流时请调小</span>
                    </div>
                  </el-alert>
                  <!-- 环境切换（有多环境配置时显示） -->
                  <el-select v-if="currentProject?.environments?.length"
                    v-model="selectedEnv" clearable placeholder="默认环境"
                    size="small" style="width:100%;margin-bottom:8px">
                    <el-option label="默认环境" value="" />
                    <el-option v-for="env in currentProject.environments" :key="env.name"
                      :label="`${env.name}：${env.base_url}`" :value="env.name" />
                  </el-select>
                  <el-button type="success" :icon="VideoPlay" style="width:100%;height:38px;font-size:14px"
                    @click="executeSelected" :disabled="selectedUnitCases.length === 0" :loading="executing">
                    {{ executing ? '执行中...' : `执行选中 (${selectedUnitCases.length})` }}
                  </el-button>
                </div>
              </div>
            </el-col>

            <!-- 右：进度 + 统计 + 结果 -->
            <el-col :span="14">
              <!-- 执行进度条 -->
              <div v-if="executing || execProgress > 0" class="unit-progress-panel">
                <div class="unit-progress-top">
                  <div style="display:flex;align-items:center;gap:8px">
                    <el-icon v-if="executing" class="is-loading" style="color:#409eff;font-size:15px"><Loading /></el-icon>
                    <svg v-else viewBox="0 0 24 24" width="15" height="15" fill="none">
                      <circle cx="12" cy="12" r="11" fill="#52c41a"/>
                      <path d="M7 12.5l3.5 3.5 6.5-7" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
                    </svg>
                    <span class="unit-progress-title">{{ executing ? '正在执行用例...' : '执行完成' }}</span>
                  </div>
                  <span class="unit-pct" :style="!executing && execProgress===100 ? 'color:#52c41a' : ''">{{ execProgress }}%</span>
                </div>
                <el-progress :percentage="execProgress" :striped="executing" :striped-flow="executing"
                  :stroke-width="6" :show-text="false"
                  :status="!executing && execSummary.failed > 0 ? 'exception' : (!executing && execProgress===100 ? 'success' : '')"
                  style="margin:8px 0 4px" />
                <div class="unit-stage-text">{{ execStage }}</div>
              </div>

              <!-- 统计数字行 -->
              <div v-if="execResults.length > 0" class="unit-stat-row">
                <div class="unit-stat-card stat-total">
                  <div class="stat-num">{{ execResults.length }}</div>
                  <div class="stat-label">总用例</div>
                </div>
                <div class="unit-stat-card stat-passed">
                  <div class="stat-num">{{ execSummary.passed }}</div>
                  <div class="stat-label">通过</div>
                </div>
                <div class="unit-stat-card stat-failed">
                  <div class="stat-num">{{ execSummary.failed }}</div>
                  <div class="stat-label">失败</div>
                </div>
                <div class="unit-stat-card stat-rate">
                  <div class="stat-num" :style="execSummary.failed > 0 ? 'color:#f56c6c' : 'color:#52c41a'">{{ execSummary.pass_rate }}%</div>
                  <div class="stat-label">通过率</div>
                </div>
              </div>

              <!-- 结果表格 -->
              <div v-if="execResults.length > 0" class="unit-result-wrap">
                <el-table :data="execResults" size="small" max-height="560" stripe
                  :row-key="(r) => `${r.case_id}_${r.row_index ?? ''}`"
                  :span-method="execCsvSpan"
                  :row-class-name="({ row }) => row.status === 'passed' ? 'result-pass-row' : 'result-fail-row'">
                  <!-- 展开明细复用 CaseResultExpand 子组件，与「测试报告 - 报告详情」为同一份实现 -->
                  <el-table-column type="expand">
                    <template #default="{ row }">
                      <case-result-expand :row="row" />
                    </template>
                  </el-table-column>
                  <!-- 执行序：数组顺序即执行顺序，序号列让链式/多行结果的先后一目了然 -->
                  <el-table-column type="index" label="执行序" width="64" align="center" />
                  <el-table-column prop="method" label="方法" width="68">
                    <template #default="{ row }">
                      <el-tag :type="methodColor(row.method)" size="small">{{ row.method }}</el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column v-if="hasCsvRows" label="数据行" width="78" align="center">
                    <template #default="{ row }">
                      <el-tooltip v-if="row.row_index" :content="csvRowText(row)" placement="top" :show-after="200">
                        <span style="display:inline-block;padding:0 6px;border-radius:9px;background:#ecf5ff;color:#409eff;font-size:11px;font-weight:600;line-height:18px">#{{ row.row_index }}</span>
                      </el-tooltip>
                      <span v-else style="color:#bbb">—</span>
                    </template>
                  </el-table-column>
                  <el-table-column prop="case_name" label="用例" min-width="140" show-overflow-tooltip>
                    <template #default="{ row }">
                      <span>{{ row.case_name }}</span>
                      <el-tooltip v-if="row.setup_results?.length" :content="setupTipText(row.setup_results)" placement="top">
                        <span :style="{ marginLeft: '6px', padding: '0 5px', borderRadius: '3px', fontSize: '11px', lineHeight: '17px', background: setupAllOk(row.setup_results) ? '#f0f9eb' : '#fef0f0', color: setupAllOk(row.setup_results) ? '#67c23a' : '#f56c6c', cursor: 'default' }">
                          前置{{ setupAllOk(row.setup_results) ? '✓' : '✗' }}
                        </span>
                      </el-tooltip>
                    </template>
                  </el-table-column>
                  <el-table-column prop="status_code" label="状态码" width="74" align="center" />
                  <el-table-column prop="duration_ms" label="耗时ms" width="80" align="right" />
                  <el-table-column prop="status" label="结果" width="68" align="center">
                    <template #default="{ row }">
                      <el-tag :type="row.status === 'passed' ? 'success' : 'danger'" size="small" effect="dark">
                        {{ row.status === 'passed' ? '通过' : '失败' }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column prop="error" label="错误信息" min-width="140" show-overflow-tooltip>
                    <template #default="{ row }">
                      <span :class="row.error ? 'result-error-text' : 'result-ok-text'">{{ row.error || '—' }}</span>
                    </template>
                  </el-table-column>
                </el-table>
              </div>

              <el-empty v-else-if="!executing && execProgress === 0"
                description="选择左侧接口后点击执行" :image-size="80" style="margin-top:60px" />
            </el-col>
          </el-row>
        </el-tab-pane>

        <!-- ══════════════════════════════════════
             Tab 3: 压力测试
        ══════════════════════════════════════ -->
        <el-tab-pane label="压力测试" name="load">
          <el-row :gutter="16">
            <!-- 左列：接口选择 -->
            <el-col :span="10">
              <div class="exec-select-panel load-case-panel">
                <div class="exec-select-header">
                  <div class="exec-select-title">
                    <span>选择压测接口</span>
                    <el-tag type="warning" effect="plain" size="small" style="margin-left:8px">
                      {{ selectedLoadCases.length }} / {{ cases.length }}
                    </el-tag>
                  </div>
                  <div class="select-actions">
                    <span class="select-action-link" @click="selectAllLoad">全选</span>
                    <span class="select-action-sep">|</span>
                    <span class="select-action-link muted" @click="selectedLoadCases = []">清空</span>
                  </div>
                </div>
                <el-table :data="casesFlat" @selection-change="selectedLoadCases = $event.filter(r => !r._isGroup)"
                  ref="loadTableRef" size="small" max-height="560" stripe
                  :row-class-name="({ row }) => row._isGroup ? 'case-group-row' : ''"
                  @select="(sel, row) => handleGroupSelect(sel, row, loadTableRef)"
                  @row-click="(row, col, e) => handleRowClick(row, col, e, loadTableRef)">
                  <el-table-column type="selection" width="40" />
                  <el-table-column label="接口" show-overflow-tooltip>
                    <template #default="{ row }">
                      <template v-if="row._isGroup">
                        <div class="unit-group-path">
                          <el-icon class="group-expand-icon" :class="{ expanded: expandedGroups[row.id] }"><ArrowRight /></el-icon>
                          <span>{{ row.path }}</span>
                          <el-tag type="info" size="small" style="margin-left:6px;flex-shrink:0">{{ row._count }}</el-tag>
                        </div>
                        <div v-if="row.description" class="unit-group-desc">{{ row.description }}</div>
                      </template>
                      <template v-else>
                        <div class="case-cell">
                          <el-tag :type="methodColor(row.method)" size="small" class="method-tag">{{ row.method }}</el-tag>
                          <span class="case-name">{{ row.name }}</span>
                        </div>
                      </template>
                    </template>
                  </el-table-column>
                </el-table>
                <!-- 开始/停止按钮放在接口列表底部 -->
                <div class="exec-btn-wrap">
                  <el-button type="primary" :icon="VideoPlay" @click="startLoad"
                    :loading="loadRunning" :disabled="selectedLoadCases.length === 0"
                    style="flex:1;height:36px;font-size:13px">
                    {{ loadRunning ? '压测中...' : `开始压测 (${selectedLoadCases.length})` }}
                  </el-button>
                  <el-button type="danger" plain @click="stopLoad" :disabled="!loadRunning" style="height:36px">停止</el-button>
                </div>
              </div>
            </el-col>

            <!-- 右列：压测参数 + 实时图表 + 结果汇总 -->
            <el-col :span="14">
              <!-- 压测参数（紧凑横排） -->
              <div class="load-config-panel" style="margin-bottom:12px">
                <div class="load-config-inline">
                  <div class="load-config-item-inline">
                    <span class="load-config-label-inline">并发用户数</span>
                    <el-input-number v-model="loadConfig.concurrent_users" :min="1" :max="500"
                      size="small" controls-position="right" style="width:120px" />
                  </div>
                  <div class="load-config-item-inline">
                    <span class="load-config-label-inline">持续时长(s)</span>
                    <el-input-number v-model="loadConfig.duration" :min="5" :max="3600"
                      size="small" controls-position="right" style="width:120px" />
                  </div>
                  <div class="load-config-item-inline">
                    <span class="load-config-label-inline">加速时长(s)</span>
                    <el-input-number v-model="loadConfig.ramp_up" :min="0" :max="300"
                      size="small" controls-position="right" style="width:120px" />
                  </div>
                </div>
              </div>

              <!-- 实时图表 -->
              <div class="chart-panel">
                <div class="chart-panel-header">
                  <span class="chart-panel-title">实时指标</span>
                  <div v-if="loadRunning" class="live-metrics-row">
                    <span class="live-badge">LIVE</span>
                    <div class="live-chip">
                      <span class="live-chip-label">TPS</span>
                      <span class="live-chip-val">{{ currentTPS }}</span>
                    </div>
                    <div class="live-chip">
                      <span class="live-chip-label">延迟</span>
                      <span class="live-chip-val">{{ currentAvgMs }}<span style="font-size:10px"> ms</span></span>
                    </div>
                    <div class="live-chip live-chip-err">
                      <span class="live-chip-label">错误率</span>
                      <span class="live-chip-val">{{ currentErrRate }}%</span>
                    </div>
                  </div>
                </div>
                <div v-if="selectedLoadCases.length === 0 && !loadRunning && !loadReport" class="chart-empty">
                  <el-empty description="请先在左侧选择要压测的接口" :image-size="64" />
                </div>
                <div v-else ref="chartRef" style="height:360px" />
              </div>

              <!-- 压测结果汇总 -->
              <div v-if="loadReport" class="load-report-panel">
                <div class="load-report-header">本次结果</div>
                <div class="load-report-grid">
                  <div class="load-report-item">
                    <div class="load-report-val">{{ loadReport.total_requests }}</div>
                    <div class="load-report-key">总请求数</div>
                  </div>
                  <div class="load-report-item" :class="loadReport.success_rate >= 99 ? 'lri-good' : loadReport.success_rate < 90 ? 'lri-bad' : ''">
                    <div class="load-report-val">{{ loadReport.success_rate }}%</div>
                    <div class="load-report-key">成功率</div>
                  </div>
                  <div class="load-report-item">
                    <div class="load-report-val">{{ loadReport.avg_tps }}</div>
                    <div class="load-report-key">平均TPS</div>
                  </div>
                  <div class="load-report-item">
                    <div class="load-report-val">{{ loadReport.avg_ms }}<span class="lrv-unit"> ms</span></div>
                    <div class="load-report-key">平均耗时</div>
                  </div>
                  <div class="load-report-item">
                    <div class="load-report-val">{{ loadReport.p95_ms }}<span class="lrv-unit"> ms</span></div>
                    <div class="load-report-key">P95</div>
                  </div>
                  <div class="load-report-item">
                    <div class="load-report-val">{{ loadReport.max_ms }}<span class="lrv-unit"> ms</span></div>
                    <div class="load-report-key">最大耗时</div>
                  </div>
                </div>
              </div>
            </el-col>
          </el-row>
        </el-tab-pane>

        <!-- ══════════════════════════════════════
             Tab 4: 测试报告
        ══════════════════════════════════════ -->
        <el-tab-pane label="测试报告" name="reports">
          <div class="toolbar">
            <el-button :icon="Refresh" @click="loadReports" :loading="reportsLoading">刷新</el-button>
            <el-button type="danger" :icon="Delete" :disabled="selectedReports.length === 0"
              @click="deleteReports()">删除选中 ({{ selectedReports.length }})</el-button>
          </div>
          <el-table :data="reports" stripe v-loading="reportsLoading" row-key="id"
            @selection-change="selectedReports = $event">
            <el-table-column type="selection" width="45" />
            <el-table-column prop="report_type" label="类型" width="80">
              <template #default="{ row }">
                <el-tag :type="reportTypeTag(row.report_type)" size="small">{{ reportTypeShort(row.report_type) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="total" label="总数" width="70" />
            <el-table-column prop="passed" label="通过" width="70">
              <template #default="{ row }"><span style="color:#67c23a">{{ row.passed }}</span></template>
            </el-table-column>
            <el-table-column prop="failed" label="失败" width="70">
              <template #default="{ row }">
                <span :style="row.failed > 0 ? 'color:#f56c6c' : ''">{{ row.failed }}</span>
              </template>
            </el-table-column>
            <el-table-column label="通过率" width="90">
              <template #default="{ row }">
                <span :style="passRateColor(row)">{{ passRate(row) }}%</span>
              </template>
            </el-table-column>
            <el-table-column label="关键指标" min-width="200" show-overflow-tooltip>
              <template #default="{ row }">
                <span v-if="row.report_type === 'load' && row.summary">
                  TPS {{ row.summary.avg_tps }} | 均值 {{ row.summary.avg_ms }}ms | P95 {{ row.summary.p95_ms }}ms
                </span>
                <span v-else-if="(row.report_type === 'data_driven' || row.summary?.source === 'dataset') && row.summary">
                  {{ row.summary.rows }} 行数据 | {{ (row.summary.columns || []).length }} 列<span v-if="row.summary.delay_ms"> | 间隔 {{ row.summary.delay_ms }}ms</span>
                </span>
                <span v-else style="color:#999;font-size:12px">—</span>
              </template>
            </el-table-column>
            <el-table-column prop="created_at" label="时间" width="160" show-overflow-tooltip>
              <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
            </el-table-column>
            <el-table-column label="操作" width="250" fixed="right" align="center">
              <template #default="{ row }">
                <div class="table-action-btns">
                  <el-button size="small" type="primary" plain @click="showReportDetail(row)">
                    <el-icon><View /></el-icon> 详情
                  </el-button>
                  <el-button size="small" type="warning" plain @click="exportReportPdf(row.id, row.project_name, row.created_at)">
                    <el-icon><Document /></el-icon> PDF
                  </el-button>
                  <el-button size="small" type="danger" plain @click="deleteReports([row.id])">
                    <el-icon><Delete /></el-icon> 删除
                  </el-button>
                </div>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

      </el-tabs>
    </div>

    <div class="content-panel empty-hint" v-else>
      <el-empty description="请先选择或新建一个接口项目" />
    </div>

    <!-- 新建/编辑项目 Dialog -->
    <el-dialog v-model="projectDialogVisible" :title="editingProject ? '编辑项目' : '新建项目'" width="520px">
      <el-form :model="projectForm" label-width="100px" size="small">
        <el-form-item label="项目名称" required>
          <el-input v-model="projectForm.name" placeholder="如：用户服务接口" />
        </el-form-item>
        <el-form-item label="Base URL" required>
          <el-input v-model="projectForm.base_url" placeholder="https://api.example.com" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="projectForm.description" type="textarea" :rows="2" />
        </el-form-item>

        <!-- 多环境配置 -->
        <el-divider content-position="left" style="margin:8px 0">
          <span style="font-size:12px;color:#909399">多环境（可选）</span>
        </el-divider>
        <el-form-item label="环境列表">
          <div style="width:100%">
            <div style="font-size:12px;color:#909399;margin-bottom:6px">
              配置 dev/staging/prod 等环境，执行时可切换 Base URL，不影响主配置
            </div>
            <div v-for="(env, i) in projectForm.environments" :key="i"
              style="display:flex;gap:6px;margin-bottom:6px;align-items:center">
              <el-input v-model="env.name" placeholder="环境名（如 dev）" style="width:120px;flex-shrink:0" size="small" />
              <el-input v-model="env.base_url" placeholder="https://dev-api.example.com" style="flex:1" size="small" />
              <el-button size="small" text type="danger" @click="projectForm.environments.splice(i,1)">
                <el-icon><Delete /></el-icon>
              </el-button>
            </div>
            <el-button size="small" :icon="Plus"
              @click="projectForm.environments.push({ name: '', base_url: '' })">
              添加环境
            </el-button>
          </div>
        </el-form-item>
        <el-form-item label="代理地址">
          <el-input v-model="projectForm.proxy_url"
            placeholder="留空直连，例：http://proxy:8080 或 socks5://user:pass@host:1080" />
        </el-form-item>
        <el-form-item label="Hosts 映射">
          <el-input v-model="projectForm.hosts_map" type="textarea" :rows="3"
            placeholder="格式同 /etc/hosts，每行一条：&#10;47.94.236.243 japi.hqwx.com&#10;1.2.3.4 other.domain.com" />
        </el-form-item>
        <el-form-item label="认证方式">
          <el-select v-model="projectForm.auth_type" style="width:100%">
            <el-option label="无认证" value="none" />
            <el-option label="Bearer Token" value="bearer" />
            <el-option label="API Key (Header)" value="api_key" />
            <el-option label="Basic Auth" value="basic" />
          </el-select>
        </el-form-item>
        <template v-if="projectForm.auth_type === 'bearer'">
          <el-form-item label="Token">
            <el-input v-model="projectForm.auth_config.token" placeholder="eyJhbGciOiJIUzI1NiIs..." />
          </el-form-item>
        </template>
        <template v-if="projectForm.auth_type === 'api_key'">
          <el-form-item label="Header名">
            <el-input v-model="projectForm.auth_config.key" placeholder="X-API-Key" />
          </el-form-item>
          <el-form-item label="Key值">
            <el-input v-model="projectForm.auth_config.value" />
          </el-form-item>
        </template>
        <template v-if="projectForm.auth_type === 'basic'">
          <el-form-item label="用户名">
            <el-input v-model="projectForm.auth_config.username" />
          </el-form-item>
          <el-form-item label="密码">
            <el-input v-model="projectForm.auth_config.password" type="password" />
          </el-form-item>
        </template>

        <!-- 前置用例 -->
        <el-divider content-position="left" style="margin:12px 0 8px">
          <span style="font-size:12px;color:#909399">Token 自动刷新</span>
        </el-divider>
        <el-form-item label="前置用例">
          <div style="width:100%">
            <div style="font-size:12px;color:#909399;margin-bottom:6px">
              每次执行前先跑这些用例（如登录），自动刷新全局变量中的 token
            </div>
            <el-select v-model="projectForm.setup_cases" multiple placeholder="选择前置用例"
              style="width:100%" value-key="key" @visible-change="loadAllCasesForSetup"
              :max-collapse-tags="3" collapse-tags collapse-tags-tooltip>
              <el-option-group v-for="g in allCasesGrouped" :key="g.project_id" :label="g.project_name">
                <el-option v-for="c in g.cases" :key="`${g.project_id}_${c.id}`"
                  :label="`[${c.method}] ${c.path} - ${c.name}`"
                  :value="{ project_id: g.project_id, case_id: c.id, label: `[${c.method}] ${c.path} - ${c.name}`, key: `${g.project_id}_${c.id}` }" />
              </el-option-group>
            </el-select>
          </div>
        </el-form-item>

        <!-- 鉴权失败特征 -->
        <el-form-item label="失败特征">
          <div style="width:100%">
            <div style="font-size:12px;color:#909399;margin-bottom:6px">
              响应命中以下特征时，自动重跑前置用例刷新 token 并重试（仅一次）
            </div>
            <div v-for="(row, i) in projectForm.auth_error_patterns" :key="i"
              style="display:flex;gap:6px;margin-bottom:6px;align-items:center">
              <el-input v-model="row.field" placeholder="字段路径（如 $.status.code 或 http_status）"
                style="flex:2" size="small" />
              <el-input v-model="row.value" placeholder="期望值（如 40042 或 401）"
                style="flex:1" size="small" />
              <el-button size="small" text type="danger" @click="projectForm.auth_error_patterns.splice(i,1)">
                <el-icon><Delete /></el-icon>
              </el-button>
            </div>
            <el-button size="small" :icon="Plus"
              @click="projectForm.auth_error_patterns.push({ field: '', value: '' })">
              添加特征
            </el-button>
          </div>
        </el-form-item>

        <!-- 全局 Headers -->
        <el-divider content-position="left" style="margin:12px 0 8px">
          <span style="font-size:12px;color:#909399">全局 Headers</span>
        </el-divider>
        <el-form-item label="全局 Headers">
          <div style="width:100%">
            <div style="font-size:12px;color:#909399;margin-bottom:6px">
              每次请求自动附加，优先级低于用例自身的 Headers
            </div>
            <div v-for="(row, i) in projectForm.globalHeadersRows" :key="i"
              style="display:flex;gap:6px;margin-bottom:6px;align-items:center">
              <el-input v-model="row.key" placeholder="Header 名（如 X-App-Id）"
                style="flex:1.5" size="small" />
              <el-input v-model="row.value" placeholder="值"
                style="flex:2" size="small" />
              <el-button size="small" text type="danger" @click="projectForm.globalHeadersRows.splice(i,1)">
                <el-icon><Delete /></el-icon>
              </el-button>
            </div>
            <el-button size="small" :icon="Plus"
              @click="projectForm.globalHeadersRows.push({ key: '', value: '' })">
              添加 Header
            </el-button>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="projectDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="saveProject" :loading="savingProject">保存</el-button>
      </template>
    </el-dialog>

    <!-- AI 生成用例 Dialog -->
    <el-dialog v-model="genDialogVisible" title="AI生成接口用例" width="660px">
      <el-tabs v-model="genTab">
        <el-tab-pane label="粘贴Swagger/OpenAPI" name="swagger">
          <el-input
            v-model="genSwagger"
            type="textarea"
            :rows="10"
            placeholder="粘贴 Swagger JSON / OpenAPI YAML 内容..."
          />
        </el-tab-pane>
        <el-tab-pane label="自然语言描述" name="desc">
          <el-input
            v-model="genDescription"
            type="textarea"
            :rows="10"
            placeholder="描述接口功能，例如：用户管理系统，包含注册、登录、查询用户列表、更新用户信息、删除用户等接口..."
          />
        </el-tab-pane>
        <el-tab-pane label="接口代码" name="code">
          <div style="display:flex;align-items:center;gap:10px;margin-bottom:10px">
            <span style="font-size:13px;color:#606266;flex-shrink:0">代码语言：</span>
            <el-select v-model="genCodeLang" size="small" style="width:160px">
              <el-option label="Python (FastAPI/Flask)" value="python" />
              <el-option label="Java (Spring Boot)" value="java" />
              <el-option label="Go (Gin/Echo)" value="go" />
              <el-option label="Node.js (Express/Koa)" value="node" />
              <el-option label="PHP (Laravel)" value="php" />
              <el-option label="其他" value="other" />
            </el-select>
            <el-tag type="info" size="small" effect="plain">AI 将分析边界条件、异常路径、参数校验</el-tag>
          </div>
          <el-input
            v-model="genCode"
            type="textarea"
            :rows="10"
            placeholder="粘贴 Controller / Handler / Router 接口代码...

例如：
@router.post('/order/create')
async def create_order(user_id: int, product_id: int, quantity: int):
    if quantity <= 0:
        raise ValueError('数量必须大于0')
    ..."
          />
        </el-tab-pane>
        <el-tab-pane label="粘贴 Curl" name="curl">
          <el-input
            v-model="genCurl"
            type="textarea"
            :rows="10"
            :placeholder="genCurlPlaceholder"
          />
        </el-tab-pane>
      </el-tabs>

      <!-- 方法论技能：这些技能的建议会注入本次生成的 AI 提示词 -->
      <div v-if="genSkillList.length" class="gen-skill-bar">
        <div class="gsb-title">
          <el-icon><MagicStick /></el-icon>
          <span>参与本次生成的方法论技能</span>
          <el-tooltip placement="top" effect="light"
                      content="技能的方法论会追加到各阶段提示词中；启停保存在服务端 metadata.yaml，对所有人生成结果生效。需要查看全部技能请到「技能管理」。">
            <span class="gsb-hint">?</span>
          </el-tooltip>
        </div>
        <div class="gsb-items">
          <div v-for="g in genSkillList" :key="g.name" class="gsb-item">
            <el-switch :model-value="g.enabled" size="small"
                       :loading="savingGenSkill === g.name"
                       @change="(val) => toggleGenSkill(g, val)" />
            <div class="gsb-text">
              <span class="gsb-name">{{ g.display_name || g.name }}</span>
              <el-tag size="small" type="info" effect="plain">{{ genStageText(g.stage) }}</el-tag>
              <span class="gsb-desc">{{ g.description }}</span>
              <span v-if="!g.active" class="gsb-warn">
                <el-icon><WarningFilled /></el-icon> 未生效（已禁用或缺少 methodology.md）
              </span>
            </div>
          </div>
        </div>
      </div>
      <template #footer>
        <el-button @click="genDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="startGenerate" :loading="generating">开始生成</el-button>
      </template>
    </el-dialog>

    <!-- 代码可行性分析（已抽离为独立组件） -->
    <CodeAnalyzeDialog
      v-model="codeAnalyzeVisible"
      :project-id="currentProject?.id"
      :saving-cases="savingAnalyzeCases"
      @save-cases="handleSaveAnalyzeCases"
    />

    <!-- 脚本函数管理 Dialog（抽离为独立组件） -->
    <ScriptDialog
      v-model="scriptDialogVisible"
      :project-id="currentProject?.id"
      ref="scriptDialogRef"
      @saved="() => { builtinFnList = [] }"
    />

    <!-- 报告详情 Dialog：必须 destroy-on-close，否则 el-table type=expand 会按 row-key
         缓存上一个报告的展开内容——反复跑同一批用例时各报告 case_id 相同，会把首次渲染的
         响应复用过来，表现为「所有接口都显示成第一个接口的返回数据」 -->
    <el-dialog v-model="reportDetailVisible" title="报告详情" width="900px" top="3vh" destroy-on-close>
      <template v-if="selectedReport">

        <!-- ── 压测接口详情（仅压测报告） ── -->
        <template v-if="selectedReport.report_type === 'load'">
          <div class="report-section-title">压测接口</div>
          <div v-if="selectedReport.details?.length" class="load-cases-wrap">
            <el-collapse accordion>
              <el-collapse-item v-for="c in selectedReport.details" :key="c.id ?? c.path" :name="c.id ?? c.path">
                <template #title>
                  <div style="display:flex;align-items:center;gap:8px;flex:1;min-width:0">
                    <el-tag :type="methodColor(c.method)" size="small" style="flex-shrink:0">{{ c.method }}</el-tag>
                    <code style="font-size:13px;color:#303133;flex-shrink:0">{{ c.path }}</code>
                    <span style="font-size:13px;color:#606266;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">{{ c.name }}</span>
                    <el-tag v-if="c.module && c.module !== '通用'" size="small" type="info" style="margin-left:auto;flex-shrink:0">{{ c.module }}</el-tag>
                  </div>
                </template>
                <div class="load-case-detail">
                  <div v-if="c.description" class="lcd-desc">{{ c.description }}</div>
                  <div class="lcd-grid">
                    <!-- Query Params -->
                    <div v-if="c.params && Object.keys(c.params).length" class="lcd-block">
                      <div class="lcd-block-title">Query Params</div>
                      <div v-for="(v, k) in c.params" :key="k" class="lcd-kv">
                        <code class="lcd-k">{{ k }}</code><span class="lcd-eq">=</span><code class="lcd-v">{{ v }}</code>
                      </div>
                    </div>
                    <!-- Headers -->
                    <div v-if="c.headers && Object.keys(c.headers).length" class="lcd-block">
                      <div class="lcd-block-title">Headers</div>
                      <div v-for="(v, k) in c.headers" :key="k" class="lcd-kv">
                        <code class="lcd-k">{{ k }}</code><span class="lcd-eq">:</span><code class="lcd-v">{{ v }}</code>
                      </div>
                    </div>
                    <!-- Body -->
                    <div v-if="c.body_type !== 'none' && (c.body || c.body_raw)" class="lcd-block lcd-block-full">
                      <div class="lcd-block-title">请求体 ({{ c.body_type }})</div>
                      <pre class="lcd-code">{{ formatBodyPreview(c) }}</pre>
                    </div>
                    <!-- Assertions -->
                    <div v-if="c.assertions?.length" class="lcd-block lcd-block-full">
                      <div class="lcd-block-title">断言规则</div>
                      <div v-for="(a, i) in c.assertions" :key="i" class="lcd-assertion">
                        <el-tag size="small" type="info">{{ assertTypeLabel(a) }}</el-tag>
                        <template v-if="a.type === 'status_code'">
                          <span class="lcd-eq">= {{ a.expected }}</span>
                        </template>
                        <template v-else-if="a.type === 'json_path'">
                          <el-tooltip :content="a.path" placement="top" :show-after="300" :disabled="!a.path || a.path.length < 24">
                            <code class="lcd-k lcd-path">{{ a.path }}</code>
                          </el-tooltip>
                          <span class="lcd-eq">{{ a.match_type || 'equals' }}</span>
                          <code v-if="a.expected !== null && a.expected !== undefined" class="lcd-v">{{ a.expected }}</code>
                        </template>
                        <template v-else-if="a.type === 'response_time'">
                          <span class="lcd-eq">≤ {{ a.max_ms }} ms</span>
                        </template>
                        <template v-else-if="a.type === 'header'">
                          <code class="lcd-k">{{ a.name || a.path }}</code>
                          <span class="lcd-eq">{{ a.match_type || 'equals' }}</span>
                          <code v-if="a.expected !== null && a.expected !== undefined" class="lcd-v">{{ a.expected }}</code>
                        </template>
                        <template v-else-if="a.type === 'response_size'">
                          <span class="lcd-eq">{{ a.op || '<=' }} {{ a.expected }} 字节</span>
                        </template>
                      </div>
                    </div>
                  </div>
                </div>
              </el-collapse-item>
            </el-collapse>
          </div>
          <div v-else class="lcd-empty">暂无接口数据（旧报告未保存接口信息）</div>

          <!-- 压测配置 -->
          <div v-if="selectedReport.summary?.config" class="report-section-title" style="margin-top:16px">压测配置</div>
          <div v-if="selectedReport.summary?.config" class="load-config-summary">
            <div class="lcs-item">
              <span class="lcs-label">并发用户</span>
              <span class="lcs-value">{{ selectedReport.summary.config.concurrent_users }}</span>
            </div>
            <div class="lcs-item">
              <span class="lcs-label">持续时长</span>
              <span class="lcs-value">{{ selectedReport.summary.config.duration }} s</span>
            </div>
            <div class="lcs-item">
              <span class="lcs-label">爬坡时间</span>
              <span class="lcs-value">{{ selectedReport.summary.config.ramp_up }} s</span>
            </div>
            <div class="lcs-item">
              <span class="lcs-label">实际耗时</span>
              <span class="lcs-value">{{ selectedReport.summary.duration_secs }} s</span>
            </div>
          </div>

          <div class="report-section-title" style="margin-top:16px">压测结果</div>
        </template>

        <!-- 基础统计 -->
        <el-descriptions :column="3" border size="small" style="margin-bottom:16px">
          <el-descriptions-item label="类型">
            <el-tag :type="reportTypeTag(selectedReport.report_type)" size="small">{{ reportTypeLabel(selectedReport.report_type) }}</el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="时间">{{ formatTime(selectedReport.created_at) }}</el-descriptions-item>
          <el-descriptions-item label="通过率">
            <span :style="passRateColor(selectedReport)">{{ passRate(selectedReport) }}%</span>
          </el-descriptions-item>
          <el-descriptions-item label="总数">{{ selectedReport.total }}</el-descriptions-item>
          <el-descriptions-item label="通过"><span style="color:#67c23a">{{ selectedReport.passed }}</span></el-descriptions-item>
          <el-descriptions-item label="失败">
            <span :style="selectedReport.failed > 0 ? 'color:#f56c6c' : ''">{{ selectedReport.failed }}</span>
          </el-descriptions-item>
          <template v-if="(selectedReport.report_type === 'data_driven' || selectedReport.summary?.source === 'dataset') && selectedReport.summary">
            <el-descriptions-item label="数据来源">
              <template v-if="selectedReport.summary.source === 'dataset'">
                <el-tag size="small" type="success">已入库数据集</el-tag>
                <span style="margin-left:6px">{{ selectedReport.summary.dataset_name || ('#' + selectedReport.summary.dataset_id) }}</span>
              </template>
              <span v-else style="color:#909399">临时上传：{{ selectedReport.summary.source_file || '—' }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="数据行数">{{ selectedReport.summary.rows }}</el-descriptions-item>
            <el-descriptions-item label="数据列">
              <span style="font-family:monospace;font-size:12px">{{ colLabels(selectedReport.summary.columns, selectedReport.summary.types) || '—' }}</span>
            </el-descriptions-item>
            <el-descriptions-item v-if="selectedReport.report_type === 'data_driven'" label="文件编码">{{ selectedReport.summary.encoding || '—' }}</el-descriptions-item>
            <el-descriptions-item v-if="selectedReport.report_type === 'data_driven'" label="行间隔">{{ selectedReport.summary.delay_ms || 0 }} ms</el-descriptions-item>
            <el-descriptions-item v-if="selectedReport.summary.cap_note" label="行数口径">
              <span style="color:#e6a23c">{{ selectedReport.summary.cap_note }}</span>
            </el-descriptions-item>
            <el-descriptions-item v-if="selectedReport.summary.skipped_empty" label="跳过空行">
              {{ selectedReport.summary.skipped_empty }}
            </el-descriptions-item>
            <el-descriptions-item v-if="selectedReport.summary.truncated" label="已截断">
              <span style="color:#e6a23c">超出上限，仅执行前 {{ selectedReport.summary.rows }} 行</span>
            </el-descriptions-item>
            <el-descriptions-item v-if="Object.keys(selectedReport.summary.renamed || {}).length" label="列名规范化">
              <span style="font-family:monospace;font-size:12px">
                <span v-for="(v, k) in selectedReport.summary.renamed" :key="k">{{ k }} → {{ v }}　</span>
              </span>
            </el-descriptions-item>
          </template>
          <template v-if="selectedReport.report_type === 'load' && selectedReport.summary">
            <el-descriptions-item label="总请求数">{{ selectedReport.summary.total_requests }}</el-descriptions-item>
            <el-descriptions-item label="成功率">{{ selectedReport.summary.success_rate }}%</el-descriptions-item>
            <el-descriptions-item label="平均TPS">{{ selectedReport.summary.avg_tps }}</el-descriptions-item>
            <el-descriptions-item label="平均耗时">{{ selectedReport.summary.avg_ms }} ms</el-descriptions-item>
            <el-descriptions-item label="P50">{{ selectedReport.summary.p50_ms }} ms</el-descriptions-item>
            <el-descriptions-item label="P95">{{ selectedReport.summary.p95_ms }} ms</el-descriptions-item>
            <el-descriptions-item label="P99">{{ selectedReport.summary.p99_ms }} ms</el-descriptions-item>
            <el-descriptions-item label="最大耗时">{{ selectedReport.summary.max_ms }} ms</el-descriptions-item>
          </template>
        </el-descriptions>

        <!-- 参数 ↔ 结果对照：数据驱动报告与绑定了数据集的单测报告都适用，每行 CSV 参数与该行结果一一对应 -->
        <template v-if="csvRowGroups.length">
          <div style="font-weight:600;margin:4px 0 8px;font-size:13px">
            参数 ↔ 结果对照
            <span style="margin-left:8px;font-weight:normal;color:#909399;font-size:12px">
              每行数据与该行执行的接口结果一一对应，展开看每个接口的响应与提取变量
            </span>
          </div>
          <div v-if="selectedReport.summary?.chain?.length" style="margin-bottom:8px;font-size:12px;color:#606266">
            行内执行顺序：
            <el-tag v-for="(n, i) in selectedReport.summary.chain" :key="i" size="small" type="info"
              style="margin-right:4px">{{ i + 1 }}. {{ n }}</el-tag>
          </div>
          <el-table :data="csvRowGroups" size="small" max-height="420" stripe
            :row-key="(g) => `${selectedReport.id}_row_${g.dataset_id ?? ''}_${g.row_index}`">
            <el-table-column type="expand">
              <template #default="{ row }">
                <el-table :data="row.results" size="small" border>
                  <el-table-column type="index" label="序" width="46" align="center" />
                  <el-table-column prop="case_name" label="用例" min-width="160" show-overflow-tooltip />
                  <el-table-column prop="status_code" label="状态码" width="70" align="center" />
                  <el-table-column prop="duration_ms" label="耗时ms" width="76" align="right" />
                  <el-table-column label="结果" width="64" align="center">
                    <template #default="{ row: r }">
                      <el-tag :type="r.status === 'passed' ? 'success' : 'danger'" size="small">
                        {{ r.status === 'passed' ? '通过' : '失败' }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="断言" min-width="200">
                    <template #default="{ row: r }">
                      <template v-if="(r.assertions || []).length">
                        <div v-for="(a, ai) in r.assertions" :key="ai"
                          class="cmp-assert-line" :class="a.passed === false ? 'as-bad' : 'as-ok'">
                          {{ a.passed === false ? '✗' : '✓' }} {{ assertionText(a) }}
                        </div>
                      </template>
                      <span v-else style="color:#c0c4cc">—</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="提取变量" min-width="140">
                    <template #default="{ row: r }">{{ cmpClip(varsText(r.extracted_vars)) }}</template>
                  </el-table-column>
                  <el-table-column label="响应预览" width="90" align="center">
                    <template #default="{ row: r }">
                      <el-button v-if="r.response_preview" size="small" text type="primary"
                        @click="openCmpPreview(r.case_name, r.response_preview)">查看</el-button>
                      <span v-else style="color:#c0c4cc">—</span>
                    </template>
                  </el-table-column>
                  <el-table-column prop="error" label="错误" min-width="140" show-overflow-tooltip />
                </el-table>
                <!-- 行变量：并行时共享池同名变量互相覆盖，每行自己的变量在这里看 -->
                <div v-if="Object.keys(cmpRowVars(row)).length" class="cmp-rowvars">
                  <span class="cmp-rowvars-label">本行变量（行内接力后的最终值，点击看完整内容）：</span>
                  <el-tag v-for="(v, k) in cmpRowVars(row)" :key="k" type="info" size="small"
                    class="cmp-var-tag" @click="openCmpPreview(k, cmpPretty(v))">
                    {{ k }} = {{ cmpClip(v, 60) }}
                  </el-tag>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="数据行" width="70" align="center">
              <template #default="{ row }">
                <span style="display:inline-block;padding:0 6px;border-radius:9px;background:#ecf5ff;color:#409eff;font-size:11px;font-weight:600;line-height:18px">#{{ row.row_index }}</span>
              </template>
            </el-table-column>
            <el-table-column v-for="col in csvParamColumns" :key="col"
              :label="colLabel(col, selectedReport.summary.types)" min-width="110" show-overflow-tooltip>
              <template #default="{ row }">{{ cellText(row.params[col]) }}</template>
            </el-table-column>
            <el-table-column label="结果对应（执行顺序）" min-width="260">
              <template #default="{ row }">
                <el-tag v-for="(r, i) in row.results" :key="i"
                  :type="r.status === 'passed' ? 'success' : 'danger'" size="small"
                  style="margin:0 4px 2px 0">{{ i + 1 }}.{{ r.case_name }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="通过/总" width="76" align="center">
              <template #default="{ row }">
                {{ row.results.filter(r => r.status === 'passed').length }}/{{ row.results.length }}
              </template>
            </el-table-column>
          </el-table>
        </template>

        <!-- 单测 / 数据驱动的用例明细（可展开错误详情） -->
        <template v-if="['unit', 'data_driven'].includes(selectedReport.report_type) && selectedReport.details?.length">
          <div style="font-weight:600;margin-bottom:8px;font-size:13px">用例执行明细</div>
          <!-- row-key 必须跨报告全局唯一：数据驱动同报告内多行同 case_id 需带 row_index；
               反复跑同一批用例时不同报告的 case_id 又会相同，故再前缀 report id，
               否则 el-table type=expand 会按 row-key 复用展开内容而串页 -->
          <el-table :data="selectedReport.details" size="small" max-height="560" stripe
            :row-key="(r) => `${selectedReport.id}_${r.case_id}_${r.row_index ?? ''}`"
            :span-method="reportCsvSpan">
            <!-- 展开明细复用 CaseResultExpand 子组件，与「单测执行」结果表为同一份实现 -->
            <el-table-column type="expand">
              <template #default="{ row }">
                <case-result-expand :row="row" />
              </template>
            </el-table-column>
            <el-table-column type="index" label="执行序" width="64" align="center" />
            <el-table-column prop="method" label="方法" width="72">
              <template #default="{ row }">
                <el-tag :type="methodColor(row.method)" size="small">{{ row.method }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="case_name" label="用例" min-width="180" show-overflow-tooltip />
            <el-table-column v-if="reportHasCsvRows" label="数据行" width="80" align="center">
              <template #default="{ row }">
                <el-tooltip v-if="row.row_index" :content="csvRowText(row)" placement="top" :show-after="200">
                  <span style="display:inline-block;padding:0 6px;border-radius:9px;background:#ecf5ff;color:#409eff;font-size:11px;font-weight:600;line-height:18px">#{{ row.row_index }}</span>
                </el-tooltip>
                <span v-else style="color:#bbb">—</span>
              </template>
            </el-table-column>
            <el-table-column prop="status_code" label="状态码" width="80" />
            <el-table-column prop="duration_ms" label="耗时(ms)" width="90" />
            <el-table-column prop="status" label="结果" width="80">
              <template #default="{ row }">
                <el-tag :type="row.status === 'passed' ? 'success' : 'danger'" size="small">
                  {{ row.status === 'passed' ? '通过' : '失败' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="error" label="失败原因" min-width="200" show-overflow-tooltip>
              <template #default="{ row }">
                <span :style="row.error ? 'color:#f56c6c' : 'color:#aaa'">{{ row.error || '—' }}</span>
              </template>
            </el-table-column>
          </el-table>
        </template>

        <!-- AI 分析区 -->
        <div style="margin-top:16px;border-top:1px solid #eee;padding-top:14px">
          <div style="display:flex;align-items:center;gap:10px;margin-bottom:10px">
            <span style="font-weight:600;font-size:13px">AI 智能分析</span>
            <el-button
              type="primary" size="small" :icon="MagicStick"
              @click="runAnalysis" :loading="analysisLoading"
            >{{ analysisResult ? '重新分析' : '开始分析' }}</el-button>
          </div>
          <div v-if="analysisLoading" style="color:#999;font-size:13px;padding:16px;text-align:center;background:#f8fafc;border-radius:8px;border:1px solid #e8edf2">
            <el-icon class="is-loading" style="margin-right:6px"><Loading /></el-icon> AI 分析中，请稍候...
          </div>
          <div v-else-if="analysisResult" class="analysis-result">
            <div class="analysis-markdown" v-html="analysisHtml"></div>
          </div>
        </div>
      </template>
      <template #footer>
        <el-button @click="reportDetailVisible = false">关闭</el-button>
        <el-button type="warning" @click="exportReportPdf(selectedReport.id, selectedReport.project_name, selectedReport.created_at)">
          <el-icon><Document /></el-icon> 导出 PDF
        </el-button>
      </template>
    </el-dialog>

    <!-- 对照模块的响应/长变量预览：格式化弹窗，避免大段 JSON 平铺在表格里 -->
    <el-dialog v-model="cmpPreviewVisible" :title="cmpPreviewTitle" width="720px" append-to-body destroy-on-close>
      <div style="display:flex;justify-content:flex-end;margin-bottom:4px">
        <el-button size="small" text style="height:18px;font-size:11px;color:#999;padding:0" @click="copyCmpPreview">
          <el-icon><CopyDocument /></el-icon> 复制
        </el-button>
      </div>
      <pre class="response-preview-code" v-html="formatResponsePreview(cmpPreviewText)"></pre>
    </el-dialog>

    <!-- 数据集管理：看列名与预览行、删掉没人用的（被引用时后端会拦住并列出去处） -->
    <el-dialog v-model="datasetMgmtVisible" title="数据集管理" width="820px" destroy-on-close>
      <div style="margin-bottom:10px;display:flex;align-items:center;gap:10px">
        <span style="font-size:12px;color:#909399">
          数据集只存解析后的行，不存原始文件；行数和体积超上限时只保留前若干行
        </span>
        <el-button size="small" :icon="Refresh" @click="loadDatasets" style="margin-left:auto">刷新</el-button>
      </div>
      <el-table :data="datasets" size="small" stripe max-height="360" v-loading="datasetsLoading"
        empty-text="暂无数据集，在用例编辑弹窗的「数据集」项里上传 CSV 即可入库">
        <el-table-column prop="name" label="名称" min-width="150" show-overflow-tooltip />
        <el-table-column label="列" width="70" align="center">
          <template #default="{ row }">{{ (row.columns || []).length }}</template>
        </el-table-column>
        <el-table-column label="行数" width="92" align="center">
          <template #default="{ row }">
            <el-tooltip v-if="row.oversize || row.truncated" placement="top"
              :content="`源数据 ${row.source_rows} 行，超出上限仅保留 ${row.row_count} 行`">
              <span style="color:#e6a23c">{{ row.row_count }} ⚠</span>
            </el-tooltip>
            <span v-else>{{ row.row_count }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="source_file" label="来源文件" min-width="140" show-overflow-tooltip />
        <el-table-column label="列名" min-width="180" show-overflow-tooltip>
          <template #default="{ row }">
            <span style="font-family:monospace;font-size:12px">{{ colLabels(row.columns, row.types) }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="created_by" label="创建人" width="90" show-overflow-tooltip />
        <el-table-column label="操作" width="118" align="center">
          <template #default="{ row }">
            <el-button size="small" text type="primary" @click="previewDataset(row)">预览</el-button>
            <el-button size="small" text type="danger" @click="removeDataset(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <div v-if="datasetPreview" style="margin-top:12px;border-top:1px solid #eee;padding-top:10px">
        <div style="font-size:12px;color:#606266;margin-bottom:6px">
          <strong>{{ datasetPreview.name }}</strong> · {{ datasetPreview.hint }}
          <el-button link type="primary" size="small" style="float:right" @click="datasetPreview = null">收起</el-button>
        </div>
        <el-table :data="datasetPreview.preview || []" size="small" max-height="220">
          <el-table-column v-for="col in (datasetPreview.columns || [])" :key="col" :prop="col"
            :label="colLabel(col, datasetPreview.types)" min-width="110" show-overflow-tooltip
            :formatter="previewCell" />
        </el-table>
        <div v-if="!(datasetPreview.preview || []).length" style="font-size:12px;color:#909399">没有可预览的行</div>
      </div>
    </el-dialog>

    <!-- 新建/编辑用例（已抽离为独立组件） -->
    <CaseFormDialog
      v-model="caseDialogVisible"
      :editing-case="editingCase"
      :project-id="currentProject?.id"
      :workspace-id="wsStore.currentId"
      :fn-list="builtinFnList"
      :module-list="existingModules"
      :environments="currentProject?.environments || []"
      @saved="onCaseSaved"
    />

    <!-- 全局变量池管理 Dialog -->
    <el-dialog v-model="gvarDialogVisible" title="全局变量池" width="700px" destroy-on-close>
      <div style="margin-bottom:12px;display:flex;justify-content:space-between;align-items:center">
        <span style="font-size:13px;color:#909399">
          在任意项目的参数 / Header / Body 中用 <code style="background:#f5f5f5;padding:1px 6px;border-radius:3px">&#123;&#123;gvar:变量名&#125;&#125;</code> 引用
        </span>
        <el-button type="primary" size="small" :icon="Plus" @click="showAddGvar">新增变量</el-button>
      </div>

      <el-table :data="gvars" size="small" stripe empty-text="暂无全局变量">
        <el-table-column prop="name" label="变量名" width="140" />
        <el-table-column label="值" min-width="200">
          <template #default="{ row }">
            <el-input v-if="row._editing" v-model="row._editVal" size="small"
              @blur="saveGvarInline(row)" @keyup.enter="saveGvarInline(row)" />
            <span v-else @click="startEditGvar(row)" style="cursor:pointer;font-family:monospace;font-size:12px">
              {{ row.value.length > 60 ? row.value.slice(0, 60) + '…' : row.value || '—' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column prop="description" label="描述" width="140" show-overflow-tooltip />
        <el-table-column prop="source_project" label="来源" width="120" show-overflow-tooltip />
        <el-table-column prop="updated_at" label="更新时间" width="100">
          <template #default="{ row }">{{ formatTime(row.updated_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="70" align="center">
          <template #default="{ row }">
            <el-button size="small" text type="danger" @click="deleteGvar(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <!-- 新增变量表单 -->
      <el-form v-if="gvarForm.visible" :model="gvarForm" label-width="72px"
        style="margin-top:16px;padding:12px;background:#f9f9f9;border-radius:6px">
        <el-form-item label="变量名">
          <el-input v-model="gvarForm.name" placeholder="如 token、user_id" />
        </el-form-item>
        <el-form-item label="初始值">
          <el-input v-model="gvarForm.value" placeholder="可留空，由用例执行时自动填入" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="gvarForm.description" placeholder="简要说明用途" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="createGvar">确认创建</el-button>
          <el-button @click="gvarForm.visible = false">取消</el-button>
        </el-form-item>
      </el-form>
    </el-dialog>
    </template>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted, onBeforeUnmount, nextTick, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Edit, Delete, MagicStick, VideoPlay, Refresh, Loading, View, Document, DocumentAdd, WarningFilled, Warning, SuccessFilled, CircleCloseFilled, ArrowRight, ArrowUp, ArrowDown, Upload, Download, More, CopyDocument } from '@element-plus/icons-vue'
import { apiTestApi, scriptApi, gvarApi, downloadPdf, readApiError } from '../api'
import { useRouter } from 'vue-router'
import { marked } from 'marked'
import ScriptDialog from './ApiTest/ScriptDialog.vue'
import CodeAnalyzeDialog from './ApiTest/CodeAnalyzeDialog.vue'
import CaseFormDialog from './ApiTest/CaseFormDialog.vue'
import CaseResultExpand from './ApiTest/CaseResultExpand.vue'
import { setupStatusText, formatResponsePreview, assertionText } from './ApiTest/resultFormat'
import { useWorkspaceStore } from '../stores/workspace'
import { useAuthStore } from '../stores/auth'
import { useWebSocket } from '../composables/useWebSocket'
import WorkspaceRequired from '../components/WorkspaceRequired.vue'

const wsStore = useWorkspaceStore()
const router = useRouter()
const auth = useAuthStore()

// ── 项目 ──
const projects = ref([])
const currentProject = ref(null)
const projectDialogVisible = ref(false)
const editingProject = ref(null)
const savingProject = ref(false)
const allCasesGrouped = ref([])   // 所有项目用例，供前置用例选择器使用
const projectForm = reactive({
  name: '', base_url: '', description: '',
  auth_type: 'none',
  auth_config: { token: '', key: 'X-API-Key', value: '', username: '', password: '' },
  setup_cases: [],
  auth_error_patterns: [],
  proxy_url: '',
  hosts_map: '',
  globalHeadersRows: [],
  environments: [],          // [{name, base_url}]
})

const loadAllCasesForSetup = async (visible) => {
  // 已在 showProjectDialog 中加载，这里只在列表为空时兜底补加载（如用户手动展开）
  if (!visible || allCasesGrouped.value.length) return
  allCasesGrouped.value = await apiTestApi.listAllCasesGrouped(wsStore.currentId)
}

// ── 用例 ──
const cases = ref([])

// 请求体预览：raw 类型识别占位符函数调用，展示为可读标签；JSON 格式化
const formatBodyPreview = (c) => {
  if (c.body_type === 'raw' && c.body_raw) {
    const raw = c.body_raw
    // 整体就是一个占位符 {{fn(args)}}，显示为"[函数: fn(args)]"
    const m = raw.match(/^\{\{(\w+)\(([^{}]*)\)\}\}$/)
    if (m) return `[自定义函数: ${m[1]}(${m[2]})]`
    // 含占位符但有其他内容，截断显示前 120 字
    if (raw.includes('{{')) return raw.length > 120 ? raw.slice(0, 120) + '…' : raw
    // 纯文本，直接显示
    return raw.length > 200 ? raw.slice(0, 200) + '…' : raw
  }
  if (c.body) {
    if (c.body_type === 'multipart') return formatMultipartPreview(c.body)
    try { return JSON.stringify(c.body, null, 2) } catch { return String(c.body) }
  }
  return ''
}

// multipart 的 {__file__:"att:n"} 对人不友好，转成“📎 文件参数”可读标签
const formatMultipartPreview = (body) => {
  const lines = Object.entries(body || {}).map(([k, v]) => {
    if (v && typeof v === 'object' && typeof v.__file__ === 'string') {
      return `${k}: 📎 文件参数 ${v.__file__}`
    }
    return `${k}: ${typeof v === 'object' ? JSON.stringify(v) : v}`
  })
  return lines.join('\n') || '(无字段)'
}

const casesGrouped = computed(() => {
  const groups = new Map()
  for (const c of cases.value) {
    const key = c.module || '通用'
    if (!groups.has(key)) {
      groups.set(key, {
        id: `__g__${key}`,
        module: key,
        path: key,          // 兼容 group-cell 里的 row.path 显示
        _isGroup: true,
        _count: 0,
        description: '',
        children: [],
      })
    }
    const g = groups.get(key)
    g.children.push(c)
    g._count++
  }
  return [...groups.values()]
})

// 平铺列表：根据 expandedGroups 决定哪些子行可见，供三个表格直接使用
const casesFlat = computed(() => {
  const rows = []
  for (const g of casesGrouped.value) {
    rows.push(g)
    if (expandedGroups[g.id]) {
      rows.push(...g.children)
    }
  }
  return rows
})

const selectedCases = ref([])
const caseDialogVisible = ref(false)
const editingCase = ref(null)
const refreshing = ref(false)
const caseForm = reactive({
  name: '', module: '通用', method: 'GET', path: '/', priority: 'P1', description: '',
  headersRows: [{ key: '', value: '' }],
  paramsRows: [{ key: '', value: '' }],
  bodyType: 'json', bodyStr: '', bodyRaw: '',
  formRows: [{ key: '', value: '' }],
  assertionRows: [{ type: 'status_code', expected: 200, path: '', match_type: 'equals', max_ms: 3000 }],
  varExtractsRows: [],
})

// ── AI 生成 ──
const genDialogVisible = ref(false)
const genTab = ref('swagger')
const genSwagger = ref('')
const genDescription = ref('')
const genCode = ref('')
const genCurl = ref('')
const genCurlPlaceholder = `粘贴 curl 命令，AI 自动解析 method / URL / headers / body...

例如：
curl -X POST 'https://api.example.com/v1/orders' \\
  -H 'Authorization: Bearer xxx' \\
  -H 'Content-Type: application/json' \\
  -d '{"userId":123,"amount":99.9}'

也支持单行：
curl -X POST 'https://api.example.com/v1/users' -H 'Content-Type: application/json' -d '{"name":"test","age":25}'`
const genCodeLang = ref('python')
const generating = ref(false)
const genProgress = ref(0)
const genStage = ref('')
const genError = ref(false)   // 结束后要不要把面板留着当错误提示（成功就不留了）

// ── 生成方法论技能（后端 skills/<技能>/metadata.yaml，注入接口用例生成提示词）──
const genSkillList = ref([])
const savingGenSkill = ref('')
const GEN_STAGE_TEXT = {
  api_scope: '接口分组',
  api_scene_planning: '场景规划',
  api_case_design: '用例与断言设计',
}
const genStageText = (stage) => GEN_STAGE_TEXT[stage] || stage

const loadGenSkills = async () => {
  try {
    const res = await apiTestApi.generationSkills()
    genSkillList.value = res.skills || []
  } catch (e) {
    // 拉不到就不显示技能条，不影响正常生成
    genSkillList.value = []
  }
}

const toggleGenSkill = async (g, val) => {
  if (!g) return
  savingGenSkill.value = g.name
  try {
    const res = await apiTestApi.setGenerationSkill(g.name, val)
    genSkillList.value = res.skills || []
    ElMessage.success(res.message || '已更新技能启用状态')
  } catch (e) {
    ElMessage.error('更新失败：' + (e?.response?.data?.detail || e?.message || ''))
  } finally {
    savingGenSkill.value = ''
  }
}

// ── 代码可行性分析 ──
const codeAnalyzeVisible   = ref(false)
const analyzeStep          = ref(1)        // 1=输入  2=分析中  3=结果
const analyzeRequirement   = ref('')
const analyzeCode          = ref('')
const analyzeCodeLang      = ref('python')
const analyzeProgress      = ref(0)
const analyzeStage         = ref('AI 正在分析...')
const analyzeReport        = ref(null)
const savingAnalyzeCases   = ref(false)

const showCodeAnalyzeDialog = () => {
  analyzeStep.value        = 1
  analyzeReport.value      = null
  analyzeRequirement.value = ''
  analyzeCode.value        = ''
  analyzeProgress.value    = 0
  codeAnalyzeVisible.value = true
}

const startCodeAnalyze = async () => {
  if (!analyzeRequirement.value.trim() || !analyzeCode.value.trim()) return
  analyzeStep.value     = 2
  analyzeProgress.value = 10
  analyzeStage.value    = 'AI 正在解析需求文档...'

  // 模拟进度（同步接口，假进度让用户知道在运行）
  const progressTimer = setInterval(() => {
    if (analyzeProgress.value < 85) {
      analyzeProgress.value += Math.floor(Math.random() * 8) + 3
      const stages = [
        'AI 正在解析接口代码结构...',
        'AI 正在对比需求与代码实现...',
        'AI 正在识别差异点...',
        'AI 正在生成差异验证用例...',
      ]
      analyzeStage.value = stages[Math.min(
        Math.floor((analyzeProgress.value - 10) / 20),
        stages.length - 1
      )]
    }
  }, 2000)

  try {
    const report = await apiTestApi.codeAnalyze(currentProject.value.id, {
      requirement: analyzeRequirement.value,
      code:        analyzeCode.value,
      lang:        analyzeCodeLang.value,
    })
    analyzeReport.value   = report
    analyzeProgress.value = 100
    analyzeStep.value     = 3
  } catch (e) {
    analyzeStep.value = 1
    ElMessage.error('分析失败：' + (e?.response?.data?.detail || e?.message || '未知错误'))
  } finally {
    clearInterval(progressTimer)
  }
}

const saveAnalyzeCases = async () => {
  if (!analyzeReport.value?.auto_cases?.length) return
  savingAnalyzeCases.value = true
  try {
    const res = await apiTestApi.saveAnalyzeCases(currentProject.value.id, {
      cases: analyzeReport.value.auto_cases,
    })
    ElMessage.success(res.message || '保存成功')
    codeAnalyzeVisible.value = false
    await loadCases()
  } catch (e) {
    ElMessage.error('保存失败：' + (e?.response?.data?.detail || e?.message))
  } finally {
    savingAnalyzeCases.value = false
  }
}
const genStepDefs = [
  { label: '分析文档', start: 0,  end: 10  },
  { label: '识别接口', start: 10, end: 25  },
  { label: '探测接口', start: 25, end: 40  },
  { label: '生成用例', start: 40, end: 85  },
  { label: '校验断言', start: 85, end: 88  },
  { label: 'AI自检',   start: 88, end: 95  },
  { label: '补全描述', start: 95, end: 99  },
  { label: '完成',     start: 99, end: 100 },
]

// ── 生成任务的「接着看」──────────────────────────────────────
// 路由切换会把本页卸载（没 keep-alive），useWebSocket 的 onUnmounted 顺手把 WS 关了，
// 而 ws_manager 对没连接的目标是直接丢消息的。任务本身在后端 BackgroundTasks 里照跑，
// 所以回到项目时要按服务端状态把进度与结果接回来，而不是让人以为中断了。
const GEN_POLL_MS = 2000
let _genPollTimer = null

const stopGenPoll = () => {
  if (_genPollTimer) { clearInterval(_genPollTimer); _genPollTimer = null }
}

// WS 和轮询两条路都可能先收到完成，收拢到一个幂等出口。
// notify=false 是给「回到页面补看结果」用的：每选一次项目就弹一条 toast 太噪。
const finishGenTask = (status, s = {}, notify = true) => {
  stopGenPoll()
  generating.value = false
  const count = s.count || 0
  if (status === 'failed' || count === 0) {
    // 失败必须留在屏幕上：一闪而过的 toast 等于没提示，用户只会以为点了没反应。
    // 进度条和步骤条一并撤掉：一堆绿色对勾配一句「生成失败」比不显示更误导。
    genError.value = true
    genStage.value = s.error || '生成失败，未生成用例，请检查大模型配置后重试'
    if (notify) ElMessage.error(genStage.value)
    return
  }
  // 跑完就不再留进度面板：用例表已经刷出来了，再挂一整屏绿色步骤条只是占地方
  genError.value = false
  genProgress.value = 0
  genStage.value = ''
  genDialogVisible.value = false
  loadCases()
  if (notify) ElMessage.success(`生成完成，共 ${count} 条用例`)
}

const startGenPoll = (pid) => {
  stopGenPoll()
  _genPollTimer = setInterval(async () => {
    if (currentProject.value?.id !== pid) return stopGenPoll()   // 换了项目就别再刷
    let s
    try { s = await apiTestApi.genStatus(pid) } catch { return }
    const st = s?.status || 'idle'
    if (st === 'running') {
      genError.value = false
      genProgress.value = s.percent || 0
      genStage.value = s.stage || '生成中'
    } else if (st === 'done' || st === 'failed') {
      finishGenTask(st, s)
    } else {
      // 后端重启过：任务跟进程一起没了，状态也查不到，不能一直转圈
      stopGenPoll()
      generating.value = false
      genError.value = false
      genProgress.value = 0
      genStage.value = ''
    }
  }, GEN_POLL_MS)
}

const resumeGenTask = async (pid) => {
  stopGenPoll()
  if (!pid) return
  let s
  try { s = await apiTestApi.genStatus(pid) } catch { return }
  const st = s?.status || 'idle'
  if (st === 'running') {
    generating.value = true
    genProgress.value = s.percent || 0
    genStage.value = s.stage || '生成中'
    startGenPoll(pid)
  } else if (st === 'done' || st === 'failed') {
    // 补看结果不弹 toast：这路是选项目时触发的，每次切项目都弹一条太噪
    finishGenTask(st, s, false)
  }
}

onBeforeUnmount(() => { stopGenPoll(); stopExecPoll() })

// ── 单测执行 ──
const executing = ref(false)
const selectedEnv = ref('')  // 执行时选择的环境名，空=使用项目默认 Base URL
const rowConcurrency = ref(3)  // CSV 行间并发：行内下游链仍串跑，行与行无依赖可并行
const importing = ref(false)

const handleImportFile = async (file) => {
  if (!currentProject.value) {
    ElMessage.warning('请先选择项目')
    return false
  }
  importing.value = true
  try {
    const formData = new FormData()
    formData.append('file', file)
    const res = await apiTestApi.importCases(currentProject.value.id, formData)
    // 带前置未解析警告时文案较长，3s 默认时长读不完，沿用转型失败提示的 8s 先例
    ElMessage.success({
      message: res.message || `成功导入 ${res.imported} 条用例`,
      duration: res.warnings?.length ? 8000 : 3000,
    })
    await loadCases()
  } catch (e) {
    ElMessage.error('导入失败：' + (e?.response?.data?.detail || e?.message || ''))
  } finally {
    importing.value = false
  }
  return false  // 阻止 el-upload 自动上传
}

// 按模块完整导出：后端把用例全字段+前置闭包+脚本/数据集/附件/全局变量打包成 JSON，
// 到其他项目点「导入」选这个文件即可完整还原（同名用例复用，重复导入不产生重复）
const exportModule = async (moduleName) => {
  if (!currentProject.value || !moduleName) return
  try {
    const blob = await apiTestApi.exportModule(currentProject.value.id, moduleName)
    const url = URL.createObjectURL(new Blob([blob], { type: 'application/json' }))
    const a = document.createElement('a')
    a.href = url
    a.download = `module_${moduleName}_${new Date().toISOString().slice(0, 10).replace(/-/g, '')}.json`
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    setTimeout(() => URL.revokeObjectURL(url), 10000)
    ElMessage.success(`模块「${moduleName}」已导出，到其他项目用「导入」可完整还原`)
  } catch (e) {
    ElMessage.error('导出失败：' + await readApiError(e))
  }
}

// 数据集：绑定在用例上（用例编辑弹窗里选择/上传），单测执行自动按行遍历；这里只留管理弹窗的状态
const datasets = ref([])
const datasetsLoading = ref(false)
const datasetMgmtVisible = ref(false)
const datasetPreview = ref(null)

// 勾选里绑定了数据集的用例：执行按钮上方提示会自动按行遍历
const boundSelectedCases = computed(() => selectedUnitCases.value.filter(c => c.dataset_id))
const dsNameOf = (id) => {
  const d = datasets.value.find(x => x.id === id)
  return d ? `数据集：${d.name}（${d.row_count} 行）` : `数据集 #${id}`
}

// 显示列名时带上类型后缀：那才是用户真写进 CSV 表头的样子，只显裸名会让人以为后缀没生效
const colLabel = (name, types) => {
  const t = (types || {})[name]
  return t ? `${name}:${t}` : name
}
const colLabels = (cols, types) => (cols || []).map(c => colLabel(c, types)).join('、')

// json 列解出来是真实对象，直接渲染会成了 [object Object]
const cellText = (v) => {
  if (v === null || v === undefined) return ''
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}
const previewCell = (_row, _col, val) => cellText(val)

const loadDatasets = async () => {
  if (!currentProject.value) return
  datasetsLoading.value = true
  try {
    // 只按空间过滤：数据集的价值就在跨项目复用，卡在本项目会逼人重复上传同一份用户表
    datasets.value = await apiTestApi.listDatasets(null, wsStore.currentId) || []
  } catch {
    datasets.value = []
  } finally {
    datasetsLoading.value = false
  }
}

const openDatasetMgmt = () => {
  datasetPreview.value = null
  datasetMgmtVisible.value = true
  loadDatasets()
}

const previewDataset = async (row) => {
  try {
    datasetPreview.value = await apiTestApi.getDataset(row.id, 20)
  } catch (e) {
    ElMessage.error('读取预览失败：' + (e?.response?.data?.detail || e?.message || ''))
  }
}

const removeDataset = async (row) => {
  try {
    await ElMessageBox.confirm(
      `删除数据集「${row.name}」（${row.row_count} 行）？已生成的报告不受影响，但引用它的用例和计划步骤会跑不到数据。`,
      '删除数据集', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch { return }
  try {
    await apiTestApi.deleteDataset(row.id)
  } catch (e) {
    if (e?.response?.status !== 409) {
      ElMessage.error('删除失败：' + (e?.response?.data?.detail || e?.message || ''))
      return
    }
    // 被引用：列出去处让用户确认「解绑并删除」，否则删不掉又不知道怎么办
    try {
      await ElMessageBox.confirm(
        `${e.response.data.detail}。确认删除将同时解除这些用例/步骤的绑定（恢复普通单次执行）。`,
        '数据集被引用', { type: 'warning', confirmButtonText: '解绑并删除', cancelButtonText: '取消' },
      )
    } catch { return }
    try {
      const res = await apiTestApi.deleteDataset(row.id, true)
      ElMessage.success(res?.message || '已删除')
    } catch (e2) {
      ElMessage.error('删除失败：' + (e2?.response?.data?.detail || e2?.message || ''))
      return
    }
    if (datasetPreview.value?.id === row.id) datasetPreview.value = null
    loadDatasets()
    loadCases()   // 用例上的 CSV 徽标与绑定提示需要同步刷新
    return
  }
  ElMessage.success('已删除')
  if (datasetPreview.value?.id === row.id) datasetPreview.value = null
  loadDatasets()
}

// 转为 Mock：把当前用例的接口定义存入 sessionStorage，跳到 Mock 页自动打开 AI 生成对话框（kind=case）
const goMockFromCase = (row) => {
  if (!row) return
  const ctx = {
    method: row.method,
    path: row.path,
    name: row.name,
    description: row.description || '',
    project_id: currentProject.value?.id || row.project_id || null,
    base_url: currentProject.value?.base_url || '',
  }
  try {
    sessionStorage.setItem('mock_from_case', JSON.stringify(ctx))
  } catch (e) { /* 存不下也只能放弃跳转 */ }
  router.push('/mock')
}

const execProgress = ref(0)
const execStage = ref('')
const lastExecStatus = ref('')
const execResults = ref([])
// 只有按行遍历的结果才带 row_index（数据驱动 / 绑定了数据集的单测），否则不占一列
const hasCsvRows = computed(() => execResults.value.some(r => r.row_index))

// 同一数据行的连续结果合并「数据行」单元格：一个徽标跨整链几行，
// 一眼看出「这几条接口是同一行数据跑出来的」，不用逐行对徽标
const csvRowSpans = (list) => {
  const spans = []
  const same = (a, b) => a.row_index && a.row_index === b.row_index
    && (a.dataset_id ?? null) === (b.dataset_id ?? null)
  for (let i = 0; i < list.length; i++) {
    if (i > 0 && same(list[i - 1], list[i])) { spans.push(0); continue }
    let n = 1
    while (i + n < list.length && same(list[i], list[i + n])) n++
    spans.push(n)
  }
  return spans
}
const makeCsvSpan = (spans) => ({ column, rowIndex }) => {
  if (column.label !== '数据行') return { rowspan: 1, colspan: 1 }
  const n = spans.value[rowIndex] ?? 1
  return n > 0 ? { rowspan: n, colspan: 1 } : { rowspan: 0, colspan: 0 }
}
const execCsvSpan = makeCsvSpan(computed(() => csvRowSpans(execResults.value)))
const reportCsvSpan = makeCsvSpan(computed(() => csvRowSpans(selectedReport.value?.details || [])))
const execSummary = reactive({ passed: 0, failed: 0, pass_rate: 0 })

// ── 执行任务的「接着看」──────────────────────────────────────
// 与生成任务同理：执行在后端 BackgroundTasks 里照跑，但切菜单会卸载本页、
// WS 被关掉，进度消息全丢。回来时按服务端 exec-status 把进度与结果接回来。
// 恢复路径故意不重连 WS：本页只有一个 useWebSocket 实例，connect 会顶掉
// 前一个连接，与生成/压测共用会互斥打架，轮询兜底即可。
const EXEC_POLL_MS = 2000
let _execPollTimer = null

const stopExecPoll = () => {
  if (_execPollTimer) { clearInterval(_execPollTimer); _execPollTimer = null }
}

// WS 和轮询两条路都可能先收到完成，收拢到一个幂等出口。
// notify=false 是给「回到页面补看结果」用的：每选一次项目都弹一条 toast 太噪。
const finishExecTask = (status, s = {}, notify = true) => {
  stopExecPoll()
  executing.value = false
  if (status === 'failed') {
    execProgress.value = 0
    execStage.value = ''
    if (notify) ElMessage.error('执行失败：' + (s.error || '未知错误'))
    return
  }
  execProgress.value = 100
  execResults.value = s.results || []
  execSummary.passed = s.passed || 0
  execSummary.failed = s.failed || 0
  execSummary.pass_rate = s.pass_rate || 0
  loadReports()
  if (notify) ElMessage.success(`执行完成，通过率 ${s.pass_rate || 0}%（${s.passed || 0}/${(s.passed || 0) + (s.failed || 0)}）`)
}

const startExecPoll = (pid) => {
  stopExecPoll()
  _execPollTimer = setInterval(async () => {
    if (currentProject.value?.id !== pid) return stopExecPoll()   // 换了项目就别再刷
    let s
    try { s = await apiTestApi.execStatus(pid) } catch { return }
    const st = s?.status || 'idle'
    if (st === 'running') {
      execProgress.value = s.percent || 0
      execStage.value = s.stage || '执行中'
    } else if (st === 'done' || st === 'failed') {
      finishExecTask(st, s)
    } else {
      // 后端重启过：任务跟进程一起没了，状态也查不到，不能一直转圈
      stopExecPoll()
      executing.value = false
      execProgress.value = 0
      execStage.value = ''
    }
  }, EXEC_POLL_MS)
}

const resumeExecTask = async (pid) => {
  stopExecPoll()
  if (!pid) return
  let s
  try { s = await apiTestApi.execStatus(pid) } catch { return }
  const st = s?.status || 'idle'
  if (st === 'running') {
    executing.value = true
    execProgress.value = s.percent || 0
    execStage.value = s.stage || '执行中'
    startExecPoll(pid)
  } else if (st === 'done' || st === 'failed') {
    // 补看结果不弹 toast：这路是选项目时触发的，每次切项目都弹一条太噪
    finishExecTask(st, s, false)
  }
}

// ── 压测 ──
const activeTab = ref('cases-mgmt')
const loadRunning = ref(false)
const loadReport = ref(null)
const loadConfig = reactive({ concurrent_users: 10, duration: 60, ramp_up: 10 })
const chartRef = ref(null)
const unitTableRef = ref(null)
const loadTableRef = ref(null)
const caseTableRef = ref(null)
// 追踪已展开的接口模块（key = group id → true/false）
const expandedGroups = reactive({})

const toggleGroupCases = (groupRow, tableRef, selectedRef) => {
  const allSelected = groupRow.children.every(c => selectedRef.value.some(s => s.id === c.id))
  groupRow.children.forEach(c => tableRef.value?.toggleRowSelection(c, !allSelected))
}

const handleGroupSelect = (selection, row, tableRef) => {
  if (!row._isGroup) return
  const isSelected = selection.some(r => r.id === row.id)
  row.children?.forEach(child => tableRef.value?.toggleRowSelection(child, isSelected))
}

const handleRowClick = (row, col, event, tableRef) => {
  if (!row._isGroup) return
  if (event.target.closest('.el-checkbox, input, button, .el-switch, .el-button, .el-input')) return
  if (expandedGroups[row.id]) {
    delete expandedGroups[row.id]
  } else {
    expandedGroups[row.id] = true
  }
}

const saveGroupDescription = async (groupRow) => {
  const desc = groupRow.description || ''
  try {
    await Promise.all(groupRow.children.map(c => apiTestApi.updateCase(c.id, { description: desc })))
    groupRow.children.forEach(c => { c.description = desc })
    ElMessage.success('描述已保存')
  } catch {
    ElMessage.error('保存描述失败')
  }
}
let chart = null
const chartData = reactive({ elapsed: [], tps: [], avg_ms: [], p95_ms: [], error_rate: [] })

const currentTPS = computed(() => chartData.tps.length ? Number(chartData.tps[chartData.tps.length - 1]).toFixed(1) : '—')
const currentAvgMs = computed(() => chartData.avg_ms.length ? chartData.avg_ms[chartData.avg_ms.length - 1] : '—')
const currentErrRate = computed(() => chartData.error_rate.length ? Number(chartData.error_rate[chartData.error_rate.length - 1]).toFixed(1) : '—')

// 单测 / 压测各自独立的接口选择
const selectedUnitCases = ref([])
const selectedLoadCases = ref([])

// ── 测试报告 ──
const reports = ref([])
const reportsLoading = ref(false)
const reportDetailVisible = ref(false)
const selectedReport = ref(null)
const selectedReports = ref([])
const analysisLoading = ref(false)
const analysisResult = ref('')
const analysisHtml = computed(() => analysisResult.value ? marked.parse(analysisResult.value) : '')

// ── WebSocket ──
// 连接管理、心跳 pong、卸载清理统一由 useWebSocket 负责
// 用箭头函数包一层，避免 handleWsMsg 在下方声明造成的 TDZ 问题
const { connect: connectWs, disconnect: disconnectWs } = useWebSocket(data => handleWsMsg(data))

const handleWsMsg = (data) => {
  // 执行类消息的项目守卫：A 项目执行中切到 B 项目，A 的残留消息不能污染 B 的面板
  const execMsg = ['api_exec_progress', 'setup', 'retry', 'api_exec_done', 'api_exec_error'].includes(data.type)
  if (execMsg && data.project_id && data.project_id !== currentProject.value?.id) return
  if (data.type === 'api_gen_progress') {
    genProgress.value = data.percent || 0
    genStage.value = data.stage || ''
  } else if (data.type === 'api_gen_done') {
    disconnectWs()
    // 统一走 finishGenTask：轮询也可能先一步收到完成，两处各写一套必对不上
    finishGenTask('done', { count: data.count, error: data.error })
  } else if (data.type === 'api_gen_error') {
    disconnectWs()
    finishGenTask('failed', { error: data.message })
  } else if (data.type === 'api_exec_progress') {
    if (!executing.value) return   // 没在执行：残留消息不能把空面板刷出进度
    execProgress.value = data.progress || 0
    execStage.value = `${data.current}/${data.total} ${data.case_name}`
    lastExecStatus.value = data.status
  } else if (data.type === 'setup') {
    if (!executing.value) return
    // 前置用例进度；owner 非空 = 用例级前置，标出它属于哪条主用例，
    // 否则一批里每条用例都刷“[前置] 登录 ✓”看不出是为谁跑的
    const owner = data.owner ? `·${data.owner}` : ''
    execStage.value = `[前置${owner}] ${data.label} ${data.status === 'running' ? '执行中...' : data.status === 'passed' ? '✓' : '✗'}`
  } else if (data.type === 'retry') {
    if (!executing.value) return
    // 鉴权失败自动重试提示
    execStage.value = `[重试] ${data.case_name}：${data.reason}`
  } else if (data.type === 'api_exec_done') {
    // 统一走 finishExecTask：轮询也可能先一步收到完成，两处各写一套必对不上
    finishExecTask('done', data)
    disconnectWs()
  } else if (data.type === 'api_exec_error') {
    // 后端执行异常兜底：立即结束"执行中"状态，避免页面永久卡住
    finishExecTask('failed', { error: data.message })
    disconnectWs()
  } else if (data.type === 'load_metrics') {
    appendChartPoint(data)
  } else if (data.type === 'load_done') {
    loadRunning.value = false
    loadReport.value = data
    disconnectWs()
    loadReports()
  }
}

// ── 项目操作 ──
const loadProjects = async () => {
  projects.value = await apiTestApi.listProjects(wsStore.currentId)
}

const selectProject = async (p) => {
  currentProject.value = p
  await loadCases()
  loadDatasets()   // CSV 徽标/绑定提示要能显示数据集名字，切项目时就把列表拉好
  loadReport.value = null
  execResults.value = []
  genProgress.value = 0
  execProgress.value = 0
  reports.value = []
  selectedUnitCases.value = []
  selectedLoadCases.value = []
  if (activeTab.value === 'reports') loadReports()
  // 切走再切回来：生成/执行可能还在后端跑，把进度接回来（上一项目的残留状态先清掉）
  genStage.value = ''
  genError.value = false
  resumeGenTask(p.id)
  executing.value = false
  execStage.value = ''
  resumeExecTask(p.id)
}

const showProjectDialog = async (p) => {
  editingProject.value = p
  // 立刻加载选项列表，确保回填的已选项能找到匹配的 option、正确渲染 label
  allCasesGrouped.value = await apiTestApi.listAllCasesGrouped(wsStore.currentId)
  if (p) {
    // 回填 setup_cases：优先用 allCasesGrouped 中的实时数据重建 label，
    // 避免旧存储中残留 "undefined" label 的问题
    const caseMap = {}
    for (const g of allCasesGrouped.value) {
      for (const c of g.cases) {
        caseMap[`${g.project_id}_${c.id}`] = { method: c.method, path: c.path, name: c.name }
      }
    }
    const setupCases = (p.setup_cases || [])
      .filter(sc => sc.case_id != null)   // 剔除没有 case_id 的脏数据
      .map(sc => {
        const key = `${sc.project_id}_${sc.case_id}`
        const live = caseMap[key]
        // live 优先重建 label；没找到则保留旧 label（若旧 label 含 undefined 则用 ID 兜底）
        const label = live
          ? `[${live.method}] ${live.path} - ${live.name}`
          : (sc.label && !sc.label.includes('undefined') ? sc.label : `用例#${sc.case_id}`)
        return { project_id: sc.project_id, case_id: sc.case_id, label, key }
      })
    Object.assign(projectForm, {
      name: p.name, base_url: p.base_url, description: p.description || '',
      auth_type: p.auth_type || 'none',
      auth_config: { token: '', key: 'X-API-Key', value: '', username: '', password: '', ...(p.auth_config || {}) },
      setup_cases: setupCases,
      auth_error_patterns: (p.auth_error_patterns || []).map(r => ({ ...r })),
      proxy_url: p.proxy_url || '',
      hosts_map: p.hosts_map || '',
      globalHeadersRows: Object.entries(p.global_headers || {}).map(([k, v]) => ({ key: k, value: v })),
      environments: (p.environments || []).map(e => ({ ...e })),
    })
  } else {
    Object.assign(projectForm, {
      name: '', base_url: '', description: '', auth_type: 'none',
      auth_config: { token: '', key: 'X-API-Key', value: '', username: '', password: '' },
      setup_cases: [],
      auth_error_patterns: [],
      proxy_url: '',
      hosts_map: '',
      globalHeadersRows: [],
      environments: [],
    })
  }
  projectDialogVisible.value = true
}

const saveProject = async () => {
  if (!projectForm.name || !projectForm.base_url) return ElMessage.warning('名称和Base URL必填')
  savingProject.value = true
  try {
    const payload = {
      name: projectForm.name, base_url: projectForm.base_url,
      description: projectForm.description, auth_type: projectForm.auth_type,
      auth_config: { ...projectForm.auth_config },
      setup_cases: projectForm.setup_cases
        .filter(sc => sc.case_id != null)   // 过滤掉没有 case_id 的脏数据
        .map(sc => ({
          project_id: sc.project_id, case_id: sc.case_id, label: sc.label,
        })),
      auth_error_patterns: projectForm.auth_error_patterns.filter(r => r.field && r.value),
      proxy_url: projectForm.proxy_url || '',
      hosts_map: projectForm.hosts_map || '',
      global_headers: Object.fromEntries(
        projectForm.globalHeadersRows.filter(r => r.key.trim()).map(r => [r.key.trim(), r.value])
      ),
      environments: projectForm.environments.filter(e => e.name.trim() && e.base_url.trim()),
      workspace_id: wsStore.currentId || null,
    }
    if (editingProject.value) {
      const updated = await apiTestApi.updateProject(editingProject.value.id, payload)
      const idx = projects.value.findIndex(p => p.id === updated.id)
      if (idx !== -1) projects.value[idx] = updated
      if (currentProject.value?.id === updated.id) currentProject.value = updated
      ElMessage.success('项目已更新')
    } else {
      const created = await apiTestApi.createProject(payload)
      projects.value.unshift(created)
      ElMessage.success('项目创建成功')
    }
    projectDialogVisible.value = false
  } catch (e) {
    const msg = e?.response?.data?.detail || e?.message || '保存失败'
    ElMessage.error('保存失败：' + msg)
  } finally {
    savingProject.value = false
  }
}

const deleteProject = async (p) => {
  await ElMessageBox.confirm(`确认删除项目「${p.name}」及其所有用例？`, '警告', { type: 'warning' })
  try {
    await apiTestApi.deleteProject(p.id)
    projects.value = projects.value.filter(x => x.id !== p.id)
    if (currentProject.value?.id === p.id) currentProject.value = null
    ElMessage.success('已删除')
  } catch (e) {
    ElMessage.error('删除失败：' + (e?.response?.data?.detail || e?.message || ''))
  }
}

// ── 用例操作 ──
// setupStatusText 已移至 ApiTest/resultFormat.js，与 CaseResultExpand 共用同一份
const setupAllOk = (list) => (list || []).every(s => s.status === 'passed' || s.status === 'skipped')

const setupTipText = (list) => (list || [])
  .map(s => `${setupStatusText(s.status)}：${s.label}${s.error ? `（${s.error}）` : ''}`)
  .join('\n')

const loadCases = async () => {
  if (!currentProject.value) return
  refreshing.value = true
  try {
    cases.value = await apiTestApi.listCases(currentProject.value.id)
  } finally {
    refreshing.value = false
  }
}

// 刷新：重拉用例列表，顺手把「生成完成」这种已经结束的过程态收掉。
// 进度面板只在生成中才有意义，跑完还挂在列表上方会白占半屏视线，
// 而用户点刷新想看的恰恰是用例表本身。生成中不能清：面板是靠
// generating 撑着的，清了进度会倒退成 0%，等于把实时监控打残。
const refreshCases = async () => {
  await loadCases()
  if (generating.value) return
  stopGenPoll()
  genProgress.value = 0
  genStage.value = ''
  genError.value = false
}

const toAssertionRows = (assertions) => {
  if (!assertions || !assertions.length) return [{ type: 'status_code', expected: 200, path: '', match_type: 'equals', max_ms: 3000 }]
  return assertions.map(a => ({
    type: a.type || 'status_code',
    expected: a.type === 'status_code' ? (Number(a.expected) || 200) : (a.expected !== undefined && a.expected !== null ? String(a.expected) : ''),
    path: a.path || '',
    match_type: a.match_type || 'equals',
    max_ms: a.max_ms || 3000,
  }))
}

const showCaseDialog = (c) => {
  editingCase.value = c
  if (c) {
    const bt = c.body_type || 'json'
    const formRows = (bt === 'form' && c.body && typeof c.body === 'object')
      ? Object.entries(c.body).map(([key, value]) => ({ key, value: String(value) }))
      : [{ key: '', value: '' }]
    const paramsRows = (c.params && typeof c.params === 'object' && Object.keys(c.params).length)
      ? Object.entries(c.params).map(([key, value]) => ({ key, value: String(value) }))
      : [{ key: '', value: '' }]
    const headersRows = (c.headers && typeof c.headers === 'object' && Object.keys(c.headers).length)
      ? Object.entries(c.headers).map(([key, value]) => ({ key, value: String(value) }))
      : [{ key: '', value: '' }]
    Object.assign(caseForm, {
      name: c.name, module: c.module, method: c.method, path: c.path, priority: c.priority,
      description: c.description || '',
      headersRows,
      paramsRows,
      bodyType: bt,
      bodyStr: (bt === 'json' && c.body) ? JSON.stringify(c.body, null, 2) : '',
      bodyRaw: c.body_raw || '',
      formRows,
      assertionRows: toAssertionRows(c.assertions),
      varExtractsRows: (c.var_extracts || []).map(ve => ({ name: ve.name || '', path: ve.path || '', scope: ve.scope || 'local' })),
      _prevBodyType: bt,
    })
    // 初始化草稿，保证任意类型切换后可恢复
    _bodyDraft.json = (bt === 'json' && c.body) ? JSON.stringify(c.body, null, 2) : ''
    _bodyDraft.raw  = c.body_raw || ''
    _bodyDraft.form = formRows.map(r => ({ ...r }))
  } else {
    Object.assign(caseForm, {
      name: '', module: '通用', method: 'GET', path: '/', priority: 'P1', description: '',
      headersRows: [{ key: '', value: '' }],
      paramsRows: [{ key: '', value: '' }],
      bodyType: 'json', bodyStr: '', bodyRaw: '',
      formRows: [{ key: '', value: '' }],
      assertionRows: [{ type: 'status_code', expected: 200, path: '', match_type: 'equals', max_ms: 3000 }],
      varExtractsRows: [],
      _prevBodyType: 'json',
    })
    _bodyDraft.json = ''; _bodyDraft.raw = ''; _bodyDraft.form = []
  }
  caseDialogVisible.value = true
  loadBuiltinFns()
}

// 复制：把整条用例去掉 id 后交给同一个弹窗，弹窗凭 id 为空走新建分支，
// 所以不会反过来覆盖掉原用例；前置/断言/变量提取等配置一并带过来
const duplicateCase = (row) => {
  editingCase.value = { ...row, id: null, name: `${row.name} 副本` }
  caseDialogVisible.value = true
  loadBuiltinFns()
}

// ── 用例手动排序：模块内上移/下移，保存时按分组平铺全量重编号 ──
// 执行序=勾选序=列表序，所以调完顺序后单测/压测的默认执行顺序也跟着变
const caseGroupOf = (row) => casesGrouped.value.find(g => g.module === (row.module || '通用'))
const canMoveCase = (row, dir) => {
  const children = caseGroupOf(row)?.children || []
  const i = children.findIndex(c => c.id === row.id)
  return i >= 0 && i + dir >= 0 && i + dir < children.length
}
const movingCaseOrder = ref(false)
const moveCase = async (row, dir) => {
  if (movingCaseOrder.value || !canMoveCase(row, dir)) return
  const groups = casesGrouped.value.map(g => ({ module: g.module, children: [...g.children] }))
  const children = groups.find(g => g.module === (row.module || '通用')).children
  const i = children.findIndex(c => c.id === row.id)
  ;[children[i], children[i + dir]] = [children[i + dir], children[i]]
  const ordered = groups.flatMap(g => g.children)
  movingCaseOrder.value = true
  try {
    await apiTestApi.reorderCases(currentProject.value.id, ordered.map(c => c.id))
    cases.value = ordered   // 复用同一批行对象，表格勾选状态不丢
    ElMessage.success('顺序已保存')
  } catch (e) {
    ElMessage.error('保存顺序失败：' + (e?.response?.data?.detail || e?.message || ''))
  } finally {
    movingCaseOrder.value = false
  }
}

// 每种 body 类型独立保存草稿，切换时不丢数据
const _bodyDraft = { json: '', raw: '', form: [] }

const onBodyTypeChange = (newType) => {
  // 切换前先把当前值存入草稿
  const prev = caseForm._prevBodyType || 'none'
  if (prev === 'json') _bodyDraft.json = caseForm.bodyStr
  else if (prev === 'raw') _bodyDraft.raw = caseForm.bodyRaw
  else if (prev === 'form') _bodyDraft.form = caseForm.formRows.map(r => ({ ...r }))

  // 切换后从草稿恢复
  if (newType === 'json') caseForm.bodyStr = _bodyDraft.json
  else if (newType === 'raw') caseForm.bodyRaw = _bodyDraft.raw
  else if (newType === 'form') caseForm.formRows = _bodyDraft.form.length ? _bodyDraft.form : [{ key: '', value: '' }]

  caseForm._prevBodyType = newType
}

const addFormRow = () => caseForm.formRows.push({ key: '', value: '' })
const removeFormRow = (i) => caseForm.formRows.splice(i, 1)
const addParamsRow = () => caseForm.paramsRows.push({ key: '', value: '' })
const removeParamsRow = (i) => caseForm.paramsRows.splice(i, 1)
const addHeadersRow = () => caseForm.headersRows.push({ key: '', value: '' })
const removeHeadersRow = (i) => caseForm.headersRows.splice(i, 1)
const addAssertionRow = () => caseForm.assertionRows.push({ type: 'status_code', expected: 200, path: '', match_type: 'equals', max_ms: 3000 })
const removeAssertionRow = (i) => caseForm.assertionRows.splice(i, 1)
const addVarExtractRow = () => caseForm.varExtractsRows.push({ name: '', path: '', scope: 'local' })
const removeVarExtractRow = (i) => caseForm.varExtractsRows.splice(i, 1)

// ── 全局变量池 ──
const gvarDialogVisible = ref(false)
const gvars = ref([])
const gvarForm = reactive({ visible: false, name: '', value: '', description: '' })

const showGvarDialog = async () => {
  gvarDialogVisible.value = true
  gvarForm.visible = false
  gvars.value = await gvarApi.list(wsStore.currentId)
}
const showAddGvar = () => {
  Object.assign(gvarForm, { visible: true, name: '', value: '', description: '' })
}
const createGvar = async () => {
  if (!gvarForm.name.trim()) return ElMessage.warning('变量名不能为空')
  try {
    const g = await gvarApi.create({ name: gvarForm.name.trim(), value: gvarForm.value, description: gvarForm.description }, wsStore.currentId)
    gvars.value.push(g)
    gvarForm.visible = false
    ElMessage.success(`全局变量 ${g.name} 创建成功`)
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || '创建失败')
  }
}
const startEditGvar = (row) => {
  row._editing = true
  row._editVal = row.value
}
const saveGvarInline = async (row) => {
  row._editing = false
  if (row._editVal === row.value) return
  try {
    const updated = await gvarApi.update(row.id, { value: row._editVal })
    row.value = updated.value
    row.updated_at = updated.updated_at
    ElMessage.success('已更新')
  } catch (e) {
    ElMessage.error('更新失败')
  }
}
const deleteGvar = async (row) => {
  try {
    await ElMessageBox.confirm(`确定删除全局变量 "${row.name}"？`, '确认', { type: 'warning' })
    await gvarApi.delete(row.id)
    gvars.value = gvars.value.filter(g => g.id !== row.id)
    ElMessage.success('已删除')
  } catch { /* 取消 */ }
}

// ── 脚本函数管理（已抽为 ScriptDialog 组件）──
const scriptDialogVisible = ref(false)
const scriptDialogRef = ref(null)

const showScriptDialog = async () => {
  scriptDialogVisible.value = true
  await nextTick()
  scriptDialogRef.value?.open()
}
// ── 内置函数 ──
const builtinFnList = ref([])
const loadBuiltinFns = async () => {
  if (builtinFnList.value.length) return
  // 内置函数与脚本函数独立加载，脚本函数失败不影响内置函数显示
  try {
    const builtin = await apiTestApi.listBuiltinFunctions()
    builtinFnList.value = [...builtin]
  } catch (e) { console.error('[loadBuiltinFns] 加载内置函数失败', e) }
  if (currentProject.value) {
    try {
      const custom = await scriptApi.list(currentProject.value.id)
      const customItems = custom.map(s => ({
        value: `{{${s.name}()}}`,
        desc: s.description || '自定义脚本',
        category: '自定义',
      }))
      builtinFnList.value = [...builtinFnList.value, ...customItems]
    } catch (e) { console.error('[loadBuiltinFns] 加载脚本函数失败', e) }
  }
}
const insertFn = (row, fnValue) => { row.value = (row.value || '') + fnValue }
const insertBodyFn = (fnValue) => { caseForm.bodyStr += fnValue }
const onAssertionTypeChange = (row) => {
  if (row.type === 'status_code') { row.expected = 200; row.path = ''; row.match_type = 'equals' }
  else if (row.type === 'json_path') { row.expected = ''; row.path = ''; row.match_type = 'equals' }
  else if (row.type === 'response_time') { row.max_ms = 3000; row.path = ''; row.match_type = 'equals' }
}
const onMatchTypeChange = (row) => {
  if (['exists', 'not_exists', 'not_empty'].includes(row.match_type)) {
    row.expected = ''
  } else if (row.match_type === 'type') {
    row.expected = 'string'
  } else {
    row.expected = ''
  }
}
const saveCase = async () => {
  if (!caseForm.name) return ElMessage.warning('用例名称必填')
  let body = null, body_raw = ''

  if (caseForm.bodyType === 'json') {
    try { if (caseForm.bodyStr.trim()) body = JSON.parse(caseForm.bodyStr) }
    catch { return ElMessage.error('请求体 JSON 格式有误') }
  } else if (caseForm.bodyType === 'form') {
    body = {}
    for (const row of caseForm.formRows) {
      if (row.key.trim()) body[row.key.trim()] = row.value
    }
    if (!Object.keys(body).length) body = null
  } else if (caseForm.bodyType === 'raw') {
    body_raw = caseForm.bodyRaw
  }

  const params = {}
  for (const row of caseForm.paramsRows) {
    if (row.key.trim()) params[row.key.trim()] = row.value
  }

  const headers = {}
  for (const row of caseForm.headersRows) {
    if (row.key.trim()) headers[row.key.trim()] = row.value
  }

  const assertions = caseForm.assertionRows.map(r => {
    if (r.type === 'status_code') return { type: 'status_code', expected: Number(r.expected) || 200 }
    if (r.type === 'json_path') return { type: 'json_path', path: r.path, match_type: r.match_type || 'equals', expected: ['exists', 'not_exists', 'not_empty'].includes(r.match_type) ? null : r.expected }
    if (r.type === 'response_time') return { type: 'response_time', max_ms: Number(r.max_ms) || 3000 }
    return null
  }).filter(Boolean)

  const payload = {
    project_id: currentProject.value.id,
    name: caseForm.name, module: caseForm.module,
    method: caseForm.method, path: caseForm.path, priority: caseForm.priority,
    description: caseForm.description || '',
    headers: Object.keys(headers).length ? headers : null,
    params: Object.keys(params).length ? params : null,
    body_type: caseForm.bodyType, body, body_raw, assertions,
    var_extracts: caseForm.varExtractsRows.filter(r => r.name.trim() && r.path.trim())
      .map(r => ({ name: r.name.trim(), path: r.path.trim(), scope: r.scope || 'local' })),
  }
  try {
    if (editingCase.value) {
      const updated = await apiTestApi.updateCase(editingCase.value.id, payload)
      const idx = cases.value.findIndex(c => c.id === updated.id)
      if (idx !== -1) cases.value[idx] = updated
      ElMessage.success('用例已更新')
    } else {
      const created = await apiTestApi.createCase(payload)
      cases.value.push(created)
      ElMessage.success('用例创建成功')
    }
    caseDialogVisible.value = false
  } catch (e) {
    ElMessage.error('保存失败：' + (e?.response?.data?.detail || e?.message || ''))
  }
}

const toggleCase = async (c) => {
  await apiTestApi.updateCase(c.id, { enabled: c.enabled })
}

// ── CaseFormDialog 桥接 ──
// 当前项目已有的模块列表（去重，供新建/编辑用例时选择）
const existingModules = computed(() => {
  const modules = cases.value.map(c => c.module).filter(Boolean)
  return [...new Set(modules)]
})

// 子组件 saved 事件：(result, isEdit) → 更新本地 cases 列表
const onCaseSaved = (result, isEdit) => {
  if (isEdit) {
    const idx = cases.value.findIndex(c => c.id === result.id)
    if (idx !== -1) cases.value[idx] = result
  } else {
    cases.value.push(result)
  }
}

// ── CodeAnalyzeDialog 桥接 ──
const handleSaveAnalyzeCases = async (autoCases) => {
  savingAnalyzeCases.value = true
  try {
    const res = await apiTestApi.saveAnalyzeCases(currentProject.value.id, { cases: autoCases })
    ElMessage.success(res.message || '保存成功')
    codeAnalyzeVisible.value = false
    await loadCases()
  } catch (e) {
    ElMessage.error('保存失败：' + (e?.response?.data?.detail || e?.message))
  } finally {
    savingAnalyzeCases.value = false
  }
}

const deleteCases = async (ids) => {
  const targetIds = ids || selectedCases.value.map(c => c.id)
  if (!targetIds.length) return
  await ElMessageBox.confirm(`确认删除 ${targetIds.length} 条用例？`, '警告', { type: 'warning' })
  try {
    await apiTestApi.deleteCases(targetIds)
    cases.value = cases.value.filter(c => !targetIds.includes(c.id))
    ElMessage.success('已删除')
  } catch (e) {
    ElMessage.error('删除失败：' + (e?.response?.data?.detail || e?.message || ''))
  }
}

// ── AI 生成 ──
const showGenDialog = () => {
  genSwagger.value = ''
  genDescription.value = ''
  genCode.value = ''
  genCurl.value = ''
  genDialogVisible.value = true
  loadGenSkills()
}

const startGenerate = async () => {
  const swagger_text = genTab.value === 'swagger' ? genSwagger.value : ''
  const description  = genTab.value === 'desc'    ? genDescription.value : ''
  const curl_text    = genTab.value === 'curl'    ? genCurl.value : ''
  const code         = genTab.value === 'code'    ? genCode.value : ''

  if (!swagger_text && !description && !code && !curl_text) return ElMessage.warning('请填写内容')

  generating.value = true
  genProgress.value = 0
  genError.value = false
  genStage.value = '准备生成...'
  const wsGenId = `api_gen_${currentProject.value.id}`
  // 先等 WebSocket 握手完成再发生成请求，避免结果消息早于连接建立而丢失
  const ok = await connectWs(wsGenId)
  if (!ok) {
    generating.value = false
    ElMessage.error('WebSocket 连接失败，无法接收生成进度')
    return
  }

  try {
    if (genTab.value === 'code') {
      await apiTestApi.generateFromCode(currentProject.value.id, {
        code: code,
        lang: genCodeLang.value,
      })
    } else {
      await apiTestApi.generateCases(currentProject.value.id, { swagger_text, description, curl_text })
    }
    genDialogVisible.value = false
  } catch (e) {
    const detail = e?.response?.data?.detail
    if (e?.response?.status === 409) {
      // 后端拒了重复提交：把界面接回正在跑的那个任务，而不是让人以为点了没反应
      disconnectWs()
      ElMessage.warning(detail || '已有生成任务在进行中')
      resumeGenTask(currentProject.value.id)
      return
    }
    generating.value = false
    disconnectWs()
    ElMessage.error('启动生成失败：' + (detail || e?.message || '启动失败'))
  }
}

// ── 单测执行 ──
const executeSelected = async () => {
  const ids = selectedUnitCases.value.map(c => c.id)
  executing.value = true
  execProgress.value = 0
  execResults.value = []
  // 先等 WebSocket 握手完成再发执行请求，避免执行结果早于连接建立而丢失
  const ok = await connectWs(`api_exec_${currentProject.value.id}`)
  if (!ok) {
    executing.value = false
    ElMessage.error('WebSocket 连接失败，无法接收执行进度')
    return
  }
  try {
    // 若选择了非默认环境，传入 env_base_url 覆盖项目 Base URL
    const envObj = selectedEnv.value
      ? (currentProject.value.environments || []).find(e => e.name === selectedEnv.value)
      : null
    const payload = { case_ids: ids }
    if (envObj?.base_url) payload.env_base_url = envObj.base_url
    // 绑了数据集才传行间并发：普通批量执行仍是批次共享变量的串行语义
    if (boundSelectedCases.value.length) payload.row_concurrency = rowConcurrency.value
    const res = await apiTestApi.executeCases(currentProject.value.id, payload)
    // 绑定了数据集时后端会带回「按行遍历 + 联动下游」的 hint，短显 2 秒即收，不挡进度面板
    if (res?.message && res.message !== '执行任务已启动') {
      ElMessage.success({ message: res.message, duration: 2000 })
    }
  } catch (e) {
    executing.value = false
    disconnectWs()
    ElMessage.error('启动执行失败：' + (e?.response?.data?.detail || e?.message || ''))
  }
}

const selectAllUnit = () => {
  unitTableRef.value?.toggleAllSelection()
}

const selectAllLoad = () => {
  loadTableRef.value?.toggleAllSelection()
}

const runCaseQuick = async (row, mode) => {
  activeTab.value = mode === 'unit' ? 'unit' : 'load'
  await nextTick()
  await nextTick()   // 等 tab 内表格渲染完毕
  if (mode === 'unit') {
    unitTableRef.value?.clearSelection()
    unitTableRef.value?.toggleRowSelection(row, true)
    ElMessage.success(`已跳转到单测执行并选中「${row.name}」`)
  } else {
    loadTableRef.value?.clearSelection()
    loadTableRef.value?.toggleRowSelection(row, true)
    ElMessage.success(`已跳转到压力测试并选中「${row.name}」`)
  }
}

// ── 压测 ──
const startLoad = async () => {
  if (!selectedLoadCases.value.length) return ElMessage.warning('请先选择要压测的接口')
  const ids = selectedLoadCases.value.map(c => c.id)
  loadRunning.value = true
  loadReport.value = null
  chartData.elapsed = []; chartData.tps = []; chartData.avg_ms = []
  chartData.p95_ms = []; chartData.error_rate = []
  initChart()
  // 先等 WebSocket 握手完成再发压测请求，避免结果消息早于连接建立而丢失
  const ok = await connectWs(`api_load_${currentProject.value.id}`)
  if (!ok) {
    loadRunning.value = false
    ElMessage.error('WebSocket 连接失败，无法接收压测进度')
    return
  }
  try {
    await apiTestApi.startLoad(currentProject.value.id, { ...loadConfig, case_ids: ids })
  } catch (e) {
    loadRunning.value = false
    disconnectWs()
    ElMessage.error('启动压测失败：' + (e?.response?.data?.detail || e?.message || ''))
  }
}

const stopLoad = async () => {
  await apiTestApi.stopLoad()
  loadRunning.value = false
  disconnectWs()
}

// ── 测试报告 ──
const loadReports = async () => {
  if (!currentProject.value) return
  reportsLoading.value = true
  try {
    reports.value = await apiTestApi.listReports(currentProject.value.id)
  } finally {
    reportsLoading.value = false
  }
}

const deleteReports = async (ids) => {
  const targetIds = ids || selectedReports.value.map(r => r.id)
  if (!targetIds.length) return
  await ElMessageBox.confirm(`确认删除 ${targetIds.length} 条报告？`, '警告', { type: 'warning' })
  try {
    if (targetIds.length === 1) {
      await apiTestApi.deleteReport(targetIds[0])
    } else {
      await apiTestApi.deleteReportsBatch(targetIds)
    }
    reports.value = reports.value.filter(r => !targetIds.includes(r.id))
    selectedReports.value = []
    ElMessage.success('已删除')
  } catch (e) {
    ElMessage.error('删除失败：' + (e?.response?.data?.detail || e?.message || ''))
  }
}

const showReportDetail = (r) => {
  selectedReport.value = r
  analysisResult.value = r.analysis || ''
  reportDetailVisible.value = true
}

const exportReportPdf = (reportId, projectName, createdAt) => {
  ElMessage.info('正在生成 PDF，请稍候...')
  // 用"项目名_日期"组合，确保文件名有意义且不重复
  const datePart = createdAt ? createdAt.slice(0, 10) : ''
  const base = (projectName || 'api_report').replace(/[/\\]/g, '_')
  const name = datePart ? `${base}_${datePart}` : base
  downloadPdf(`/api-test/reports/${reportId}/pdf`, `${name}.pdf`)
}

const runAnalysis = async () => {
  if (!selectedReport.value) return
  analysisLoading.value = true
  try {
    const res = await apiTestApi.analyzeReport(selectedReport.value.id)
    analysisResult.value = res.analysis || '暂无分析结果'
    // 同步回列表数据，下次打开详情直接显示
    const target = reports.value.find(r => r.id === selectedReport.value.id)
    if (target) target.analysis = analysisResult.value
    selectedReport.value.analysis = analysisResult.value
  } catch (e) {
    ElMessage.error('AI分析失败：' + (e?.response?.data?.detail || e?.message || ''))
  } finally {
    analysisLoading.value = false
  }
}

const passRate = (r) => {
  if (!r.total) return 0
  return ((r.passed / r.total) * 100).toFixed(1)
}

const passRateColor = (r) => {
  const rate = r.total ? r.passed / r.total : 1
  return rate >= 0.9 ? 'color:#67c23a' : rate >= 0.6 ? 'color:#e6a23c' : 'color:#f56c6c'
}

// 报告类型三态：单测 / 压测 / 数据驱动（旧实现把 data_driven 错标成压力测试）
const REPORT_TYPE_META = {
  unit: { short: '单测', label: '接口单测', tag: 'primary' },
  load: { short: '压测', label: '压力测试', tag: 'warning' },
  data_driven: { short: '数据驱动', label: '数据驱动执行', tag: 'success' },
}
const reportTypeShort = (t) => REPORT_TYPE_META[t]?.short || t || '—'
const reportTypeLabel = (t) => REPORT_TYPE_META[t]?.label || t || '—'
const reportTypeTag = (t) => REPORT_TYPE_META[t]?.tag || 'info'

// 断言类型中文标签（新增 header / response_size 后不能再在三元里堆）
const ASSERT_TYPE_LABEL = {
  status_code: '状态码', json_path: 'JSON Path', response_time: '响应时间',
  header: '响应头', response_size: '响应体大小',
}
const assertTypeLabel = (a) => ASSERT_TYPE_LABEL[a?.type] || a?.type || '—'

// 数据驱动每条结果都带 _csv_row，tooltip 回显这行结果是哪组数据跑出来的
const csvRowText = (row) => {
  const data = row?._csv_row
  if (!data) return '—'
  const pairs = Object.entries(data).map(([k, v]) => `${k}=${cellText(v)}`)
  return pairs.length ? pairs.join('   ') : '(空数据行)'
}

// 参数↔结果对照：按 数据集+row_index 分组（首次出现序 = 执行序），组内 results 保持执行顺序；
// 数据驱动报告与绑定了数据集的单测报告都适用，未绑定用例的普通结果不进对照表
const csvRowGroups = computed(() => {
  const r = selectedReport.value
  if (!r || !(r.details || []).length) return []
  const groups = []
  const byRow = new Map()
  for (const d of r.details) {
    if (!d.row_index) continue
    const key = `${d.dataset_id ?? ''}_${d.row_index}`
    let g = byRow.get(key)
    if (!g) {
      g = { row_index: d.row_index, dataset_id: d.dataset_id ?? null, params: d._csv_row || {}, results: [] }
      byRow.set(key, g)
      groups.push(g)
    }
    g.results.push(d)
  }
  return groups
})
const reportHasCsvRows = computed(() => (selectedReport.value?.details || []).some(d => d.row_index))
const csvParamColumns = computed(() => selectedReport.value?.summary?.columns || [])
const varsText = (vars) => {
  const pairs = Object.entries(vars || {}).map(([k, v]) => `${k}=${cellText(v)}`)
  return pairs.length ? pairs.join('、') : '—'
}

// 长文本截断：响应预览/变量值可能是大段 JSON，表格里只放截断文本，点击弹窗看全量
const cmpClip = (v, n = 120) => {
  const s = typeof v === 'object' ? JSON.stringify(v) : String(v ?? '')
  return s.length > n ? s.slice(0, n) + '…' : s
}
// 弹窗里尝试把字符串化 JSON 格式化，可读性更好
const cmpPretty = (v) => {
  const s = typeof v === 'object' ? JSON.stringify(v, null, 2) : String(v ?? '')
  try { return JSON.stringify(JSON.parse(s), null, 2) } catch { return s }
}
// 本行变量：按执行顺序聚合该行各步 extracted_vars（后覆盖前，与行内接力语义一致）
const cmpRowVars = (g) => g.results.reduce((m, r) => Object.assign(m, r.extracted_vars || {}), {})
const cmpPreviewVisible = ref(false)
const cmpPreviewTitle = ref('')
const cmpPreviewText = ref('')
const openCmpPreview = (title, text) => {
  cmpPreviewTitle.value = title || '响应预览'
  cmpPreviewText.value = text || ''
  cmpPreviewVisible.value = true
}
const copyCmpPreview = () => {
  navigator.clipboard.writeText(cmpPreviewText.value || '')
    .then(() => ElMessage.success('已复制'))
    .catch(() => ElMessage.error('复制失败'))
}

const formatTime = (iso) => {
  if (!iso) return ''
  // 后端存 UTC，加 Z 让浏览器当 UTC 解析后转本地时间
  const d = new Date(iso.includes('Z') ? iso : iso + 'Z')
  const pad = n => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

// 响应预览格式化 / curl 复制等已移至 ApiTest/resultFormat.js 与 ApiTest/CaseResultExpand.vue

// ── ECharts ──
const initChart = async () => {
  await nextTick()
  if (!chartRef.value) return
  const echarts = (await import('echarts')).default || (await import('echarts'))
  chart = echarts.init(chartRef.value)
  chart.setOption({
    tooltip: { trigger: 'axis' },
    legend: { data: ['TPS', '平均延迟(ms)', 'P95(ms)', '错误率(%)'] },
    xAxis: { type: 'category', data: chartData.elapsed, name: '时间(s)' },
    yAxis: [
      { type: 'value', name: 'TPS/延迟(ms)' },
      { type: 'value', name: '错误率(%)', max: 100 },
    ],
    series: [
      { name: 'TPS', type: 'line', data: chartData.tps, smooth: true },
      { name: '平均延迟(ms)', type: 'line', data: chartData.avg_ms, smooth: true },
      { name: 'P95(ms)', type: 'line', data: chartData.p95_ms, smooth: true },
      { name: '错误率(%)', type: 'line', data: chartData.error_rate, yAxisIndex: 1, smooth: true },
    ],
  })
}

const appendChartPoint = (m) => {
  chartData.elapsed.push(m.elapsed)
  chartData.tps.push(m.tps)
  chartData.avg_ms.push(m.avg_ms)
  chartData.p95_ms.push(m.p95_ms)
  chartData.error_rate.push(m.error_rate)
  if (!chart) return
  chart.setOption({
    xAxis: { data: chartData.elapsed },
    series: [
      { data: chartData.tps },
      { data: chartData.avg_ms },
      { data: chartData.p95_ms },
      { data: chartData.error_rate },
    ],
  })
}

// ── 工具函数 ──
const methodColor = (m) => {
  const map = { GET: '', POST: 'success', PUT: 'warning', DELETE: 'danger', PATCH: 'info' }
  return map[m] || ''
}

watch(() => wsStore.currentId, async () => {
  projects.value = await apiTestApi.listProjects(wsStore.currentId)
})
onMounted(loadProjects)

watch(activeTab, (tab) => {
  if (tab === 'reports') loadReports()
})
</script>

<style scoped>
.api-test {
  display: flex;
  height: 100%;
  gap: 12px;
  overflow: hidden;
}

.project-panel {
  width: 220px;
  flex-shrink: 0;
  background: #fff;
  border-radius: 8px;
  padding: 12px;
  overflow-y: auto;
  box-shadow: 0 1px 4px rgba(0,0,0,.06);
}

.panel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-weight: 600;
  margin-bottom: 12px;
  font-size: 14px;
}

.project-item {
  padding: 8px 10px;
  border-radius: 6px;
  cursor: pointer;
  margin-bottom: 4px;
  transition: background .15s;
  position: relative;
}

.project-item:hover { background: #f5f7fa; }
.project-item.active { background: #ecf5ff; }

.project-name { font-size: 13px; font-weight: 500; color: #333; }
.project-url { font-size: 11px; color: #999; margin-top: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.project-actions {
  display: none;
  position: absolute;
  right: 6px;
  top: 50%;
  transform: translateY(-50%);
  gap: 2px;
  align-items: center;
  background: rgba(255,255,255,.9);
  border-radius: 4px;
  padding: 1px 2px;
}
.project-item:hover .project-actions { display: flex; }

.content-panel {
  flex: 1;
  min-width: 0;
  background: #fff;
  border-radius: 8px;
  padding: 16px;
  box-shadow: 0 1px 4px rgba(0,0,0,.06);
  overflow-y: auto;
}

.content-panel.empty-hint {
  display: flex;
  align-items: center;
  justify-content: center;
}

.content-tabs { }

.toolbar { display: flex; gap: 8px; margin-bottom: 12px; flex-wrap: wrap; }

.group-select-link {
  font-size: 11px;
  color: #409eff;
  cursor: pointer;
  padding: 1px 6px;
  border-radius: 3px;
  transition: background .15s;
  user-select: none;
  vertical-align: middle;
}
.group-select-link:hover { background: #ecf5ff; }

/* 对照模块：本行变量汇总（点击 tag 弹窗看完整值） */
.cmp-rowvars { margin-top: 8px; display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
.cmp-rowvars-label { font-size: 12px; color: #909399; }
.cmp-var-tag { cursor: pointer; margin-right: 4px; }
.cmp-assert-line { line-height: 1.7; word-break: break-all; font-size: 12px; }
.cmp-assert-line.as-ok { color: #389e0d; }
.cmp-assert-line.as-bad { color: #cf1322; }

/* 对照预览弹窗代码块（与 CaseResultExpand 同款暗色高亮） */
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

/* ── 接口组行背景 ── */
:deep(.case-group-row) { cursor: pointer; }
:deep(.case-group-row > td) {
  background: linear-gradient(90deg, #edf3ff 0%, #f3f7ff 100%) !important;
  border-bottom: 1px solid #c7d9ff !important;
}
:deep(.el-table__body tr.case-group-row:hover > td) {
  background: linear-gradient(90deg, #deeaff 0%, #e8f0ff 100%) !important;
}
:deep(.case-group-row > td:first-child) {
  border-left: 3px solid #409eff;
  padding-left: 12px;
}

/* ── 组行内容 ── */
.group-cell {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 2px 0;
}
.group-cell-header {
  display: flex;
  align-items: center;
  gap: 6px;
}
.group-cell-path {
  font-size: 14px;
  font-weight: 700;
  color: #1a56db;
  font-family: 'SFMono-Regular', Consolas, 'Courier New', monospace;
  letter-spacing: 0.3px;
}

/* ── 展开收起箭头图标 ── */
.group-expand-icon {
  font-size: 13px;
  color: #909399;
  flex-shrink: 0;
  transition: transform 0.2s ease;
  transform: rotate(0deg);
}
.group-expand-icon.expanded {
  transform: rotate(90deg);
  color: #409eff;
}

/* 描述字段 — 底线风格 */
.group-desc-field {
  max-width: 480px;
}
.group-desc-field :deep(.el-input__wrapper) {
  background: transparent;
  box-shadow: none;
  border-radius: 0;
  padding: 0 2px;
  border-bottom: 1px dashed #93b4ff;
  transition: border-color .2s;
}
.group-desc-field :deep(.el-input__wrapper:hover),
.group-desc-field :deep(.el-input__wrapper.is-focus) {
  box-shadow: none;
  border-bottom-color: #409eff;
}
.group-desc-field :deep(.el-input__inner) {
  font-size: 13px;
  color: #1e3a8a;
  font-weight: 500;
  height: 24px;
  line-height: 24px;
}
.group-desc-field :deep(input::placeholder) {
  color: #9db4e8;
  font-weight: 400;
  font-size: 12px;
  font-style: italic;
}

/* ── 子用例行 ── */
.case-cell {
  display: flex;
  align-items: center;
  gap: 7px;
}
.method-tag {
  flex-shrink: 0;
  min-width: 50px;
  text-align: center;
  font-weight: 600;
  font-size: 11px;
}
.case-name {
  color: #374151;
  font-size: 13px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.table-action-btns {
  display: flex;
  gap: 6px;
  justify-content: center;
  align-items: center;
}

/* 全选/清空 行内操作链接 */
.select-actions { display: flex; align-items: center; gap: 4px; }

.select-action-link {
  font-size: 12px;
  color: #409eff;
  cursor: pointer;
  padding: 1px 5px;
  border-radius: 3px;
  transition: background .15s, color .15s;
  user-select: none;
}
.select-action-link:hover { background: #ecf5ff; }
.select-action-link.muted { color: #909399; }
.select-action-link.muted:hover { background: #f5f5f5; color: #606266; }

.select-action-sep { color: #ddd; font-size: 12px; }

.progress-card { margin-bottom: 10px; }
.progress-label { font-size: 13px; color: #666; margin-bottom: 6px; }

/* ── AI 生成对话框：方法论技能条 ── */
.gen-skill-bar {
  margin-top: 12px;
  padding: 10px 12px;
  background: #f7f9fc;
  border: 1px solid #e4e9f2;
  border-radius: 8px;
}
.gsb-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 600;
  color: #374151;
  margin-bottom: 8px;
}
.gsb-hint {
  width: 14px;
  height: 14px;
  line-height: 13px;
  text-align: center;
  border-radius: 50%;
  border: 1px solid #c0c4cc;
  color: #909399;
  font-size: 10px;
  cursor: help;
}
.gsb-items { display: flex; flex-direction: column; gap: 6px; }
.gsb-item { display: flex; align-items: flex-start; gap: 8px; }
.gsb-text {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
  color: #909399;
  line-height: 1.6;
}
.gsb-name { font-weight: 600; color: #303133; }
.gsb-desc { color: #606266; }
.gsb-warn { color: #e6a23c; display: inline-flex; align-items: center; gap: 3px; }

/* ── AI 生成进度卡片 ── */
.gen-progress-wrap {
  background: #fff;
  border: 1px solid #e4e9f2;
  border-radius: 10px;
  padding: 16px 20px 14px;
  margin-top: 12px;
  box-shadow: 0 2px 10px rgba(64,158,255,.08);
}
.gen-progress-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}
.gen-pct-badge {
  font-size: 24px;
  font-weight: 700;
  color: #409eff;
  font-variant-numeric: tabular-nums;
  line-height: 1;
}
.gen-stage-text {
  font-size: 12px;
  color: #666;
  margin: 6px 0 14px;
  display: flex;
  align-items: center;
  gap: 6px;
}
.gen-stage-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
  background: #409eff;
  transition: background .3s;
}
.gen-stage-dot.done { background: #52c41a; }
.gen-stage-dot.error { background: #f56c6c; }
.gen-stage-dot.pulsing { animation: genPulse 1.2s ease-in-out infinite; }
@keyframes genPulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50%       { opacity: .45; transform: scale(.75); }
}

/* 步骤行 */
.gen-steps-row {
  display: flex;
  align-items: flex-start;
  gap: 0;
}
.gen-step-item {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 5px;
  flex-shrink: 0;
}
.gstep-dot {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-weight: 600;
  transition: background .25s, color .25s;
}
.gstep-done .gstep-dot    { background: #52c41a; color: #fff; }
.gstep-active .gstep-dot  { background: #409eff; color: #fff; box-shadow: 0 0 0 3px #cce5ff; }
.gstep-pending .gstep-dot { background: #f0f2f5; color: #c0c4cc; }
.gstep-label {
  font-size: 11px;
  white-space: nowrap;
  color: #bbb;
  transition: color .25s;
}
.gstep-done .gstep-label   { color: #52c41a; }
.gstep-active .gstep-label { color: #409eff; font-weight: 600; }
.gstep-connector {
  flex: 1;
  height: 2px;
  background: #eee;
  margin: 11px 3px 0;
  border-radius: 1px;
  transition: background .4s;
  min-width: 16px;
}
.gstep-connector.connector-done { background: #52c41a; }

.result-card { margin-top: 16px; }

.load-config-card { margin-bottom: 12px; }
.load-summary-card { }
.case-select-card { }

/* ── 单测 / 压测通用：接口选择面板 ── */
.exec-select-panel {
  background: #fff;
  border: 1px solid #ebeef5;
  border-radius: 8px;
  overflow: hidden;
  box-shadow: 0 1px 4px rgba(0,0,0,.05);
}
.exec-select-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 10px 14px;
  border-bottom: 1px solid #f0f2f5;
  background: #fafbfc;
}
.exec-select-title {
  display: flex;
  align-items: center;
  font-size: 13px;
  font-weight: 600;
  color: #374151;
}
.exec-btn-wrap {
  padding: 12px;
  border-top: 1px solid #f0f2f5;
}

/* unit-group 行内样式 */
.unit-group-path {
  display: flex;
  align-items: center;
  gap: 5px;
  font-weight: 600;
  color: #303133;
  font-size: 12px;
  font-family: 'SFMono-Regular', Consolas, monospace;
}
.unit-group-desc {
  color: #909399;
  font-size: 11px;
  margin-top: 2px;
  line-height: 1.3;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* ── 单测执行进度条 ── */
.unit-progress-panel {
  background: #fff;
  border: 1px solid #e4e9f2;
  border-radius: 8px;
  padding: 12px 16px 10px;
  margin-bottom: 12px;
  box-shadow: 0 1px 6px rgba(64,158,255,.06);
}
.unit-progress-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}
.unit-progress-title {
  font-size: 13px;
  font-weight: 600;
  color: #374151;
}
.unit-pct {
  font-size: 20px;
  font-weight: 700;
  color: #409eff;
  font-variant-numeric: tabular-nums;
  transition: color .3s;
}
.unit-stage-text {
  font-size: 12px;
  color: #909399;
  margin-top: 4px;
}

/* ── 单测统计数字行 ── */
.unit-stat-row {
  display: flex;
  gap: 10px;
  margin-bottom: 12px;
}
.unit-stat-card {
  flex: 1;
  background: #fff;
  border: 1px solid #ebeef5;
  border-radius: 8px;
  padding: 12px 8px 10px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 3px;
  box-shadow: 0 1px 4px rgba(0,0,0,.04);
}
.stat-num {
  font-size: 24px;
  font-weight: 700;
  line-height: 1;
  font-variant-numeric: tabular-nums;
}
.stat-label {
  font-size: 12px;
  color: #909399;
}
.stat-total .stat-num  { color: #303133; }
.stat-passed .stat-num { color: #52c41a; }
.stat-failed .stat-num { color: #f56c6c; }

/* ── 单测结果表 ── */
.unit-result-wrap {
  border: 1px solid #ebeef5;
  border-radius: 8px;
  overflow: hidden;
}
:deep(.result-pass-row > td:first-child) { border-left: 3px solid #52c41a; }
:deep(.result-fail-row > td:first-child) { border-left: 3px solid #f56c6c; }
.result-error-text { color: #f56c6c; font-size: 12px; }
.result-ok-text    { color: #c0c4cc; font-size: 12px; }

/* ── 压测：配置面板 ── */
.load-config-panel {
  background: #fff;
  border: 1px solid #ebeef5;
  border-radius: 8px;
  padding: 10px 14px;
  box-shadow: 0 1px 4px rgba(0,0,0,.05);
}
.load-config-header {
  font-size: 13px;
  font-weight: 600;
  color: #374151;
  margin-bottom: 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid #f0f2f5;
}
/* 横排参数布局 */
.load-config-inline {
  display: flex;
  align-items: center;
  gap: 20px;
  flex-wrap: wrap;
}
.load-config-item-inline {
  display: flex;
  align-items: center;
  gap: 8px;
}
.load-config-label-inline {
  font-size: 12px;
  color: #606266;
  font-weight: 500;
  white-space: nowrap;
}
.load-config-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  margin-bottom: 14px;
}
.load-config-item {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.load-config-label {
  font-size: 12px;
  color: #606266;
  font-weight: 500;
}
.load-action-row {
  display: flex;
  gap: 8px;
}
/* 压测接口列表：撑满左列高度 */
.load-case-panel {
  display: flex;
  flex-direction: column;
}

/* ── 压测汇总结果面板 ── */
.load-report-panel {
  background: #fff;
  border: 1px solid #ebeef5;
  border-radius: 8px;
  padding: 14px;
  margin-top: 12px;
  box-shadow: 0 1px 4px rgba(0,0,0,.05);
}
.load-report-header {
  font-size: 13px;
  font-weight: 600;
  color: #374151;
  margin-bottom: 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid #f0f2f5;
}
.load-report-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
}
.load-report-item {
  background: #f8fafc;
  border-radius: 6px;
  padding: 10px 8px 8px;
  text-align: center;
  border: 1px solid #eef0f3;
  transition: background .2s;
}
.load-report-item.lri-good { background: #f0fff4; border-color: #b7ebce; }
.load-report-item.lri-bad  { background: #fff2f0; border-color: #ffb8b8; }
.load-report-val {
  font-size: 18px;
  font-weight: 700;
  color: #303133;
  font-variant-numeric: tabular-nums;
  line-height: 1.2;
}
.load-report-key {
  font-size: 11px;
  color: #909399;
  margin-top: 3px;
}
.lrv-unit { font-size: 11px; font-weight: 400; }
.lri-good .load-report-val { color: #52c41a; }
.lri-bad  .load-report-val { color: #f56c6c; }

/* ── 压测：右侧图表面板 ── */
.chart-panel {
  background: #fff;
  border: 1px solid #ebeef5;
  border-radius: 8px;
  padding: 14px 16px;
  box-shadow: 0 1px 4px rgba(0,0,0,.05);
  height: 100%;
}
.chart-panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 14px;
  flex-wrap: wrap;
  gap: 8px;
}
.chart-panel-title {
  font-size: 13px;
  font-weight: 600;
  color: #374151;
}
.chart-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 360px;
}

/* LIVE metrics chips */
.live-metrics-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.live-badge {
  font-size: 10px;
  font-weight: 700;
  color: #fff;
  background: #f56c6c;
  border-radius: 3px;
  padding: 1px 5px;
  letter-spacing: .5px;
  animation: livePulse 1.5s ease-in-out infinite;
}
@keyframes livePulse {
  0%, 100% { opacity: 1; }
  50%       { opacity: .55; }
}
.live-chip {
  display: flex;
  align-items: center;
  gap: 4px;
  background: #f0f7ff;
  border: 1px solid #c6deff;
  border-radius: 5px;
  padding: 3px 8px;
}
.live-chip-err {
  background: #fff2f0;
  border-color: #ffccc7;
}
.live-chip-label {
  font-size: 11px;
  color: #909399;
}
.live-chip-val {
  font-size: 13px;
  font-weight: 700;
  color: #1a56db;
  font-variant-numeric: tabular-nums;
}
.live-chip-err .live-chip-val { color: #f56c6c; }

.analysis-result {
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 20px 24px;
  max-height: 520px;
  overflow-y: auto;
  box-shadow: 0 1px 4px rgba(0,0,0,.04);
}

.analysis-result :deep(.analysis-markdown) {
  font-size: 13.5px;
  line-height: 1.9;
  color: #374151;
}

.analysis-result :deep(h1),
.analysis-result :deep(h2),
.analysis-result :deep(h3),
.analysis-result :deep(h4) {
  font-weight: 600;
  color: #111827;
  line-height: 1.4;
}

.analysis-result :deep(h2) {
  font-size: 15px;
  margin: 20px 0 10px;
  padding: 8px 12px;
  background: linear-gradient(90deg, #eff6ff, transparent);
  border-left: 3px solid #3b82f6;
  border-radius: 0 6px 6px 0;
}

.analysis-result :deep(h3) {
  font-size: 13.5px;
  margin: 14px 0 6px;
  color: #1d4ed8;
}

.analysis-result :deep(h4) { font-size: 13px; margin: 10px 0 4px; }

.analysis-result :deep(p) {
  margin: 6px 0;
  color: #4b5563;
}

.analysis-result :deep(ul),
.analysis-result :deep(ol) {
  padding-left: 20px;
  margin: 4px 0 10px;
}

.analysis-result :deep(li) {
  margin: 5px 0;
  color: #4b5563;
  line-height: 1.7;
}

.analysis-result :deep(li::marker) {
  color: #3b82f6;
}

.analysis-result :deep(strong),
.analysis-result :deep(b) {
  font-weight: 600;
  color: #111827;
}

.analysis-result :deep(em) {
  color: #6366f1;
  font-style: normal;
}

.analysis-result :deep(code) {
  background: #f1f5f9;
  color: #dc2626;
  padding: 2px 6px;
  border-radius: 4px;
  font-family: 'SFMono-Regular', Consolas, monospace;
  font-size: 12px;
}

.analysis-result :deep(pre) {
  background: #1e293b;
  color: #e2e8f0;
  padding: 14px 18px;
  border-radius: 8px;
  overflow-x: auto;
  margin: 10px 0;
}

.analysis-result :deep(pre code) {
  background: none;
  color: inherit;
  padding: 0;
  font-size: 12px;
}

.analysis-result :deep(blockquote) {
  border-left: 3px solid #6366f1;
  padding: 8px 14px;
  margin: 10px 0;
  background: #f5f3ff;
  border-radius: 0 6px 6px 0;
  color: #4b5563;
}

.analysis-result :deep(hr) {
  border: none;
  border-top: 1px solid #f1f5f9;
  margin: 14px 0;
}

.analysis-result :deep(table) {
  width: 100%;
  border-collapse: collapse;
  margin: 10px 0;
  font-size: 12.5px;
}

.analysis-result :deep(th) {
  background: #f8fafc;
  font-weight: 600;
  padding: 7px 12px;
  border: 1px solid #e2e8f0;
  text-align: left;
  color: #374151;
}

.analysis-result :deep(td) {
  padding: 6px 12px;
  border: 1px solid #e2e8f0;
  color: #4b5563;
}

.analysis-result :deep(tr:nth-child(even) td) {
  background: #f8fafc;
}

/* 断言结果 / 响应内容代码块的样式已随展开明细迁至 ApiTest/CaseResultExpand.vue（scoped） */

/* ── 压测报告接口详情 ── */
.report-section-title {
  font-size: 13px; font-weight: 600; color: #303133;
  margin-bottom: 8px; padding-bottom: 6px;
  border-bottom: 1px solid #ebeef5;
}
.load-cases-wrap { margin-bottom: 4px; }
.load-cases-wrap :deep(.el-collapse-item__header) {
  height: 42px; padding: 0 12px; background: #fafafa;
}
.load-cases-wrap :deep(.el-collapse-item__wrap) {
  background: #fff; border-top: 1px solid #ebeef5;
}
.load-case-detail { padding: 12px 16px; }
.lcd-desc { font-size: 12px; color: #909399; margin-bottom: 10px; }
.lcd-grid { display: flex; flex-wrap: wrap; gap: 12px; }
.lcd-block { min-width: 200px; flex: 1; }
.lcd-block-full { flex: 0 0 100%; }
.lcd-block-title {
  font-size: 11px; font-weight: 600; color: #606266;
  margin-bottom: 5px; text-transform: uppercase; letter-spacing: .5px;
}
.lcd-kv { display: flex; align-items: baseline; gap: 4px; margin-bottom: 3px; font-size: 12px; }
.lcd-k { background: #f0f2f5; padding: 1px 5px; border-radius: 3px; color: #4b5563; }
.lcd-path { max-width: 180px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; display: inline-block; vertical-align: middle; cursor: default; }
.lcd-eq { color: #909399; flex-shrink: 0; }
.lcd-v { background: #f0f9eb; padding: 1px 5px; border-radius: 3px; color: #389e0d; word-break: break-all; }
.lcd-code {
  background: #1e1e2e; color: #cdd6f4; padding: 8px 12px;
  border-radius: 6px; font-size: 12px; font-family: monospace;
  white-space: pre-wrap; word-break: break-all; margin: 0; max-height: 160px; overflow-y: auto;
}
.lcd-assertion { display: flex; align-items: center; gap: 6px; margin-bottom: 4px; font-size: 12px; }
.lcd-empty { font-size: 12px; color: #bbb; padding: 8px 0; }

.load-config-summary {
  display: flex; gap: 16px; flex-wrap: wrap;
  background: #f7f9fc; border-radius: 8px; padding: 10px 16px; margin-bottom: 4px;
}
.lcs-item { display: flex; flex-direction: column; gap: 2px; }
.lcs-label { font-size: 11px; color: #909399; }
.lcs-value { font-size: 16px; font-weight: 600; color: #303133; }

/* ── 代码可行性分析样式 ── */
.analyze-summary-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 16px;
  border-radius: 8px;
  margin-bottom: 16px;
  font-size: 14px;
  font-weight: 600;
}
.analyze-summary-bar.risk-high   { background: #fef0f0; border: 1px solid #fbc4c4; color: #f56c6c; }
.analyze-summary-bar.risk-medium { background: #fdf6ec; border: 1px solid #f5dab1; color: #e6a23c; }
.analyze-summary-bar.risk-low    { background: #f0f9eb; border: 1px solid #b3e19d; color: #67c23a; }
.analyze-risk-label  { font-weight: 700; flex-shrink: 0; }
.analyze-summary-text { font-weight: 400; font-size: 13px; flex: 1; }

.analyze-items { max-height: 400px; overflow-y: auto; }

.analyze-type-header {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  background: #f5f7fa;
  border-radius: 6px;
  margin: 12px 0 6px;
  font-size: 13px;
  font-weight: 600;
  color: #303133;
}
.type-icon { font-size: 16px; }

.analyze-item {
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  padding: 10px 14px;
  margin-bottom: 8px;
  background: #fff;
}
.analyze-item.severity-high   { border-left: 4px solid #f56c6c; }
.analyze-item.severity-medium { border-left: 4px solid #e6a23c; }
.analyze-item.severity-low    { border-left: 4px solid #909399; }

.analyze-item-title {
  display: flex;
  align-items: center;
  margin-bottom: 8px;
}
.analyze-item-body { display: flex; flex-direction: column; gap: 5px; }

.analyze-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  font-size: 12px;
  line-height: 1.6;
}
.analyze-row-label {
  flex-shrink: 0;
  width: 52px;
  color: #909399;
  font-size: 11px;
  padding-top: 1px;
}
.analyze-row-val { color: #303133; flex: 1; }</style>
