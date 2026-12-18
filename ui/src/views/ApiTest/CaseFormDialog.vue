<template>
  <el-dialog
    v-model="visible"
    :title="editingCase?.id ? '编辑用例' : (editingCase ? '复制为新用例' : '新建用例')"
    width="640px"
    @open="handleOpen"
  >
    <el-form :model="form" label-width="90px" size="small">
      <el-form-item label="用例名称" required>
        <el-input v-model="form.name" />
      </el-form-item>
      <el-form-item label="接口描述">
        <el-input v-model="form.description" placeholder="描述该接口的用途（同路径用例共享）" />
      </el-form-item>
      <el-row :gutter="12">
        <el-col :span="8">
          <el-form-item label="HTTP方法">
            <el-select v-model="form.method" style="width:100%">
              <el-option v-for="m in ['GET','POST','PUT','DELETE','PATCH']" :key="m" :label="m" :value="m" />
            </el-select>
          </el-form-item>
        </el-col>
        <el-col :span="16">
          <el-form-item label="路径">
            <el-input v-model="form.path" placeholder="/users/{id}" />
          </el-form-item>
        </el-col>
      </el-row>
      <el-row :gutter="12">
        <el-col :span="12">
          <el-form-item label="模块">
            <el-autocomplete
              v-model="form.module"
              :fetch-suggestions="queryModules"
              placeholder="选择或输入模块名"
              style="width:100%"
              clearable
            />
          </el-form-item>
        </el-col>
        <el-col :span="8">
          <el-form-item label="优先级">
            <el-select v-model="form.priority" style="width:100%">
              <el-option label="P0" value="P0" />
              <el-option label="P1" value="P1" />
              <el-option label="P2" value="P2" />
            </el-select>
          </el-form-item>
        </el-col>
        <el-col :span="8" v-if="environments.length">
          <el-form-item label="执行环境">
            <el-select v-model="form.env_name" clearable placeholder="跟随项目默认" style="width:100%">
              <el-option v-for="env in environments" :key="env.name" :label="env.name" :value="env.name" />
            </el-select>
          </el-form-item>
        </el-col>
        <el-col :span="8">
          <el-form-item label="超时(ms)">
            <el-input-number v-model="form.timeout_ms" :min="500" :max="300000" :step="1000"
              controls-position="right" style="width:100%"
              placeholder="留空=默认30s" :precision="0" />
          </el-form-item>
        </el-col>
      </el-row>

      <!-- 数据驱动数据集：绑定后单测执行自动按行遍历，不再需要单独的数据驱动弹窗 -->
      <el-form-item>
        <template #label>
          数据集<HelpTip>
            绑定 CSV 数据集后，参数里用 <code v-text="'{{var:列名}}'"></code> 引用列值。<br />
            单测执行时绑定了数据集的用例会<b>自动逐行执行一遍</b>；勾选了依赖它的下游用例时，
            每行按依赖序串跑、变量行内接力。<br />
            CSV 表头可加类型后缀，如 <code>page:int</code>、<code>id:str</code>、<code>cfg:json</code>。
          </HelpTip>
        </template>
        <div style="display:flex;gap:6px;width:100%;align-items:center">
          <el-select v-model="form.dataset_id" clearable filterable placeholder="不绑定（普通单次执行）"
            style="flex:1" :loading="dsLoading" @visible-change="onDsDropdown">
            <el-option v-for="d in dsOptions" :key="d.id"
              :label="`${d.name}（${d.row_count} 行）`" :value="d.id" />
            <template #empty>
              <div style="padding:6px 12px;font-size:12px;color:#909399">暂无数据集，点右侧「上传 CSV」</div>
            </template>
          </el-select>
          <el-button size="small" :icon="Upload" :loading="dsUploading" @click="dsFileInput?.click()">上传 CSV</el-button>
          <input ref="dsFileInput" type="file" accept=".csv" style="display:none" @change="onDsUploadPicked" />
        </div>
      </el-form-item>

      <!-- 前置用例：放最前面，因为它在执行顺序上本来就最先跑；曾在末尾导致用户找不到入口 -->
      <el-form-item>
        <template #label>
          前置用例<HelpTip>
            只给<b>本条</b>用例准备状态：执行前先跑这些用例（如"取消点赞"前先"点赞"）。<br />
            它们提取的变量在本条用 <code v-text="'{{var:名}}'"></code> 引用；同一批里刚跑过的前置不会重复调用。<br />
            登录 / 刷新 token 请配到「项目设置 - 前置用例」。
          </HelpTip>
        </template>
        <div style="width:100%">
          <el-select v-model="form.setupRows" multiple filterable clearable placeholder="选择前置用例（可跨项目）"
            style="width:100%" value-key="key" :loading="setupLoading" collapse-tags :max-collapse-tags="3"
            collapse-tags-tooltip @visible-change="onSetupDropdown">
            <el-option-group v-for="g in setupOptionGroups" :key="g.project_id" :label="g.project_name">
              <el-option v-for="c in g.cases" :key="`${g.project_id}_${c.id}`"
                :label="`[${c.method}] ${c.path} - ${c.name}`"
                :value="{ project_id: g.project_id, case_id: c.id, label: `[${c.method}] ${c.path} - ${c.name}`, key: `${g.project_id}_${c.id}` }" />
            </el-option-group>
            <template #empty>
              <div style="padding:6px 12px;font-size:12px;color:#909399">没有可选用例，或只存在本用例自己</div>
            </template>
          </el-select>
        </div>
      </el-form-item>

      <!-- Headers -->
      <el-form-item label="Headers">
        <div style="width:100%">
          <div
            v-for="(row, i) in form.headersRows" :key="i"
            style="display:flex;gap:6px;margin-bottom:6px;align-items:center"
          >
            <el-input v-model="row.key" placeholder="Header名" style="flex:1.2" size="small" />
            <el-input v-model="row.value" placeholder="值" style="flex:2" size="small" />
            <FnInsertBtn :fn-list="fnList" @insert="(fn) => insertFn(row, fn)" />
            <el-button size="small" text type="danger" @click="form.headersRows.splice(i, 1)">
              <el-icon><Delete /></el-icon>
            </el-button>
          </div>
          <el-button size="small" :icon="Plus" @click="form.headersRows.push({ key: '', value: '' })">添加 Header</el-button>
        </div>
      </el-form-item>

      <!-- Query Params -->
      <el-form-item label="Query Params">
        <div style="width:100%">
          <div
            v-for="(row, i) in form.paramsRows" :key="i"
            style="display:flex;gap:6px;margin-bottom:6px;align-items:center"
          >
            <el-input v-model="row.key" placeholder="参数名" style="flex:1" size="small" />
            <el-input v-model="row.value" placeholder="参数值" style="flex:2" size="small" />
            <FnInsertBtn :fn-list="fnList" @insert="(fn) => insertFn(row, fn)" />
            <el-button size="small" text type="danger" @click="form.paramsRows.splice(i, 1)">
              <el-icon><Delete /></el-icon>
            </el-button>
          </div>
          <el-button size="small" :icon="Plus" @click="form.paramsRows.push({ key: '', value: '' })">添加参数</el-button>
        </div>
      </el-form-item>

      <!-- 请求体 -->
      <el-form-item label="请求体">
        <div style="width:100%">
          <el-radio-group v-model="form.bodyType" size="small" style="margin-bottom:8px" @change="onBodyTypeChange">
            <el-radio-button value="none">无</el-radio-button>
            <el-radio-button value="json">JSON</el-radio-button>
            <el-radio-button value="form">Form 表单</el-radio-button>
            <el-radio-button value="multipart">Multipart 文件</el-radio-button>
            <el-radio-button value="raw">原始文本</el-radio-button>
          </el-radio-group>
          <div v-if="form.bodyType === 'json'">
            <div v-if="fnList.length" style="margin-bottom:4px;display:flex;align-items:center;gap:6px">
              <span style="font-size:12px;color:#909399">插入函数：</span>
              <el-dropdown trigger="click" @command="(fn) => insertIntoBody('json', fn)">
                <el-button size="small" style="font-family:monospace;font-size:12px">ƒ(x)</el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item v-for="fn in fnList" :key="fn.value" :command="fn.value">
                      <span style="font-family:monospace;font-size:12px">{{ fn.value }}</span>
                      <span style="color:#aaa;font-size:11px;margin-left:8px">{{ fn.desc }}</span>
                    </el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
            <CodeEditorBox ref="jsonEditorRef" v-model="form.bodyStr" mode="json" height="240px" placeholder='{"key": "value"}' />
          </div>
          <div v-else-if="form.bodyType === 'form'">
            <div
              v-for="(row, i) in form.formRows" :key="i"
              style="display:flex;gap:6px;margin-bottom:6px;align-items:center"
            >
              <el-input v-model="row.key" placeholder="参数名" style="flex:1" size="small" />
              <el-input v-model="row.value" placeholder="参数值" style="flex:2" size="small" />
              <FnInsertBtn :fn-list="fnList" @insert="(fn) => insertFn(row, fn)" />
              <el-button size="small" text type="danger" @click="form.formRows.splice(i, 1)">
                <el-icon><Delete /></el-icon>
              </el-button>
            </div>
            <el-button size="small" :icon="Plus" @click="form.formRows.push({ key: '', value: '' })">添加参数</el-button>
          </div>
          <div v-else-if="form.bodyType === 'multipart'">
            <div style="display:flex;align-items:center;gap:4px;font-size:12px;color:#909399;margin-bottom:6px">
              提交为 <code style="background:#f5f5f5;padding:1px 4px;border-radius:3px">multipart/form-data</code>
              <HelpTip>
                文本字段直接填值；把「类型」切成<b>文件</b>后从附件库选择，执行时自动带上文件字节。<br />
                附件上传一次可被多个用例复用。
              </HelpTip>
            </div>
            <div
              v-for="(row, i) in form.multipartRows" :key="i"
              style="display:flex;gap:6px;margin-bottom:6px;align-items:center"
            >
              <el-input v-model="row.key" placeholder="字段名" style="flex:1" size="small" />
              <el-select v-model="row.kind" size="small" style="width:82px;flex-shrink:0" @change="onMultipartKindChange(row)">
                <el-option label="文本" value="text" />
                <el-option label="文件" value="file" />
              </el-select>
              <el-input
                v-if="row.kind === 'file'"
                :model-value="attNameOf(row.attId)" readonly
                :placeholder="'点击右侧从附件库选择'"
                style="flex:2;min-width:0" size="small"
              >
                <template #append>
                  <el-button size="small" @click="openAttPicker(row)">选择</el-button>
                </template>
              </el-input>
              <template v-else>
                <el-input v-model="row.value" placeholder="参数值" style="flex:2" size="small" />
                <FnInsertBtn :fn-list="fnList" @insert="(fn) => insertFn(row, fn)" />
              </template>
              <el-button size="small" text type="danger" @click="form.multipartRows.splice(i, 1)">
                <el-icon><Delete /></el-icon>
              </el-button>
            </div>
            <el-button size="small" :icon="Plus" @click="form.multipartRows.push({ key: '', value: '', kind: 'text', attId: null })">添加字段</el-button>
            <el-button size="small" :icon="Upload" @click="openAttPicker(null)">附件库</el-button>
          </div>
          <div v-else-if="form.bodyType === 'raw'">
            <div v-if="fnList.length" style="margin-bottom:4px;display:flex;align-items:center;gap:6px">
              <span style="font-size:12px;color:#909399">插入函数：</span>
              <el-dropdown trigger="click" @command="(fn) => insertIntoBody('raw', fn)">
                <el-button size="small" style="font-family:monospace;font-size:12px">ƒ(x)</el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item v-for="fn in fnList" :key="fn.value" :command="fn.value">
                      <span style="font-family:monospace;font-size:12px">{{ fn.value }}</span>
                      <span style="color:#aaa;font-size:11px;margin-left:8px">{{ fn.desc }}</span>
                    </el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
            <CodeEditorBox ref="rawEditorRef" v-model="form.bodyRaw" mode="raw" height="240px" placeholder="请输入原始请求体内容..." />
          </div>
        </div>
      </el-form-item>

      <!-- 断言规则 -->
      <el-form-item>
        <template #label>
          断言规则<HelpTip>
            期望值支持 <code v-text="'{{var:列名}}'"></code>：绑定数据集按行执行时，<br />
            逐行用该行 CSV 列值（或上游接口提取的变量）判断本接口响应。<br />
            例：CSV 加一列 expect，下游用例 JSON Path 断言期望值写 <code v-text="'{{var:expect}}'"></code>，<br />
            报告里每行展示「期望 vs 实际」与通过/失败，即参数↔结果对照的判断结果。
          </HelpTip>
        </template>
        <div style="width:100%">
          <div
            v-for="(row, i) in form.assertionRows" :key="i"
            style="margin-bottom:8px;background:#fafafa;padding:8px 10px;border-radius:6px;border:1px solid #eee"
          >
            <div style="display:flex;gap:6px;align-items:center;margin-bottom:6px">
              <el-select v-model="row.type" size="small" style="width:120px;flex-shrink:0" @change="onAssertionTypeChange(row)">
                <el-option label="状态码" value="status_code" />
                <el-option label="JSON Path" value="json_path" />
                <el-option label="响应时间" value="response_time" />
                <el-option label="响应头" value="header" />
                <el-option label="响应体大小" value="response_size" />
              </el-select>
              <template v-if="row.type === 'status_code'">
                <span style="font-size:12px;color:#909399;flex-shrink:0">期望状态码</span>
                <el-input-number v-model="row.expected" :min="100" :max="599" size="small" style="width:110px" controls-position="right" />
              </template>
              <template v-else-if="row.type === 'response_time'">
                <span style="font-size:12px;color:#909399;flex-shrink:0">最大响应时间</span>
                <el-input-number v-model="row.max_ms" :min="100" :max="60000" :step="500" size="small" style="width:140px" controls-position="right" />
                <span style="font-size:12px;color:#909399;flex-shrink:0">ms</span>
              </template>
              <template v-else-if="row.type === 'header'">
                <!-- row.path 复用为响应头名：后端 name/path 两个字段都收，报告里的展示也能直接用 -->
                <el-input v-model="row.path" placeholder="头名，如 Content-Type" size="small" style="flex:1.2;min-width:0" />
                <el-select v-model="row.match_type" size="small" style="width:110px;flex-shrink:0" @change="onMatchTypeChange(row)">
                  <el-option label="等于" value="equals" />
                  <el-option label="包含" value="contains" />
                  <el-option label="正则匹配" value="regex" />
                  <el-option label="存在" value="exists" />
                  <el-option label="不存在" value="not_exists" />
                </el-select>
                <el-input
                  v-if="!['exists','not_exists'].includes(row.match_type)"
                  v-model="row.expected"
                  :placeholder="row.match_type === 'regex' ? '正则，如 attachment' : '期望值'"
                  size="small" style="flex:1;min-width:0"
                />
              </template>
              <template v-else-if="row.type === 'response_size'">
                <span style="font-size:12px;color:#909399;flex-shrink:0">响应体大小</span>
                <el-select v-model="row.op" size="small" style="width:80px;flex-shrink:0">
                  <el-option label="≤" value="<=" />
                  <el-option label="＜" value="<" />
                  <el-option label="≥" value=">=" />
                  <el-option label="＞" value=">" />
                  <el-option label="等于" value="==" />
                  <el-option label="不等" value="!=" />
                </el-select>
                <el-input-number v-model="row.expected" :min="0" :max="1073741824" :step="1024" size="small" style="width:150px" controls-position="right" />
                <span style="font-size:12px;color:#909399;flex-shrink:0">字节</span>
              </template>
              <el-button size="small" text type="danger" @click="form.assertionRows.splice(i, 1)" style="margin-left:auto;flex-shrink:0">
                <el-icon><Delete /></el-icon>
              </el-button>
            </div>
            <template v-if="row.type === 'json_path'">
              <el-input v-model="row.path" placeholder="$.data.id" size="small"
                style="width:100%;margin-bottom:6px;font-family:monospace">
                <template #prepend><span style="font-family:monospace;color:#409eff">Path</span></template>
              </el-input>
              <div style="display:flex;gap:6px;align-items:center">
                <el-select v-model="row.match_type" size="small" style="width:110px;flex-shrink:0" @change="onMatchTypeChange(row)">
                  <el-option label="等于" value="equals" />
                  <el-option label="包含" value="contains" />
                  <el-option label="存在" value="exists" />
                  <el-option label="不存在" value="not_exists" />
                  <el-option label="非空" value="not_empty" />
                  <el-option label="类型是" value="type" />
                  <el-option label="正则匹配" value="regex" />
                </el-select>
                <el-select v-if="row.match_type === 'type'" v-model="row.expected" size="small" style="flex:1;min-width:0">
                  <el-option label="string" value="string" />
                  <el-option label="number" value="number" />
                  <el-option label="boolean" value="boolean" />
                  <el-option label="array" value="array" />
                  <el-option label="object" value="object" />
                  <el-option label="null" value="null" />
                </el-select>
                <el-input
                  v-else-if="!['exists','not_exists','not_empty'].includes(row.match_type)"
                  v-model="row.expected"
                  :placeholder="row.match_type === 'regex' ? '正则，如 ^\\d+$' : '期望值，支持 {{var:列名}} 逐行对照'"
                  size="small" style="flex:1;min-width:0"
                />
                <span v-else style="font-size:12px;color:#c0c4cc;flex:1">（无需期望值）</span>
              </div>
            </template>
          </div>
          <el-button size="small" :icon="Plus"
            @click="form.assertionRows.push({ type: 'status_code', expected: 200, path: '', match_type: 'equals', max_ms: 3000, op: '<=' })">
            添加断言
          </el-button>
        </div>
      </el-form-item>

      <!-- 变量提取 -->
      <el-form-item>
        <template #label>
          变量提取<HelpTip>
            执行后从响应中提取值存入变量。<br />
            <code>local</code> — 当前执行链可用 <code v-text="'{{var:名}}'"></code>；<br />
            <code>global</code> — 跨项目可用 <code v-text="'{{gvar:名}}'"></code>。
          </HelpTip>
        </template>
        <div style="width:100%">
          <div
            v-for="(row, i) in form.varExtractsRows" :key="i"
            style="display:flex;gap:6px;margin-bottom:6px;align-items:center"
          >
            <el-input v-model="row.name" placeholder="变量名 (如 token)" style="flex:1" size="small">
              <template #prepend>变量</template>
            </el-input>
            <el-input v-model="row.path" placeholder="$.data.token" style="flex:2" size="small">
              <template #prepend>Path</template>
            </el-input>
            <el-select v-model="row.scope" size="small" style="width:90px">
              <el-option label="local" value="local" />
              <el-option label="global" value="global" />
            </el-select>
            <el-button size="small" text type="danger" @click="form.varExtractsRows.splice(i, 1)">
              <el-icon><Delete /></el-icon>
            </el-button>
          </div>
          <el-button size="small" :icon="Plus" @click="form.varExtractsRows.push({ name: '', path: '', scope: 'local' })">
            添加提取规则
          </el-button>
        </div>
      </el-form-item>

      <!-- 轮询等待：异步任务"创建→查询结果"接口专用 -->
      <el-form-item>
        <template #label>
          轮询等待<HelpTip>
            用于「创建任务 → 查询结果」这类异步接口：发起后若结果还没就绪（如 status 仍为 running），<br />
            按间隔自动重发本请求，直到校验字段达到期望值或超时，报告才会拿到完成后的真实结果。
          </HelpTip>
        </template>
        <div style="width:100%">
          <div style="display:flex;align-items:center;gap:8px">
            <el-switch v-model="form.poll.enabled" size="small" />
            <span style="font-size:12px;color:#909399">开启后按校验字段自动重发，直到达标或超时</span>
          </div>
          <div v-if="form.poll.enabled" style="margin-top:8px;background:#fafafa;padding:8px 10px;border-radius:6px;border:1px solid #eee">
            <div style="display:flex;gap:6px;align-items:center;margin-bottom:6px">
              <el-input v-model="form.poll.path" placeholder="校验字段路径，如 $.result.status" size="small"
                style="flex:2;font-family:monospace">
                <template #prepend><span style="font-family:monospace;color:#409eff">Path</span></template>
              </el-input>
              <el-select v-model="form.poll.mode" size="small" style="width:110px;flex-shrink:0">
                <el-option label="等于" value="equals" />
                <el-option label="包含" value="contains" />
                <el-option label="存在" value="exists" />
                <el-option label="非空" value="not_empty" />
              </el-select>
              <el-input
                v-if="!['exists','not_empty'].includes(form.poll.mode)"
                v-model="form.poll.expect" placeholder="期望值，如 done" size="small" style="flex:1;min-width:0" />
              <span v-else style="font-size:12px;color:#909399;flex:1">（无需期望值）</span>
            </div>
            <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
              <span style="font-size:12px;color:#909399">轮询间隔</span>
              <el-input-number v-model="form.poll.interval_ms" :min="200" :max="60000" :step="500" size="small"
                controls-position="right" style="width:130px" />
              <span style="font-size:12px;color:#909399">ms · 最长等待</span>
              <el-input-number v-model="form.poll.max_wait_ms" :min="1000" :max="600000" :step="1000" size="small"
                controls-position="right" style="width:140px" />
              <span style="font-size:12px;color:#909399">ms</span>
            </div>
          </div>
        </div>
      </el-form-item>

    </el-form>

    <!-- 附件库选择（multipart 的文件参数） -->
    <el-dialog v-model="attPickerVisible" title="附件库 · 选择文件参数" width="680px" append-to-body>
      <div style="display:flex;gap:8px;margin-bottom:10px;align-items:center">
        <el-input v-model="attKeyword" placeholder="按名称 / 文件名筛选" size="small" clearable style="flex:1" />
        <el-button size="small" :icon="Refresh" @click="loadAttachments">刷新</el-button>
        <el-button size="small" type="primary" :icon="Upload" :loading="attUploading"
          @click="attFileInput?.click()">上传新附件</el-button>
        <input ref="attFileInput" type="file" style="display:none" @change="onAttUploadPicked" />
      </div>
      <el-table :data="filteredAttachments" v-loading="attLoading" size="small" max-height="320"
        empty-text="附件库为空，请先上传文件">
        <el-table-column prop="name" label="名称" min-width="140" show-overflow-tooltip />
        <el-table-column prop="filename" label="文件名" min-width="150" show-overflow-tooltip />
        <el-table-column label="大小" width="86">
          <template #default="{ row }">{{ fmtSize(row.size) }}</template>
        </el-table-column>
        <el-table-column label="类型" width="110" show-overflow-tooltip>
          <template #default="{ row }">{{ row.content_type || '—' }}</template>
        </el-table-column>
        <el-table-column label="范围" width="76">
          <template #default="{ row }">
            <el-tag size="small" :type="row.project_id ? 'info' : 'success'">{{ row.project_id ? '本项目' : '全局' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="112" align="center">
          <template #default="{ row }">
            <el-button size="small" text type="primary" :disabled="!attPickerRow"
              @click="pickAttachment(row)">选用</el-button>
            <el-button size="small" text type="danger" @click="removeAttachment(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <div style="font-size:12px;color:#909399;margin-top:8px">
        删除被用例引用的附件会被后端拦下，避免已有用例从“能跑”突然变成“报附件不存在”。
      </div>
    </el-dialog>

    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" @click="handleSave">保存</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { ref, reactive, computed } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Delete, Upload, Refresh } from '@element-plus/icons-vue'
import { apiTestApi } from '../../api'
import FnInsertBtn from './FnInsertBtn.vue'
import HelpTip from './HelpTip.vue'
import CodeEditorBox from './CodeEditorBox.vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  editingCase: { type: Object, default: null },
  projectId: { type: Number, default: null },
  workspaceId: { type: Number, default: null },   // 附件库鉴权需要（非 admin 必传）
  fnList: { type: Array, default: () => [] },
  moduleList: { type: Array, default: () => [] },  // 当前项目已有的模块列表
  environments: { type: Array, default: () => [] },  // 项目多环境 [{name, base_url}]，用例可单独绑定
})

