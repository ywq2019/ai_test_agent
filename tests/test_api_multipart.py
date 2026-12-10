"""
期 2 回归：multipart 请求体组装 + header/response_size 断言 + 报告不落二进制。

不依赖 pytest 插件，全部用纯函数 / asyncio.run + patch，可在无 pytest 环境直接执行。
"""
import asyncio
from unittest.mock import MagicMock, patch

import skills.api_executor as _exec_mod
from skills.api_executor import ApiExecutor


def _ex():
    return ApiExecutor()


def _make_resp(status_code=200, json_data=None, text="", headers=None, content=None):
    """最小化假 httpx.Response。headers 传 dict，未传时给一个空 Headers 语义的 mock。"""
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    if content is not None:
        resp.content = content
    else:
        resp.content = (text or "").encode("utf-8")
    hdrs = headers or {}
    resp.headers.get.side_effect = lambda k, d=None: hdrs.get(k.lower(), d)
    resp.headers.keys.side_effect = lambda: list(hdrs.keys())
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = Exception("not json")
    return resp


# ── _build_multipart：普通字段 ────────────────────────────────────────────────

def test_build_multipart_plain_fields():
    data, files = asyncio.run(_ex()._build_multipart({"name": "bob", "age": 3, "note": None}))
    assert data == {"name": "bob", "age": "3", "note": ""}
    assert files == {}


def test_build_multipart_empty_body():
    ex = _ex()
    assert asyncio.run(ex._build_multipart(None)) == ({}, {})
    assert asyncio.run(ex._build_multipart({})) == ({}, {})


def test_build_multipart_structured_value_becomes_json_string():
    """dict/list 在 multipart 里只能按文本发，转 JSON 字符串而不是 repr。"""
    data, files = asyncio.run(_ex()._build_multipart({"meta": {"a": 1}, "tags": ["x"]}))
    assert data["meta"] == '{"a": 1}'
    assert data["tags"] == '["x"]'
    assert files == {}


def test_build_multipart_rejects_non_dict():
    try:
        asyncio.run(_ex()._build_multipart("[1,2]"))
        raise AssertionError("非键值结构必须报错")
    except ValueError as e:
        assert "键值结构" in str(e)


# ── _build_multipart：文件字段 ────────────────────────────────────────────────

def test_build_multipart_reads_attachment_bytes():
    async def fake_read(att_id):
        assert att_id == 7
        return ("原始名.png", b"PNGDATA", "image/png")

    with patch("skills.attachment_store.read_bytes", fake_read):
        data, files = asyncio.run(
            _ex()._build_multipart({"desc": "d", "file": {"__file__": "att:7"}})
        )
    assert data == {"desc": "d"}
    assert files == {"file": ("原始名.png", b"PNGDATA", "image/png")}


def test_build_multipart_file_field_can_override_filename_and_type():
    async def fake_read(att_id):
        return ("stored.bin", b"x", "application/octet-stream")

    with patch("skills.attachment_store.read_bytes", fake_read):
        _data, files = asyncio.run(_ex()._build_multipart({
            "f": {"__file__": "att:1", "filename": "报告.pdf", "content_type": "application/pdf"}
        }))
    assert files["f"] == ("报告.pdf", b"x", "application/pdf")


def test_build_multipart_invalid_ref_reports_field_name():
    try:
        asyncio.run(_ex()._build_multipart({"avatar": {"__file__": "att:abc"}}))
        raise AssertionError("无效引用必须报错")
    except ValueError as e:
        assert "avatar" in str(e) and "无效" in str(e)


def test_build_multipart_missing_attachment_propagates_error():
    async def fake_read(att_id):
        raise ValueError("附件 #9 不存在，请重新在附件库中选择")

    with patch("skills.attachment_store.read_bytes", fake_read):
        try:
            asyncio.run(_ex()._build_multipart({"f": {"__file__": "att:9"}}))
            raise AssertionError("附件丢失应抛错")
        except ValueError as e:
            assert "附件 #9" in str(e)


# ── _run_case：multipart 端到端（不联网）──────────────────────────────────────

