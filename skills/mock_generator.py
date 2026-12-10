"""
Mock 接口 AI 生成器

复用平台既有能力：
- prompt 来自 skills/prompts/mock_gen.yaml（prompt_loader 加载）
- 输入解析复用 skills/api_case_generator.ApiCaseGenerator 的 curl / URL 解析
- LLM 调用走 tools/llm_client.call_llm（JSON 模式）
- 输出 JSON 解析复用 skills/ai_case_generator 的三级修复链
  （_sanitize_json_string → _repair_invalid_escapes → _repair_truncated_json）
- 响应体动态语法用 tools/mock_template.render_mock 做合法性自检（试渲染兜底）

对外入口：MockAiGenerator().generate(...) -> list[dict]（预览规则，不落库）
"""
import json
import re
from typing import Any, Dict, List, Optional

from loguru import logger

from tools.llm_client import call_llm
from tools.mock_template import render_mock, supports_dynamic
from skills.prompt_loader import get_system, render_user

# 允许的场景标签（与 prompt 约定一致）
_SCENARIOS = {"成功", "参数错误", "鉴权失败", "空数据"}
_MAX_RULES = 8


def _strip_code_fence(raw: str) -> str:
    """去掉 ```json ... ``` / ``` ... ``` 包裹。"""
    s = (raw or "").strip()
    m = re.match(r"^```(?:json)?\s*(.+?)\s*```$", s, re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else s


def _parse_llm_json(raw: str) -> Optional[Dict[str, Any]]:
    """把 LLM 输出解析成 dict，复用 ai_case_generator 的 JSON 修复链。失败返回 None。"""
    from skills.ai_case_generator import (
        _sanitize_json_string, _repair_invalid_escapes, _repair_truncated_json,
    )
    s = _strip_code_fence(raw)
    # 截取第一个 { 到结尾，抵御前后夹杂说明文字
    start = s.find("{")
    if start == -1:
        return None
    s = s[start:]
    try:
        s = _sanitize_json_string(s)
        s = _repair_invalid_escapes(s)
        s = _repair_truncated_json(s)
        return json.loads(s)
    except Exception as e:
        logger.warning(f"[mock_generator] LLM JSON 解析失败: {type(e).__name__}: {e}")
        return None


def _build_hints(text: str, kind: str, case_context: Optional[Dict]) -> str:
    """把 curl / URL / 已有用例解析成结构化提示文本，喂给模型对齐 method/path。"""
    lines: List[str] = []
    if kind == "curl":
        try:
            from skills.api_case_generator import ApiCaseGenerator
            info = ApiCaseGenerator()._parse_curl_input(text)
        except Exception:
            info = None
        if info:
            lines.append(f"- method: {info.get('method')}")
            lines.append(f"- path: {info.get('path')}")
            if info.get("params"):
                lines.append(f"- query 参数: {json.dumps(info['params'], ensure_ascii=False)}")
            if info.get("body") is not None:
                lines.append(f"- 请求体: {json.dumps(info['body'], ensure_ascii=False)[:500]}")
    elif kind == "case" and case_context:
        lines.append(f"- method: {str(case_context.get('method', 'GET')).upper()}")
        lines.append(f"- path: {case_context.get('path', '/')}")
        real = case_context.get("real_response")
        if real is not None:
            real_str = real if isinstance(real, str) else json.dumps(real, ensure_ascii=False)
            lines.append(f"- 真实响应体（请贴合其字段结构生成）：{real_str[:2000]}")
    if not lines:
        return "（无结构化提示，请从原文自行识别 method/path）"
    return "\n".join(lines)


def _validate_body(body: Any) -> tuple[str, List[str]]:
    """规范化 response_body 为字符串模板，并做合法性自检（能否 json.loads + 试渲染）。"""
    warnings: List[str] = []
    if isinstance(body, (dict, list)):
        body_str = json.dumps(body, ensure_ascii=False)
    else:
        body_str = str(body or "")
    try:
        json.loads(body_str)
    except Exception:
        warnings.append("response_body 不是合法 JSON，请在预览中修正")
        return body_str, warnings
    # 试渲染：动态模板应能展开且结果仍是合法 JSON
    if supports_dynamic(body_str):
        try:
            json.loads(render_mock(body_str, seed=1))
        except Exception:
            warnings.append("动态模板渲染异常，请检查 Mock.js 语法")
    return body_str, warnings


def _clean_rule(raw: Dict[str, Any], source: str, ai_prompt: str) -> Dict[str, Any]:
    method = str(raw.get("method") or "GET").upper()
    if method not in ("GET", "POST", "PUT", "DELETE", "PATCH", "ANY"):
        method = "GET"
    path = str(raw.get("path") or "/").strip()
    if not path.startswith("/"):
        path = "/" + path
    body_str, warnings = _validate_body(raw.get("response_body", "{}"))
    try:
        status = int(raw.get("status_code", 200))
    except (TypeError, ValueError):
        status = 200
    try:
        delay = int(raw.get("delay_ms", 0) or 0)
    except (TypeError, ValueError):
        delay = 0
    scenario = str(raw.get("scenario") or "").strip()
    if scenario not in _SCENARIOS:
        scenario = "成功" if 200 <= status < 300 else "参数错误"
    match_params = raw.get("match_params") if isinstance(raw.get("match_params"), dict) else {}
    resp_headers = raw.get("response_headers") if isinstance(raw.get("response_headers"), dict) else {}
    if not resp_headers:
        resp_headers = {"Content-Type": "application/json"}
    return {
        "name": str(raw.get("name") or "未命名 Mock").strip()[:255],
        "method": method,
        "path": path,
        "status_code": status,
        "match_params": match_params,
        "response_headers": resp_headers,
        "response_body": body_str,
        "delay_ms": delay,
        "scenario": scenario,
        "description": str(raw.get("description") or "").strip(),
        "enabled": True,
        "source": source,
        "ai_prompt": ai_prompt,
        "_warnings": warnings,
    }


class MockAiGenerator:

    async def generate(
        self,
        text: str,
        kind: str = "description",
        base_url: str = "",
        case_context: Optional[Dict] = None,
    ) -> List[Dict[str, Any]]:
        """根据接口输入生成多条 Mock 规则预览（不落库）。

        kind: description / swagger / curl / case
        """
        text = (text or "").strip()
        if not text and not (kind == "case" and case_context):
            raise ValueError("请提供接口描述、Swagger、curl 或已有用例内容")

        kind_label = {
            "description": "接口描述文本",
            "swagger": "Swagger / OpenAPI 定义",
            "curl": "curl 命令",
            "case": "已有接口用例（含真实响应）",
        }.get(kind, "接口描述文本")

        hints = _build_hints(text, kind, case_context)
        system = get_system("mock_gen.yaml", "generate_rules")
        user = render_user(
            "mock_gen.yaml", "generate_rules",
            kind_label=kind_label,
            base_url=base_url or "（未提供）",
            content=text or "（见结构化提示）",
            hints=hints,
        )

        from tools.config import settings
        raw = await call_llm(
            system, user,
            response_format={"type": "json_object"},
            temperature=getattr(settings, "AI_TEMPERATURE", None),
            max_tokens=8192,
            timeout_secs=90,
        )

        data = _parse_llm_json(raw)
        if not data or not isinstance(data.get("rules"), list):
            logger.warning("[mock_generator] 模型未返回 rules 数组")
            return []

        source = "from_case" if kind == "case" else "ai"
        ai_prompt = text if len(text) <= 4000 else text[:4000]
        rules: List[Dict[str, Any]] = []
        for item in data["rules"]:
            if not isinstance(item, dict):
                continue
            rules.append(_clean_rule(item, source, ai_prompt))
            if len(rules) >= _MAX_RULES:
                break
        logger.info(f"[mock_generator] 生成 {len(rules)} 条 Mock 规则（kind={kind}）")
        return rules
