"""
param_resolver 单元测试
覆盖：变量替换、内置函数、自定义脚本函数、递归解析
"""
import pytest
import re


# ── 测试 _apply_fn 内置函数 ────────────────────────────────────────────────────

def test_apply_fn_timestamp():
    from skills.param_resolver import _apply_fn
    result = _apply_fn("timestamp", "")
    assert result.isdigit()
    assert int(result) > 1_700_000_000   # 2023 年后


def test_apply_fn_timestamp_ms():
    from skills.param_resolver import _apply_fn
    result = _apply_fn("timestamp_ms", "")
    assert result.isdigit()
    assert int(result) > 1_700_000_000_000


def test_apply_fn_uuid():
    from skills.param_resolver import _apply_fn
    result = _apply_fn("uuid", "")
    assert re.match(r"[0-9a-f-]{36}", result)


def test_apply_fn_random_int_default():
    from skills.param_resolver import _apply_fn
    result = _apply_fn("random_int", "")
    assert 0 <= int(result) <= 9999


def test_apply_fn_random_int_range():
    from skills.param_resolver import _apply_fn
    for _ in range(20):
        result = int(_apply_fn("random_int", "5, 10"))
        assert 5 <= result <= 10


def test_apply_fn_random_str_default():
    from skills.param_resolver import _apply_fn
    result = _apply_fn("random_str", "")
    assert len(result) == 8
    assert result.isalnum()


def test_apply_fn_random_str_length():
    from skills.param_resolver import _apply_fn
    result = _apply_fn("random_str", "16")
    assert len(result) == 16


def test_apply_fn_random_phone():
    from skills.param_resolver import _apply_fn
    result = _apply_fn("random_phone", "")
    assert len(result) == 11
    assert result.isdigit()


def test_apply_fn_base64():
    from skills.param_resolver import _apply_fn
    import base64
    result = _apply_fn("base64", "hello")
    assert result == base64.b64encode(b"hello").decode()


def test_apply_fn_md5():
    from skills.param_resolver import _apply_fn
    import hashlib
    result = _apply_fn("md5", "hello")
    assert result == hashlib.md5(b"hello").hexdigest()


def test_apply_fn_upper():
    from skills.param_resolver import _apply_fn
    assert _apply_fn("upper", "hello") == "HELLO"


def test_apply_fn_lower():
    from skills.param_resolver import _apply_fn
    assert _apply_fn("lower", "WORLD") == "world"


def test_apply_fn_unknown():
    from skills.param_resolver import _apply_fn
    result = _apply_fn("nonexistent_fn", "arg1")
    assert "nonexistent_fn" in result   # 原样保留占位符


# ── 测试 resolve_str 变量替换 ─────────────────────────────────────────────────

def test_resolve_str_no_placeholder():
    from skills.param_resolver import resolve_str
    assert resolve_str("hello world") == "hello world"


def test_resolve_str_local_var():
    from skills.param_resolver import resolve_str
    result = resolve_str("{{var:token}}", var_store={"token": "abc123"})
    assert result == "abc123"


def test_resolve_str_local_var_missing():
    from skills.param_resolver import resolve_str
    result = resolve_str("{{var:missing}}", var_store={})
    assert "missing" in result   # 未找到则原样保留


def test_resolve_str_builtin_fn():
    from skills.param_resolver import resolve_str
    result = resolve_str("{{uuid()}}")
    assert re.match(r"[0-9a-f-]{36}", str(result))


def test_resolve_str_mixed():
    from skills.param_resolver import resolve_str
    result = resolve_str("Bearer {{var:token}}", var_store={"token": "my_token"})
    assert result == "Bearer my_token"


def test_resolve_str_json_type_inference():
    """整体是占位符时应做类型推断：返回 int 而非字符串。"""
    from skills.param_resolver import resolve_str
    result = resolve_str("{{var:count}}", var_store={"count": "42"})
    # resolve_str 对整体占位符做 json.loads，"42" → 42
    assert result == 42


