"""
数据库初始化和会话管理
"""
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import declarative_base
from sqlalchemy import Column, Integer, String, Text, DateTime, Boolean, Float, JSON, ForeignKey, Index, UniqueConstraint
from datetime import datetime
from tools.config import settings

# pgvector 支持（仅 PostgreSQL 时生效；SQLite 时跳过）
try:
    from pgvector.sqlalchemy import Vector as PgVector
    _PGVECTOR_AVAILABLE = True
except ImportError:
    _PGVECTOR_AVAILABLE = False

# 连接池配置：PostgreSQL 下启用连接池 + pre_ping，避免 5-10 人并发时连接池耗尽；
# SQLite 不设置 pool_size（避免加剧写锁竞争，且 aiosqlite 默认 NullPool 更稳）。
_engine_kwargs = {"echo": settings.DB_ECHO}
if "postgresql" in settings.DATABASE_URL:
    _engine_kwargs.update({
        "pool_size": settings.DB_POOL_SIZE,
        "max_overflow": settings.DB_MAX_OVERFLOW,
        "pool_pre_ping": True,   # 使用前校验连接有效性，避免空闲连接被服务端断开
    })
engine = create_async_engine(settings.DATABASE_URL, **_engine_kwargs)

async_session_maker = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False
)

Base = declarative_base()


class AICaseFile(Base):
    __tablename__ = "ai_case_files"

    id = Column(Integer, primary_key=True, index=True)
    task_name = Column(String(255), nullable=False)
    case_count = Column(Integer, default=0)
    md_path = Column(String(512), nullable=True)
    xmind_path = Column(String(512), nullable=True)
    xlsx_path = Column(String(512), nullable=True)
    cases_data = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    created_by = Column(String(100), nullable=True, index=True)
    project_id = Column(Integer, nullable=True, index=True)   # 所属工作空间

    # ── 文档变更追踪字段 ────────────────────────────────────────────────
    # 需求文档内容的 MD5 哈希，用于检测文档是否发生变更
    doc_hash = Column(String(64), nullable=True, index=True)
    # 需求文档原始文本（用于后续 Diff 分析，截断保存前 20000 字）
    doc_content = Column(Text, nullable=True)
    # 上一版本的 AICaseFile.id；初次生成时为 None，增量更新后指向父版本
    parent_id = Column(Integer, nullable=True, index=True)
    # 本次相对上一版本的变更摘要（AI 生成的一句话描述）
    diff_summary = Column(Text, nullable=True)
    # 记录状态：active（当前有效版本） / deprecated（已被新版本替代）
    record_status = Column(String(20), default="active", nullable=False)
    # 生成状态：generating（后台生成中） / done（已完成） / failed（失败）
    gen_status = Column(String(20), default="done", nullable=False)
    # 生成进度（0-100），后台任务每次推 WebSocket 时同步写库，前端重连后可恢复进度
    gen_progress = Column(Integer, default=0, nullable=False)

    # ── 需求追踪字段 ────────────────────────────────────────────────────
    # 结构化需求列表：[{id, module, title, description, priority}]
    requirements_data = Column(JSON, nullable=True)
    # 用例-需求映射：{mapped_at, mappings: [{case_id, req_refs:[...]}]}
    traceability_data = Column(JSON, nullable=True)

    # 列表查询常同时按 record_status + gen_status 过滤
    __table_args__ = (
        Index("ix_ai_case_files_status", "record_status", "gen_status"),
    )


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(100), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(50), default="user")
    created_at = Column(DateTime, default=datetime.utcnow)


