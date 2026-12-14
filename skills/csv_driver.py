"""
CSV 数据驱动：解析数据集，每一行作为一组变量注入，对同一个用例执行多次。

约定：
  - 首行为列名，对应用例 path / params / headers / body 里的 {{var:列名}} 占位符
  - 每个数据行产生一条执行记录
  - 列名可带类型后缀：uid:int / price:float / flag:bool / cfg:json / code:str / v:null / doc:file
    不带后缀的列保持原样（全部是文本），旧数据不受影响

历史实现只有 30 行，遇到下面几种真实数据会直接 500 或静默丢数据，这里逐一处理：
  - 短行（某列没值）：csv.DictReader 给 None，旧代码 v.strip() 抛 AttributeError
  - 长行（值比表头多）：多出的值挂在 None 键下，旧代码 k.strip() 抛 AttributeError
  - Excel 导出的「CSV(逗号分隔, GBK)」与带 BOM 的 UTF-8：旧代码只按 utf-8 解
  - 需要保留首尾空格的边界用例（如 " admin"）：旧代码无条件 strip 吃掉
  - 列名含 - . 空格 等非法字符：{{var:(\\w+)}} 匹配不到，那列等于白填 → 规范化并回报映射
  - 接口要 int 却收到 "123"、要 null 却收到 ""：靠类型后缀在入库那一刻定下来
"""
import csv
import io
import json
import re
from typing import Any, Dict, List, Tuple

from skills.param_resolver import LiteralStr

# 依次尝试：utf-8-sig 顺手吃掉 BOM，gbk / cp936 覆盖中文版 Excel 导出，latin-1 兜底永不抛错
_ENCODINGS = ("utf-8-sig", "utf-8", "gbk", "cp936", "latin-1")

# Excel 工作簿魔数：把 .xlsx/.xls 改名成 .csv 不会变成 CSV，
# latin-1 兜底会把二进制压缩包“解”出几十行乱码数据静默入库，必须在解码前拦下
_XLSX_MAGIC = b"PK\x03\x04"
_XLS_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# 与 param_resolver 里 {{var:(\w+)}} 的 \w 对齐：中文列名合法，- . 空格 等换成 _
_ILLEGAL_IN_NAME = re.compile(r"[^\w]")

# 行数上限之外再设一道硬闸，防止误传超大文件把内存打满
_HARD_CAP_FACTOR = 10

# 列名类型后缀：只认这几个关键字，其余一律当列名里的普通字符，
# 否则一个叫什么 data:json_backup 的列会被默默砍掉后半截
_TYPE_SUFFIX = re.compile(
    r"^(.+?)\s*:\s*(int|float|bool|json|str|null|file)\s*$", re.IGNORECASE | re.DOTALL
)

# :null 列里代“这个格子没值”的常见写法（\N 是 MySQL 导出的 NULL）
_NULL_TEXTS = {"", "null", "none", "nil", "-", "\\n"}

# 文件列里允许的唯一两种函数写法，其余 {{...}} 在解析阶段一律不求值
_FILE_FN = re.compile(r"^\{\{(file_bytes|file_of_size)\(([^{}]*)\)\}\}$", re.IGNORECASE)

# 转型报错最多回前 N 条：500 行全错时不该把提示打成 500 条
_CAST_ERROR_SAMPLE = 20


