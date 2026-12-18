"""
接口测试执行引擎
使用 httpx.AsyncClient 执行用例，支持状态码 / JSONPath / 响应时间三种断言
支持：前置用例（setup_cases）自动刷新 token + 鉴权失败自动重试
支持：shared_context 在一次批量执行内复用 client 与前置登录结果（数据驱动用）
"""
import base64
import time
import asyncio
from contextlib import asynccontextmanager
from typing import List, Dict, Any, Optional, Callable
from urllib.parse import urlencode
from loguru import logger
from skills.param_resolver import resolve_obj, resolve_str, set_global_var, flush_global_vars
from skills.attachment_store import is_file_ref as _is_file_ref


def _parse_hosts_map(hosts_text: str) -> dict:
    """将 hosts 文件格式文本解析为 {hostname: ip} 字典。
    支持格式：'47.94.236.243 japi.hqwx.com'，忽略空行和 # 注释。
    """
    result = {}
    for line in (hosts_text or "").splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        parts = line.split()
        if len(parts) >= 2:
            ip = parts[0]
            for hostname in parts[1:]:
                result[hostname] = ip
    return result


# 公共别名，供路由层调用（避免直接访问下划线私有函数）
parse_hosts_map = _parse_hosts_map


try:
    import httpx as _httpx

    class _HostsTransport(_httpx.AsyncHTTPTransport):
        """重写指定域名的连接目标 IP，但保留 Host 请求头（用于 HTTPS SNI + 虚拟主机）。"""

        def __init__(self, hosts_map: dict, **kwargs):
            self._hosts = hosts_map
            super().__init__(**kwargs)

        async def handle_async_request(self, request: _httpx.Request) -> _httpx.Response:
            host = request.url.host
            if host in self._hosts:
                ip = self._hosts[host]
                new_url = request.url.copy_with(host=ip)
                # 重建请求头：移除旧 Host，补上原始 hostname
                new_headers = [
                    (k, v) for k, v in request.headers.multi_items()
                    if k.lower() != 'host'
                ]
                new_headers.append(('host', host))
                content = await request.aread()
                request = _httpx.Request(
                    method=request.method,
                    url=new_url,
                    headers=new_headers,
                    content=content,
                )
            return await super().handle_async_request(request)

except ImportError:
    _HostsTransport = None  # httpx 未安装时降级


def _make_transport(hosts_map: dict, verify: bool = False):
    """根据 hosts_map 返回合适的 transport。"""
    if hosts_map and _HostsTransport is not None:
        return _HostsTransport(hosts_map, verify=verify)
    import httpx
    return httpx.AsyncHTTPTransport(verify=verify)


# 公共别名，供路由层调用
make_transport = _make_transport


def build_proxy_kwargs(proxy_url: str) -> dict:
    """构造 httpx.AsyncClient 的代理参数，兼容 httpx<0.28 的 proxies 与 >=0.28 的 proxy。

    httpx 0.28 起移除了 proxies 参数（改为 proxy），直接使用旧参数会导致执行崩溃。
    """
    if not proxy_url:
        return {}
    if "://" not in proxy_url:
        proxy_url = "http://" + proxy_url
    import httpx as _httpx_mod
    try:
        _major, _minor = (int(x) for x in _httpx_mod.__version__.split(".")[:2])
    except (ValueError, AttributeError):
        return {"proxies": {"all://": proxy_url}}   # 无法解析版本时走旧参数
    if (_major, _minor) >= (0, 28):
        return {"proxy": proxy_url}
    return {"proxies": {"all://": proxy_url}}


def _as_str(val: Any, default: str = "") -> str:
    """占位符解析可能返回非字符串（整个值就是占位符时会做 JSON 类型推断），
    拼接 URL 前必须统一成字符串，否则 path={{var:port}} 这类用法会抛 TypeError。"""
    if val is None:
        return default
    return val if isinstance(val, str) else str(val)


class ExecContext:
    """一次批量 / 数据驱动执行内共享的 HTTP 客户端、变量池与前置用例结果。

    数据驱动若每行都独立调 execute_cases，会每行重建 client（重新 TLS 握手）
    并把前置登录重跑一遍 —— 500 行就是 500 次登录，既慢又容易触发风控/顶号。
    """

    def __init__(self, client, project_name: str):
        self.client = client
        self.project_name = project_name
        self.var_store: Dict[str, Any] = {}   # 前置用例产出的共享变量（token 等）
        self.setup_done = False
        # 行间并行时多个 execute_cases 会同时进入前置分支，用锁保证只跑一次
        self.setup_lock = asyncio.Lock()


def _case_var_refs(case: Dict) -> set:
    """扫用例请求里引用的局部变量名 {{var:x}}（path/params/headers/body/body_raw）。"""
    import json as _json
    import re as _re
    parts = [str(case.get("path") or ""), str(case.get("body_raw") or "")]
    for key in ("params", "headers", "body"):
        val = case.get(key)
        if val is not None:
            parts.append(_json.dumps(val, ensure_ascii=False))
    return set(_re.findall(r"\{\{var:(\w+)\}\}", "\n".join(parts)))


def _case_local_extracts(case: Dict) -> set:
    """用例提取的局部变量名；global  scope 是跨行共享的全局池，不算行内接力。"""
    return {v.get("name") for v in (case.get("var_extracts") or [])
            if isinstance(v, dict) and v.get("name")
            and (v.get("scope") or "local") != "global"}


def build_downstream_chain(cases: List[Dict], root_id: int) -> List[Dict]:
    """从 root 出发按依赖序收集传递下游依赖者（数据驱动联动执行用）。

    依赖边有两种：前置引用（setup_cases 指向链内用例），以及变量接力
    （请求里 {{var:x}} 消费了链内用例提取的局部变量）——真实流程常用
    后者串「创建→查询→再加工」，不配前置，只认前置会把它们漏成单跑。
    循环引用靠 in_chain 集合截断，不会死循环；与 root 无依赖关系的用例不收，
    保证无下游时行为与旧版单用例执行完全一致。
    """
    by_id = {c.get("id"): c for c in cases if c.get("id") is not None}
    root = by_id.get(root_id)
    if root is None:
        return []
    chain = [root]
    in_chain = {root_id}
    chain_vars = _case_local_extracts(root)
    while True:
        added = False
        for c in cases:
            cid = c.get("id")
            if cid is None or cid in in_chain:
                continue
            refs = {sc.get("case_id") for sc in (c.get("setup_cases") or [])
                    if isinstance(sc, dict)}
            if refs & in_chain or _case_var_refs(c) & chain_vars:
                chain.append(c)
                in_chain.add(cid)
                chain_vars |= _case_local_extracts(c)
                added = True
        if not added:
            break
    return chain


