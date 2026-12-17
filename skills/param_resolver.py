"""
接口参数动态解析器 — Tier 1 内置函数占位符 + Tier 2 自定义脚本函数

支持语法：{{function_name(arg1, arg2)}}
嵌套示例：prefix_{{uuid()}}  /  {{md5({{timestamp()}}+secret)}}
自定义脚本：{{my_func(arg)}}  →  在 custom_scripts 列表中查找并执行
全局变量：{{gvar:token}}    →  读取跨项目全局变量池（数据库）
局部变量：{{var:token}}     →  读取当前执行链的 var_store
"""
import json
import re
import hashlib
import string
import random
import time
import uuid as _uuid_module
import base64 as _b64_module
import os
from typing import Any, Dict, List, Optional
from loguru import logger

# 匹配 {{fn_name(args)}}，args 内不含 {}（先解析最内层）
_PLACEHOLDER = re.compile(r'\{\{(\w+)\(([^{}]*)\)\}\}')
# 匹配 {{gvar:name}} 全局变量
_GVAR = re.compile(r'\{\{gvar:(\w+)\}\}')
# 整个值就是一个局部变量时走“类型保真”通道（见 resolve_str）
_WHOLE_VAR = re.compile(r'\{\{var:(\w+)\}\}')


class LiteralStr(str):
    """标记「这段文本要原样发出去，不要再按 JSON 字面量转型」。

    没标注类型的 CSV 单元格是纯文本，整体是一个占位符时会被 json.loads 顺手转成数字，
    这是老行为（page=123 当数字发出）；一旦用户显式写了 age:str，
    再推断成 123 就违背了他的意图——字符串 ID 接口会直接校验失败。
    """
    __slots__ = ()


def _infer_json(text: str) -> Any:
    """整体是占位符时按 JSON 字面量转型："42"→42、"true"→True、解不动就原样返回。

    只转标量：文本解析出对象/数组时保持字符串原样。接口提取的 content 一类
    变量值常是「长得像 JSON 的文本」，转成对象发出去服务端按字符串校验必报
    Invalid Parameter；要显式传对象/数组请用 :json 类型列（值本身就是 dict/list，
    不走这里）。
    """
    try:
        val = json.loads(text)
    except Exception:
        return text
    return text if isinstance(val, (dict, list)) else val


def _text_of(value: Any) -> str:
    """把带类型的变量值塞进一段文本时的写法（混合场景，如 "t={{var:flag}}"）。

    直接 str(True) 会发出 "True"、str(None) 会发出 "None"，服务端按 true/null 校验必挂，
    所以这里统一走 JSON 字面量写法。
    """
    if isinstance(value, str):
        return str(value)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


# ── 全局变量池同步读写（供执行器调用）────────────────────────────────────────

def get_global_var(name: str) -> Optional[str]:
    """同步读取全局变量（从内存缓存，执行器启动时加载）。"""
    return _gvar_cache.get(name)


def set_global_var(name: str, value: Any, source_project: str = "") -> None:
    """同步写入全局变量缓存（执行器用）；异步持久化由执行器调用 flush_global_vars。

    提取到的对象/数组走 _text_of 转 JSON 文本：直接 str(dict) 会落出 Python repr
    （单引号/True/None），下游 {{gvar:x}} 替换出去就不是合法 JSON 了。"""
    text = _text_of(value)
    _gvar_cache[name] = text
    _gvar_dirty.add(name)
    logger.info(f"[gvar] 写入全局变量: {name} = {text[:80]}  来源: {source_project}")


def evict_global_var(name: str) -> None:
    """从内存缓存中移除一个全局变量（删除时调用，同时清除脏标记）。"""
    _gvar_cache.pop(name, None)
    _gvar_dirty.discard(name)


def confirm_global_var(name: str) -> None:
    """变量已成功持久化到数据库后调用，清除脏标记（写入/更新时调用）。"""
    _gvar_dirty.discard(name)


# 内存缓存，服务启动时由 load_global_vars_sync() 初始化
_gvar_cache: Dict[str, str] = {}
_gvar_dirty: set = set()   # 记录哪些变量需要持久化