class Project(Base):
    """工作空间（项目）：数据隔离的顶层单元。
    每个用户可创建多个工作空间，通过 ProjectMember 控制成员访问。
    admin 角色可跨工作空间查看所有数据。
    """
    __tablename__ = "projects"

    id          = Column(Integer, primary_key=True, index=True)
    name        = Column(String(100), nullable=False)
    description = Column(String(500), default="")
    owner       = Column(String(100), nullable=False, index=True)   # 创建人用户名
    created_at  = Column(DateTime, default=datetime.utcnow)
    updated_at  = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ProjectMember(Base):
    """工作空间成员关系。role: owner（可管理成员）/ member（只读写数据）。"""
    __tablename__ = "project_members"

    id         = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, nullable=False, index=True)
    username   = Column(String(100), nullable=False, index=True)
    role       = Column(String(20), default="member")   # owner / member
    joined_at  = Column(DateTime, default=datetime.utcnow)

    # 复合唯一索引：check_access 每次请求都按 (project_id, username) 查询，必须有
    __table_args__ = (
        Index("ix_project_members_project_user", "project_id", "username", unique=True),
    )


class ApiProject(Base):
    __tablename__ = "api_projects"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    base_url = Column(String(1024), nullable=False)
    description = Column(Text, nullable=True)
    auth_type = Column(String(50), default="none")
    auth_config = Column(JSON, nullable=True)
    global_headers = Column(JSON, nullable=True)
    setup_cases = Column(JSON, nullable=True)
    auth_error_patterns = Column(JSON, nullable=True)
    proxy_url = Column(String(512), nullable=True, default="")
    hosts_map = Column(Text, nullable=True, default="")
    environments = Column(JSON, nullable=True)  # [{name, base_url}] 多环境配置
    created_by = Column(String(100), nullable=True, index=True)
    workspace_id = Column(Integer, nullable=True, index=True)  # 所属工作空间（避免与自身 project 概念冲突）
    created_at = Column(DateTime, default=datetime.utcnow)