def test_resolve_str_no_inference_when_mixed():
    """混合字符串不做类型推断，保持字符串。"""
    from skills.param_resolver import resolve_str
    result = resolve_str("count={{var:count}}", var_store={"count": "42"})
    assert result == "count=42"
    assert isinstance(result, str)


# ── 容器保真：JSON 文本字符串不能被转成对象/数组 ────────────────────────
# 实测事故：② 提取的 content 是 JSON 格式文本，③ 的 userPrompt 整体引用它时
# 被 json.loads 转成 dict 发出去，服务端按字符串校验报 Invalid Parameter。

def test_whole_var_json_object_text_stays_string():
    from skills.param_resolver import resolve_str
    content = '{\n  "seo_title": "x",\n  "meta_description": "y"\n}'
    result = resolve_str("{{var:dev_content}}", var_store={"dev_content": content})
    assert isinstance(result, str)
    assert result == content


def test_whole_var_json_array_text_stays_string():
    from skills.param_resolver import resolve_str
    result = resolve_str("{{var:ids}}", var_store={"ids": '[1, 2, 3]'})
    assert result == "[1, 2, 3]"


def test_whole_var_scalar_inference_kept():
    """标量转型是旧行为（CSV page=123 当数字发），容器保真不能波及它。"""
    from skills.param_resolver import resolve_str
    assert resolve_str("{{var:n}}", var_store={"n": "42"}) == 42
    assert resolve_str("{{var:b}}", var_store={"b": "true"}) is True


def test_whole_var_with_spaces_json_text_stays_string():
    """前后带空格不走快通道，通用路径的推断也须同口径保真。"""
    from skills.param_resolver import resolve_str
    content = '{"a": 1}'
    result = resolve_str(" {{var:c}} ", var_store={"c": content})
    assert isinstance(result, str)
    assert content in result


def test_typed_dict_value_passes_through():
    """:json 类型列存的就是 dict，整体引用时按原类型传，不受容器保真影响。"""
    from skills.param_resolver import resolve_str
    cfg = {"a": 1}
    assert resolve_str("{{var:cfg}}", var_store={"cfg": cfg}) == cfg


# ── 测试 resolve_obj 递归解析 ─────────────────────────────────────────────────

def test_resolve_obj_dict():
    from skills.param_resolver import resolve_obj
    obj = {"key": "{{var:name}}", "nested": {"val": "{{var:x}}"}}
    result = resolve_obj(obj, var_store={"name": "alice", "x": "99"})
    assert result == {"key": "alice", "nested": {"val": 99}}


def test_resolve_obj_list():
    from skills.param_resolver import resolve_obj
    obj = ["{{var:a}}", "{{var:b}}", "plain"]
    result = resolve_obj(obj, var_store={"a": "1", "b": "2"})
    assert result == [1, 2, "plain"]


def test_resolve_obj_passthrough():
    from skills.param_resolver import resolve_obj
    assert resolve_obj(42) == 42
    assert resolve_obj(None) is None
    assert resolve_obj(True) is True


# ── 变量值不被二次求值（A7）─────────────────────────────────────────────────
# 数据集入库共享后，CSV 单元格就成了别人写的文件。要是单元格里写 {{env(PATH)}}
# 会被真的求值，数据文件等于半个脚本，能顺着读到服务器环境变量。

def test_var_value_env_not_evaluated():
    import os
    from skills.param_resolver import resolve_str
    os.environ["A7_LEAK_PROBE"] = "should-not-appear"
    result = resolve_str("{{var:cell}}", var_store={"cell": "{{env(A7_LEAK_PROBE)}}"})
    assert result == "{{env(A7_LEAK_PROBE)}}"
    assert "should-not-appear" not in str(result)