const emit = defineEmits(['update:modelValue', 'saved'])

const visible = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})

// 模块自动补全：按输入过滤已有模块，始终把「通用」放第一个
const queryModules = (query, cb) => {
  const all = props.moduleList.length
    ? [...new Set(['通用', ...props.moduleList])]
    : ['通用']
  const results = query
    ? all.filter(m => m.toLowerCase().includes(query.toLowerCase()))
    : all
  cb(results.map(m => ({ value: m })))
}

// 请求体草稿（切换 bodyType 时暂存内容）
const _bodyDraft = { json: '', raw: '', form: [], multipart: [] }

const _defaultMultipartRow = () => ({ key: '', value: '', kind: 'text', attId: null })

// 轮询等待默认配置（关闭态）：path 为空时后端不会启用轮询
const _defaultPoll = () => ({ enabled: false, path: '', mode: 'equals', expect: '', interval_ms: 1500, max_wait_ms: 30000 })

const _defaultForm = () => ({
  name: '', module: '通用', method: 'GET', path: '/', priority: 'P1', description: '',
  headersRows: [{ key: '', value: '' }],
  paramsRows: [{ key: '', value: '' }],
  bodyType: 'json', bodyStr: '', bodyRaw: '',
  formRows: [{ key: '', value: '' }],
  multipartRows: [_defaultMultipartRow()],
  assertionRows: [{ type: 'status_code', expected: 200, path: '', match_type: 'equals', max_ms: 3000, op: '<=' }],
  varExtractsRows: [],
  setupRows: [],
  dataset_id: null,
  poll: _defaultPoll(),
  timeout_ms: null,
  env_name: '',
  _prevBodyType: 'json',
})