class ApiCase(Base):
    __tablename__ = "api_cases"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, nullable=False, index=True)
    name = Column(String(255), nullable=False)
    module = Column(String(100), default="通用")
    method = Column(String(10), default="GET")
    path = Column(String(1024), nullable=False, default="/")
    headers = Column(JSON, nullable=True)
    params = Column(JSON, nullable=True)
    body_type = Column(String(20), default="json")   # json / form / multipart / raw / none
    body = Column(JSON, nullable=True)
    body_raw = Column(Text, nullable=True)           # raw 文本体
    assertions = Column(JSON, nullable=True)
    var_extracts = Column(JSON, nullable=True)   # [{name, path}] 变量提取规则
    priority = Column(String(10), default="P1")
    enabled = Column(Boolean, default=True)
    description = Column(Text, nullable=True, default='')
    timeout_ms = Column(Integer, nullable=True)  # 用例级超时（毫秒），None=使用项目默认30s
    dataset_id = Column(Integer, nullable=True, index=True)  # 默认数据集，让定时任务不用传文件也能跑数据驱动
    # 用例级前置：[{project_id, case_id, label}]，形态与 ApiProject.setup_cases 一致，
    # 只是作用域从整个批次收窄到这一条用例（状态依赖接口用得上：先点赞才能取消点赞）
    setup_cases = Column(JSON, nullable=True)
    # 轮询等待配置（异步任务"创建→查询结果"场景）：
    # {path, expect, mode(equals/contains/exists/not_empty), interval_ms, max_wait_ms}
    # 执行时首发请求后若条件未满足，按 interval 重发同一请求直到满足或超时
    poll_config = Column(JSON, nullable=True)
    # 模块内手动排序序号：NULL=从未排过序（按 created_at 排在已排序用例之后），
    # 重排时后端按项目全量写连续序号；新建用例保持 NULL 自然追加到末尾
    sort_order = Column(Integer, nullable=True)
    # 用例级环境绑定：值为项目 environments 里的 name，执行时该用例单独走对应 base_url；
    # NULL/空=跟随项目默认（或执行时批次选择的环境）
    env_name = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ApiAttachment(Base):
    """接口测试的“文件参数”库：上传一次，多个用例按 id 引用。

    只存元信息，字节落在 uploads/attachments/ 下。把二进制存进数据库会让报告、
    备份和 JSON 序列化都跟着膨胀，而且执行时还需要再落一次临时文件。
    """
    __tablename__ = "api_attachments"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)              # 展示名，默认取文件名
    filename = Column(String(512), nullable=False)          # 原始文件名，multipart 里作为 filename 发给被测系统
    content_type = Column(String(255), default="application/octet-stream")
    size = Column(Integer, default=0)
    storage_path = Column(String(1024), nullable=False, default="")  # 相对 UPLOAD_DIR 的路径
    checksum = Column(String(64), default="", index=True)   # sha256[:16]，同内容秒传去重
    project_id = Column(Integer, nullable=True, index=True)  # None = 全局可用
    workspace_id = Column(Integer, nullable=True, index=True)
    created_by = Column(String(100), nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ApiDataset(Base):
    """CSV 数据集入库：把“上传文件才能跑”的参数化变成“绑个数据集就能跑”。

    数据驱动原先只接受 multipart 文件，定时任务和 CI/CD webhook 根本拿不到文件，
    所以参数化用例永远进不了夜间回归。入库后计划步骤可以直接绑数据集，
    报告也能回溯这次用的是哪一份数据。

    rows 全量存 JSON 但有上限（见 settings.DATASET_*）：超限只存前 N 行，
    被冷掉的行数记在 source_rows / oversize 里，至少不会谎称“全跑完了”。
    """
    __tablename__ = "api_datasets"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    project_id = Column(Integer, nullable=True, index=True)   # None = 不绑项目，各计划均可引用
    workspace_id = Column(Integer, nullable=True, index=True)
    columns = Column(JSON, nullable=True)                     # [列名]，对应 {{var:列名}}
    types = Column(JSON, nullable=True)                       # {列名: int/bool/json/str/null/file}，未标的列保持文本
    rows = Column(JSON, nullable=True)                        # [{列名: 值}]，可能被裁剪
    source_file = Column(String(512), default="")             # 原始文件名，便于回溯
    encoding = Column(String(32), default="")
    renamed = Column(JSON, nullable=True)                     # {原列名: 规范名}
    row_count = Column(Integer, default=0)                    # rows 里实际存了的行数
    source_rows = Column(Integer, default=0)                  # 源 CSV 解析出的有效行数
    truncated = Column(Boolean, default=False)                # 解析阶段就超过 CSV_MAX_ROWS
    oversize = Column(Boolean, default=False)                 # 超过落库上限，只存了部分行
    created_by = Column(String(100), nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class CustomScript(Base):
    __tablename__ = "custom_scripts"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, nullable=True, index=True)   # None = 全局
    name = Column(String(100), nullable=False)
    description = Column(String(500), default='')
    code = Column(Text, nullable=False, default='')
    created_at = Column(DateTime, default=datetime.utcnow)


class ApiLoadConfig(Base):
    __tablename__ = "api_load_configs"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, nullable=False, index=True)
    name = Column(String(255), default="压测配置")
    concurrent_users = Column(Integer, default=10)
    duration = Column(Integer, default=60)
    ramp_up = Column(Integer, default=10)
    created_at = Column(DateTime, default=datetime.utcnow)