def decode_csv_bytes(raw: bytes) -> Tuple[str, str]:
    """解码 CSV 字节流，返回 (文本, 实际使用的编码名)。

    二进制文件（改名的 Excel 工作簿、UTF-16 导出等）抛 ValueError，
    不能走 latin-1 兜底：那会把乱码当数据静默入库。
    """
    if raw.startswith(_XLSX_MAGIC):
        raise ValueError("这是 Excel 工作簿（.xlsx），不是 CSV，改扩展名无效；"
                         "请在 Excel/WPS 里「另存为 → CSV（逗号分隔）或 CSV UTF-8」后重新上传")
    if raw.startswith(_XLS_MAGIC):
        raise ValueError("这是老版 Excel 工作簿（.xls），不是 CSV；"
                         "请在 Excel/WPS 里「另存为 → CSV（逗号分隔）或 CSV UTF-8」后重新上传")
    if b"\x00" in raw[:4096]:
        raise ValueError("文件含二进制内容，不是纯文本 CSV；"
                         "若是「Unicode 文本」导出，请改存为 CSV UTF-8 后重新上传")
    for enc in _ENCODINGS:
        try:
            return raw.decode(enc), enc
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8(replace)"


def normalize_columns(header: List[str]) -> Tuple[List[str], Dict[str, str]]:
    """把表头规范成可作为 {{var:xxx}} 引用的变量名。

    返回 (列名列表, {原列名: 规范名})；列名列表与数据行按下标对齐，
    空列名用 "" 占位（该列的值会被丢弃，避免错位）。
    """
    columns: List[str] = []
    renamed: Dict[str, str] = {}
    seen = set()
    for raw in header:
        name = (raw or "").replace("\ufeff", "").strip()
        if not name:
            columns.append("")
            continue
        norm = _ILLEGAL_IN_NAME.sub("_", name)
        base, suffix = norm, 2
        while norm in seen:                      # 重名列加后缀，后出现的覆盖前出现的引用
            norm = f"{base}_{suffix}"
            suffix += 1
        seen.add(norm)
        columns.append(norm)
        if norm != name:
            renamed[name] = norm
    return columns, renamed


def parse_header(header: List[str]) -> Tuple[List[str], Dict[str, str], Dict[str, str]]:
    """拆表头：先剥类型后缀，再规范化列名。

    返回 (规范列名, {列名: 类型}, {用户写的原列名: 规范名})。
    必须先剥后缀再走 normalize_columns，否则 uid:int 会被当成非法字符规范成 uid_int，
    用户照着自己看到的列名写 {{var:uid:int}} 永远匹配不上。
    """
    bare: List[str] = []
    raw_names: List[str] = []
    suffixes: List[str] = []
    for raw in header:
        text = (raw or "").replace("\ufeff", "").strip()
        m = _TYPE_SUFFIX.match(text)
        if m and m.group(1).strip().rstrip(":"):
            bare.append(m.group(1).strip().rstrip(":"))
            suffixes.append(m.group(2).lower())
        else:
            bare.append(text)
            suffixes.append("")
        raw_names.append(text)

    columns, renamed_bare = normalize_columns(bare)
    types: Dict[str, str] = {}
    for col, t in zip(columns, suffixes):
        if col and t:
            types[col] = t
    # renamed 的键换成用户真正写的那一列（带后缀的），提示才读得懂
    renamed: Dict[str, str] = {}
    for raw, base, col in zip(raw_names, bare, columns):
        norm = renamed_bare.get((base or "").strip())
        if norm and raw and raw != norm:
            renamed[raw] = norm
    return columns, types, renamed


