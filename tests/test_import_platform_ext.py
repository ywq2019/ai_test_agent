"""
Postman 导入平台扩展块（x-ai-test）离线回归。

背景：Postman v2.1 原生没有变量提取/前置用例/轮询语义，旧导入器把这些配置
全丢（var_extracts 硬编码 None），链式用例导入后必须手动补。现 item 级
x-ai-test 扩展块承载 var_extracts/poll_config/setup/priority/assertions，
前置引用按「模块+用例名」在项目内解析（支持跨导入包），解析不到只警告不阻断。

覆盖：扩展块透传、无扩展块向后兼容、坏扩展块降级、setup 引用归一化、
引用解析（模块精确/同名优先本模块/缺失报告/去重）、parse_import_file 端到端。

纯函数 + 打桩，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from skills.import_parser import parse_postman, parse_import_file, resolve_setup_refs


def _collection(item_ext=None, item_name="用例A"):
    item = {
        "name": item_name,
        "request": {
            "method": "POST",
            "header": [{"key": "Content-Type", "value": "application/json"}],
            "body": {"mode": "raw", "raw": '{"a": 1}',
                     "options": {"raw": {"language": "json"}}},
            "url": {"raw": "https://x.cn/api/a", "protocol": "https",
                    "host": ["x", "cn"], "path": ["api", "a"]},
        },
    }
    if item_ext is not None:
        item["x-ai-test"] = item_ext
    return {"info": {"name": "t", "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"},
            "item": [{"name": "模块M", "item": [item]}]}


_EXTRACTS = [{"name": "taskid", "path": "$.result.taskId", "scope": "local"}]
_POLL = {"path": "$.result.status", "mode": "equals", "expect": "done",
         "interval_ms": 1500, "max_wait_ms": 30000}


def test_ext_carries_extracts_poll_priority_assertions():
    ext = {"var_extracts": _EXTRACTS, "poll_config": _POLL, "priority": "P0",
           "assertions": [{"type": "json_path", "path": "$.code", "expected": 0}]}
    c = parse_postman(_collection(ext))[0]
    assert c["var_extracts"] == _EXTRACTS
    assert c["poll_config"] == _POLL
    assert c["priority"] == "P0"
    assert c["assertions"] == ext["assertions"]


def test_no_ext_keeps_legacy_defaults():
    """真实 Postman 导出无扩展块：行为与旧版完全一致，向后兼容。"""
    c = parse_postman(_collection())[0]
    assert c["priority"] == "P1"
    assert c["assertions"] == [{"type": "status_code", "expected": 200}]
    assert c["var_extracts"] is None
    assert c["poll_config"] is None
    assert c["setup_refs"] == []


def test_malformed_ext_degrades_to_defaults():
    ext = {"priority": "P9", "assertions": [], "poll_config": {"mode": "equals"},
           "var_extracts": [{"name": "ok", "path": "$.a"}, {"name": "缺path"}, "坏条目"]}
    c = parse_postman(_collection(ext))[0]
    assert c["priority"] == "P1"
    assert c["assertions"] == [{"type": "status_code", "expected": 200}]
    assert c["poll_config"] is None  # 无 path 的轮询配置无效
    assert c["var_extracts"] == [{"name": "ok", "path": "$.a"}]
    # 扩展块整体不是 dict 时也不能炸
    c2 = parse_postman(_collection("坏扩展"))[0]
    assert c2["priority"] == "P1" and c2["setup_refs"] == []


def test_setup_refs_normalization():
    ext = {"setup": ["用例A", {"module": "模块M", "name": "用例B"}, {"name": "  "}, 42]}
    c = parse_postman(_collection(ext))[0]
    assert c["setup_refs"] == [{"name": "用例A"}, {"module": "模块M", "name": "用例B"}]


def test_resolve_module_and_name_exact():
    cands = [{"id": 1, "module": "M1", "name": "同名"}, {"id": 2, "module": "M2", "name": "同名"}]
    ids, missing = resolve_setup_refs([{"module": "M2", "name": "同名"}], cands)
    assert ids == [2] and missing == []


def test_resolve_name_only_prefers_own_module():
    cands = [{"id": 1, "module": "M1", "name": "同名"}, {"id": 2, "module": "M2", "name": "同名"}]
    ids, _ = resolve_setup_refs([{"name": "同名"}], cands, own_module="M2")
    assert ids == [2]
    # 本模块没有同名时回退任意模块，不能报缺失
    ids, missing = resolve_setup_refs([{"name": "同名"}], cands, own_module="M3")
    assert ids == [1] and missing == []


def test_resolve_missing_and_dedup():
    cands = [{"id": 7, "module": "M", "name": "前置"}]
    ids, missing = resolve_setup_refs(
        [{"name": "前置"}, {"name": "前置"}, {"module": "M", "name": "不存在"}], cands)
    assert ids == [7]
    assert missing == ["M/不存在"]


def test_parse_import_file_end_to_end_ext():
    ext = {"var_extracts": _EXTRACTS, "poll_config": _POLL,
           "setup": [{"module": "模块M", "name": "前置用例"}]}
    content = json.dumps(_collection(ext), ensure_ascii=False)
    c = parse_import_file(content, "pkg.json")[0]
    assert c["var_extracts"] == _EXTRACTS and c["poll_config"] == _POLL
    assert c["setup_refs"] == [{"module": "模块M", "name": "前置用例"}]