async def load_global_vars() -> None:
    """服务启动时从数据库加载全局变量到内存缓存。"""
    try:
        from tools.database import async_session_maker, GlobalVariable
        from sqlalchemy import select
        async with async_session_maker() as db:
            result = await db.execute(select(GlobalVariable))
            for row in result.scalars().all():
                _gvar_cache[row.name] = row.value or ""
        logger.info(f"[gvar] 已加载 {len(_gvar_cache)} 个全局变量")
    except Exception as e:
        logger.warning(f"[gvar] 加载全局变量失败: {e}")


async def flush_global_vars(source_project: str = "", workspace_id: int = None) -> None:
    """将内存中脏标记的全局变量持久化到数据库。"""
    if not _gvar_dirty:
        return
    try:
        from tools.database import async_session_maker, GlobalVariable
        from sqlalchemy import select
        from datetime import datetime
        dirty = list(_gvar_dirty)
        async with async_session_maker() as db:
            for name in dirty:
                value = _gvar_cache.get(name, "")
                result = await db.execute(select(GlobalVariable).where(GlobalVariable.name == name))
                row = result.scalar_one_or_none()
                if row:
                    row.value = value
                    row.source_project = source_project
                    row.updated_at = datetime.utcnow()
                    # 若原来 workspace_id 为 None 且本次有 workspace_id，补全归属
                    if workspace_id and row.workspace_id is None:
                        row.workspace_id = workspace_id
                else:
                    db.add(GlobalVariable(
                        name=name, value=value,
                        source_project=source_project,
                        workspace_id=workspace_id,
                        updated_at=datetime.utcnow()
                    ))
            await db.commit()
        _gvar_dirty.difference_update(dirty)
        logger.info(f"[gvar] 已持久化 {len(dirty)} 个全局变量")
    except Exception as e:
        logger.warning(f"[gvar] 持久化全局变量失败: {e}")


def _apply_fn(fn_name: str, raw_args: str) -> str:
    """执行一个内置函数，返回字符串结果。"""
    args = [a.strip() for a in raw_args.split(',') if a.strip()] if raw_args.strip() else []

    try:
        if fn_name == 'timestamp':
            return str(int(time.time()))

        elif fn_name == 'timestamp_ms':
            return str(int(time.time() * 1000))

        elif fn_name == 'uuid':
            return str(_uuid_module.uuid4())

        elif fn_name == 'random_int':
            lo = int(args[0]) if len(args) > 0 else 0
            hi = int(args[1]) if len(args) > 1 else 9999
            return str(random.randint(lo, hi))

        elif fn_name == 'random_str':
            n = int(args[0]) if args else 8
            chars = string.ascii_letters + string.digits
            return ''.join(random.choices(chars, k=n))

        elif fn_name == 'random_phone':
            prefixes = ['138', '139', '150', '151', '152', '158',
                        '159', '186', '187', '188', '189', '176', '177', '178']
            suffix = ''.join(str(random.randint(0, 9)) for _ in range(8))
            return random.choice(prefixes) + suffix

        elif fn_name == 'env':
            key = args[0] if args else ''
            return os.environ.get(key, '')

        elif fn_name == 'base64':
            val = args[0] if args else ''
            return _b64_module.b64encode(val.encode('utf-8')).decode('utf-8')

        elif fn_name == 'md5':
            val = args[0] if args else ''
            return hashlib.md5(val.encode('utf-8')).hexdigest()

        elif fn_name == 'sha256':
            val = args[0] if args else ''
            return hashlib.sha256(val.encode('utf-8')).hexdigest()

        elif fn_name == 'upper':
            return (args[0] if args else '').upper()

        elif fn_name == 'lower':
            return (args[0] if args else '').lower()

        elif fn_name == 'to_json':
            # 把对象/数组变量转成 JSON 字符串入参：{{to_json({{var:pre_result}})}}。
            # 变量已展开成 JSON 文本则原样紧凑序列化；普通文本按字符串加引号转义。
            # 用 raw_args 而非 args：JSON 文本里的逗号不能被当成参数分隔符拆掉。
            raw = raw_args.strip()
            try:
                val = json.loads(raw)
            except Exception:
                val = raw
            return json.dumps(val, ensure_ascii=False)

        elif fn_name == 'to_array':
            # 恒等透传内层结果，真正的数组转换在 resolve_str 的整值分支做：
            # _infer_json 只转标量（保护 content 一类长得像 JSON 的字符串变量），
            # body 里需要真数组的字段（如 images）必须显式声明 to_array。
            return raw_args.strip()

        elif fn_name in ('file_bytes', 'file_of_size'):
            # 只产出一个 gen:<size> 引用，字节在真正发请求那一刻才生成，
            # 否则用例里存一份 100MB 的假文件纯属浪费内存
            from skills.attachment_store import build_gen_ref
            ref, err = build_gen_ref(args)
            if err:
                logger.warning(f"param_resolver: {fn_name}({raw_args}): {err}")
                return f'{{{{{fn_name}({raw_args})}}}}'
            return ref

        else:
            logger.warning(f"param_resolver: unknown function '{fn_name}'")
            return f'{{{{{fn_name}({raw_args})}}}}'   # 未知函数原样保留

    except Exception as e:
        logger.warning(f"param_resolver: error in {fn_name}({raw_args}): {e}")
        return f'{{{{{fn_name}({raw_args})}}}}'