def normalize_file_cell(raw: str) -> Tuple[Any, str]:
    """把 :file 列的值解析成文件引用，返回 (引用字符串, 错误说明)。

    接受：3 / att:3 / att:3:a.pdf / gen:2m / {{file_bytes(1024)}} / {{file_of_size('2m','big.pdf')}}。
    只允许白名单里那两个生成函数：随便对单元格求值等于把“数据文件能读服务器环境变量”
    的口子重新打开（见 A7）。
    """
    from skills.attachment_store import (build_gen_ref, parse_gen_ref, parse_ref,
                                        parse_size)

    text = (raw or "").strip()
    if not text:
        # 这一行不带文件：按普通空字段发出，同一个数据集能跑“传/不传”两组
        return "", ""
    if text.isdigit():
        return f"att:{text}", ""
    m = _FILE_FN.match(text)
    if m:
        args = [a.strip().strip("'\"") for a in m.group(2).split(",") if a.strip()] \
            if m.group(2).strip() else []
        ref, err = build_gen_ref(args)
        return (ref or text), err
    if text.lower().startswith("gen:"):
        # 大小归一成真实字节数，免得 gen:2M / gen:2m 两种写法存两份
        gen = parse_gen_ref(text)
        if not gen:
            return raw, f"gen 引用里的大小认不出来：{raw!r}（支持 gen:1024 / gen:512k / gen:2m）"
        n, name = gen
        return (f"gen:{n}:{name}" if name else f"gen:{n}"), ""
    if text.lower().startswith("att:"):
        if not parse_ref(text):
            return raw, f"att 引用里缺附件 id：{raw!r}（例：att:3 或 att:3:改名.pdf）"
        return text, ""
    # 拿文件名当引用是最容易踩的写法（“report.xlsx”），必须说清要填附件 id
    size = parse_size(text)
    hint = "（想生成文件请写 gen:%s）" % text if size else ""
    return raw, (f"不是合法的文件引用：{raw!r}；应填附件库 id（3 或 att:3）"
                 f"，或生成大小 gen:2m{hint}")


def cast_cell(text: Any, col_type: str) -> Tuple[Any, str]:
    """按列类型转一个单元格，返回 (值, 错误说明)。

    转型失败时保留原文本而不是抹成 0/None：“数据不对”和“数据没填”在报告里长得
    一模一样，后者会把真正的格式问题藏起来。
    """
    raw = text if isinstance(text, str) else ("" if text is None else str(text))
    stripped = raw.strip()

    if col_type == "file":
        return normalize_file_cell(raw)

    if not stripped and col_type not in ("null", "str"):
        return raw, ""      # 空格子不转型：把 "" 转成 0 是凭空造数据

    if col_type == "int":
        try:
            return int(stripped, 10), ""
        except ValueError:
            pass
        try:
            f = float(stripped)
        except ValueError:
            return raw, f"不是整数：{raw!r}"
        if f != int(f):
            return raw, f"声明为 int 但带小数：{raw!r}"
        return int(f), ""   # Excel 把 42 导出成 "42.0"，这一路当整数接受

    if col_type == "float":
        try:
            return float(stripped), ""
        except ValueError:
            return raw, f"不是数字：{raw!r}"

    if col_type == "bool":
        low = stripped.lower()
        if low in ("1", "true", "yes", "y", "on", "t"):
            return True, ""
        if low in ("0", "false", "no", "n", "off", "f"):
            return False, ""
        return raw, f"无法判断真假：{raw!r}（支持 true/false、1/0、yes/no、on/off）"

    if col_type == "json":
        if stripped.lower() in ("null",):
            return None, ""
        try:
            return json.loads(stripped), ""
        except Exception as e:
            return raw, f"JSON 解析失败：{e}"

    if col_type == "str":
        # LiteralStr 是“到此为止不要猜类型”的标记，否则 123 会被解析器又转回数字
        return LiteralStr(raw), ""

    if col_type == "null":
        # 这一后缀的真正用途：空格子发 null 而不是空字符串
        return (None, "") if stripped.lower() in _NULL_TEXTS else (raw, "")

    return raw, ""


