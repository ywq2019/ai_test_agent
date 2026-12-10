"""
AI 测试工具平台 - FastAPI 应用入口
基于 LangChain 技能体系 + 多模块 REST/WebSocket 服务
"""
import asyncio
import sys
import os

# ── 从 .env 预加载 PLAYWRIGHT_BROWSERS_PATH（必须在 Playwright 初始化前设置）──
# pydantic_settings 读取 .env 但不会自动写入 os.environ，需要手动处理
_env_file = os.path.join(os.path.dirname(__file__), ".env")
if os.path.exists(_env_file):
    with open(_env_file, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if _line.startswith("PLAYWRIGHT_BROWSERS_PATH=") and "=" in _line:
                _k, _v = _line.split("=", 1)
                _v = _v.strip().strip('"').strip("'")
                if _v:
                    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", _v)

# ── Windows 事件循环策略修复（必须在任何 asyncio 操作前设置）────────────────
# Playwright 需要 ProactorEventLoop 才能在 Windows 上启动浏览器子进程
# 放在模块级别确保 uvicorn reload 模式下子进程也能正确设置
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from loguru import logger

from api.routes import router as api_router
from api.websocket import websocket_endpoint
from api.websocket_manager import ws_manager
from tools.database import init_database
from tools.config import settings
from skills.langchain_tools import tool_registry


async def _log_cleanup_loop():
    """每天凌晨 00:05 执行日志清理 + 孤儿文件扫描 + 磁盘清理，服务启动时也立即执行一次。"""
    from tools.logger import clean_logs
    from tools.disk_cleanup import run_disk_cleanup
    # 启动时先清理一次
    try:
        clean_logs()
    except Exception as e:
        logger.warning(f"启动时日志清理失败: {e}")
    try:
        await _clean_orphan_case_files()
    except Exception as e:
        logger.warning(f"启动时孤儿文件清理失败: {e}")
    try:
        # 纯文件 IO，放线程池执行避免阻塞事件循环
        await asyncio.to_thread(run_disk_cleanup)
    except Exception as e:
        logger.warning(f"启动时磁盘清理失败: {e}")

    while True:
        # 等到下一个 00:05
        import time
        from datetime import datetime, timedelta
        now = datetime.now()
        next_run = (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
        sleep_secs = (next_run - now).total_seconds()
        logger.info(f"下次日志/孤儿文件清理将在 {next_run.strftime('%Y-%m-%d %H:%M:%S')} 执行")
        await asyncio.sleep(sleep_secs)
        try:
            clean_logs()
        except Exception as e:
            logger.warning(f"定时日志清理失败: {e}")
        try:
            await _clean_orphan_case_files()
        except Exception as e:
            logger.warning(f"定时孤儿文件清理失败: {e}")
        try:
            await asyncio.to_thread(run_disk_cleanup)
        except Exception as e:
            logger.warning(f"定时磁盘清理失败: {e}")


async def _clean_orphan_case_files():
    """扫描 AI 用例输出目录，删除数据库中已无记录的孤儿文件。"""
    from tools.database import async_session_maker, AICaseFile
    from tools.config import settings
    from pathlib import Path
    from sqlalchemy import select

    ai_cases_dir = Path(settings.AI_CASES_DIR) if settings.AI_CASES_DIR else None
    if not ai_cases_dir or not ai_cases_dir.exists():
        return

    async with async_session_maker() as db:
        result = await db.execute(select(AICaseFile.md_path, AICaseFile.xmind_path))
        rows = result.fetchall()

    # 数据库中所有已知文件名（取 stem 部分匹配，避免绝对路径差异）
    known = set()
    for md, xmind in rows:
        for p in [md, xmind]:
            if p:
                known.add(Path(p).name)

    removed = []
    for f in ai_cases_dir.glob("cases_*"):
        if f.name not in known:
            f.unlink(missing_ok=True)
            removed.append(f.name)

    if removed:
        logger.info(f"孤儿文件清理: 删除 {len(removed)} 个无记录文件: {removed}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting AI 测试工具平台...")

    # ── 生产安全检查 ──────────────────────────────────────────────────────
    # 列出所有已知的默认/占位值，任意一个匹配都触发警告
    _DEFAULT_SECRETS = {
        "ai-test-agent-secret-key-change-in-production-2024",
        "change-me-in-production-use-python-secrets-token-hex-32",
    }
    _DEFAULT_PWD    = "admin123"
    _DEFAULT_DB_PWD = "uitest123456"
    _WARN = "\n" + "!" * 70

    if settings.SECRET_KEY in _DEFAULT_SECRETS:
        logger.warning(
            _WARN +
            "\n!  安全警告：SECRET_KEY 使用默认值，JWT Token 存在伪造风险！" +
            "\n!  请在 .env 文件中设置强随机密钥：" +
            "\n!  SECRET_KEY=<随机64位字符串>" +
            "\n!  生成命令：python -c \"import secrets; print(secrets.token_hex(32))\"" +
            _WARN
        )

    if settings.DEFAULT_PASSWORD == _DEFAULT_PWD:
        logger.warning(
            _WARN +
            "\n!  安全警告：默认管理员密码为 admin123，建议部署后立即在用户管理页修改！" +
            _WARN
        )

    db_url = settings.DATABASE_URL or ""
    if _DEFAULT_DB_PWD in db_url:
        logger.warning(
            _WARN +
            "\n!  安全警告：数据库密码使用默认值 uitest123456！" +
            "\n!  请在 .env.docker 中修改 DATABASE_URL 里的密码，" +
            "\n!  并同步修改 docker-compose.yml 中 POSTGRES_PASSWORD。" +
            _WARN
        )

    # 初始化数据库
    await init_database()
    logger.info("Database initialized")

    # 创建必要目录
    os.makedirs(settings.LOG_DIR, exist_ok=True)
    os.makedirs(settings.SCREENSHOT_DIR, exist_ok=True)
    os.makedirs(settings.REPORT_OUTPUT_DIR, exist_ok=True)
    os.makedirs(os.path.join(settings.UPLOAD_DIR, "documents"), exist_ok=True)

    # 注册 LangChain 工具
    tool_registry.register_all()
    logger.info("LangChain tools registered")

    # 初始化 ARQ 任务队列（可选，Redis 不可用时自动降级）
    from worker.arq_worker import init_arq_pool
    arq_enabled = await init_arq_pool()
    logger.info(f"ARQ 任务队列: {'Redis 模式' if arq_enabled else '降级模式（BackgroundTasks）'}")

    # 启动日志定时清理后台任务
    cleanup_task = asyncio.create_task(_log_cleanup_loop())
    logger.info("日志定时清理任务已启动（保留 {} 天）".format(
        getattr(settings, "LOG_RETENTION_DAYS", 7)
    ))

    # 从数据库加载全局变量到内存缓存
    from skills.param_resolver import load_global_vars
    await load_global_vars()
    logger.info("全局变量池已加载")

    # ── 重启恢复：将上次服务中断时卡在 generating / cancelling 的记录收尾 ──────
    # generating → failed（任务没了，让用户重新生成）；
    # cancelling → cancelled（用户本来就叫停了，翻成 failed 会让人以为“取消失败”）。
    from sqlalchemy import update as sql_update
    from tools.database import async_session_maker, AICaseFile
    async with async_session_maker() as db:
        result = await db.execute(
            sql_update(AICaseFile)
            .where(AICaseFile.gen_status == "generating")
            .values(gen_status="failed")
            .returning(AICaseFile.id)
        )
        stuck_ids = [row[0] for row in result.fetchall()]
        cancel_result = await db.execute(
            sql_update(AICaseFile)
            .where(AICaseFile.gen_status == "cancelling")
            .values(gen_status="cancelled")
            .returning(AICaseFile.id)
        )
        cancelled_ids = [row[0] for row in cancel_result.fetchall()]
        await db.commit()
    if stuck_ids:
        logger.warning(f"重启恢复：{len(stuck_ids)} 条卡住的生成任务已重置为 failed，ids={stuck_ids}")
        # 通知前端这些任务已失败（如果有 WS 连接）
        for rid in stuck_ids:
            await ws_manager.broadcast(
                {"type": "ai_gen_progress", "percent": 0,
                 "stage": "服务重启，生成任务已中断，请重新生成", "error": True,
                 "record_id": rid},
                client_id="ai_gen",
            )
    if cancelled_ids:
        logger.warning(f"重启恢复：{len(cancelled_ids)} 条取消中的生成任务已置为 cancelled，ids={cancelled_ids}")
        for rid in cancelled_ids:
            await ws_manager.broadcast(
                {"type": "ai_gen_cancelled", "record_id": rid, "case_count": 0,
                 "note": "服务重启，取消中的任务已停止"},
                client_id="ai_gen",
            )

    # 初始化默认管理员账号
    from api.auth import hash_password
    from sqlalchemy import select
    from tools.database import async_session_maker, User
    async with async_session_maker() as db:
        result = await db.execute(select(User).where(User.username == settings.DEFAULT_USERNAME))
        if not result.scalar_one_or_none():
            db.add(User(
                username=settings.DEFAULT_USERNAME,
                password_hash=hash_password(settings.DEFAULT_PASSWORD),
                role="admin"
            ))
            await db.commit()
            logger.info(f"默认管理员账号已创建：{settings.DEFAULT_USERNAME} / {settings.DEFAULT_PASSWORD}")

    # ── 渗透测试：重置上次服务中断时卡住的 running 任务 ──────────────────────
    from api.routes.pentest import _watchdog_reset_stale_tasks
    await _watchdog_reset_stale_tasks()
    logger.info("渗透测试 watchdog 检查完成")

    # 初始化定时执行调度器（APScheduler）
    from api.scheduler import init_scheduler
    await init_scheduler()

    yield

    # 关闭调度器
    from api.scheduler import shutdown_scheduler
    await shutdown_scheduler()

    # 关闭 ARQ 连接池
    from worker.arq_worker import close_arq_pool
    await close_arq_pool()

    # 关闭时取消清理任务
    cleanup_task.cancel()
    try:
        await cleanup_task
    except asyncio.CancelledError:
        pass
    logger.info("Shutting down...")


app = FastAPI(
    title="AI 测试工具平台",
    description=(
        "基于 AI 大模型的智能化自动化测试平台。\n\n"
        "**核心能力：**\n"
        "- **AI 用例生成**：上传需求文档，分段调用大模型按功能模块并行生成测试用例，支持导出 Markdown / XMind\n"
        "- **接口自动化**：支持 AI 生成接口用例、断言、变量提取、前置依赖、压力测试与全局变量池\n"
        "- **测试计划**：跨项目接口用例编排，共享变量上下文，实现端到端链路测试\n"
        "- **多模型支持**：兼容 Claude / DeepSeek / GPT / Gemini / Ollama 等任意 OpenAI 兼容接口\n"
        "- **实时推送**：所有耗时操作通过 WebSocket 实时推送进度，无需轮询\n\n"
        "**GitHub**：https://github.com/ywq2019/ai_test_agent"
    ),
    version=settings.APP_VERSION,
    lifespan=lifespan
)

# ── 全局异常处理：屏蔽堆栈信息，统一返回格式 ─────────────────────────────────
from fastapi import HTTPException as FastAPIHTTPException
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from api.limiter import limiter
from api.exceptions import AppException

# 限流器：以客户端 IP 为维度
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

@app.exception_handler(AppException)
async def app_exception_handler(request: Request, exc: AppException):
    """业务异常：带 code 字段，供前端按错误码分支处理。"""
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "detail": exc.message},
    )