class ApiTestReport(Base):
    __tablename__ = "api_test_reports"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, nullable=False, index=True)
    project_name = Column(String(255), default="")
    report_type = Column(String(20), default="unit")  # unit/load
    total = Column(Integer, default=0)
    passed = Column(Integer, default=0)
    failed = Column(Integer, default=0)
    summary = Column(JSON, nullable=True)
    details = Column(JSON, nullable=True)
    analysis = Column(Text, nullable=True)
    created_by = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class GlobalVariable(Base):
    """全局变量池，通过 {{gvar:name}} 在任意项目中引用。
    按工作空间隔离：workspace_id 对应 projects.id，NULL=全局（兼容旧数据）。
    """
    __tablename__ = "global_variables"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False, index=True)
    value = Column(Text, nullable=True, default="")
    description = Column(String(500), default="")
    source_project = Column(String(255), default="")
    workspace_id = Column(Integer, nullable=True, index=True)  # 所属工作空间
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class MockRule(Base):
    """Mock 规则：匹配请求路径+方法，返回预设响应体。"""
    __tablename__ = "mock_rules"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, nullable=True, index=True)  # 关联接口项目，None=全局
    name = Column(String(255), nullable=False)
    method = Column(String(10), default="GET")     # GET/POST/PUT/DELETE/ANY
    path = Column(String(1024), nullable=False)    # 匹配路径，如 /api/users/{id}
    status_code = Column(Integer, default=200)
    response_headers = Column(JSON, nullable=True)  # {"Content-Type": "application/json"}
    response_body = Column(Text, nullable=True)    # 响应体，支持 {{var}} 模板
    match_params = Column(JSON, nullable=True)     # {key: value} 请求参数匹配条件，空=匹配所有
    source = Column(String(20), default="manual")  # 规则来源：manual / ai / from_case
    ai_prompt = Column(Text, nullable=True)         # 生成该规则的输入文本，便于重新生成
    delay_ms = Column(Integer, default=0)          # 模拟延迟（毫秒）
    enabled = Column(Boolean, default=True)
    description = Column(Text, nullable=True, default="")
    created_by = Column(String(100), nullable=True)
    workspace_id = Column(Integer, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class TestPlan(Base):
    """测试计划：将若干接口用例按顺序组合，共享变量上下文，生成步骤级报告。"""
    __tablename__ = "test_plans"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True, default="")
    project_id = Column(Integer, nullable=True, index=True)
    status = Column(String(50), default="pending")
    proxy_url = Column(String(512), nullable=True, default="")
    hosts_map = Column(Text, nullable=True, default="")
    created_by = Column(String(100), nullable=True, index=True)
    webhook_token = Column(String(128), nullable=True, index=True)
    cron_expr = Column(String(100), nullable=True)     # Cron 表达式，如 "0 9 * * 1-5"
    cron_enabled = Column(Boolean, default=False)      # 是否启用定时执行
    # ── IM 群机器人通知（飞书/钉钉/企微）────────────────────────────────
    # 计划级配置优先；留空则回退全局 ALERT_WEBHOOK_* ，便于“不同计划发不同群”
    notify_enabled = Column(Boolean, default=True)              # 是否推送执行结果
    notify_webhook_url = Column(String(512), nullable=True, default="")
    notify_webhook_type = Column(String(20), nullable=True, default="")  # feishu/dingtalk/wecom
    notify_events = Column(String(64), nullable=True, default="")        # 逗号分隔 start/success/failed/aborted，留空=后三者
    workspace_id = Column(Integer, nullable=True, index=True)  # 所属工作空间
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class TestPlanStep(Base):
    """测试计划步骤：每步对应一条 ApiCase，记录排序、是否启用。"""
    __tablename__ = "test_plan_steps"

    id = Column(Integer, primary_key=True, index=True)
    plan_id = Column(Integer, nullable=False, index=True)
    case_id = Column(Integer, nullable=False)                  # 关联 api_cases.id
    case_project_id = Column(Integer, nullable=True)           # 冗余，方便展示
    sort_order = Column(Integer, default=0)
    enabled = Column(Boolean, default=True)
    dataset_id = Column(Integer, nullable=True, index=True)  # 绑数据集：本步骤按行重复执行 N 次
    created_at = Column(DateTime, default=datetime.utcnow)


