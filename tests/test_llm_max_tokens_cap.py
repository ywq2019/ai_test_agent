"""
LLM 请求 max_tokens 厂商硬上限 clamp 与兜底路径输入截断的离线回归。

背景：dashscope 的 qwen-max 单次输出上限为 8192，而 AI 用例生成的
_run_claude_subprocess / _call_llm 传的是 max_tokens=16000，请求被直接拒：
400「Range of max_tokens should be [1, 8192]」。模块识别各批次全部失败后回退
兜底单次生成，同样 400，且该路径无 try/except 兜底，整条生成任务落 failed。
修复在 tools/llm_client._build_request 中枢按模型前缀 clamp（_MODEL_MAX_OUTPUT），
所有调用方自动受益；同时兜底路径输入截断从 3 万字降到 2 万字，给 qwen-max 的
32k 上下文留余量（3 万字中文 + 系统词/方法论会贴边甚至超输入上限）。

覆盖：qwen 系列被 clamp 到上限、带后缀的变体名前缀命中、未收录模型原样透传、
低于上限不改写、兜底路径超长输入被截到 2 万字量级。

纯函数 + 打桩，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import asyncio
import os
import sys
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from skills.ai_case_generator import ai_case_generator
from tools import llm_client

_GOOD_LLM_JSON = '{"title": "t", "modules": []}'


def _payload_max_tokens(model: str, max_tokens: int) -> int:
    _url, _headers, payload = llm_client._build_request(
        "openai", "https://example.com/v1", "k", model, "sys", "user",
        max_tokens=max_tokens,
    )
    return payload["max_tokens"]


# ── 中枢 clamp：超厂商上限必须压下来 ──────────────────────────────────────────

def test_qwen_max_clamped_to_8192():
    """qwen-max 输出上限 8192，传 16000 必须被压到 8192，否则 dashscope 拒 400。"""
    assert _payload_max_tokens("qwen-max", 16000) == 8192


def test_qwen_variant_prefix_clamped():
    """带后缀的变体名（-latest / 日期版）也要前缀命中 qwen-max 上限。"""
    assert _payload_max_tokens("qwen-max-latest", 16000) == 8192
    assert _payload_max_tokens("qwen-max-2025-01-25", 9000) == 8192


def test_proven_tolerant_models_not_over_clamped():
    """实测容忍 16000 的模型（plus/flash/long）不能被误压到 8192，否则白白砍输出。"""
    assert _payload_max_tokens("qwen-plus", 16000) == 16000
    assert _payload_max_tokens("qwen-flash", 16000) == 16000
    assert _payload_max_tokens("qwen-long", 16000) == 16000
    assert _payload_max_tokens("qwen-vl-max", 4000) == 4000


def test_below_cap_untouched():
    """没超上限的请求不能被改写，避免误伤小请求。"""
    assert _payload_max_tokens("qwen-max", 2048) == 2048
    assert _payload_max_tokens("qwen-turbo", 1024) == 1024


def test_unlisted_model_passthrough():
    """未收录模型（Claude / qwen3 等）保持调用方原值，clamp 不能一刀切。"""
    assert _payload_max_tokens("claude-3-7-sonnet-latest", 16000) == 16000
    assert _payload_max_tokens("qwen3-max", 16000) == 16000
    assert _payload_max_tokens("deepseek-reasoner", 16000) == 16000


def test_cap_table_is_evidence_based():
    """上限表只收实测硬拒的模型：qwen-max 必须在，实测容忍的 plus 必须在表外。"""
    assert "qwen-max" in llm_client._MODEL_MAX_OUTPUT
    assert "qwen-plus" not in llm_client._MODEL_MAX_OUTPUT
    assert "qwen-flash" not in llm_client._MODEL_MAX_OUTPUT


# ── 兜底单次生成：超长输入要截断，别贴模型上下文上限 ───────────────────────────

def test_call_llm_truncates_oversized_input():
    """6 万字输入进兜底路径后，发给模型的 prompt 应被截到 2 万字量级。"""
    captured = {}

    async def _fake_llm(system_prompt, prompt, **kw):
        captured["prompt"] = prompt
        return _GOOD_LLM_JSON

    async def _run():
        with patch("tools.llm_client.call_llm", new=AsyncMock(side_effect=_fake_llm)):
            return await ai_case_generator._call_llm("需求占位文本" * 12000, "任务")

    asyncio.run(_run())
    # 2 万字截断 + 提示词骨架，留出余量；历史上是 3 万字，qwen-max 32k 上下文贴边
    assert len(captured["prompt"]) < 24000, f"prompt 过长: {len(captured['prompt'])}"
    assert "内容已截断" in captured["prompt"]


# ── 429 限流必须重试，不能静默丢批 ───────────────────────────────────────────

def test_429_in_retryable_set():
    """限流 429 必须在重试集合里，否则分段并发丢批→需求分析不完整。"""
    assert 429 in llm_client._RETRYABLE_STATUS
    assert {502, 503, 504} <= llm_client._RETRYABLE_STATUS


class _FakeResp:
    def __init__(self, status):
        self.status_code = status
        self.text = '{"error": "throttled"}'
        self.request = httpx.Request("POST", "https://example.com/v1/chat/completions")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("err", request=self.request, response=self)

    def json(self):
        return {"choices": [{"message": {"content": "ok"}}]}


class _FakeClient:
    """按序返回预设响应的假 httpx.AsyncClient。"""

    def __init__(self, statuses):
        self._statuses = statuses
        self.calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, *a, **kw):
        idx = min(self.calls, len(self._statuses) - 1)
        self.calls += 1
        return _FakeResp(self._statuses[idx])


def test_call_llm_retries_on_429():
    """第一次 429、第二次 200：应重试拿到结果，而不是把异常抛给调用方丢批。"""
    fake = _FakeClient([429, 200])

    async def _run():
        with patch.object(llm_client.httpx, "AsyncClient", lambda **kw: fake), \
             patch.object(asyncio, "sleep", new=AsyncMock()):
            return await llm_client.call_llm(
                "sys", "user", max_tokens=100, timeout_secs=5, retries=3,
            )

    result = asyncio.run(_run())
    assert result == "ok"
    assert fake.calls == 2, f"应重试一次，实际调用 {fake.calls} 次"


def test_call_llm_still_raises_on_400():
    """400 是请求体问题（重试无意义），必须照旧直抛，不能被 429 重试误伤。"""
    fake = _FakeClient([400])

    async def _run():
        with patch.object(llm_client.httpx, "AsyncClient", lambda **kw: fake), \
             patch.object(asyncio, "sleep", new=AsyncMock()):
            return await llm_client.call_llm(
                "sys", "user", max_tokens=100, timeout_secs=5, retries=3,
            )

    try:
        asyncio.run(_run())
        raise AssertionError("400 应直抛 HTTPStatusError")
    except httpx.HTTPStatusError:
        pass
    assert fake.calls == 1, "400 不该重试"