def test_var_value_gvar_not_evaluated():
    from skills.param_resolver import resolve_str, _gvar_cache
    _gvar_cache["token"] = "SECRET"
    try:
        result = resolve_str("t={{var:cell}}", var_store={"cell": "{{gvar:token}}"})
        assert result == "t={{gvar:token}}"
    finally:
        _gvar_cache.pop("token", None)


def test_var_value_nested_var_not_evaluated():
    from skills.param_resolver import resolve_str
    result = resolve_str("{{var:a}}", var_store={"a": "{{var:b}}", "b": "real"})
    assert result == "{{var:b}}"


def test_fn_args_still_receive_var_value():
    """函数入参里的变量必须落地成真实值，不能把哨兵哈希出去。

    {{md5({{var:pwd}})}} 是能用的写法，改成延后写回时最容易在这里翻车，
    而且错了以后服务端只是“签名不对”，很难联想到解析器。
    """
    import hashlib
    from skills.param_resolver import resolve_str
    result = resolve_str("{{md5({{var:pwd}})}}", var_store={"pwd": "hunter2"})
    assert result == hashlib.md5(b"hunter2").hexdigest()


def test_custom_fn_args_receive_var_value():
    from skills.param_resolver import resolve_str
    scripts = [{"name": "echo", "code": "result = args[0] if args else ''"}]
    result = resolve_str("{{echo({{var:v}})}}", var_store={"v": "hi"}, custom_scripts=scripts)
    assert result == "hi"


def test_no_sentinel_leaks_into_output():
    from skills.param_resolver import resolve_str
    weird = "a\x00b#c0#\x00d"
    result = resolve_str("{{var:p}}", var_store={"p": weird})
    assert result == weird


def test_plain_text_var_value_unchanged():
    from skills.param_resolver import resolve_str
    assert resolve_str("{{var:a}}-{{var:b}}", var_store={"a": "x", "b": "y"}) == "x-y"


# ── 测试 _exec_custom_fn 自定义脚本 ──────────────────────────────────────────

def test_custom_fn_named_function():
    from skills.param_resolver import _exec_custom_fn
    scripts = [{"name": "add", "code": "def add(*args): return int(args[0]) + int(args[1])"}]
    result = _exec_custom_fn("add", "3, 4", scripts)
    assert result == "7"


def test_custom_fn_result_variable():
    from skills.param_resolver import _exec_custom_fn
    scripts = [{"name": "greet", "code": "result = 'hello'"}]
    result = _exec_custom_fn("greet", "", scripts)
    assert result == "hello"


def test_custom_fn_not_found():
    from skills.param_resolver import _exec_custom_fn
    result = _exec_custom_fn("missing", "", [])
    assert result is None


def test_custom_fn_error():
    from skills.param_resolver import _exec_custom_fn
    scripts = [{"name": "bad", "code": "raise ValueError('oops')"}]
    result = _exec_custom_fn("bad", "", scripts)
    assert result is None   # 出错时返回 None，不抛出


# ── 提取整个对象作下游入参（set_global_var 序列化 + to_json 函数）─────────────
# 背景：接口提取 $.result 得到完整 dict，局部变量池本就原样保留；但
# scope=global 时 str(dict) 落出 Python repr（单引号）坑下游 gvar 替换，
# 且下游接口要「JSON 字符串」入参时没有现成函数可用。

def test_set_global_var_dict_stores_valid_json():
    import json
    from skills.param_resolver import set_global_var, get_global_var, evict_global_var
    obj = {"comments": [{"id": 1, "ok": True, "note": None}], "total": 2}
    try:
        set_global_var("__probe_obj", obj)
        text = get_global_var("__probe_obj")
        assert isinstance(text, str)
        assert "'" not in text            # 不能是 Python repr 的单引号
        assert json.loads(text) == obj    # 下游按 JSON 能完整还原
    finally:
        evict_global_var("__probe_obj")


