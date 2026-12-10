# 文档解析技能

name: 需求文档解析
description: 解析PDF和Word等格式的产品需求文档，提取功能点、业务规则、校验逻辑等结构化信息；支持传入整个需求文件夹并递归合并，目录内的原型图/截图单独归集为 image_paths
version: 1.3.0
category: document-parsing

triggers:
  - 解析文档
  - 解析需求
  - 读取文档
  - 上传文档
  - 分析需求
  - 解析需求文件夹

parameters:
  document_path:
    type: string
    required: true
    description: 文档文件路径，或一个需求文件夹路径（传目录时递归解析其中所有支持格式的文档并合并）
  file_type:
    type: string
    enum: [auto, pdf, docx, doc, txt, md, csv, xlsx, xls, html, htm, pptx, json]
    description: 文档类型（默认自动检测）

actions:
  - type: extract_text
    description: 提取文档文本内容
  - type: structure_content
    description: 结构化内容解析
  - type: extract_rules
    description: 提取业务规则和校验逻辑

examples:
  - "解析这个需求文档"
  - "读取PDF文档"
  - "分析Word文档"
  - "解析Excel需求表格"
  - "读取Markdown文档"
  - "解析扫描仪社区第一期这个需求文件夹"
  - "把需求目录里的原型图一起收集起来"

---

## 技能说明

本技能解析产品需求文档，提取可用于测试用例生成的结构化信息。

### 支持的格式

| 类型 | 扩展名 | 依赖 |
|------|--------|------|
| PDF | .pdf | PyPDF2 |
| Word | .docx, .doc | python-docx |
| Excel | .xlsx, .xls | openpyxl |
| PowerPoint | .pptx | python-pptx |
| Markdown | .md | 内置 |
| 纯文本 | .txt | 内置（自动探测编码） |
| CSV | .csv | 内置 |
| HTML | .html, .htm | 内置 |
| JSON | .json | 内置 |
| 需求文件夹 | 任意目录 | 内置（递归合并下表格式） |
| 需求图片 | .png, .jpg, .jpeg, .gif, .webp, .bmp | 内置（不转文本，只归集路径供视觉模型解读） |

### 需求文件夹解析

传入路径为目录时（例如一个需求拆成 `V1-ScanHub_01_总览.md`、`V1-ScanHub_02_首页.md` … 多个文档的文件夹），
会递归解析并合并为一份文本，规则如下：

1. **收集**：按扩展名识别可解析文件，按路径自然排序（`_02` 排在 `_10` 之前）
2. **来源标注**：每个文件前插入一行 `## 文件 n/总数：相对路径`，保留文档边界，便于后续按文件识别功能模块
3. **图片不并进文本**：图片单独收集为 `image_paths`，由视觉模型逐张解读为文字后再参与需求分析（不做本地 OCR）
4. **跳过而非报错**：不支持的格式、无扩展名、空文件、超限文件只记入 `skipped` 明细，不影响整体成功
5. **降噪**：自动忽略隐藏文件、Office 临时文件（`~$`）以及 node_modules / __pycache__ / dist 等目录
6. **上限**：单目录 300 个文档、单文件 20MB、合并文本 40 万字；图片单张 ≤ 5MB、单目录最多 20 张、base64 总量 ≤ 30MB，超出部分记入 `skipped` 并标记 `truncated`
7. **输出**：除通用字段外额外返回 `file_count`、`files`（逐文件的来源、格式、字符数）、`image_paths`、`skipped`、`metadata.format = "directory"`

### 图片读取（交给视觉模型前的一步）

`load_images(paths)` 把图片路径读成 `{name, path, media_type, data(base64), bytes}` 负载，
并返回跳过明细。注意：调用方必须在删除 `uploads/documents/{批次}` 临时目录**之前**读取，
否则文件已不存在；用户本机路径的图片只读不删。

### 提取的内容

#### 1. 功能点 (functional_points)
从文档中识别的功能描述，例如：
- "用户登录功能"
- "商品添加到购物车"
- "订单支付流程"

#### 2. 校验规则 (validation_rules)
业务逻辑和数据校验规则，例如：
- "用户名不能为空"
- "密码长度至少8位"
- "邮箱格式必须正确"

#### 3. 业务流程 (business_flows)
操作步骤和流程描述，例如：
- "登录流程：输入账号 → 输入密码 → 点击登录"
- "下单流程：选择商品 → 确认订单 → 完成支付"

#### 4. 结构化章节 (sections)
按标题/编号组织的文档结构，便于理解需求层级关系。

### 使用场景
1. **需求理解**: 快速把握需求文档的核心内容
2. **用例生成**: 结合页面元素生成贴合业务的测试用例
3. **测试覆盖**: 确保测试用例覆盖所有功能点和业务规则
4. **数据驱动**: Excel/CSV 格式可直接作为测试数据源
5. **需求文件夹**: 需求以文件夹形式维护时，一次传入目录即可覆盖全部页面，无需逐文件上传
6. **原型图 / 截图**: 只有原型图而无文字需求的场景，目录内图片会被归集并交由视觉模型解读为文字后生成用例
