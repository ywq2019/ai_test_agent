"""
Mock 动态数据引擎（tools/mock_template.py）离线回归。

不依赖 pytest / 网络 / 真实服务，纯函数断言。
由 tests/run_offline.py 反射调用所有 test_* 函数。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.mock_template import render_mock, supports_dynamic


def test_supports_dynamic():
    assert supports_dynamic('{"name": "@cname"}') is True
    assert supports_dynamic('{"list|3": [{"a": 1}]}') is True
    # 纯静态：无 @ 无 key|
    assert supports_dynamic('{"code": 0, "data": {"x": 1}}') is False
    assert supports_dynamic("") is False


def test_whole_rules_preserve_native_types():
    tpl = json.dumps({
        "age": "@integer(1,100)",
        "price": "@float(1,99,2)",
        "ok": "@boolean",
        "name": "@cname",
    })
    d = json.loads(render_mock(tpl, seed=1))
    assert isinstance(d["age"], int) and 1 <= d["age"] <= 100
    assert isinstance(d["price"], float)
    assert isinstance(d["ok"], bool)
    assert isinstance(d["name"], str) and d["name"]


def test_list_repeat_count_and_dynamic_per_item():
    tpl = json.dumps({"list|3": [{"id": "@id"}]})
    d = json.loads(render_mock(tpl, seed=5))
    assert len(d["list"]) == 3
    # 每份独立渲染，id 应各不相同
    ids = [x["id"] for x in d["list"]]
    assert len(set(ids)) == 3


def test_key_range_on_number():
    tpl = json.dumps({"count|1-10": 1})
    for s in range(20):
        d = json.loads(render_mock(tpl, seed=s))
        assert 1 <= d["count"] <= 10


def test_embedded_rule_and_unknown_kept():
    tpl = json.dumps({
        "title": "共 @integer(1,9) 件",
        "note": "a@b.com",
        "weird": "@foobar",
    })
    d = json.loads(render_mock(tpl, seed=3))
    assert d["title"].startswith("共 ") and d["title"].endswith(" 件")
    assert "件" in d["title"]
    # 邮箱里的 @b 不是已知规则，原样保留
    assert d["note"] == "a@b.com"
    # 未知 @foobar 保留
    assert d["weird"] == "@foobar"


def test_static_template_passthrough():
    static = '{"code":0,"data":{"x":1}}'
    assert render_mock(static) == static


def test_text_fallback_non_json():
    out = render_mock("订单 @integer(1,5) 件，未知 @foobar 保留", seed=2)
    assert "件" in out and "@foobar" in out
    # @integer 被替换成一个数字，不再是字面量
    assert "@integer" not in out


def test_deterministic_with_seed():
    tpl = json.dumps({
        "a": "@integer(1,1000)",
        "b": "@cname",
        "list|2": [{"id": "@id"}],
    })
    assert render_mock(tpl, seed=42) == render_mock(tpl, seed=42)