const form = reactive(_defaultForm())

const toAssertionRows = (assertions) => {
  if (!assertions?.length) return [{ type: 'status_code', expected: 200, path: '', match_type: 'equals', max_ms: 3000, op: '<=' }]
  return assertions.map(a => ({
    type: a.type || 'status_code',
    expected: a.expected ?? 200,
    // header 断言的“头名”存在 path 字段里（后端 name/path 都收，前端只维护一个）
    path: a.path || a.name || '',
    match_type: a.match_type || 'equals',
    max_ms: a.max_ms || 3000,
    op: a.op || '<=',
  }))
}

// ── 附件库（multipart 的文件参数）───────────────────────────────
const attachments = ref([])
const attLoading = ref(false)
const attUploading = ref(false)
const attPickerVisible = ref(false)
const attKeyword = ref('')
const attPickerRow = ref(null)      // null = 只管理附件，不回填到某一字段
const attFileInput = ref(null)

const loadAttachments = async () => {
  attLoading.value = true
  try {
    attachments.value = await apiTestApi.listAttachments(props.projectId, props.workspaceId) || []
  } catch (e) {
    attachments.value = []
  } finally {
    attLoading.value = false
  }
}

const filteredAttachments = computed(() => {
  const kw = attKeyword.value.trim().toLowerCase()
  if (!kw) return attachments.value
  return attachments.value.filter(a =>
    (a.name || '').toLowerCase().includes(kw) || (a.filename || '').toLowerCase().includes(kw))
})

