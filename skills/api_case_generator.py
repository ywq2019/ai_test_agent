"""
接口测试用例 AI 生成器 — 直接调用 Anthropic API，不依赖 Claude CLI subprocess
"""
import asyncio
import base64
import json
import re
from urllib.parse import urlparse, parse_qs
from typing import List, Dict, Any, Optional, Callable
from loguru import logger
from skills.prompt_loader import get_system, get_prompt, render_user

# sentinel — distinguishes "key not found" from "key exists with value None"
_MISSING = object()


def _get_system_prompt():
    """懒加载接口用例生成的 system prompt（支持修改 YAML 后 reload）。"""
    return get_system("api_case_gen.yaml", "generate_cases")


# 保留向后兼容的模块级常量（部分直接引用 SYSTEM_PROMPT 的地方用到）
@property
def SYSTEM_PROMPT():
    return _get_system_prompt()


def _get_llm_config():
    from tools.llm_client import get_llm_credentials
    api_key, base_url, model = get_llm_credentials()
    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
    }


# ── 技能方法论注入（接口用例生成链路）─────────────────────────────────────────
# 与 ai_case_generator._inject_methodology 同语义：技能目录下 metadata.yaml 声明
# applies_to=api_case_generation 与所属 stage，methodology.md 的内容拼到该阶段
# system prompt 末尾。技能被删/禁用/无内容时片段为空，保持原有行为。
_STAGE_HEADERS = {
    "api_scope": "## 接口分组方法论（来自已启用技能，最终仍只输出约定的 JSON）",
    "api_scene_planning": "## 接口测试场景矩阵（来自已启用技能，规划场景时逐类取舍，最终仍只输出约定的 JSON）",
    "api_case_design": "## 接口用例设计与请求构造规范（来自已启用技能，必须系统应用，最终仍只输出约定的 JSON）",
}


def inject_api_methodology(system_prompt: Optional[str], stage: str) -> str:
    """返回追加了该阶段技能方法论的 system_prompt；无方法论或桥接异常时原样返回。"""
    base = (system_prompt or "").rstrip()
    try:
        from skills.case_skill_bridge import load_methodology
        frag = load_methodology(stage)
    except Exception as e:
        logger.debug(f"case_skill_bridge 注入 {stage} 方法论跳过: {e}")
        return base
    if not frag:
        return base
    return f"{base}\n\n{_STAGE_HEADERS.get(stage, '## 方法论（来自已启用技能）')}\n{frag}"


def log_applied_api_skills() -> None:
    """打印本次接口用例生成实际生效的技能清单，便于事后确认菜单与生成一致。"""
    try:
        from skills.case_skill_bridge import API_STAGES, applied_summary
        summary = applied_summary(API_STAGES)
        logger.info(f"接口用例生成生效技能: {summary}")
    except Exception as e:
        logger.debug(f"接口用例生成技能清单获取跳过: {e}")


# ── 统一响应体的业务码识别与校验 ────────────────────────────────────────────────
# 后端普遍把业务结果放在响应体 code 字段里、HTTP 状态码恒为 200。只断言 status_code
# 会让「HTTP 200 + 业务失败」假通过：实测点赞接口在未点赞时返回
# {"code":502,"msg":"你还没有点赞呢"} 且 HTTP 200，用例仍显示通过，等于没校验。
_BIZ_CODE_KEYS = (
    "code", "errcode", "errorcode", "error_code", "resultcode", "result_code",
    "retcode", "bizcode", "subcode", "status", "state",
)
# 值为布尔的统一响应体（success=true/false）
_BIZ_FLAG_KEYS = ("success", "ok")
# 业务码之外的提示字段：异常流保留这些断言是安全的
_BIZ_MSG_KEYS = ("msg", "message", "error", "errmsg", "err_msg", "error_msg")
# 每次请求都会变的字段：写成 equals 固定值下次执行必失败，最多只能 exists
_VOLATILE_KEYS = (
    "reqid", "requestid", "traceid", "spanid", "logid", "uuid", "nonce",
    "timestamp", "server_time", "servertime", "currenttime", "now",
    "sign", "signature", "token", "expiresin", "date",
)
# 探测到失败码时，正常流预期的约定成功码。宁可让用例失败暴露问题，
# 也不能把探测到的失败码固化成预期（那等于把缺陷判成通过）。
_BIZ_FAIL_FALLBACK = 0


def _leaf_key(path: str) -> str:
    """JSONPath 叶子字段名：$.data.user_list[0].req_id → req_id。"""
    p = (path or "").strip()
    if not p:
        return ""
    tail = re.split(r"[.\[]", p.rstrip("]"))[-1]
    return tail.strip().strip("'\"")


def _is_volatile_path(path: str) -> bool:
    """该路径的叶子字段是否每次请求都会变（reqId / timestamp / token…）。"""
    key = _leaf_key(path).lower().replace("-", "_")
    return key in _VOLATILE_KEYS or key.replace("_", "") in _VOLATILE_KEYS


def _json_path_get(data: Any, path: str, default: Any = _MISSING) -> Any:
    """模块级 JSONPath 取值（$.a.b[0]），取不到返回 default（区别于 None）。"""
    try:
        cur = data
        for part in (path or "").lstrip("$").lstrip(".").split("."):
            if not part:
                continue
            if "[" in part:
                key, idx_str = part.split("[", 1)
                if key:
                    cur = cur[key]
                cur = cur[int(idx_str.rstrip("]"))]
            else:
                cur = cur[part]
        return cur
    except (KeyError, TypeError, IndexError, ValueError):
        return default


def _find_biz_code_path(real_json: Any) -> str:
    """定位统一响应体里的业务码字段路径（只认顶层字段），识别不到返回空串。"""
    if not isinstance(real_json, dict):
        return ""
    lowered = {str(k).lower(): k for k in real_json.keys()}
    for cand in _BIZ_CODE_KEYS:
        k = lowered.get(cand)
        if k is not None and not isinstance(real_json[k], (dict, list)):
            return f"$.{k}"
    for cand in _BIZ_FLAG_KEYS:
        k = lowered.get(cand)
        if k is not None and isinstance(real_json[k], bool):
            return f"$.{k}"
    return ""


# 业务码语义判不准（unknown）时，用同层提示语字段兜底识别失败态：很多后端用 code=1
# 作通用失败（参数错误 / 非法等），1 既非 0/2xx 也非 >=400，只看码值会漏判成 unknown，
# 于是把 code=1 / msg=Invalid Parameter 这类失败结果固化成正常流预期。结合 msg 措辞纠偏。
_BIZ_MSG_KEYS = ("msg", "message", "error", "errorMsg", "errmsg", "err_msg", "reason", "detail")
# 仅收录「几乎不会出现在成功提示语里」的失败词，避免把成功响应误判成失败。
_BIZ_FAIL_MSG_WORDS = (
    "invalid", "error", "illegal", "fail",
    "非法", "失败", "错误", "无效", "不存在", "缺少",
    "为空", "无权限", "未授权", "不允许", "校验不通过",
)


def _biz_msg_indicates_failure(container: Any) -> bool:
    """响应对象同层提示语字段是否明显是失败措辞（仅在业务码语义 unknown 时作辅助判据）。"""
    if not isinstance(container, dict):
        return False
    for k in _BIZ_MSG_KEYS:
        v = container.get(k)
        if isinstance(v, str) and v:
            low = v.lower()
            if any(w in low for w in _BIZ_FAIL_MSG_WORDS):
                return True
    return False


def _classify_biz_code(value: Any, container: Any = None) -> str:
    """业务码语义：success / failure / unknown（判不准就说是 unknown）。

    container 是业务码所在的那一层响应对象（可选）。当码值语义落在 unknown（如 code=1/-1
    这类既非 0/2xx 也非 >=400 的通用失败码），且同层 msg/message 明显是失败措辞（含
    Invalid/error/非法/失败/参数错误 等）时，升级为 failure，避免把失败结果固化成正常流预期。
    成功值（0/2xx/true/成功）短路返回 success，不受 msg 影响；不传 container 时行为与旧版
    完全一致（纯按码值判定），保证既有调用零变化。
    """
    if isinstance(value, bool):
        return "success" if value else "failure"
    if isinstance(value, (int, float)):
        n = int(value)
        if n == 0 or 200 <= n < 300:
            return "success"
        if n >= 400:
            return "failure"
        verdict = "unknown"
    elif isinstance(value, str):
        s = value.strip()
        if s.lower() in {"0", "200", "00000", "000000", "0000", "success",
                         "ok", "true", "成功"}:
            return "success"
        if s.lstrip("-").isdigit():
            return _classify_biz_code(int(s), container)
        verdict = "unknown"
    else:
        verdict = "unknown"
    if verdict == "unknown" and _biz_msg_indicates_failure(container):
        return "failure"
    return verdict


def _biz_code_expectation(actual: Any, success_samples: List[Any], container: Any = None) -> tuple:
    """正常流用例的业务码预期，返回 (expected, 需人工确认的告警或 None)。"""
    kind = _classify_biz_code(actual, container)
    if kind == "success":
        return actual, None
    if kind == "failure":
        for v in success_samples or []:
            if _classify_biz_code(v) == "success":
                return v, (f"探测到的业务码 {actual!r} 是失败态（HTTP 200 但业务未成功），"
                           f"已改用同批次探测到的成功码 {v!r} 作为预期；"
                           f"若该接口有前置状态依赖，请调整请求参数或配成项目「前置用例」")
        return _BIZ_FAIL_FALLBACK, (
            f"探测到的业务码 {actual!r} 是失败态（HTTP 200 但业务未成功），"
            f"预期按约定成功码 {_BIZ_FAIL_FALLBACK} 生成；若该接口有前置状态依赖"
            f"（例如必须先点赞才能取消点赞），请调整请求参数或把它配成项目「前置用例」，"
            f"否则该用例会失败"
        )
    return actual, f"业务码 {actual!r} 的成功/失败语义无法判定，请人工核对预期值"


def enforce_biz_code_assertion(
    case: Dict,
    real_json: Any,
    is_normal: bool,
    success_samples: Optional[List[Any]] = None,
    warnings_out: Optional[List[str]] = None,
) -> bool:
    """保证用例真的校验业务码：缺断言就补，正常流预期不可信就纠正。返回是否有改动。

    正常流：expected 用探测到的成功码；探测到失败态时绝不固化失败码。
    异常流：探测用的是正常流参数，拿到的码不能当异常流预期——LLM 已写好的失败码
            断言原样保留，没写则只补 exists（校验统一响应体形态）。
    """
    code_path = _find_biz_code_path(real_json)
    changed = _sanitize_biz_msg_assertions(case, real_json, is_normal, warnings_out)
    if not code_path:
        return changed
    assertions = list(case.get("assertions") or [])
    idx = next((i for i, a in enumerate(assertions) if isinstance(a, dict)
                and a.get("type") == "json_path" and a.get("path") == code_path), None)

    if not is_normal:
        if idx is not None:
            return changed
        assertions.append({"type": "json_path", "path": code_path,
                           "expected": None, "match_type": "exists"})
        case["assertions"] = assertions
        return True

    actual = _json_path_get(real_json, code_path, None)
    expected, warn = _biz_code_expectation(actual, success_samples or [], real_json)
    if warn:
        case["_biz_warning"] = warn
        if warnings_out is not None:
            warnings_out.append(f"{case.get('name') or case.get('path') or '用例'}：{warn}")
    old = assertions[idx] if idx is not None else None
    new_assertion = {"type": "json_path", "path": code_path,
                     "expected": expected, "match_type": "equals"}
    if old is None:
        # 约定 status_code 排第一，业务码紧随其后
        insert_at = 1 if assertions and (assertions[0] or {}).get("type") == "status_code" else 0
        assertions.insert(insert_at, new_assertion)
        case["assertions"] = assertions
        return True
    if old.get("expected") == expected and old.get("match_type", "equals") == "equals":
        return changed
    assertions[idx] = new_assertion
    case["assertions"] = assertions
    return True