@app.exception_handler(FastAPIHTTPException)
async def http_exception_handler(request: Request, exc: FastAPIHTTPException):
    """标准 HTTPException：不带 code，保持向后兼容。"""
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

# ── 接口耗时 + trace_id 中间件 ────────────────────────────────────────────────
import uuid as _uuid_lib
import time as _time_lib

@app.middleware("http")
async def access_log_middleware(request: Request, call_next):
    """
    为每个请求注入 trace_id，记录接口耗时和状态码。
    trace_id 同时写入响应头 X-Trace-Id，方便前端 / 网关关联日志。
    跳过静态资源路径，避免无效日志噪音。
    """
    path = request.url.path
    # 静态资源跳过
    if any(path.startswith(p) for p in ("/assets/", "/screenshots/", "/reports/")):
        return await call_next(request)

    trace_id = request.headers.get("X-Trace-Id") or _uuid_lib.uuid4().hex[:12]
    start = _time_lib.monotonic()

    # 从 JWT 解析用户名（中间件层，尽力而为）
    username = "-"
    try:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            from api.auth import decode_token
            payload = decode_token(auth_header[7:])
            if payload:
                username = payload.get("sub", "-")
    except Exception:
        pass

    response = await call_next(request)
    elapsed_ms = int((_time_lib.monotonic() - start) * 1000)
    response.headers["X-Trace-Id"] = trace_id

    # 超过 500ms 用 WARNING，4xx/5xx 用 WARNING，其余 INFO
    status = response.status_code
    level = "WARNING" if (elapsed_ms > 500 or status >= 400) else "INFO"
    logger.log(
        level,
        "[{trace}] {method} {path} {status} {ms}ms user={user}",
        trace=trace_id,
        method=request.method,
        path=path,
        status=status,
        ms=elapsed_ms,
        user=username,
    )

    return response

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(f"Unhandled error [{request.method} {request.url.path}]: {type(exc).__name__}: {exc}", exc_info=True)
    return JSONResponse(status_code=500, content={"detail": "服务器内部错误，请稍后重试"})

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 反向代理支持：让 request.client.host 反映真实客户端 IP
# trusted_hosts 限定只信任本机和私有网段的代理，防止客户端伪造 X-Forwarded-For
from starlette.middleware.trustedhost import TrustedHostMiddleware  # noqa: F401 (已内置)
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="*")