def _exec_custom_fn_core(fn_name: str, raw_args: str, custom_scripts: List[Dict]) -> Dict[str, Any]:
    """执行自定义脚本函数，返回 {"ok": bool, "result": str, "error": str}。"""
    script = next((s for s in custom_scripts if s.get('name') == fn_name), None)
    if not script:
        return {"ok": False, "result": None, "error": f"未找到脚本函数 `{fn_name}`"}

    args = [a.strip() for a in raw_args.split(',') if a.strip()] if raw_args.strip() else []
    code = script.get('code', '')
    # RAW_ARGS 原始入参模式：脚本源码声明 RAW_ARGS = True 时整串传入不拆逗号。
    # 长 JSON 入参被逗号拆碎再 strip 拼回会丢掉字符串值里「逗号后的空格」，
    # 校验器一类要精确数字符的场景会被改坏文本；声明后 args=[整串原文]。
    if re.search(r'^\s*RAW_ARGS\s*=\s*True\b', code, re.M):
        args = [raw_args] if raw_args.strip() else []

    # 允许脚本函数内部 import 的安全模块白名单（禁止 os 防止 RCE）
    import builtins
    _allowed_imports = {
        'hashlib', 'json', 'time', 'random', 'string', 'uuid',
        'base64', 're', 'urllib', 'requests',
    }

    def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
        root = name.split('.')[0]
        if root not in _allowed_imports:
            raise ImportError(f"module '{root}' is not allowed in sandbox")
        return builtins.__import__(name, globals, locals, fromlist, level)

    # 允许的模块白名单（严格限制，禁止 os 防止 RCE）
    safe_globals: Dict[str, Any] = {
        '__builtins__': {
            'str': str, 'int': int, 'float': float, 'bool': bool, 'bytes': bytes,
            'len': len, 'range': range, 'list': list, 'dict': dict, 'tuple': tuple,
            'set': set, 'abs': abs, 'round': round, 'min': min, 'max': max,
            'sum': sum, 'sorted': sorted, 'reversed': reversed, 'enumerate': enumerate,
            'zip': zip, 'map': map, 'filter': filter, 'any': any, 'all': all,
            'isinstance': isinstance, 'type': type, 'repr': repr, 'print': print,
            'True': True, 'False': False, 'None': None,
            '__import__': _safe_import,
        },
        'args': args,
        'time': time,
        'random': random,
        'hashlib': hashlib,
        'base64': _b64_module,
        'json': json,
        'uuid': _uuid_module,
        're': re,
        'string': string,
    }
    # 补充常用标准库（直接注入模块引用，不依赖 __import__）
    import urllib.parse as _urllib_parse
    safe_globals['urllib'] = type('urllib', (), {'parse': _urllib_parse})()
    safe_globals['urllib.parse'] = _urllib_parse
    try:
        import requests as _req
        safe_globals['requests'] = _req
    except ImportError:
        pass

    local_vars: Dict = {}
    try:
        exec(compile(code, f'<custom:{fn_name}>', 'exec'), safe_globals, local_vars)
        # 优先：代码中定义了同名函数
        if fn_name in local_vars and callable(local_vars[fn_name]):
            result = local_vars[fn_name](*args)
            return {"ok": True, "result": str(result), "error": None}
        # 备选：代码直接设置了 result 变量
        if 'result' in local_vars:
            return {"ok": True, "result": str(local_vars['result']), "error": None}
        # 备选：代码里定义了唯一一个用户函数（AI 生成时函数名可能不一致），直接调用它
        import types as _types
        user_funcs = [
            v for k, v in local_vars.items()
            if isinstance(v, _types.FunctionType) and not k.startswith('__')
        ]
        if len(user_funcs) == 1:
            return {"ok": True, "result": str(user_funcs[0](*args)), "error": None}
        return {"ok": False, "result": None, "error": f"代码中未找到函数 `{fn_name}`，也未设置 `result` 变量"}
    except Exception as e:
        return {"ok": False, "result": None, "error": f"{type(e).__name__}: {e}"}