class TestPlanReport(Base):
    """测试计划执行报告：记录一次完整执行的汇总及每步结果。"""
    __tablename__ = "test_plan_reports"

    id = Column(Integer, primary_key=True, index=True)
    plan_id = Column(Integer, nullable=False, index=True)
    plan_name = Column(String(255), default="")
    total = Column(Integer, default=0)
    passed = Column(Integer, default=0)
    failed = Column(Integer, default=0)
    pass_rate = Column(Float, default=0)
    # details: [{step, case_id, case_name, status, duration_ms, assertions, error, extracted_vars, ...}]
    details = Column(JSON, nullable=True)
    var_snapshot = Column(JSON, nullable=True)  # 执行完毕时的共享变量快照
    analysis = Column(Text, nullable=True)
    created_by = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class PentestTask(Base):
    """渗透测试任务：一次扫描的配置与执行状态，按工作空间隔离。"""
    __tablename__ = "pentest_tasks"

    id           = Column(Integer, primary_key=True, index=True)
    name         = Column(String(255), nullable=False)
    workspace_id = Column(Integer, nullable=True, index=True)   # 所属工作空间
    project_id   = Column(Integer, nullable=True, index=True)   # 关联接口项目（借用认证/BaseURL）
    created_by   = Column(String(100), nullable=True, index=True)
    executed_by  = Column(String(100), nullable=True)            # 最近一次触发扫描的用户
    status       = Column(String(20), default="pending")        # pending/running/done/failed
    scan_modules = Column(JSON, nullable=True)                  # ["unauth","idor","sensitive","sqli"]
    case_ids     = Column(JSON, nullable=True)                  # 指定扫描的用例 id 列表，空=全部
    concurrency  = Column(Integer, default=3)                   # 最大并发请求数
    second_headers = Column(JSON, nullable=True)                # 越权检测第二账号认证头（横向越权 B 访问 A 资源）
    # 汇总：执行完毕后写入
    total_checks = Column(Integer, default=0)
    high_count   = Column(Integer, default=0)
    medium_count = Column(Integer, default=0)
    low_count    = Column(Integer, default=0)
    info_count   = Column(Integer, default=0)
    created_at   = Column(DateTime, default=datetime.utcnow)
    finished_at  = Column(DateTime, nullable=True)


class PentestFinding(Base):
    """渗透测试发现的单条漏洞记录。"""
    __tablename__ = "pentest_findings"

    id               = Column(Integer, primary_key=True, index=True)
    task_id          = Column(Integer, nullable=False, index=True)  # → PentestTask.id
    vuln_type        = Column(String(50), nullable=False)           # unauth/idor/sensitive/sqli
    severity         = Column(String(10), default="medium")         # high/medium/low/info
    endpoint         = Column(String(512), default="")              # METHOD /path
    payload          = Column(Text, nullable=True)                  # 发送的 payload（若有）
    evidence         = Column(Text, nullable=True)                  # 响应摘要（截断200字）
    request_detail   = Column(JSON, nullable=True)                  # {method, url, headers, body}
    suggestion       = Column(Text, nullable=True)                  # AI 生成的修复建议
    confidence       = Column(String(20), default="suspected")      # confirmed=确定 / suspected=疑似需人工确认
    created_at       = Column(DateTime, default=datetime.utcnow)


class DocumentChunk(Base):
    """文档分段向量表，用于 RAG 检索。
    PostgreSQL 环境下存储 pgvector 向量；SQLite 环境下 embedding 列存 None，退化为关键词检索。
    """
    __tablename__ = "document_chunks"

    id           = Column(Integer, primary_key=True, index=True)
    source_id    = Column(Integer, nullable=False, index=True)   # AICaseFile.id
    source_type  = Column(String(20), nullable=False, index=True) # "ai_case"（历史 "ui_case" 数据已随 WebUI 模块清理）
    chunk_index  = Column(Integer, nullable=False)
    content      = Column(Text, nullable=False)                  # 原始文本段落
    # pgvector 列：PostgreSQL 时存 1536 维向量，SQLite 时列不存在（create_all 跳过）
    embedding    = Column(PgVector(1536), nullable=True) if _PGVECTOR_AVAILABLE else Column(Text, nullable=True)
    created_at   = Column(DateTime, default=datetime.utcnow)