def test_set_global_var_scalars_use_json_literals():
    from skills.param_resolver import set_global_var, get_global_var, evict_global_var
    try:
        for name, val, expect in (("__p_b", True, "true"), ("__p_n", None, ""), ("__p_i", 42, "42")):
            set_global_var(name, val)
            assert get_global_var(name) == expect
    finally:
        for name in ("__p_b", "__p_n", "__p_i"):
            evict_global_var(name)


def test_to_json_whole_var_object_returns_json_string():
    import json
    from skills.param_resolver import resolve_str
    obj = {"comments": ["好评", "差评"], "stats": {"total": 2}}
    result = resolve_str("{{to_json({{var:pre_result}})}}", var_store={"pre_result": obj})
    assert isinstance(result, str)        # 字符串入参，不是对象
    assert json.loads(result) == obj


def test_to_json_mixed_text_inlines_json():
    from skills.param_resolver import resolve_str
    result = resolve_str("参考数据：{{to_json({{var:o}})}} 请分析",
                         var_store={"o": {"a": 1, "b": 2}})
    assert result == '参考数据：{"a": 1, "b": 2} 请分析'


def test_to_json_plain_text_gets_quoted():
    import json
    from skills.param_resolver import _apply_fn
    out = _apply_fn("to_json", 'hello "world"')
    assert json.loads(out) == 'hello "world"'


def test_to_json_in_builtin_catalog():
    from skills.param_resolver import BUILTIN_FUNCTIONS
    assert any("to_json" in f["value"] for f in BUILTIN_FUNCTIONS)


# ── RAW_ARGS 原始入参模式：长 JSON 入参不拆逗号、不丢空格 ──────────────────────
# 背景：默认逗号拆参 + strip 拼回会丢掉字符串值里「逗号后的空格」，
# 校验器提示词要求精确数字符，文本被改坏会误判 LENGTH。

def test_raw_args_script_receives_unsplit_text():
    from skills.param_resolver import _exec_custom_fn
    scripts = [{"name": "echo_raw", "code": "RAW_ARGS = True\ndef echo_raw(*args): return args[0]"}]
    text = '{"a": "hello, world", "b": [1, 2]}'
    assert _exec_custom_fn("echo_raw", text, scripts) == text   # 逗号与空格原样保留


def test_raw_args_default_split_behavior_unchanged():
    from skills.param_resolver import _exec_custom_fn
    scripts = [{"name": "join3", "code": "def join3(*args): return '|'.join(args)"}]
    assert _exec_custom_fn("join3", "a, b ,c", scripts) == "a|b|c"   # 旧拆参行为不变


def test_raw_args_empty_args_still_empty():
    from skills.param_resolver import _exec_custom_fn
    scripts = [{"name": "cnt", "code": "RAW_ARGS = True\ndef cnt(*args): return len(args)"}]
    assert _exec_custom_fn("cnt", "  ", scripts) == "0"


def test_raw_args_end_to_end_via_resolve_str():
    import json
    from skills.param_resolver import resolve_str
    # 模拟校验链：字典变量展开成 JSON 文本后进函数，字符串值里的逗号+空格必须完整
    scripts = [{"name": "wrap", "code": "RAW_ARGS = True\ndef wrap(*args): return args[0]"}]
    obj = {"text": "modeled, printed separately and assembled.", "n": 1}
    out = resolve_str("{{wrap({{var:o}})}}", var_store={"o": obj}, custom_scripts=scripts)
    assert isinstance(out, str)
    assert json.loads(out) == obj
    assert "modeled, printed" in out