const attNameOf = (id) => {
  if (!id) return ''
  const a = attachments.value.find(x => x.id === id)
  return a ? `${a.name || a.filename}（${fmtSize(a.size)}）` : `附件 #${id}（不在当前项目附件库）`
}

const fmtSize = (n) => {
  const v = Number(n) || 0
  if (v < 1024) return `${v} B`
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`
  return `${(v / 1024 / 1024).toFixed(2)} MB`
}

const openAttPicker = (row) => {
  attPickerRow.value = row || null
  attPickerVisible.value = true
  if (!attachments.value.length) loadAttachments()
}

const pickAttachment = (a) => {
  const row = attPickerRow.value
  if (!row) return ElMessage.info('请从字段行点「选择」才能回填')
  row.kind = 'file'
  row.attId = a.id
  row.value = ''
  attPickerVisible.value = false
}

const onMultipartKindChange = (row) => {
  if (row.kind === 'file') {
    row.value = ''
    if (!row.attId) openAttPicker(row)
  } else {
    row.attId = null
  }
}

const onAttUploadPicked = async (e) => {
  const file = e.target.files?.[0]
  e.target.value = ''            // 先清空，否则选同一个文件不会触发 change
  if (!file) return
  attUploading.value = true
  try {
    const res = await apiTestApi.uploadAttachment(file, props.projectId, file.name)
    await loadAttachments()
    if (res?.deduplicated) ElMessage.success('内容已存在，直接复用库中附件')
    else ElMessage.success('附件上传成功')
    const row = attPickerRow.value
    if (row && res?.id) { row.kind = 'file'; row.attId = res.id; row.value = '' }
  } catch (err) {
    ElMessage.error('上传失败：' + (err?.response?.data?.detail || err?.message || ''))
  } finally {
    attUploading.value = false
  }
}

const removeAttachment = async (a) => {
  try {
    await ElMessageBox.confirm(`确定删除附件「${a.name || a.filename}」？`, '删除附件', {
      type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消',
    })
  } catch { return }
  try {
    await apiTestApi.deleteAttachment(a.id)
    ElMessage.success('已删除')
    // 已引用它的行清掉，不留一个指到空 id 的“文件参数”
    form.multipartRows.forEach(r => { if (r.attId === a.id) { r.attId = null; r.kind = 'text' } })
    await loadAttachments()
  } catch (err) {
    const detail = err?.response?.data?.detail
    if (err?.response?.status === 409) {
      try {
        await ElMessageBox.confirm(detail || '该附件被其它用例引用', '强制删除', {
          type: 'warning', confirmButtonText: '仍然删除', cancelButtonText: '取消',
        })
      } catch { return }
      try {
        await apiTestApi.deleteAttachment(a.id, true)
        ElMessage.success('已强制删除，引用它的用例会执行失败')
        form.multipartRows.forEach(r => { if (r.attId === a.id) { r.attId = null; r.kind = 'text' } })
        await loadAttachments()
      } catch (e2) {
        ElMessage.error('删除失败：' + (e2?.response?.data?.detail || e2?.message || ''))
      }
    } else {
      ElMessage.error('删除失败：' + (detail || err?.message || ''))
    }
  }
}

// ── 前置用例（用例级）─────────────────────────────────────────
// 候选项拉的是“当前空间全部项目用例”，与项目级前置同一个接口，能跨项目选
const setupOptions = ref([])
const setupLoading = ref(false)

const ensureSetupOptions = async () => {
  if (setupOptions.value.length) return
  setupLoading.value = true
  try {
    setupOptions.value = await apiTestApi.listAllCasesGrouped(props.workspaceId) || []
  } catch {
    setupOptions.value = []
  } finally {
    setupLoading.value = false
  }
}

const onSetupDropdown = (visible) => { if (visible) ensureSetupOptions() }

// ── 数据驱动数据集（绑定 CSV，单测执行自动逐行遍历）─────────────
const dsOptions = ref([])
const dsLoading = ref(false)
const dsUploading = ref(false)
const dsFileInput = ref(null)

const loadDs = async () => {
  dsLoading.value = true
  try {
    // 不按项目过滤：数据集允许跨项目共用，按空间拉全量候选
    dsOptions.value = await apiTestApi.listDatasets(null, props.workspaceId) || []
  } catch {
    dsOptions.value = []
  } finally {
    dsLoading.value = false
  }
}

const ensureDsOptions = async () => {
  if (dsOptions.value.length) return
  await loadDs()
}

// 每次展开都重拉：别处刚删掉的数据集不能还残留在候选里
const onDsDropdown = (visible) => { if (visible) loadDs() }

const onDsUploadPicked = async (e) => {
  const file = e.target.files?.[0]
  e.target.value = ''            // 先清空，否则选同一个文件不会触发 change
  if (!file) return
  dsUploading.value = true
  try {
    const ds = await apiTestApi.uploadDataset(file, { projectId: props.projectId })
    await loadDs()
    form.dataset_id = ds.id      // 上传即选用，省一步手动下拉
    ElMessage.success(`数据集「${ds.name}」已上传（${ds.row_count} 行）`)
    if (ds.cast_error_total) ElMessage.warning(`${ds.cast_error_total} 个单元格按列类型转型失败，已保留原文本`)
  } catch (err) {
    ElMessage.error('上传失败：' + (err?.response?.data?.detail || err?.message || ''))
  } finally {
    dsUploading.value = false
  }
}

// 自己不能是自己的前置，排掉后空分组不再展示
const setupOptionGroups = computed(() => {
  const selfId = props.editingCase?.id
  return setupOptions.value
    .map(g => ({
      ...g,
      cases: (g.cases || []).filter(c => !(g.project_id === props.projectId && c.id === selfId)),
    }))
    .filter(g => g.cases.length)
})

// 回填已存引用：能用实时数据就重建 label（用例改名/改路径后不会挂着旧文字），
// 查不到（已删除）就保留旧 label，连 undefined 残留一起退化成「用例#id」
const toSetupRows = (raw) => {
  const live = {}
  for (const g of setupOptions.value) {
    for (const c of (g.cases || [])) live[`${g.project_id}_${c.id}`] = c
  }
  const rows = []
  for (const sc of (raw || [])) {
    if (!sc || sc.case_id == null) continue
    const key = `${sc.project_id}_${sc.case_id}`
    const hit = live[key]
    const label = hit
      ? `[${hit.method}] ${hit.path} - ${hit.name}`
      : (sc.label && !String(sc.label).includes('undefined') ? sc.label : `用例#${sc.case_id}`)
    rows.push({ project_id: sc.project_id, case_id: sc.case_id, label, key })
  }
  return rows
}