class ApiExecutor:

    # 用例级环境绑定：{环境名: base_url}，execute_cases 入口按项目 environments 填充；
    # 用例 env_name 命中时该用例单独走对应 base_url，未命中回落到批次/项目 base_url
    _env_map: Dict[str, str] = {}

    def _build_client(self, project: Dict):
        """按项目配置创建 httpx AsyncClient（代理 + hosts 映射 + 跳过证书校验）。"""
        import httpx
        proxy_url = project.get("proxy_url") or ""
        if proxy_url and "://" not in proxy_url:
            proxy_url = "http://" + proxy_url
        hosts_map = _parse_hosts_map(project.get("hosts_map") or "")
        return httpx.AsyncClient(
            transport=_make_transport(hosts_map, verify=False),
            verify=False, timeout=30.0, **build_proxy_kwargs(proxy_url),
        )

    @asynccontextmanager
    async def _client_for(self, project: Dict, ctx: Optional[ExecContext]):
        """有共享 ctx 就复用它的 client，否则本次调用自建并负责关闭。"""
        if ctx is not None:
            yield ctx.client
            return
        client = self._build_client(project)
        try:
            yield client
        finally:
            await client.aclose()

    @asynccontextmanager
    async def shared_context(self, project: Dict):
        """跨多次 execute_cases 复用 client 与前置登录结果，退出时统一 flush 全局变量。

        用法（数据驱动）：
            async with api_executor.shared_context(proj_dict) as ctx:
                for row in rows:
                    await api_executor.execute_cases(proj_dict, cases, ctx=ctx, extra_var_store=row)
        """
        client = self._build_client(project)
        ctx = ExecContext(client, project.get("name", ""))
        try:
            yield ctx
        finally:
            try:
                await flush_global_vars(source_project=ctx.project_name)
            except Exception as fe:
                logger.warning(f"[exec] flush_global_vars 失败: {fe}")
            await client.aclose()

    async def _run_setup_cases(
        self,
        client,
        setup_cases: List[Dict],
        custom_scripts: Optional[List],
        var_store: Dict,
        progress_cb: Optional[Callable],
        owner_name: str = "",
    ) -> List[Dict]:
        """执行前置用例，刷新全局 token 等变量，并返回逐个用例的执行摘要。

        owner_name 非空时说明这批前置只属于某一条主用例（用例级前置），
        进度消息带上它，前端才不会把“登录”前置误认成整批次的全局登录。
        前置用例自己的 setup_cases 不在这里展开：只走一层，避免 A↔B 互相引用绕成死循环。
        """
        summaries: List[Dict] = []
        if not setup_cases:
            return summaries
        from tools.database import async_session_maker, ApiCase, ApiProject
        from sqlalchemy import select
        from skills.param_resolver import _gvar_cache

        for sc in setup_cases:
            case_id = sc.get("case_id")
            project_id = sc.get("project_id")
            label = sc.get("label", f"前置用例#{case_id}")
            entry = {"case_id": case_id, "project_id": project_id, "label": label,
                     "status": "skipped", "error": "", "extracted_vars": {}}
            summaries.append(entry)
            if not case_id or not project_id:
                entry["error"] = "引用缺少 case_id / project_id"
                continue
            try:
                async with async_session_maker() as db:
                    proj_r = await db.execute(select(ApiProject).where(ApiProject.id == project_id))
                    proj = proj_r.scalar_one_or_none()
                    case_r = await db.execute(select(ApiCase).where(ApiCase.id == case_id))
                    case = case_r.scalar_one_or_none()
                    # 加载前置用例所属项目的自定义脚本（如 generate_req_sign）
                    from tools.database import CustomScript
                    from sqlalchemy import or_
                    scripts_r = await db.execute(
                        select(CustomScript).where(
                            or_(CustomScript.project_id == project_id,
                                CustomScript.project_id == None)
                        )
                    )
                    setup_scripts = [
                        {"name": s.name, "code": s.code}
                        for s in scripts_r.scalars().all()
                    ]

                if not proj or not case:
                    logger.warning(f"[setup] 前置用例 {label} 不存在，跳过")
                    entry["status"] = "missing"
                    entry["error"] = "前置用例或所属项目已被删除"
                    continue

                setup_base_url = (proj.base_url or "").rstrip("/")
                setup_auth = self.build_auth_headers({
                    "auth_type": proj.auth_type,
                    "auth_config": proj.auth_config,
                })
                setup_global_headers = proj.global_headers or {}
                case_dict = self._case_to_dict(case)

                if progress_cb:
                    await progress_cb({"type": "setup", "label": label, "status": "running",
                                       "owner": owner_name})

                result = await self._run_case(
                    client, setup_base_url, case_dict,
                    setup_auth, setup_global_headers,
                    var_store=var_store, custom_scripts=setup_scripts,
                    project_name=proj.name,
                )
                status = result.get("status", "failed")
                entry["status"] = status
                entry["error"] = result.get("error") or ""
                entry["status_code"] = result.get("status_code")
                entry["duration_ms"] = result.get("duration_ms", 0)
                entry["extracted_vars"] = result.get("extracted_vars") or {}
                entry["response_preview"] = result.get("response_preview", "")
                logger.info(f"[setup] 前置用例「{label}」执行{status}，"
                            f"提取变量: {result.get('extracted_vars', {})}")

                if progress_cb:
                    await progress_cb({"type": "setup", "label": label, "status": status,
                                       "owner": owner_name})

            except Exception as e:
                logger.warning(f"[setup] 前置用例「{label}」执行异常: {e}")
                entry["status"] = "error"
                entry["error"] = f"{type(e).__name__}: {e}"
        return summaries

    async def ensure_case_setup(
        self,
        client,
        case: Dict,
        custom_scripts: Optional[List],
        var_store: Dict,
        progress_cb: Optional[Callable] = None,
        done_ids: Optional[set] = None,
    ) -> List[Dict]:
        """跑完一条用例自己的前置，返回前置执行明细（无前置时返回空列表）。

        done_ids：本次批次里已经跑过的用例 id。测试计划式的“先点赞再取消点赞”
        一口气跑两条时，取消点赞的前置（点赞）刚刚已经跑过了，不该再打一次；
        只执行单独一条用例时 done_ids 为空，前置正常补跑。
        前置失败不拦主用例：主用例照跑，让失败原因留在自己那一行里更好定位。
        前置提取的变量写进批次共享的 var_store，与项目级前置同口径（local = 本次执行链）。
        """
        refs = [sc for sc in (case.get("setup_cases") or [])
                if isinstance(sc, dict) and sc.get("case_id")]
        if not refs:
            return []
        if done_ids:
            # 只滤掉本批已跑过的前置，剩下的照跑（部分命中时不能整批丢弃）
            pending = [sc for sc in refs if sc.get("case_id") not in done_ids]
            skipped = [{"case_id": sc.get("case_id"), "project_id": sc.get("project_id"),
                        "label": sc.get("label", f"前置用例#{sc.get('case_id')}"),
                        "status": "skipped", "error": "本次执行中已跑过，不重复调用",
                        "extracted_vars": {}} for sc in refs if sc.get("case_id") in done_ids]
            if not pending:
                return skipped
            summaries = await self._run_setup_cases(
                client, pending, custom_scripts, var_store, progress_cb,
                owner_name=case.get("name", ""),
            )
            return summaries + skipped
        return await self._run_setup_cases(
            client, refs, custom_scripts, var_store, progress_cb,
            owner_name=case.get("name", ""),
        )

    def _is_auth_error(self, result: Dict, patterns: List[Dict]) -> bool:
        """判断执行结果是否命中鉴权失败特征。"""
        if not patterns:
            return False
        preview = result.get("response_preview", "")
        status_code = result.get("status_code")
        import json as _json
        try:
            resp_json = _json.loads(preview) if preview else {}
        except Exception:
            resp_json = {}

        for p in patterns:
            field = (p.get("field") or "").strip()
            expected = str(p.get("value", "")).strip()
            if not field or not expected:
                continue
            # http_status 直接比较状态码
            if field == "http_status":
                if str(status_code) == expected:
                    return True
                continue
            # JSON path 提取
            try:
                actual = str(self._jsonpath_get(resp_json, field))
                if actual == expected:
                    return True
            except Exception:
                pass
        return False

    @staticmethod
    def _case_to_dict(case) -> Dict:
        """SQLAlchemy 模型 → dict（避免循环引入 _case_dict）。"""
        return {
            "id": case.id, "name": case.name, "module": case.module,
            "method": case.method, "path": case.path,
            "headers": case.headers, "params": case.params,
            "body_type": case.body_type or "json", "body": case.body,
            "body_raw": case.body_raw or "",
            "assertions": case.assertions, "var_extracts": case.var_extracts or [],
            "priority": case.priority, "enabled": case.enabled,
            "description": case.description or "",
            "dataset_id": case.dataset_id,
            # 用例级环境绑定：计划/前置路径按它解析 base_url（与单测执行同口径）
            "env_name": case.env_name or "",
            # 用例级超时与轮询等待：计划/前置路径也走 _run_case，
            # 缺这两项会让配了轮询的异步接口只发一次请求就往下走（与单条执行不一致）
            "timeout_ms": case.timeout_ms,
            "poll_config": case.poll_config,
            # 带上用例级前置引用：计划路径不展开（步骤顺序本身就是前置），
            # 但完整 dict 能让上层（计划报告、调试日志）看到配置存在
            "setup_cases": case.setup_cases or [],
        }

    async def execute_cases(
        self,
        project: Dict,
        cases: List[Dict],
        progress_cb: Optional[Callable] = None,
        custom_scripts: Optional[List] = None,
        extra_var_store: Optional[Dict] = None,  # CSV 数据驱动注入的额外变量
        ctx: Optional[ExecContext] = None,       # 共享 client / 前置登录结果
    ) -> Dict[str, Any]:
        auth_headers = self.build_auth_headers(project)
        global_headers = project.get("global_headers") or {}
        base_url = (project.get("base_url") or "").rstrip("/")
        self._env_map = {
            (e.get("name") or ""): (e.get("base_url") or "").rstrip("/")
            for e in (project.get("environments") or []) if e.get("name")
        }
        project_name = project.get("name", "")
        setup_cases = project.get("setup_cases") or []
        auth_error_patterns = project.get("auth_error_patterns") or []
        enabled = [c for c in cases if c.get("enabled", True)]
        total = len(enabled)
        results = []
        use_shared = ctx is not None
        # 共享模式下前置变量住在 ctx.var_store，本次调用用它的副本作局部变量池，
        # 这样数据驱动的行与行之间不会串变量（第 1 行提取的 userId 不会漏进第 2 行）
        var_store: Dict = dict(ctx.var_store) if use_shared else {}
        # 数据驱动：注入 CSV 行变量
        if extra_var_store:
            var_store.update(extra_var_store)

        async with self._client_for(project, ctx) as client:

            # ── Step 1：执行前置用例（刷新 token 等全局变量）────────────────
            # 共享 ctx 时前置只跑一次，否则数据驱动 500 行 = 500 次登录；
            # 行间并行时靠 setup_lock 防多个行段同时把前置各跑一遍
            if setup_cases and use_shared:
                async with ctx.setup_lock:
                    if not ctx.setup_done:
                        logger.info(f"[setup] 开始执行 {len(setup_cases)} 个前置用例...")
                        await self._run_setup_cases(
                            client, setup_cases, custom_scripts, ctx.var_store, progress_cb
                        )
                        ctx.setup_done = True
                        # 前置用例执行完立即持久化全局变量，确保后续用例能读到最新值
                        await flush_global_vars(source_project=project_name)
                    # 前置产出的 token 等共享变量同步给本次调用（局部变量仍保持副本）
                    var_store = {**ctx.var_store, **var_store}
            elif setup_cases:
                logger.info(f"[setup] 开始执行 {len(setup_cases)} 个前置用例...")
                await self._run_setup_cases(
                    client, setup_cases, custom_scripts, var_store, progress_cb
                )
                await flush_global_vars(source_project=project_name)

            # ── Step 2：执行正式用例 ─────────────────────────────────────────
            # 本批已跑过的用例 id：给用例级前置做幂等，同一批里不重复造数据。
            # 只记通过的，失败的前置没把状态造出来，下一条依赖它的用例该再跑一次
            ran_ids: set = set()
            for i, case in enumerate(enabled):
                # 用例级前置：只给这一条准备状态（如取消点赞前先点赞），不拖累同批其它用例
                setup_results = await self.ensure_case_setup(
                    client, case, custom_scripts, var_store, progress_cb, done_ids=ran_ids
                )
                result = await self._run_case(
                    client, base_url, case, auth_headers, global_headers,
                    var_store=var_store, custom_scripts=custom_scripts,
                    project_name=project_name,
                )
                if setup_results:
                    result["setup_results"] = setup_results
                if result.get("status") == "passed" and case.get("id"):
                    ran_ids.add(case.get("id"))

                # ── Step 3：鉴权失败自动重试（仅一次）──────────────────────
                if result.get("status") == "failed" and \
                        self._is_auth_error(result, auth_error_patterns) and \
                        setup_cases:
                    logger.warning(
                        f"[retry] 用例「{case.get('name')}」命中鉴权失败特征，"
                        "自动刷新 token 后重试..."
                    )
                    if progress_cb:
                        await progress_cb({
                            "type": "retry",
                            "case_name": case.get("name", ""),
                            "reason": "token 已过期，正在刷新...",
                        })
                    await self._run_setup_cases(
                        client, setup_cases, custom_scripts,
                        ctx.var_store if use_shared else var_store, progress_cb
                    )
                    await flush_global_vars(source_project=project_name)
                    if use_shared:
                        # 只覆盖前置刷新的那部分，不丢弃本批次已提取的局部变量
                        var_store.update(ctx.var_store)
                    result = await self._run_case(
                        client, base_url, case, auth_headers, global_headers,
                        var_store=var_store, custom_scripts=custom_scripts,
                        project_name=project_name,
                    )
                    result["_retried"] = True   # 标记已重试
                    logger.info(f"[retry] 重试结果: {result.get('status')}")

                results.append(result)
                if progress_cb:
                    await progress_cb({
                        "current": i + 1,
                        "total": total,
                        "case_name": case.get("name", ""),
                        "status": result["status"],
                        "progress": int((i + 1) / total * 100),
                        "var_store": dict(var_store),
                    })

        # 共享 ctx 时由 shared_context 退出统一下库，避免数据驱动每行全量写一次
        if not use_shared:
            await flush_global_vars(source_project=project_name)

        passed = sum(1 for r in results if r["status"] == "passed")
        failed = len(results) - passed
        return {
            "results": results,
            "total": len(results),
            "passed": passed,
            "failed": failed,
            "pass_rate": round(passed / len(results) * 100, 1) if results else 0,
        }

    async def _run_case(
        self,
        client,
        base_url: str,
        case: Dict,
        auth_headers: Dict,
        global_headers: Dict,
        var_store: Optional[Dict] = None,
        custom_scripts: Optional[List] = None,
        project_name: str = "",
    ) -> Dict:
        t0 = time.time()
        method = (case.get("method") or "GET").upper()
        # path 与 base_url 同样支持 {{var:xx}}：否则 /users/{{var:uid}} 这类 RESTful
        # 写法永远拼不上，CSV 参数化就只能覆盖 query 和 body。
        # 注意整个值就是一个占位符时 resolve_str 会做 JSON 类型推断（可能返回 int），
        # 以故必须 _as_str 统一转字符串再拼接。
        _path = _as_str(resolve_str(case.get("path") or "/", var_store, custom_scripts), "/")
        _base = _as_str(resolve_str(base_url, var_store, custom_scripts), "")
        # 用例级环境绑定优先：该用例单独走项目 environments 里配置的 base_url
        _env_base = (self._env_map or {}).get(case.get("env_name") or "", "")
        if _env_base:
            _base = _env_base
        url = _base + _path

        # 用例级超时：timeout_ms 字段覆盖 client 默认值
        case_timeout = case.get("timeout_ms")
        if case_timeout:
            _timeout = case_timeout / 1000.0  # ms → s
        else:
            _timeout = None  # 使用 client 创建时的默认值(30s)

        # ── 解析动态参数占位符 ──────────────────────────────────────────────
        case_headers = resolve_obj(case.get("headers") or {}, var_store, custom_scripts)
        params       = resolve_obj(case.get("params")  or {}, var_store, custom_scripts)
        body_type    = case.get("body_type") or "json"
        body         = resolve_obj(case.get("body"),           var_store, custom_scripts)
        body_raw     = resolve_str(case.get("body_raw") or "", var_store, custom_scripts)

        # ── 构造完整 URL（含查询参数），用于报告展示/复制 ──
        full_url = url
        if params and isinstance(params, dict):
            qs = urlencode(params)
            full_url = url + ("&" if "?" in url else "?") + qs
        # ────────────────────────────────────────────────────────────────────

        headers = {**global_headers, **auth_headers, **case_headers}
        no_body = method in ("GET", "DELETE")
        poll_info: Optional[Dict] = None   # 轮询等待结果（未配置则保持 None）

        req_kwargs: dict = {"headers": headers, "params": params}
        # multipart 要读附件字节（可能失败），放到 try 里组装，失败时当成用例执行错误而不是 500
        if not no_body and body_type != "multipart":
            if body_type == "form" and body:
                req_kwargs["data"] = body
            elif body_type == "raw" and body_raw:
                if not _is_file_ref(body_raw):
                    req_kwargs["content"] = body_raw.encode("utf-8") if isinstance(body_raw, str) else body_raw
                    # 不覆盖 Content-Type，优先使用用例 headers 中已设置的值
            elif body_type == "json" and body is not None:
                # 必须用 `is not None` 而非真值判断：用户显式配的空对象 body {} 是 falsy，
                # 旧写法会整段跳过 → POST 带着 content-type: application/json 却发空 body，
                # 后端 JSON 体校验报「参数非法」(code=1)。显式发 {} 才是用户想要的。
                req_kwargs["json"] = body

        try:
            if not no_body and body_type == "raw" and body_raw and _is_file_ref(body_raw):
                # 整个 raw body 就是一个文件引用（{{file_bytes(1024)}} 或 CSV 的 file 列）：
                # 不把引用本身当文本发出去，而是现取字节，专门用于测请求体大小边界
                from skills.attachment_store import resolve_file
                _name, _bytes, _mime = await resolve_file(body_raw)
                req_kwargs["content"] = _bytes

            if not no_body and body_type == "multipart":
                data_fields, file_fields = await self._build_multipart(body)
                # boundary 必须交给 httpx 生成：手动带上 Content-Type 会让服务端找不到分界，
                # 整个请求体直接报废，而且报错长得像“参数未收到”，很难查
                for _h in [k for k in headers if isinstance(k, str) and k.lower() == "content-type"]:
                    headers.pop(_h, None)
                if data_fields:
                    req_kwargs["data"] = data_fields
                if file_fields:
                    req_kwargs["files"] = file_fields

            req_kwargs_final = {**req_kwargs}
            if _timeout is not None:
                req_kwargs_final["timeout"] = _timeout
            resp = await client.request(method, url, **req_kwargs_final)

            # ── 轮询等待（异步任务"创建→查询结果"接口对）───────────────────
            # 第1个接口只返回 taskId + status:running，任务真正跑完要几秒；
            # 第2个接口若紧跟其后发起，抓到的还是 running（长得像第1个接口）。
            # 配了 poll_config 就按 interval 重发同一请求，直到条件满足或超时，
            # 让报告拿到任务完成后的真实结果（content/usage 等）。
            poll_cfg = case.get("poll_config") or {}
            if (poll_cfg.get("path") or "").strip():
                interval = max(0.2, int(poll_cfg.get("interval_ms") or 1500) / 1000.0)
                max_wait = max(interval, int(poll_cfg.get("max_wait_ms") or 30000) / 1000.0)
                deadline = time.time() + max_wait
                attempts = 1
                while not self._poll_condition_met(resp, poll_cfg):
                    if time.time() >= deadline:
                        break
                    await asyncio.sleep(interval)
                    resp = await client.request(method, url, **req_kwargs_final)
                    attempts += 1
                satisfied = self._poll_condition_met(resp, poll_cfg)
                poll_info = {
                    "attempts": attempts,
                    "satisfied": satisfied,
                    "path": poll_cfg.get("path"),
                    "expect": poll_cfg.get("expect"),
                    "max_wait_ms": int(max_wait * 1000),
                }

            duration_ms = int((time.time() - t0) * 1000)
            assertion_results = self._run_assertions(resp, duration_ms, case.get("assertions") or [], var_store=var_store)
            passed = all(a["passed"] for a in assertion_results)
            failed_assertions = [a for a in assertion_results if not a["passed"]]
            error_parts = []
            for a in failed_assertions:
                t = a["type"]
                mt = a.get("match_type", "equals")
                err = a.get("error", "")
                path = a.get("path", "")
                prefix = f"[{path}]" if path else ""
                if t == "status_code":
                    error_parts.append(f"状态码 期望 {a.get('expected')} 实际 {a.get('actual')}")
                elif t == "response_time":
                    error_parts.append(f"响应时间超出 {a.get('max_ms')}ms 实际 {a.get('actual_ms')}ms")
                elif t == "json_path":
                    if err:
                        error_parts.append(f"json_path{prefix}: {err}")
                    elif mt == "contains":
                        error_parts.append(f"json_path{prefix}: 实际 {a.get('actual')} 不包含 {a.get('expected')}")
                    elif mt == "not_exists":
                        error_parts.append(f"json_path{prefix}: 字段存在 实际 {a.get('actual')}")
                    elif mt == "regex":
                        error_parts.append(f"json_path{prefix}: 不匹配正则 {a.get('expected')}")
                    elif mt in ("exists", "not_empty", "type"):
                        error_parts.append(f"json_path{prefix}: {mt} 失败 实际 {a.get('actual')}")
                    else:
                        error_parts.append(f"json_path{prefix}: 期望 {a.get('expected')} 实际 {a.get('actual')}")
                elif t == "header":
                    if err:
                        error_parts.append(f"响应头 {a.get('name')}: {err}")
                    else:
                        error_parts.append(f"响应头 {a.get('name')} 期望 {a.get('expected')} 实际 {a.get('actual')}")
                elif t == "response_size":
                    error_parts.append(
                        f"响应体大小 期望 {a.get('op', '<=')} {a.get('expected')} 字节 实际 {a.get('actual_bytes')} 字节"
                    )
                else:
                    if err:
                        error_parts.append(f"{t} 异常: {err}")
                    else:
                        error_parts.append(f"{t}: 期望 {a.get('expected')} 实际 {a.get('actual', a.get('actual_ms', ''))}")
            error_msg = "; ".join(error_parts) if error_parts else ""
            # 轮询到超时仍未满足条件：明确告知，否则报告里又是 running，
            # 用户会误以为"和第1个接口串了"
            if poll_info is not None and not poll_info["satisfied"]:
                timeout_note = (
                    f"轮询超时：等待 {poll_info['max_wait_ms']}ms（共请求 {poll_info['attempts']} 次）后 "
                    f"{poll_info['path']} 仍未达到期望值 {poll_info['expect']!r}"
                )
                error_msg = f"{error_msg}; {timeout_note}" if error_msg else timeout_note
                # 轮询期望未达成即用例失败：只写 error 不改 status 会让报告
                # 通过率 100% 却满屏超时，失败被藏进备注里没人看见
                passed = False
            # ── 变量提取（支持 scope: local / global） ───────────────────────
            extracted_vars: Dict = {}
            for ve in (case.get("var_extracts") or []):
                var_name = (ve.get("name") or "").strip()
                var_path = (ve.get("path") or "").strip()
                scope    = (ve.get("scope") or "local").strip()   # "local" | "global"
                if not var_name or not var_path:
                    continue
                try:
                    resp_json = resp.json()
                    val = self._jsonpath_get(resp_json, var_path)
                    extracted_vars[var_name] = val
                    # 写入局部变量池
                    if var_store is not None:
                        var_store[var_name] = val
                    # scope=global 时额外写入全局变量缓存（执行完批次后持久化）；
                    # 传原始值由 set_global_var 统一转 JSON 文本，str(dict) 会落出单引号 repr
                    if scope == "global":
                        set_global_var(var_name, val, source_project=project_name)
                except Exception as ve_err:
                    logger.debug(f"var_extract '{var_name}' @ '{var_path}': {ve_err}")
            # ─────────────────────────────────────────────────────────────────
            return {
                "case_id": case.get("id"),
                "case_name": case.get("name"),
                "method": method,
                "url": full_url,
                "body": body,
                # raw 类型的实际发送文本在 body_raw 里（body 为空），报告展示请求参数要用
                "body_raw": body_raw,
                "body_type": body_type,
                "status_code": resp.status_code,
                "duration_ms": duration_ms,
                "status": "passed" if passed else "failed",
                "assertions": assertion_results,
                "error": error_msg,
                "extracted_vars": extracted_vars,
                "response_preview": self._preview_of(resp),
                "poll": poll_info,
            }
        except Exception as e:
            return {
                "case_id": case.get("id"),
                "case_name": case.get("name"),
                "method": method,
                "url": full_url,
                "body": body,
                "body_raw": body_raw,
                "body_type": body_type,
                "status_code": None,
                "duration_ms": int((time.time() - t0) * 1000),
                "status": "failed",
                "assertions": [],
                "error": str(e),
            }

    async def _build_multipart(self, body: Any):
        """把 multipart 用例的 body 拆成 (普通字段, 文件字段)。

        写文件的两种途径：
          {"字段": {"__file__": "att:3", "filename": "x.pdf"}}   用例编辑器里的附件选择器
          {"字段": "att:3"} / {"字段": "gen:1048576"}              纯字符串引用，
              CSV 的 doc:file 列和 {{file_bytes(1024)}} 解析后就是这种形态，每行能带不同文件
        都不需要给 api_cases 加新列：body 仍是普通 JSON。
        """
        import json as _json
        from skills.attachment_store import is_file_ref as _ref, resolve_file

        if body is None or body == {}:
            return {}, {}
        if not isinstance(body, dict):
            raise ValueError("multipart 请求体必须是「字段名 → 值」的键值结构")

        data_fields, file_fields = {}, {}
        for key, val in body.items():
            is_obj = isinstance(val, dict) and "__file__" in val
            ref = val.get("__file__") if is_obj else (val if _ref(val) else None)
            if ref is None:
                if isinstance(val, (dict, list)):
                    # 结构化值在 multipart 里只能按文本发，转 JSON 字符串保留可读性
                    data_fields[key] = _json.dumps(val, ensure_ascii=False)
                else:
                    data_fields[key] = "" if val is None else (
                        val if isinstance(val, str) else str(val))
                continue
            over_name = val.get("filename", "") if is_obj else ""
            over_mime = val.get("content_type", "") if is_obj else ""
            try:
                filename, raw, mime = await resolve_file(ref, over_name, over_mime)
            except ValueError as e:
                # 带上字段名：一个 body 里四个文件字段，光说“引用无效”无从查起
                raise ValueError(f"字段「{key}」{e}")
            data_fields.pop(key, None)
            file_fields[key] = (filename, raw, mime)
        return data_fields, file_fields

    # 只有文本类响应才值得写预览；二进制进报告 JSON 只会把库撑大
    _TEXTISH_TYPES = ("text/", "json", "xml", "html", "javascript", "csv",
                      "urlencoded", "yaml", "xhtml")

    def _preview_of(self, resp) -> str:
        """生成写入报告/response_preview 的文本摘要，二进制只留元信息。"""
        ctype = ""
        try:
            got = resp.headers.get("content-type", "")
            ctype = got if isinstance(got, str) else ""
        except Exception:
            ctype = ""
        low = ctype.lower()
        if low and not any(k in low for k in self._TEXTISH_TYPES):
            try:
                size = len(resp.content)
            except Exception:
                size = -1
            return (f"[二进制响应 · {ctype} · "
                    f"{size if size >= 0 else '未知'} 字节，未写入报告]")
        try:
            text = resp.text
        except Exception:
            # 声明是文本但实际解不开（如 GBK 页面标了 utf-8）
            return "[响应文本解码失败，已省略]"
        if not isinstance(text, str):
            return ""
        # 预览上限：需要完整展示响应内容，因此放得很宽（200K 字符，约等于 200KB 文本），
        # 覆盖绝大多数真实接口响应（含长 content 正文）都能整段入库、前端完整显示；
        # 仅对病态超大文本（二进制已被前面拦掉）做兜底截断，避免报告 JSON 无限膨胀
        _PREVIEW_LIMIT = 200000
        if len(text) > _PREVIEW_LIMIT:
            return text[:_PREVIEW_LIMIT] + "…（响应过长，预览已截断）"
        return text

    @staticmethod
    def _resolve_assertion_vars(a: Dict, var_store: Optional[Dict]) -> Dict:
        """把断言里的 {{var:x}} 期望值替换成当前变量池的值。

        CSV 数据驱动的典型用法：期望列 expect，下游用例断言 expected 写
        {{var:expect}}，每行执行时用该行期望值判断该行响应。整串单占位符
        走 resolve_str 的类型保真通道（int/dict 保持原类型）；变量缺失时
        原样保留占位符，失败信息里能直接看出是哪个变量没接上。
        """
        if not var_store:
            return a
        out = dict(a)
        for key in ("expected", "max_ms"):
            val = out.get(key)
            if isinstance(val, str) and "{{" in val:
                try:
                    out[key] = resolve_str(val, var_store)
                except Exception:
                    pass  # 解析异常保留原值，让断言按静态期望走
        return out

    def _run_assertions(self, resp, duration_ms: int, assertions: List[Dict],
                        var_store: Optional[Dict] = None) -> List[Dict]:
        results = []
        for a in assertions:
            a = self._resolve_assertion_vars(a, var_store)
            t = a.get("type")
            if t == "status_code":
                expected = a.get("expected", 200)
                actual = resp.status_code
                # 宽松比较：CSV 行变量解出的期望值是字符串（"200"），严格 == 会误判
                results.append({"type": t, "expected": expected, "actual": actual,
                                "passed": self._flexible_equal(actual, expected)})
            elif t == "json_path":
                results.append(self._eval_json_path(resp, a))
            elif t == "response_time":
                max_ms = a.get("max_ms", 3000)
                try:
                    max_ms = float(max_ms)  # {{var:x}} 解出的阈值可能是字符串
                except (TypeError, ValueError):
                    results.append({"type": t, "max_ms": max_ms, "actual_ms": duration_ms,
                                    "passed": False, "error": f"阈值不是数字：{max_ms}"})
                    continue
                results.append({"type": t, "max_ms": max_ms, "actual_ms": duration_ms, "passed": duration_ms <= max_ms})
            elif t == "header":
                results.append(self._eval_header(resp, a))
            elif t == "response_size":
                results.append(self._eval_response_size(resp, a))
        if not results:
            passed = 200 <= resp.status_code < 300
            results.append({"type": "status_code", "expected": "2xx", "actual": resp.status_code, "passed": passed})
        return results

    def _eval_json_path(self, resp, a: Dict) -> Dict:
        """Evaluate a single json_path assertion with match_type support."""
        import re as _re
        path = a.get("path", "")
        expected = a.get("expected")
        match_type = a.get("match_type", "equals")
        base = {"type": "json_path", "path": path, "match_type": match_type, "expected": expected}

        try:
            resp_json = resp.json()
        except Exception as e:
            return {**base, "passed": False, "actual": None, "error": f"响应非JSON: {e}"}

        # not_exists: success = path not found
        if match_type == "not_exists":
            try:
                actual = self._jsonpath_get(resp_json, path)
                return {**base, "passed": False, "actual": actual, "error": f"字段存在，实际值: {actual}"}
            except (KeyError, TypeError, IndexError):
                return {**base, "passed": True, "actual": None}

        # Get actual value for all other match types
        try:
            actual = self._jsonpath_get(resp_json, path)
        except (KeyError, TypeError, IndexError):
            top_keys = list(resp_json.keys()) if isinstance(resp_json, dict) else []
            hint = f"路径 '{path}' 不存在"
            if top_keys:
                hint += f"，顶层字段：{top_keys}"
            return {**base, "passed": False, "actual": None, "error": hint}
        except Exception as e:
            return {**base, "passed": False, "actual": None, "error": str(e)}

        if match_type == "equals":
            passed = self._flexible_equal(actual, expected)
            return {**base, "passed": passed, "actual": actual}

        elif match_type == "contains":
            if isinstance(actual, list):
                passed = any(self._flexible_equal(x, expected) for x in actual)
            else:
                passed = str(expected) in str(actual)
            return {**base, "passed": passed, "actual": actual}

        elif match_type == "exists":
            passed = actual is not None
            return {**base, "passed": passed, "actual": actual,
                    "error": "" if passed else "字段值为 null"}

        elif match_type == "not_empty":
            passed = actual is not None and actual != "" and actual != [] and actual != {}
            return {**base, "passed": passed, "actual": actual,
                    "error": "" if passed else f"字段为空，实际: {actual!r}"}

        elif match_type == "type":
            type_map = {
                "string": str, "str": str,
                "number": (int, float), "integer": int, "int": int, "float": float,
                "boolean": bool, "bool": bool,
                "array": list, "list": list,
                "object": dict,
                "null": type(None),
            }
            exp_lower = (str(expected) if expected is not None else "").lower().strip()
            target = type_map.get(exp_lower)
            if target is None:
                return {**base, "passed": False, "actual": actual,
                        "error": f"未知类型 '{expected}'，可用: string/number/boolean/array/object/null"}
            passed = isinstance(actual, target)
            actual_type = "null" if actual is None else type(actual).__name__
            return {**base, "passed": passed, "actual": actual,
                    "error": "" if passed else f"期望类型 {expected}，实际类型 {actual_type}"}

        elif match_type == "regex":
            try:
                passed = bool(_re.search(str(expected), str(actual)))
                return {**base, "passed": passed, "actual": actual}
            except _re.error as e:
                return {**base, "passed": False, "actual": actual, "error": f"正则表达式错误: {e}"}

        else:
            passed = self._flexible_equal(actual, expected)
            return {**base, "passed": passed, "actual": actual}

    def _eval_header(self, resp, a: Dict) -> Dict:
        """响应头断言：支持 equals / contains / exists / not_exists / regex。

        header 名大小写不敏感（HTTP 语义），httpx 的 Headers 已处理。
        典型用途：下载接口返不返 Content-Disposition、上传接口是不是真的
        application/json 而不是 200 + HTML 错误页。
        """
        import re as _re
        name = str(a.get("name") or a.get("path") or "").strip()
        expected = a.get("expected")
        match_type = a.get("match_type") or "equals"
        base = {"type": "header", "name": name, "path": name,
                "match_type": match_type, "expected": expected}
        if not name:
            return {**base, "passed": False, "actual": None, "error": "未填写响应头名称"}
        try:
            actual = resp.headers.get(name)
        except Exception as e:
            return {**base, "passed": False, "actual": None, "error": str(e)}

        if match_type == "exists":
            ok = actual is not None
            return {**base, "passed": ok, "actual": actual,
                    "error": "" if ok else f"响应头 {name} 不存在"}
        if match_type == "not_exists":
            return {**base, "passed": actual is None, "actual": actual,
                    "error": "" if actual is None else f"响应头 {name} 存在：{actual}"}
        if actual is None:
            keys = []
            try:
                keys = list(resp.headers.keys())[:12]
            except Exception:
                pass
            hint = f"响应头 {name} 不存在"
            if keys:
                hint += f"，实际返回的响应头：{keys}"
            return {**base, "passed": False, "actual": None, "error": hint}

        if match_type == "contains":
            return {**base, "passed": str(expected).lower() in actual.lower(), "actual": actual}
        if match_type == "regex":
            try:
                return {**base, "passed": bool(_re.search(str(expected), actual)), "actual": actual}
            except _re.error as e:
                return {**base, "passed": False, "actual": actual, "error": f"正则表达式错误: {e}"}
        return {**base, "passed": self._flexible_equal(actual, expected), "actual": actual}

    def _eval_response_size(self, resp, a: Dict) -> Dict:
        """响应体大小断言（字节）：上传限流、空体、大文件下载回归最常用。"""
        op = str(a.get("op") or "<=").strip()
        expected = a.get("expected")
        base = {"type": "response_size", "op": op, "expected": expected}
        try:
            content = resp.content
            size = len(content) if isinstance(content, (bytes, bytearray)) else len(str(content or ""))
        except Exception:
            try:
                size = len((resp.text or "").encode("utf-8", "ignore"))
            except Exception as e:
                return {**base, "passed": False, "actual_bytes": None, "actual": None, "error": str(e)}
        try:
            target = float(expected)
        except (TypeError, ValueError):
            return {**base, "passed": False, "actual_bytes": size, "actual": size,
                    "error": f"期望值不是数字：{expected}"}
        ops = {"<=": size <= target, "<": size < target, ">=": size >= target,
               ">": size > target, "==": size == target, "!=": size != target}
        if op not in ops:
            return {**base, "passed": False, "actual_bytes": size, "actual": size,
                    "error": f"不支持的比较符 {op}，可用 <= < >= > == !="}
        return {**base, "passed": ops[op], "actual_bytes": size, "actual": size}

    def _flexible_equal(self, actual: Any, expected: Any) -> bool:
        """宽松比较：先精确匹配，再尝试字符串/数值转换，兼容 UI 字符串输入与 JSON 数值/布尔的比较。"""
        if actual == expected:
            return True
        # 布尔与字符串大小写不敏感：UI 期望填 "true"/"false"，JSON 实际是 True/False，
        # str(True)="True" 直接比会误判失败（与轮询条件的 bool 口径一致）
        if isinstance(actual, bool) or isinstance(expected, bool):
            return str(actual).lower() == str(expected).lower()
        # 字符串化比较（覆盖 0 == "0"、True == "True" 等场景）
        if str(actual) == str(expected):
            return True
        # 数值比较（覆盖 1.0 == "1"、"1.5" == 1.5 等）
        try:
            return float(actual) == float(expected)
        except (ValueError, TypeError):
            return False

    def _poll_condition_met(self, resp, poll_cfg: Dict) -> bool:
        """判定轮询条件是否满足：从响应 JSON 取 path，按 mode 与 expect 比较。
        解析失败/字段缺失一律视为未满足（继续轮询直到超时）。"""
        path = (poll_cfg.get("path") or "").strip()
        if not path:
            return True
        mode = (poll_cfg.get("mode") or "equals").strip()
        expect = poll_cfg.get("expect")
        try:
            actual = self._jsonpath_get(resp.json(), path)
        except Exception:
            return False
        if mode == "exists":
            return actual is not None
        if mode == "not_empty":
            return actual not in (None, "", [], {}, 0)
        if mode == "contains":
            return str(expect) in str(actual)
        # equals：对 bool/数字做宽松字符串比较（"done"==done、true=="True" 等）
        if isinstance(actual, bool) or isinstance(expect, bool):
            return str(actual).lower() == str(expect).lower()
        return str(actual) == str(expect)

    def _jsonpath_get(self, data: Any, path: str) -> Any:
        import json as _json
        parts = path.lstrip("$").lstrip(".").split(".")
        cur = data
        for part in parts:
            if not part:
                continue
            # 字符串化 JSON（异步任务结果常把 JSON 塞在 content 字符串里）：
            # 仅在需要继续下钻时才解包，$.result.content 本身仍返回原字符串，
            # 变量提取语义不变；非 JSON 字符串保持原 TypeError 路径不存在语义
            if isinstance(cur, str):
                s = cur.strip()
                # 容忍模型把 JSON 包进 Markdown 代码围栏（```json ... ```）：
                # 先剥围栏再解析，否则围栏串 json.loads 失败会把格式瑕疵放大成"路径不存在"
                if s.startswith("```"):
                    s = s.strip("`")
                    if s[:4].lower() == "json":
                        s = s[4:]
                    s = s.strip()
                try:
                    cur = _json.loads(s)
                except (ValueError, TypeError):
                    raise TypeError(f"字符串节点无法下钻 {part}")
            if "[" in part:
                key, idx = part.split("[", 1)
                idx = int(idx.rstrip("]"))
                if key:
                    cur = cur[key]
                cur = cur[idx]
            else:
                cur = cur[part]
        return cur

    def build_auth_headers(self, project: Dict) -> Dict:
        auth_type = project.get("auth_type", "none")
        cfg = project.get("auth_config") or {}
        if auth_type == "bearer":
            token = cfg.get("token", "")
            return {"Authorization": f"Bearer {token}"} if token else {}
        elif auth_type == "api_key" and cfg.get("in") == "header":
            return {cfg.get("key", "X-API-Key"): cfg.get("value", "")}
        elif auth_type == "basic":
            cred = f"{cfg.get('username','')}:{cfg.get('password','')}".encode()
            return {"Authorization": "Basic " + base64.b64encode(cred).decode()}
        return {}


api_executor = ApiExecutor()
