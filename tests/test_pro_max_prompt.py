"""
test-case-pro-max 提示词模板与 .format 兼容性的离线回归。

背景：_call_llm 的兜底单次生成路径会把 skills/test_case_pro_max/prompt.yaml 的
user_prompt_template 交给 str.format(task_name=..., content=...) 渲染。模板里除了
{task_name}/{content} 两个真占位符，还有一段 JSON 结构示例与「第一个字符必须是{，
最后一个字符必须是}」这类字面花括号；这些字面花括号若不写成 {{ }}，.format 会把
花括号内的文字当成占位符名，抛 KeyError（字段名就是花括号里那段中文），整次生成
直接失败。该路径只在模块识别回空时触发，平时不易暴露，故用离线用例钉死。

覆盖：随包模板能被 .format 干净渲染、渲染后字面花括号还原为单层、
_call_llm 在模板写坏时降级到默认提示词而不是抛异常、模板正常时走 pro_max 提示词。

纯函数 + 打桩，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import asyncio
import os
import sys
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from skills.ai_case_generator import ai_case_generator

_GOOD_LLM_JSON = '{"title": "t", "modules": []}'


# ── 随包模板必须能被 .format 干净渲染 ─────────────────────────────────────────

def test_shipped_prompt_yaml_formats_cleanly():
    """模板里的字面花括号必须已转义，否则 .format 抛 KeyError 打挂兜底生成。"""
    pro_max = ai_case_generator._load_pro_max_skill()
    assert pro_max, "prompt.yaml 应存在且非空"
    # 不抛异常即通过；历史上这里抛 KeyError('，最后一个字符必须是')
    rendered = pro_max["user_prompt_template"].format(
        task_name="任务X", content="一些需求"
    )
    assert "任务X" in rendered
    assert "一些需求" in rendered


def test_rendered_template_restores_single_braces():
    """{{ }} 渲染后应还原为单层 { }，保证给模型的 JSON 示例结构正确。"""
    pro_max = ai_case_generator._load_pro_max_skill()
    rendered = pro_max["user_prompt_template"].format(task_name="T", content="c")
    assert '"modules": [' in rendered
    assert '{{' not in rendered and '}}' not in rendered   # 不该残留双花括号


# ── _call_llm：模板写坏要降级，不能抛 ──────────────────────────────────────────

def _run_call_llm(pro_max_stub):
    """打桩 _load_pro_max_skill 与 tools.llm_client.call_llm，跑一次 _call_llm，返回 (结果, 捕获的prompt)。"""
    captured = {}

    async def _fake_llm(system_prompt, prompt, **kw):
        captured["prompt"] = prompt
        captured["system"] = system_prompt
        return _GOOD_LLM_JSON

    async def _run():
        with patch.object(ai_case_generator, "_load_pro_max_skill", return_value=pro_max_stub), \
             patch("tools.llm_client.call_llm", new=AsyncMock(side_effect=_fake_llm)):
            return await ai_case_generator._call_llm("需求内容超过五十字的占位文本" * 4, "任务")

    return asyncio.run(_run()), captured


def test_call_llm_degrades_on_malformed_template():
    """模板残留未转义花括号时：降级到默认提示词继续跑，绝不把生成任务打挂。"""
    bad = {
        "system_prompt": "sys",
        # 字面花括号未转义 → .format 必抛 KeyError
        "user_prompt_template": "第一个字符必须是{，最后一个字符必须是} {content}",
    }
    result, captured = _run_call_llm(bad)
    assert result == {"title": "t", "modules": []}          # 正常返回，没抛
    # 降级后用的是默认提示词（「生成完整测试用例集」），而不是 pro_max 的「生成完整功能测试用例集」
    assert "生成完整测试用例集" in captured["prompt"]


def test_call_llm_uses_pro_max_when_template_valid():
    """模板正常时仍走 pro_max 增强提示词，降级逻辑不能误伤好模板。"""
    good = {
        "system_prompt": "sys-pro-max",
        "user_prompt_template": "请为任务「{task_name}」生成完整功能测试用例集。\n{content}",
    }
    result, captured = _run_call_llm(good)
    assert result == {"title": "t", "modules": []}
    assert "生成完整功能测试用例集" in captured["prompt"]
    assert captured["system"].startswith("sys-pro-max")   # 后面会被 _inject_methodology 追加方法论