const handleOpen = async () => {
  const c = props.editingCase
  if (c) {
    const bt = c.body_type || 'json'
    // 有前置配置时先拉候选列表，回填才能按实时数据重建 label
    if ((c.setup_cases || []).length) await ensureSetupOptions()
    if (c.dataset_id) ensureDsOptions()   // 已绑定数据集：拉候选让下拉能渲染出名字
    Object.assign(form, {
      name: c.name || '',
      module: c.module || '通用',
      method: c.method || 'GET',
      path: c.path || '/',
      priority: c.priority || 'P1',
      description: c.description || '',
      headersRows: Object.entries(c.headers || {}).map(([k, v]) => ({ key: k, value: v })),
      paramsRows: Object.entries(c.params || {}).map(([k, v]) => ({ key: k, value: v })),
      bodyType: bt,
      bodyStr: bt === 'json' ? (c.body ? JSON.stringify(c.body, null, 2) : '') : '',
      bodyRaw: c.body_raw || '',
      formRows: (bt === 'form' && c.body) ? Object.entries(c.body).map(([k, v]) => ({ key: k, value: v })) : [{ key: '', value: '' }],
      multipartRows: bt === 'multipart' ? toMultipartRows(c.body) : [_defaultMultipartRow()],
      assertionRows: toAssertionRows(c.assertions),
      varExtractsRows: (c.var_extracts || []).map(r => ({ name: r.name || '', path: r.path || '', scope: r.scope || 'local' })),
      setupRows: toSetupRows(c.setup_cases),
      dataset_id: c.dataset_id || null,
      timeout_ms: c.timeout_ms || null,
      poll: c.poll_config ? {
        enabled: true,
        path: c.poll_config.path || '',
        mode: c.poll_config.mode || 'equals',
        expect: c.poll_config.expect ?? '',
        interval_ms: c.poll_config.interval_ms || 1500,
        max_wait_ms: c.poll_config.max_wait_ms || 30000,
      } : _defaultPoll(),
      _prevBodyType: bt,
      env_name: c.env_name || '',
    })
    if (!form.headersRows.length) form.headersRows.push({ key: '', value: '' })
    if (!form.paramsRows.length) form.paramsRows.push({ key: '', value: '' })
    if (bt === 'multipart') loadAttachments()
  } else {
    Object.assign(form, _defaultForm())
  }
}