def _sanitize_biz_msg_assertions(
    case: Dict,
    real_json: Any,
    is_normal: bool,
    warnings_out: Optional[List[str]] = None,
) -> bool:
    """正常流不得把失败措辞的 msg/message 固化成 equals 预期。

    生成期探测自身可能是失败态（如探测参数不全拿到 code=1/msg=Invalid Parameter），
    _correct_group 会用探测真实值覆盖 expected，而业务码安全网只纠 code 层，
    msg 层的失败措辞会漏网——执行期参数正确返回 ok 时必红。这里同路径探测值
    是成功措辞就改用探测值，否则降级 exists 并告警人工核对。
    异常流的失败措辞预期是合法语义，不动。
    """
    if not is_normal:
        return False
    changed = False
    notes: List[str] = []
    for a in case.get("assertions") or []:
        if not isinstance(a, dict) or a.get("type") != "json_path":
            continue
        if _leaf_key(a.get("path", "")).lower() not in _BIZ_MSG_KEYS:
            continue
        if a.get("match_type", "equals") != "equals":
            continue
        exp = a.get("expected")
        if not isinstance(exp, str) or not _biz_msg_indicates_failure({"msg": exp}):
            continue
        probe_val = (_json_path_get(real_json, a.get("path"), None)
                     if isinstance(real_json, dict) else None)
        if isinstance(probe_val, str) and not _biz_msg_indicates_failure({"msg": probe_val}):
            a["expected"] = probe_val
            notes.append(f"{a.get('path')} 预期改用探测成功措辞 {probe_val!r}")
        else:
            a["match_type"] = "exists"
            a["expected"] = None
            notes.append(f"{a.get('path')} 预期 {exp!r} 是失败措辞，正常流不得固化，"
                         f"已降级 exists，请人工核对成功措辞后改回 equals")
        changed = True
    if notes:
        warn = "；".join(notes)
        case["_biz_warning"] = (case["_biz_warning"] + "；" + warn) if case.get("_biz_warning") else warn
        if warnings_out is not None:
            warnings_out.append(f"{case.get('name') or case.get('path') or '用例'}：{warn}")
    return changed


def degrade_assertions_without_probe(assertions: List[Dict]) -> List[Dict]:
    """探测拿不到 JSON 时的断言处理：无法验证路径存在性，所以
    统一响应体的包装字段（业务码/提示语）降级为 exists 保留，
    深层业务字段（$.data.xxx）删掉——留着会因结构未知而误报。
    之前是整段丢弃 json_path，导致用例只剩状态码断言而假通过。
    """
    kept: List[Dict] = []
    for a in assertions or []:
        if not isinstance(a, dict):
            continue
        atype = a.get("type")
        if atype != "json_path":
            kept.append(a)
            continue
        leaf = _leaf_key(a.get("path", "")).lower()
        if leaf in _BIZ_CODE_KEYS or leaf in _BIZ_FLAG_KEYS or leaf in _BIZ_MSG_KEYS:
            kept.append({**a, "match_type": "exists", "expected": None})
    return kept


def stable_json_paths(json_paths: List[Dict], limit: int = 3) -> List[Dict]:
    """自动补全断言用的候选：跳过易变字段，业务码字段优先，其余保持原顺序。"""
    code_like, others = [], []
    for jp in json_paths or []:
        val = jp.get("value")
        if val is None or isinstance(val, (dict, list)):
            continue
        leaf = _leaf_key(jp.get("path", "")).lower()
        if leaf in _VOLATILE_KEYS or _is_volatile_path(jp.get("path", "")):
            continue
        (code_like if leaf in _BIZ_CODE_KEYS or leaf in _BIZ_FLAG_KEYS else others).append(jp)
    return (code_like + others)[:limit]