# ── JWT 鉴权中间件 ────────────────────────────────────────────────────────────
# 白名单：不需要 token 的路径前缀
_AUTH_WHITELIST = (
    "/api/v1/auth/login",
    "/api/v1/health",
    "/api/v1/shared/",   # 只读分享报告：路由内用 HMAC 签名令牌鉴权（IM 卡片里的链接无登录态）
    "/ws",
    "/assets",
    "/screenshots",
    "/reports",
)

# 下载类接口：浏览器直接跳转无法带 token，单独用路径关键词放行
_DOWNLOAD_PATTERNS = (
    "/download",    # /api/v1/ai-cases/{id}/download
    "/export",      # /api/v1/reports/{id}/export
    "/pdf",         # /api/v1/reports/{id}/pdf  /api/v1/api-test/reports/{id}/pdf  /api/v1/test-plans/reports/{id}/pdf
)

# CI/CD Webhook 触发接口：用自身 token 鉴权，不需要 JWT
_WEBHOOK_PATTERNS = (
    "/trigger",     # /api/v1/test-plans/{id}/trigger?token=xxx
)

@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    # 白名单路径直接放行
    if any(path.startswith(w) for w in _AUTH_WHITELIST):
        return await call_next(request)
    # 下载接口直接放行（浏览器跳转无法携带 Authorization header）
    if any(p in path for p in _DOWNLOAD_PATTERNS):
        return await call_next(request)
    # CI/CD Webhook 触发接口：用自身 token 鉴权，JWT 层跳过
    if any(p in path for p in _WEBHOOK_PATTERNS):
        return await call_next(request)
    # 非 API 路径（前端页面）放行
    if not path.startswith("/api/"):
        return await call_next(request)
    # 验证 token
    from api.auth import decode_token
    token = None
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:]
    if not token or not decode_token(token):
        return JSONResponse(
            status_code=401,
            content={"detail": "未登录或 Token 已过期"}
        )
    return await call_next(request)

