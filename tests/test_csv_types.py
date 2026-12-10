"""
期 4 回归：CSV 列类型后缀 + 文件列 + 生成式文件引用 + 解析器类型保真。

不依赖 pytest 插件，纯函数 / asyncio.run + patch，可直接 python 逐条运行。
"""
import asyncio
from unittest.mock import patch

from skills.attachment_store import (build_gen_ref, generated_bytes, is_file_ref, parse_gen_ref,
                                     parse_ref, parse_size, resolve_file)
from skills.param_resolver import LiteralStr, resolve_obj, resolve_str
from skills.api_executor import ApiExecutor
from skills.dataset_store import _typed_rows
from skills.csv_driver import cast_cell, parse_csv_dataset, parse_header, retype_rows


def _ex():
    return ApiExecutor()


# ── 表头后缀拆解 ──────────────────────────────────────────────────────────────

def test_header_without_suffix_is_untouched():
    """不带后缀的列必须回到纯文本，旧数据集的解析结果不能变。"""
    cols, types, renamed = parse_header(["uid", "pass"])
    assert cols == ["uid", "pass"]
    assert types == {}
    assert renamed == {}


def test_header_suffix_stripped_before_normalizing():
    """必须先剥后缀再规范化，否则 uid:int 会变成 uid_int，用户照着列名引用永远对不上。"""
    cols, types, _ = parse_header(["uid:int", "flag:BOOL"])
    assert cols == ["uid", "flag"]
    assert types == {"uid": "int", "flag": "bool"}


def test_header_illegal_name_with_suffix_renamed_to_original():
    cols, types, renamed = parse_header(["user-id:int"])
    assert cols == ["user_id"]
    assert types == {"user_id": "int"}
    # 提示里要出现用户真正写的那一列，而不是剥掉后缀的半截
    assert renamed == {"user-id:int": "user_id"}


def test_header_unknown_suffix_kept_as_plain_name():
    """只认白名单类型：data:bogus 这种列名不该被砍成 data。"""
    cols, types, _ = parse_header(["data:bogus"])
    assert cols == ["data_bogus"]
    assert types == {}


def test_header_colon_only_name_not_treated_as_type():
    cols, types, _ = parse_header([":int", "v:null"])
    assert cols[0] == "_int"
    assert types == {"v": "null"}


# ── 单元格转型 ────────────────────────────────────────────────────────────────

def test_cast_int_accepts_excel_float_text():
    assert cast_cell("42", "int") == (42, "")
    assert cast_cell("42.0", "int") == (42, "")
    value, err = cast_cell("1.5", "int")
    assert err and value == "1.5", "转型失败要留原文本，不能抹成 1"


def test_cast_empty_cell_keeps_empty_text():
    """空格子转成 0 是凭空造数据，必须原样留着。"""
    for t in ("int", "float", "bool", "json"):
        assert cast_cell("", t) == ("", ""), t


def test_cast_bool_variants():
    assert cast_cell("TRUE", "bool")[0] is True
    assert cast_cell("yes", "bool")[0] is True
    assert cast_cell("1", "bool")[0] is True
    assert cast_cell("off", "bool")[0] is False
    value, err = cast_cell("maybe", "bool")
    assert err and value == "maybe"


def test_cast_json_produces_real_structure():
    assert cast_cell('{"a":1}', "json")[0] == {"a": 1}
    assert cast_cell("[1,2]", "json")[0] == [1, 2]
    assert cast_cell("null", "json") == (None, "")
    value, err = cast_cell("{oops}", "json")
    assert err and value == "{oops}"


def test_cast_str_marks_literal():
    value, err = cast_cell("123", "str")
    assert err == ""
    assert isinstance(value, LiteralStr)
    assert value == "123"


def test_cast_null_suffix_maps_empty_like_texts_to_none():
    for text in ("", "\\N", "null", "NONE", "-"):
        assert cast_cell(text, "null")[0] is None, text
    assert cast_cell("bob", "null") == ("bob", "")


def test_cast_float():
    assert cast_cell("1.5", "float")[0] == 1.5
    value, err = cast_cell("abc", "float")
    assert err and value == "abc"


# ── 文件列 ────────────────────────────────────────────────────────────────────

def test_file_cell_accepts_id_and_refs():
    assert cast_cell("3", "file") == ("att:3", "")
    assert cast_cell("att:3", "file") == ("att:3", "")
    assert cast_cell("att:3:a.pdf", "file") == ("att:3:a.pdf", "")
    assert cast_cell("gen:2m", "file") == ("gen:2097152", "")


def test_file_cell_accepts_two_generated_file_functions():
    assert cast_cell("{{file_bytes(1024)}}", "file") == ("gen:1024", "")
    assert cast_cell("{{file_of_size('2m')}}", "file") == ("gen:2097152", "")
    assert cast_cell("{{file_of_size('2m','big.pdf')}}", "file")[0] == "gen:2097152:big.pdf"


