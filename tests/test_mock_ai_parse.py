"""
Mock AI 生成器（skills/mock_generator.py）离线回归。

不打真实网络：用 unittest.mock.patch 打桩 call_llm，返回各种畸形 / 正常的 LLM 输出，
验证 JSON 修复链、字段清洗、动态响应体自检兜底、curl 解析提示、输入校验。

纯函数 + asyncio.run + patch，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import asyncio
import json
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import skills.mock_generator as mg
from skills.mock_generator import (
    MockAiGenerator, _parse_llm_json, _build_hints, _clean_rule, _validate_body,
)


def _fake_llm(payload: str):
    """构造一个替换 call_llm 的协程函数，固定返回 payload。"""
    async def _call(*args, **kwargs):
        return payload
    return _call


# ── JSON 修复链（复用 ai_case_generator 的三级修复） ──────────────────────────

def test_parse_llm_json_plain():
    raw = '{"rules": [{"name": "a", "path": "/p", "method": "GET"}]}'
    d = _parse_llm_json(raw)
    assert d and d["rules"][0]["path"] == "/p"


def test_parse_llm_json_code_fence():
    raw = '```json\n{"rules": [{"name": "a", "path": "/p"}]}\n```'
    d = _parse_llm_json(raw)
    assert d and d["rules"][0]["path"] == "/p"


def test_parse_llm_json_leading_prose():
    raw = '好的，以下是生成的结果：\n{"rules": [{"name": "a", "path": "/p"}]}'
    d = _parse_llm_json(raw)
    assert d and d["rules"][0]["path"] == "/p"


def test_parse_llm_json_truncated():
    # 顶层对象未闭合，且最后一条规则被截断
    raw = '{"rules": [{"name": "成功", "method": "GET", "path": "/a", "status_code": 200}, {"name": "bad'
    d = _parse_llm_json(raw)
    assert d and isinstance(d["rules"], list)
    assert d["rules"][0]["path"] == "/a"


def test_parse_llm_json_invalid_returns_none():
    assert _parse_llm_json("完全不是 JSON，也没有左花括号") is None


# ── 字段清洗 _clean_rule ──────────────────────────────────────────────────────

def test_clean_rule_normalizes_fields():
    raw = {
        "name": "用户详情-成功", "method": "get", "path": "api/users/{id}",
        "status_code": "200", "delay_ms": "300", "scenario": "乱写的",
        "response_body": {"code": 0, "data": {"x": 1}},
    }
    r = _clean_rule(raw, "ai", "prompt-text")
    assert r["method"] == "GET"                    # 大写
    assert r["path"] == "/api/users/{id}"          # 补前导 /
    assert r["status_code"] == 200                 # 转 int
    assert r["delay_ms"] == 300                    # 转 int
    assert r["scenario"] == "成功"                  # 2xx + 非法 scenario → 成功
    assert r["source"] == "ai"
    assert r["enabled"] is True
    assert r["ai_prompt"] == "prompt-text"
    assert r["response_body"] == '{"code": 0, "data": {"x": 1}}'  # dict → 字符串
    assert r["response_headers"] == {"Content-Type": "application/json"}


def test_clean_rule_error_status_defaults_param_error():
    raw = {"method": "POST", "path": "/x", "status_code": 401, "response_body": "{}"}
    r = _clean_rule(raw, "ai", "")
    assert r["scenario"] == "参数错误"   # 非 2xx 且未给合法 scenario


def test_clean_rule_method_fallback():
    raw = {"method": "TRACE", "path": "/x", "response_body": "{}"}
    r = _clean_rule(raw, "ai", "")
    assert r["method"] == "GET"          # 非法方法回落 GET


# ── 响应体自检 _validate_body ─────────────────────────────────────────────────

def test_validate_body_bad_json_warns():
    _s, w = _validate_body("{不是合法 JSON}")
    assert any("response_body" in msg for msg in w)


def test_validate_body_dynamic_ok():
    tpl = json.dumps({"name": "@cname", "age": "@integer(1,100)"}, ensure_ascii=False)
    _s, w = _validate_body(tpl)
    assert w == []


def test_validate_body_dynamic_bad_syntax_warns():
    # 数组重复语法但元素数量非整数（|abc）→ 结构化 walk 失败/降级，试渲染结果非法 JSON
    tpl = '{"list|abc": [{"id": 1}]'   # 本身也非法 JSON
    _s, w = _validate_body(tpl)
    assert len(w) >= 1


# ── curl 解析提示 _build_hints ────────────────────────────────────────────────

def test_build_hints_curl_extracts_method_path():
    curl = "curl -X POST 'https://api.demo.com/orders/create' -H 'Content-Type: application/json' -d '{\"sku\":\"A\"}'"
    h = _build_hints(curl, "curl", None)
    assert "POST" in h
    assert "/orders/create" in h


def test_build_hints_case_context_real_response():
    ctx = {"method": "get", "path": "/api/users/1", "real_response": {"id": 1, "name": "张三"}}
    h = _build_hints("", "case", ctx)
    assert "GET" in h
    assert "/api/users/1" in h
    assert "真实响应体" in h


def test_build_hints_description_fallback():
    h = _build_hints("随便一段描述", "description", None)
    assert "无结构化提示" in h


# ── 端到端 generate（打桩 call_llm） ──────────────────────────────────────────

def test_generate_end_to_end_clean_and_repair():
    raw = json.dumps({"rules": [
        {
            "name": "用户详情-成功", "method": "get", "path": "api/users/{id}",
            "status_code": 200,
            "response_body": "{\"code\":0,\"data\":{\"name\":\"@cname\",\"age\":\"@integer(1,100)\"}}",
            "scenario": "成功",
        },
        {
            "name": "用户详情-鉴权失败", "method": "GET", "path": "/api/users/{id}",
            "status_code": 401, "response_body": "{\"code\":401,\"message\":\"未授权\"}",
            "scenario": "鉴权失败",
        },
    ]}, ensure_ascii=False)
    with patch.object(mg, "call_llm", _fake_llm(raw)):
        rules = asyncio.run(MockAiGenerator().generate(
            "GET /api/users/{id} 返回用户详情", kind="description",
        ))
    assert len(rules) == 2
    r0 = rules[0]
    assert r0["method"] == "GET"
    assert r0["path"] == "/api/users/{id}"
    assert r0["source"] == "ai"
    assert r0["ai_prompt"]
    assert r0["enabled"] is True
    assert r0["_warnings"] == []                       # 动态模板可正常试渲染
    assert rules[1]["scenario"] == "鉴权失败"


def test_generate_truncated_llm_still_yields_rules():
    # 模拟被 max_tokens 截断：第一条完整，第二条残缺 → 修复链应保住第一条
    raw = '{"rules": [{"name": "成功", "method": "GET", "path": "/api/list", "status_code": 200, "response_body": "{\\"code\\":0}"}, {"name": "残缺'
    with patch.object(mg, "call_llm", _fake_llm(raw)):
        rules = asyncio.run(MockAiGenerator().generate("列表接口", kind="description"))
    assert len(rules) >= 1
    assert rules[0]["path"] == "/api/list"


def test_generate_source_is_from_case_for_case_kind():
    raw = json.dumps({"rules": [{"name": "c", "method": "GET", "path": "/a", "response_body": "{}"}]})
    with patch.object(mg, "call_llm", _fake_llm(raw)):
        rules = asyncio.run(MockAiGenerator().generate(
            "", kind="case", case_context={"method": "GET", "path": "/a", "real_response": {"x": 1}},
        ))
    assert rules and rules[0]["source"] == "from_case"


def test_generate_no_rules_returns_empty():
    with patch.object(mg, "call_llm", _fake_llm('{"unexpected": true}')):
        rules = asyncio.run(MockAiGenerator().generate("接口描述", kind="description"))
    assert rules == []


def test_generate_requires_input():
    try:
        asyncio.run(MockAiGenerator().generate("", kind="description"))
        assert False, "空输入应抛 ValueError"
    except ValueError:
        pass