def cast_row(
    row: Dict[str, Any], types: Dict[str, str], row_no: int, errors: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """按列类型转一行，错的那列记进 errors 喂给前端看。"""
    if not types:
        return row
    out = dict(row)
    for col, t in types.items():
        if col not in row:
            continue
        value, err = cast_cell(row[col], t)
        if err:
            errors.append({"row": row_no, "column": col, "type": t,
                           "value": row[col], "reason": err})
        out[col] = value
    return out


def retype_rows(rows: List[Dict[str, Any]], types: Dict[str, str]) -> List[Dict[str, Any]]:
    """给已入库的数据行补回 str 类型标记。

    int/bool/null/json 经 JSON 存读后类型自然还在，只有 :str 会被打回普通字符串，
    而它正是“不要帮我把 ID 转成数字”那句显式意图，必须在执行前补回来。
    """
    str_cols = [c for c, t in (types or {}).items() if t == "str"]
    if not str_cols:
        return rows
    out = []
    for row in rows:
        r = dict(row)
        for c in str_cols:
            if isinstance(r.get(c), str) and not isinstance(r.get(c), LiteralStr):
                r[c] = LiteralStr(r[c])
        out.append(r)
    return out


def parse_csv_dataset(
    content: str,
    keep_spaces: bool = False,
    max_rows: int = 500,
) -> Dict[str, Any]:
    """解析 CSV 文本，返回数据集与元信息。

    {
      "rows": [{列名: 值}],        # 实际用于执行的行（带类型的列已转型）
      "columns": [列名],           # 有效列（已剔除空列名）
      "types": {列名: 类型},        # 显式标了后缀的列，未标的不在这里
      "renamed": {原列名: 规范名},  # 被规范化的列，用于提示用户为什么引用不到
      "skipped_empty": int,        # 整行为空被跳过的行数
      "truncated": bool,           # 是否因超过 max_rows 被截断
      "total_parsed": int,         # 截断前解析出的有效行数
      "cast_errors": [{row, column, value, reason}],  # 只回前 20 条
      "cast_error_total": int,     # 转型失败的实际总数
    }
    """
    # 只剥 BOM 与开头空行；不能对整篇 strip()，否则 keep_spaces=True 时
    # 最后一行数据的尾随空格会被吃掉，边界值用例就白测了。
    # newline="" 必须给：StringIO 默认只按 \n 切行，Excel 导出的 CRLF 会在
    # 引号包裹的多行单元格里残留 \r，csv 模块直接抛
    # "new-line character seen in unquoted field"；交给 csv 自己识别行结束
    reader = csv.reader(io.StringIO(content.lstrip("\ufeff").lstrip("\r\n"), newline=""))
    try:
        header = next(reader)
    except StopIteration:
        return {"rows": [], "columns": [], "types": {}, "renamed": {}, "skipped_empty": 0,
                "truncated": False, "total_parsed": 0, "cast_errors": [], "cast_error_total": 0}

    columns, types, renamed = parse_header(header)
    used_idx = [i for i, c in enumerate(columns) if c]

    rows: List[Dict[str, Any]] = []
    cast_errors: List[Dict[str, Any]] = []
    skipped_empty = 0
    total_parsed = 0
    hard_cap = max(max_rows, 1) * _HARD_CAP_FACTOR

    for rec in reader:
        if total_parsed >= hard_cap:
            break
        vals = ["" if v is None else (v if keep_spaces else v.strip()) for v in rec]
        if not any(vals):
            skipped_empty += 1
            continue
        # 短行补空串、长行丢弃多余值，不再因 None 崩溃
        row = {columns[i]: vals[i] if i < len(vals) else "" for i in used_idx}
        rows.append(cast_row(row, types, len(rows) + 1, cast_errors))
        total_parsed += 1

    truncated = total_parsed > max_rows
    if truncated:
        rows = rows[:max_rows]

    return {
        "rows": rows,
        "columns": [columns[i] for i in used_idx],
        "types": types,
        "renamed": renamed,
        "skipped_empty": skipped_empty,
        "truncated": truncated,
        "total_parsed": total_parsed,
        "cast_errors": cast_errors[:_CAST_ERROR_SAMPLE],
        "cast_error_total": len(cast_errors),
    }


def parse_csv_data(content: str, keep_spaces: bool = False) -> List[Dict[str, str]]:
    """向后兼容入口：只要行数据。（旧调用点与测试仍用这个名字）"""
    return parse_csv_dataset(content, keep_spaces=keep_spaces)["rows"]
