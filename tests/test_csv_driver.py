"""
csv_driver 单元测试（数据驱动解析硬化）

不依赖 pytest 插件，纯函数断言，可直接 python 逐条运行。
"""
from skills.csv_driver import decode_csv_bytes, normalize_columns, parse_csv_data, parse_csv_dataset


# ── 编码探测 ──────────────────────────────────────────────────────────────────

def test_decode_utf8_bom_strips_bom():
    text, enc = decode_csv_bytes("uid,name\n1,张三\n".encode("utf-8-sig"))
    assert enc == "utf-8-sig"
    assert not text.startswith("\ufeff")
    assert "张三" in text


def test_decode_gbk_from_excel_cn():
    raw = "uid,name\n1,李四\n".encode("gbk")
    text, enc = decode_csv_bytes(raw)
    assert enc in ("gbk", "cp936")
    assert "李四" in text


def test_decode_plain_ascii_is_lossless():
    text, _ = decode_csv_bytes("a,b\n1,2\n".encode("ascii"))
    assert text == "a,b\n1,2\n"


def test_decode_rejects_xlsx_renamed_to_csv():
    """改名的 .xlsx 不能走 latin-1 兜底解出乱码行静默入库。"""
    try:
        decode_csv_bytes(b"PK\x03\x04\x14\x00" + b"\x08" * 64)
        assert False, "应当拒收 xlsx 魔数"
    except ValueError as e:
        assert "Excel" in str(e) and "另存为" in str(e)


def test_decode_rejects_old_xls():
    try:
        decode_csv_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 32)
        assert False, "应当拒收 xls 魔数"
    except ValueError as e:
        assert ".xls" in str(e)


def test_decode_rejects_utf16_binary():
    """Excel「Unicode 文本」导出是 UTF-16，带 \x00，不是纯文本 CSV。"""
    try:
        decode_csv_bytes("uid\n1\n".encode("utf-16"))
        assert False, "应当拒收含 \\x00 的二进制内容"
    except ValueError as e:
        assert "二进制" in str(e)


# ── 列名规范化 ────────────────────────────────────────────────────────────────

def test_normalize_illegal_chars():
    cols, renamed = normalize_columns(["user-id", "a b", "ok.name", "中文列"])
    assert cols == ["user_id", "a_b", "ok_name", "中文列"]
    assert renamed == {"user-id": "user_id", "a b": "a_b", "ok.name": "ok_name"}


def test_normalize_duplicate_columns_get_suffix():
    cols, _ = normalize_columns(["uid", "uid", "uid"])
    assert cols == ["uid", "uid_2", "uid_3"]


def test_normalize_empty_column_keeps_placeholder():
    """空列名必须占位，否则后面所有列的数据都会错位一格。"""
    cols, renamed = normalize_columns(["uid", "", "name"])
    assert cols == ["uid", "", "name"]
    assert renamed == {}


# ── 数据集解析 ────────────────────────────────────────────────────────────────

def test_parse_normal_rows():
    ds = parse_csv_dataset("uid,pass\n1,abc\n2,def\n")
    assert ds["rows"] == [{"uid": "1", "pass": "abc"}, {"uid": "2", "pass": "def"}]
    assert ds["columns"] == ["uid", "pass"]
    assert ds["truncated"] is False


def test_parse_crlf_rows_no_stray_cr():
    """Excel 导出的 CRLF：行尾不能残留 \r，否则变量值带着回车发给接口。"""
    ds = parse_csv_dataset("uid,pass\r\n1,abc\r\n2,def\r\n")
    assert ds["rows"] == [{"uid": "1", "pass": "abc"}, {"uid": "2", "pass": "def"}]


def test_parse_quoted_multiline_cell_crlf():
    """引号包裹的多行单元格（提示词/文案常见）：旧实现未传 newline=''，
    StringIO 只按 \n 切行导致字段内残留 \r，csv 模块抛
    'new-line character seen in unquoted field'。"""
    content = 'uid,prompt\r\n1,"第一行\r\n第二行\r\n第三行"\r\n2,plain\r\n'
    ds = parse_csv_dataset(content)
    assert len(ds["rows"]) == 2
    assert ds["rows"][0] == {"uid": "1", "prompt": "第一行\r\n第二行\r\n第三行"}
    assert ds["rows"][1] == {"uid": "2", "prompt": "plain"}