# 挂载前端构建产物（模块级，目录固定存在）
_dist_dir = os.path.join(os.path.dirname(__file__), "ui", "dist")


class HashedStaticFiles(StaticFiles):
    """内容哈希命名的构建产物（/assets/xxx.<hash>.js|css）长期缓存。

    文件名带内容哈希，内容一变哈希就变、URL 随之变化，旧 URL 不会被复用，
    因此可安全地让浏览器缓存一年且跳过条件请求（不再产生 304 往返）。
    """
    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers.setdefault(
            "Cache-Control", "public, max-age=31536000, immutable"
        )
        return response


if os.path.exists(_dist_dir):
    app.mount("/assets", HashedStaticFiles(directory=os.path.join(_dist_dir, "assets")), name="assets")

# 挂载截图目录（执行报告中的截图查看），优先读 config 中的 SCREENSHOT_DIR
_screenshots_dir = os.path.abspath(settings.SCREENSHOT_DIR)
os.makedirs(_screenshots_dir, exist_ok=True)
app.mount("/screenshots", StaticFiles(directory=_screenshots_dir), name="screenshots")

# 挂载报告目录（HTML 报告文件直接通过浏览器访问）
_reports_dir = os.path.abspath(settings.REPORT_OUTPUT_DIR)
os.makedirs(_reports_dir, exist_ok=True)
app.mount("/reports", StaticFiles(directory=_reports_dir), name="reports")