def test_file_cell_rejects_other_placeholders_without_evaluating():
    """A7 的口子：文件列里写 {{env(PATH)}} 绝不能被求值，只能报“不是合法引用”。"""
    value, err = cast_cell("{{env(PATH)}}", "file")
    assert err and value == "{{env(PATH)}}"
    assert "/" not in str(value) and "\\" not in str(value)


def test_file_cell_rejects_bare_filename():
    value, err = cast_cell("report.xlsx", "file")
    assert err and value == "report.xlsx"


def test_file_cell_empty_means_no_file_for_that_row():
    assert cast_cell("", "file") == ("", "")


# ── 解析整表 ──────────────────────────────────────────────────────────────────

def test_parse_dataset_casts_typed_columns():
    ds = parse_csv_dataset("uid:int,code:str,cfg:json,note\n42,007,{\"a\":1},x\n")
    row = ds["rows"][0]
    assert row["uid"] == 42 and isinstance(row["uid"], int)
    assert row["code"] == "007" and isinstance(row["code"], LiteralStr)
    assert row["cfg"] == {"a": 1}
    assert row["note"] == "x"
    assert ds["types"] == {"uid": "int", "code": "str", "cfg": "json"}
    assert ds["cast_error_total"] == 0


def test_parse_dataset_reports_cast_errors_with_row_and_column():
    ds = parse_csv_dataset("uid:int\n42\nabc\n")
    assert ds["rows"][1]["uid"] == "abc"
    assert ds["cast_error_total"] == 1
    err = ds["cast_errors"][0]
    assert err["row"] == 2 and err["column"] == "uid" and "整数" in err["reason"]


def test_parse_dataset_cast_error_sample_is_capped():
    content = "uid:int\n" + "\n".join("x%s" % i for i in range(30)) + "\n"
    ds = parse_csv_dataset(content)
    assert ds["cast_error_total"] == 30
    assert len(ds["cast_errors"]) == 20


def test_parse_dataset_legacy_rows_stay_text():
    ds = parse_csv_dataset("uid,pass\n1,abc\n")
    assert ds["rows"] == [{"uid": "1", "pass": "abc"}]
    assert ds["types"] == {}


def test_retype_rows_restores_str_only():
    """int/bool/null 经 JSON 存读类型还在，只有 :str 需要执行前补回标记。"""
    rows = [{"a": "123", "b": 1}, {"a": "007", "b": 2}]
    out = retype_rows(rows, {"a": "str", "b": "int"})
    assert isinstance(out[0]["a"], LiteralStr) and out[0]["a"] == "123"
    assert out[0]["b"] == 1 and isinstance(out[0]["b"], int)
    assert retype_rows(rows, {}) is rows


def test_typed_rows_from_dataset_applies_str():
    from types import SimpleNamespace
    ds = SimpleNamespace(rows=[{"code": "007"}], types={"code": "str"})
    got = _typed_rows(ds)
    assert isinstance(got[0]["code"], LiteralStr)


# ── 大小与引用语法 ────────────────────────────────────────────────────────────

def test_parse_size_units():
    assert parse_size("1024") == 1024
    assert parse_size("512k") == 512 * 1024
    assert parse_size("2mb") == 2 * 1024 * 1024
    assert parse_size("1.5m") == int(1.5 * 1024 * 1024)
    assert parse_size("'2m'") == 2 * 1024 * 1024
    assert parse_size("abc") is None
    assert parse_size("0") is None


def test_ref_parsers():
    assert parse_ref("att:3:name.pdf") == 3
    assert parse_gen_ref("gen:2m:big.pdf") == (2 * 1024 * 1024, "big.pdf")
    assert parse_gen_ref("att:3") is None
    assert parse_gen_ref("gen:abc") is None


def test_is_file_ref_only_accepts_prefixed_refs():
    """裸数字不算文件引用：body 里的 "3" 该照旧当普通字段发出去。"""
    assert is_file_ref("att:3")
    assert is_file_ref("gen:1024")
    assert not is_file_ref("3")
    assert not is_file_ref("")
    assert not is_file_ref(None)
    assert not is_file_ref({"__file__": "att:3"})
    assert not is_file_ref("report.pdf")


def test_build_gen_ref_checks_cap():
    ref, err = build_gen_ref(["1024"])
    assert ref == "gen:1024" and err == ""
    ref, err = build_gen_ref(["999999g"])
    assert ref is None and "上限" in err
    ref, err = build_gen_ref([])
    assert ref is None and err


def test_generated_bytes_exact_size_and_guard():
    assert len(generated_bytes(1024)) == 1024
    assert generated_bytes(3) == b"ABC"
    try:
        generated_bytes(10 ** 12)
        raise AssertionError("超上限应抛错")
    except ValueError as e:
        assert "超出上限" in str(e)


def test_resolve_file_for_generated_ref():
    name, raw, mime = asyncio.run(resolve_file("gen:2048"))
    assert len(raw) == 2048 and name.endswith(".bin")
    assert mime == "application/octet-stream"
    name, raw, mime = asyncio.run(resolve_file("gen:2m:big.pdf"))
    assert name == "big.pdf" and mime == "application/pdf"