def _exec_custom_fn(fn_name: str, raw_args: str, custom_scripts: List[Dict]) -> Optional[str]:
    """执行自定义脚本函数，返回字符串结果；找不到或出错返回 None。"""
    r = _exec_custom_fn_core(fn_name, raw_args, custom_scripts)
    return r["result"] if r["ok"] else None


# 变量值哨兵：把 {{var:x}} 先换成不含花括号的占位记号，最后一轮再还原。
# 用 \x00 包起来 + 全局递增序号，正常文本里撞不上，也不会被 _PLACEHOLDER 误食。
_VAR_TOKEN = re.compile(r'\x00#v(\d+)#\x00')
_token_seq = iter(range(1, 1 << 60))


def resolve_str(val: str, var_store: Optional[Dict] = None, custom_scripts: Optional[List] = None) -> Any:
    """
    解析单个字符串中的所有占位符：
      {{fn()}}       内置/自定义函数
      {{var:name}}   当前执行链局部变量
      {{gvar:name}}  跨项目全局变量池
    支持嵌套（最多 8 层）

    var_store 的值一律当纯文本，不参与二次求值：CSV 单元格、接口返回的 token
    里如果写着 {{env(PATH)}}，真的求值下去就成“数据文件能读服务器环境变量”了。
    函数占位符 {{fn(...)}} 仍按原样多层展开（那是用例模板自己的写法）。

    但 var_store 的值可以带类型：数据集列名写了 uid:int / cfg:json / code:str 后，
    存的就是 int / dict / LiteralStr，整个值就是一个 {{var:x}} 时按原类型传出去，
    不再先转文本再猜类型。
    """
    if not isinstance(val, str) or '{{' not in val:
        return val

    # 类型保真快通道：整个值就是一个局部变量占位符（严格全等，前后带空格的旧写法不走这里）
    if var_store:
        _m = _WHOLE_VAR.fullmatch(val)
        if _m and _m.group(1) in var_store:
            _v = var_store[_m.group(1)]
            if isinstance(_v, LiteralStr):
                return str(_v)
            if isinstance(_v, str):
                return _infer_json(_v)   # 没标类型的文本仍按旧行为转型
            return _v

    original = val
    result = val
    deferred: Dict[str, str] = {}

    def _stash(value: str) -> str:
        token = f'\x00#v{next(_token_seq)}#\x00'
        deferred[token] = value
        return token

    def _expand_args(raw: str) -> str:
        """函数入参里的变量要先落地，否则 {{md5(哨兵)}} 会去哈希哨兵本身。"""
        if not deferred:
            return raw
        return _VAR_TOKEN.sub(lambda m: deferred.get(m.group(0), m.group(0)), raw)

    def _replace(m: re.Match) -> str:
        fn = m.group(1)
        raw = _expand_args(m.group(2))
        original_placeholder = '{{' + fn + '(' + raw + ')}}'
        # 先试内置
        r = _apply_fn(fn, raw)
        if r != original_placeholder:   # 内置处理了（未返回原样）
            return r
        # 再试自定义脚本
        if custom_scripts:
            cr = _exec_custom_fn(fn, raw, custom_scripts)
            if cr is not None:
                return cr
        return r   # 原样保留

    for _ in range(8):
        prev = result
        # 替换 {{var:name}}（局部变量）→ 哨兵，值延后到最后才写回
        if var_store:
            def _var_sub(m: re.Match) -> str:
                name = m.group(1)
                if name not in var_store:
                    return m.group(0)
                return _stash(_text_of(var_store[name]))
            result = re.sub(r'\{\{var:(\w+)\}\}', _var_sub, result)
        # 替换 {{gvar:name}}（全局变量池）
        result = _GVAR.sub(
            lambda m: str(_gvar_cache.get(m.group(1), m.group(0))),
            result,
        )
        # 替换函数占位符
        result = _PLACEHOLDER.sub(_replace, result)
        if result == prev:
            break

    # 变量值写回：放在类型推断之前，保住“整个值就是一个变量且内容是 JSON”
    # 时的转型行为（CSV 里的 page=123 仍应作为数字发出）。
    for token, value in deferred.items():
        result = result.replace(token, value)

    # 整体是占位符时做类型推断（标量转型保留旧行为，对象/数组文本保持字符串）
    if original.strip().startswith('{{') and original.strip().endswith('}}') \
            and '{{' not in result:
        # to_array 整值占位符：显式把函数结果（JSON 数组文本）转成真数组。
        # 解析失败/非数组回落空数组：宁可服务端收不到图，也不能把字符串塞进数组字段。
        if re.fullmatch(r'\{\{to_array\(.*\)\}\}', original.strip(), re.S):
            try:
                arr = json.loads(result)
            except Exception:
                arr = None
            if not isinstance(arr, list):
                logger.warning(f"param_resolver: to_array 结果不是 JSON 数组，回落 []: {str(result)[:80]}")
                return []
            return arr
        return _infer_json(result)

    return result