app.include_router(api_router, prefix="/api/v1")   # 聚合所有子路由

# Mock 匹配器：/mock/* 不需要 JWT，放在 /api/v1 之外
from api.routes import mock_catch_router
app.include_router(mock_catch_router)

app.websocket("/ws")(websocket_endpoint)


# 前端构建产物（index.html）禁用缓存：
# assets 走内容哈希文件名，可长期缓存；但 index.html 每次 build 引用的哈希会变，
# 一旦浏览器缓存了旧 index.html，重新部署后它会去请求已被删除的旧哈希资源而 404。
# 因此对入口 HTML 强制 no-cache，保证每次拿到的都是引用当前哈希的版本。
_INDEX_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}


@app.get("/")
async def root():
    """返回前端页面"""
    index_file = os.path.join(_dist_dir, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file, headers=_INDEX_HEADERS)
    return {"message": "AI 测试工具平台 API", "version": settings.APP_VERSION}


@app.get("/{full_path:path}")
async def catch_all(full_path: str):
    """Vue Router history 模式支持：所有非 API 路径返回 index.html"""
    # API / WS / 静态资源路径不拦截
    if full_path.startswith(("api/", "ws", "screenshots/", "reports/", "assets/")):
        from fastapi import HTTPException
        raise HTTPException(status_code=404)
    index_file = os.path.join(_dist_dir, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file, headers=_INDEX_HEADERS)
    from fastapi import HTTPException
    raise HTTPException(status_code=404)


if __name__ == "__main__":
    import sys
    if sys.platform == "win32":
        import asyncio
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    import uvicorn
    uvicorn.run(
        "main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=False,
        workers=1,   # 必须单进程：全局 LLM Semaphore / 后台任务计数器均为进程内对象，
                     # 多 worker 会导致各进程独立计数，失去跨用户并发保护效果。
                     # 如需横向扩展，应在负载均衡层部署多个容器实例，并改用 Redis 共享 Semaphore。
        loop="none",   # 阻止 uvicorn 在 Windows 上覆盖为 SelectorEventLoopPolicy
                       # Playwright 需要 ProactorEventLoop 才能启动浏览器子进程
    )
