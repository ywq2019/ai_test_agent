<template>
  <div class="ai-cases-page">
    <WorkspaceRequired v-if="auth.role !== 'admin' && !wsStore.currentId" />
    <template v-else>

    <!-- 统计栏 -->
    <div class="stats-bar">
      <div class="stat-card" v-for="s in stats" :key="s.label" :style="{ background: s.bg }">
        <div class="stat-icon"><el-icon :size="28"><component :is="s.icon" /></el-icon></div>
        <div class="stat-body">
          <div class="stat-num">{{ s.value }}</div>
          <div class="stat-label">{{ s.label }}</div>
        </div>
      </div>
    </div>

    <el-row :gutter="20">
      <!-- 左侧：生成历史列表 -->
      <el-col :span="8">
        <el-card shadow="hover" class="list-card">
          <template #header>
            <div class="card-header">
              <span>生成历史</span>
              <el-button type="primary" size="small" @click="openGenDialog">
                <el-icon><MagicStick /></el-icon>
                新建生成
              </el-button>
            </div>
          </template>
          <div v-if="records.length === 0" class="empty-box">
            <el-empty description="暂无生成记录，点击「新建生成」开始" />
          </div>
          <div v-else class="record-list">
            <div
              v-for="r in records"
              :key="r.id"
              class="record-item"
              :class="{ active: current && current.id === r.id }"
              @click="selectRecord(r)"
            >
              <div class="record-header">
                <span class="record-name">{{ r.task_name }}</span>
                <div class="record-actions">
                  <el-tooltip content="文档变更·增量更新" placement="top">
                    <el-button
                      size="small"
                      type="warning"
                      link
                      @click.stop="openDiffDialog(r)"
                    >
                      <el-icon><Refresh /></el-icon>
                    </el-button>
                  </el-tooltip>
                  <el-button size="small" type="danger" link @click.stop="deleteRecord(r)">
                    <el-icon><Delete /></el-icon>
                  </el-button>
                </div>
              </div>
              <div class="record-meta">
                <el-tag size="small" type="success" v-if="r.has_md">MD</el-tag>
                <el-tag size="small" type="warning" v-if="r.has_xmind">XMind</el-tag>
                <el-tag size="small" type="success" effect="plain" v-if="r.has_xlsx">Excel</el-tag>
                <el-tag size="small" type="info" v-if="r.parent_id">增量更新</el-tag>
                <el-tag size="small" effect="plain" type="danger" v-if="r.record_status === 'deprecated'">已废弃</el-tag>
                <el-tag size="small" type="primary" effect="plain" v-if="r.gen_status === 'generating'">
                  <el-icon class="is-loading"><Loading /></el-icon> 生成中...
                </el-tag>
                <el-tag size="small" type="warning" effect="plain" v-if="r.gen_status === 'cancelling'">
                  <el-icon class="is-loading"><Loading /></el-icon> 取消中...
                </el-tag>
                <el-tag size="small" type="danger" effect="plain" v-if="r.gen_status === 'failed'">生成失败</el-tag>
                <el-tag size="small" type="info" effect="plain" v-if="r.gen_status === 'cancelled'">已取消</el-tag>
                <span class="record-count">{{ r.case_count }} {{ r.gen_mode === 'points' ? '个测试点' : '条用例' }}</span>
                <span class="record-date">{{ formatDate(r.created_at) }}</span>
              </div>
            </div>
          </div>
        </el-card>
      </el-col>

      <!-- 右侧：用例预览 -->
      <el-col :span="16">
        <el-card v-if="current" shadow="hover">
          <template #header>
            <div class="detail-header">
              <!-- 第一行：标题 + 版本标签 -->
              <div class="detail-title">
                <el-icon color="#409eff" :size="18"><MagicStick /></el-icon>
                <span class="detail-task-name">{{ current.task_name }}</span>
                <el-tag size="small" type="primary" effect="plain">{{ current.case_count }} {{ current.gen_mode === 'points' ? '个测试点' : '条用例' }}</el-tag>
                <el-tag v-if="current.gen_mode === 'points'" size="small" type="success" effect="plain">测试点</el-tag>
                <el-tag v-if="current.parent_id" size="small" type="warning" effect="plain">增量更新版本</el-tag>
              </div>
              <!-- 第二行：操作按钮分组 -->
              <div class="detail-actions">
                <!-- 编辑组（测试点模式不适用，隐藏） -->
                <div class="btn-group" v-if="current.gen_mode !== 'points'">
                  <el-button type="primary" size="small" plain @click="openAddCase">
                    <el-icon><Plus /></el-icon>新建用例
                  </el-button>
                </div>
                <!-- AI 操作组（测试点模式隐藏） -->
                <div class="btn-group" v-if="current.gen_mode !== 'points'">
                  <el-button type="warning" size="small" plain @click="openDiffDialog(current)">
                    <el-icon><Refresh /></el-icon>文档变更更新
                  </el-button>
                  <el-button
                    type="info" size="small"
                    @click="showCoverage(current)"
                    :loading="loadingCoverage && coverageTarget?.id === current.id"
                  >
                    <el-icon><DataAnalysis /></el-icon>覆盖度分析
                  </el-button>
                  <el-button
                    type="primary" size="small" plain
                    @click="openTraceability(current)"
                    :loading="tracLoading && tracTarget?.id === current.id"
                  >
                    <el-icon><Connection /></el-icon>需求追踪
                  </el-button>
                </div>
                <!-- 下载组 -->
                <div class="btn-group" v-if="current.has_md || current.has_xmind || current.has_xlsx">
                  <el-button v-if="current.has_md" size="small" :loading="downloading === 'md'" @click="download(current, 'md')">
                    <el-icon><Download /></el-icon>MD
                  </el-button>
                  <el-button v-if="current.has_xmind" size="small" type="warning" plain :loading="downloading === 'xmind'" @click="download(current, 'xmind')">
                    <el-icon><Download /></el-icon>XMind
                  </el-button>
                  <el-button
                    v-if="current.has_xlsx"
                    size="small"
                    type="success"
                    plain
                    :loading="exportingExcel"
                    @click="downloadExcel(current)"
                  >
                    <el-icon><Download /></el-icon>Excel
                  </el-button>
                </div>
              </div>
            </div>
          </template>

          <!-- diff_summary 提示条 -->
          <el-alert
            v-if="current.diff_summary"
            :title="`本版本变更：${current.diff_summary}`"
            type="warning"
            show-icon
            :closable="false"
            style="margin-bottom:12px"
          />

          <!-- 测试点模式：模块分组 + 一句话测试点（带场景标签） -->
          <div v-if="current.gen_mode === 'points' && current.modules && current.modules.length" class="points-preview">
            <div class="modules-toolbar">
              <span class="modules-stat">共 {{ activePointCount }} 个测试点</span>
            </div>
            <el-collapse v-model="openModules">
              <template v-for="(mod, mi) in current.modules" :key="mi">
                <el-collapse-item :name="mi">
                  <template #title>
                    <div class="mod-title">
                      <el-icon color="#67c23a"><FolderOpened /></el-icon>
                      <span>{{ mod.name }}</span>
                      <el-badge
                        :value="pointLeafCount(mod)"
                        :type="pointLeafCount(mod) > 0 ? 'primary' : 'info'"
                        class="mod-badge"
                      />
                      <el-button size="small" link type="primary" style="margin-left:10px" @click.stop="openAddBigPoint(mod.name)">
                        <el-icon><Plus /></el-icon>新增大点
                      </el-button>
                    </div>
                  </template>
                  <div class="point-list">
                    <template v-for="p in (mod.points || [])" :key="p.id">
                      <!-- 两级结构：大点（主题）+ 小点（具体检查项）；历史扁平数据无 children，仍按单行渲染 -->
                      <div v-if="(p.children || []).length" class="point-group">
                        <div class="point-item point-parent">
                          <span class="point-id">{{ p.id }}</span>
                          <span class="point-text">{{ p.text }}</span>
                          <span class="point-child-count">{{ p.children.length }} 项</span>
                          <span class="point-actions">
                            <el-button size="small" link type="primary" @click="openEditBigPoint(p, mod.name)">编辑</el-button>
                            <el-button size="small" link type="success" @click="openAddChildPoint(p, mod.name)">加小点</el-button>
                            <el-button size="small" link type="danger" @click="deletePointItem(p, mod.name, false)">删除</el-button>
                          </span>
                        </div>
                        <div class="point-children">
                          <div v-for="c in p.children" :key="c.id" class="point-item">
                            <el-tag size="small" :type="pointSceneType(c.scene)" effect="plain">{{ c.scene || '正向' }}</el-tag>
                            <span class="point-id">{{ c.id }}</span>
                            <span class="point-text">{{ c.text }}</span>
                            <span class="point-actions">
                              <el-button size="small" link type="primary" @click="openEditChildPoint(c, p, mod.name)">编辑</el-button>
                              <el-button size="small" link type="danger" @click="deletePointItem(c, mod.name, true)">删除</el-button>
                            </span>
                          </div>
                        </div>
                      </div>
                      <div v-else class="point-item">
                        <el-tag size="small" :type="pointSceneType(p.scene)" effect="plain">{{ p.scene || '正向' }}</el-tag>
                        <span class="point-id">{{ p.id }}</span>
                        <span class="point-text">{{ p.text }}</span>
                        <span class="point-actions">
                          <el-button size="small" link type="primary" @click="openEditBigPoint(p, mod.name)">编辑</el-button>
                          <el-button size="small" link type="success" @click="openAddChildPoint(p, mod.name)">加小点</el-button>
                          <el-button size="small" link type="danger" @click="deletePointItem(p, mod.name, false)">删除</el-button>
                        </span>
                      </div>
                    </template>
                    <el-empty v-if="!(mod.points || []).length" description="无测试点" :image-size="60" />
                  </div>
                </el-collapse-item>
              </template>
            </el-collapse>
          </div>
          <div v-else-if="current.modules && current.modules.length" class="modules-preview">
            <!-- 废弃用例开关 -->
            <div class="modules-toolbar">
              <span class="modules-stat">
                共 {{ activeCaseCount }} 条有效用例
                <span v-if="deprecatedCaseCount > 0" style="color:#909399">
                  ，{{ deprecatedCaseCount }} 条已废弃
                </span>
              </span>
              <el-switch
                v-if="deprecatedCaseCount > 0"
                v-model="showDeprecated"
                active-text="显示废弃用例"
                inactive-text=""
                size="small"
                style="margin-left:12px"
              />
              <!-- 跨模块批量删除工具栏（常驻） -->
              <div class="batch-del-bar">
                <span v-if="totalSelected > 0" class="batch-del-count">已选 {{ totalSelected }} 条</span>
                <el-button
                  size="small"
                  type="danger"
                  :disabled="totalSelected === 0"
                  :loading="batchDeletingAll"
                  @click="batchDeleteAllSelected"
                >
                  <el-icon><Delete /></el-icon>
                  批量删除{{ totalSelected > 0 ? ` (${totalSelected})` : '' }}
                </el-button>
                <el-button
                  v-if="totalSelected > 0"
                  size="small"
                  link
                  @click="clearAllSelection"
                >清空选择</el-button>
              </div>
            </div>

            <el-collapse v-model="openModules">
              <template v-for="(mod, mi) in current.modules" :key="mi">
                <!-- 废弃模块：只在 showDeprecated=true 时显示，且样式不同 -->
                <el-collapse-item
                  v-if="!isDeprecatedModule(mod) || showDeprecated"
                  :name="mi"
                  :class="{ 'deprecated-module': isDeprecatedModule(mod) }"
                >
                  <template #title>
                    <div class="mod-title">
                      <el-icon :color="isDeprecatedModule(mod) ? '#c0c4cc' : '#67c23a'">
                        <FolderOpened />
                      </el-icon>
                      <span :class="{ 'text-deprecated': isDeprecatedModule(mod) }">{{ mod.name }}</span>
                      <el-tag
                        v-if="isDeprecatedModule(mod)"
                        size="small" type="danger" effect="plain"
                        style="margin-left:6px"
                      >已废弃</el-tag>
                      <el-badge
                        v-else
                        :value="activeModCaseCount(mod)"
                        :type="activeModCaseCount(mod) > 0 ? 'primary' : 'info'"
                        class="mod-badge"
                      />
                      <el-button
                        v-if="selectedCases[mi] && selectedCases[mi].length > 0"
                        size="small" type="danger" plain
                        style="margin-left:10px"
                        @click.stop="batchDeleteCases(mi, mod.name)"
                      >
                        <el-icon><Delete /></el-icon>
                        删除选中 ({{ selectedCases[mi].length }})
                      </el-button>
                    </div>
                  </template>
                  <el-table
                    :ref="(el) => setModTableRef(mi, el)"
                    :data="visibleCasesByModule[mi]"
                    row-key="id"
                    stripe size="small" style="width:100%"
                    :row-class-name="({ row }) => row.status === 'deprecated' ? 'row-deprecated' : ''"
                    @selection-change="(rows) => onSelectionChange(mi, rows)"
                  >
                    <el-table-column type="selection" width="40" />
                    <el-table-column prop="id" label="编号" width="80" />
                    <el-table-column prop="name" label="用例名称" min-width="180" show-overflow-tooltip>
                      <template #default="{ row }">
                        <span :class="{ 'case-deprecated': row.status === 'deprecated' }">{{ row.name }}</span>
                        <el-tag v-if="row.is_new" size="small" type="success" effect="dark" style="margin-left:4px">NEW</el-tag>
                        <el-tag v-else-if="row.is_updated" size="small" type="warning" effect="dark" style="margin-left:4px">更新</el-tag>
                        <el-tag v-else-if="row.status === 'deprecated'" size="small" type="danger" effect="plain" style="margin-left:4px">废弃</el-tag>
                      </template>
                    </el-table-column>
                    <el-table-column prop="priority" label="优先级" width="80">
                      <template #default="{ row }">
                        <el-tag
                          size="small"
                          :type="row.priority === 'P0' ? 'danger' : row.priority === 'P1' ? 'warning' : 'info'"
                        >{{ row.priority }}</el-tag>
                      </template>
                    </el-table-column>
                    <el-table-column prop="type" label="类型" width="90" />
                    <el-table-column prop="case_type" label="场景类型" width="90" align="center">
                      <template #default="{ row }">
                        <el-tag
                          size="small"
                          :type="row.case_type === '异常' ? 'danger' : row.case_type === '边界' ? 'warning' : row.case_type === '规则' ? 'info' : row.case_type === '回归' ? 'info' : 'success'"
                          effect="plain"
                        >{{ row.case_type || '正向' }}</el-tag>
                      </template>
                    </el-table-column>
                    <el-table-column prop="test_method" label="测试方法" width="110" show-overflow-tooltip>
                      <template #default="{ row }">
                        <el-tag v-if="row.test_method" size="small" type="success">{{ row.test_method }}</el-tag>
                        <span v-else>-</span>
                    </template>
                  </el-table-column>
                  <el-table-column label="操作" width="140">
                    <template #default="{ row }">
                      <el-button size="small" link type="primary" @click="viewCase(row)">详情</el-button>
                      <el-button size="small" link type="warning" @click="openEditCase(row, mod.name)">编辑</el-button>
                      <el-button size="small" link type="danger" @click="deleteCaseItem(row, mod.name)">删除</el-button>
                    </template>
                  </el-table-column>
                </el-table>
              </el-collapse-item>
              </template>
            </el-collapse>
          </div>
          <el-empty v-else description="暂无用例数据" />
        </el-card>
        <el-empty v-else description="请从左侧选择记录查看用例" />
      </el-col>
    </el-row>

    <!-- 覆盖度分析抽屉 -->
    <el-drawer v-model="coverageDrawerVisible" title="用例覆盖度分析" size="500px" direction="rtl">
      <div v-if="coverageData" class="coverage-panel">
        <!-- 总评分 -->
        <div class="score-block">
          <el-progress type="dashboard" :percentage="coverageData.score" :color="scoreColor(coverageData.score)" :width="100" />
          <div class="score-meta">
            <div class="score-title">综合评分</div>
            <div class="score-total">共 {{ coverageData.total }} 条用例</div>
            <div class="score-name">{{ coverageTarget?.task_name }}</div>
          </div>
        </div>

        <el-divider />

        <!-- 测试方法覆盖（AI 用例专属） -->
        <div class="section-title">测试方法覆盖（{{ coverageData.method_rate }}%）</div>
        <div class="method-grid">
          <div v-for="m in coverageData.method_coverage" :key="m.name" class="method-item" :class="{ covered: m.covered, missing: !m.covered }">
            <el-icon v-if="m.covered" color="#67c23a"><CircleCheck /></el-icon>
            <el-icon v-else color="#c0c4cc"><CircleClose /></el-icon>
            <span>{{ m.name }}</span>
          </div>
        </div>

        <el-divider />

        <!-- 用例类型分布 -->
        <div class="section-title">用例类型分布</div>
        <div class="type-bars">
          <div v-for="(count, type) in coverageData.type_distribution" :key="type" class="priority-row">
            <span class="type-label">{{ type }}</span>
            <el-progress
              :percentage="coverageData.total ? Math.round(count / coverageData.total * 100) : 0"
              style="flex:1;margin:0 10px" :show-text="false"
              :color="type === '功能测试' ? '#409eff' : '#909399'"
            />
            <span class="count-label">{{ count }} 条</span>
          </div>
        </div>

        <el-divider />

        <!-- 场景类型分布（正向/异常/边界/规则/回归） -->
        <div class="section-title">场景类型分布</div>
        <div class="type-bars">
          <div v-for="(count, scene) in coverageData.scene_distribution" :key="scene" class="priority-row">
            <span class="type-label">{{ scene }}</span>
            <el-progress
              :percentage="coverageData.total ? Math.round(count / coverageData.total * 100) : 0"
              style="flex:1;margin:0 10px" :show-text="false"
              :color="scene === '正向' ? '#67c23a' : scene === '异常' ? '#f56c6c' : scene === '边界' ? '#e6a23c' : scene === '规则' ? '#409eff' : '#909399'"
            />
            <span class="count-label">{{ count }} 条</span>
          </div>
        </div>

        <el-divider />

        <!-- 优先级分布 -->
        <div class="section-title">优先级分布</div>
        <div class="priority-bars">
          <div v-for="(count, level) in coverageData.priority_distribution" :key="level" class="priority-row">
            <el-tag :type="level === 'P0' ? 'danger' : level === 'P1' ? 'warning' : 'info'" size="small" style="width:36px;text-align:center">{{ level }}</el-tag>
            <el-progress
              :percentage="coverageData.total ? Math.round(count / coverageData.total * 100) : 0"
              :color="level === 'P0' ? '#f56c6c' : level === 'P1' ? '#e6a23c' : '#909399'"
              style="flex:1;margin:0 10px" :show-text="false"
            />
            <span class="count-label">{{ count }} 条</span>
          </div>
        </div>

        <el-divider />

        <!-- 模块分布 -->
        <div class="section-title">模块覆盖</div>
        <el-table :data="coverageData.module_distribution" size="small" border style="width:100%">
          <el-table-column prop="name" label="模块" show-overflow-tooltip />
          <el-table-column prop="total" label="总计" width="55" align="center" />
          <el-table-column prop="P0" label="P0" width="45" align="center">
            <template #default="{ row }">
              <span :class="{ 'zero-warn': row.P0 === 0 }">{{ row.P0 }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="P1" label="P1" width="45" align="center" />
          <el-table-column prop="P2" label="P2" width="45" align="center" />
        </el-table>

        <el-divider />

        <!-- 优化建议 -->
        <div class="section-title">优化建议</div>
        <ul class="suggestions">
          <li v-for="(s, i) in coverageData.suggestions" :key="i">{{ s }}</li>
        </ul>
      </div>
      <div v-else class="coverage-empty"><el-empty description="暂无数据" /></div>
    </el-drawer>

    <!-- 需求追踪矩阵抽屉 -->
    <el-drawer v-model="tracDrawerVisible" title="需求追踪矩阵" size="700px" direction="rtl" :destroy-on-close="false">
      <div class="trac-panel">

        <!-- 步骤区：未提取或未映射时显示操作引导 -->
        <div v-if="!tracData || !tracData.ready" class="trac-guide">
          <el-steps :active="tracStep" finish-status="success" style="margin-bottom:24px">
            <el-step title="提取需求" description="从需求文档识别结构化需求条目" />
            <el-step title="建立映射" description="AI 分析每条用例覆盖哪些需求" />
            <el-step title="查看矩阵" description="需求覆盖率报告" />
          </el-steps>

          <!-- 进度条（提取/映射进行中时显示） -->
          <div v-if="tracExtracting || tracMapping" class="trac-progress-box">
            <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px">
              <el-icon class="is-loading" style="color:#409eff;font-size:16px"><Loading /></el-icon>
              <span style="font-size:13px;font-weight:600;color:#333">
                {{ tracExtracting ? '正在提取需求...' : '正在建立用例映射...' }}
              </span>
            </div>
            <el-progress
              :percentage="tracPercent"
              :status="tracPercent >= 100 ? 'success' : undefined"
              :stroke-width="12"
              :striped="tracPercent < 100"
              :striped-flow="tracPercent < 100"
              :duration="8"
            />
            <p class="trac-stage-text" style="margin-top:8px;min-height:18px;font-size:12px;color:#666;transition:all .3s">
              {{ tracStage }}
            </p>
          </div>

          <div v-else-if="tracStep === 0" style="text-align:center">
            <p style="color:#666;margin-bottom:16px">点击下方按钮，AI 将从需求文档中提取结构化需求条目</p>
            <el-button type="primary" :loading="tracExtracting" @click="doExtractRequirements">
              <el-icon><Document /></el-icon> 开始提取需求
            </el-button>
          </div>
          <div v-else-if="tracStep === 1" style="text-align:center">
            <p style="color:#666;margin-bottom:8px">已提取 <b>{{ tracRequirements.length }}</b> 条需求，点击下方建立用例映射</p>
            <p style="color:#999;font-size:12px;margin-bottom:16px">AI 将分析每条用例对应哪些需求（用例较多时需要几分钟）</p>
            <el-button type="primary" :loading="tracMapping" :disabled="tracExtracting" @click="doMapCases">
              <el-icon><Connection /></el-icon> 建立用例-需求映射
            </el-button>
          </div>
        </div>

        <!-- 矩阵展示区 -->
        <div v-else>
          <!-- 汇总数据 -->
          <div class="trac-summary">
            <el-progress
              :percentage="tracData.summary.coverage_rate"
              :color="tracCoverageColor(tracData.summary.coverage_rate)"
              :stroke-width="14"
              style="margin-bottom:12px"
            />
            <div class="trac-stats">
              <div class="trac-stat"><span class="num">{{ tracData.summary.total }}</span><span class="lbl">需求总数</span></div>
              <div class="trac-stat ok"><span class="num">{{ tracData.summary.covered }}</span><span class="lbl">充分覆盖</span></div>
              <div class="trac-stat warn"><span class="num">{{ tracData.summary.insufficient }}</span><span class="lbl">覆盖不足</span></div>
              <div class="trac-stat bad"><span class="num">{{ tracData.summary.uncovered }}</span><span class="lbl">未覆盖</span></div>
            </div>
            <div style="font-size:12px;color:#999;margin-top:8px">
              提取于 {{ formatDate(tracData.extracted_at) }}
              · 映射于 {{ formatDate(tracData.mapped_at) }}
              <el-button link size="small" @click="doExtractRequirements" :loading="tracExtracting" style="margin-left:8px">重新提取</el-button>
              <el-button link size="small" @click="doMapCases" :loading="tracMapping" :disabled="tracExtracting">重新映射</el-button>
            </div>

            <!-- 重新提取/映射时的进度条（在已有矩阵基础上操作） -->
            <div v-if="tracExtracting || tracMapping" class="trac-progress-box" style="margin-top:12px">
              <div style="display:flex;align-items:center;gap:6px;margin-bottom:6px">
                <el-icon class="is-loading" style="color:#409eff;font-size:14px"><Loading /></el-icon>
                <span style="font-size:12px;font-weight:600;color:#333">
                  {{ tracExtracting ? '重新提取需求中...' : '重新映射中...' }}
                </span>
              </div>
              <el-progress
                :percentage="tracPercent"
                :status="tracPercent >= 100 ? 'success' : undefined"
                :stroke-width="8"
                :striped="tracPercent < 100"
                :striped-flow="tracPercent < 100"
                :duration="8"
              />
              <p class="trac-stage-text">{{ tracStage }}</p>
            </div>
          </div>

          <!-- 未覆盖警告 -->
          <el-alert
            v-if="tracData.summary.uncovered > 0"
            :title="`有 ${tracData.summary.uncovered} 条需求未被任何用例覆盖，存在漏测风险`"
            type="warning" show-icon :closable="false"
            style="margin-bottom:12px"
          />

          <!-- 视角切换 -->
          <el-tabs v-model="tracTab" style="margin-bottom:8px">
            <el-tab-pane label="需求视角" name="req" />
            <el-tab-pane :label="`用例视角（${tracData.orphan_cases?.length || 0} 条未关联）`" name="case" />
          </el-tabs>

          <!-- 需求视角 -->
          <el-table v-if="tracTab==='req'" :data="tracMatrixFiltered" size="small" border
            row-class-name="trac-row" :row-style="tracRowStyle" height="520"
            style="width:100%" :table-layout="'fixed'">
            <el-table-column label="需求ID" prop="req_id" width="100" />
            <el-table-column label="模块" prop="module" width="90" show-overflow-tooltip />
            <el-table-column label="需求描述" prop="title" show-overflow-tooltip>
              <template #default="{row}">
                <el-tooltip :content="row.description" placement="top" :disabled="!row.description">
                  <span>{{ row.title }}</span>
                </el-tooltip>
              </template>
            </el-table-column>
            <el-table-column label="级别" prop="priority" width="55" align="center">
              <template #default="{row}">
                <el-tag :type="row.priority==='P0'?'danger':row.priority==='P1'?'warning':'info'" size="small">{{ row.priority }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="用例" prop="case_count" width="50" align="center" />
            <el-table-column label="状态" width="85" align="center">
              <template #default="{row}">
                <el-tag v-if="row.status==='covered'"           type="success" size="small">✅ 充分</el-tag>
                <el-tag v-else-if="row.status==='insufficient'" type="warning" size="small">⚠️ 不足</el-tag>
                <el-tag v-else                                  type="danger"  size="small">❌ 未覆盖</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="60" align="center">
              <template #default="{row}">
                <el-button
                  v-if="row.status !== 'covered'"
                  link size="small" type="primary"
                  :loading="supplementingReqId === row.req_id"
                  @click="openGapAnalysis(row)"
                >补充</el-button>
              </template>
            </el-table-column>
            <template #header>
              <div style="display:flex;align-items:center;gap:8px">
                <el-select v-model="tracFilter" size="small" style="width:110px" placeholder="全部状态">
                  <el-option label="全部" value="" />
                  <el-option label="充分覆盖" value="covered" />
                  <el-option label="覆盖不足" value="insufficient" />
                  <el-option label="未覆盖" value="uncovered" />
                </el-select>
              </div>
            </template>
          </el-table>

          <!-- 用例视角 -->
          <el-table v-else :data="tracOrphanCases" size="small" border height="520" style="width:100%">
            <el-table-column label="用例ID" prop="case_id" width="100" />
            <el-table-column label="用例名称" prop="name" show-overflow-tooltip />
            <el-table-column label="所属模块" prop="module" width="120" show-overflow-tooltip />
            <el-table-column label="操作" width="70" align="center">
              <template #default="{row}">
                <el-button link size="small" type="danger" @click="deleteOrphanCase(row)">删除</el-button>
              </template>
            </el-table-column>
            <template #empty>
              <el-empty description="所有用例均已关联需求 🎉" />
            </template>
          </el-table>
        </div>
      </div>
    </el-drawer>

    <!-- 缺口分析 & 补充用例对话框 -->
    <el-dialog v-model="gapDialogVisible" title="覆盖缺口分析" width="600px" :close-on-click-modal="false">
      <div v-if="gapLoading" style="text-align:center;padding:40px 0">
        <el-icon class="is-loading" :size="32"><Loading /></el-icon>
        <p style="color:#666;margin-top:12px">正在分析覆盖缺口...</p>
      </div>
      <div v-else-if="gapData">
        <div class="gap-req-info">
          <el-tag type="primary" size="small">{{ gapData.req_id }}</el-tag>
          <span style="margin-left:8px;font-weight:600">{{ gapData.req_title }}</span>
          <el-tag style="margin-left:8px" size="small">已有 {{ gapData.existing_case_count }} 条用例</el-tag>
        </div>

        <div v-if="gapData.missing_dimensions.length === 0" style="padding:20px 0;text-align:center">
          <el-result icon="success" title="覆盖已充分" :sub-title="gapData.supplement_suggestion" />
        </div>
        <div v-else>
          <p style="color:#666;margin:12px 0 8px">
            {{ gapData.supplement_suggestion }}，缺少以下 {{ gapData.missing_dimensions.length }} 个维度：
          </p>
          <div class="gap-dimensions">
            <div
              v-for="(dim, i) in gapData.missing_dimensions" :key="i"
              class="gap-dim-item"
              :class="{ selected: selectedDimensions.includes(i) }"
              @click="toggleDimension(i)"
            >
              <div class="gap-dim-header">
                <el-checkbox :model-value="selectedDimensions.includes(i)" @change="toggleDimension(i)" />
                <span class="gap-dim-name">{{ dim.dimension }}</span>
              </div>
              <p class="gap-dim-reason">{{ dim.reason }}</p>
              <div class="gap-dim-examples">
                <el-tag v-for="(ex, j) in dim.examples" :key="j" size="small" type="info" style="margin:2px">{{ ex }}</el-tag>
              </div>
            </div>
          </div>
          <p style="font-size:12px;color:#999;margin-top:8px">
            已选 {{ selectedDimensions.length }} 个维度，AI 将针对这些维度生成补充用例
          </p>
        </div>

        <!-- 补充进行中进度条 -->
        <div v-if="supplementing" class="gap-progress">
          <div style="display:flex;align-items:center;gap:6px;margin-bottom:8px">
            <el-icon class="is-loading" style="color:#409eff;font-size:14px"><Loading /></el-icon>
            <span style="font-size:13px;font-weight:600;color:#333">正在生成补充用例...</span>
          </div>
          <el-progress
            :percentage="supplementPercent"
            :status="supplementPercent >= 100 ? 'success' : undefined"
            :stroke-width="8"
            :striped="supplementPercent < 100"
            :striped-flow="supplementPercent < 100"
            :duration="8"
          />
          <p style="font-size:12px;color:#666;margin-top:6px;min-height:16px;transition:all .3s">
            {{ supplementStage }}
          </p>
        </div>
      </div>
      <template #footer>
        <el-button @click="gapDialogVisible = false" :disabled="supplementing">取消</el-button>
        <el-button
          v-if="gapData && gapData.missing_dimensions.length > 0"
          type="primary"
          :loading="supplementing"
          :disabled="selectedDimensions.length === 0"
          @click="doSupplementCases"
        >
          生成补充用例（{{ selectedDimensions.length }} 个维度）
        </el-button>
      </template>
    </el-dialog>

    <!-- 生成对话框 -->
    <el-dialog v-model="genDialogVisible" title="AI 用例生成" width="600px" :close-on-click-modal="false">
      <el-form :model="genForm" label-width="128px" :rules="genRules" ref="genFormRef">
        <el-form-item label="任务名称" prop="task_name">
          <el-input v-model="genForm.task_name" placeholder="如：会员中心功能测试" />
        </el-form-item>
        <el-form-item>
          <template #label>
            <span class="lbl-tip">生成内容
              <el-tooltip placement="top">
                <template #content>
                  <div style="max-width:300px;line-height:1.6">
                    <template v-if="genForm.gen_mode === 'points'">测试点：大点（功能主题）+ 小点（具体检查项）两级结构，按模块分组、小点带正向/异常/边界等场景标签，只说明「要测什么」，不含步骤与预期；每个需求点一个大点、下挂多个小点，覆盖更全。</template>
                    <template v-else>测试用例：含前置条件、步骤、预期结果与优先级，可直接执行。</template>
                  </div>
                </template>
                <el-icon class="hint-icon"><QuestionFilled /></el-icon>
              </el-tooltip>
            </span>
          </template>
          <el-radio-group v-model="genForm.gen_mode" @change="onGenModeChange">
            <el-radio value="cases">测试用例</el-radio>
            <el-radio value="points">测试点</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="需求来源">
          <el-radio-group v-model="genForm.sourceType">
            <el-radio value="file">上传文档</el-radio>
            <el-radio value="folder">需求文件夹</el-radio>
            <el-radio value="path">本机路径</el-radio>
            <el-radio value="text">手动输入</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="genForm.sourceType === 'file'" label="需求文档">
          <el-upload
            ref="uploadRef"
            :auto-upload="false"
            :limit="20"
            multiple
            :on-change="handleFileChange"
            :on-remove="handleFileRemove"
            accept=".pdf,.docx,.doc,.xlsx,.xls,.txt,.md,.html,.htm,.csv,.json,.pptx"
            drag
          >
            <el-icon size="40" color="#c0c4cc"><UploadFilled /></el-icon>
            <div style="font-size:14px;color:#606266;margin-top:8px">
              拖拽文件到此处，或 <em style="color:#409eff">点击上传</em>（可多选）
            </div>
            <template #tip>
              <div style="font-size:12px;color:#909399;margin-top:4px">
                支持 PDF / Word / Excel / TXT / Markdown 等，可多选合并为一份需求（最多 20 个，单个 ≤ 20MB）
              </div>
            </template>
          </el-upload>
          <div v-if="uploadedFiles.length > 1" style="font-size:12px;color:#67c23a;margin-top:6px">
            已选 {{ uploadedFiles.length }} 个文档：{{ uploadedFiles.map(f => f.name).slice(0, 6).join('、') }}{{ uploadedFiles.length > 6 ? ' 等' : '' }}
          </div>
          <el-alert v-if="uploadError" :title="uploadError" type="error" show-icon :closable="false" style="margin-top:8px" />
        </el-form-item>
        <el-form-item v-else-if="genForm.sourceType === 'folder'" label="需求文件夹">
          <div style="width:100%">
            <el-button @click="pickFolder('gen')">
              <el-icon style="margin-right:6px"><FolderOpened /></el-icon>选择文件夹
            </el-button>
            <el-button v-if="genFolder.files.length" link type="danger" @click="clearFolder('gen')">清空</el-button>
            <div style="font-size:12px;color:#909399;margin-top:6px">
              <template v-if="genFolder.files.length">
                已选 {{ genFolder.files.length }} 个可解析文档（约 {{ (genFolder.bytes / 1024).toFixed(0) }}KB）
                <span v-if="genFolder.images.length">，含 {{ genFolder.images.length }} 张图片一起分析</span>
                <span v-if="genFolder.skipped">，忽略 {{ genFolder.skipped }} 个不支持文件</span>
              </template>
              <template v-else>整个需求目录一次导入，支持 PDF / Word / Excel / Markdown 等，单文件 ≤ 20MB；目录内图片会自动纳入需求分析</template>
            </div>
            <div v-if="genFolder.files.length" style="margin-top:4px">
              <el-tag v-for="n in folderPreview(genFolder)" :key="n" size="small" style="margin:2px 4px 0 0">{{ n }}</el-tag>
              <span v-if="genFolder.files.length > 6" style="font-size:12px;color:#909399">等 {{ genFolder.files.length }} 个</span>
            </div>
          </div>
          <input
            ref="genFolderInput"
            type="file"
            webkitdirectory
            multiple
            style="display:none"
            @change="onFolderSelected('gen', $event)"
          />
        </el-form-item>
        <el-form-item v-else-if="genForm.sourceType === 'path'" label="本机路径">
          <el-input v-model="genForm.local_path" placeholder="需求文件夹或文档的绝对路径，如 D:\...\测试用例\扫描仪社区第一期">
            <template #append>
              <el-button :loading="pathChecking" @click="checkLocalPath('gen')">检测</el-button>
            </template>
          </el-input>
          <div v-if="genPathInfo" style="font-size:12px;color:#67c23a;margin-top:6px">
            <template v-if="genPathInfo.is_dir">
              文件夹可解析：{{ genPathInfo.files.length }} 个需求文档
              <span v-if="(genPathInfo.image_paths || []).length">，{{ genPathInfo.image_paths.length }} 张图片</span>
              <span v-if="genPathInfo.skipped.length">，忽略 {{ genPathInfo.skipped.length }} 个不支持文件</span>
            </template>
            <template v-else-if="genPathInfo.is_image">图片可解析：{{ genPathInfo.path }}（将由视觉模型解读）</template>
            <template v-else>文档可解析：{{ genPathInfo.files[0].path }}</template>
          </div>
          <div style="font-size:12px;color:#909399;margin-top:4px">
            只读取不复制、不会删除原始目录；要求服务与文档同机
          </div>
        </el-form-item>
        <el-form-item v-else label="需求内容" prop="content">
          <el-input
            v-model="genForm.content"
            type="textarea"
            :rows="8"
            placeholder="请输入需求文档内容或功能描述..."
          />
        </el-form-item>
        <el-form-item>
          <template #label>
            <span class="lbl-tip">需求图片
              <el-tooltip placement="top">
                <template #content>
                  <div style="max-width:300px;line-height:1.6">图片会先由视觉模型逐张解读为文字再参与需求分析；「需求文件夹」「本机路径」里目录内的图片会自动纳入，无需重复选择；模型不支持图片时生成仍继续，只会在进度里提示。</div>
                </template>
                <el-icon class="hint-icon"><QuestionFilled /></el-icon>
              </el-tooltip>
            </span>
          </template>
          <div style="width:100%">
            <el-button @click="pickImages('gen')">
              <el-icon style="margin-right:6px"><Picture /></el-icon>选择图片
            </el-button>
            <el-button v-if="genImages.files.length" link type="danger" @click="clearImages('gen')">清空</el-button>
            <div v-if="genImages.files.length" style="font-size:12px;color:#909399;margin-top:6px">
              已选 {{ genImages.files.length }} 张图片（约 {{ (genImages.bytes / 1024).toFixed(0) }}KB）
              <span v-if="genImages.skipped">，忽略 {{ genImages.skipped }} 张不支持图片</span>
            </div>
            <div v-if="genImages.files.length" class="image-thumb-row">
              <el-image
                v-for="im in genImages.files.slice(0, 8)"
                :key="im.url"
                :src="im.url"
                :alt="im.name"
                fit="cover"
                class="image-thumb"
              />
              <span v-if="genImages.files.length > 8" style="font-size:12px;color:#909399">等 {{ genImages.files.length }} 张</span>
            </div>
          </div>
          <input
            ref="genImageInput"
            type="file"
            accept="image/*"
            multiple
            style="display:none"
            @change="onImageSelected('gen', $event)"
          />
        </el-form-item>
        <el-form-item>
          <template #label>
            <span class="lbl-tip">输出格式
              <el-tooltip placement="top">
                <template #content>
                  <div style="max-width:300px;line-height:1.6">
                    <template v-if="genForm.gen_mode === 'points'">测试点仅支持 Markdown 与 XMind；按功能模块分组，模块内为「大点+小点」两级要点，不生成「冒烟测试」模块。</template>
                    <template v-else>Markdown 便于阅读，XMind / Excel 可用办公软件直接打开；结果按功能模块组织，只生成功能场景用例（正向/异常/边界/规则/回归），并自动附带「冒烟测试」模块。</template>
                  </div>
                </template>
                <el-icon class="hint-icon"><QuestionFilled /></el-icon>
              </el-tooltip>
            </span>
          </template>
          <el-checkbox-group v-model="genForm.formats">
            <el-checkbox value="md">
              <el-tag type="primary" size="small">Markdown (.md)</el-tag>
            </el-checkbox>
            <el-checkbox value="xmind" style="margin-left:16px">
              <el-tag type="warning" size="small">XMind (.xmind)</el-tag>
            </el-checkbox>
            <el-checkbox v-if="genForm.gen_mode !== 'points'" value="excel" style="margin-left:16px">
              <el-tag type="success" size="small">Excel (.xlsx)</el-tag>
            </el-checkbox>
          </el-checkbox-group>
        </el-form-item>
        <el-form-item>
          <template #label>
            <span class="lbl-tip">自动覆盖补充
              <el-tooltip placement="top">
                <template #content>
                  <div style="max-width:300px;line-height:1.6">{{ genForm.gen_mode === 'points' ? '生成测试点后自动再做一轮覆盖自检，逐模块补充缺失的异常/边界/规则测试点；覆盖更全但会多一次 AI 调用、耗时与用量上升，追求速度可关闭。' : '生成后自动再做一轮覆盖自检，逐模块补充缺失的异常/边界/规则场景；覆盖更全但会多一次 AI 调用、耗时与用量上升，追求速度可关闭。' }}</div>
                </template>
                <el-icon class="hint-icon"><QuestionFilled /></el-icon>
              </el-tooltip>
            </span>
          </template>
          <el-switch v-model="genForm.auto_coverage_check" />
        </el-form-item>
        <el-form-item>
          <template #label>
            <span class="lbl-tip">指定测试范围
              <el-tooltip placement="top">
                <template #content>
                  <div style="max-width:320px;line-height:1.6">留空则对整份需求全量生成。填写后 AI 在识别模块与拆解需求点时只保留范围内内容，范围外不建兜底、不额外生成用例；若范围内没匹配到任何模块，任务会直接失败（不会偷偷回退全量）。建议措辞贴近文档标题/用词。</div>
                </template>
                <el-icon class="hint-icon"><QuestionFilled /></el-icon>
              </el-tooltip>
            </span>
          </template>
          <el-input
            v-model="genForm.scope_instruction"
            type="textarea"
            :rows="2"
            maxlength="1000"
            show-word-limit
            placeholder="可选。限定本次只针对哪些需求点/模块生成，例如：只针对「模型点赞」这个需求点；只测登录和会员购买相关功能"
          />
        </el-form-item>
      </el-form>

      <div v-if="generating" class="generating-tip">
        <div class="gen-progress-header">
          <el-icon class="spin"><Loading /></el-icon>
          <span class="gen-stage-text">{{ genStage }}</span>
          <span class="gen-elapsed">已耗时 {{ genElapsedText }}</span>
          <span class="gen-pct">{{ genPercent }}%</span>
        </div>
        <el-progress
          :percentage="genPercent"
          :stroke-width="10"
          :show-text="false"
          status="striped"
          striped
          striped-flow
          :duration="6"
          style="margin-top:8px"
        />
        <div style="font-size:11px;color:#909399;margin-top:6px;text-align:center;line-height:1.7">
          <div>耗时主要取决于需求规模：单个中小文档约 5~10 分钟；多文档 / 十余个模块 / 含需求图片通常 15~40 分钟；更大规模可能超过 1 小时</div>
          <div>开启「自动覆盖补充」会多跑一轮 AI（最多 8 个模块），耗时明显上升；单次 AI 调用最长约 6 分钟，进度条短暂停住多是在等模型返回，不是卡死</div>
          <div>「取消生成」会停掉尚未开始的模块、已生成的部分保留入库（标为「已取消」），正在跑的 AI 调用等它自然返回后才停；「收起面板」只隐藏这个提示，任务在后台继续跑完。关闭弹窗或切菜单都不会中断任务</div>
        </div>
      </div>

      <template #footer>
        <template v-if="generating">
          <el-button
            type="danger"
            plain
            :loading="cancelRequested"
            @click="cancelGenerate"
          >
            {{ cancelRequested ? '正在取消...' : '取消生成' }}
          </el-button>
          <el-button plain @click="closeGenerateTip">收起面板</el-button>
        </template>
        <el-button v-else @click="genDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="generating" @click="doGenerate" :disabled="generating">
          {{ generating ? '生成中...' : '开始生成' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- 测试点新增/编辑对话框（大点与小点共用一套表单） -->
    <el-dialog v-model="pointFormVisible" :title="pointFormTitle" width="520px" :close-on-click-modal="false">
      <el-form :model="pointForm" :rules="pointFormRules" ref="pointFormRef" label-width="88px">
        <el-form-item v-if="pointFormMode === 'addBig'" label="所属模块" prop="module">
          <el-select v-model="pointForm.module" allow-create filterable placeholder="选择或输入模块名" style="width:100%">
            <el-option v-for="m in (current?.modules || [])" :key="m.name" :label="m.name" :value="m.name" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="pointForm.parentText" label="上级大点">
          <span style="color:#606266;font-size:13px">{{ pointForm.parentText }}</span>
        </el-form-item>
        <el-form-item label="内容" prop="text">
          <el-input
            v-model="pointForm.text"
            type="textarea" :rows="2" maxlength="200" show-word-limit
            placeholder="一句话说明要验证什么，如：重复点赞被拦截"
          />
        </el-form-item>
        <el-form-item v-if="pointSceneVisible" label="场景">
          <el-select v-model="pointForm.scene" style="width:100%">
            <el-option v-for="s in ['正向', '异常', '边界', '规则', '回归']" :key="s" :label="s" :value="s" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="pointFormVisible = false">取消</el-button>
        <el-button type="primary" :loading="pointFormSaving" @click="savePointForm">保存</el-button>
      </template>
    </el-dialog>

    <!-- 用例详情对话框 -->
    <el-dialog v-model="caseDetailVisible" :title="detailCase?.name" width="640px">
      <el-descriptions :column="2" border size="small">
        <el-descriptions-item label="编号">{{ detailCase?.id }}</el-descriptions-item>
        <el-descriptions-item label="优先级">
          <el-tag :type="detailCase?.priority === 'P0' ? 'danger' : detailCase?.priority === 'P1' ? 'warning' : 'info'">
            {{ detailCase?.priority }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="类型">{{ detailCase?.type }}</el-descriptions-item>
        <el-descriptions-item label="场景类型">
          <el-tag
            size="small" effect="plain"
            :type="detailCase?.case_type === '异常' ? 'danger' : detailCase?.case_type === '边界' ? 'warning' : detailCase?.case_type === '规则' ? 'info' : detailCase?.case_type === '回归' ? 'info' : 'success'"
          >{{ detailCase?.case_type || '正向' }}</el-tag>
        </el-descriptions-item>
        <el-descriptions-item v-if="detailCase?.test_method" label="测试方法">
          <el-tag type="success" size="small">{{ detailCase?.test_method }}</el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="前置条件" :span="detailCase?.test_method ? 2 : 1">{{ detailCase?.preconditions || '无' }}</el-descriptions-item>
      </el-descriptions>
      <div style="margin-top:16px">
        <div class="detail-section-title">测试步骤</div>
        <ol class="step-list">
          <li v-for="(step, i) in (detailCase?.steps || [])" :key="i">{{ String(step).replace(/^\s*\d+\.\s*/, '') }}</li>
        </ol>
      </div>
      <div style="margin-top:12px">
        <div class="detail-section-title">预期结果</div>
        <div class="expected-box">{{ detailCase?.expected }}</div>
      </div>
    </el-dialog>

    <!-- 新建/编辑单条用例对话框 -->
    <el-dialog
      v-model="caseFormVisible"
      :title="caseFormMode === 'add' ? '新建用例' : '编辑用例'"
      width="660px"
      :close-on-click-modal="false"
    >
      <el-form :model="caseForm" :rules="caseFormRules" ref="caseFormRef" label-width="88px" size="default">
        <el-row :gutter="16">
          <el-col :span="12">
            <el-form-item label="用例名称" prop="name">
              <el-input v-model="caseForm.name" placeholder="如：用户登录-正常流程" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="所属模块" prop="module">
              <el-select v-model="caseForm.module" allow-create filterable placeholder="选择或输入模块名" style="width:100%">
                <el-option
                  v-for="mod in (current?.modules || [])"
                  :key="mod.name"
                  :label="mod.name"
                  :value="mod.name"
                />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="16">
          <el-col :span="6">
            <el-form-item label="优先级" prop="priority">
              <el-select v-model="caseForm.priority" style="width:100%">
                <el-option label="P0 - 核心" value="P0" />
                <el-option label="P1 - 重要" value="P1" />
                <el-option label="P2 - 一般" value="P2" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="6">
            <el-form-item label="用例类型">
              <el-select v-model="caseForm.type" style="width:100%">
                <el-option label="功能测试" value="功能测试" />
                <el-option label="性能测试" value="性能测试" />
                <el-option label="兼容性测试" value="兼容性测试" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="6">
            <el-form-item label="场景类型">
              <el-select v-model="caseForm.case_type" style="width:100%">
                <el-option label="正向" value="正向" />
                <el-option label="异常" value="异常" />
                <el-option label="边界" value="边界" />
                <el-option label="规则" value="规则" />
                <el-option label="回归" value="回归" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="6">
            <el-form-item label="测试方法">
              <el-select v-model="caseForm.test_method" clearable placeholder="可选" style="width:100%">
                <el-option label="等价类划分" value="等价类划分" />
                <el-option label="边界值分析" value="边界值分析" />
                <el-option label="判定表" value="判定表" />
                <el-option label="场景法" value="场景法" />
                <el-option label="错误推测" value="错误推测" />
                <el-option label="状态转换" value="状态转换" />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="前置条件">
          <el-input v-model="caseForm.preconditions" placeholder="如：用户已注册，未登录状态" />
        </el-form-item>
        <el-form-item label="测试步骤" prop="stepsText">
          <el-input
            v-model="caseForm.stepsText"
            type="textarea"
            :rows="5"
            placeholder="每行一个步骤，如：
1. 打开登录页面
2. 输入正确的用户名和密码
3. 点击登录按钮"
          />
          <div style="font-size:11px;color:#909399;margin-top:4px">每行一个步骤，行首序号可选</div>
        </el-form-item>
        <el-form-item label="预期结果" prop="expected">
          <el-input
            v-model="caseForm.expected"
            type="textarea"
            :rows="3"
            placeholder="如：成功跳转到首页，显示用户头像和昵称"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="caseFormVisible = false">取消</el-button>
        <el-button type="primary" :loading="caseFormSaving" @click="saveCaseForm">
          {{ caseFormSaving ? '保存中...' : '保存' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- ============================================================
         文档变更：Step-1 上传新文档 + Diff 预览对话框
         ============================================================ -->
    <el-dialog
      v-model="diffDialogVisible"
      title="文档变更 · 增量更新"
      width="640px"
      :close-on-click-modal="false"
    >
      <!-- Step 1: 上传新文档 -->
      <div v-if="diffStep === 1">
        <el-alert
          title="上传新版需求文档后，AI 将自动对比变更范围，仅对发生变化的模块重新生成用例，未变更模块保留原有用例。"
          type="info"
          show-icon
          :closable="false"
          style="margin-bottom:16px"
        />
        <el-form label-width="80px">
          <el-form-item label="需求来源">
            <el-radio-group v-model="diffForm.sourceType">
              <el-radio value="file">上传文档</el-radio>
              <el-radio value="folder">需求文件夹</el-radio>
              <el-radio value="path">本机路径</el-radio>
              <el-radio value="text">手动输入</el-radio>
            </el-radio-group>
          </el-form-item>
          <el-form-item v-if="diffForm.sourceType === 'file'" label="新文档">
            <el-upload
              ref="diffUploadRef"
              :auto-upload="false"
              :limit="1"
              :on-change="handleDiffFileChange"
              :on-remove="() => { diffForm.document_path = ''; diffUploadedFile = null }"
              accept=".pdf,.docx,.doc,.xlsx,.xls,.txt,.md,.html,.htm,.csv,.json,.pptx"
              drag
            >
              <el-icon size="40" color="#c0c4cc"><UploadFilled /></el-icon>
              <div style="font-size:14px;color:#606266;margin-top:8px">
                拖拽新版文档到此处，或 <em style="color:#409eff">点击上传</em>
              </div>
            </el-upload>
            <el-alert v-if="diffUploadError" :title="diffUploadError" type="error" show-icon :closable="false" style="margin-top:8px" />
          </el-form-item>
          <el-form-item v-else-if="diffForm.sourceType === 'folder'" label="新版文件夹">
            <div style="width:100%">
              <el-button @click="pickFolder('diff')">
                <el-icon style="margin-right:6px"><FolderOpened /></el-icon>选择文件夹
              </el-button>
              <el-button v-if="diffFolder.files.length" link type="danger" @click="clearFolder('diff')">清空</el-button>
              <div style="font-size:12px;color:#909399;margin-top:6px">
                <template v-if="diffFolder.files.length">
                  已选 {{ diffFolder.files.length }} 个可解析文档（约 {{ (diffFolder.bytes / 1024).toFixed(0) }}KB）
                  <span v-if="diffFolder.images.length">，含 {{ diffFolder.images.length }} 张图片一起分析</span>
                  <span v-if="diffFolder.skipped">，忽略 {{ diffFolder.skipped }} 个不支持文件</span>
                </template>
                <template v-else>选择存放新版需求的整个目录；目录内图片会自动纳入对比</template>
              </div>
              <div v-if="diffFolder.files.length" style="margin-top:4px">
                <el-tag v-for="n in folderPreview(diffFolder)" :key="n" size="small" style="margin:2px 4px 0 0">{{ n }}</el-tag>
                <span v-if="diffFolder.files.length > 6" style="font-size:12px;color:#909399">等 {{ diffFolder.files.length }} 个</span>
              </div>
            </div>
            <input
              ref="diffFolderInput"
              type="file"
              webkitdirectory
              multiple
              style="display:none"
              @change="onFolderSelected('diff', $event)"
            />
          </el-form-item>
          <el-form-item v-else-if="diffForm.sourceType === 'path'" label="本机路径">
            <el-input v-model="diffForm.local_path" placeholder="新版需求文件夹或文档的绝对路径">
              <template #append>
                <el-button :loading="pathChecking" @click="checkLocalPath('diff')">检测</el-button>
              </template>
            </el-input>
            <div v-if="diffPathInfo" style="font-size:12px;color:#67c23a;margin-top:6px">
              <template v-if="diffPathInfo.is_dir">
                文件夹可解析：{{ diffPathInfo.files.length }} 个需求文档
                <span v-if="(diffPathInfo.image_paths || []).length">，{{ diffPathInfo.image_paths.length }} 张图片</span>
              </template>
              <template v-else-if="diffPathInfo.is_image">图片可解析：{{ diffPathInfo.path }}（将由视觉模型解读）</template>
              <template v-else>文档可解析：{{ diffPathInfo.files[0].path }}</template>
            </div>
          </el-form-item>
          <el-form-item v-else label="新文档内容">
            <el-input
              v-model="diffForm.content"
              type="textarea"
              :rows="8"
              placeholder="粘贴新版需求文档内容..."
            />
          </el-form-item>
          <el-form-item label="需求图片">
            <div style="width:100%">
              <el-button @click="pickImages('diff')">
                <el-icon style="margin-right:6px"><Picture /></el-icon>选择图片
              </el-button>
              <el-button v-if="diffImages.files.length" link type="danger" @click="clearImages('diff')">清空</el-button>
              <div style="font-size:12px;color:#909399;margin-top:6px">
                <template v-if="diffImages.files.length">
                  已选 {{ diffImages.files.length }} 张新版图片（约 {{ (diffImages.bytes / 1024).toFixed(0) }}KB）
                  <span v-if="diffImages.skipped">，忽略 {{ diffImages.skipped }} 张不支持图片</span>
                </template>
                <template v-else>可附新版原型图 / 界面截图，与需求来源一起参与变更对比</template>
              </div>
              <div v-if="diffImages.files.length" class="image-thumb-row">
                <el-image
                  v-for="im in diffImages.files.slice(0, 8)"
                  :key="im.url"
                  :src="im.url"
                  :alt="im.name"
                  fit="cover"
                  class="image-thumb"
                />
                <span v-if="diffImages.files.length > 8" style="font-size:12px;color:#909399">等 {{ diffImages.files.length }} 张</span>
              </div>
              <div style="font-size:12px;color:#909399;margin-top:4px">
                图片经视觉模型解读为文字后参与差异分析，因此原型 / 截图的变更也能识别出影响模块；
                目录方式里已存在的图片会自动纳入，不必重复选择
              </div>
            </div>
            <input
              ref="diffImageInput"
              type="file"
              accept="image/*"
              multiple
              style="display:none"
              @change="onImageSelected('diff', $event)"
            />
          </el-form-item>
        </el-form>

        <!-- Diff 分析进度 -->
        <div v-if="diffChecking" class="generating-tip">
          <div class="gen-progress-header">
            <el-icon class="spin"><Loading /></el-icon>
            <span class="gen-stage-text">AI 正在对比文档差异，请稍候...</span>
          </div>
          <el-progress :percentage="50" status="striped" striped striped-flow :duration="4" :show-text="false" style="margin-top:8px" />
        </div>
      </div>

      <!-- Step 2: Diff 结果预览 -->
      <div v-else-if="diffStep === 2 && diffResult">
        <el-alert
          :title="diffResult.diff_summary || '需求文档已变更'"
          :type="diffResult.impact_level === 'high' ? 'error' : diffResult.impact_level === 'medium' ? 'warning' : 'info'"
          show-icon
          :closable="false"
          style="margin-bottom:14px"
        />

        <el-row :gutter="12" style="margin-bottom:12px">
          <el-col :span="6">
            <div class="diff-stat-box diff-changed">
              <div class="diff-stat-num">{{ diffResult.changed?.length || 0 }}</div>
              <div class="diff-stat-label">变更模块</div>
            </div>
          </el-col>
          <el-col :span="6">
            <div class="diff-stat-box diff-added">
              <div class="diff-stat-num">{{ diffResult.added?.length || 0 }}</div>
              <div class="diff-stat-label">新增模块</div>
            </div>
          </el-col>
          <el-col :span="6">
            <div class="diff-stat-box diff-removed">
              <div class="diff-stat-num">{{ diffResult.removed?.length || 0 }}</div>
              <div class="diff-stat-label">删除模块</div>
            </div>
          </el-col>
          <el-col :span="6">
            <div class="diff-stat-box diff-unchanged">
              <div class="diff-stat-num">{{ diffResult.unchanged?.length || 0 }}</div>
              <div class="diff-stat-label">未变更</div>
            </div>
          </el-col>
        </el-row>

        <el-collapse>
          <el-collapse-item v-if="diffResult.changed?.length" name="changed">
            <template #title>
              <el-icon color="#e6a23c"><Warning /></el-icon>
              <span style="margin-left:6px;font-weight:600">变更模块（将重新生成用例）</span>
            </template>
            <div v-for="m in diffResult.changed" :key="m.module" class="diff-module-row diff-changed-row">
              <strong>{{ m.module }}</strong>：{{ m.summary }}
            </div>
          </el-collapse-item>
          <el-collapse-item v-if="diffResult.added?.length" name="added">
            <template #title>
              <el-icon color="#67c23a"><CircleCheck /></el-icon>
              <span style="margin-left:6px;font-weight:600">新增模块（将生成全新用例）</span>
            </template>
            <div v-for="m in diffResult.added" :key="m.module" class="diff-module-row diff-added-row">
              <strong>{{ m.module }}</strong>：{{ m.summary }}
            </div>
          </el-collapse-item>
          <el-collapse-item v-if="diffResult.removed?.length" name="removed">
            <template #title>
              <el-icon color="#f56c6c"><CircleClose /></el-icon>
              <span style="margin-left:6px;font-weight:600">删除模块（旧用例将标记废弃）</span>
            </template>
            <div v-for="name in diffResult.removed" :key="name" class="diff-module-row diff-removed-row">
              {{ name }}
            </div>
          </el-collapse-item>
          <el-collapse-item v-if="diffResult.unchanged?.length" name="unchanged">
            <template #title>
              <el-icon color="#909399"><Document /></el-icon>
              <span style="margin-left:6px;font-weight:600">未变更模块（直接保留）</span>
            </template>
            <div v-for="name in diffResult.unchanged" :key="name" class="diff-module-row">
              {{ name }}
            </div>
          </el-collapse-item>
        </el-collapse>

        <!-- 增量更新进度 -->
        <div v-if="incrementalUpdating" class="generating-tip" style="margin-top:14px">
          <div class="gen-progress-header">
            <el-icon class="spin"><Loading /></el-icon>
            <span class="gen-stage-text">{{ genStage }}</span>
            <span class="gen-pct">{{ genPercent }}%</span>
          </div>
          <el-progress
            :percentage="genPercent"
            :stroke-width="10"
            :show-text="false"
            status="striped"
            striped
            striped-flow
            :duration="6"
            style="margin-top:8px"
          />
          <div style="font-size:11px;color:#909399;margin-top:6px;text-align:center">
            仅重生成变更模块，速度比全量生成快
          </div>
        </div>
      </div>

      <template #footer>
        <!-- Step 1 -->
        <template v-if="diffStep === 1">
          <el-button @click="diffDialogVisible = false" :disabled="diffChecking">取消</el-button>
          <el-button type="primary" :loading="diffChecking" @click="doDiffCheck">
            {{ diffChecking ? '分析中...' : '分析变更范围' }}
          </el-button>
        </template>
        <!-- Step 2 -->
        <template v-else-if="diffStep === 2">
          <el-button @click="diffStep = 1" :disabled="incrementalUpdating">重新上传</el-button>
          <el-button @click="diffDialogVisible = false" :disabled="incrementalUpdating">取消</el-button>
          <el-button
            type="warning"
            :loading="incrementalUpdating"
            @click="doIncrementalUpdate"
          >
            {{ incrementalUpdating ? '更新中...' : '确认增量更新' }}
          </el-button>
        </template>
      </template>
    </el-dialog>

    </template>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { aiCaseApi, documentApi, readApiError } from '../api'
import { useWorkspaceStore } from '../stores/workspace'
import { useAuthStore } from '../stores/auth'
import WorkspaceRequired from '../components/WorkspaceRequired.vue'
import { useWebSocket } from '../composables/useWebSocket'

// ============================================================
// Diff / 增量更新状态
// ============================================================
const wsStore = useWorkspaceStore()
const auth = useAuthStore()
const diffDialogVisible  = ref(false)
const diffStep           = ref(1)           // 1=上传 2=预览
const diffChecking       = ref(false)       // Diff 分析中
const incrementalUpdating = ref(false)      // 增量更新中
const diffResult         = ref(null)        // analyze_document_diff 返回
const diffUploadRef      = ref(null)
const diffUploadedFile   = ref(null)
const diffUploadError    = ref('')
const diffTarget         = ref(null)        // 正在操作哪条记录
const diffNewContent     = ref('')          // 解析后的新文档文本

const diffForm = ref({
  sourceType: 'file',
  document_path: '',
  local_path: '',
  content: '',
  image_paths: [],
})

// ── 需求来源公共逻辑（单文件 / 需求文件夹 / 本机路径 / 手动输入 + 图片）─────────
const ALLOWED_DOC_EXTS = ['.pdf','.docx','.doc','.xlsx','.xls','.txt','.md','.html','.htm','.csv','.json','.pptx','.js','.mjs','.cjs']
const MAX_FILE_MB = 20
// 图片上限与后端 document_parser 保持一致（单张 5MB、单次解读 100 张）
const IMAGE_EXTS = ['.png','.jpg','.jpeg','.gif','.webp','.bmp']
const MAX_IMAGE_MB = 5
const MAX_IMAGES = 100
const extOf = (name) => '.' + String(name || '').split('.').pop().toLowerCase()
const isImageExt = (ext) => IMAGE_EXTS.includes(ext)

const genFolderInput = ref(null)
const diffFolderInput = ref(null)
const genImageInput = ref(null)
const diffImageInput = ref(null)
const genFolder = ref({ files: [], images: [], skipped: 0, bytes: 0 })
const diffFolder = ref({ files: [], images: [], skipped: 0, bytes: 0 })
const genImages = ref({ files: [], skipped: 0, bytes: 0 })
const diffImages = ref({ files: [], skipped: 0, bytes: 0 })
const genPathInfo = ref(null)
const diffPathInfo = ref(null)
const pathChecking = ref(false)

const folderPreview = (f) => f.files.slice(0, 6).map(x => x.name)

const pickFolder = (which) => {
  (which === 'diff' ? diffFolderInput : genFolderInput).value?.click()
}

const revokeImageUrls = (state) => {
  (state.value?.files || []).forEach(x => { if (x.url) URL.revokeObjectURL(x.url) })
}

const clearFolder = (which) => {
  // folder.images 是原生 File，没有 objectURL，不需回收
  const target = which === 'diff' ? diffFolder : genFolder
  target.value = { files: [], images: [], skipped: 0, bytes: 0 }
}

const pickImages = (which) => {
  (which === 'diff' ? diffImageInput : genImageInput).value?.click()
}

const clearImages = (which) => {
  const target = which === 'diff' ? diffImages : genImages
  revokeImageUrls(target)
  target.value = { files: [], skipped: 0, bytes: 0 }
}

/** 手动附加的需求图片：前端先做格式/体积过滤，超额计入 skipped，不拦成错 */
const onImageSelected = (which, ev) => {
  const list = Array.from(ev.target.files || [])
  const target = which === 'diff' ? diffImages : genImages
  const picked = [...target.value.files]
  let skipped = target.value.skipped
  for (const f of list) {
    if (!isImageExt(extOf(f.name))) { skipped++; continue }
    if (!f.size || f.size > MAX_IMAGE_MB * 1024 * 1024) { skipped++; continue }
    // 同名同体积不重复添加（用户可能分多次选到同一张图）
    if (picked.some(x => x.name === f.name && x.size === f.size)) continue
    if (picked.length >= MAX_IMAGES) { skipped++; continue }
    picked.push({ file: f, name: f.name, size: f.size, url: URL.createObjectURL(f) })
  }
  target.value = { files: picked, skipped, bytes: picked.reduce((s, x) => s + x.size, 0) }
  ev.target.value = ''
}

/** 选完文件夹只在前端做格式/体积过滤，不可解析文件计入 skipped，不拦成错；
 *  图片归集到 folder.images，与文档同批上传，服务端会落到批次目录的 images/ 子目录 */
const onFolderSelected = (which, ev) => {
  const list = Array.from(ev.target.files || [])
  const docs = []
  const imgs = []
  let skipped = 0
  for (const f of list) {
    const ext = extOf(f.name)
    if (isImageExt(ext)) {
      if (!f.size || f.size > MAX_IMAGE_MB * 1024 * 1024) { skipped++; continue }
      if (imgs.length >= MAX_IMAGES) { skipped++; continue }
      imgs.push(f)
      continue
    }
    if (!ALLOWED_DOC_EXTS.includes(ext)) { skipped++; continue }
    if (!f.size || f.size > MAX_FILE_MB * 1024 * 1024) { skipped++; continue }
    docs.push(f)
  }
  const target = which === 'diff' ? diffFolder : genFolder
  target.value = {
    files: docs,
    images: imgs,
    skipped,
    bytes: docs.reduce((s, x) => s + x.size, 0),
  }
  if (!docs.length && !imgs.length && list.length) {
    ElMessage.warning(`该文件夹内 ${list.length} 个文件都无法解析，请确认含 PDF / Word / Markdown 等文档或 PNG / JPG 等图片`)
  }
  // 重置 input，保证再次选中同一目录时仍能触发 change
  ev.target.value = ''
}

/** 检测本机需求路径（服务端只读校验，不复制不删除），并回写规范化路径 */
const checkLocalPath = async (which) => {
  const form = which === 'diff' ? diffForm : genForm
  const info = which === 'diff' ? diffPathInfo : genPathInfo
  const raw = (form.value.local_path || '').trim()
  if (!raw) { ElMessage.warning('请先填写需求文件夹或文档路径'); return }
  pathChecking.value = true
  try {
    const res = await documentApi.fromPath(raw)
    info.value = res
    form.value.local_path = res.path
    const imgN = (res.image_paths || []).length
    ElMessage.success(res.is_dir
      ? `文件夹可用，共 ${res.files.length} 个需求文档` + (imgN ? `、${imgN} 张图片` : '')
      : (res.is_image ? '图片可用，将由视觉模型解读' : '文档可用'))
  } catch (e) {
    info.value = null
    ElMessage.error(e.response?.data?.detail || '路径检测失败')
  } finally {
    pathChecking.value = false
  }
}

const handleDiffFileChange = (file) => {
  const ext = extOf(file.name)
  if (!ALLOWED_DOC_EXTS.includes(ext)) {
    diffUploadError.value = `不支持的格式 ${ext}`
    diffUploadRef.value?.clearFiles()
    return
  }
  if (file.size > MAX_FILE_MB * 1024 * 1024) {
    diffUploadError.value = `文件超过 ${MAX_FILE_MB}MB`
    diffUploadRef.value?.clearFiles()
    return
  }
  diffUploadError.value = ''
  diffUploadedFile.value = file.raw
}

const openDiffDialog = (r) => {
  diffTarget.value = r
  diffStep.value = 1
  diffResult.value = null
  diffNewContent.value = ''
  diffUploadedFile.value = null
  diffUploadError.value = ''
  diffFolder.value = { files: [], images: [], skipped: 0, bytes: 0 }
  revokeImageUrls(diffImages)
  diffImages.value = { files: [], skipped: 0, bytes: 0 }
  diffPathInfo.value = null
  diffForm.value = { sourceType: 'file', document_path: '', local_path: '', content: '', image_paths: [] }
  diffDialogVisible.value = true
}

/** Step-1：上传文档 + 调 diff-check 接口 */
const doDiffCheck = async () => {
  if (!diffTarget.value) return

  let docPath = ''
  let inlineContent = ''
  let imagePaths = []
  const extraImages = diffImages.value.files

  if (diffForm.value.sourceType === 'file') {
    if (!diffUploadedFile.value && !extraImages.length) {
      ElMessage.warning('请先上传新版需求文档或选择需求图片')
      return
    }
    diffChecking.value = true
    if (diffUploadedFile.value) {
      try {
        const uploadResult = await documentApi.upload(diffUploadedFile.value)
        docPath = uploadResult.file_path || uploadResult.path || ''
      } catch (e) {
        ElMessage.error('文档上传失败: ' + (e.response?.data?.detail || e.message))
        diffChecking.value = false
        return
      }
    }
  } else if (diffForm.value.sourceType === 'folder') {
    if (!diffFolder.value.files.length && !diffFolder.value.images.length) {
      ElMessage.warning('请先选择新版需求文件夹')
      return
    }
    diffChecking.value = true
    try {
      // 文档与图片同批上传，图片落到批次目录的 images/ 子目录
      const docs = diffFolder.value.files
      const imgs = diffFolder.value.images
      const rels = [
        ...docs.map(f => f.webkitRelativePath || f.name),
        ...imgs.map(f => `images/${f.name}`),
      ]
      const up = await documentApi.uploadFolder([...docs, ...imgs], rels)
      docPath = up.path
      imagePaths = up.image_paths || []
    } catch (e) {
      ElMessage.error('文件夹上传失败: ' + (e.response?.data?.detail || e.message))
      diffChecking.value = false
      return
    }
  } else if (diffForm.value.sourceType === 'path') {
    const raw = (diffForm.value.local_path || '').trim()
    if (!raw) {
      ElMessage.warning('请填写新版需求文件夹或文档路径')
      return
    }
    diffChecking.value = true
    try {
      const imp = await documentApi.fromPath(raw)
      // 本机单张图片：走图片解读通道，不能当文档路径传下去
      if (imp.is_image) {
        imagePaths = imp.image_paths || []
      } else {
        docPath = imp.path
        imagePaths = imp.image_paths || []
      }
    } catch (e) {
      ElMessage.error('路径检测失败: ' + (e.response?.data?.detail || e.message))
      diffChecking.value = false
      return
    }
  } else {
    inlineContent = diffForm.value.content
    if (!inlineContent.trim() && !extraImages.length) {
      ElMessage.warning('请输入新版需求内容或选择需求图片')
      return
    }
    diffChecking.value = true
  }

  // 手动附加的图片单独成批上传，与文档来源合并去重后一起参与差异分析
  if (extraImages.length) {
    try {
      const up2 = await documentApi.uploadImages(extraImages.map(x => x.file))
      imagePaths = Array.from(new Set([...imagePaths, ...(up2.image_paths || [])]))
    } catch (e) {
      ElMessage.error('图片上传失败: ' + (e.response?.data?.detail || e.message))
      diffChecking.value = false
      return
    }
  }

  try {
    const res = await aiCaseApi.diffCheck(diffTarget.value.id, {
      new_document_path: docPath || undefined,
      new_content: inlineContent || undefined,
      image_paths: imagePaths,
    })

    // 图片未被正确解读时不阻断流程，但要把原因说清楚
    if (res.image_note) ElMessage.warning(res.image_note)

    if (!res.has_change) {
      ElMessage.info(res.message || '文档内容未发生变化，无需更新用例')
      diffDialogVisible.value = false
      return
    }

    // 无旧文档内容时后端会返回 diff=null，提示直接重新生成
    if (!res.diff) {
      ElMessage.warning(res.message || '旧版文档内容未保存，建议直接重新生成')
      diffDialogVisible.value = false
      return
    }

    // 保存新文档内容与图片路径，用于后续增量更新
    diffNewContent.value = inlineContent || ''
    diffForm.value.document_path = docPath
    diffForm.value.image_paths = imagePaths
    diffResult.value = res.diff
    diffStep.value = 2
  } catch (e) {
    ElMessage.error('Diff 分析失败: ' + (e.response?.data?.detail || e.message))
  } finally {
    diffChecking.value = false
  }
}

/** Step-2：确认增量更新 */
const doIncrementalUpdate = async () => {
  if (!diffTarget.value || !diffResult.value) return
  incrementalUpdating.value = true
  genPercent.value = 0
  genStage.value = '正在连接 AI...'
  connectGenWS()
  try {
    const payload = {
      diff: diffResult.value,
      ...(diffForm.value.document_path
        ? { new_document_path: diffForm.value.document_path }
        : { new_content: diffNewContent.value || diffForm.value.content }),
      // diff 阶段确定的图片路径沿用，保证增量更新的需求口径一致
      ...(diffForm.value.image_paths?.length ? { image_paths: diffForm.value.image_paths } : {}),
    }
    const result = await aiCaseApi.incrementalUpdate(diffTarget.value.id, payload)
    genPercent.value = 100
    genStage.value = `增量更新完成！共 ${result.case_count} 条有效用例`
    await new Promise(r => setTimeout(r, 600))
    ElMessage.success(`增量更新成功！共 ${result.case_count} 条有效用例`)
    diffDialogVisible.value = false
    await fetchRecords()
    const found = records.value.find(r => r.id === result.id)
    if (found) current.value = found
  } catch (e) {
    ElMessage.error('增量更新失败: ' + (e.response?.data?.detail || e.message))
  } finally {
    incrementalUpdating.value = false
    disconnectGenWS()
  }
}

const records = ref([])
const current = ref(null)
const openModules = ref(0)

// 覆盖度分析
const coverageDrawerVisible = ref(false)
const coverageData = ref(null)
const coverageTarget = ref(null)
const loadingCoverage = ref(false)

const scoreColor = (s) => s >= 70 ? '#67c23a' : s >= 40 ? '#e6a23c' : '#f56c6c'

// ── 废弃用例显示控制 ──────────────────────────────────────────────────
const showDeprecated = ref(false)   // 默认隐藏废弃用例

/** 判断整个模块是否全部废弃（所有用例都有 status=deprecated） */
const isDeprecatedModule = (mod) => {
  const cases = mod.cases || []
  return cases.length > 0 && cases.every(c => c.status === 'deprecated')
}

/** 模块内有效（非废弃）用例数 */
const activeModCaseCount = (mod) => {
  return (mod.cases || []).filter(c => c.status !== 'deprecated').length
}

/**
 * 各模块可见用例列表（按模块索引缓存）。
 * 关键：必须用 computed 而非模板里直接调用 visibleCases(mod)，
 * 否则每次组件重渲染（例如勾选触发 selectedCases 变化）都会返回全新数组引用，
 * 导致 el-table 误判数据变化而重置选择状态，表现为复选框“点了没反应”。
 */
const visibleCasesByModule = computed(() => {
  if (!current.value?.modules) return []
  return current.value.modules.map(mod =>
    showDeprecated.value ? (mod.cases || []) : (mod.cases || []).filter(c => c.status !== 'deprecated')
  )
})

/** 模块测试点数：有小点按小点计，无小点（历史扁平数据）大点自身计 1，与后端统计口径一致 */
const pointLeafCount = (mod) =>
  (mod.points || []).reduce((s, p) => s + ((p.children || []).length || 1), 0)

/** 当前记录测试点总数（测试点模式） */
const activePointCount = computed(() => {
  if (!current.value?.modules) return 0
  return current.value.modules.reduce((sum, mod) => sum + pointLeafCount(mod), 0)
})

/** 测试点场景标签 → el-tag 颜色 */
const pointSceneType = (scene) =>
  scene === '异常' ? 'danger' : scene === '边界' ? 'warning'
    : scene === '规则' || scene === '回归' ? 'info' : 'success'

/** 当前记录有效用例总数 */
const activeCaseCount = computed(() => {
  if (!current.value?.modules) return 0
  return current.value.modules.reduce((sum, mod) => {
    return sum + (mod.cases || []).filter(c => c.status !== 'deprecated').length
  }, 0)
})

/** 当前记录废弃用例总数 */
const deprecatedCaseCount = computed(() => {
  if (!current.value?.modules) return 0
  return current.value.modules.reduce((sum, mod) => {
    return sum + (mod.cases || []).filter(c => c.status === 'deprecated').length
  }, 0)
})

const showCoverage = async (r) => {
  coverageTarget.value = r
  loadingCoverage.value = true
  try {
    coverageData.value = await aiCaseApi.coverage(r.id)
    coverageDrawerVisible.value = true
  } catch (e) {
    ElMessage.error('获取覆盖度失败: ' + (e.response?.data?.detail || e.message))
  } finally {
    loadingCoverage.value = false
  }
}

// ── 需求追踪矩阵 ──────────────────────────────────────────────────────────
const tracDrawerVisible = ref(false)
const tracTarget        = ref(null)
const tracLoading       = ref(false)
const tracData          = ref(null)
const tracRequirements  = ref([])
const tracExtracting    = ref(false)
const tracMapping       = ref(false)
const tracTab           = ref('req')
const tracFilter        = ref('')
const tracPercent       = ref(0)
const tracStage         = ref('')
const tracOrphanCases   = ref([])   // 用例视角：未关联需求的用例（可操作）

// ── 需求追踪矩阵 WebSocket ──
// 任务开始时间戳，用于区分本次操作完成还是历史数据
let _extractStartTime = 0
let _mapStartTime = 0
const { connect: _tracConnect, disconnect: disconnectTracWS } = useWebSocket((msg) => {
  if (msg.type === 'trac_gen_progress') {
    // 补充用例进度走同一个 WS 频道，用 supplementing 状态区分
    if (supplementing.value) {
      supplementPercent.value = msg.percent ?? supplementPercent.value
      supplementStage.value   = msg.stage ?? supplementStage.value
      if (msg.error) {
        ElMessage.error(msg.stage || '补充用例生成失败')
        supplementing.value = false
        supplementingReqId.value = ''
        disconnectTracWS()
      }
      return
    }
    tracPercent.value = msg.percent ?? tracPercent.value
    tracStage.value   = msg.stage ?? tracStage.value
    if (msg.error) {
      ElMessage.error(msg.stage || '操作失败')
      tracExtracting.value = false
      tracMapping.value    = false
      _stopTracPoll()
      disconnectTracWS()
    }
  } else if (msg.type === 'trac_supplement_done') {
    supplementPercent.value = 100
    supplementStage.value = `已生成 ${msg.count} 条补充用例`
    supplementing.value = false
    supplementingReqId.value = ''
    gapDialogVisible.value = false
    ElMessage.success(`成功为需求 ${msg.req_id} 生成 ${msg.count} 条补充用例`)
    aiCaseApi.getTraceability(tracTarget.value.id).then(res => {
      _applyTracData(res)
    }).catch(() => {})
    aiCaseApi.getById(tracTarget.value.id).then(r => {
      const idx = records.value.findIndex(x => x.id === r.id)
      if (idx !== -1) records.value[idx] = r
      if (current.value?.id === r.id) current.value = r
    }).catch(() => {})
    disconnectTracWS()
  } else if (msg.type === 'trac_extract_done') {
    _stopTracPoll()
    // extracted_at 是服务端 UTC 时间字符串（无 Z 后缀），加 Z 让浏览器正确解析为 UTC
    const extractedStr = msg.extracted_at ? msg.extracted_at.replace(/Z?$/, 'Z') : ''
    const extractedTs  = extractedStr ? new Date(extractedStr).getTime() : Date.now()
    if (extractedTs < _extractStartTime - 5000) return   // 明显早于本次操作，忽略旧消息
    tracRequirements.value = msg.requirements || []
    tracPercent.value = 100
    tracStage.value   = `已提取 ${msg.count} 条需求，请点「重新映射」建立用例关联`
    tracExtracting.value = false
    if (!tracData.value?.ready) {
      tracData.value = null
    }
    ElMessage.success(`已提取 ${msg.count} 条需求`)
    disconnectTracWS()
  } else if (msg.type === 'trac_map_done') {
    _stopTracPoll()
    const mappedStr = msg.mapped_at ? msg.mapped_at.replace(/Z?$/, 'Z') : ''
    const mappedTs  = mappedStr ? new Date(mappedStr).getTime() : Date.now()
    if (mappedTs < _mapStartTime - 5000) return   // 明显早于本次操作，忽略旧消息
    tracPercent.value = 100
    tracStage.value   = '映射完成，正在加载矩阵...'
    tracMapping.value = false
    aiCaseApi.getTraceability(tracTarget.value.id).then(res => {
      _applyTracData(res)
      ElMessage.success('追踪矩阵已生成')
    }).catch(() => {})
    disconnectTracWS()
  }
})
// clientId 按 record_id + username 隔离，支持多用户并发不互相干扰
const _tracClientId = () => {
  const username = auth.username?.value || auth.username || 'anonymous'
  return `trac_gen_${tracTarget.value?.id || 0}_${username}`
}
const connectTracWS = () => _tracConnect(_tracClientId())

const tracStep = computed(() => {
  if (!tracRequirements.value.length) return 0
  if (!tracData.value?.ready) return 1
  return 2
})

const tracMatrixFiltered = computed(() => {
  if (!tracData.value?.matrix) return []
  if (!tracFilter.value) return tracData.value.matrix
  return tracData.value.matrix.filter(r => r.status === tracFilter.value)
})

const tracCoverageColor = (rate) =>
  rate >= 80 ? '#67c23a' : rate >= 50 ? '#e6a23c' : '#f56c6c'

const tracRowStyle = ({ row }) => {
  if (row.status === 'uncovered')    return { background: '#fff0f0' }
  if (row.status === 'insufficient') return { background: '#fffbe6' }
  return {}
}

// 统一设置矩阵数据，同步 tracOrphanCases
const _applyTracData = (res) => {
  tracData.value = res
  tracOrphanCases.value = res?.orphan_cases ? [...res.orphan_cases] : []
  // 后端始终返回 requirements 字段；映射完成时也可从 matrix 推断
  if (res?.requirements?.length) {
    tracRequirements.value = res.requirements
  } else if (res?.ready && res.matrix?.length) {
    tracRequirements.value = res.matrix.map(row => ({
      id: row.req_id, title: row.title, module: row.module
    }))
  }
}

const openTraceability = async (r) => {
  tracTarget.value = r
  tracDrawerVisible.value = true
  tracData.value = null
  tracOrphanCases.value = []
  tracRequirements.value = []
  tracTab.value = 'req'
  tracFilter.value = ''
  tracPercent.value = 0
  tracStage.value = ''
  tracLoading.value = true
  try {
    const res = await aiCaseApi.getTraceability(r.id)
    // _applyTracData 统一恢复状态；不再用 placeholder 覆盖真实需求列表
    _applyTracData(res)
  } catch (e) {
    ElMessage.error('获取追踪数据失败: ' + (e.response?.data?.detail || e.message))
  } finally {
    tracLoading.value = false
  }
}

const doExtractRequirements = async () => {
  if (!tracTarget.value) return
  _stopTracPoll()
  disconnectTracWS()
  tracExtracting.value = true
  tracMapping.value    = false
  tracPercent.value = 10
  tracStage.value = '正在启动需求提取...'
  _extractStartTime = Date.now()   // 记录本次提取开始时间
  connectTracWS()
  try {
    await aiCaseApi.extractRequirements(tracTarget.value.id)
    _startTracPoll('extract')
  } catch (e) {
    ElMessage.error('需求提取失败: ' + (e.response?.data?.detail || e.message))
    tracExtracting.value = false
    _stopTracPoll()
    disconnectTracWS()
  }
}

const doMapCases = async () => {
  if (!tracTarget.value) return
  _stopTracPoll()
  disconnectTracWS()
  tracMapping.value    = true
  tracExtracting.value = false
  tracPercent.value = 10
  tracStage.value = '正在启动用例映射...'
  _mapStartTime = Date.now()       // 记录本次映射开始时间
  connectTracWS()
  try {
    await aiCaseApi.mapCasesToReqs(tracTarget.value.id)
    _startTracPoll('map')
  } catch (e) {
    ElMessage.error('映射失败: ' + (e.response?.data?.detail || e.message))
    tracMapping.value = false
    _stopTracPoll()
    disconnectTracWS()
  }
}

// ── 追踪任务轮询兜底 ─────────────────────────────────────────────────────────
// WebSocket 断线时，定时拉接口检查任务是否已完成
let _tracPollTimer   = null   // setInterval 句柄
let _tracPollTimeout = null   // setTimeout  句柄（首次延迟）

function _startTracPoll(mode) {
  // 先清掉之前所有 timer，确保新的 mode 不会被旧 timer 干扰
  _stopTracPoll()

  const FIRST_DELAY  = 15000   // 首次延迟15秒（降低延迟，提升体验）
  const INTERVAL     = 10000   // 之后每10秒查一次
  let   attempts     = 0
  const MAX_ATTEMPTS = 45      // 最多查约7.5分钟，对齐后端 AI 提取最坏耗时（信号量等待+单次调用）

  const check = async () => {
    // 操作已被 WS 处理完成（状态已归零），轮询不应再触发任何副作用
    if (mode === 'extract' && !tracExtracting.value) { _stopTracPoll(); return }
    if (mode === 'map'     && !tracMapping.value)    { _stopTracPoll(); return }
    if (!tracTarget.value) { _stopTracPoll(); return }
    attempts++
    if (attempts > MAX_ATTEMPTS) {
      _stopTracPoll()
      tracExtracting.value = false
      tracMapping.value    = false
      ElMessage.warning('任务超时，请手动刷新')
      return
    }
    try {
      const res = await aiCaseApi.getTraceability(tracTarget.value.id)
      if (mode === 'extract') {
        // extracted_at 是服务端 UTC 字符串，加 Z 正确解析，再与本次开始时间对比
        const extractedStr = res.extracted_at ? res.extracted_at.replace(/Z?$/, 'Z') : ''
        const extractedTs  = extractedStr ? new Date(extractedStr).getTime() : 0
        if (res.extracted_at && extractedTs > _extractStartTime - 5000) {
          _stopTracPoll()
          tracExtracting.value = false
          const reqs = res.requirements?.length
            ? res.requirements
            : res.matrix?.map(r => ({ id: r.req_id, title: r.title, module: r.module }))
          tracRequirements.value = reqs?.length ? reqs : [{ id: 'placeholder' }]
          if (!tracData.value?.ready) tracData.value = null
          ElMessage.success('需求提取完成，请建立映射')
        }
      } else if (mode === 'map') {
        const mappedStr = res.mapped_at ? res.mapped_at.replace(/Z?$/, 'Z') : ''
        const mappedTs  = mappedStr ? new Date(mappedStr).getTime() : 0
        if (res.ready && mappedTs > _mapStartTime - 5000) {
          _stopTracPoll()
          tracMapping.value = false
          _applyTracData(res)
          ElMessage.success('映射完成，追踪矩阵已生成')
        }
      }
    } catch (_) {}
  }

  // 存储 setTimeout 句柄，确保 _stopTracPoll 能清掉它
  _tracPollTimeout = setTimeout(() => {
    _tracPollTimeout = null
    check()
    _tracPollTimer = setInterval(check, INTERVAL)
  }, FIRST_DELAY)
}

function _stopTracPoll() {
  if (_tracPollTimeout) { clearTimeout(_tracPollTimeout);   _tracPollTimeout = null }
  if (_tracPollTimer)   { clearInterval(_tracPollTimer);    _tracPollTimer   = null }
}

// ── 缺口分析 & 补充用例 ───────────────────────────────────────────────────────
const gapDialogVisible    = ref(false)
const gapLoading          = ref(false)
const gapData             = ref(null)
const gapRow              = ref(null)
const selectedDimensions  = ref([])
const supplementing       = ref(false)
const supplementPercent   = ref(0)
const supplementStage     = ref('')
const supplementingReqId  = ref('')

const toggleDimension = (i) => {
  const idx = selectedDimensions.value.indexOf(i)
  if (idx === -1) selectedDimensions.value.push(i)
  else selectedDimensions.value.splice(idx, 1)
}

const openGapAnalysis = async (row) => {
  gapRow.value = row
  gapData.value = null
  selectedDimensions.value = []
  gapDialogVisible.value = true
  gapLoading.value = true
  try {
    const res = await aiCaseApi.analyzeGap(tracTarget.value.id, { req_id: row.req_id })
    gapData.value = res
    // 默认全选缺失维度
    selectedDimensions.value = res.missing_dimensions.map((_, i) => i)
  } catch (e) {
    ElMessage.error('缺口分析失败: ' + (e.response?.data?.detail || e.message))
    gapDialogVisible.value = false
  } finally {
    gapLoading.value = false
  }
}

const doSupplementCases = async () => {
  if (!tracTarget.value || !gapData.value) return
  supplementing.value = true
  supplementPercent.value = 10
  supplementStage.value = '正在启动补充用例生成...'
  supplementingReqId.value = gapData.value.req_id
  // 复用 tracWS 同一频道，onMessage 里已处理 trac_supplement_done
  connectTracWS()
  try {
    const missing = selectedDimensions.value.map(i => gapData.value.missing_dimensions[i])
    await aiCaseApi.supplementCases(tracTarget.value.id, {
      req_id: gapData.value.req_id,
      missing_dimensions: missing,
    })
  } catch (e) {
    ElMessage.error('补充用例失败: ' + (e.response?.data?.detail || e.message))
    supplementing.value = false
    supplementingReqId.value = ''
    disconnectTracWS()
  }
}

// ── 用例视角：删除未关联需求的用例 ──────────────────────────────────────────
const deleteOrphanCase = async (row) => {
  try {
    await ElMessageBox.confirm(
      `确认删除用例「${row.case_id} ${row.name}」？删除后不可恢复。`,
      '删除用例', { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    )
  } catch { return }

  try {
    await aiCaseApi.deleteCase(tracTarget.value.id, row.case_id)
    // 从用例视角列表里移除
    tracOrphanCases.value = tracOrphanCases.value.filter(c => c.case_id !== row.case_id)
    // 同步刷新主列表（用例数减少）
    const r = await aiCaseApi.getById(tracTarget.value.id)
    const idx = records.value.findIndex(x => x.id === r.id)
    if (idx !== -1) records.value[idx] = r
    if (current.value?.id === r.id) current.value = r
    ElMessage.success('用例已删除')
  } catch (e) {
    ElMessage.error('删除失败: ' + (e.response?.data?.detail || e.message))
  }
}

// 生成对话框
const genDialogVisible = ref(false)
const genFormRef = ref(null)
const uploadRef = ref(null)
const uploadedFiles = ref([])   // 「上传文档」模式下已通过校验的原生 File 数组（支持多选）
const uploadError = ref('')
const generating = ref(false)
const genPercent = ref(0)
const genStage = ref('准备中...')
const genForm = ref({
  task_name: '',
  sourceType: 'file',
  document_path: '',
  local_path: '',
  content: '',
  formats: ['xmind'],
  auto_coverage_check: true,
  scope_instruction: '',
  gen_mode: 'cases',
})
const genRules = {
  task_name: [{ required: true, message: '请输入任务名称', trigger: 'blur' }],
  content: [{ required: false }],
}

// 用于中止本次 HTTP 请求（只能中止上传/提交阶段的请求，中止不了已入队的后台任务）
let _genAbortController = null
// 当前后台生成任务的 record_id：占位记录返回后才有值，取消接口靠它定位任务。
// 上传阶段还没提交后台任务时为 null，此时取消只能中止本地请求。
const _activeGenRecordId = ref(null)
// 已发出取消请求、正在等后端停下：期间按钮置 loading，避免重复点
const cancelRequested = ref(false)

// ---------- 已耗时计时 ----------
// 生成动辄十几四十分钟，写死的时间区间骗不了人，改成如实报「已经过了多久」
const genElapsedText = ref('00:00')
let _genTickTimer = null
const _fmtElapsed = (ms) => {
  const s = Math.floor(ms / 1000)
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
}
const _stopGenTimer = () => {
  if (_genTickTimer) { clearInterval(_genTickTimer); _genTickTimer = null }
}
// generating 由真转假的出口很多（生成完成 / 失败 / 收起面板 / 校验未过提前 return），
// 统一用 watch 收口，免得每处都补一次清理
watch(generating, (v) => {
  _stopGenTimer()
  if (!v) return
  const startAt = Date.now()
  genElapsedText.value = '00:00'
  _genTickTimer = setInterval(() => {
    genElapsedText.value = _fmtElapsed(Date.now() - startAt)
  }, 1000)
})

// 「收起面板」：不停任务，只把这个进度弹窗收起来，后台照常跑完并入库，
// 列表仍标「生成中」，完成/失败/取消时通过轮询更新。真取消见 cancelGenerate。
const closeGenerateTip = async () => {
  try {
    await ElMessageBox.confirm(
      '收起面板不会停止生成：任务仍在后台继续跑，用例会正常入库。' +
      '面板收起后，本页列表会一直标着「生成中」，完成或失败时会有提示。若想真正停下请点「取消生成」。',
      '生成还在进行中',
      {
        confirmButtonText: '仍然收起',
        cancelButtonText: '继续等待',
        type: 'warning',
      },
    )
  } catch {
    return  // 用户选了「继续等待」
  }
  if (_genAbortController) {
    _genAbortController.abort()
    _genAbortController = null
  }
  generating.value = false
  genPercent.value = 0
  genStage.value = '准备中...'
  disconnectGenWS()
  ElMessage.info('已收起进度提示，后台生成完成后用例会自动入库')
  genDialogVisible.value = false
}

// 「取消生成」：真取消。请求后端把状态置为 cancelling，生成侧在阶段边界与
// 每个模块开跑前查到后停下，已完成的模块与文件照常保留入库（最终状态 cancelled）。
// 协作式取消不会立刻停：正在飞的 AI 调用要等它自然返回，故这里不直接置 generating=false，
// 而是等 ai_gen_cancelled 推送（或轮询）来收尾。
const cancelGenerate = async () => {
  try {
    await ElMessageBox.confirm(
      '取消后会停止尚未开始的模块，已经生成完成的部分会保留入库（状态标为「已取消」）。' +
      '正在跑的 AI 调用会等它自然返回后才停，可能需要几十秒。确定取消吗？',
      '取消生成',
      { confirmButtonText: '确定取消', cancelButtonText: '继续生成', type: 'warning' },
    )
  } catch {
    return  // 用户选了「继续生成」
  }

  // 后台任务还没建好（还在上传阶段）：没有 record_id 可取消，直接中止本地请求即可
  if (!_activeGenRecordId.value) {
    if (_genAbortController) { _genAbortController.abort(); _genAbortController = null }
    generating.value = false
    genPercent.value = 0
    genStage.value = '准备中...'
    disconnectGenWS()
    genDialogVisible.value = false
    ElMessage.info('已取消（尚未提交后台生成任务）')
    return
  }

  cancelRequested.value = true
  genStage.value = '已收到取消请求，正在等当前模块跑完后停止...'
  try {
    await aiCaseApi.cancelGenerate(_activeGenRecordId.value)
    ElMessage.info('已请求取消，正在停止后续模块，已生成的部分会保留')
  } catch (e) {
    cancelRequested.value = false
    const status = e.response?.status
    const msg = e.response?.data?.detail || e.message || '取消失败'
    // 409 = 任务其实早已到终态（失败/完成/已取消），只是本页面没同步到：
    // 不该把它当错误吓人，而是刷新列表、收回「生成中」面板，让用户看到真实状态。
    if (status === 409) {
      ElMessage.info(msg || '该任务已结束，无需取消')
      _activeGenRecordId.value = null
      generating.value = false
      disconnectGenWS()
      await fetchRecords()
    } else {
      // 其它失败（网络等）：撤回 loading，让用户看到原因，面板保留可重试
      ElMessage.error(msg)
    }
  }
}

// 用例详情
const caseDetailVisible = ref(false)
const detailCase = ref(null)

// ---------- WebSocket（AI 生成进度） ----------
const { connect: _genConnect, disconnect: disconnectGenWS } = useWebSocket((msg) => {
  if (msg.type === 'ai_gen_progress') {
    genPercent.value = msg.percent ?? genPercent.value
    genStage.value = msg.stage ?? genStage.value
    // 生成失败时结束等待
    if (msg.error) {
      generating.value = false
      ElMessage.error(msg.stage || '生成失败')
      disconnectGenWS()
    }
  } else if (msg.type === 'ai_gen_done') {
    // 后台生成完成，刷新列表并关闭对话框
    genPercent.value = 100
    const _doneUnit = genForm.value.gen_mode === 'points' ? '个测试点' : '条用例'
    genStage.value = `完成！共 ${msg.case_count} ${_doneUnit}`
    ElMessage.success(`生成成功！共 ${msg.case_count} ${_doneUnit}`)
    // 图片未能解读时（模型不支持视觉 / 体积超限）明确提醒用户
    if (msg.image_note) ElMessage.warning(msg.image_note)
    // 需求文件夹里有文件未纳入解析时，列出文件名提醒可能遗漏需求
    if (Array.isArray(msg.skipped_files) && msg.skipped_files.length) {
      const names = msg.skipped_files.slice(0, 5).map(s => s.path).filter(Boolean)
      const more = msg.skipped_files.length > 5 ? ` 等 ${msg.skipped_files.length} 个` : ''
      ElMessage.warning({
        message: `有 ${msg.skipped_files.length} 个文件未纳入解析：${names.join('、')}${more}（详见导出 MD 的「未纳入解析的文件」）`,
        duration: 8000,
      })
    }
    generating.value = false
    cancelRequested.value = false
    _activeGenRecordId.value = null
    genDialogVisible.value = false
    fetchRecords().then(() => {
      const found = records.value.find(r => r.id === msg.record_id)
      if (found) current.value = found
    })
    disconnectGenWS()
  } else if (msg.type === 'ai_gen_cancelled') {
    // 后台已协作式停下，已生成部分已入库：不抬 100%，只结束等待
    genStage.value = msg.note ? `已取消：${msg.note}` : '已取消'
    generating.value = false
    cancelRequested.value = false
    _activeGenRecordId.value = null
    const cnt = msg.case_count || 0
    if (cnt > 0) {
      ElMessage.warning(`已取消，保留 ${cnt} 条已生成用例`)
    } else {
      ElMessage.info('已取消，未生成任何用例')
    }
    genDialogVisible.value = false
    fetchRecords().then(() => {
      const found = records.value.find(r => r.id === msg.record_id)
      if (found) current.value = found
    })
    disconnectGenWS()
  }
})
// clientId 固定为 'ai_gen'，与后端推送频道对应
const connectGenWS = () => _genConnect('ai_gen')

// ---------- 统计 ----------
const stats = computed(() => {
  const total = records.value.length
  const cases = records.value.reduce((s, r) => s + (r.case_count || 0), 0)
  const mdCount = records.value.filter(r => r.has_md).length
  const xmindCount = records.value.filter(r => r.has_xmind).length
  const xlsxCount = records.value.filter(r => r.has_xlsx).length
  return [
    { label: '生成次数', value: total, icon: 'MagicStick', bg: 'linear-gradient(135deg,#667eea,#764ba2)' },
    { label: '用例总数', value: cases, icon: 'Document', bg: 'linear-gradient(135deg,#11998e,#38ef7d)' },
    { label: 'MD 文件', value: mdCount, icon: 'Tickets', bg: 'linear-gradient(135deg,#2193b0,#6dd5ed)' },
    { label: 'XMind 文件', value: xmindCount, icon: 'Share', bg: 'linear-gradient(135deg,#f7971e,#ffd200)' },
    { label: 'Excel 文件', value: xlsxCount, icon: 'DataBoard', bg: 'linear-gradient(135deg,#43e97b,#38f9d7)' },
  ]
})

// ---------- 数据加载 ----------
// ── 生成状态轮询兜底 ──────────────────────────────────────────────────────
// 当 WebSocket 断线时，通过轮询保证 generating 状态的记录最终能更新
let _genPollTimer = null

// generating / cancelling 都算“进行中”：取消中任务还在跑（等当前模块返回），
// 轮询不能提前停，否则看不到它最终变成 cancelled。
const _isGenActive = (s) => s === 'generating' || s === 'cancelling'

function _startGenPolling() {
  if (_genPollTimer) return  // 已在轮询
  _genPollTimer = setInterval(async () => {
    const hasGenerating = records.value.some(r => _isGenActive(r.gen_status))
    if (!hasGenerating) {
      clearInterval(_genPollTimer)
      _genPollTimer = null
      return
    }
    try {
      const fresh = await aiCaseApi.list(wsStore.currentId)
      if (!fresh) return
      // 只更新状态发生变化的记录，避免整表刷新
      fresh.forEach(r => {
        const idx = records.value.findIndex(x => x.id === r.id)
        if (idx !== -1 && records.value[idx].gen_status !== r.gen_status) {
          records.value[idx] = r
          if (current.value?.id === r.id) current.value = r
          if (r.gen_status === 'done') {
            ElMessage.success(`「${r.task_name}」生成完成，共 ${r.case_count} ${r.gen_mode === 'points' ? '个测试点' : '条用例'}`)
          } else if (r.gen_status === 'failed') {
            ElMessage.error(`「${r.task_name}」生成失败`)
          } else if (r.gen_status === 'cancelled') {
            ElMessage.warning(`「${r.task_name}」已取消，保留 ${r.case_count || 0} 条已生成用例`)
          }
          // 正在生成的这条已到终态（WS 断线时的兜底）：把生成对话框从「生成中」收回，
          // 否则「取消生成」按钮会残留，用户再点就会对一个已结束的任务发取消而报 409。
          if (r.gen_status !== 'generating' && r.gen_status !== 'cancelling'
              && _activeGenRecordId.value === r.id) {
            generating.value = false
            cancelRequested.value = false
            _activeGenRecordId.value = null
            disconnectGenWS()
          }
        }
      })
      // 没有进行中的记录了，停止轮询
      if (!records.value.some(r => _isGenActive(r.gen_status))) {
        clearInterval(_genPollTimer)
        _genPollTimer = null
      }
    } catch (_) {}
  }, 5000)  // 每5秒轮询一次
}

// 请求序号：切换工作空间 / 初始化时会并发发起多次 list 请求，
// 慢的那次（往往是 currentId 还没就绪时的空结果）若后返回，会把新结果覆盖成空列表，
// 出现「详情有数据、左侧列表却空了」的错乱。用自增序号丢弃过期响应。
let _fetchRecordsSeq = 0
const fetchRecords = async () => {
  const seq = ++_fetchRecordsSeq
  try {
    const data = await aiCaseApi.list(wsStore.currentId)
    if (seq !== _fetchRecordsSeq) return   // 期间已发起更新的加载，丢弃这次过期结果
    records.value = data || []
    if (records.value.length) {
      // 当前选中记录不在新列表里（换了空间 / 被删）→ 回到列表首条，避免残留别的空间的详情
      if (!current.value || !records.value.some(r => r.id === current.value.id)) {
        current.value = records.value[0]
      }
    } else {
      current.value = null
    }
    // 有正在生成（含取消中）的记录，启动轮询兜底
    if (records.value.some(r => _isGenActive(r.gen_status))) {
      _startGenPolling()
    }
  } catch (e) {
    if (seq === _fetchRecordsSeq) ElMessage.error('加载失败: ' + (e.message || e))
  }
}

const selectRecord = (r) => {
  current.value = r
  openModules.value = 0
  selectedCases.value = {}   // 切换记录时清空勾选，避免残留跨记录的选中
}

const deleteRecord = async (r) => {
  try {
    await ElMessageBox.confirm(`确认删除「${r.task_name}」及其文件？`, '删除确认', {
      type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消',
      confirmButtonClass: 'el-button--danger'
    })
    await aiCaseApi.delete(r.id)
    ElMessage.success('删除成功')
    if (current.value?.id === r.id) current.value = null
    await fetchRecords()
  } catch (e) {
    if (e !== 'cancel') ElMessage.error('删除失败')
  }
}

// ---------- 生成 ----------
const openGenDialog = () => {
  genForm.value = { task_name: '', sourceType: 'file', document_path: '', local_path: '', content: '', formats: ['xmind'], auto_coverage_check: true, scope_instruction: '', gen_mode: 'cases' }
  uploadError.value = ''
  uploadedFiles.value = []
  uploadRef.value?.clearFiles?.()
  genFolder.value = { files: [], images: [], skipped: 0, bytes: 0 }
  revokeImageUrls(genImages)
  genImages.value = { files: [], skipped: 0, bytes: 0 }
  genPathInfo.value = null
  genDialogVisible.value = true
}

const handleFileChange = (file, fileList) => {
  const ext = extOf(file.name)
  const rawSize = file.raw?.size || file.size || 0
  if (!ALLOWED_DOC_EXTS.includes(ext)) {
    uploadError.value = `不支持的格式 ${ext}（${file.name}）`
    uploadRef.value?.handleRemove(file)
    _rebuildUploadedFiles()
    return
  }
  if (rawSize > MAX_FILE_MB * 1024 * 1024) {
    uploadError.value = `${file.name} 超过 ${MAX_FILE_MB}MB`
    uploadRef.value?.handleRemove(file)
    _rebuildUploadedFiles()
    return
  }
  uploadError.value = ''
  _rebuildUploadedFiles(fileList)
}

const handleFileRemove = (_file, fileList) => {
  _rebuildUploadedFiles(fileList)
}

// 从 el-upload 的当前列表（或传入 fileList）重建已校验的原生文件数组；
// 不传 fileList 时回退读取组件内部 uploadFiles，保证与界面显示一致。
const _rebuildUploadedFiles = (fileList) => {
  const list = fileList || uploadRef.value?.uploadFiles || []
  uploadedFiles.value = list
    .filter(f => f.raw && ALLOWED_DOC_EXTS.includes(extOf(f.name))
      && (f.raw.size || 0) <= MAX_FILE_MB * 1024 * 1024)
    .map(f => f.raw)
}

// 切到「测试点」：Excel 不适用，去掉 excel 勾选。
// 自动覆盖补充对测试点同样适用（后端会补测试点而非用例），保持默认开启，不再强制关闭。
const onGenModeChange = (val) => {
  if (val === 'points') {
    genForm.value.formats = genForm.value.formats.filter(f => f !== 'excel')
    if (!genForm.value.formats.length) genForm.value.formats = ['xmind']
  }
}

const doGenerate = async () => {
  await genFormRef.value?.validate()
  if (genForm.value.formats.length === 0) {
    ElMessage.warning('请至少选择一种输出格式')
    return
  }

  generating.value = true
  genPercent.value = 0
  genStage.value = '准备中...'
  cancelRequested.value = false
  _activeGenRecordId.value = null
  _genAbortController = new AbortController()
  connectGenWS()

  try {
    let docPath = ''
    let imagePaths = []
    const extraImages = genImages.value.files

    if (genForm.value.sourceType === 'file') {
      const files = uploadedFiles.value
      if (!files.length && !extraImages.length) {
        ElMessage.warning('请先上传需求文档或选择需求图片')
        generating.value = false
        return
      }
      if (files.length === 1) {
        genPercent.value = 5
        genStage.value = '正在上传文档...'
        const uploadResult = await documentApi.upload(files[0])
        docPath = uploadResult.file_path || uploadResult.path || ''
      } else if (files.length > 1) {
        // 多文档：走批次目录上传，后端 parse_directory 合并为一份需求
        genPercent.value = 5
        genStage.value = `正在上传 ${files.length} 个文档...`
        const up = await documentApi.uploadFolder(files, files.map(f => f.name))
        docPath = up.path
        imagePaths = up.image_paths || []
      }
    } else if (genForm.value.sourceType === 'folder') {
      if (!genFolder.value.files.length && !genFolder.value.images.length) {
        ElMessage.warning('请先选择需求文件夹')
        generating.value = false
        return
      }
      genPercent.value = 5
      genStage.value = `正在上传需求文件夹（${genFolder.value.files.length} 个文档、${genFolder.value.images.length} 张图片）...`
      // 文档与图片同批上传，图片在服务端落到批次目录的 images/ 子目录
      const docs = genFolder.value.files
      const imgs = genFolder.value.images
      const rels = [
        ...docs.map(f => f.webkitRelativePath || f.name),
        ...imgs.map(f => `images/${f.name}`),
      ]
      const up = await documentApi.uploadFolder([...docs, ...imgs], rels)
      docPath = up.path
      imagePaths = up.image_paths || []
      if (up.skipped?.length) {
        ElMessage.info(`已忽略 ${up.skipped.length} 个不可解析文件`)
      }
    } else if (genForm.value.sourceType === 'path') {
      const raw = (genForm.value.local_path || '').trim()
      if (!raw) {
        ElMessage.warning('请填写需求文件夹或文档路径')
        generating.value = false
        return
      }
      genPercent.value = 5
      genStage.value = '正在读取本机需求目录...'
      const imp = await documentApi.fromPath(raw)
      // 本机单张图片不能当作文档路径传递
      if (imp.is_image) {
        imagePaths = imp.image_paths || []
      } else {
        docPath = imp.path
        imagePaths = imp.image_paths || []
      }
    }

    // 手动选的图片单独成批上传，与文档来源合并去重后一起送入需求分析
    if (extraImages.length) {
      genPercent.value = 5
      genStage.value = `正在上传 ${extraImages.length} 张需求图片...`
      const up2 = await documentApi.uploadImages(extraImages.map(x => x.file))
      imagePaths = Array.from(new Set([...imagePaths, ...(up2.image_paths || [])]))
    }

    if (!docPath && !(genForm.value.content || '').trim() && !imagePaths.length) {
      ElMessage.warning('请至少提供需求文档、需求文字或需求图片')
      generating.value = false
      return
    }

    // 测试点模式：不产 Excel；自动覆盖补充对两种模式都按开关透传（后端分派补用例/补测试点）
    const _isPoints = genForm.value.gen_mode === 'points'
    const payload = {
      task_name: genForm.value.task_name,
      gen_mode: genForm.value.gen_mode,
      formats: _isPoints ? genForm.value.formats.filter(f => f !== 'excel') : genForm.value.formats,
      workspace_id: wsStore.currentId || null,
      auto_coverage_check: genForm.value.auto_coverage_check,
      ...(docPath
        ? { document_path: docPath }
        : { content: genForm.value.content }),
      image_paths: imagePaths,
    }
    // 仅填了范围指令时才携带，留空走原有全量链路
    const scope = (genForm.value.scope_instruction || '').trim()
    if (scope) payload.scope_instruction = scope

    // 后台任务模式：接口立即返回占位记录（gen_status=generating），
    // 后续通过 WebSocket 的 ai_gen_done / ai_gen_cancelled 事件得知真正完成或取消
    const placeholder = await aiCaseApi.generate(payload, _genAbortController.signal)
    // 记下 record_id：取消接口靠它定位后台任务（在此之前取消只能中止上传）
    if (placeholder && placeholder.id) {
      _activeGenRecordId.value = placeholder.id
    }
    genPercent.value = 10
    genStage.value = '后台生成中，请稍候...'
    // 先把占位记录加入列表（显示"生成中"状态），等 ai_gen_done 时再刷新
    if (placeholder && placeholder.id) {
      await fetchRecords()
    }
    // 不关对话框，等 ws 的 ai_gen_done / ai_gen_cancelled 再关
  } catch (e) {
    // AbortError 是用户主动取消，不显示错误
    if (e.name === 'CanceledError' || e.name === 'AbortError' || e.code === 'ERR_CANCELED') {
      generating.value = false
      disconnectGenWS()
      return
    }
    const msg = e.response?.data?.detail || e.message || '生成失败'
    ElMessage.error(msg)
    generating.value = false
    disconnectGenWS()
  }
}

// ---------- 下载 ----------
const _DL_MIME = {
  md: 'text/markdown;charset=utf-8',
  xmind: 'application/octet-stream',
  xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
}
const _DL_EXT = { md: '.md', xmind: '.xmind', xlsx: '.xlsx' }
const downloading = ref('')   // 'md' | 'xmind' | ''

/** 取回文件流再触发下载：不能 window.open，不带 Authorization 会被后端当成未登录（401） */
const download = async (record, format) => {
  if (!record || downloading.value) return
  downloading.value = format
  try {
    const blob = await aiCaseApi.downloadBlob(record.id, format)
    const name = `${(record.task_name || `用例_${record.id}`).replace(/[/\\]/g, '_')}${_DL_EXT[format] || ''}`
    const url = URL.createObjectURL(new Blob([blob], { type: _DL_MIME[format] || 'application/octet-stream' }))
    const a = document.createElement('a')
    a.href = url
    a.download = name
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    setTimeout(() => URL.revokeObjectURL(url), 10000)
    ElMessage.success(`已开始下载：${name}`)
  } catch (e) {
    ElMessage.error(`${(format || '').toUpperCase()} 下载失败：${await readApiError(e)}`)
  } finally {
    downloading.value = ''
  }
}

const exportingExcel = ref(false)
const downloadExcel = async (record) => {
  exportingExcel.value = true
  try {
    const blob = await aiCaseApi.exportExcel(record.id)
    const name = (record.task_name || `用例_${record.id}`).replace(/[/\\]/g, '_') + '.xlsx'
    const url = URL.createObjectURL(new Blob([blob], {
      type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    }))
    const a = document.createElement('a')
    a.href = url
    a.download = name
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    setTimeout(() => URL.revokeObjectURL(url), 10000)
    ElMessage.success(`Excel 导出成功：${name}`)
  } catch (e) {
    ElMessage.error('Excel 导出失败：' + await readApiError(e))
  } finally {
    exportingExcel.value = false
  }
}

// ---------- 用例详情 ----------
const viewCase = (row) => {
  detailCase.value = row
  caseDetailVisible.value = true
}

// ---------- 新建 / 编辑单条用例 ----------
const caseFormVisible = ref(false)
const caseFormMode = ref('add')           // 'add' | 'edit'
const caseFormSaving = ref(false)
const caseFormRef = ref(null)
const editingCaseId = ref('')             // 编辑时记录原始 case id
const editingModuleName = ref('')         // 编辑时记录原始所属模块

const defaultCaseForm = () => ({
  name: '',
  module: '',
  priority: 'P1',
  type: '功能测试',
  case_type: '正向',
  test_method: '',
  preconditions: '',
  stepsText: '',
  expected: '',
})
const caseForm = ref(defaultCaseForm())
const caseFormRules = {
  name:     [{ required: true, message: '请输入用例名称', trigger: 'blur' }],
  module:   [{ required: true, message: '请选择或输入所属模块', trigger: 'blur' }],
  priority: [{ required: true, message: '请选择优先级', trigger: 'change' }],
  stepsText:[{ required: true, message: '请输入测试步骤', trigger: 'blur' }],
  expected: [{ required: true, message: '请输入预期结果', trigger: 'blur' }],
}

/** 步骤文本 → 步骤数组（去掉行首 "1." "1、" "- " 等前缀） */
const stepsTextToArray = (text) =>
  (text || '')
    .split('\n')
    .map(l => l.replace(/^[\s\d]+[.、。\-\s]+/, '').trim())
    .filter(Boolean)

const openAddCase = () => {
  if (!current.value) return
  caseForm.value = defaultCaseForm()
  // 默认填入第一个模块名
  caseForm.value.module = current.value.modules?.[0]?.name || ''
  caseFormMode.value = 'add'
  editingCaseId.value = ''
  caseFormVisible.value = true
}

const openEditCase = (row, moduleName) => {
  caseForm.value = {
    name: row.name || '',
    module: moduleName || '',
    priority: row.priority || 'P1',
    type: row.type || '功能测试',
    case_type: row.case_type || '正向',
    test_method: row.test_method || '',
    preconditions: row.preconditions || '',
    stepsText: Array.isArray(row.steps) ? row.steps.join('\n') : (row.steps || ''),
    expected: row.expected || '',
  }
  editingCaseId.value = row.id
  editingModuleName.value = moduleName
  caseFormMode.value = 'edit'
  caseFormVisible.value = true
}

const saveCaseForm = async () => {
  await caseFormRef.value?.validate()
  caseFormSaving.value = true
  const payload = {
    name:         caseForm.value.name,
    module:       caseForm.value.module,
    priority:     caseForm.value.priority,
    type:         caseForm.value.type,
    case_type:    caseForm.value.case_type,
    test_method:  caseForm.value.test_method,
    preconditions: caseForm.value.preconditions,
    steps:        stepsTextToArray(caseForm.value.stepsText),
    expected:     caseForm.value.expected,
  }
  try {
    let result
    if (caseFormMode.value === 'add') {
      result = await aiCaseApi.addCase(current.value.id, payload)
      ElMessage.success('用例新建成功')
    } else {
      result = await aiCaseApi.updateCase(current.value.id, editingCaseId.value, payload)
      ElMessage.success('用例更新成功')
    }
    caseFormVisible.value = false
    // 用返回的最新数据刷新 current
    current.value = result
    // 同步更新 records 列表中的对应项
    const idx = records.value.findIndex(r => r.id === result.id)
    if (idx !== -1) records.value[idx] = result
  } catch (e) {
    ElMessage.error((e.response?.data?.detail || e.message || '保存失败'))
  } finally {
    caseFormSaving.value = false
  }
}

const deleteCaseItem = async (row, moduleName) => {
  try {
    await ElMessageBox.confirm(
      `确认删除用例「${row.name}」？此操作不可恢复。`,
      '删除确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消', confirmButtonClass: 'el-button--danger' }
    )
    const result = await aiCaseApi.deleteCase(current.value.id, row.id)
    ElMessage.success('用例已删除')
    current.value = result
    const idx = records.value.findIndex(r => r.id === result.id)
    if (idx !== -1) records.value[idx] = result
  } catch (e) {
    if (e !== 'cancel') ElMessage.error(e.response?.data?.detail || e.message || '删除失败')
  }
}

// ---------- 测试点新增 / 编辑 / 删除（大点+小点） ----------
const pointFormVisible = ref(false)
const pointFormMode = ref('addBig')       // addBig | editBig | addChild | editChild
const pointFormSaving = ref(false)
const pointFormRef = ref(null)
const pointForm = ref({ module: '', text: '', scene: '正向', pointId: '', parentId: '', parentText: '', hasChildren: false })
const pointFormRules = {
  text:   [{ required: true, message: '请输入测试点内容', trigger: 'blur' }],
  module: [{ required: true, message: '请选择或输入所属模块', trigger: 'blur' }],
}
const pointFormTitle = computed(() => ({
  addBig: '新增大点', editBig: '编辑大点', addChild: '新增小点', editChild: '编辑小点',
}[pointFormMode.value] || '测试点'))
// 大点带小点时是分组主题，场景由小点承载，不展示场景选择
const pointSceneVisible = computed(() =>
  pointFormMode.value !== 'editBig' || !pointForm.value.hasChildren)

const openAddBigPoint = (moduleName) => {
  pointForm.value = { module: moduleName || current.value?.modules?.[0]?.name || '', text: '', scene: '正向', pointId: '', parentId: '', parentText: '', hasChildren: false }
  pointFormMode.value = 'addBig'
  pointFormVisible.value = true
}
const openEditBigPoint = (p, moduleName) => {
  pointForm.value = { module: moduleName, text: p.text || '', scene: p.scene || '正向', pointId: p.id, parentId: '', parentText: '', hasChildren: !!(p.children || []).length }
  pointFormMode.value = 'editBig'
  pointFormVisible.value = true
}
const openAddChildPoint = (p, moduleName) => {
  pointForm.value = { module: moduleName, text: '', scene: '正向', pointId: '', parentId: p.id, parentText: `${p.id} ${p.text}`, hasChildren: true }
  pointFormMode.value = 'addChild'
  pointFormVisible.value = true
}
const openEditChildPoint = (c, p, moduleName) => {
  pointForm.value = { module: moduleName, text: c.text || '', scene: c.scene || '正向', pointId: c.id, parentId: p.id, parentText: `${p.id} ${p.text}`, hasChildren: true }
  pointFormMode.value = 'editChild'
  pointFormVisible.value = true
}

/** 用后端返回的最新记录刷新预览与左侧列表（与用例 CRUD 同构） */
const _applyPointResult = (result) => {
  current.value = result
  const idx = records.value.findIndex(r => r.id === result.id)
  if (idx !== -1) records.value[idx] = result
}

const savePointForm = async () => {
  await pointFormRef.value?.validate()
  pointFormSaving.value = true
  const f = pointForm.value
  try {
    let result
    if (pointFormMode.value === 'addBig') {
      result = await aiCaseApi.addPoint(current.value.id, { module: f.module, text: f.text, scene: f.scene })
      ElMessage.success('大点已新增')
    } else if (pointFormMode.value === 'addChild') {
      result = await aiCaseApi.addPoint(current.value.id, { module: f.module, parent_id: f.parentId, text: f.text, scene: f.scene })
      ElMessage.success('小点已新增')
    } else if (pointFormMode.value === 'editBig') {
      const payload = f.hasChildren ? { text: f.text } : { text: f.text, scene: f.scene }
      result = await aiCaseApi.updatePoint(current.value.id, f.pointId, payload, f.module)
      ElMessage.success('大点已更新')
    } else {
      result = await aiCaseApi.updatePoint(current.value.id, f.pointId, { text: f.text, scene: f.scene }, f.module)
      ElMessage.success('小点已更新')
    }
    pointFormVisible.value = false
    _applyPointResult(result)
  } catch (e) {
    ElMessage.error(e.response?.data?.detail || e.message || '保存失败')
  } finally {
    pointFormSaving.value = false
  }
}

const deletePointItem = async (p, moduleName, isChild) => {
  const kidCount = (p.children || []).length
  const msg = isChild
    ? `确认删除小点「${p.text}」？此操作不可恢复。`
    : kidCount
      ? `确认删除大点「${p.text}」及其 ${kidCount} 个小点？此操作不可恢复。`
      : `确认删除测试点「${p.text}」？此操作不可恢复。`
  try {
    await ElMessageBox.confirm(msg, '删除确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消', confirmButtonClass: 'el-button--danger' })
    const result = await aiCaseApi.deletePoint(current.value.id, p.id, moduleName)
    ElMessage.success('测试点已删除')
    _applyPointResult(result)
  } catch (e) {
    if (e !== 'cancel') ElMessage.error(e.response?.data?.detail || e.message || '删除失败')
  }
}

// ---------- 模块用例多选 ----------
const selectedCases = ref({})  // { [moduleIndex]: row[] }
const batchDeletingAll = ref(false)

// 各模块表格实例（用于跨模块「清空选择」时同步取消复选框勾选）
const _modTableRefs = {}
const setModTableRef = (mi, el) => {
  if (el) _modTableRefs[mi] = el
  else delete _modTableRefs[mi]
}

/** 跨模块累计选中的用例总数 */
const totalSelected = computed(() =>
  Object.values(selectedCases.value).reduce((n, rows) => n + (rows?.length || 0), 0)
)

const onSelectionChange = (moduleIndex, rows) => {
  selectedCases.value = { ...selectedCases.value, [moduleIndex]: rows }
}

/** 清空所有模块的勾选状态 */
const clearAllSelection = () => {
  Object.values(_modTableRefs).forEach(t => t?.clearSelection?.())
  selectedCases.value = {}
}

/** 跨模块批量删除：一次性删除所有模块中勾选的用例 */
const batchDeleteAllSelected = async () => {
  if (!current.value) return
  const entries = Object.entries(selectedCases.value)
    .map(([mi, rows]) => ({
      mod: current.value.modules?.[Number(mi)],
      rows: rows || [],
    }))
    .filter(e => e.rows.length)
  if (!entries.length) return

  const total = entries.reduce((n, e) => n + e.rows.length, 0)
  const detail = entries.map(e => `「${e.mod?.name || '未知模块'}」${e.rows.length} 条`).join('、')
  try {
    await ElMessageBox.confirm(
      `确认跨模块批量删除选中的 ${total} 条用例（${detail}）？此操作不可恢复。`,
      '批量删除确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消', confirmButtonClass: 'el-button--danger' }
    )
  } catch { return }  // 用户取消

  batchDeletingAll.value = true
  try {
    let result
    for (const e of entries) {
      for (const row of e.rows) {
        result = await aiCaseApi.deleteCase(current.value.id, row.id)
      }
    }
    ElMessage.success(`已删除 ${total} 条用例`)
    clearAllSelection()
    if (result) {
      current.value = result
      const idx = records.value.findIndex(r => r.id === result.id)
      if (idx !== -1) records.value[idx] = result
    }
  } catch (e) {
    ElMessage.error(e.response?.data?.detail || e.message || '删除失败')
  } finally {
    batchDeletingAll.value = false
  }
}

const batchDeleteCases = async (moduleIndex, moduleName) => {
  const rows = selectedCases.value[moduleIndex] || []
  if (!rows.length) return
  try {
    await ElMessageBox.confirm(
      `确认删除「${moduleName}」中选中的 ${rows.length} 条用例？此操作不可恢复。`,
      '批量删除确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消', confirmButtonClass: 'el-button--danger' }
    )
    let result
    for (const row of rows) {
      result = await aiCaseApi.deleteCase(current.value.id, row.id)
    }
    ElMessage.success(`已删除 ${rows.length} 条用例`)
    selectedCases.value = { ...selectedCases.value, [moduleIndex]: [] }
    if (result) {
      current.value = result
      const idx = records.value.findIndex(r => r.id === result.id)
      if (idx !== -1) records.value[idx] = result
    }
  } catch (e) {
    if (e !== 'cancel') ElMessage.error(e.response?.data?.detail || e.message || '删除失败')
  }
}


const formatDate = (str) => {
  if (!str) return ''
  try {
    const utc = /[Z+]/.test(str) ? str : str + 'Z'
    return new Date(utc).toLocaleString('zh-CN', { hour12: false })
  } catch { return str }
}

watch(() => wsStore.currentId, () => { fetchRecords() })
// 等 App.vue 完成工作空间初始化（restoreFromSession + 自动选空间）后再首拉，
// 否则首屏会以 currentId=null 发起请求，普通用户拿到空列表并与后续加载产生竞态。
onMounted(async () => {
  await wsStore.waitReady()
  fetchRecords()
})
onUnmounted(() => {
  if (_genPollTimer)  { clearInterval(_genPollTimer);  _genPollTimer  = null }
  if (_tracPollTimer) { clearInterval(_tracPollTimer); _tracPollTimer = null }
  _stopGenTimer()
})
</script>

<style scoped>
.ai-cases-page { padding: 0; }

/* 统计栏 */
.stats-bar {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 16px;
  margin-bottom: 20px;
}
.stat-card {
  display: flex;
  align-items: center;
  padding: 18px 20px;
  border-radius: 10px;
  color: #fff;
  gap: 14px;
}
.stat-num { font-size: 30px; font-weight: 700; }
.stat-label { font-size: 13px; opacity: .9; margin-top: 2px; }

/* 列表 */
.list-card { min-height: 500px; }
.card-header { display: flex; justify-content: space-between; align-items: center; }
.empty-box { display: flex; justify-content: center; align-items: center; min-height: 300px; }
.record-list { max-height: 620px; overflow-y: auto; }
.record-item {
  padding: 12px;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  margin-bottom: 8px;
  cursor: pointer;
  transition: all .2s;
}
.record-item:hover { border-color: #409eff; box-shadow: 0 2px 8px rgba(64,158,255,.12); }
.record-item.active { border-color: #409eff; background: #ecf5ff; }
.record-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px; }
.record-name { font-weight: 600; font-size: 14px; flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.record-actions { display: flex; align-items: center; gap: 2px; flex-shrink: 0; }

.record-meta { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.record-count { font-size: 12px; color: #409eff; }
.record-date { font-size: 12px; color: #909399; margin-left: auto; }

/* 模块统计工具栏 */
.modules-toolbar {
  display: flex;
  align-items: center;
  padding: 6px 4px 10px;
  font-size: 13px;
  color: #606266;
}
.modules-stat { flex: 1; }

/* 跨模块批量删除工具栏 */
.batch-del-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: 12px;
  flex-shrink: 0;
}
.batch-del-count {
  font-size: 12px;
  font-weight: 600;
  color: #f56c6c;
}

/* 废弃模块折叠项整体置灰 */
.deprecated-module { opacity: 0.65; }
.text-deprecated { text-decoration: line-through; color: #c0c4cc; }

/* 废弃行背景 */
:deep(.row-deprecated td) {
  background: #fafafa !important;
  color: #c0c4cc;
}

/* 右侧详情头：两行布局 */
.detail-header {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.detail-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
}
.detail-task-name {
  font-size: 15px;
  color: #303133;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 400px;
}
.detail-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.btn-group {
  display: flex;
  align-items: center;
  gap: 6px;
}
.btn-group + .btn-group {
  padding-left: 12px;
  border-left: 1px solid #e4e7ed;
}
.modules-preview { max-height: 560px; overflow-y: auto; }
.points-preview { max-height: 560px; overflow-y: auto; }
.mod-title { display: flex; align-items: center; gap: 8px; font-weight: 600; }
.mod-badge { margin-left: 4px; }
.point-list { display: flex; flex-direction: column; gap: 6px; padding: 2px 4px; }
.point-item { display: flex; align-items: baseline; gap: 8px; font-size: 13px; line-height: 1.6; }
.point-id { color: #909399; font-variant-numeric: tabular-nums; flex-shrink: 0; }
.point-text { color: #303133; }
/* 大点+小点两级结构：大点加粗做分组头，小点缩进并带左侧引导线 */
.point-group { display: flex; flex-direction: column; gap: 4px; }
.point-parent .point-text { font-weight: 600; }
.point-child-count { color: #c0c4cc; font-size: 12px; flex-shrink: 0; }
.point-children { display: flex; flex-direction: column; gap: 4px; margin-left: 14px; padding-left: 12px; border-left: 2px solid #e4e7ed; }
/* 行内操作靠右，按钮压缩尺寸不撑高测试点行 */
.point-actions { margin-left: auto; flex-shrink: 0; display: inline-flex; gap: 4px; }
.point-actions .el-button { padding: 0; height: auto; font-size: 12px; }

/* 覆盖度分析抽屉 */
.coverage-panel { padding: 0 4px; }
.score-block { display: flex; align-items: center; gap: 20px; padding: 8px 0; }
.score-meta { display: flex; flex-direction: column; gap: 4px; }
.score-title { font-size: 16px; font-weight: 600; }
.score-total { color: #909399; font-size: 13px; }
.score-name { color: #606266; font-size: 12px; max-width: 200px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.section-title { font-weight: 600; margin: 4px 0 10px; color: #303133; }
.method-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.method-item { display: flex; align-items: center; gap: 6px; font-size: 13px; padding: 6px 8px; border-radius: 6px; }
.method-item.covered { background: #f0f9eb; color: #67c23a; }
.method-item.missing { background: #f5f5f5; color: #909399; }
.type-bars, .priority-bars { display: flex; flex-direction: column; gap: 8px; }
.priority-row { display: flex; align-items: center; }
.type-label { width: 72px; font-size: 12px; color: #606266; flex-shrink: 0; }
.count-label { width: 38px; text-align: right; color: #606266; font-size: 13px; }
.suggestions { padding-left: 18px; margin: 4px 0; }
.suggestions li { line-height: 1.8; color: #606266; font-size: 13px; }
.zero-warn { color: #f56c6c; font-weight: 600; }
.coverage-empty { display: flex; justify-content: center; align-items: center; height: 200px; }

/* 需求追踪矩阵 */
.trac-panel { padding: 0 4px; }
.trac-guide { padding: 16px 0; }
.trac-progress-box { padding: 20px 0; text-align: center; }
.trac-stage-text { color: #666; font-size: 13px; margin-top: 10px; }
.trac-summary { background: #f8f9fa; border-radius: 8px; padding: 16px; margin-bottom: 16px; }
.trac-stats { display: flex; gap: 16px; margin-top: 8px; }
.trac-stat { text-align: center; flex: 1; }
.trac-stat .num { display: block; font-size: 24px; font-weight: 700; color: #303133; }
.trac-stat .lbl { font-size: 12px; color: #909399; }
.trac-stat.ok .num  { color: #67c23a; }
.trac-stat.warn .num { color: #e6a23c; }
.trac-stat.bad .num  { color: #f56c6c; }

/* 缺口分析对话框 */
.gap-req-info { padding: 8px 0 12px; border-bottom: 1px solid #f0f0f0; margin-bottom: 12px; }
.gap-dimensions { display: flex; flex-direction: column; gap: 8px; max-height: 320px; overflow-y: auto; }
.gap-dim-item { border: 1px solid #e4e7ed; border-radius: 6px; padding: 10px 12px; cursor: pointer; transition: all .2s; }
.gap-dim-item:hover { border-color: #409eff; }
.gap-dim-item.selected { border-color: #409eff; background: #ecf5ff; }
.gap-dim-header { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
.gap-dim-name { font-weight: 600; font-size: 13px; }
.gap-dim-reason { font-size: 12px; color: #666; margin: 4px 0; }
.gap-dim-examples { margin-top: 4px; }
.gap-progress { margin-top: 16px; padding: 12px; background: #f8f9fa; border-radius: 6px; }

/* 生成对话框 */
.generating-tip {
  padding: 14px 16px;
  background: #ecf5ff;
  border-radius: 8px;
  margin-top: 10px;
  border: 1px solid #d9ecff;
}
.gen-progress-header {
  display: flex;
  align-items: center;
  gap: 8px;
  color: #409eff;
  font-size: 14px;
  margin-bottom: 2px;
}
.gen-stage-text { flex: 1; }
.gen-elapsed { font-size: 12px; color: #909399; flex-shrink: 0; font-variant-numeric: tabular-nums; }
.gen-pct { font-weight: 700; font-size: 15px; }
.spin { animation: spin 1s linear infinite; flex-shrink: 0; }
@keyframes spin { from { transform: rotate(0deg) } to { transform: rotate(360deg) } }

/* 用例详情 */
.detail-section-title {
  font-size: 13px; font-weight: 600; color: #303133;
  border-left: 3px solid #409eff; padding-left: 8px; margin-bottom: 8px;
}
.step-list { padding-left: 20px; }
.step-list li { padding: 3px 0; font-size: 13px; color: #606266; }
.expected-box {
  background: #f0f9eb; border: 1px solid #e1f3d8;
  border-radius: 4px; padding: 10px 14px;
  font-size: 13px; color: #67c23a;
}
/* 用例变更标记 */
.case-deprecated { text-decoration: line-through; color: #c0c4cc; }

/* Diff 统计卡片 */
.diff-stat-box {
  text-align: center;
  padding: 10px 6px;
  border-radius: 8px;
  border: 1px solid transparent;
}
.diff-stat-num  { font-size: 24px; font-weight: 700; }
.diff-stat-label { font-size: 12px; margin-top: 2px; }
.diff-changed   { background: #fdf6ec; border-color: #f5dab1; color: #e6a23c; }
.diff-added     { background: #f0f9eb; border-color: #b3e19d; color: #67c23a; }
.diff-removed   { background: #fef0f0; border-color: #fbc4c4; color: #f56c6c; }
.diff-unchanged { background: #f5f7fa; border-color: #dcdfe6; color: #909399; }

/* Diff 模块列表行 */
.diff-module-row {
  padding: 5px 8px;
  font-size: 13px;
  border-radius: 4px;
  margin-bottom: 4px;
}
.diff-changed-row  { background: #fdf6ec; }
.diff-added-row    { background: #f0f9eb; }
.diff-removed-row  { background: #fef0f0; text-decoration: line-through; color: #c0c4cc; }

/* 需求图片缩略图 */
.image-thumb-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 6px;
}
.image-thumb {
  width: 62px;
  height: 62px;
  border-radius: 4px;
  border: 1px solid #dcdfe6;
  background: #f5f7fa;
  flex-shrink: 0;
}
/* 生成弹窗：标签旁的说明收进悬浮 tooltip，避免长段灰字把弹窗撑得过高 */
.lbl-tip { display: inline-flex; align-items: center; gap: 3px; white-space: nowrap; }
.hint-icon { color: #a8abb2; cursor: help; font-size: 14px; }
.hint-icon:hover { color: #409eff; }
</style>