class _FakeClient:
    def __init__(self, json_data=None):
        self.calls = []
        self._json = json_data if json_data is not None else {"code": 0}

    async def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return _make_resp(200, self._json, headers={"content-type": "application/json"},
                          text='{"code":0}')

    async def aclose(self):
        pass


def test_run_case_multipart_strips_content_type_and_sends_files():
    """boundary 必须交给 httpx 生成，手写 Content-Type 会让整个请求体报废。"""
    async def fake_read(att_id):
        return ("a.txt", b"hello", "text/plain")

    ex = _ex()
    client = _FakeClient()
    case = {
        "id": 1, "name": "上传", "method": "POST", "path": "/upload",
        "body_type": "multipart",
        "body": {"kind": "avatar", "f": {"__file__": "att:3"}},
        "assertions": [{"type": "status_code", "expected": 200}],
    }
    headers = {"Content-Type": "application/json", "X-Trace": "keep"}
    with patch("skills.attachment_store.read_bytes", fake_read):
        r = asyncio.run(ex._run_case(client, "http://svc", case, headers, {}, var_store={}))

    assert r["status"] == "passed", r.get("error")
    kwargs = client.calls[0][2]
    assert kwargs["files"] == {"f": ("a.txt", b"hello", "text/plain")}
    assert kwargs["data"] == {"kind": "avatar"}
    lowered = {k.lower() for k in kwargs["headers"]}
    assert "content-type" not in lowered, "multipart 不能带 Content-Type"
    assert "x-trace" in lowered, "其它请求头要保留"


def test_run_case_multipart_error_becomes_case_failure_not_500():
    async def fake_read(att_id):
        raise ValueError("附件 #5 的文件已丢失")

    ex = _ex()
    case = {"id": 2, "name": "上传", "method": "POST", "path": "/u",
            "body_type": "multipart", "body": {"f": {"__file__": "att:5"}}}
    client = _FakeClient()
    with patch("skills.attachment_store.read_bytes", fake_read):
        r = asyncio.run(ex._run_case(client, "http://svc", case, {}, {}, var_store={}))
    assert r["status"] == "failed"
    assert "附件 #5" in r["error"]
    assert client.calls == [], "组装失败时不应发出请求"


def test_run_case_json_body_still_keeps_content_type():
    """非 multipart 分支不受影响，Content-Type 原样保留。"""
    ex = _ex()
    client = _FakeClient()
    case = {"id": 3, "name": "登录", "method": "POST", "path": "/login",
            "body_type": "json", "body": {"u": "a"},
            "assertions": [{"type": "status_code", "expected": 200}]}
    asyncio.run(ex._run_case(client, "http://svc", case,
                             {"Content-Type": "application/json"}, {}, var_store={}))
    assert client.calls[0][2]["headers"].get("Content-Type") == "application/json"
    assert "files" not in client.calls[0][2]


# ── _preview_of：报告不落二进制 ───────────────────────────────────────────────

def test_preview_of_json_truncated_over_limit():
    ex = _ex()
    # 未超 200000 上限：原样返回，前端能完整显示（含长 content 正文）
    resp = _make_resp(200, {}, text="x" * 6000,
                      headers={"content-type": "application/json;charset=utf-8"})
    assert ex._preview_of(resp) == "x" * 6000
    # 超上限：截断到 200000 并带可读的截断标记
    big = _make_resp(200, {}, text="y" * 200001,
                     headers={"content-type": "application/json;charset=utf-8"})
    p = ex._preview_of(big)
    assert p == "y" * 200000 + "…（响应过长，预览已截断）"


def test_preview_of_binary_keeps_metadata_only():
    ex = _ex()
    resp = _make_resp(200, text="", headers={"content-type": "image/png"},
                      content=b"\x89PNG" * 100)
    p = ex._preview_of(resp)
    assert "二进制响应" in p and "image/png" in p and "400" in p
    assert "PNG" not in p, "二进制内容不能进报告"


def test_preview_of_pdf_and_stream_are_binary():
    ex = _ex()
    for ctype in ("application/pdf", "application/octet-stream", "video/mp4"):
        resp = _make_resp(200, headers={"content-type": ctype}, content=b"raw")
        assert "二进制响应" in ex._preview_of(resp), ctype