// body 里的值形如 {__file__:"att:3"} 就是文件参数，其它一律当文本
const toMultipartRows = (body) => {
  const rows = Object.entries(body || {}).map(([k, v]) => {
    if (v && typeof v === 'object' && typeof v.__file__ === 'string') {
      const m = v.__file__.match(/(\d+)/)
      return { key: k, value: '', kind: 'file', attId: m ? Number(m[1]) : null }
    }
    return { key: k, value: typeof v === 'object' ? JSON.stringify(v) : String(v ?? ''), kind: 'text', attId: null }
  })
  return rows.length ? rows : [_defaultMultipartRow()]
}

const onBodyTypeChange = (newType) => {
  const prev = form._prevBodyType || 'none'
  if (prev === 'json') _bodyDraft.json = form.bodyStr
  else if (prev === 'raw') _bodyDraft.raw = form.bodyRaw
  else if (prev === 'form') _bodyDraft.form = [...form.formRows]
  else if (prev === 'multipart') _bodyDraft.multipart = [...form.multipartRows]
  if (newType === 'json') form.bodyStr = _bodyDraft.json
  else if (newType === 'raw') form.bodyRaw = _bodyDraft.raw
  else if (newType === 'form') form.formRows = _bodyDraft.form.length ? _bodyDraft.form : [{ key: '', value: '' }]
  else if (newType === 'multipart') {
    form.multipartRows = _bodyDraft.multipart.length ? _bodyDraft.multipart : [_defaultMultipartRow()]
    loadAttachments()
  }
  form._prevBodyType = newType
}

