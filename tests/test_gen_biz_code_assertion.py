"""
接口用例生成的「业务码断言」离线回归（skills/api_case_generator.py）。

背景：统一响应体的后端 HTTP 状态码恒为 200，业务结果写在 code 字段里。
实测点赞接口在未点赞时返回 {"code":502,"msg":"你还没有点赞呢"} + HTTP 200，
生成的用例只断言了状态码 → 报告 100% 通过，等于没校验。

覆盖：业务码定位与语义分类、易变字段过滤、断言强制与降级、
正常流预期不被失败码固化、AI 修正轮不弱化业务码断言、探测复用与请求头保真。

纯函数 + asyncio.run + 打桩，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import skills.api_case_generator as acg
from skills.api_case_generator import (
    ApiCaseGenerator, _MISSING,
    _find_biz_code_path, _classify_biz_code, _is_volatile_path, _leaf_key,
    _json_path_get, _biz_code_expectation,
    enforce_biz_code_assertion, degrade_assertions_without_probe, stable_json_paths,
)

# 用户实测的真实响应：HTTP 200 + 业务码 502（未点赞就取消点赞）
LIKE_FAIL = {"code": 502, "msg": "你还没有点赞呢", "reqId": "7fcd6b9d5-fdda-4657"}
LIKE_OK = {"code": 0, "msg": "success", "data": {"liked": True}}


# ── 业务码字段定位 ────────────────────────────────────────────────────────────

def test_find_biz_code_path_top_level_variants():
    assert _find_biz_code_path(LIKE_FAIL) == "$.code"
    assert _find_biz_code_path({"errCode": "A0001"}) == "$.errCode"
    assert _find_biz_code_path({"result_code": 200}) == "$.result_code"
    assert _find_biz_code_path({"success": True}) == "$.success"
    # 非 dict / 无包装字段 → 空串，调用方必须因此完全 no-op
    assert _find_biz_code_path([{"code": 0}]) == ""
    assert _find_biz_code_path({"data": {"x": 1}}) == ""
    # code 是对象时不当业务码
    assert _find_biz_code_path({"code": {"v": 1}}) == ""


def test_leaf_key_and_volatile_paths():
    assert _leaf_key("$.data.user_list[0].req_id") == "req_id"
    assert _leaf_key("$.code") == "code"
    assert _is_volatile_path("$.reqId") is True
    assert _is_volatile_path("$.data.timestamp") is True
    assert _is_volatile_path("$.data[0].token") is True
    assert _is_volatile_path("$.code") is False
    assert _is_volatile_path("$.data.user_id") is False


def test_json_path_get_distinguishes_missing_from_none():
    assert _json_path_get(LIKE_OK, "$.data.liked") is True
    assert _json_path_get({"a": None}, "$.a") is None
    assert _json_path_get({"a": 1}, "$.b") is _MISSING
    assert _json_path_get({"list": [{"n": 2}]}, "$.list[0].n") == 2


# ── 业务码语义分类 ────────────────────────────────────────────────────────────

def test_classify_biz_code_success_values():
    for v in (0, 200, 201, "0", "200", "00000", "SUCCESS", "ok", "成功", True):
        assert _classify_biz_code(v) == "success", v


def test_classify_biz_code_failure_values():
    for v in (502, 400, 401, 500, "502", "000502", False):
        assert _classify_biz_code(v) == "failure", v


def test_classify_biz_code_unknown_values():
    # 1/-1 这类约定不一律归 unknown，不能武断判成功或失败
    for v in (1, -1, "A0001", "系统繁忙", None):
        assert _classify_biz_code(v) == "unknown", v


def test_classify_biz_code_unknown_escalates_on_failure_msg():
    # code=1 语义 unknown，但同层 msg 明显失败 → 升级 failure；不传 container 时仍 unknown
    assert _classify_biz_code(1) == "unknown"
    assert _classify_biz_code(1, {"code": 1, "msg": "Invalid Parameter"}) == "failure"
    assert _classify_biz_code(1, {"code": 1, "message": "参数非法"}) == "failure"
    assert _classify_biz_code(-1, {"code": -1, "msg": "操作失败"}) == "failure"
    # msg 是成功/中性措辞 → 维持 unknown，绝不误伤成功响应
    assert _classify_biz_code(1, {"code": 1, "msg": "ok"}) == "unknown"
    assert _classify_biz_code(1, {"code": 1, "msg": "操作成功"}) == "unknown"
    # 成功码短路返回 success，不受 msg 影响
    assert _classify_biz_code(0, {"code": 0, "msg": "Invalid Parameter"}) == "success"


def test_biz_code_expectation_failure_msg_not_baked_for_normal_flow():
    # code=1 + Invalid Parameter：不再固化 1，回落约定成功码 0 并告警
    exp, warn = _biz_code_expectation(1, [], {"code": 1, "msg": "Invalid Parameter"})
    assert exp == 0 and warn
    # 同批次有成功样本时优先用样本值
    exp2, warn2 = _biz_code_expectation(1, [0], {"code": 1, "msg": "参数错误"})
    assert exp2 == 0 and warn2
    # 不传 container：维持旧行为（unknown 保留真实值 + 核对提示）
    exp3, warn3 = _biz_code_expectation(1, [])
    assert exp3 == 1 and warn3


def test_enforce_normal_flow_escalates_unknown_code_with_failure_msg():
    # 探测到 {"code":1,"msg":"Invalid Parameter"}：正常流不得把 1 固化成预期，改 0 + 告警
    case = {"name": "会员测试-正常查询", "assertions": [
        {"type": "status_code", "expected": 200},
        {"type": "json_path", "path": "$.code", "expected": 1, "match_type": "equals"},
    ]}
    warnings = []
    changed = enforce_biz_code_assertion(
        case, {"code": 1, "msg": "Invalid Parameter"}, True, [], warnings)
    assert changed is True
    assert case["assertions"][1]["expected"] == 0
    assert case["assertions"][1]["match_type"] == "equals"
    assert case.get("_biz_warning") and len(warnings) == 1


def test_biz_code_expectation_never_bakes_failure_code():
    exp, warn = _biz_code_expectation(502, [])
    assert exp == 0                      # 约定成功码兜底，绝不写 502
    assert warn and "前置" in warn       # 提示状态依赖（先点赞再取消点赞）
    exp2, warn2 = _biz_code_expectation(502, ["00000"])
    assert exp2 == "00000" and warn2     # 同批次有成功样本时优先用它
    exp3, warn3 = _biz_code_expectation(0, [])
    assert exp3 == 0 and warn3 is None   # 探测本身成功 → 用真实值，无告警
    exp4, warn4 = _biz_code_expectation(1, [])
    assert exp4 == 1 and warn4           # 语义未知 → 保留真实值但提示核对


# ── 断言自动补全候选：跳过易变字段 ────────────────────────────────────────────

def test_stable_json_paths_prefers_code_and_skips_volatile():
    paths = acg.ApiCaseGenerator()._extract_json_paths(LIKE_FAIL)
    picked = stable_json_paths(paths, limit=3)
    chosen = [p["path"] for p in picked]
    assert "$.code" in chosen[0]                 # 业务码优先
    assert "$.reqId" not in chosen               # 每次变化的字段不能被固化成 equals
    assert all(not _is_volatile_path(p) for p in chosen)


# ── 探测不可用时的降级（不再整段丢弃 json_path） ──────────────────────────────

def test_degrade_keeps_wrapper_fields_as_exists():
    assertions = [
        {"type": "status_code", "expected": 200},
        {"type": "json_path", "path": "$.code", "expected": 0, "match_type": "equals"},
        {"type": "json_path", "path": "$.data.orderId", "expected": "X1", "match_type": "equals"},
        {"type": "header", "name": "Content-Type", "match_type": "contains", "expected": "json"},
    ]
    kept = degrade_assertions_without_probe(assertions)
    kinds = [(a["type"], a.get("path") or a.get("name")) for a in kept]
    assert ("json_path", "$.code") in kinds       # 业务码至少校验存在
    assert ("json_path", "$.data.orderId") not in kinds
    code_a = next(a for a in kept if a.get("path") == "$.code")
    assert code_a["match_type"] == "exists" and code_a["expected"] is None
    assert any(a["type"] == "header" for a in kept)


# ── 业务码断言强制 ────────────────────────────────────────────────────────────

def test_enforce_normal_flow_replaces_failure_expectation():
    case = {"name": "模型分组点赞-正常点赞", "assertions": [
        {"type": "status_code", "expected": 200},
        {"type": "json_path", "path": "$.code", "expected": 502, "match_type": "equals"},
    ]}
    warnings = []
    changed = enforce_biz_code_assertion(case, LIKE_FAIL, True, [], warnings)
    assert changed is True
    code_a = case["assertions"][1]
    assert code_a["path"] == "$.code" and code_a["expected"] == 0
    assert code_a["match_type"] == "equals"
    assert case.get("_biz_warning") and len(warnings) == 1
    assert "模型分组点赞-正常点赞" in warnings[0]


def test_enforce_normal_flow_inserts_missing_code_assertion():
    case = {"name": "c1", "assertions": [{"type": "status_code", "expected": 200}]}
    changed = enforce_biz_code_assertion(case, LIKE_OK, True, [], [])
    assert changed is True
    # 约定 status_code 排第一，业务码紧随其后
    assert [a["type"] for a in case["assertions"]] == ["status_code", "json_path"]
    assert case["assertions"][1] == {
        "type": "json_path", "path": "$.code", "expected": 0, "match_type": "equals"}
    assert "_biz_warning" not in case            # 探测本身成功，不该有告警


def test_enforce_noop_when_already_correct_or_no_code_field():
    case = {"assertions": [
        {"type": "status_code", "expected": 200},
        {"type": "json_path", "path": "$.code", "expected": 0, "match_type": "equals"},
    ]}
    before = [dict(a) for a in case["assertions"]]
    assert enforce_biz_code_assertion(case, LIKE_OK, True, [], []) is False
    assert case["assertions"] == before
    # 响应体没有业务码字段：完全不改用例（保证无包装的接口行为零变化）
    plain = {"assertions": [{"type": "status_code", "expected": 200}]}
    assert enforce_biz_code_assertion(plain, {"data": {"id": 1}}, True, [], []) is False
    assert plain["assertions"] == [{"type": "status_code", "expected": 200}]


def test_enforce_abnormal_flow_adds_exists_only():
    """异常流探测用的是正常流参数，拿到的码不能当异常流预期，所以只校验字段存在。"""
    case = {"name": "鉴权失败-token无效", "assertions": [
        {"type": "status_code", "expected": 401}]}
    enforce_biz_code_assertion(case, LIKE_FAIL, False, [], [])
    a = case["assertions"][-1]
    assert a == {"type": "json_path", "path": "$.code", "expected": None, "match_type": "exists"}


def test_enforce_abnormal_flow_keeps_llm_failure_code():
    case = {"assertions": [
        {"type": "status_code", "expected": 401},
        {"type": "json_path", "path": "$.code", "expected": 401, "match_type": "equals"},
    ]}
    before = [dict(a) for a in case["assertions"]]
    assert enforce_biz_code_assertion(case, LIKE_FAIL, False, [], []) is False
    assert case["assertions"] == before


# ── AI 修正轮不得弱化业务码断言 ───────────────────────────────────────────────

def test_preserve_biz_code_assertion_reverts_failure_expectation():
    before = {"assertions": [{"type": "json_path", "path": "$.code",
                              "expected": 0, "match_type": "equals"}]}
    case = {"assertions": [{"type": "json_path", "path": "$.code",
                            "expected": 502, "match_type": "equals"}]}
    ApiCaseGenerator._preserve_biz_code_assertion(case, before)
    assert case["assertions"][0]["expected"] == 0


def test_preserve_biz_code_assertion_leaves_other_changes():
    before = {"assertions": [{"type": "json_path", "path": "$.code",
                              "expected": 0, "match_type": "equals"}]}
    # AI 把预期改成另一个成功码：属合理修正，不还原
    case = {"assertions": [{"type": "json_path", "path": "$.code",
                            "expected": 200, "match_type": "equals"}]}
    ApiCaseGenerator._preserve_biz_code_assertion(case, before)
    assert case["assertions"][0]["expected"] == 200
    # 原本没有成功码断言（异常流）：不干预
    ApiCaseGenerator._preserve_biz_code_assertion(
        {"assertions": [{"type": "json_path", "path": "$.code", "expected": 401}]},
        {"assertions": []},
    )


# ── _correct_group：探测保真 + 断言落地（打桩真实请求） ────────────────────────

def _gen_with_probe(probe_result, calls):
    g = ApiCaseGenerator()

    async def fake_probe(base_url, path, method, params, headers, body=None, body_type="json"):
        calls.append({"headers": headers, "params": params, "body": body,
                      "body_type": body_type, "path": path, "method": method})
        return probe_result
    g._probe_endpoint = fake_probe
    return g


def _probe_of(json_body, status=200):
    return {"status_code": status, "json": json_body,
            "json_paths": ApiCaseGenerator()._extract_json_paths(json_body)}


def test_correct_group_merges_case_headers_into_probe():
    """探测必须带用例自己的头（Cookie/UA），否则被 WAF 拦成错误页 → 断言被误删。"""
    calls = []
    g = _gen_with_probe(_probe_of(LIKE_FAIL), calls)
    cases = [{"name": "模型分组点赞-正常点赞", "scenario": "正常流-点赞成功",
              "method": "POST", "path": "/api/v3/model/modelGroupLike",
              "headers": {"Cookie": "cxy_token_=abc", "User-Agent": "Chrome"},
              "body": {"model_group_id": 1, "action": True}, "body_type": "json",
              "assertions": [{"type": "status_code", "expected": 200}]}]
    asyncio.run(g._correct_group("https://dev.example.com", "POST",
                                 "/api/v3/model/modelGroupLike", cases,
                                 {"Authorization": "Bearer t"}))
    assert len(calls) == 1
    sent = calls[0]["headers"]
    assert sent.get("Cookie") == "cxy_token_=abc"      # 用例头参与探测
    assert sent.get("User-Agent") == "Chrome"
    assert sent.get("Authorization") == "Bearer t"      # 项目头仍在
    assert calls[0]["body"] == {"model_group_id": 1, "action": True}


def test_correct_group_reuses_cached_probe_without_request():
    calls = []
    g = _gen_with_probe(None, calls)          # 若真的再探测会返回 None（触发降级）
    cases = [{"name": "c", "scenario": "正常流", "method": "GET", "path": "/a",
              "headers": {}, "assertions": [{"type": "status_code", "expected": 200}]}]
    asyncio.run(g._correct_group("https://x", "GET", "/a", cases, {},
                                 cached_probe=_probe_of(LIKE_OK)))
    assert calls == []                        # 复用 Step2 探测，不发第二次请求
    assert any(a.get("path") == "$.code" and a.get("expected") == 0
               for a in cases[0]["assertions"])


def test_correct_group_probe_failure_degrades_not_strips():
    calls = []
    g = _gen_with_probe(None, calls)          # 探测拿不到 JSON（如 WAF 错误页）
    cases = [{"name": "c", "scenario": "正常流", "method": "GET", "path": "/a",
              "headers": {},
              "assertions": [
                  {"type": "status_code", "expected": 200},
                  {"type": "json_path", "path": "$.code", "expected": 0, "match_type": "equals"},
                  {"type": "json_path", "path": "$.data.id", "expected": 9, "match_type": "equals"},
              ]}]
    asyncio.run(g._correct_group("https://x", "GET", "/a", cases, {}))
    kept = cases[0]["assertions"]
    assert any(a["type"] == "status_code" for a in kept)
    code_a = next(a for a in kept if a.get("path") == "$.code")
    assert code_a["match_type"] == "exists"   # 至少还在校验业务码字段
    assert all(a.get("path") != "$.data.id" for a in kept)


def test_correct_group_normal_flow_does_not_expect_failure_code():
    """核心诉求：探测到 code=502 时，正常流用例的预期不能写成 502，要写成功码并告警。"""
    calls = []
    g = _gen_with_probe(_probe_of(LIKE_FAIL), calls)
    cases = [{"name": "模型分组点赞-正常点赞", "scenario": "正常流-点赞",
              "method": "POST", "path": "/like", "headers": {}, "body": {"action": False},
              "assertions": [{"type": "status_code", "expected": 200}]}]
    warnings = []
    asyncio.run(g._correct_group("https://x", "POST", "/like", cases, {},
                                 success_samples=[], warnings_out=warnings))
    assertions = cases[0]["assertions"]
    code_a = next(a for a in assertions if a.get("path") == "$.code")
    assert code_a["expected"] == 0
    assert code_a["match_type"] == "equals"
    assert any("502" in w for w in warnings)
    assert "_biz_warning" in cases[0]         # 由 generate_cases 落到用例描述


def test_correct_group_abnormal_flow_keeps_only_wrapper_fields():
    calls = []
    g = _gen_with_probe(_probe_of(LIKE_OK), calls)
    cases = [{"name": "鉴权失败-token为空", "scenario": "鉴权失败-token为空",
              "method": "POST", "path": "/like", "headers": {},
              "assertions": [
                  {"type": "status_code", "expected": 401},
                  {"type": "json_path", "path": "$.code", "expected": 401, "match_type": "equals"},
                  {"type": "json_path", "path": "$.errCode", "expected": "A0001", "match_type": "equals"},
                  {"type": "json_path", "path": "$.data.token", "expected": "x", "match_type": "equals"},
              ]}]
    asyncio.run(g._correct_group("https://x", "POST", "/like", cases, {}))
    paths = [a.get("path") for a in cases[0]["assertions"]]
    assert "$.code" in paths and "$.errCode" in paths   # 包装字段保留
    assert "$.data.token" not in paths                  # 深层字段仍按原策略移除
    code_a = next(a for a in cases[0]["assertions"] if a.get("path") == "$.code")
    assert code_a["expected"] == 401                    # 异常流预期不被正常流探测值覆盖


# ── Step2 探测结果复用索引 ────────────────────────────────────────────────────

def test_collect_probe_context_normalizes_paths_and_samples():
    g = ApiCaseGenerator()
    groups = [
        {"name": "A", "_probe_hint": {"path": "/api/v3/like/", "method": "post"},
         "_probe": _probe_of(LIKE_OK)},
        {"name": "B", "_probe_hint": {"path": "/api/list?a=1", "method": "GET"},
         "_probe": _probe_of({"code": "00000", "data": []})},
        {"name": "C", "_probe_hint": {"path": "/api/fail", "method": "GET"},
         "_probe": _probe_of(LIKE_FAIL)},
        {"name": "D", "_probe": None},
    ]
    probe_map, success_samples = g._collect_probe_context(groups)
    assert ("POST", "/api/v3/like") in probe_map        # 去尾斜杠 + 方法大写
    assert ("GET", "/api/list") in probe_map            # 去 query
    assert 0 in success_samples and "00000" in success_samples
    assert 502 not in success_samples                   # 失败态不进样本池


# ── 探测片段生成：失败态响应不能被称为“正常流响应” ─────────────────────────────

def test_probe_section_flags_failure_business_code():
    section = ApiCaseGenerator()._build_probe_section(_probe_of(LIKE_FAIL))
    assert "失败态" in section
    assert "绝不要把 502 写成正常流预期" in section
    assert "正常流响应" not in section                  # 不再把失败响应当正常流样本


def test_probe_section_clean_for_success_response():
    section = ApiCaseGenerator()._build_probe_section(_probe_of(LIKE_OK))
    assert "失败态" not in section and "【重要】" not in section
    assert "$.code = 0" in section
    assert "HTTP 200 不代表业务成功" in section
    # 无业务码包装的接口：提示词不出现业务码相关告警，保持原有行为
    plain = ApiCaseGenerator()._build_probe_section(_probe_of({"data": {"id": 1}}))
    assert "【重要】" not in plain and "【注意】" not in plain


# ── msg 失败措辞不得固化成正常流预期（case 144「案例详情-正常查询」实测回归） ──
# 生成期探测参数不全拿到 {"code":1,"msg":"Invalid Parameter"}，_correct_group 用探测
# 真实值覆盖 expected，业务码安全网只纠 code 层 → $.msg="Invalid Parameter" 漏网入库，
# 执行期参数正确返回 ok 必红。

PROBE_INVALID = {"code": 1, "msg": "Invalid Parameter"}   # 探测失败态（code=1 语义 unknown）
PROBE_OK_MSG = {"code": 0, "msg": "ok"}


def _msg_case(expected="Invalid Parameter", match="equals"):
    return {"name": "案例详情-正常查询", "scenario": "正常流-正常查询", "assertions": [
        {"type": "status_code", "expected": 200},
        {"type": "json_path", "path": "$.code", "expected": 0, "match_type": "equals"},
        {"type": "json_path", "path": "$.msg", "expected": expected, "match_type": match},
    ]}


def test_sanitize_msg_downgrades_failure_wording_when_probe_failed():
    # 探测本身就是失败措辞 → 无从得知成功措辞，降级 exists + 告警人工核对
    case = _msg_case()
    warnings = []
    assert acg._sanitize_biz_msg_assertions(case, PROBE_INVALID, True, warnings) is True
    msg_a = case["assertions"][2]
    assert msg_a["match_type"] == "exists" and msg_a["expected"] is None
    assert "Invalid Parameter" in case["_biz_warning"]
    assert len(warnings) == 1 and "案例详情-正常查询" in warnings[0]


def test_sanitize_msg_uses_probe_success_wording():
    # 同路径探测值是成功措辞 → 直接改用探测值，保持 equals 强校验
    case = _msg_case()
    assert acg._sanitize_biz_msg_assertions(case, PROBE_OK_MSG, True, []) is True
    msg_a = case["assertions"][2]
    assert msg_a["expected"] == "ok" and msg_a["match_type"] == "equals"


def test_sanitize_msg_noop_for_abnormal_success_or_non_equals():
    # 异常流的失败措辞预期是合法语义，不动
    abnormal = _msg_case()
    before = [dict(a) for a in abnormal["assertions"]]
    assert acg._sanitize_biz_msg_assertions(abnormal, PROBE_OK_MSG, False, []) is False
    assert abnormal["assertions"] == before
    # 正常流预期已是成功措辞 → 不动
    ok = _msg_case(expected="ok")
    before2 = [dict(a) for a in ok["assertions"]]
    assert acg._sanitize_biz_msg_assertions(ok, PROBE_INVALID, True, []) is False
    assert ok["assertions"] == before2
    # 非 equals（contains 等）不在纠偏范围
    contains = _msg_case(match="contains")
    assert acg._sanitize_biz_msg_assertions(contains, PROBE_INVALID, True, []) is False


def test_enforce_covers_msg_layer_even_when_code_already_correct():
    # case 144 实况：code 层已被安全网纠成 0，msg 层此前漏网 → 现在 enforce 一并覆盖
    case = _msg_case()
    warnings = []
    assert enforce_biz_code_assertion(case, PROBE_INVALID, True, [], warnings) is True
    assert case["assertions"][1]["expected"] == 0            # code 层维持成功码
    msg_a = case["assertions"][2]
    assert msg_a["match_type"] == "exists" and msg_a["expected"] is None
    assert any("Invalid Parameter" in w for w in warnings)


def test_enforce_msg_layer_works_without_biz_code_wrapper():
    # 响应体没有业务码字段（code_path 为空）时，msg 失败措辞仍要被纠偏
    case = {"name": "c", "assertions": [
        {"type": "status_code", "expected": 200},
        {"type": "json_path", "path": "$.message", "expected": "Invalid Parameter",
         "match_type": "equals"},
    ]}
    changed = enforce_biz_code_assertion(case, {"message": "Invalid Parameter"}, True, [], [])
    assert changed is True
    assert case["assertions"][1]["match_type"] == "exists"


def test_correct_group_normal_flow_msg_not_baked_from_failed_probe():
    # 端到端：探测失败态 code=1/Invalid Parameter，落库断言里不得有 equals 失败措辞的 msg
    calls = []
    g = _gen_with_probe(_probe_of(PROBE_INVALID), calls)
    cases = [{"name": "案例详情-正常查询", "scenario": "正常流-正常查询",
              "method": "GET", "path": "/case/detail", "headers": {},
              "assertions": [{"type": "status_code", "expected": 200}]}]
    asyncio.run(g._correct_group("https://x", "GET", "/case/detail", cases, {}))
    assertions = cases[0]["assertions"]
    code_a = next(a for a in assertions if a.get("path") == "$.code")
    assert code_a["expected"] == 0 and code_a["match_type"] == "equals"
    for a in assertions:
        if _leaf_key(a.get("path", "")).lower() in ("msg", "message"):
            assert not (a.get("match_type", "equals") == "equals"
                        and a.get("expected") == "Invalid Parameter")


def test_probe_section_warns_against_failure_msg_wording():
    section = ApiCaseGenerator()._build_probe_section(_probe_of(PROBE_INVALID))
    assert "Invalid Parameter" in section                 # 明确点名失败措辞
    assert "msg/message 等提示语" in section
