"""
Mock 动态数据模板引擎（Mock.js 语法子集，Python 端实现）

背景：现有 Mock 规则只能返回静态响应体。参考 YApi 的「模板 Mock」，
本模块让 response_body 支持 Mock.js 风格的动态占位规则，每次请求实时生成数据：
  - 字符串值整体为 @规则：  "name": "@cname"、"age": "@integer(1,100)"、"ts": "@datetime"
  - 字符串内嵌 @规则：      "title": "共 @integer(1,9) 条记录"
  - key 上的重复/区间：     "list|3": [ {...} ]  → 生成 3 份（每份独立渲染）
                            "count|1-10": 1       → 区间随机整数
                            "obj|2": {...}        → 随机取 2 个字段

设计取舍：
  - 只覆盖常用子集，不追求 100% 还原 Mock.js；未知 @token 原样保留，绝不报错。
  - 不含 YApi 的高级脚本 mock（function(data){}），那是 RCE 高危面，本项目有意排除。
  - 静态模板（不含 @ 也不含 key|）直接原样返回，保证对既有规则零影响。
"""
import json
import random
import re
import time
from typing import Any, List, Optional

try:
    from faker import Faker as _Faker
    _HAS_FAKER = True
except ImportError:
    _Faker = None
    _HAS_FAKER = False

_FAKER_INST = None


def _get_faker():
    """惰性初始化 Faker（zh_CN 优先，locale 不可用时回退默认）。"""
    global _FAKER_INST
    if not _HAS_FAKER:
        return None
    if _FAKER_INST is None:
        try:
            _FAKER_INST = _Faker("zh_CN")
        except Exception:
            _FAKER_INST = _Faker()
    return _FAKER_INST


# 整体是一个规则：  @name  或  @name(args)
_WHOLE_RULE_RE = re.compile(r"^@(\w+)(?:\((.*)\))?$", re.DOTALL)
# 字符串内嵌规则：  ... @name(args) ...
_EMBED_RULE_RE = re.compile(r"@(\w+)(?:\(([^)]*)\))?")
# key 上的重复规则： name|3 / name|1-10 / name|+1
_KEY_SPEC_RE = re.compile(r"^(\d+|\d+-\d+|\+\d+)$")


def supports_dynamic(template: str) -> bool:
    """模板是否含动态语法（@规则 或 key|N），供 UI 徽标与快速短路。"""
    if not template:
        return False
    if _EMBED_RULE_RE.search(template):
        return True
    if re.search(r'"[^"]*\|\d', template):
        return True
    return False


def _split_args(s: Optional[str]) -> List[str]:
    """把规则参数字符串按逗号切分，保留引号内整体，去掉外层引号。"""
    if not s or not s.strip():
        return []
    toks = re.findall(r"'[^']*'|\"[^\"]*\"|[^,]+", s)
    out = []
    for t in toks:
        t = t.strip()
        if len(t) >= 2 and t[0] in "'\"" and t[-1] == t[0]:
            t = t[1:-1]
        out.append(t)
    return out


def _to_int(v: Any, default: int) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _mock_fmt_to_strftime(fmt: str) -> str:
    """把 Mock.js / Java 风格日期模板转成 strftime。"""
    mapping = {
        "yyyy": "%Y", "yy": "%y", "MM": "%m", "dd": "%d",
        "HH": "%H", "mm": "%M", "ss": "%S",
    }
    out = fmt
    for k, v in mapping.items():
        out = out.replace(k, v)
    return out