const insertFn = (row, fn) => { row.value = (row.value || '') + fn }

// 请求体编辑器（JSON / raw）在光标处插入函数占位符
const jsonEditorRef = ref(null)
const rawEditorRef = ref(null)

const insertIntoBody = (kind, fn) => {
  const editor = kind === 'json' ? jsonEditorRef.value : rawEditorRef.value
  const key = kind === 'json' ? 'bodyStr' : 'bodyRaw'
  if (editor?.insertAtCursor) editor.insertAtCursor(fn)
  else form[key] = (form[key] || '') + fn
}

const onAssertionTypeChange = (row) => {
  if (row.type === 'status_code') { row.expected = 200; row.path = ''; row.match_type = 'equals' }
  else if (row.type === 'json_path') { row.match_type = row.match_type || 'equals'; row.expected = row.expected ?? '' }
  else if (row.type === 'response_time') { row.max_ms = row.max_ms || 3000 }
  else if (row.type === 'header') { row.path = ''; row.match_type = 'equals'; row.expected = '' }
  else if (row.type === 'response_size') { row.op = '<='; row.expected = 1048576; row.path = '' }
}

const onMatchTypeChange = (row) => {
  if (['exists', 'not_exists', 'not_empty'].includes(row.match_type)) row.expected = null
}