def resolve_obj(obj: Any, var_store: Optional[Dict] = None, custom_scripts: Optional[List] = None) -> Any:
    """
    递归遍历 dict / list，对所有字符串值执行 resolve_str。
    """
    if isinstance(obj, dict):
        return {k: resolve_obj(v, var_store, custom_scripts) for k, v in obj.items()}
    if isinstance(obj, list):
        return [resolve_obj(item, var_store, custom_scripts) for item in obj]
    if isinstance(obj, str):
        return resolve_str(obj, var_store, custom_scripts)
    return obj


# ── 内置函数目录（提供给前端展示） ──────────────────────────────────────────

BUILTIN_FUNCTIONS = [
    {"value": "{{timestamp()}}",        "desc": "当前 Unix 时间戳（秒）",      "category": "时间"},
    {"value": "{{timestamp_ms()}}",     "desc": "当前 Unix 时间戳（毫秒）",    "category": "时间"},
    {"value": "{{uuid()}}",             "desc": "随机 UUID v4",                "category": "随机"},
    {"value": "{{random_int(1,9999)}}", "desc": "随机整数，可自定义范围",       "category": "随机"},
    {"value": "{{random_str(8)}}",      "desc": "随机字母数字字符串，可指定长度","category": "随机"},
    {"value": "{{random_phone()}}",     "desc": "随机中国大陆手机号",           "category": "随机"},
    {"value": "{{env(KEY)}}",           "desc": "读取系统环境变量",             "category": "环境"},
    {"value": "{{base64(str)}}",        "desc": "Base64 编码",                 "category": "加密"},
    {"value": "{{md5(str)}}",           "desc": "MD5 哈希（小写十六进制）",    "category": "加密"},
    {"value": "{{sha256(str)}}",        "desc": "SHA-256 哈希",                "category": "加密"},
    {"value": "{{upper(str)}}",         "desc": "转大写",                      "category": "字符串"},
    {"value": "{{lower(str)}}",         "desc": "转小写",                      "category": "字符串"},
    {"value": "{{to_json({{var:x}})}}", "desc": "把对象/数组变量转成 JSON 字符串（字符串入参用）", "category": "字符串"},
    {"value": "{{to_array({{fn({{var:x}})}})}}", "desc": "把函数返回的 JSON 数组文本转成真数组（仅整值占位符，内层结果不能含花括号）", "category": "字符串"},
    {"value": "{{file_bytes(1024)}}",  "desc": "生成指定字节数的文件引用（文件参数用）", "category": "文件"},
    {"value": "{{file_of_size('2m')}}", "desc": "按 512k / 2m / 1g 写法生成文件引用",  "category": "文件"},
    {"value": "{{file_of_size('2m','big.pdf')}}", "desc": "同上并指定文件名（服务端校扩展名时用）", "category": "文件"},
]