async def init_database():
    # PostgreSQL 环境下启用 pgvector 扩展。
    # 必须在独立事务中执行：asyncpg 遇到任何错误都会把当前事务标记为 aborted，
    # 若与 create_all 共用同一 engine.begin() 事务块，扩展创建失败后整个建表事务
    # 全部回滚（PostgreSQL 静默拒绝，SQLAlchemy 不抛异常），导致所有表都没建出来。
    if "postgresql" in settings.DATABASE_URL:
        try:
            async with engine.begin() as conn:
                await conn.execute(__import__('sqlalchemy').text("CREATE EXTENSION IF NOT EXISTS vector"))
        except Exception as e:
            __import__('loguru').logger.warning(f"[init_db] pgvector 扩展创建跳过（可能已存在）: {e}")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # ── 一次性清理：WebUI 自动化模块已移除，删除其遗留数据表 ──────────────────
    # create_all 只建表不删表；模型删除后这些表不会再被创建，此处显式 DROP
    # 以清除历史数据。表删掉后下次启动 DROP IF EXISTS 为空操作，安全幂等。
    _drop_sql = __import__('sqlalchemy').text
    _drop_tables = [
        "element_aliases", "task_env_vars", "test_reports",
        "test_results", "test_cases", "test_tasks",
    ]
    for _t in _drop_tables:
        try:
            async with engine.begin() as conn:
                await conn.execute(_drop_sql(f"DROP TABLE IF EXISTS {_t}"))
        except Exception as _e:
            __import__('loguru').logger.warning(f"[init_db] DROP TABLE {_t} 跳过: {_e}")

    # WebUI 用例的文档分段已无归属，清掉避免 RAG 检索到孤立内容
    try:
        async with engine.begin() as conn:
            await conn.execute(_drop_sql("DELETE FROM document_chunks WHERE source_type = 'ui_case'"))
    except Exception:
        pass  # 表不存在或无该类数据

    # 兼容旧库：自动补齐新增列。
    # 每条 ALTER TABLE 必须独立事务：asyncpg 遇到"列已存在"错误会把当前事务标记为
    # aborted，若共用同一事务，后续所有 DDL 全部被静默跳过，导致新列未能添加。
    _sql = __import__('sqlalchemy').text
    _log = __import__('loguru').logger
    _admin = settings.DEFAULT_USERNAME

    for ddl in [
        "ALTER TABLE api_test_reports ADD COLUMN analysis TEXT",
        "ALTER TABLE api_cases ADD COLUMN description TEXT",
        "ALTER TABLE api_cases ADD COLUMN body_type VARCHAR(20) DEFAULT 'json'",
        "ALTER TABLE api_cases ADD COLUMN body_raw TEXT",
        "ALTER TABLE api_cases ADD COLUMN var_extracts JSON",
        "ALTER TABLE api_cases ADD COLUMN env_name VARCHAR(100)",
        "ALTER TABLE global_variables ADD COLUMN source_project VARCHAR(255) DEFAULT ''",
        "ALTER TABLE api_projects ADD COLUMN setup_cases JSON",
        "ALTER TABLE api_projects ADD COLUMN auth_error_patterns JSON",
        "ALTER TABLE api_projects ADD COLUMN proxy_url VARCHAR(512) DEFAULT ''",
        "ALTER TABLE api_projects ADD COLUMN hosts_map TEXT DEFAULT ''",
        # test_plans / test_plan_steps / test_plan_reports 由 create_all 自动建表，无需 ALTER
        "ALTER TABLE test_plans ADD COLUMN proxy_url VARCHAR(512) DEFAULT ''",
        "ALTER TABLE test_plans ADD COLUMN hosts_map TEXT DEFAULT ''",
        "ALTER TABLE test_plan_reports ADD COLUMN analysis TEXT",
        # ai_case_files 文档变更追踪字段（兼容旧库）
        "ALTER TABLE ai_case_files ADD COLUMN doc_hash VARCHAR(64)",
        "ALTER TABLE ai_case_files ADD COLUMN doc_content TEXT",
        "ALTER TABLE ai_case_files ADD COLUMN parent_id INTEGER",
        "ALTER TABLE ai_case_files ADD COLUMN diff_summary TEXT",
        "ALTER TABLE ai_case_files ADD COLUMN record_status VARCHAR(20) DEFAULT 'active'",
        "ALTER TABLE ai_case_files ADD COLUMN gen_status VARCHAR(20) DEFAULT 'done'",
        "ALTER TABLE ai_case_files ADD COLUMN requirements_data JSON",
        "ALTER TABLE ai_case_files ADD COLUMN traceability_data JSON",
        "ALTER TABLE ai_case_files ADD COLUMN gen_progress INTEGER DEFAULT 0",
        # 权限隔离：created_by 字段（NULL = 历史数据，对所有用户可见）
        "ALTER TABLE ai_case_files ADD COLUMN created_by VARCHAR(100)",
        "ALTER TABLE api_projects ADD COLUMN created_by VARCHAR(100)",
        "ALTER TABLE test_plans ADD COLUMN created_by VARCHAR(100)",
        # CI/CD webhook token
        "ALTER TABLE test_plans ADD COLUMN webhook_token VARCHAR(128)",
        # 接口测试报告 / 测试计划报告执行者字段
        "ALTER TABLE api_test_reports ADD COLUMN created_by VARCHAR(100)",
        "ALTER TABLE test_plan_reports ADD COLUMN created_by VARCHAR(100)",
        # 工作空间 project_id（各业务表）
        "ALTER TABLE ai_case_files ADD COLUMN project_id INTEGER",
        "ALTER TABLE api_projects  ADD COLUMN workspace_id INTEGER",
        "ALTER TABLE test_plans    ADD COLUMN workspace_id INTEGER",
        "ALTER TABLE global_variables ADD COLUMN workspace_id INTEGER",
        # 渗透测试：executed_by 记录最近一次触发扫描的用户（兼容旧库）
        "ALTER TABLE pentest_tasks ADD COLUMN executed_by VARCHAR(100)",
        # 多环境支持
        "ALTER TABLE api_projects ADD COLUMN environments JSON",
        # global_headers（已在模型定义，兼容旧库）
        "ALTER TABLE api_projects ADD COLUMN global_headers JSON",
        # 测试计划定时执行
        "ALTER TABLE test_plans ADD COLUMN cron_expr VARCHAR(100)",
        "ALTER TABLE test_plans ADD COLUMN cron_enabled BOOLEAN DEFAULT 0",
        # 用例级超时
        "ALTER TABLE api_cases ADD COLUMN timeout_ms INTEGER",
        # Mock 规则请求参数匹配
        "ALTER TABLE mock_rules ADD COLUMN match_params JSON",
        # Mock 规则来源溯源与 AI 生成输入（兼容旧库）
        "ALTER TABLE mock_rules ADD COLUMN source VARCHAR(20) DEFAULT 'manual'",
        "ALTER TABLE mock_rules ADD COLUMN ai_prompt TEXT",
        # 渗透测试：越权第二账号认证头 + 漏洞置信度分级
        "ALTER TABLE pentest_tasks ADD COLUMN second_headers JSON",
        "ALTER TABLE pentest_findings ADD COLUMN confidence VARCHAR(20) DEFAULT 'suspected'",
        # 测试计划：IM 群机器人通知配置（兼容旧库）
        "ALTER TABLE test_plans ADD COLUMN notify_enabled BOOLEAN DEFAULT 1",
        "ALTER TABLE test_plans ADD COLUMN notify_webhook_url VARCHAR(512) DEFAULT ''",
        "ALTER TABLE test_plans ADD COLUMN notify_webhook_type VARCHAR(20) DEFAULT ''",
        "ALTER TABLE test_plans ADD COLUMN notify_events VARCHAR(64) DEFAULT ''",
        # 数据集入库：用例 / 计划步骤绑数据集（兼容旧库）
        "ALTER TABLE api_cases ADD COLUMN dataset_id INTEGER",
        "ALTER TABLE test_plan_steps ADD COLUMN dataset_id INTEGER",
        # 数据集列类型后缀（uid:int / code:str / doc:file）
        "ALTER TABLE api_datasets ADD COLUMN types JSON",
        # 用例级前置用例（状态依赖接口需要先跑一步造数据）
        "ALTER TABLE api_cases ADD COLUMN setup_cases JSON",
        # 轮询等待配置（异步任务"创建→查询结果"接口对，需等到 done 再取结果）
        "ALTER TABLE api_cases ADD COLUMN poll_config JSON",
        # 用例手动排序（模块内上移/下移）
        "ALTER TABLE api_cases ADD COLUMN sort_order INTEGER",
    ]:
        try:
            async with engine.begin() as conn:
                await conn.execute(_sql(ddl))
        except Exception:
            pass  # 列已存在则忽略

    # 数据迁移：将 created_by = NULL 的历史数据归属到 admin
    for table in ["ai_case_files", "api_projects", "test_plans"]:
        try:
            async with engine.begin() as conn:
                result = await conn.execute(
                    _sql(f"UPDATE {table} SET created_by = :u WHERE created_by IS NULL"),
                    {"u": _admin},
                )
                if result.rowcount:
                    _log.info(f"[init_db] {table}: {result.rowcount} 条历史数据 created_by 归属到 {_admin}")
        except Exception:
            pass

    # ── 默认工作空间：确保存在，并把旧数据和所有用户纳入 ──────────────────
    try:
        async with engine.begin() as conn:
            # 1. 建或找默认工作空间（名称固定为"默认空间"）
            row = await conn.execute(
                _sql("SELECT id FROM projects WHERE name = '默认空间' LIMIT 1")
            )
            default_ws = row.fetchone()
            if not default_ws:
                await conn.execute(
                    _sql("INSERT INTO projects (name, description, owner, created_at, updated_at) "
                         "VALUES ('默认空间', '系统默认工作空间，旧数据自动归入', :owner, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"),
                    {"owner": _admin},
                )
                row = await conn.execute(
                    _sql("SELECT id FROM projects WHERE name = '默认空间' LIMIT 1")
                )
                default_ws = row.fetchone()
                _log.info(f"[init_db] 默认工作空间已创建 id={default_ws[0]}")

            ws_id = default_ws[0]

        # 2. 旧数据（project_id / workspace_id = NULL）归入默认空间
        for table, col in [
            ("ai_case_files", "project_id"),
            ("api_projects",  "workspace_id"),
            ("test_plans",    "workspace_id"),
        ]:
            try:
                async with engine.begin() as conn:
                    r = await conn.execute(
                        _sql(f"UPDATE {table} SET {col} = :ws WHERE {col} IS NULL"),
                        {"ws": ws_id},
                    )
                    if r.rowcount:
                        _log.info(f"[init_db] {table}: {r.rowcount} 条旧数据归入默认空间 id={ws_id}")
            except Exception:
                pass

        # 3. 只把 admin 加入默认空间（普通用户需要被手动邀请到对应工作空间）
        async with engine.begin() as conn:
            existing = await conn.execute(
                _sql("SELECT id FROM project_members WHERE project_id = :ws AND username = :u"),
                {"ws": ws_id, "u": _admin},
            )
            if not existing.fetchone():
                await conn.execute(
                    _sql("INSERT INTO project_members (project_id, username, role, joined_at) "
                         "VALUES (:ws, :u, 'owner', CURRENT_TIMESTAMP)"),
                    {"ws": ws_id, "u": _admin},
                )
                _log.info(f"[init_db] admin 加入默认空间（owner）")

    except Exception as e:
        _log.warning(f"[init_db] 默认工作空间初始化异常（可忽略）: {e}")


async def get_db():
    async with async_session_maker() as session:
        try:
            yield session
        finally:
            await session.close()