def test_resolve_file_invalid_ref_message_is_actionable():
    try:
        asyncio.run(resolve_file("report.pdf"))
        raise AssertionError("无效引用应抛错")
    except ValueError as e:
        assert "att:<id>" in str(e)


# ── 生成式文件函数 ────────────────────────────────────────────────────────────

def test_file_functions_return_refs():
    assert resolve_str("{{file_bytes(1024)}}") == "gen:1024"
    assert resolve_str("{{file_of_size('2m')}}") == "gen:2097152"


def test_file_function_keeps_placeholder_when_args_bad():
    """写错大小别静默变成空值发出去，原样保留占位符才能在报告里看出来。"""
    assert resolve_str("{{file_bytes(abc)}}") == "{{file_bytes(abc)}}"


# ── 解析器类型保真 ────────────────────────────────────────────────────────────

def test_whole_var_keeps_typed_value():
    assert resolve_str("{{var:uid}}", var_store={"uid": 42}) == 42
    assert resolve_str("{{var:flag}}", var_store={"flag": True}) is True
    assert resolve_str("{{var:v}}", var_store={"v": None}) is None
    assert resolve_str("{{var:cfg}}", var_store={"cfg": {"a": 1}}) == {"a": 1}


def test_whole_var_literal_str_is_not_retyped():
    """CSV 里 code:str 的值 007 不能被推断成数字，这正是后缀的意义。"""
    got = resolve_str("{{var:code}}", var_store={"code": LiteralStr("007")})
    assert got == "007" and isinstance(got, str) and not isinstance(got, LiteralStr)
    assert resolve_str("{{var:code}}", var_store={"code": LiteralStr("123")}) == "123"


def test_whole_var_plain_text_still_inferred_for_backward_compatibility():
    assert resolve_str("{{var:count}}", var_store={"count": "42"}) == 42


def test_embedded_typed_values_use_json_literals():
    """混合写法只能发文本，但要发 JSON 写法而不是 Python 写法。"""
    assert resolve_str("t={{var:flag}}", var_store={"flag": True}) == "t=true"
    assert resolve_str("t={{var:v}}", var_store={"v": None}) == "t="
    assert resolve_str("t={{var:cfg}}", var_store={"cfg": {"a": 1}}) == 't={"a": 1}'


def test_resolve_obj_carries_types_through_body():
    body = resolve_obj({"page": "{{var:page}}", "code": "{{var:code}}",
                        "cfg": "{{var:cfg}}"},
                       var_store={"page": 3, "code": LiteralStr("007"), "cfg": [1, 2]})
    assert body == {"page": 3, "code": "007", "cfg": [1, 2]}


def test_path_uses_typed_value_as_text():
    """path 拼接要能把 int 变量当文本用（执行器里 _as_str 负责这步）。"""
    from skills.api_executor import _as_str
    assert _as_str(resolve_str("/api/user/{{var:uid}}", var_store={"uid": 1001})) \
        == "/api/user/1001"


def test_file_column_value_survives_resolution_as_ref():
    """doc:file 列解析后仍是引用字符串，multipart 才认得出它是文件。"""
    got = resolve_str("{{var:doc}}", var_store={"doc": "att:3"})
    assert got == "att:3" and is_file_ref(got)


def test_a7_values_still_not_evaluated_with_str_type():
    resolve_str("x", var_store={})   # 先触发一次模块内哨兵机制，确保没副作用
    got = resolve_str("{{var:cell}}", var_store={"cell": LiteralStr("{{env(PATH)}}")})
    assert got == "{{env(PATH)}}"


# ── multipart 组装吃下两种引用 ────────────────────────────────────────────────

def test_multipart_string_ref_reads_attachment():
    async def fake_read(att_id):
        return ("原始名.png", b"PNGDATA", "image/png")

    with patch("skills.attachment_store.read_bytes", fake_read):
        data, files = asyncio.run(_ex()._build_multipart({"desc": "d", "doc": "att:7"}))
    assert data == {"desc": "d"}
    assert files == {"doc": ("原始名.png", b"PNGDATA", "image/png")}


def test_multipart_generated_ref_builds_file_without_attachment_lib():
    _data, files = asyncio.run(_ex()._build_multipart({"doc": "gen:1024"}))
    name, raw, mime = files["doc"]
    assert len(raw) == 1024 and name.endswith(".bin")
    assert mime == "application/octet-stream"


def test_multipart_dict_form_can_generate_too():
    _d, files = asyncio.run(_ex()._build_multipart(
        {"doc": {"__file__": "gen:1k", "filename": "big.pdf"}}))
    assert files["doc"][0] == "big.pdf"
    assert len(files["doc"][1]) == 1024
    assert files["doc"][2] == "application/pdf"


def test_multipart_empty_file_cell_is_plain_field():
    data, files = asyncio.run(_ex()._build_multipart({"doc": ""}))
    assert data == {"doc": ""} and files == {}


def test_multipart_bad_string_ref_names_the_field():
    try:
        asyncio.run(_ex()._build_multipart({"avatar": "att:abc"}))
        raise AssertionError("坏引用应抛错")
    except ValueError as e:
        assert "avatar" in str(e) and "无效" in str(e)