def test_raw_args_two_vars_with_separator():
    """校验链实际写法：两个 JSON 变量用分隔标记隔开进同一个 RAW_ARGS 函数。

    注意分隔符常量必须定义在函数内：沙箱 exec 的模块级变量落在 local_vars，
    函数体查全局走 safe_globals，模块级常量会 NameError。
    """
    import json
    from skills.param_resolver import resolve_str
    code = (
        "RAW_ARGS = True\n"
        "def bundle(*args):\n"
        "    SEP = '@@SPLIT@@'\n"
        "    head, tail = args[0].split(SEP, 1)\n"
        "    return json.dumps({'case': json.loads(head), 'generated': json.loads(tail)}, ensure_ascii=False)\n"
    )
    scripts = [{"name": "bundle", "code": code}]
    case = {"caseId": "c1", "title": "A, B"}
    gen = {"seo_title": "x | y", "summary": "modeled, printed"}
    out = resolve_str("{{bundle({{var:c}}@@SPLIT@@{{var:g}})}}",
                      var_store={"c": case, "g": gen}, custom_scripts=scripts)
    assert json.loads(out) == {"case": case, "generated": gen}


# ── to_array：函数结果显式转真数组（仅整值占位符）─────────────────────────
# 背景：_infer_json 只转标量，函数返回的 JSON 数组文本默认保持字符串；
# body 里需要数组的字段（如 images）必须显式 to_array 才能拿到真 list。

def test_to_array_whole_value_returns_real_list():
    from skills.param_resolver import resolve_str
    scripts = [{"name": "mk", "code": "def mk(*args): return '[\"a\", \"b\"]'"}]
    out = resolve_str("{{to_array({{mk()}})}}", custom_scripts=scripts)
    assert isinstance(out, list)
    assert out == ["a", "b"]


def test_to_array_urls_from_dict_var():
    # 模拟 images 链路：dict 变量 → 脚本取 URL 列表（cover 在前）→ to_array 转真数组
    import json
    from skills.param_resolver import resolve_str
    code = (
        "RAW_ARGS = True\n"
        "def urls(*args):\n"
        "    data = json.loads(args[0])\n"
        "    out = [data['cover']['url']] + [im['url'] for im in data.get('images', [])]\n"
        "    return json.dumps(out)\n"
    )
    scripts = [{"name": "urls", "code": code}]
    obj = {"cover": {"url": "https://cdn/x/c.webp"},
           "images": [{"url": "https://cdn/x/1.webp"}, {"url": "https://cdn/x/2.webp"}]}
    out = resolve_str("{{to_array({{urls({{var:pre}})}})}}",
                      var_store={"pre": obj}, custom_scripts=scripts)
    assert out == ["https://cdn/x/c.webp", "https://cdn/x/1.webp", "https://cdn/x/2.webp"]


def test_to_array_invalid_json_falls_back_empty():
    from skills.param_resolver import resolve_str
    scripts = [{"name": "bad", "code": "def bad(*args): return 'not json'"}]
    assert resolve_str("{{to_array({{bad()}})}}", custom_scripts=scripts) == []


def test_to_array_non_array_json_falls_back_empty():
    from skills.param_resolver import resolve_str
    scripts = [{"name": "num", "code": "def num(*args): return '42'"}]
    assert resolve_str("{{to_array({{num()}})}}", custom_scripts=scripts) == []


def test_to_array_mixed_text_stays_text():
    from skills.param_resolver import resolve_str
    scripts = [{"name": "mk", "code": "def mk(*args): return '[1, 2]'"}]
    out = resolve_str("前缀{{to_array({{mk()}})}}", custom_scripts=scripts)
    assert out == "前缀[1, 2]"          # 非整值不转型，内联文本


def test_to_array_via_resolve_obj_body_images():
    from skills.param_resolver import resolve_obj
    scripts = [{"name": "mk", "code": "def mk(*args): return '[\"https://a/1.webp\"]'"}]
    body = {"images": "{{to_array({{mk()}})}}", "userPrompt": "x"}
    out = resolve_obj(body, None, scripts)
    assert out["images"] == ["https://a/1.webp"]   # body 里落的是真数组
    assert out["userPrompt"] == "x"


def test_to_array_in_builtin_catalog():
    from skills.param_resolver import BUILTIN_FUNCTIONS
    assert any("to_array" in f["value"] for f in BUILTIN_FUNCTIONS)
