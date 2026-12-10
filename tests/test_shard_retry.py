"""
AI 功能用例生成「分片失败不丢用例」的离线回归。

背景：逐模块生成时以需求点为覆盖单元、按 _UNIT_SHARD 分片并发调用 LLM。旧逻辑
对分片失败（限流 / 排队超时 / 读超时 / 非法 JSON）一律 `return []`，于是整片
（最多 8 个需求点）的用例被静默丢弃 → 用户看到的表现为「用例不全 / 某模块缺失」，
但界面并不报错。日志实锤：一次真实运行里「广告管理 / 赛事管理」等分片就是因
`AI 服务繁忙` 与 `ReadTimeout` 被整片丢掉。

本文件锁定修复后的三条行为：
  1. 瞬时失败重试即恢复，用例不丢；
  2. 多单元分片反复失败时降级为逐需求点单独生成，能救的单元都救回来；
  3. 单需求点最终仍失败只让该单元缺失，不抛异常、不拖垮其它模块。

纯打桩，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import asyncio
import json
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from skills.ai_case_generator import ai_case_generator


async def _noop_sleep(*a, **k):
    """跳过重试退避的真实等待，保持回归秒级。"""
    return None


def _case(name: str) -> dict:
    return {
        "id": "F-001", "name": name, "preconditions": [],
        "steps": ["打开页面"], "expected_result": "展示正常",
        "priority": "P2", "case_type": "正向",
    }


def test_shard_retries_transient_failure():
    """首次抛瞬时错误、重试即成功：分片用例不应因一次失败被丢弃。"""
    state = {"n": 0}

    async def fake(sys_p, user_p, **kw):
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("AI 服务繁忙，等待超过 60s，请稍后重试")
        return json.dumps({"name": "会员", "cases": [_case("积分唯一用例")]})

    async def _run():
        with patch.object(ai_case_generator, "_run_claude_subprocess", new=fake), \
             patch("asyncio.sleep", new=_noop_sleep):
            out = await ai_case_generator._call_llm_for_module(
                "会员", ["REQ-01 积分展示"], "需求原文：会员积分规则说明"
            )
        assert state["n"] == 2, "应重试一次后成功"
        assert len(out["cases"]) == 1, "重试成功后用例必须保留"

    asyncio.run(_run())


def test_failed_shard_falls_back_per_unit():
    """多单元分片反复失败：降级逐需求点单独生成，能成功的单元都不该丢。"""
    counter = {"n": 0}
    feats = ["ZZUNIT_alpha", "ZZUNIT_beta", "ZZUNIT_gamma"]

    async def fake(sys_p, user_p, **kw):
        # 用注入的唯一标记判断本批覆盖几个需求点：≥2 即多单元批 → 模拟整片失败
        units_in_prompt = sum(1 for t in feats if t in user_p)
        if units_in_prompt >= 2:
            raise RuntimeError("分片生成失败（模拟 ReadTimeout）")
        # 单单元降级调用：正常返回一条用例（名字唯一，避免被去重）
        counter["n"] += 1
        return json.dumps({"name": "会员", "cases": [_case(f"降级用例-{counter['n']}")]})

    async def _run():
        with patch.object(ai_case_generator, "_run_claude_subprocess", new=fake), \
             patch("asyncio.sleep", new=_noop_sleep):
            out = await ai_case_generator._call_llm_for_module(
                "会员", feats, "需求原文"
            )
        # 3 个需求点在整片失败后各自单独生成成功 → 一条都不该少
        assert len(out["cases"]) == 3, f"降级逐单元应救回 3 条，实际 {len(out['cases'])}"

    asyncio.run(_run())


def test_single_unit_final_failure_is_contained():
    """单个需求点最终仍失败：只让该单元缺失，不抛异常、返回空用例。"""
    async def fake(sys_p, user_p, **kw):
        raise RuntimeError("永久失败")

    async def _run():
        with patch.object(ai_case_generator, "_run_claude_subprocess", new=fake), \
             patch("asyncio.sleep", new=_noop_sleep):
            out = await ai_case_generator._call_llm_for_module(
                "会员", ["REQ-01 A"], "需求原文"
            )
        assert out["cases"] == []   # 优雅返回空，不崩

    asyncio.run(_run())



# ─────────────────────────────────────────────────────────────────────────────
# 通用 JSON 重试助手 _call_llm_json_retry + 冒烟 / 补盲 / 模块识别三处共用
# ─────────────────────────────────────────────────────────────────────────────

def test_json_retry_recovers_transient():
    """瞬时错误（信号量排队超时）内层 call_llm 不覆盖，外层重试应救回。"""
    state = {"n": 0}

    async def fake(sp, p, **kw):
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("AI 服务繁忙，等待超过 60s，请稍后重试")
        return json.dumps({"ok": 1})

    async def _run():
        with patch.object(ai_case_generator, "_run_claude_subprocess", new=fake), \
             patch("asyncio.sleep", new=_noop_sleep):
            data = await ai_case_generator._call_llm_json_retry(
                "sys", "user", timeout_secs=90, what="测试"
            )
        assert data == {"ok": 1}
        assert state["n"] == 2

    asyncio.run(_run())


def test_json_retry_raises_after_exhaust():
    """持续非法 JSON：重试到上限后抛出，交由调用方降级，不静默返回半截。"""
    state = {"n": 0}

    async def fake(sp, p, **kw):
        state["n"] += 1
        return "{这不是合法 JSON"

    async def _run():
        with patch.object(ai_case_generator, "_run_claude_subprocess", new=fake), \
             patch("asyncio.sleep", new=_noop_sleep):
            raised = False
            try:
                await ai_case_generator._call_llm_json_retry(
                    "sys", "user", timeout_secs=90, what="测试"
                )
            except json.JSONDecodeError:
                raised = True
        assert raised, "耗尽重试后必须抛出"
        assert state["n"] == ai_case_generator._JSON_RETRY + 1, "尝试次数应为 retries+1"

    asyncio.run(_run())


def test_extract_modules_splits_and_salvages_on_failure():
    """模块识别整段反复失败：对半拆分降级，两段各自成功→ 模块不丢。"""
    # 4000+ 字，标记分居前后半，走小文档路径且允许一次拆分
    content = ("A" * 2000 + "ZZMARKK1") + ("B" * 2000 + "ZZMARKK2")

    def _mods(name):
        return json.dumps({"modules": [
            {"name": name, "features": ["功能点"], "anchor_keywords": [name]}
        ]})

    async def fake(sp, p, **kw):
        marks = ("ZZMARKK1" in p) + ("ZZMARKK2" in p)
        if marks >= 2:                       # 整段含两个标记 → 模拟失败，触发拆分
            raise RuntimeError("AI 服务繁忙")
        if "ZZMARKK1" in p:
            return _mods("模块一")
        if "ZZMARKK2" in p:
            return _mods("模块二")
        return json.dumps({"modules": []})

    async def _run():
        with patch.object(ai_case_generator, "_run_claude_subprocess", new=fake), \
             patch("asyncio.sleep", new=_noop_sleep):
            mods = await ai_case_generator._extract_modules(content)
        names = {m.get("name") for m in mods}
        assert {"模块一", "模块二"} <= names, f"拆分降级应救回两段模块，实际 {names}"

    asyncio.run(_run())


def test_extract_modules_returns_empty_when_all_fail():
    """模块识别最终全失败：返回空列表（交上层回退单次生成），不抛异常。"""
    async def fake(sp, p, **kw):
        raise RuntimeError("永久失败")

    async def _run():
        with patch.object(ai_case_generator, "_run_claude_subprocess", new=fake), \
             patch("asyncio.sleep", new=_noop_sleep):
            mods = await ai_case_generator._extract_modules("短需求内容")
        assert mods == []

    asyncio.run(_run())


def test_smoke_retries_transient_failure():
    """冒烟生成瞬时失败后重试成功：用例不丢，且被打上 is_smoke / P0。"""
    state = {"n": 0}

    async def fake(sp, p, **kw):
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("AI 服务繁忙")
        return json.dumps({"cases": [{"name": "冒烟主流程", "steps": ["打开首页"]}]} )

    async def _run():
        with patch.object(ai_case_generator, "_run_claude_subprocess", new=fake), \
             patch("asyncio.sleep", new=_noop_sleep):
            out = await ai_case_generator._call_llm_for_smoke(
                "需求原文", "任务", [{"name": "登录", "features": ["a"]}]
            )
        assert out["name"] == ai_case_generator.SMOKE_MODULE_NAME
        assert len(out["cases"]) == 1
        assert out["cases"][0]["is_smoke"] is True
        assert out["cases"][0]["priority"] == "P0"
        assert state["n"] == 2

    asyncio.run(_run())


def test_optimize_retries_then_returns_new_cases():
    """补盲瞬时失败重试成功：返回新增用例。"""
    state = {"n": 0}

    async def fake(sp, p, **kw):
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("AI 服务繁忙")
        return json.dumps({"new_cases": [
            {"name": "边界补盲", "steps": ["输入超长"], "case_type": "边界"}
        ]})

    async def _run():
        with patch.object(ai_case_generator, "_run_claude_subprocess", new=fake), \
             patch("asyncio.sleep", new=_noop_sleep):
            out = await ai_case_generator._optimize_one_module(
                "登录", [{"id": "LOGIN-001", "name": "正常登录"}]
            )
        assert len(out) == 1 and state["n"] == 2

    asyncio.run(_run())


def test_optimize_final_failure_returns_empty_not_raise():
    """补盲重试后仍失败：返回空且不抛异常，已有用例不受影响。"""
    async def fake(sp, p, **kw):
        raise RuntimeError("永久失败")

    async def _run():
        with patch.object(ai_case_generator, "_run_claude_subprocess", new=fake), \
             patch("asyncio.sleep", new=_noop_sleep):
            out = await ai_case_generator._optimize_one_module(
                "登录", [{"id": "LOGIN-001", "name": "正常登录"}]
            )
        assert out == []

    asyncio.run(_run())