def _gen_rule(name: str, args: List[str]) -> Any:
    """按规则名生成一个值；未知规则返回 _UNKNOWN（调用方据此保留原文）。"""
    fk = _get_faker()
    n = name.lower()

    if n == "integer":
        lo = _to_int(args[0], 0) if len(args) >= 1 else 0
        hi = _to_int(args[1], 100) if len(args) >= 2 else 100
        return random.randint(min(lo, hi), max(lo, hi))
    if n == "float":
        lo = float(args[0]) if len(args) >= 1 else 0.0
        hi = float(args[1]) if len(args) >= 2 else 100.0
        dec = _to_int(args[2], 2) if len(args) >= 3 else 2
        return round(random.uniform(min(lo, hi), max(lo, hi)), dec)
    if n == "boolean":
        return random.choice([True, False])
    if n == "natural":
        return random.randint(0, _to_int(args[0], 100) if args else 100)

    if n in ("cname", "name", "cnameen", "fullname"):
        if fk:
            return fk.name()
        return random.choice(["张伟", "李娜", "王芳", "刘强", "陈静"])
    if n in ("first", "firstname", "cfirst"):
        return fk.first_name() if fk else "明"
    if n in ("last", "lastname", "clast"):
        return fk.last_name() if fk else "李"

    if n == "string":
        cnt = _to_int(args[0], 8) if args else 8
        if fk:
            return fk.pystr_format(string_format="?" * min(max(cnt, 1), 64))
        return "".join(random.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(cnt))
    if n == "word":
        cnt = _to_int(args[0], 3) if args else 3
        if fk:
            return " ".join(fk.words(nb=min(max(cnt, 1), 20)))
        return "abc"
    if n in ("csentence", "sentence"):
        if fk:
            return fk.sentence(nb_words=6)
        return "这是一条示例句子。"
    if n in ("ctitle", "title", "cparagraph", "paragraph"):
        if fk:
            return fk.sentence(nb_words=8) if n in ("ctitle", "title") else fk.paragraph()
        return "示例标题内容"

    if n in ("date", "datetime", "time", "timestamp"):
        if n == "timestamp":
            return int(time.time())
        fmt = args[0] if args else {
            "date": "yyyy-MM-dd",
            "time": "HH:mm:ss",
            "datetime": "yyyy-MM-dd HH:mm:ss",
        }[n]
        if n == "date":
            d = fk.date_between("-3y", "now") if fk else None
            return (d.strftime(_mock_fmt_to_strftime(fmt)) if (d and fk)
                    else time.strftime(_mock_fmt_to_strftime(fmt)))
        if n == "time":
            return "%02d:%02d:%02d" % (random.randint(0, 23), random.randint(0, 59), random.randint(0, 59))
        ts = time.time() - random.randint(0, 365 * 24 * 3600)
        return time.strftime(_mock_fmt_to_strftime(fmt), time.localtime(ts))

    if n in ("id", "guid", "uuid"):
        return fk.uuid4() if fk else "%08x-%04x-4%03x" % (random.getrandbits(32), random.getrandbits(16), random.getrandbits(12))
    if n == "email":
        return fk.email() if fk else "user@example.com"
    if n == "url":
        return fk.url() if fk else "https://example.com"
    if n == "domain":
        return fk.domain_name() if fk else "example.com"
    if n == "ip":
        return fk.ipv4() if fk else "192.168.%d.%d" % (random.randint(0, 255), random.randint(1, 254))
    if n in ("phone", "mobile", "cphone"):
        return fk.phone_number() if fk else "1" + str(random.randint(3, 9)) + "%09d" % random.randint(0, 999999999)
    if n in ("color", "colour"):
        return fk.safe_color_name() if fk else "#3366cc"
    if n == "rgb":
        return "rgb(%d,%d,%d)" % (random.randint(0, 255), random.randint(0, 255), random.randint(0, 255))
    if n == "image":
        size = args[0] if args else "200x200"
        m = re.match(r"(\d+)\s*[xX*]\s*(\d+)", size)
        w, h = (m.group(1), m.group(2)) if m else ("200", "200")
        return f"https://picsum.photos/seed/{random.randint(1, 99999)}/{w}/{h}"

    return _UNKNOWN


class _Unknown:
    def __repr__(self):
        return ""


_UNKNOWN = _Unknown()


def _apply_whole_rule(s: str) -> Any:
    """整串是一个规则时生成原生类型值；未知规则返回原字符串。"""
    m = _WHOLE_RULE_RE.match(s.strip())
    if not m:
        return s
    name, argstr = m.group(1), m.group(2)
    val = _gen_rule(name, _split_args(argstr))
    if isinstance(val, _Unknown):
        return s
    return val