class ApiCaseGenerator:

    # ─── URL 解析 ────────────────────────────────────────────────────────────

    def _parse_url_input(self, content: str) -> Optional[Dict]:
        stripped = content.strip()
        if not re.match(r'^https?://', stripped):
            return None
        try:
            parsed = urlparse(stripped)
            params = {k: (v[0] if len(v) == 1 else v)
                      for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
            return {"scheme": parsed.scheme, "host": parsed.netloc,
                    "path": parsed.path or "/", "params": params}
        except Exception:
            return None

    def _url_to_description(self, url_info: Dict, project_base_url: str) -> str:
        path = url_info["path"]
        params = url_info["params"]
        inferred_host = f"{url_info['scheme']}://{url_info['host']}"
        lines = [
            f"接口路径: {path}",
            f"请求方法: GET",
            f"Base URL: {project_base_url or inferred_host}",
        ]
        if params:
            lines.append("Query 参数（每条用例的 params 字段必须包含这些 key）：")
            for k, v in params.items():
                lines.append(f"  - {k}: {v}")
        lines += [
            "",
            "要求：",
            "1. 正常流用例的 params 包含所有参数及其示例值",
            "2. 生成缺少鉴权参数（如 passport/token）的异常用例",
            "3. 生成参数边界值用例（ID 为 0、负数、超长字符串等）",
            "4. path 只填相对路径，不含域名",
        ]
        return "\n".join(lines)

    # ─── Curl 解析 ───────────────────────────────────────────────────────────

    def _parse_curl_input(self, content: str) -> Optional[Dict]:
        """解析 curl 命令 / curl 片段，提取 method / url / headers / body。

        支持格式：
        - curl 'http://...'  /  curl "http://..."
        - curl -X POST ... -H "..." -d '{...}'
        - curl ... --data-binary '{...}' --compressed
        - 反引号包裹 URL
        - 多行续行符 \\ 和 ^
        - URL 不在第一位（前面有 -H 等参数）
        - 「只贴一段请求头」的 curl 片段（自然语言描述框）：无 curl 前缀，含 -H/-b 即可识别；
          无绝对 URL 时，用相对路径 token + Origin/Referer 头推断域名补全成绝对 URL。
        """
        stripped = content.strip()

        # ── 识别 curl：既支持标准 `curl ...` 开头，也支持「只贴了一段请求头」的 curl 片段
        #    （自然语言描述框里直接粘 -H / -b 行的场景）。判定信号是出现带引号（或裸值）的
        #    -H/--header、-b/--cookie，或 -X/--request、--data/-d 等 curl 选项；普通自然语言
        #    描述（不含这些带引号选项）不会被误判成 curl。
        has_curl_kw = re.match(r'^curl\s+', stripped, re.IGNORECASE) is not None
        looks_like_curl_frag = bool(
            re.search(r"(?:^|\s)(?:-H|--header)\s+[\"'`$]", stripped)
            or re.search(r"(?:^|\s)(?:-b|--cookie)\s+[\"'`$]", stripped)
            or re.search(r"(?:^|\s)(?:-X|--request)\s+\w", stripped)
            or re.search(r"(?:^|\s)(?:--data(?:-binary|-raw)?|-d)\s+[\"'`$]", stripped)
        )
        if not (has_curl_kw or looks_like_curl_frag):
            return None

        # 移除续行符（\ 和 ^）
        clean = re.sub(r'\\\s*\n\s*', ' ', stripped)
        clean = re.sub(r'\^\s*\n\s*', ' ', clean)

        # ── 提取 headers ──
        headers = {}
        for m in re.finditer(r"-H\s+(?:\"([^\"]*)\"|'([^']*)'|(\S+))", clean):
            hv = m.group(1) or m.group(2) or m.group(3)
            if hv and ":" in hv:
                k, v = hv.split(":", 1)
                headers[k.strip()] = v.strip()

        # ── 提取 cookie：curl 的 -b / --cookie 等价于发送 Cookie 请求头 ──
        # 之前只解析 -H，导致用 -b 传 cookie 的 curl 生成的用例丢失 Cookie（鉴权 / WAF 必挂）。
        # 前导 (?<=\s)|^ 边界保证不会误匹配 --data-binary 中 "-binary" 的那个 -b。
        cookie_match = re.search(
            r"(?:(?<=\s)|^)(?:-b|--cookie)(?:\s+|=(?:\s+)?)"
            r"(?:\$'([^']*)'|\"([^\"]*)\"|'([^']*)'|(\S+))",
            clean,
        )
        if cookie_match:
            cookie_val = (cookie_match.group(1) or cookie_match.group(2)
                          or cookie_match.group(3) or cookie_match.group(4) or "").strip()
            # @file 形式（Netscape cookie 文件）无法内联为头值，跳过
            if cookie_val and not cookie_val.startswith("@"):
                existing = headers.get("Cookie") or headers.get("cookie") or ""
                headers["Cookie"] = (f"{existing}; {cookie_val}".strip("; ")
                                     if existing else cookie_val)

        # ── 提取方法 ──
        # 优先级：-X/--request > 有 body 则 POST > 文字里写的英文方法名 > GET
        method_match = re.search(r'(?:^|\s)(?:-X|--request)\s+(\w+)', clean, re.IGNORECASE)
        if method_match:
            method = method_match.group(1).upper()
        elif '--data' in clean or re.search(r"(?:^|\s)-d\s", clean):
            method = "POST"
        else:
            # 自然语言片段可能用文字写了方法（如「post请求」「POST」）；
            # (?<![A-Za-z])..(?![A-Za-z]) 让方法名紧邻中文也能命中。
            m2 = re.search(
                r'(?<![A-Za-z])(post|put|delete|patch|get|head|options)(?![A-Za-z])',
                clean, re.IGNORECASE,
            )
            method = m2.group(1).upper() if m2 else "GET"

        # ── 去掉「选项 + 其取值」后的文本：用于定位接口 URL / 相对路径，
        #    避免把 Origin / Referer 头里的绝对地址误当成请求 URL（它们在 -H 值里，会被剥掉）。
        path_hay = re.sub(
            r"(?:^|\s)(?:-H|--header|-b|--cookie|-X|--request|--data-binary|--data-raw|--data|-d)\s+"
            r"(?:\$'[^']*'|\"[^\"]*\"|'[^']*'|[^\s]+)",
            ' ', clean,
        )

        def _first_abs_url(text: str):
            for m in re.finditer(
                r'''(?:(["'`])(https?://[^"'\s`]+)\1)|(?<=\s)(https?://[^\s"']+)(?=\s|$)''',
                text,
            ):
                u = m.group(2) or m.group(3)
                if u and u.lower().startswith(('http://', 'https://')):
                    return u.rstrip('"\'`)')
            return None

        # ── 提取 URL ──
        # 1) 命令参数位置的绝对 URL（优先从剥离选项值后的文本找，避开 Origin 头）
        url_str = _first_abs_url(path_hay) or _first_abs_url(clean)

        if url_str:
            try:
                parsed = urlparse(url_str.rstrip('/\\'))
            except Exception:
                return None
        else:
            # 2) 没有绝对 URL：从剥离选项值后的文本里找相对路径 token，再用 Origin / Referer
            #    头推断 scheme://host 补全成绝对 URL。两者缺一则无法确定接口，交回上层走文档解析。
            rel_path = None
            pm = re.search(
                r'(/[A-Za-z0-9._\-]+(?:/[A-Za-z0-9._\-]+)*'
                r'|[A-Za-z0-9._\-]+(?:/[A-Za-z0-9._\-]+)+)',
                path_hay,
            )
            if pm:
                cand = pm.group(1).strip('.,;\'"`)')
                if '/' in cand and not cand.lower().startswith(('http', 'www.')):
                    rel_path = cand if cand.startswith('/') else '/' + cand
            base = (headers.get("Origin") or headers.get("origin")
                    or headers.get("Referer") or headers.get("referer") or "")
            if not (rel_path and base):
                return None
            try:
                bp = urlparse(base)
                if not (bp.scheme and bp.netloc):
                    return None
                url_str = f"{bp.scheme}://{bp.netloc}{rel_path}"
                parsed = urlparse(url_str)
            except Exception:
                return None

        # ── 提取 body（-d / --data / --data-raw / --data-binary）──
        body = None
        body_type = "json"
        body_match = re.search(
            r'(--data-binary|--data-raw|--data|-d)\s+'
            r'(?:\$\'([^\']*)\'|'
            r'\$"([^"]*)"|'
            r'"((?:[^"\\]|\\.)*)"|'    # 支持 JSON 内转义引号
            r"\'([^\']*)\'|"
            r'(\S+))',
            clean
        )
        if body_match:
            raw_body = body_match.group(2) or body_match.group(3) or body_match.group(4) or body_match.group(5) or body_match.group(6) or ""
            if raw_body:
                # bash 双引号内的 JSON 会转义 \" → "，先还原
                raw_body = raw_body.replace('\\"', '"')
                try:
                    body = json.loads(raw_body)
                    body_type = "json"
                except (json.JSONDecodeError, Exception):
                    body = raw_body
                    body_type = "raw"
                if body_type == "json" and isinstance(body, dict) and len(body) <= 1:
                    # 单字段 dict 可能是误解析，尝试作为字符串
                    if list(body.values()) == [''] or all(v == 0 for v in body.values() if not isinstance(v, str)):
                        body = raw_body

        # ── URL query params ──
        params = {}
        if parsed.query:
            from urllib.parse import parse_qs
            params = {k: (v[0] if len(v) == 1 else v)
                      for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}

        # ── Content-Type 推断 ──
        ct = headers.get("Content-Type", headers.get("content-type", ""))
        if "x-www-form-urlencoded" in ct:
            body_type = "form"
        elif "json" in ct:
            body_type = "json"

        return {
            "scheme": parsed.scheme,
            "host": parsed.netloc,
            "path": parsed.path or "/",
            "method": method,
            "params": params,
            "headers": headers,
            "body": body,
            "body_type": body_type,
        }

    # 裸「KEY: value」请求头行的识别：头名只含字母/数字/下划线/连字符（无空格），
    # 允许值里含冒号（如 Origin 的 URL），容忍行尾续行反斜杠。
    _HDR_LINE_RE = re.compile(r'^([A-Za-z_][A-Za-z0-9_\-]{1,})\s*:\s*(\S.*?)\s*\\?\s*$')
    # 已知标准 HTTP 头名：用于「无引导行」时判定一段 KEY:value 到底是不是请求头，
    # 避免把 Swagger/YAML/JSON 文档的 `字段: 值`（type/required/example…）误当成头。
    _KNOWN_HDR_KEYS = {
        'content-type', 'content-length', 'user-agent', 'authorization', 'cookie',
        'accept', 'accept-language', 'accept-encoding', 'origin', 'referer',
        'token', 'x-request-id', 'x-forwarded-for', 'sec-fetch-mode', 'sec-fetch-site',
        'sec-fetch-dest', 'sec-ch-ua', 'cache-control',
    }

    def _extract_header_block(self, content: str) -> Dict[str, str]:
        """从「裸 KEY: value」请求头块里保守抽取请求头（无 curl -H 前缀、_parse_curl_input
        不识别时的兜底回填来源）。连接级头由调用方回填时再过滤。

        触发条件（满足其一即认为这段是请求头，避免误吃文档字段）：
          A) 有「请求头 / header(s)」引导行，其后连续的 KEY: value 行；
          B) 连续 ≥3 行都形如 `Name: value`，且其中至少一个头名带下划线或属已知 HTTP 头。
        """
        if not content:
            return {}
        lines = content.splitlines()
        hdr_re = self._HDR_LINE_RE
        known = self._KNOWN_HDR_KEYS

        def parse_run(start: int):
            out, i = {}, start
            while i < len(lines):
                m = hdr_re.match(lines[i].strip())
                if not m:
                    break
                out[m.group(1)] = m.group(2).strip()
                i += 1
            return out, i

        # ── A) 引导行触发 ──
        intro_re = re.compile(r'请求头|请求\s*header|headers?\b|header\b', re.IGNORECASE)
        result: Dict[str, str] = {}
        for idx, ln in enumerate(lines):
            s = ln.strip()
            if not s or hdr_re.match(s):
                continue
            if len(s) <= 40 and intro_re.search(s):
                for k, v in parse_run(idx + 1)[0].items():
                    result[k] = v
        if result:
            return result

        # ── B) 连续头块 + 下划线/已知头信号 ──
        i = 0
        while i < len(lines):
            if not hdr_re.match(lines[i].strip()):
                i += 1
                continue
            blk, end = parse_run(i)
            if len(blk) >= 3 and any('_' in k or k.lower() in known for k in blk):
                for k, v in blk.items():
                    result[k] = v
            i = max(end, i + 1)
        return result

    def _curl_to_description(self, curl_info: Dict, project_base_url: str) -> str:
        """将 curl 解析结果转为结构化的接口描述。"""
        path = curl_info["path"]
        method = curl_info["method"]
        params = curl_info["params"]
        headers = curl_info.get("headers", {})
        body = curl_info.get("body")
        body_type = curl_info.get("body_type", "json")
        inferred_host = f"{curl_info['scheme']}://{curl_info['host']}"

        lines = [
            f"接口路径: {path}",
            f"请求方法: {method}",
            f"Base URL: {project_base_url or inferred_host}",
        ]
        if params:
            lines.append("Query 参数：")
            for k, v in params.items():
                lines.append(f"  - {k}: {v}")
        if headers:
            # 过滤掉通用 header，只保留业务相关
            biz_headers = {k: v for k, v in headers.items()
                          if k.lower() not in ('host', 'user-agent', 'accept', 'accept-encoding',
                                                'connection', 'content-length', 'cache-control')}
            if biz_headers:
                lines.append("请求 Headers：")
                for k, v in biz_headers.items():
                    lines.append(f"  - {k}: {v}")
        if body:
            lines.append(f"请求体（{body_type}）：")
            if isinstance(body, dict):
                lines.append(json.dumps(body, ensure_ascii=False, indent=2))
            else:
                lines.append(str(body)[:500])
        lines += [
            "",
            "要求：",
            "1. 正常流用例必须原样携带上述请求 Headers（尤其 Cookie / token / 鉴权头，禁止省略或截断），并使用上述真实参数值与请求方法",
            "2. 生成鉴权失败用例（Headers 中的 token/passport 置空）",
            "3. 生成参数校验和边界值用例",
            "4. 生成 body 字段缺失/格式错误的用例（如有 body）" if body else "",
        ]
        return "\n".join(lines)

    # ─── 主入口 ──────────────────────────────────────────────────────────────

    async def generate_cases(
        self,
        base_url: str,
        swagger_text: str = "",
        description: str = "",
        curl_text: str = "",
        progress_cb: Optional[Callable] = None,
        project: Optional[Dict] = None,
    ) -> List[Dict[str, Any]]:
        content = swagger_text or description or curl_text
        log_applied_api_skills()
        # ── Curl 优先：粘贴 curl 命令，精确解析 method/url/headers/body ──
        # 支持在任意字段中自动检测 curl（curl_text / description / swagger_text）
        curl_info = self._parse_curl_input(curl_text) if curl_text else None
        if not curl_info:
            curl_info = self._parse_curl_input(description) if description else None
        if not curl_info:
            curl_info = self._parse_curl_input(swagger_text) if swagger_text else None
        is_curl = bool(curl_info)
        # 生成要求（条数 / 场景范围）从用户实际输入的正文里按行剥离后再解析。
        # 旧实现写死「只有 description 且无 swagger_text 才解析」，导致贴到 Swagger / Curl tab
        # 时「只生成一条正向」这类指令被完全忽略。改为对最终正文统一剥离：只保留要求句，
        # 排除命令 / curl / JSON / URL 行，避免把接口文档自身的技术内容误读成用户要求。
        _instruction = self._split_instruction(content)
        user_intent = self._parse_user_intent(_instruction) if _instruction else {}
        if progress_cb:
            await progress_cb(10, "分析接口文档...")

        # Step 1: 识别接口分组
        url_info = self._parse_url_input(content)
        if is_curl:
            # ── Curl 输入：精确解析，构造单个分组 ──
            structured = self._curl_to_description(curl_info, base_url)
            logger.info(
                f"Curl detected: method={curl_info['method']} path={curl_info['path']}, "
                f"has_body={bool(curl_info.get('body'))}"
            )
            module_name = curl_info["path"].rstrip("/").split("/")[-1] or "接口"
            probe_hint = {
                "path": curl_info["path"],
                "method": curl_info["method"],
                "params": curl_info["params"],
            }
            if curl_info.get("headers"):
                probe_hint["headers"] = curl_info["headers"]
            if curl_info.get("body"):
                probe_hint["body"] = curl_info["body"]
                probe_hint["body_type"] = curl_info.get("body_type", "json")
            groups = [{
                "name": module_name,
                "endpoints": structured,
                "_probe_hint": probe_hint,
            }]
        elif url_info:
            structured = self._url_to_description(url_info, base_url)
            logger.info(f"URL detected: path={url_info['path']}, params={list(url_info['params'].keys())}")
            module_name = url_info["path"].rstrip("/").split("/")[-1] or "接口"
            groups = [{
                "name": module_name,
                "endpoints": structured,
                "_probe_hint": {"path": url_info["path"], "method": "GET", "params": url_info["params"]},
            }]
        else:
            groups = await self._extract_groups(content)
            if not groups:
                groups = [{"name": "API接口", "endpoints": content}]

        if progress_cb:
            await progress_cb(25, f"识别到 {len(groups)} 个接口模块，开始探测真实响应...")

        # Step 2: 预探测 — 获取响应结构，为生成提供上下文
        auth_headers = self._build_auth_headers(project or {})
        global_headers = (project or {}).get("global_headers") or {}
        combined_headers = {**global_headers, **auth_headers}

        await self._probe_groups(base_url, groups, combined_headers, progress_cb)

        if progress_cb:
            await progress_cb(40, "接口探测完成，开始生成测试用例...")

        # Step 3: AI 生成用例
        sem = asyncio.Semaphore(2)
        total = len(groups)
        done = [0]

        async def gen_one(g):
            async with sem:
                cases = await self._generate_for_group(base_url, g, user_intent=user_intent)
                done[0] += 1
                if progress_cb:
                    pct = 40 + int(done[0] / total * 44)   # 40 → 84
                    await progress_cb(pct, f"已生成 {done[0]}/{total} 个模块")
                return cases

        results = await asyncio.gather(*[gen_one(g) for g in groups], return_exceptions=True)

        all_cases = []
        for r in results:
            if isinstance(r, list):
                all_cases.extend(r)

        for i, c in enumerate(all_cases):
            c.setdefault("module", "通用")
            c.setdefault("method", "GET")
            c.setdefault("path", "/")
            if not c.get("name"):
                module = c.get("module") or "API"
                scenario = c.get("scenario") or ""
                c["name"] = f"{module}-{scenario}" if scenario else f"{module}-{c.get('method')} {c.get('path')}"
            c.setdefault("description", "")
            c.setdefault("priority", "P1")
            c.setdefault("headers", {})
            c.setdefault("params", {})
            c.setdefault("body", None)
            c.setdefault("assertions", [{"type": "status_code", "expected": 200}])
            c.setdefault("enabled", True)

        # ── 纯文档 / 自然语言输入：若正文粘了一段「裸 KEY: value 请求头」块（无 curl -H 前缀，
        #    故 _parse_curl_input 不识别、没有 _probe_hint 可逐条回填），这里做确定性回填，
        #    避免 LLM 把 __CXY_* / Cookie / Authorization 等长头丢掉。curl / URL 输入已在
        #    _generate_single_case 逐条回填，跳过以免重复。放在断言校验之前，让探测请求也带头。──
        if not is_curl and not url_info:
            _hdr_block = self._extract_header_block(content)
            if _hdr_block:
                _CONN_LEVEL = ('host', 'connection', 'content-length', 'proxy-connection',
                               'transfer-encoding', 'accept-encoding')
                _AUTHISH = ('cookie', 'authorization', 'token')
                _backfill = {k: v for k, v in _hdr_block.items()
                             if k.lower() not in _CONN_LEVEL}
                for c in all_cases:
                    _scenario = c.get("scenario", "")
                    _is_auth_fail = ("鉴权" in _scenario or "auth" in _scenario.lower())
                    _inject = {k: v for k, v in _backfill.items()
                               if not (_is_auth_fail and any(a in k.lower() for a in _AUTHISH))}
                    if _inject:
                        c["headers"] = {**(c.get("headers") or {}), **_inject}
                logger.info(
                    f"Backfilled {len(_backfill)} headers from raw header block "
                    f"into {len(all_cases)} cases"
                )

        # Step 4: 校验并修正断言（用真实响应数据对齐 json_path 与业务码）
        if progress_cb:
            await progress_cb(85, "校验断言路径...")
        probe_map, success_samples = self._collect_probe_context(groups)
        assertion_warnings: List[str] = []
        all_cases = await self._correct_assertions(
            all_cases, base_url, combined_headers,
            probe_map=probe_map, success_samples=success_samples,
            warnings_out=assertion_warnings,
        )
        # 「HTTP 200 + 业务码失败」这类探测结果必须留在用例描述里：
        # 否则用户只看到用例通过，误以为业务码没问题（实际是前置状态未满足）
        warned_count = 0
        for c in all_cases:
            note = c.pop("_biz_warning", None)
            if not note:
                continue
            warned_count += 1
            base_desc = (c.get("description") or "").strip()
            c["description"] = f"{base_desc} 【需人工确认】{note}".strip()
        if warned_count and progress_cb:
            await progress_cb(
                86,
                f"{warned_count} 条用例探测到业务码为失败态，已按成功码生成断言并在描述中标注",
            )

        # Step 4.5: ReAct 自检循环 — 执行正常流用例并让 AI 修正不可行的用例
        if progress_cb:
            await progress_cb(88, "AI 自检修正中...")
        try:
            all_cases = await asyncio.wait_for(
                self._self_correct_loop(all_cases, base_url, combined_headers, progress_cb=progress_cb),
                timeout=60,
            )
        except asyncio.TimeoutError:
            logger.warning("[self_correct] 自检超时（60s），跳过")
        except Exception as e:
            logger.warning(f"[self_correct] 自检异常，跳过: {e}")

        # Step 5: 补全描述
        if progress_cb:
            await progress_cb(95, "补全接口描述...")
        all_cases = await self._fill_descriptions(all_cases)

        if progress_cb:
            await progress_cb(100, f"生成完成，共 {len(all_cases)} 条用例")

        logger.info(f"API case generation done: {len(all_cases)} cases")
        return all_cases

    # ─── 分组提取 ─────────────────────────────────────────────────────────────

    async def _extract_groups(self, content: str) -> List[Dict]:
        if not content.strip():
            return []
        prompt = (
            "分析以下接口文档，严格只从文档中提取真实存在的接口模块分组。\n"
            "输出 JSON 数组，每项包含 name（模块名，必须能在文档中找到对应）和 endpoints（该模块的接口描述）。\n"
            "不要编造任何模块名。如果文档中找不到明确的模块，返回空数组 []。\n"
            "只输出 JSON，不要解释。\n\n"
            f"文档内容：\n{content[:3000]}"
        )
        try:
            # 注入「接口文档 → 模块分组」阶段启用技能的方法论（无技能时为空，行为不变）
            raw = await self._call_api(
                inject_api_methodology(
                    get_system("api_case_gen.yaml", "extract_groups"), "api_scope"),
                prompt,
            )
            data = self._extract_json(raw)
            if isinstance(data, list) and data:
                # ── 校验：模块名必须在文档内容中出现 ──
                content_lower = content.lower()
                valid = []
                for g in data:
                    if not isinstance(g, dict):
                        continue
                    name = g.get("name", "")
                    # 模块名为中文时拆分逐词检查，英文时直接匹配
                    if any(ch >= '\u4e00' and ch <= '\u9fff' for ch in name):
                        # 中文模块名：每个字独立检查是否在文档中出现（容忍少量不在的）
                        chars_in = sum(1 for c in name if c in content)
                        ratio = chars_in / len(name) if name else 0
                        if ratio >= 0.6:
                            valid.append(g)
                        else:
                            logger.warning(f"Dropped hallucinated group: '{name}' (only {ratio:.0%} chars in content)")
                    else:
                        # 英文模块名：直接检查子串
                        if name.lower() in content_lower:
                            valid.append(g)
                        else:
                            logger.warning(f"Dropped hallucinated group: '{name}' (not found in content)")
                if valid:
                    return valid
                logger.warning(f"All {len(data)} groups filtered out as hallucinations, falling back to single group")
            return data[:30] if data else []
        except Exception as e:
            logger.warning(f"Group extraction failed: {e}")
        return []

    # ─── 认证头构建 ───────────────────────────────────────────────────────────

    def _build_auth_headers(self, project: Dict) -> Dict:
        auth_type = project.get("auth_type", "none")
        cfg = project.get("auth_config") or {}
        if auth_type == "bearer":
            token = cfg.get("token", "")
            return {"Authorization": f"Bearer {token}"} if token else {}
        elif auth_type == "api_key" and cfg.get("in") == "header":
            return {cfg.get("key", "X-API-Key"): cfg.get("value", "")}
        elif auth_type == "basic":
            cred = f"{cfg.get('username', '')}:{cfg.get('password', '')}".encode()
            return {"Authorization": "Basic " + base64.b64encode(cred).decode()}
        return {}

    # ─── 接口探测（预探测） ───────────────────────────────────────────────────

    def _extract_probe_candidates(self, group: Dict) -> List[Dict]:
        """从 group 文本中提取可探测的 {path, method, params} 候选。"""
        if "_probe_hint" in group:
            return [group["_probe_hint"]]

        text = str(group.get("endpoints", ""))
        results = []
        patterns = [
            (r'\b(GET|POST|PUT|DELETE|PATCH)\b[\s:]+(/[^\s\n,;`"\']+)', 2),
            (r'(?:接口路径|path)[：:\s]+(/[^\s\n,;`"\']+)', 1),
            (r'"path"\s*:\s*"(/[^"]+)"', 1),
            (r'`(/[^`\s]+)`', 1),
        ]
        seen_paths: set = set()
        for pat, ngroups in patterns:
            for m in re.finditer(pat, text, re.IGNORECASE):
                if ngroups == 2:
                    method = m.group(1).upper()
                    path = m.group(2).split("?")[0].rstrip(".,;")
                else:
                    method = "GET"
                    path = m.group(1).split("?")[0].rstrip(".,;")
                if path not in seen_paths and path.startswith("/"):
                    seen_paths.add(path)
                    results.append({"path": path, "method": method, "params": {}})
            if results:
                break
        return results[:2]

    async def _probe_endpoint(
        self,
        base_url: str,
        path: str,
        method: str,
        params: Dict,
        headers: Dict,
        body: Optional[Dict] = None,
        body_type: str = "json",
    ) -> Optional[Dict]:
        """向目标接口发出真实 HTTP 请求，返回响应摘要。"""
        import httpx
        url = base_url.rstrip("/") + path
        try:
            req_kwargs: dict = {"headers": headers or {}, "params": params or {}}
            if method in ("POST", "PUT", "PATCH") and body is not None:
                # 用 `is not None`：显式配的空对象 body {} 也要真发出去，
                # 否则探测带着 content-type: json 却发空 body，后端报「参数非法」，
                # 断言会被误导成失败态（与执行器 skills/api_executor.py 同口径）。
                # form 接口用 json 发会直接 400，探测就拿到错误页，断言会被误删
                if str(body_type or "json").lower() == "form" and isinstance(body, dict):
                    req_kwargs["data"] = body
                else:
                    req_kwargs["json"] = body
            async with httpx.AsyncClient(verify=False, timeout=10) as client:
                resp = await client.request(method, url, **req_kwargs)
            status = resp.status_code
            try:
                json_body = resp.json()
                json_paths = self._extract_json_paths(json_body)
                logger.info(f"Probe {method} {url} → {status}, {len(json_paths)} json_paths")
                return {"status_code": status, "json": json_body, "json_paths": json_paths}
            except Exception:
                preview = resp.text[:600]
                logger.info(f"Probe {method} {url} → {status}, non-JSON body")
                return {"status_code": status, "text": preview, "json_paths": []}
        except Exception as e:
            logger.info(f"Probe failed {method} {url}: {e}")
            return None

    def _extract_json_paths(
        self, data: Any, prefix: str = "$", max_depth: int = 4, _depth: int = 0
    ) -> List[Dict]:
        """递归提取 JSON 路径和示例值，供断言生成使用。"""
        if _depth >= max_depth:
            return []
        paths = []
        if isinstance(data, dict):
            for k, v in list(data.items())[:20]:
                p = f"{prefix}.{k}"
                if isinstance(v, (dict, list)):
                    paths.append({"path": p, "value": None, "type": type(v).__name__})
                    paths.extend(self._extract_json_paths(v, p, max_depth, _depth + 1))
                else:
                    paths.append({"path": p, "value": v, "type": type(v).__name__})
        elif isinstance(data, list) and data:
            p = f"{prefix}[0]"
            first = data[0]
            if isinstance(first, (dict, list)):
                paths.append({"path": p, "value": None, "type": type(first).__name__})
                paths.extend(self._extract_json_paths(first, p, max_depth, _depth + 1))
            else:
                paths.append({"path": p, "value": first, "type": type(first).__name__})
        return paths[:40]

    async def _probe_groups(
        self,
        base_url: str,
        groups: List[Dict],
        headers: Dict,
        progress_cb: Optional[Callable],
    ) -> None:
        """为每个 group 预探测主接口，结果挂到 group['_probe']。"""
        total = len(groups)
        for i, g in enumerate(groups):
            candidates = self._extract_probe_candidates(g)
            probe = None
            for cand in candidates:
                # 合并项目级 header 和 curl 专用 header
                probe_headers = dict(headers)
                hint_headers = (g.get("_probe_hint") or {}).get("headers", {})
                if hint_headers:
                    probe_headers.update(hint_headers)
                probe = await self._probe_endpoint(
                    base_url, cand["path"], cand["method"],
                    cand.get("params", {}), probe_headers,
                    body=(g.get("_probe_hint") or {}).get("body"),
                )
                if probe:
                    break
            g["_probe"] = probe
            if progress_cb:
                pct = 25 + int((i + 1) / total * 14)
                status_str = str(probe["status_code"]) if probe else "失败"
                await progress_cb(pct, f"探测接口 {i+1}/{total} → HTTP {status_str}")

    # ─── 用例生成 ─────────────────────────────────────────────────────────────

    # 兜底场景列表（AI 分析失败时使用）
    _DEFAULT_SCENES = [
        "正常流-所有参数正确",
        "鉴权失败-passport为空",
        "鉴权失败-token无效",
        "缺少必填参数",
        "边界值-数值参数为0",
        "边界值-数值参数为负数",
    ]

    async def _analyze_scenes(self, group: Dict) -> List[str]:
        """
        根据接口信息让 AI 自主规划测试场景列表。
        prompt 极短，max_tokens=600，只输出场景名 JSON 数组。
        失败时返回默认场景列表。
        """
        name = group.get("name", "API")
        probe_hint = group.get("_probe_hint", {})
        real_params = probe_hint.get("params", {})
        path = probe_hint.get("path", "/")
        method = probe_hint.get("method", "GET")

        # 只传参数 key 列表，不传值（避免 token 过多）
        param_keys = list(real_params.keys()) if real_params else []

        prompt = (
            f"API: {method} {path}, module: {name}, params: {', '.join(param_keys)}\n"
            "List the test scenarios needed for this API as a JSON array of Chinese strings.\n"
            "Cover: normal flow, auth failures, missing required params, invalid types, "
            "boundary values, and pagination/sort/filter when applicable.\n"
            "Decide the number based on the API's real complexity: more params/branches "
            "=> more scenarios, simple read-only query => fewer. "
            "Do not pad with redundant scenarios. Output JSON array only."
        )
        try:
            from tools.llm_client import call_llm
            raw = await call_llm(
                inject_api_methodology(
                    "Output a JSON array of Chinese test scenario names only. No explanation.",
                    "api_scene_planning"),
                prompt,
                max_tokens=900,
                timeout_secs=30,
            )
            scenes = self._extract_json(raw)
            if isinstance(scenes, list) and scenes and all(isinstance(s, str) for s in scenes):
                # 去重，仅保留防御性上限防止 LLM 异常输出过多
                seen: set = set()
                uniq = [s for s in scenes if not (s in seen or seen.add(s))]
                logger.info(f"AI planned {len(uniq)} scenes for '{name}': {uniq}")
                return uniq[:30]
        except Exception as e:
            logger.warning(f"Scene analysis failed for '{name}': {e}")
        return self._DEFAULT_SCENES

    async def _generate_for_group(self, base_url: str, group: Dict, user_intent: dict = None) -> List[Dict]:
        """
        两阶段并行生成：
          1. AI 分析接口功能，自主规划测试场景（快速，~500ms）
          2. 并行为每个场景各生成 1 条用例（4 路并发）
        """
        name = group.get("name", "API")

        # 根据用户意图确定场景列表
        intent = user_intent or {}
        count_hint = intent.get("count")
        scenes_hint = intent.get("scenes")

        if scenes_hint:
            scenes = scenes_hint
            if count_hint and count_hint < len(scenes):
                scenes = scenes[:count_hint]
        elif count_hint:
            scenes = self._DEFAULT_SCENES[:count_hint]
        else:
            # AI 自主分析场景
            scenes = await self._analyze_scenes(group)

        # 并行生成，每个场景独立一次 LLM 调用
        sem = asyncio.Semaphore(4)

        async def gen_one(scenario: str) -> Optional[Dict]:
            async with sem:
                return await self._generate_single_case(base_url, group, scenario)

        results = await asyncio.gather(
            *[gen_one(s) for s in scenes],
            return_exceptions=True,
        )

        cases = [r for r in results if isinstance(r, dict) and r.get("path")]
        if not cases and scenes:
            # ── LLM 全部失败，用模板兜底生成基础用例 ──
            probe = group.get("_probe") or group.get("_probe_hint") or {}
            fallback_path = probe.get("path", "/")
            fallback_method = probe.get("method", "GET")
            fallback_params = probe.get("params", {})
            fallback = {
                "name": f"{name}-正常流",
                "module": name,
                "method": fallback_method,
                "path": fallback_path,
                "params": fallback_params,
                "headers": {},
                "body": None,
                "assertions": [{"type": "status_code", "expected": 200}],
                "description": f"{name}接口正常流测试（AI生成失败，使用模板兜底，请检查大模型配置后重试）",
                "priority": "P1",
                "enabled": True,
            }
            cases = [fallback]
            logger.warning(f"All {len(scenes)} scenes failed for '{name}', using template fallback")
        logger.info(f"Generated {len(cases)}/{len(scenes)} cases for module '{name}'")
        return cases

    async def _generate_single_case(
        self,
        base_url: str,
        group: Dict,
        scenario: str,
    ) -> Optional[Dict]:
        """
        只生成 1 条用例的 LLM 调用。
        prompt 极短（约 300-500 token），reasoner 模型思考约 200 token，
        输出单条 JSON 对象约 150-200 token，max_tokens=800 完全够用。
        """
        name = group.get("name", "API")
        endpoints = group.get("endpoints", group.get("description", ""))
        if isinstance(endpoints, list):
            endpoints = json.dumps(endpoints, ensure_ascii=False)

        # 从 probe_hint 提取真实参数值（URL 输入时有完整参数值）
        probe_hint = group.get("_probe_hint", {})
        real_params = probe_hint.get("params", {})

        # 构建参数描述：有真实值的带上真实值，没有的只列 key
        if real_params:
            # 鉴权类参数识别
            auth_keys = {'token', 'passport', 'access_token', 'edu24ol_token',
                         'authorization', 'auth', 'api_key', 'apikey', 'secret'}
            is_auth_fail = "鉴权" in scenario or "auth" in scenario.lower()

            param_parts = []
            for k, v in real_params.items():
                is_auth = any(ak in k.lower() for ak in auth_keys)
                if is_auth:
                    # 鉴权失败场景：填空；正常流：用真实值
                    val = "" if is_auth_fail else str(v)
                else:
                    val = str(v)
                param_parts.append(f"{k}={val}")
            params_line = ", ".join(param_parts)
        elif "_probe_hint" in group:
            # curl / URL 结构化输入：query 参数以解析结果为准，为空就是真的没有 query。
            # 绝不能走下面的正则兼底——那会把描述里「请求 Headers」段的头名（Origin、__cxy_xxx_ 等）
            # 用 `- (\w+):` 误当成参数，塞进 Query Params 污染请求。
            params_line = ""
        else:
            # 纯文档输入（_extract_groups 出来的），从 endpoints 正则抓参数名
            import re as _re
            endpoints_str = str(endpoints)
            keys = _re.findall(r'- (\w+):', endpoints_str[:500])
            params_line = ", ".join(keys) if keys else endpoints_str[:200]

        path = probe_hint.get("path", "/")
        method = probe_hint.get("method", "GET")

        # 从 probe_hint 提取请求体与业务 headers（curl 输入时存在）
        real_body = probe_hint.get("body")
        real_body_type = probe_hint.get("body_type", "json")
        body_desc = ""
        if real_body is not None:
            body_str = json.dumps(real_body, ensure_ascii=False) if isinstance(real_body, (dict, list)) else str(real_body)
            body_desc = f"Body({real_body_type}): {body_str}"

        hint_headers = probe_hint.get("headers") or {}
        biz_headers = {k: v for k, v in hint_headers.items()
                       if k.lower() not in ('host', 'user-agent', 'accept', 'accept-encoding',
                                             'connection', 'content-length', 'cache-control',
                                             'content-type')}
        headers_desc = "Headers: " + json.dumps(biz_headers, ensure_ascii=False) if biz_headers else ""
        # 回填用头集合：只剔连接级/由 httpx 自管的头，保留 User-Agent / accept / content-type /
        # sec-* / origin / cookie 等「让请求像真浏览器」的头。实测 httpx 带 Chrome UA→200、
        # 用默认 UA=python-httpx→被阿里云 WAF 的 http_bot_simple 判机器人 403，所以 UA 必须带给用例。
        _CONN_LEVEL = ('host', 'connection', 'content-length', 'proxy-connection',
                       'transfer-encoding', 'accept-encoding')
        backfill_headers = {k: v for k, v in hint_headers.items()
                            if k.lower() not in _CONN_LEVEL}

        # ── 将预探测结果注入 prompt，让 LLM 基于真实响应生成断言 ──
        probe = group.get("_probe")
        probe_section = self._build_probe_section(probe) if probe else ""

        prompt_parts = []
        if probe_section:
            prompt_parts.append(probe_section)

        info_lines = [
            f"Generate 1 test case. API: {method} {path}.",
            f"Module: {name}. Base URL: {base_url}.",
            f"Params: {params_line}",
        ]
        if body_desc:
            info_lines.append(body_desc)
        if headers_desc:
            info_lines.append(headers_desc)
        info_lines.append(f"Scenario: {scenario}")
        info_lines.append(
            "Rules: name=中文(接口功能-场景), all params required, "
            "use exact param values above, auth failure params set to empty string, "
            "include the request body for POST/PUT/PATCH requests, "
            "assertions must include the business code field of the unified response "
            "body (e.g. $.code / $.success) because HTTP 200 does not mean business success, "
            "never assert volatile fields (reqId/traceId/timestamp/token) with equals."
        )
        prompt_parts.append("\n".join(info_lines))
        prompt = "\n".join(prompt_parts)
        try:
            # 注入「场景 → 具体用例与断言」阶段启用技能的方法论（api-call-generator 等）
            raw = await self._call_api(
                inject_api_methodology(_get_system_prompt(), "api_case_design"), prompt)
            # 优先解析为单个对象，其次尝试取数组第一条
            case = self._extract_json_obj(raw)
            if not case:
                arr = self._extract_json(raw)
                if isinstance(arr, list) and arr:
                    case = arr[0]
            # ── 容错补全：缺失字段从 probe_hint 自动填充 ──
            if case and isinstance(case, dict):
                if not case.get("path"):
                    case["path"] = probe_hint.get("path", path)
                if not case.get("method"):
                    case["method"] = probe_hint.get("method", method)
                # 始终用 group 名覆盖 module，防止 LLM 编造其它模块
                if name:
                    case["module"] = name
                # name 缺失时按「模块-场景」命名，避免落到 TC00x 编号兜底
                if not case.get("name"):
                    case["name"] = f"{name}-{scenario}"
                if not case.get("body_type") and case.get("body"):
                    case["body_type"] = "json"
                # POST/PUT/PATCH 正常流：LLM 漏掉 body 时回填 curl 真实请求体
                if (method in ("POST", "PUT", "PATCH") and real_body is not None
                        and not case.get("body") and "正常" in scenario):
                    case["body"] = real_body
                    if not case.get("body_type"):
                        case["body_type"] = real_body_type
                # ── 确定性回填真实请求头：不依赖 LLM 复述 ──
                # 浏览器身份头（尤其 User-Agent）所有场景都补：LLM 常把它丢掉，导致 httpx 用默认
                # UA=python-httpx 发出，被 WAF 的 http_bot_simple 判成机器人 403（实测带 Chrome UA 即 200）。
                # 鉴权类头（Cookie / token / authorization）只在非鉴权失败场景补——鉴权失败用例本就
                # 要在缺鉴权信息下验证失败，强行补会让它测不到失败分支。curl 真值覆盖 LLM 截断值。
                _AUTHISH = ('cookie', 'authorization', 'token')
                _is_auth_fail = ("鉴权" in scenario or "auth" in scenario.lower())
                _inject = {k: v for k, v in backfill_headers.items()
                           if not (_is_auth_fail and any(a in k.lower() for a in _AUTHISH))}
                if _inject:
                    case["headers"] = {**(case.get("headers") or {}), **_inject}
                if case.get("path"):
                    return case
            logger.warning(f"Single case parse failed for '{name}/{scenario}', raw[:200]: {raw[:200]}")
        except Exception as e:
            logger.warning(f"Single case gen failed for '{name}/{scenario}': {e}")
        return None

    def _build_probe_section(self, probe: Optional[Dict]) -> str:
        """将预探测结果格式化为 prompt 上下文段落。"""
        if not probe:
            return ""
        status = probe.get("status_code", "?")
        json_paths = probe.get("json_paths") or []
        json_body = probe.get("json")

        if not json_paths and not json_body:
            if probe.get("text"):
                return (
                    f"\n\n【真实接口响应预览（HTTP {status}）】\n"
                    f"{probe['text'][:400]}\n"
                )
            return ""

        path_lines = []
        for p in json_paths[:10]:
            val = p.get("value")
            if val is None:
                path_lines.append(f'  {p["path"]}')
            else:
                path_lines.append(f'  {p["path"]} = {repr(val)}')

        body_preview = ""  # 不再包含完整响应体，避免 reasoner 模型思考量爆炸

        # 探测响应自己就是业务失败态时必须说清楚：否则下面那句
        # “expected 必须与真实响应完全一致”会逼着模型把 502 写成正常流预期。
        caveat = ""
        code_path = _find_biz_code_path(json_body)
        if code_path:
            val = _json_path_get(json_body, code_path, None)
            kind = _classify_biz_code(val, json_body)
            if kind == "failure":
                caveat = (
                    f"\n【重要】上述响应只是接口当前返回的真实结果，其业务码 {code_path}={val!r} 是失败态，"
                    f"说明探测用的参数/前置状态并未走通业务（例如取消点赞前未点赞）。"
                    f"正常流用例请断言业务成功码（未知则用 0），绝不要把 {val!r} 写成正常流预期；"
                    f"msg/message 等提示语同理，不要把失败措辞（如 Invalid Parameter）写成正常流 equals 预期；"
                    f"只有验证该失败分支的用例才可以断言 {val!r}。\n"
                )
            elif kind == "unknown":
                caveat = (
                    f"\n【注意】业务码 {code_path}={val!r} 的成功/失败语义无法判定，"
                    f"正常流用例仍必须断言该字段。\n"
                )

        return (
            f"\n\n【真实接口响应（HTTP {status}）】\n"
            f"响应 JSON 字段路径及示例值：\n"
            + "\n".join(path_lines)
            + caveat
            + body_preview
            + "\n\n断言要求：\n"
            "- 正常流用例的 assertions 必须包含至少2条 json_path 断言\n"
            "- json_path 的 path 字段必须从上方列出的真实字段路径中选取\n"
            "- json_path 的 expected 值必须与上方真实响应中的对应值完全一致\n"
            "- 对关键业务字段（如 code、status、success 等）必须断言\n"
            "- 必须断言统一响应体的业务码字段（如 $.code）：HTTP 200 不代表业务成功\n"
            "- msg/message 等提示语字段：正常流禁止把失败措辞（如 Invalid Parameter）写成 equals 预期\n"
            "- reqId / traceId / timestamp / token 等每次请求都变的字段禁止做 equals 断言\n"
        )

    # 只有「整行以命令 / curl 选项 / JSON / 请求头字段」形态开头时才算技术行并排除。
    # 关键纠偏：绝不能因为一行里「含有」http:// 或引号就整行丢弃——用户常把接口 URL 写在
    # 自然语言要求句里（如「接口 https://.../test 只生成一条正向用例」），旧的真值式过滤会把
    # 条数指令连带丢掉 → user_intent 为空 → 回落到 _analyze_scenes 的 AI 全套场景（正是这次
    # 「说了只生成一条却出 5 条」的根因）。改成只按「行首形态」判定技术行。
    _TECH_LINE_PREFIX = re.compile(
        r'''^(?:curl\b'''
        r'''|-H\b|-b\b|-X\b|-d\b|--(?:data|header|cookie|request|url)\b'''
        r'''|[\{\}\[\]]|\$\S|["']'''
        r'''|[A-Za-z_][A-Za-z0-9_\-]{1,}\s*:)''',
        re.IGNORECASE,
    )

    def _split_instruction(self, text: str) -> str:
        """从混合输入里剥离出「生成要求」句（条数 / 场景范围），供 _parse_user_intent 使用。

        只保留同时命中「生成 / 限制动词 + 用例·case·场景·条」的行；仅当整行以命令 / curl 选项 /
        JSON / 请求头字段形态开头时才当技术行排除（含 URL 的自然语言要求句仍保留）。这样既能把
        接口文档 / curl 自身内容（天然带「鉴权 / 异常 / 错误」等词）挡在外面，又不会误删写在同一
        句里的条数指令。无要求行时返回空串，调用方据此保持默认全量生成（零行为变化）。
        """
        if not text:
            return ""
        import re
        req_pat = re.compile(
            r'(?:生成|只要|只做|只出|只写|创建|产出|需要|想要|生产)'
            r'[^。;\n]{0,20}?(?:用例|case|场景|接口|条)',
            re.IGNORECASE,
        )
        neg_pat = re.compile(
            r'(?:不要|不用|不需|排除|去掉|别生成|别做)[^。;\n]{0,12}?(?:用例|场景|鉴权|异常|边界|负向)',
            re.IGNORECASE,
        )
        kept = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if self._TECH_LINE_PREFIX.match(line):
                continue
            if req_pat.search(line) or neg_pat.search(line):
                kept.append(line)
        return "\n".join(kept)

    def _parse_user_intent(self, description: str) -> dict:
        """从用户自然语言描述里解析生成意图。
        返回 {"count": int|None, "scenes": list|None}
        例：
          "生成一条正向用例" → {"count": 1, "scenes": ["正常流用例"]}
          "生成3条用例"      → {"count": 3, "scenes": None}
          "只要正向和边界值" → {"count": None, "scenes": ["正常流用例", "边界值用例"]}
          "生成完整用例"     → {}
        """
        import re
        result = {}

        # ── 解析数量 ──────────────────────────────────────────────────────────
        CN_NUM = {"一": 1, "两": 2, "三": 3, "四": 4, "五": 5,
                  "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
        # 匹配 "生成X条" / "只要X条" / "X条用例"
        m = re.search(r'(\d+|[一两三四五六七八九十])\s*条', description)
        if m:
            raw = m.group(1)
            result["count"] = int(raw) if raw.isdigit() else CN_NUM.get(raw, 1)

        # ── 解析场景 ──────────────────────────────────────────────────────────
        # 注意：正常流标签必须显式含「正常」二字——下游 _correct_group/_correct_assertions
        # 与 POST body 回填都用正则「正常|normal|happy|success」判定正常流，标签对不上会把
        # 正向用例误判成异常流，导致 json_path 断言整段被丢弃（历史上「正向流用例」即此坑）。
        scene_map = {
            # 正向/正常流
            "正向": "正常流用例",
            "正常": "正常流用例",
            "正常流": "正常流用例",
            "主流程": "正常流用例",
            "happy path": "正常流用例",
            # 异常/负向
            "异常": "异常场景用例",
            "负向": "异常场景用例",
            "错误": "异常场景用例",
            "失败": "异常场景用例",
            # 边界值
            "边界": "边界值用例",
            "边界值": "边界值用例",
            # 鉴权
            "鉴权": "鉴权场景用例",
            "权限": "鉴权场景用例",
            "认证": "鉴权场景用例",
        }
        matched_scenes = []
        seen = set()
        for kw, label in scene_map.items():
            if kw.lower() in description.lower() and label not in seen:
                matched_scenes.append(label)
                seen.add(label)

        if matched_scenes:
            result["scenes"] = matched_scenes

        return result

    # ─── 断言校验与修正 ───────────────────────────────────────────────────────

    def _jsonpath_get_safe(self, data: Any, path: str) -> Any:
        """执行 JSONPath 查询，找不到返回 _MISSING（区分 None 值）。"""
        try:
            parts = path.lstrip("$").lstrip(".").split(".")
            cur = data
            for part in parts:
                if not part:
                    continue
                if "[" in part:
                    key, idx_str = part.split("[", 1)
                    idx = int(idx_str.rstrip("]"))
                    if key:
                        cur = cur[key]
                    cur = cur[idx]
                else:
                    cur = cur[part]
            return cur
        except (KeyError, TypeError, IndexError, ValueError):
            return _MISSING

    async def _correct_assertions(
        self,
        cases: List[Dict],
        base_url: str,
        headers: Dict,
        probe_map: Optional[Dict] = None,
        success_samples: Optional[List[Any]] = None,
        warnings_out: Optional[List[str]] = None,
    ) -> List[Dict]:
        """
        校验并修正每条用例的断言：
        - 对正常流用例：用真实响应重新校验 json_path 断言，删除无效路径，补全缺失的关键字段断言
        - 对异常流用例：保留 status_code / response_time 与统一响应体字段，移除深层 json_path
        - 无论正常流还是异常流：只要响应体有业务码字段就必须断言（HTTP 200 不代表业务成功）

        probe_map: Step2 预探测结果 {(method, path): probe}，优先复用，避免二次探测拿到不一样的响应。
        """
        # 按 (method, path) 分组
        path_map: Dict[tuple, List[Dict]] = {}
        for c in cases:
            key = (c.get("method", "GET").upper(), c.get("path", "/"))
            path_map.setdefault(key, []).append(c)

        sem = asyncio.Semaphore(3)
        probe_map = probe_map or {}

        async def correct_one(method_path, group_cases):
            method, path = method_path
            async with sem:
                await self._correct_group(
                    base_url, method, path, group_cases, headers,
                    cached_probe=probe_map.get((method, path)),
                    success_samples=success_samples,
                    warnings_out=warnings_out,
                )

        await asyncio.gather(*[
            correct_one(mp, gc) for mp, gc in path_map.items()
        ], return_exceptions=True)

        return cases

    async def _correct_group(
        self,
        base_url: str,
        method: str,
        path: str,
        group_cases: List[Dict],
        headers: Dict,
        cached_probe: Optional[Dict] = None,
        success_samples: Optional[List[Any]] = None,
        warnings_out: Optional[List[str]] = None,
    ) -> None:
        """对单个 (method, path) 下的所有用例修正断言。"""
        # 找正常流用例（用它的 params/body 来探测真实响应）
        normal_case = next(
            (c for c in group_cases
             if re.search(r'正常|normal|happy|success', c.get("scenario", ""), re.IGNORECASE)),
            group_cases[0],
        )

        # 探测请求头必须与执行器一致：项目头 + 用例头（用例头优先）。
        # 之前只带项目头，需要 Cookie 或被 WAF 保护的接口会被拦成错误页，
        # 于是把 LLM 依据 Step2 探测写对的 json_path 断言整段删掉，用例只剩状态码。
        probe_headers = {**headers, **(normal_case.get("headers") or {})}
        probe = cached_probe if (cached_probe and cached_probe.get("json")) else None
        if probe is None:
            probe = await self._probe_endpoint(
                base_url, path, method,
                normal_case.get("params") or {},
                probe_headers,
                normal_case.get("body") if method in ("POST", "PUT", "PATCH") else None,
                body_type=normal_case.get("body_type") or "json",
            )

        if not probe or not probe.get("json"):
            # 探测不可用：包装字段降级为 exists，深层字段丢弃
            for c in group_cases:
                c["assertions"] = degrade_assertions_without_probe(c.get("assertions") or [])
            logger.info(f"Probe failed for {method} {path}, json_path assertions degraded to exists")
            return

        real_json = probe["json"]
        real_status = probe["status_code"]
        json_paths = probe.get("json_paths", [])

        # 只在 2xx 时用真实状态码更新正常流
        is_success = 200 <= real_status < 300

        for case in group_cases:
            scenario = case.get("scenario", "")
            is_normal = bool(re.search(r'正常|normal|happy|success', scenario, re.IGNORECASE))

            new_assertions: List[Dict] = []
            has_valid_jsonpath = False

            for a in (case.get("assertions") or []):
                atype = a.get("type")

                if atype == "status_code":
                    if is_normal and is_success:
                        new_assertions.append({"type": "status_code", "expected": real_status})
                    else:
                        new_assertions.append(a)

                elif atype == "response_time":
                    new_assertions.append(a)

                elif atype == "json_path":
                    if not is_normal:
                        # 异常流：仅保留统一响应体的包装字段（业务码/提示语）断言
                        leaf = _leaf_key(a.get("path", "")).lower()
                        if (leaf in _BIZ_CODE_KEYS or leaf in _BIZ_FLAG_KEYS
                                or leaf in _BIZ_MSG_KEYS):
                            new_assertions.append(a)
                        continue
                    # 校验路径是否在真实响应中存在
                    actual = self._jsonpath_get_safe(real_json, a["path"])
                    if actual is _MISSING:
                        logger.info(
                            f"  Drop invalid json_path '{a['path']}' "
                            f"for {method} {path} (not in real response)"
                        )
                        continue
                    # 易变字段（reqId/timestamp/token）不能固化成 equals 固定值，
                    # 否则下次执行必失败，产生与缺陷无关的噪声
                    if _is_volatile_path(a["path"]):
                        new_assertions.append({
                            "type": "json_path",
                            "path": a["path"],
                            "expected": None,
                            "match_type": "exists",
                        })
                        has_valid_jsonpath = True
                        continue
                    # 路径有效：用真实值覆盖 expected
                    new_assertions.append({
                        "type": "json_path",
                        "path": a["path"],
                        "expected": actual,
                        "match_type": "equals",
                    })
                    has_valid_jsonpath = True

            # 正常流且没有有效 json_path → 从真实响应自动补全
            if is_normal and not has_valid_jsonpath and json_paths:
                added = 0
                for jp in stable_json_paths(json_paths, limit=3):
                    val = jp.get("value")
                    # 只取叶子节点（非 dict/list）且值不为 None
                    if val is None or isinstance(val, (dict, list)):
                        continue
                    new_assertions.append({
                        "type": "json_path",
                        "path": jp["path"],
                        "expected": val,
                        "match_type": "equals",
                    })
                    added += 1
                    if added >= 3:
                        break
                if added:
                    logger.info(
                        f"  Auto-added {added} json_path assertions "
                        f"for {method} {path} from real response"
                    )

            case["assertions"] = new_assertions

            # 业务码兜底校验：LLM 漏写、或探测本身就是业务失败态，都在这里纠正
            enforce_biz_code_assertion(
                case, real_json, is_normal, success_samples, warnings_out)

    def _collect_probe_context(self, groups: List[Dict]) -> tuple:
        """把 Step2 预探测结果按 (method, path) 索引，供断言修正复用；
        同时收集探测样本里语义为成功的业务码，作为正常流预期的判定依据。"""
        probe_map: Dict[tuple, Dict] = {}
        success_samples: List[Any] = []
        for g in groups:
            probe = g.get("_probe")
            if not probe:
                continue
            hint = g.get("_probe_hint") or {}
            keys = []
            if hint.get("path"):
                keys.append(((hint.get("method") or "GET").upper(), hint["path"]))
            else:
                # 文档输入没有 probe_hint，路径要从探测候选里取
                for cand in self._extract_probe_candidates(g):
                    keys.append((cand["method"].upper(), cand["path"]))
            for method, raw_path in keys:
                norm = (raw_path or "/").split("?")[0].rstrip("/") or "/"
                probe_map.setdefault((method, norm), probe)
            cp = _find_biz_code_path(probe.get("json"))
            if cp:
                val = _json_path_get(probe.get("json"), cp, None)
                if _classify_biz_code(val) == "success" and val not in success_samples:
                    success_samples.append(val)
        return probe_map, success_samples

    # ─── ReAct 自检循环 ───────────────────────────────────────────────────────

    async def _self_correct_loop(
        self,
        cases: List[Dict],
        base_url: str,
        headers: Dict,
        max_rounds: int = 2,
        progress_cb: Optional[Callable] = None,
    ) -> List[Dict]:
        """
        ReAct 自检：对正常流用例执行一次真实请求，
        若结果与预期偏差明显，调用 AI 修正用例参数 / body / 断言。

        最多执行 max_rounds 轮，每轮只处理仍有问题的用例。
        无法联通的接口（网络错误）跳过，不计入失败。

        修正维度：
          - 请求 body 字段名 / 类型错误（AI 基于响应修正）
          - 状态码预期错误（如生成了 200 但实际返回 422 参数校验失败）
          - 无效的 json_path 断言（断言路径在响应中不存在）
        """
        import httpx

        # 只处理正常流用例（scenario 含正常/normal/happy/success）
        normal_cases = [
            c for c in cases
            if re.search(r'正常|normal|happy|success', c.get("scenario", ""), re.IGNORECASE)
        ]
        if not normal_cases:
            # 没有明确标注正常流的，取每个 path 第一条用例
            seen: set = set()
            for c in cases:
                key = (c.get("method", "GET"), c.get("path", "/"))
                if key not in seen:
                    seen.add(key)
                    normal_cases.append(c)

        # 限制：最多 self-correct 10 条，避免超时
        normal_cases = normal_cases[:10]

        problem_cases = normal_cases
        for round_idx in range(max_rounds):
            if not problem_cases:
                break

            sem = asyncio.Semaphore(3)
            fixed_count = [0]

            async def verify_and_fix(case: Dict) -> Dict:
                async with sem:
                    return await self._verify_one_case(case, base_url, headers, fixed_count)

            results = await asyncio.gather(
                *[verify_and_fix(c) for c in problem_cases],
                return_exceptions=True,
            )

            # 收集仍有问题的用例进入下一轮
            next_problem = []
            for r in results:
                if isinstance(r, dict) and r.get("_self_correct_failed"):
                    next_problem.append(r)

            logger.info(
                f"[self_correct] round {round_idx + 1}: "
                f"checked {len(problem_cases)}, fixed {fixed_count[0]}, "
                f"still problematic {len(next_problem)}"
            )
            problem_cases = next_problem

        # 清理内部标记
        for c in cases:
            c.pop("_self_correct_failed", None)

        return cases

    async def _verify_one_case(
        self,
        case: Dict,
        base_url: str,
        headers: Dict,
        fixed_count: List[int],
    ) -> Dict:
        """
        执行单条用例的真实请求，若结果异常则调用 AI 修正。
        返回修正后的 case（若无法修正则打上 _self_correct_failed 标记）。
        """
        import httpx
        method = case.get("method", "GET").upper()
        path = case.get("path", "/")
        url = base_url.rstrip("/") + path

        req_headers = {**headers, **(case.get("headers") or {})}
        params = case.get("params") or {}
        body = case.get("body") if method in ("POST", "PUT", "PATCH") else None

        try:
            async with httpx.AsyncClient(verify=False, timeout=15) as client:
                resp = await client.request(
                    method, url,
                    headers=req_headers,
                    params=params,
                    json=body if body is not None else None,
                )
            actual_status = resp.status_code
            try:
                actual_body = resp.json()
            except Exception:
                actual_body = resp.text[:500]

        except Exception as e:
            # 网络错误：跳过，不算失败
            logger.info(f"[self_correct] skip {method} {path}: {e}")
            return case

        # 判断是否需要修正
        expected_status = next(
            (a["expected"] for a in (case.get("assertions") or [])
             if a.get("type") == "status_code"),
            200,
        )
        status_ok = (actual_status == expected_status)

        # 响应 4xx 且预期 2xx：明显有问题，需修正
        needs_fix = (not status_ok and actual_status >= 400 and expected_status < 300)

        # ── json_path 断言路径存在性检查 ──
        json_path_issues = False
        if not needs_fix and isinstance(actual_body, dict):
            for a in (case.get("assertions") or []):
                if a.get("type") != "json_path":
                    continue
                jp = a["path"]
                # 检查路径是否在真实响应中存在
                val = self._jsonpath_get_safe(actual_body, jp)
                if val is _MISSING:
                    logger.info(
                        f"[self_correct] json_path '{jp}' missing in response "
                        f"for {method} {path}"
                    )
                    json_path_issues = True
                    break  # 至少有一个路径不匹配就需要修正

        needs_fix = needs_fix or json_path_issues

        # ── 业务码检查：HTTP 2xx 不代表业务成功（统一响应体的 code 才是真相）──
        # 典型场景：取消点赞前未点赞 → {"code":502,"msg":"你还没有点赞呢"} + HTTP 200。
        # 触发修正只为了改请求参数（如把 action 改成满足前置状态的值），
        # 不允许把断言预期改成失败值（见 _preserve_biz_code_assertion）。
        if isinstance(actual_body, dict):
            code_path = _find_biz_code_path(actual_body)
            if code_path:
                biz_val = _json_path_get(actual_body, code_path, None)
                if _classify_biz_code(biz_val, actual_body) == "failure":
                    biz_fail_msg = (actual_body.get("msg") or actual_body.get("message") or "")
                    logger.info(
                        f"[self_correct] 业务码 {code_path}={biz_val!r} 为失败态 "
                        f"({biz_fail_msg}) for {method} {path}"
                    )
                    needs_fix = True

        if not needs_fix:
            # 状态码 + json_path + 业务码都符合预期，不需要修正
            return case

        # ── 调用 AI 修正 ──────────────────────────────────────────────────────
        fix_prompt = (
            f"以下接口用例执行后返回了非预期结果，请修正用例，使其能成功请求并通过断言。\n\n"
            f"接口信息：\n"
            f"  方法: {method}\n"
            f"  路径: {path}\n"
            f"  完整URL: {url}\n\n"
            f"原用例（JSON）：\n{json.dumps(case, ensure_ascii=False, indent=2)}\n\n"
            f"真实响应：\n"
            f"  状态码: {actual_status}\n"
            f"  响应体: {json.dumps(actual_body, ensure_ascii=False)[:800] if isinstance(actual_body, (dict, list)) else str(actual_body)[:800]}\n\n"
            f"请分析原因并输出修正后的完整用例 JSON（只输出 JSON，不要解释）。\n"
            f"修正规则：\n"
            f"1. 若响应体包含字段说明，据此修正 body / params 的字段名和类型\n"
            f"2. 若真实接口返回 {actual_status} 是正常行为（如登录接口未提供 token 返回 401），"
            f"则修改 assertions 中的 status_code expected 为 {actual_status}\n"
            f"3. 保持用例其他字段不变\n"
            f"4. 若 HTTP 是 2xx 但响应体业务码（code/errCode 等）是失败态，"
            f"说明请求参数或前置状态不满足（例如取消点赞前必须先点赞）："
            f"请据此修正 body / params，而不是修改断言去迁就失败结果\n"
            f"5. 禁止把业务码断言的 expected 改成失败值；msg/message 等提示语字段同理，"
            f"禁止把 Invalid Parameter 之类失败措辞固化成正常流 equals 预期"
        )

        before_assertions = dict(case)
        try:
            system = "你是接口测试专家。请根据接口真实响应修正测试用例，只输出 JSON，不要任何解释。"
            raw = await self._call_api(
                inject_api_methodology(system, "api_case_design"), fix_prompt)
            fixed = self._extract_json_obj(raw)
            if fixed and isinstance(fixed, dict) and fixed.get("path"):
                # 用修正后的用例覆盖原用例（原地修改）
                case.update(fixed)
                # AI 只该改请求，不该把业务码预期改成探测到的失败值（那等于把缺陷判成通过）
                self._preserve_biz_code_assertion(case, before_assertions)
                # msg 层同口径：AI 把失败措辞写成正常流 equals 预期时同样纠偏
                if re.search(r'正常|normal|happy|success', case.get("scenario", ""), re.IGNORECASE):
                    _sanitize_biz_msg_assertions(case, actual_body, True)
                fixed_count[0] += 1
                logger.info(f"[self_correct] fixed {method} {path}: {actual_status} → expected updated")
                return case
        except Exception as e:
            logger.warning(f"[self_correct] AI fix failed for {method} {path}: {e}")

        # AI 修正失败，标记留到下一轮
        case["_self_correct_failed"] = True
        return case

    @staticmethod
    def _preserve_biz_code_assertion(case: Dict, before: Dict) -> None:
        """修正轮里把正常流的业务码预期还原为修正前的成功码。

        探测/执行拿到的是失败态时，LLM 几乎总会把 expected 改成那个失败值来
        “让用例通过”，这会直接把业务缺陷固化成回归基线。请求参数可以让 AI 改，
        业务码预期不行。
        """
        old_ok = next(
            (a for a in (before.get("assertions") or [])
             if isinstance(a, dict) and a.get("type") == "json_path"
             and _classify_biz_code(a.get("expected")) == "success"),
            None,
        )
        if not old_ok:
            return
        for a in (case.get("assertions") or []):
            if not isinstance(a, dict) or a.get("type") != "json_path":
                continue
            if a.get("path") != old_ok.get("path"):
                continue
            if _classify_biz_code(a.get("expected")) != "failure":
                return
            a["expected"] = old_ok.get("expected")
            a["match_type"] = old_ok.get("match_type", "equals")
            logger.info(
                f"[self_correct] 保留业务码预期 {old_ok['path']}={old_ok.get('expected')!r}，"
                f"不采用 AI 改成的失败值"
            )
            return

    # ─── LLM 调用 ─────────────────────────────────────────────────────────────

    async def _call_api(self, system_prompt: str, user_prompt: str) -> str:
        from tools.llm_client import call_llm
        # max_tokens=2048：reasoner 思考约 500 token，输出约 500 token，JSON mode 更稳定
        text = await call_llm(
            system_prompt, user_prompt,
            max_tokens=2048, timeout_secs=60,
            response_format={"type": "json_object"},
        )
        logger.info(f"API response received, len={len(text)}")
        return text

    # ─── JSON 解析 ────────────────────────────────────────────────────────────

    def _extract_json(self, text: str):
        text = text.strip()
        try:
            return json.loads(text)
        except Exception:
            pass
        m = re.search(r'```(?:json)?\s*([\s\S]*?)```', text)
        if m:
            try:
                return json.loads(m.group(1).strip())
            except Exception:
                pass
        m = re.search(r'(\[[\s\S]*\])', text)
        if m:
            try:
                return json.loads(m.group(1))
            except Exception:
                pass
        return []

    def _extract_json_obj(self, text: str) -> dict:
        text = text.strip()
        try:
            r = json.loads(text)
            if isinstance(r, dict):
                return r
        except Exception:
            pass
        m = re.search(r'```(?:json)?\s*([\s\S]*?)```', text)
        if m:
            try:
                r = json.loads(m.group(1).strip())
                if isinstance(r, dict):
                    return r
            except Exception:
                pass
        m = re.search(r'(\{[\s\S]*\})', text)
        if m:
            try:
                r = json.loads(m.group(1))
                if isinstance(r, dict):
                    return r
            except Exception:
                pass
        return {}

    # ─── 描述补全 ─────────────────────────────────────────────────────────────

    def _infer_description(self, path: str, method: str = "GET") -> str:
        verb_map = {"GET": "查询", "POST": "创建", "PUT": "更新", "DELETE": "删除", "PATCH": "修改"}
        verb = verb_map.get(method.upper(), "操作")
        parts = [p for p in path.strip("/").split("/") if p and not p.startswith("{")]
        noun = parts[-1].replace("-", "").replace("_", "") if parts else "资源"
        return f"{noun}{verb}接口"

    async def _fill_descriptions(self, cases: List[Dict]) -> List[Dict]:
        # 只补接口功能描述、不产出用例，故有意不注入技能方法论（避免稀释提示词）
        path_map: dict = {}
        for c in cases:
            p = c.get("path", "/")
            path_map.setdefault(p, []).append(c)

        missing_paths = []
        for path, cs in path_map.items():
            existing = next(
                (c["description"] for c in cs if c.get("description", "").strip()), ""
            )
            if existing:
                for c in cs:
                    c["description"] = existing
            else:
                missing_paths.append((path, cs[0].get("method", "GET")))

        if not missing_paths:
            return cases

        logger.info(f"Filling descriptions for {len(missing_paths)} paths via AI")
        paths_text = "\n".join(f"- {p}" for p, _ in missing_paths)
        prompt = (
            "为以下 API 路径各生成一句简洁的中文接口功能描述（10字以内），"
            "严格只输出一个 JSON 对象，key 为路径字符串，value 为描述字符串，不要任何其他内容。\n\n"
            f"路径列表：\n{paths_text}"
        )
        try:
            raw = await self._call_api(get_system("api_case_gen.yaml", "fill_descriptions"), prompt)
            desc_map = self._extract_json_obj(raw)
            logger.info(f"AI description map: {desc_map}")
            for path, cs in path_map.items():
                desc = desc_map.get(path, "").strip()
                if not desc:
                    for k, v in desc_map.items():
                        if k in path or path.endswith(k):
                            desc = v.strip()
                            break
                if desc:
                    for c in cs:
                        c["description"] = desc
                else:
                    fallback = self._infer_description(path, cs[0].get("method", "GET"))
                    for c in cs:
                        c["description"] = fallback
        except Exception as e:
            logger.warning(f"AI description fill failed: {e}, using fallback inference")
            for path, method in missing_paths:
                fallback = self._infer_description(path, method)
                for c in path_map[path]:
                    c["description"] = fallback

        return cases


api_case_generator = ApiCaseGenerator()


# ─────────────────────────────────────────────────────────────────────────────
# 代码分析器（单独类，不依赖项目配置）
# ─────────────────────────────────────────────────────────────────────────────

LANG_HINTS = {
    "java":   "Java (Spring Boot / Spring MVC)",
    "python": "Python (FastAPI / Flask / Django)",
    "go":     "Go (Gin / Echo / net/http)",
    "node":   "Node.js (Express / Koa / NestJS)",
    "php":    "PHP (Laravel / ThinkPHP)",
    "other":  "其他语言",
}


class ApiCodeAnalyzer:
    """
    方案二核心：从接口实现代码生成用例 / 与需求文档对比找差异。
    """

    async def _call_llm(self, system_prompt: str, prompt: str, timeout: int = 120) -> str:
        from tools.llm_client import call_llm
        raw = await call_llm(system_prompt, prompt, max_tokens=8192, timeout_secs=timeout)
        raw = raw.strip()
        if "```json" in raw:
            raw = raw.split("```json", 1)[1].split("```", 1)[0].strip()
        elif "```" in raw:
            raw = raw.split("```", 1)[1].split("```", 1)[0].strip()
        return raw

    # ── 方法一：从接口代码直接生成测试用例 ─────────────────────────────────────
    async def generate_from_code(
        self,
        code: str,
        lang: str = "python",
        base_url: str = "",
        progress_cb=None,
    ) -> List[Dict[str, Any]]:
        """
        解析接口实现代码，识别入参/边界条件/异常路径，生成覆盖这些场景的测试用例。
        返回与 generate_cases() 相同格式，可直接写入 ApiCase 表。
        """
        lang_hint = LANG_HINTS.get(lang, lang)

        async def _p(pct, stage):
            if progress_cb:
                try:
                    await progress_cb(pct, stage)
                except Exception:
                    pass

        await _p(10, "正在解析接口代码结构...")

        system_prompt = inject_api_methodology(
            get_system("code_analyze.yaml", "generate_from_code"), "api_case_design")

        prompt = f"""以下是一段 {lang_hint} 接口实现代码，请仔细分析：

1. 所有接口路径（path）、请求方法（method）
2. 入参类型、必填/选填、取值范围、格式约束
3. 内部的条件分支（if/else/switch/try-catch）覆盖的场景
4. 边界值：最大值/最小值/空值/null/特殊字符等
5. 异常路径：参数校验失败、业务异常、未授权等的返回格式和错误码

然后生成测试用例，覆盖以下场景（按优先级排列）：
- P0：正常主流程（必须有，且参数填写真实合理的示例值）
- P1：参数校验失败（每种校验各一条）
- P1：业务异常场景（从代码逻辑推断）
- P2：边界值（最大值/最小值/空值）

```code
{code[:6000]}
```

输出严格的 JSON 数组，每条用例结构如下：
[
  {{
    "name": "用例名称（如：创建订单-正常流程）",
    "module": "从代码推断的模块名",
    "method": "GET|POST|PUT|DELETE|PATCH",
    "path": "/接口路径（含路径参数如 /users/{{id}}）",
    "params": {{}},
    "body": {{}},
    "assertions": [
      {{"type": "status_code", "expected": 200}},
      {{"type": "json_path", "path": "$.code", "expected": 0}}
    ],
    "priority": "P0",
    "description": "该接口的功能简介（一句话）",
    "scenario": "正常流|参数校验|业务异常|边界值",
    "_code_insight": "从代码中识别到的关键测试依据（如：第23行校验 quantity>0）"
  }}
]

Base URL（如有）：{base_url or '（未提供，path 请使用相对路径）'}"""

        await _p(30, "AI 正在分析代码逻辑和边界条件...")

        try:
            raw = await self._call_llm(system_prompt, prompt, timeout=120)
            cases = json.loads(raw)
            if not isinstance(cases, list):
                cases = []
        except (json.JSONDecodeError, Exception) as e:
            logger.error(f"代码生成用例失败: {e}")
            cases = []

        # 统一字段默认值
        for i, c in enumerate(cases):
            c.setdefault("module", "代码分析")
            c.setdefault("method", "POST")
            c.setdefault("path", "/")
            c.setdefault("scenario", "正常流")
            if not c.get("name"):
                module = c.get("module") or "代码分析"
                scenario = c.get("scenario") or ""
                c["name"] = f"{module}-{scenario}" if scenario else f"{module}-用例{i+1}"
            c.setdefault("params", {})
            c.setdefault("body", None)
            c.setdefault("headers", {})
            c.setdefault("assertions", [{"type": "status_code", "expected": 200}])
            c.setdefault("priority", "P1")
            c.setdefault("description", "")
            c.setdefault("enabled", True)

        await _p(100, f"代码分析完成，生成 {len(cases)} 条用例")
        logger.info(f"从代码生成用例: {len(cases)} 条")
        return cases

    # ── 方法二：需求文档 vs 代码 差异对比分析 ───────────────────────────────────
    async def analyze_vs_requirement(
        self,
        requirement: str,
        code: str,
        lang: str = "python",
        progress_cb=None,
    ) -> Dict[str, Any]:
        """
        对比需求文档和接口代码实现，识别偏差，返回结构化分析报告。

        返回格式：
        {
            "risk_level": "high|medium|low",
            "summary": "整体评估一句话",
            "items": [
                {
                    "type": "missing|mismatch|extra|risk",
                    "severity": "high|medium|low",
                    "title": "问题标题",
                    "requirement": "需求文档原文或描述",
                    "code_behavior": "代码实际行为",
                    "suggestion": "建议的修复方向",
                    "test_focus": "针对此偏差应测试什么"
                }
            ],
            "auto_cases": [...]   # 针对差异项自动生成的测试用例
        }
        """
        lang_hint = LANG_HINTS.get(lang, lang)

        async def _p(pct, stage):
            if progress_cb:
                try:
                    await progress_cb(pct, stage)
                except Exception:
                    pass

        await _p(10, "正在解析需求文档...")
        await _p(20, "正在解析接口代码...")
        await _p(35, "AI 正在对比需求与实现...")

        system_prompt = get_system("code_analyze.yaml", "analyze_vs_requirement")

        prompt = f"""请对比以下需求文档和接口实现代码，识别所有偏差和风险。

【需求文档】
---
{requirement[:4000]}
---

【接口实现代码（{lang_hint}）】
---
{code[:4000]}
---

## 分析维度

逐条检查以下四类问题：

1. **missing（需求有，代码没有实现）**
   - 需求描述的功能点在代码中完全缺失
   - 需求要求的参数校验在代码中没有
   - 需求要求的错误码/返回格式代码未实现

2. **mismatch（需求和代码行为不一致）**
   - 数值范围不同（如需求说≤999，代码写的≤100）
   - 返回格式不同（需求说返回 error_code，代码返回 message）
   - 状态码不同（需求说失败返回400，代码返回200带错误信息）

3. **extra（代码有，需求未提及的隐式限制）**
   - 代码中有需求未说明的频率限制、权限控制、黑名单等
   - 对测试有影响，需要专门覆盖

4. **risk（代码本身的潜在问题）**
   - 缺少参数 null 校验
   - 并发场景下可能的竞态条件
   - 大数值/特殊字符未做防护

## 输出格式

输出纯 JSON，格式如下：
{{
  "risk_level": "high|medium|low",
  "summary": "整体评估，一句话概括主要问题",
  "items": [
    {{
      "type": "missing|mismatch|extra|risk",
      "severity": "high|medium|low",
      "title": "问题的简短标题（15字以内）",
      "requirement": "需求文档的相关原文或描述（若是 risk 类型则填 N/A）",
      "code_behavior": "代码的实际行为描述",
      "suggestion": "建议开发修复的方向（一句话）",
      "test_focus": "针对此问题，测试时应重点验证什么"
    }}
  ]
}}

如果没有发现问题，items 返回空数组，risk_level 为 low。
每类问题最多列举 5 条，总 items 不超过 15 条。"""

        try:
            raw = await self._call_llm(system_prompt, prompt, timeout=120)
            report = json.loads(raw)
        except (json.JSONDecodeError, Exception) as e:
            logger.error(f"需求 vs 代码对比分析失败: {e}")
            report = {
                "risk_level": "low",
                "summary": f"分析过程出现异常: {e}",
                "items": [],
            }

        report.setdefault("risk_level", "low")
        report.setdefault("summary", "分析完成")
        report.setdefault("items", [])

        await _p(70, f"发现 {len(report['items'])} 个差异点，正在生成针对性测试用例...")

        # 针对差异点自动生成用例（每条差异生成 1-2 条专项用例）
        auto_cases = []
        if report["items"]:
            auto_cases = await self._generate_diff_cases(
                report["items"], requirement, code, lang_hint
            )
        report["auto_cases"] = auto_cases

        await _p(100, f"分析完成，发现 {len(report['items'])} 个差异点，生成 {len(auto_cases)} 条专项用例")
        logger.info(
            f"代码可行性分析完成: risk={report['risk_level']} "
            f"items={len(report['items'])} auto_cases={len(auto_cases)}"
        )
        return report

    async def _generate_diff_cases(
        self,
        items: List[Dict],
        requirement: str,
        code: str,
        lang_hint: str,
    ) -> List[Dict]:
        """针对每条差异项生成专项测试用例（覆盖偏差场景）"""
        if not items:
            return []

        items_summary = "\n".join(
            f"{i+1}. [{item.get('type','?')}][{item.get('severity','?')}] "
            f"{item.get('title','')}：{item.get('test_focus','')}"
            for i, item in enumerate(items[:10])
        )

        system_prompt = inject_api_methodology(
            get_system("code_analyze.yaml", "generate_diff_cases"), "api_case_design")
        prompt = f"""根据以下需求与代码差异点，为每个差异生成 1-2 条专项测试用例，
专门验证该差异是否真实存在（从测试角度触发和验证）。

【差异清单】
{items_summary}

【接口代码概要（{lang_hint}）】
{code[:2000]}

输出 JSON 数组，格式与标准接口用例相同：
[
  {{
    "name": "用例名称（需体现是针对哪个差异的验证）",
    "module": "差异验证",
    "method": "POST",
    "path": "/接口路径",
    "params": {{}},
    "body": {{"示例参数": "示例值"}},
    "assertions": [{{"type": "status_code", "expected": 200}}],
    "priority": "P1",
    "description": "该用例验证的差异描述",
    "scenario": "差异验证",
    "_diff_ref": "对应差异标题"
  }}
]"""

        try:
            raw = await self._call_llm(system_prompt, prompt, timeout=90)
            cases = json.loads(raw)
            if not isinstance(cases, list):
                return []
            for c in cases:
                c.setdefault("enabled", True)
                c.setdefault("headers", {})
                c.setdefault("var_extracts", [])
            return cases
        except Exception as e:
            logger.warning(f"差异用例生成失败: {e}")
            return []


api_code_analyzer = ApiCodeAnalyzer()