const handleSave = async () => {
  if (!form.name) return ElMessage.warning('用例名称必填')
  let body = null, body_raw = ''
  if (form.bodyType === 'json') {
    try { if (form.bodyStr.trim()) body = JSON.parse(form.bodyStr) }
    catch { return ElMessage.error('请求体 JSON 格式有误') }
  } else if (form.bodyType === 'form') {
    body = {}
    for (const row of form.formRows) if (row.key.trim()) body[row.key.trim()] = row.value
    if (!Object.keys(body).length) body = null
  } else if (form.bodyType === 'multipart') {
    body = {}
    for (const row of form.multipartRows) {
      const k = (row.key || '').trim()
      if (!k) continue
      if (row.kind === 'file') {
        if (!row.attId) return ElMessage.error(`字段「${k}」还没选择附件`)
        // 只存引用，字节留在附件库；换文件不用改用例
        body[k] = { __file__: `att:${row.attId}` }
      } else {
        body[k] = row.value
      }
    }
    if (!Object.keys(body).length) body = null
  } else if (form.bodyType === 'raw') {
    body_raw = form.bodyRaw
  }
  const params = {}
  for (const row of form.paramsRows) if (row.key.trim()) params[row.key.trim()] = row.value
  const headers = {}
  for (const row of form.headersRows) if (row.key.trim()) headers[row.key.trim()] = row.value
  const assertions = form.assertionRows.map(r => {
    if (r.type === 'status_code') return { type: 'status_code', expected: Number(r.expected) || 200 }
    if (r.type === 'json_path') return { type: 'json_path', path: r.path, match_type: r.match_type || 'equals', expected: ['exists','not_exists','not_empty'].includes(r.match_type) ? null : r.expected }
    if (r.type === 'response_time') return { type: 'response_time', max_ms: Number(r.max_ms) || 3000 }
    if (r.type === 'header') {
      const mt = r.match_type || 'equals'
      return { type: 'header', name: (r.path || '').trim(), match_type: mt,
               expected: ['exists', 'not_exists'].includes(mt) ? null : r.expected }
    }
    if (r.type === 'response_size') return { type: 'response_size', op: r.op || '<=', expected: Number(r.expected) || 0 }
    return null
  }).filter(Boolean)
  const payload = {
    project_id: props.projectId,
    name: form.name, module: form.module, method: form.method,
    path: form.path, priority: form.priority, description: form.description || '',
    headers: Object.keys(headers).length ? headers : null,
    params: Object.keys(params).length ? params : null,
    body_type: form.bodyType, body, body_raw, assertions,
    timeout_ms: form.timeout_ms || null,
    var_extracts: form.varExtractsRows
      .filter(r => r.name.trim() && r.path.trim())
      .map(r => ({ name: r.name.trim(), path: r.path.trim(), scope: r.scope || 'local' })),
    setup_cases: form.setupRows
      .filter(sc => sc.case_id != null && sc.case_id !== props.editingCase?.id)
      .map(sc => ({ project_id: sc.project_id, case_id: sc.case_id, label: sc.label })),
    // 轮询等待：仅在开关打开且填了校验路径时下发，否则 null 清除旧配置
    poll_config: form.poll.enabled && (form.poll.path || '').trim()
      ? {
          path: form.poll.path.trim(),
          mode: form.poll.mode || 'equals',
          expect: ['exists', 'not_empty'].includes(form.poll.mode) ? null : form.poll.expect,
          interval_ms: Number(form.poll.interval_ms) || 1500,
          max_wait_ms: Number(form.poll.max_wait_ms) || 30000,
        }
      : null,
    // 数据集绑定：清空时下发 null 解除绑定，复制场景也能原样带上
    dataset_id: form.dataset_id || null,
    // 用例级环境绑定：清空时下发 null 解除，执行时回落到批次/项目环境
    env_name: form.env_name || null,
  }
  try {
    let result
    // 只认 id：复制场景传进来的是“没 id 的用例快照”，必须走新建分支，不然会把原用例覆盖掉
    if (props.editingCase?.id) {
      result = await apiTestApi.updateCase(props.editingCase.id, payload)
      ElMessage.success('用例已更新')
    } else {
      result = await apiTestApi.createCase(payload)
      ElMessage.success(props.editingCase ? '已复制为新用例' : '用例创建成功')
    }
    visible.value = false
    emit('saved', result, !!props.editingCase?.id)
  } catch (e) {
    ElMessage.error('保存失败：' + (e?.response?.data?.detail || e?.message || ''))
  }
}
</script>
