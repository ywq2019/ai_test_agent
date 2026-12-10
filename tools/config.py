"""
项目配置管理
"""
from pydantic_settings import BaseSettings
from typing import List


class Settings(BaseSettings):
    APP_NAME: str = "AI测试工具平台"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = True

    HOST: str = "0.0.0.0"
    PORT: int = 4000

    CORS_ORIGINS: List[str] = ["*"]

    DATABASE_URL: str = "sqlite+aiosqlite:///./uitest_agent.db"

    # Redis 连接串（ARQ 任务队列）。留空则任务队列降级为 BackgroundTasks。
    # Docker 部署时设为 redis://redis:6379/0
    REDIS_URL: str = ""

    AI_API_KEY: str = ""
    AI_API_URL: str = "https://api.deepseek.com"
    AI_MODEL: str = "deepseek-v4-flash"
    AI_MODEL_NAME: str = "DeepSeek V4 Flash"
    AI_TEMPERATURE: float = 0.5
    # 需求图片（原型图 / 界面截图 / 流程图）解读用的视觉模型；留空则复用 AI_MODEL。
    # 所选模型不支持图片时，生成流程不中断，仅在结果中提示图片未解析。
    AI_VISION_MODEL: str = ""

    PLAYWRIGHT_BROWSERS: List[str] = ["chromium"]   # PDF 导出渲染用浏览器

    MAX_UPLOAD_SIZE: int = 20 * 1024 * 1024
    DOCUMENT_TIMEOUT: int = 10

    # ── 接口测试 CSV 数据驱动 ────────────────────────────────────────────
    CSV_MAX_ROWS: int = 500          # 单个 CSV 数据集参与执行的行数上限（超出部分截断）
    CSV_MAX_DELAY_MS: int = 5000     # 行间隔上限，防止误填把后台任务挂死

    # ── CSV 数据集入库（供定时任务 / CI webhook 复用）─────────────────────
    # rows 整包进 JSON 列，不设上限会让库体积随上传次数线性膨胀，
    # 备份、报告导出也会跟着一起变慢。
    DATASET_MAX_ROWS: int = 2000            # 落库的数据行上限
    DATASET_MAX_BYTES: int = 2 * 1024 * 1024  # rows 序列化后的字节上限
    DATASET_PREVIEW_ROWS: int = 20          # 详情接口回传的预览行数

    # ── 生成式文件参数（{{file_bytes(1024)}} / CSV 的 file 列）─────────────────
    # 这类文件不落盘、发请求前按大小现造，没一道硬闸的话一句 {{file_of_size('999g')}}
    # 就能把执行进程的内存吃穿，所以必须显式上限。
    FILE_GEN_MAX_BYTES: int = 50 * 1024 * 1024

    REPORT_OUTPUT_DIR: str = "./reports"
    SCREENSHOT_DIR: str = "./screenshots"
    LOG_DIR: str = "./logs"
    UPLOAD_DIR: str = "./uploads"
    AI_CASES_DIR: str = ""          # 留空时由 ai_case_generator 按规则推导，Docker 下设为 /data/ai_cases
    LOG_RETENTION_DAYS: int = 7     # 日志保留天数
    LLM_CONCURRENCY: int = 6        # 全局 LLM 并发上限
    LLM_SEM_TIMEOUT: int = 60       # LLM Semaphore 等待超时（秒），超时返回"系统繁忙"
    MAX_ACTIVE_GENERATE: int = 3    # 同时进行的 AI 生成任务上限，超出返回 429

    # ── 磁盘自动清理（服务启动 + 每日定时，随日志清理同批执行）───────────────
    # 需求上传的临时副本在生成解析后即被删除，这里只兜底扫掉「只传不生成 /
    # diff 后放弃更新」残留的孤儿批次；截图则是持续累积的历史产物。
    CLEANUP_ENABLED: bool = True              # 磁盘清理总开关，False 时整项跳过
    UPLOAD_BATCH_RETENTION_HOURS: int = 24    # uploads/documents 孤儿批次保留时长（小时）
    SCREENSHOT_RETENTION_DAYS: int = 30       # screenshots 截图保留天数（超期删除文件，目录保留）

    # ── 数据库连接池（仅 PostgreSQL 生效）──────────────────────────────────────
    DB_ECHO: bool = False          # SQL 日志回显（默认关闭，生产性能敏感）
    DB_POOL_SIZE: int = 20         # 连接池大小
    DB_MAX_OVERFLOW: int = 30      # 连接池溢出上限

    # ── 告警推送 ───────────────────────────────────────────────────────────────
    # 支持钉钉/企业微信/飞书 Webhook；留空则关闭告警
    ALERT_WEBHOOK_URL: str = ""
    # "dingtalk" | "wecom" | "feishu"
    ALERT_WEBHOOK_TYPE: str = "wecom"
    # 同一条错误在此秒数内只推送一次（防刷屏），默认 5 分钟
    ALERT_RATE_LIMIT_SECONDS: int = 300

    # ── 对外访问地址（IM 通知卡片里的链接必须用别人能打开的绝对地址） ──────────
    # 留空时通知卡片不带「查看报告」按钮，只推文字摘要；
    # Docker / nginx / 内网 IP 场景必须显式配成 http://<对外IP或域名>:<端口>
    PUBLIC_BASE_URL: str = ""
    # 测试计划报告只读分享链接有效期（小时），默认 7 天，与 JWT_EXPIRE_HOURS 对齐
    PLAN_REPORT_SHARE_HOURS: int = 24 * 7

    # ── 鉴权 ──────────────────────────────────────────────────────────────────
    SECRET_KEY: str = "ai-test-agent-secret-key-change-in-production-2024"
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_HOURS: int = 24 * 7   # token 有效期 7 天
    DEFAULT_USERNAME: str = "admin"
    DEFAULT_PASSWORD: str = "admin123"

    class Config:
        env_file = ".env"


settings = Settings()