def test_parse_quoted_multiline_cell_lf_keep_spaces():
    """LF 换行的多行单元格 + keep_spaces：单元格内容原样保留。"""
    content = 'uid,text\n1," a \n b "\n'
    kept = parse_csv_dataset(content, keep_spaces=True)["rows"]
    assert kept == [{"uid": "1", "text": " a \n b "}]


def test_parse_bom_crlf_leading_blank_lines():
    """BOM + 开头空行 + CRLF 叠加：仍只剥头部，不影响数据行。"""
    ds = parse_csv_dataset("\ufeff\r\n\r\nuid,pass\r\n1,abc\r\n")
    assert ds["columns"] == ["uid", "pass"]
    assert ds["rows"] == [{"uid": "1", "pass": "abc"}]


def test_parse_short_row_no_crash():
    """某列没值时 DictReader 给 None，旧实现 v.strip() 会 AttributeError。"""
    ds = parse_csv_dataset("uid,pass,note\n1,abc\n2,,x\n")
    assert ds["rows"][0] == {"uid": "1", "pass": "abc", "note": ""}
    assert ds["rows"][1] == {"uid": "2", "pass": "", "note": "x"}


def test_parse_long_row_drops_extra():
    """值比表头多时多出的挂在 None 键下，旧实现 k.strip() 会 AttributeError。"""
    ds = parse_csv_dataset("uid,pass\n1,abc,extra,more\n")
    assert ds["rows"] == [{"uid": "1", "pass": "abc"}]


def test_parse_strips_by_default_and_keeps_on_flag():
    content = "uid,pass\n" + " admin , p@ss \n"
    assert parse_csv_dataset(content)["rows"][0] == {"uid": "admin", "pass": "p@ss"}
    kept = parse_csv_dataset(content, keep_spaces=True)["rows"][0]
    assert kept == {"uid": " admin ", "pass": " p@ss "}


def test_parse_keep_spaces_preserves_last_row_trailing_space():
    """keep_spaces 的用途就是测首尾空格边界值，最后一行也不能被整篇 strip 吃掉。"""
    content = "uid,pass\n1,alpha\n2,beta \n"
    kept = parse_csv_dataset(content, keep_spaces=True)["rows"]
    assert kept[1] == {"uid": "2", "pass": "beta "}


def test_parse_skips_all_empty_rows():
    ds = parse_csv_dataset("uid,pass\n1,a\n\n2,b\n")
    assert len(ds["rows"]) == 2
    assert ds["skipped_empty"] == 1


def test_parse_drops_empty_column_values():
    ds = parse_csv_dataset("uid,,name\n1,x,alice\n")
    assert ds["columns"] == ["uid", "name"]
    assert ds["rows"] == [{"uid": "1", "name": "alice"}]


def test_parse_truncates_over_max_rows():
    content = "uid\n" + "\n".join(str(i) for i in range(10)) + "\n"
    ds = parse_csv_dataset(content, max_rows=3)
    assert len(ds["rows"]) == 3
    assert ds["truncated"] is True
    assert ds["total_parsed"] == 10


def test_parse_exact_max_rows_not_truncated():
    ds = parse_csv_dataset("uid\n1\n2\n3\n", max_rows=3)
    assert len(ds["rows"]) == 3
    assert ds["truncated"] is False


def test_parse_header_only_yields_no_rows():
    ds = parse_csv_dataset("uid,pass\n")
    assert ds["rows"] == []
    assert ds["columns"] == ["uid", "pass"]


def test_parse_empty_content():
    ds = parse_csv_dataset("")
    assert ds["rows"] == [] and ds["columns"] == []


def test_parse_illegal_column_renamed_in_result():
    ds = parse_csv_dataset("user-id\n42\n")
    assert ds["renamed"] == {"user-id": "user_id"}
    assert ds["rows"] == [{"user_id": "42"}]


def test_parse_csv_data_backward_compatible():
    """旧调用点仍用这个名字，只返回行数据。"""
    rows = parse_csv_data("uid,pass\n1,abc\n")
    assert rows == [{"uid": "1", "pass": "abc"}]