def test_preview_of_csv_is_text():
    """csv 虽是 application/* 但确实是文本，要正常给预览。"""
    ex = _ex()
    resp = _make_resp(200, text="a,b\n1,2", headers={"content-type": "text/csv"})
    assert ex._preview_of(resp) == "a,b\n1,2"


def test_preview_of_undecodable_text():
    """声明是文本但实际解不开（如 GBK 页面标了 utf-8），要降级而不是整条用例炸掉。"""
    class _BadText:
        headers = {"content-type": "text/html"}

        @property
        def text(self):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    assert _ex()._preview_of(_BadText()) == "[响应文本解码失败，已省略]"


def test_preview_of_missing_content_type_falls_back_to_text():
    ex = _ex()
    resp = _make_resp(200, text="plain body")
    assert ex._preview_of(resp) == "plain body"


# ── _eval_header ──────────────────────────────────────────────────────────────

_H = {"content-type": "application/json", "content-disposition": 'attachment; filename="a.pdf"'}


def test_eval_header_equals():
    ex = _ex()
    ok = ex._eval_header(_make_resp(headers=dict(_H)),
                         {"type": "header", "name": "content-type", "expected": "application/json"})
    assert ok["passed"] is True and ok["type"] == "header"
    bad = ex._eval_header(_make_resp(headers=dict(_H)),
                          {"type": "header", "name": "content-type", "expected": "text/plain"})
    assert bad["passed"] is False


def test_eval_header_case_insensitive_name():
    ex = _ex()
    r = ex._eval_header(_make_resp(headers=dict(_H)),
                        {"type": "header", "name": "Content-Type", "match_type": "exists"})
    assert r["passed"] is True


def test_eval_header_contains():
    ex = _ex()
    r = ex._eval_header(_make_resp(headers=dict(_H)),
                        {"type": "header", "name": "content-disposition",
                         "match_type": "contains", "expected": "FILENAME="})
    assert r["passed"] is True, "contains 应忽略大小写"


def test_eval_header_exists_and_not_exists():
    ex = _ex()
    resp = _make_resp(headers=dict(_H))
    assert ex._eval_header(resp, {"type": "header", "name": "x-token",
                                  "match_type": "exists"})["passed"] is False
    assert ex._eval_header(resp, {"type": "header", "name": "x-token",
                                  "match_type": "not_exists"})["passed"] is True


def test_eval_header_missing_lists_real_headers():
    ex = _ex()
    r = ex._eval_header(_make_resp(headers=dict(_H)),
                        {"type": "header", "name": "x-token", "expected": "1"})
    assert r["passed"] is False
    assert "不存在" in r["error"] and "content-type" in r["error"]


def test_eval_header_regex_and_bad_regex():
    ex = _ex()
    r = ex._eval_header(_make_resp(headers=dict(_H)),
                        {"type": "header", "name": "content-disposition",
                         "match_type": "regex", "expected": r'filename="(\w+)\.pdf"'})
    assert r["passed"] is True
    bad = ex._eval_header(_make_resp(headers=dict(_H)),
                          {"type": "header", "name": "content-disposition",
                           "match_type": "regex", "expected": "([unclosed"})
    assert bad["passed"] is False and "正则表达式错误" in bad["error"]


def test_eval_header_requires_name():
    ex = _ex()
    r = ex._eval_header(_make_resp(headers={}), {"type": "header", "expected": "x"})
    assert r["passed"] is False and "未填写" in r["error"]


def test_eval_header_supports_path_as_alias():
    ex = _ex()
    r = ex._eval_header(_make_resp(headers=dict(_H)),
                        {"type": "header", "path": "content-type", "match_type": "exists"})
    assert r["passed"] is True


# ── _eval_response_size ───────────────────────────────────────────────────────

def _sz(content, op, expected):
    return _ex()._eval_response_size(
        _make_resp(content=content, headers={"content-type": "application/octet-stream"}),
        {"type": "response_size", "op": op, "expected": expected})


def test_eval_response_size_operators():
    assert _sz(b"12345", "<=", 5)["passed"] is True
    assert _sz(b"12345", "<", 5)["passed"] is False
    assert _sz(b"12345", ">=", 5)["passed"] is True
    assert _sz(b"12345", ">", 5)["passed"] is False
    assert _sz(b"12345", "==", 5)["passed"] is True
    assert _sz(b"12345", "!=", 5)["passed"] is False
    assert _sz(b"12345", "==", 5)["actual_bytes"] == 5


