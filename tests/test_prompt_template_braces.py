"""
skills/prompts/*.yaml 模板花括号合规的离线回归（防 .format / format_map 崩溃）。

背景：prompt_loader.render_user 对 user_template 执行 format_map(_SafeDict)，
而 test_case_pro_max/prompt.yaml 的 user_prompt_template 走 str.format()。两条通道
都会把模板里未转义的字面花括号当占位符解析：含冒号的（如示例 JSON {"rules": [...]}）
抛 ValueError「Invalid format specifier」，纯 .format 通道连 {中文} 都会抛 KeyError
（曾导致兜底单次生成整段失败）。system 字段原样返回、不过格式化，可放心写裸花括号，
因此本守卫只检查会被渲染的 user_template / user_prompt_template。

覆盖：prompts 目录下每个 user_template 解析后不存在「非标识符」字段名（即没有未转义
字面花括号）、render_user 空参渲染不抛异常。

纯函数，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import os
import re
import string
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from skills import prompt_loader

_CLEAN = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_FMT = string.Formatter()


def _suspicious_fields(template: str):
    """返回模板里被当成占位符、但名字不是合法标识符的字段（= 未转义的字面花括号）。"""
    out = []
    for _lit, field_name, _spec, _conv in _FMT.parse(template or ""):
        if field_name is None:
            continue
        if not _CLEAN.match(field_name):
            out.append(field_name)
    return out


def _prompt_files():
    return sorted(p.name for p in prompt_loader.PROMPTS_DIR.glob("*.yaml"))


def test_every_user_template_has_no_unescaped_literal_braces():
    """所有会被 format_map 渲染的 user_template 都不能残留未转义字面花括号。"""
    offenders = []
    for fname in _prompt_files():
        data = prompt_loader._load_yaml(fname)
        for key, entry in (data or {}).items():
            if not isinstance(entry, dict):
                continue
            bad = _suspicious_fields(entry.get("user_template") or "")
            if bad:
                offenders.append((fname, key, bad[:2]))
    assert not offenders, f"存在未转义字面花括号的模板: {offenders}"


def test_render_user_does_not_raise_for_any_key():
    """空参渲染每个 key：含冒号的非法 format spec 会在这里抛 ValueError。"""
    for fname in _prompt_files():
        data = prompt_loader._load_yaml(fname)
        for key in (data or {}):
            if not isinstance((data or {})[key], dict):
                continue
            prompt_loader.render_user(fname, key)   # 不抛即通过


def test_prompt_files_discovered():
    """守卫本身要真的扫到文件，否则空目录会让上面两条假绿。"""
    assert _prompt_files(), "prompts 目录应至少有一个 yaml"