def _apply_embedded_rules(s: str) -> str:
    """字符串内嵌 @token：仅替换已知规则，未知原样保留。"""
    def repl(m):
        name, argstr = m.group(1), m.group(2)
        val = _gen_rule(name, _split_args(argstr))
        if isinstance(val, _Unknown):
            return m.group(0)
        return str(val)
    return _EMBED_RULE_RE.sub(repl, s)


def _parse_key_rule(key: str):
    """拆 key|rule，返回 (real_key, rule_spec 或 None)。

    只有 | 后面是纯数字 / 区间 / +N 时才当作重复规则，否则视为普通含 | 的键名。
    """
    if "|" not in key:
        return key, None
    real, _, spec = key.rpartition("|")
    if real and _KEY_SPEC_RE.match(spec):
        return real, spec
    return key, None


def _count_from_spec(spec: str) -> Optional[int]:
    """把 |N / |min-max 解析成一个整数份数；无法解析返回 None。"""
    if not spec:
        return None
    if "-" in spec:
        lo, hi = spec.split("-", 1)
        return random.randint(_to_int(lo, 1), _to_int(hi, 1))
    return _to_int(spec, 1)


def _expand(node: Any) -> Any:
    if isinstance(node, dict):
        out = {}
        for key, val in node.items():
            real_key, spec = _parse_key_rule(key)
            if spec is None:
                out[real_key] = _expand(val)
                continue
            # key 带重复/区间规则
            if isinstance(val, list):
                cnt = _count_from_spec(spec)
                base = [_expand(x) for x in val]
                if cnt is None or not base:
                    out[real_key] = base
                else:
                    # 每份独立再渲染，得到逐条不同的动态数据
                    out[real_key] = [_expand(val[i % len(val)]) for i in range(cnt)]
            elif isinstance(val, dict):
                expanded = _expand(val)
                cnt = _count_from_spec(spec)
                if cnt is not None and 0 < cnt < len(expanded):
                    out[real_key] = {k: expanded[k] for k in random.sample(list(expanded), cnt)}
                else:
                    out[real_key] = expanded
            elif isinstance(val, bool):
                out[real_key] = val
            elif isinstance(val, (int, float)):
                if "-" in spec:
                    lo, hi = spec.split("-", 1)
                    if isinstance(val, float):
                        out[real_key] = round(random.uniform(float(lo), float(hi)), 2)
                    else:
                        out[real_key] = random.randint(_to_int(lo, 0), _to_int(hi, 0))
                else:
                    out[real_key] = _to_int(spec, val) if isinstance(val, int) else val
            elif isinstance(val, str):
                cnt = _count_from_spec(spec)
                out[real_key] = val * cnt if cnt and cnt > 1 else _expand(val)
            else:
                out[real_key] = _expand(val)
        return out
    if isinstance(node, list):
        return [_expand(x) for x in node]
    if isinstance(node, str):
        whole = _apply_whole_rule(node)
        if not isinstance(whole, str):
            return whole
        return _apply_embedded_rules(whole)
    return node


def _render_text_fallback(template: str) -> str:
    """非 JSON 文本：就地替换已知 @token，未知保留。"""
    return _apply_embedded_rules(template)


def render_mock(template: str, context: Optional[dict] = None, seed: Optional[int] = None) -> str:
    """把含 Mock.js 子集语法的模板渲染为具体 JSON/文本。

    - 静态模板（无 @ 无 key|）原样返回，兼容既有规则。
    - seed 非空时固定随机源，便于可复现测试。
    - context 预留给未来按请求参数联动（当前不参与生成）。
    """
    if not template:
        return template
    if not supports_dynamic(template):
        return template
    if seed is not None:
        random.seed(seed)
        fk = _get_faker()
        if fk:
            fk.seed_instance(seed)
    try:
        data = json.loads(template)
    except (json.JSONDecodeError, ValueError):
        return _render_text_fallback(template)
    rendered = _expand(data)
    return json.dumps(rendered, ensure_ascii=False)