def test_eval_response_size_empty_body():
    assert _sz(b"", "<=", 0)["passed"] is True
    assert _sz(b"", ">", 0)["passed"] is False


def test_eval_response_size_defaults_to_lte():
    r = _ex()._eval_response_size(_make_resp(content=b"abc"),
                                  {"type": "response_size", "expected": 10})
    assert r["op"] == "<=" and r["passed"] is True


def test_eval_response_size_non_numeric_expected():
    r = _sz(b"ab", "<=", "abc")
    assert r["passed"] is False and "不是数字" in r["error"]


def test_eval_response_size_unknown_operator():
    r = _sz(b"ab", "~=", 1)
    assert r["passed"] is False and "不支持的比较符" in r["error"]


# ── _run_assertions 分派 ──────────────────────────────────────────────────────

def test_run_assertions_dispatches_new_types():
    ex = _ex()
    resp = _make_resp(200, headers=dict(_H), content=b"12345")
    results = ex._run_assertions(resp, 10, [
        {"type": "header", "name": "content-type", "match_type": "contains", "expected": "json"},
        {"type": "response_size", "op": "<=", "expected": 10},
    ])
    assert [r["type"] for r in results] == ["header", "response_size"]
    assert all(r["passed"] for r in results)


def test_run_assertions_new_type_failure_shows_chinese_error():
    """失败信息要在报告的 error 字段里可读，不能只剩 'header: 期望 None 实际 None'。"""
    ex = _ex()
    client = _FakeClient()
    case = {"id": 9, "name": "下载", "method": "GET", "path": "/f",
            "assertions": [
                {"type": "header", "name": "content-disposition", "expected": "inline"},
                {"type": "response_size", "op": ">", "expected": 999999},
            ]}
    r = asyncio.run(ex._run_case(client, "http://svc", case, {}, {}, var_store={}))
    assert r["status"] == "failed"
    assert "响应头 content-disposition" in r["error"]
    assert "响应体大小 期望 > 999999 字节" in r["error"]


# ── 真实 httpx 契约验证（不联网，只组包）──────────────────────────────

def test_httpx_encodes_our_multipart_kwargs():
    """用真 httpx 组装请求，确认 data+files 的写法能生成带 boundary 的 multipart 体。

    这条是整个 multipart 能力的地基：只要 httpx 改了 files 的参数形式，
    这里就会红，而不是等到用户在线下跑用例才发现。"""
    import httpx

    ex = _ex()
    headers = {"Content-Type": "application/json", "X-Trace": "t1"}
    case = {"id": 1, "name": "上传", "method": "POST", "path": "/u",
            "body_type": "multipart",
            "body": {"kind": "avatar", "file": {"__file__": "att:1"}},
            "assertions": [{"type": "status_code", "expected": 200}]}
    captured = {}

    class _CaptureClient:
        async def request(self, method, url, **kwargs):
            captured.update(kwargs)
            req = httpx.Request(method, url, **kwargs)
            return _make_resp(200, {"ok": True}, headers={"content-type": "application/json"},
                              text='{"ok":true}')

    async def fake_read(att_id):
        return ("头像.png", b"BYTES-OF-IMAGE", "image/png")

    with patch("skills.attachment_store.read_bytes", fake_read):
        asyncio.run(ex._run_case(_CaptureClient(), "http://x", case, headers, {}, var_store={}))

    req = httpx.Request("POST", "http://x/u", **captured)
    ctype = req.headers.get("content-type", "")
    assert ctype.startswith("multipart/form-data;"), "boundary 必须由 httpx 生成"
    body = req.read()
    assert b"BYTES-OF-IMAGE" in body
    assert b'name="kind"' in body and b"avatar" in body
    assert b'filename="' in body            # 文件名带上去
    assert b"\r\nX-Trace: t1" not in body   # 请求头没被当成 body 字段
    assert req.headers["x-trace"] == "t1"
    assert "content-type" not in {k.lower() for k in captured["headers"]}
