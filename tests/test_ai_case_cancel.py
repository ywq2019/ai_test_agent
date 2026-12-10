"""
AI 用例生成「真取消」链路的离线回归。

背景：生成任务可能跑在 ARQ worker（独立进程），进程内内存标记传不过去，取消信号
统一走数据库 gen_status（cancel 接口写 cancelling，生成侧协作式探针查到后停下）。
与渗透测试「取消即丢弃全部结果」不同，这里要求保留已生成的部分：命中取消后只在
阶段边界与「每个模块开跑前」生效，已经飞出去的 LLM 调用等它自然返回，未开跑的模块
跳过，已完成的模块与导出文件照常入库，最终 gen_status=cancelled。

覆盖：cancel 状态机纯函数穷举、取消接口已注册、分段调度命中取消后跳过全部未开跑
模块并回 cancelled 标记、未取消时正常产出、覆盖补盲命中取消后不再发 LLM、
generate() 首个探针命中即返回空取消结果（不导出空文件）。

纯函数 + 打桩，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import asyncio
import os
import sys
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.routes import ai_cases
from skills.ai_case_generator import ai_case_generator


# ── cancel 状态机（纯函数）────────────────────────────────────────────────────

def test_resolve_cancel_from_generating():
    """只有 generating 能取消，翻成 cancelling。"""
    new_status, err = ai_cases._resolve_cancel("generating")
    assert new_status == "cancelling"
    assert err is None


def test_resolve_cancel_cancelling_is_idempotent():
    """已在取消中：返回 (None, None)，接口据此幂等返回不报错。"""
    new_status, err = ai_cases._resolve_cancel("cancelling")
    assert new_status is None
    assert err is None


def test_resolve_cancel_rejects_done():
    new_status, err = ai_cases._resolve_cancel("done")
    assert new_status is None
    assert err and "无法取消" in err


def test_resolve_cancel_rejects_failed():
    new_status, err = ai_cases._resolve_cancel("failed")
    assert new_status is None
    assert err and "无法取消" in err


def test_resolve_cancel_rejects_cancelled():
    """已取消的任务再点取消应给出理由，而不是又翻回 cancelling。"""
    new_status, err = ai_cases._resolve_cancel("cancelled")
    assert new_status is None
    assert err and "无法取消" in err


def test_resolve_cancel_treats_none_as_done():
    """gen_status 为 None（老数据）时按 done 处理，不能误判成可取消。"""
    new_status, err = ai_cases._resolve_cancel(None)
    assert new_status is None
    assert err and "无法取消" in err


# ── 路由接线 ──────────────────────────────────────────────────────────────────

def test_cancel_route_is_registered():
    paths = {r.path for r in ai_cases.router.routes}
    assert "/ai-cases/{record_id}/cancel" in paths


def test_bg_passes_cancel_check_into_generate():
    """后台任务必须把 cancel_check 探针传进 generate()，否则取消信号到不了生成器。"""
    import inspect
    src = inspect.getsource(ai_cases._do_generate_bg)
    assert "cancel_check=_cancel_check" in src


def test_bg_writes_cancelled_status_and_broadcasts():
    """取消与完成共用入库逻辑，但要落 cancelled 状态并推 ai_gen_cancelled。"""
    import inspect
    src = inspect.getsource(ai_cases._do_generate_bg)
    assert '"cancelled" if cancelled else "done"' in src
    assert "ai_gen_cancelled" in src


# ── 分段调度：命中取消后跳过未开跑模块 ────────────────────────────────────────

def _stub_module_llm(calls):
    """按模块名返回一条用例，并把调用记进 calls（patch new= 传的是普通函数，没有 call_count）。"""
    async def _fake(name, features, content, **kw):
        calls.append(name)
        return {"name": name, "cases": [{"name": f"c-{name}", "steps": ["s"]}]}
    return _fake


def test_staged_skips_all_modules_when_cancelled():
    """cancel_check 恒真：所有模块与冒烟都不开跑，回空 modules + cancelled 标记。"""
    async def _run():
        modules_info = [{"name": "登录", "features": ["a"]}, {"name": "支付", "features": ["b"]}]
        calls = []
        with patch.object(ai_case_generator, "_call_llm_for_module", new=_stub_module_llm(calls)), \
             patch.object(ai_case_generator, "_call_llm_for_smoke", new=AsyncMock(return_value={"name": "冒烟测试", "cases": []})):
            out = await ai_case_generator._call_llm_staged(
                "doc", "任务", modules_info, _noop_p, cancel_check=_true_cancel
            )
        assert out["modules"] == []
        assert out.get("cancelled") is True
        assert calls == []                  # 一条 LLM 请求都不该发

    asyncio.run(_run())


def test_staged_generates_normally_without_cancel():
    """cancel_check 恒假：模块照常产出，结果里不带 cancelled 内部标记。"""
    async def _run():
        modules_info = [{"name": "登录", "features": ["a"]}, {"name": "支付", "features": ["b"]}]
        calls = []
        with patch.object(ai_case_generator, "_call_llm_for_module", new=_stub_module_llm(calls)), \
             patch.object(ai_case_generator, "_call_llm_for_smoke", new=AsyncMock(return_value={"name": "冒烟测试", "cases": []})):
            out = await ai_case_generator._call_llm_staged(
                "doc", "任务", modules_info, _noop_p, cancel_check=_false_cancel
            )
        names = {mod["name"] for mod in out["modules"]}
        assert names == {"登录", "支付"}
        assert sorted(calls) == ["支付", "登录"]
        assert "cancelled" not in out

    asyncio.run(_run())


# ── 覆盖补盲：命中取消后不再发 LLM ────────────────────────────────────────────

def test_coverage_supplement_skips_when_cancelled():
    async def _run():
        cases_data = {"modules": [{"name": "登录", "cases": [{"id": "LOGIN-001", "name": "a"}]}]}
        optimize = AsyncMock(return_value=[{"name": "new", "steps": ["x"]}])
        with patch.object(ai_case_generator, "_optimize_one_module", new=optimize):
            out = await ai_case_generator._coverage_supplement_round(
                cases_data, _noop_p, cancel_check=_true_cancel
            )
        assert optimize.call_count == 0     # 取消后不该再烧 token 补盲
        assert len(out["modules"][0]["cases"]) == 1   # 原用例保留不动

    asyncio.run(_run())


def test_coverage_supplement_runs_without_cancel():
    async def _run():
        cases_data = {"modules": [{"name": "登录", "cases": [{"id": "LOGIN-001", "name": "a"}]}]}
        optimize = AsyncMock(return_value=[{"name": "new", "steps": ["x"]}])
        with patch.object(ai_case_generator, "_optimize_one_module", new=optimize):
            await ai_case_generator._coverage_supplement_round(
                cases_data, _noop_p, cancel_check=_false_cancel
            )
        assert optimize.call_count == 1

    asyncio.run(_run())


# ── generate() 首个探针命中即返回空取消结果 ───────────────────────────────────

def test_generate_returns_empty_cancelled_result_before_parsing():
    """cancel_check 一开始就命中：不解析、不调 LLM、不导出空文件，回合法空结果。"""
    async def _run():
        out = await ai_case_generator.generate(
            task_name="任务", content="一些需求内容", cancel_check=_true_cancel
        )
        assert out["cancelled"] is True
        assert out["case_count"] == 0
        assert out["files"] == {}
        assert out["cases_data"]["modules"] == []
        assert out["cancel_note"]

    asyncio.run(_run())


# ── 打桩用的探针与进度回调 ────────────────────────────────────────────────────

async def _true_cancel():
    return True


async def _false_cancel():
    return False


async def _noop_p(pct, stage):
    return None
