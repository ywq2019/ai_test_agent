"""
统一 LLM 调用工具模块。

自动根据 API URL 和模型名判断接口格式：
  - anthropic.com → Anthropic 原生格式（/v1/messages，顶层 system）
  - 其他 URL + claude 模型（第三方代理）→ 顶层 system（/v1/chat/completions）
  - 其他 URL + 非 claude 模型（DeepSeek/Qwen/GPT 等）→ 标准 OpenAI 格式（messages[0] 放 system role）
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Optional, Dict, Any

import httpx
from loguru import logger


def _detect_format(base_url: str, model: str) -> str:
    """
    返回应使用的 API 格式：
      'anthropic'   → Anthropic 官方 /v1/messages
      'claude_proxy' → 第三方 Claude 代理，顶层 system + /v1/chat/completions
      'openai'      → 标准 OpenAI 兼容，system 放 messages[0]
    """
    if "anthropic.com" in base_url:
        return "anthropic"
    if "claude" in (model or "").lower():
        return "claude_proxy"
    return "openai"


def _build_user_content(
    fmt: str,
    user_prompt: str,
    images: Optional[list] = None,
):
    """
    组装 user 消息内容。

    无图片时返回原始字符串（不改变现有请求结构）；有图片时按各自格式拼多模态 content 数组，
    图片以 base64 data 形式内嵌（images 元素：{"media_type", "data"}）。
    """
    if not images:
        return user_prompt

    if fmt == "anthropic":
        blocks = [{"type": "text", "text": user_prompt}]
        for im in images:
            blocks.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": im.get("media_type") or "image/png",
                    "data": im.get("data", ""),
                },
            })
        return blocks

    # openai / claude_proxy：统一用 image_url + data URI
    blocks = [{"type": "text", "text": user_prompt}]
    for im in images:
        media_type = im.get("media_type") or "image/png"
        blocks.append({
            "type": "image_url",
            "image_url": {"url": f"data:{media_type};base64,{im.get('data', '')}"},
        })
    return blocks


# 各模型单次输出 token 的厂商硬上限（前缀匹配，未收录的模型不限制）。
# 超上限请求会被直接拒：dashscope 返回 400「Range of max_tokens should be [1, 8192]」，
# 调用方传得再大也拿不到更多输出，反而整条生成链失败，故在此中枢统一 clamp。
# 只收录实测/文档确认会硬拒的模型（2026-11-11 用本仓 key 实测）：
#   qwen-max 16000→400、8192→200；qwen-plus / qwen-flash / qwen-long 16000→200（容忍，不收录）；
#   qwen-turbo 限流 429 测不了，按文档保守收录；qwen-vl 系列解读失败有降级兜底，不收录。
_MODEL_MAX_OUTPUT = {
    "qwen-max": 8192,
    "qwen-turbo": 8192,
    "deepseek-chat": 8192,
}

# 可重试的 HTTP 状态码：5xx 网关/服务端错误 + 429 限流。
# 429 必须重试：分段并发提取撞限流时若直接放弃，该批次会被调用方静默吞掉
# （模块识别少一批、需求拆解少一段），需求分析就不完整了。
_RETRYABLE_STATUS = {429, 502, 503, 504}


# ── 运行时 LLM 配置（跨进程共享）───────────────────────────────────────
# 大模型配置页保存原先只改本进程 settings + 写代码目录 .env：容器部署下
# app/worker 是两进程两文件系统，worker 永远读不到新 Key（401 invalid_api_key），
# 且 app 容器重建后写在其可写层的 .env 也会丢。改为落盘数据卷（UPLOAD_DIR
# 父目录，即 /data，app/worker 共享挂载），两进程调用时按 mtime 缓存读取。
_RUNTIME_CFG_CACHE: Dict[str, Any] = {"mtime": None, "data": {}}


def runtime_config_path() -> Path:
    """运行时配置文件路径：数据卷根目录下 llm_config.json（本地裸机为工作区根）。"""
    from tools.config import settings
    return Path(settings.UPLOAD_DIR).resolve().parent / "llm_config.json"


def load_runtime_llm_config() -> dict:
    """读运行时配置；文件不存在/损坏返回空 dict（回退 settings）。mtime 变化才重读。"""
    p = runtime_config_path()
    try:
        mt = p.stat().st_mtime
    except OSError:
        return {}
    if _RUNTIME_CFG_CACHE["mtime"] != mt:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            _RUNTIME_CFG_CACHE["data"] = data if isinstance(data, dict) else {}
        except Exception:
            _RUNTIME_CFG_CACHE["data"] = {}
        _RUNTIME_CFG_CACHE["mtime"] = mt
    return _RUNTIME_CFG_CACHE["data"] or {}


def save_runtime_llm_config(**updates) -> None:
    """合并写入运行时配置（原子替换），供配置页保存时调用；None 值跳过。"""
    p = runtime_config_path()
    cfg = load_runtime_llm_config()
    cfg.update({k: v for k, v in updates.items() if v is not None})
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    _RUNTIME_CFG_CACHE["mtime"] = None  # 本进程下次读取强制刷新


def get_llm_credentials() -> tuple:
    """统一凭据出口 (api_key, base_url, model)：运行时配置优先，缺省回退 settings。

    所有 LLM/embedding 调用与配置守卫都必须走这里，保证配置页保存后
    app 与 worker 两进程无需重启同时生效。
    """
    from tools.config import settings
    cfg = load_runtime_llm_config()
    api_key = cfg.get("AI_API_KEY") or settings.AI_API_KEY
    base_url = (cfg.get("AI_API_URL") or settings.AI_API_URL or "").rstrip("/")
    model = cfg.get("AI_MODEL") or settings.AI_MODEL or "deepseek-v4-flash"
    return api_key, base_url, model


def _cap_max_tokens(model: str, max_tokens: int) -> int:
    """把 max_tokens 压到模型厂商硬上限内；未收录模型原样返回。"""
    name = (model or "").strip().lower()
    for prefix, cap in _MODEL_MAX_OUTPUT.items():
        if name.startswith(prefix) and max_tokens > cap:
            logger.warning(
                f"[llm_client] max_tokens={max_tokens} 超过模型 {model} 上限 {cap}，已自动下调"
            )
            return cap
    return max_tokens


def _build_request(
    fmt: str,
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 8192,
    temperature: Optional[float] = None,
    response_format: Optional[Dict[str, Any]] = None,
    images: Optional[list] = None,
) -> tuple[str, dict, dict]:
    """
    返回 (url, headers, payload)。
    """
    max_tokens = _cap_max_tokens(model, max_tokens)
    extra = {}
    if temperature is not None:
        extra["temperature"] = temperature
    if response_format is not None:
        extra["response_format"] = response_format

    user_content = _build_user_content(fmt, user_prompt, images)

    if fmt == "anthropic":
        url = f"{base_url}/v1/messages"
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_content}],
            **extra,
        }

    elif fmt == "claude_proxy":
        # 第三方 Claude 代理：要求 system 在顶层，不放 messages 数组里
        url = f"{base_url}/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "content-type": "application/json",
        }
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_content}],
            **extra,
        }

    else:  # openai
        # 标准 OpenAI 兼容：system 放 messages[0]
        url = f"{base_url}/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "content-type": "application/json",
        }
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user",   "content": user_content},
            ],
            **extra,
        }

    return url, headers, payload


def _parse_response(fmt: str, data: dict) -> str:
    """
    从响应 JSON 中提取文本内容，兼容多种代理响应格式。
    """
    if fmt == "anthropic":
        content_field = data.get("content")
        if not content_field:
            raise ValueError(f"Anthropic API 返回无 content 字段，响应: {str(data)[:200]}")

        if isinstance(content_field, str):
            return content_field

        if isinstance(content_field, list):
            # 过滤出 text block（跳过 thinking block 等）
            text_blocks = [
                b for b in content_field
                if isinstance(b, dict) and b.get("type") == "text"
            ]
            if not text_blocks:
                raise ValueError(f"Anthropic API 未返回 text block，content={content_field}")
            block = text_blocks[0]
            text = (block.get("text", "") or block.get("content", "")
                    or block.get("value", "") or block.get("message", ""))
            if not text:
                raise ValueError(f"Anthropic text block 内容为空，block={block}")
            return text

        raise ValueError(f"Anthropic content 格式未知: {type(content_field)}")

    else:  # openai / claude_proxy 响应格式相同
        # 优先尝试 OpenAI choices 格式
        if data.get("choices"):
            msg = data["choices"][0]["message"]
            content = (msg.get("content") or "").strip()
            if content:
                return content
            # reasoner 模型（如 DeepSeek-R1）：content 为空时从 reasoning_content 里找 JSON
            reasoning = (msg.get("reasoning_content") or "").strip()
            if reasoning:
                # 同时搜索 JSON 对象 { 和数组 [，取最长的完整结构
                candidates = []

                def _extract_balanced(text, open_ch, close_ch):
                    results = []
                    for i, ch in enumerate(text):
                        if ch == open_ch:
                            depth, j = 0, i
                            while j < len(text):
                                if text[j] == open_ch:  depth += 1
                                elif text[j] == close_ch:
                                    depth -= 1
                                    if depth == 0:
                                        results.append(text[i:j+1])
                                        break
                                j += 1
                    return results

                candidates += _extract_balanced(reasoning, '{', '}')
                candidates += _extract_balanced(reasoning, '[', ']')

                if candidates:
                    best = max(candidates, key=len)
                    if len(best) > 50:
                        logger.warning(f"[llm_client] content 为空，从 reasoning_content 提取 JSON，len={len(best)}")
                        return best
            return ""
        # 部分代理返回 Anthropic 格式响应
        if data.get("content"):
            content = data["content"]
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                text_blocks = [b for b in content if isinstance(b, dict) and b.get("type") == "text"]
                if text_blocks:
                    return text_blocks[0].get("text", "")
        raise ValueError(f"无法解析 LLM 响应格式，响应: {str(data)[:300]}")


async def call_llm(
    system_prompt: str,
    user_prompt: str,
    *,
    max_tokens: int = 8192,
    temperature: Optional[float] = None,
    response_format: Optional[Dict[str, Any]] = None,
    timeout_secs: int = 90,
    retries: int = 3,
    semaphore: Optional[asyncio.Semaphore] = None,
    sem_timeout: float = 60.0,
    images: Optional[list] = None,
    model_override: Optional[str] = None,
) -> str:
    """
    统一 LLM 调用入口。

    自动从 settings 读取 AI_API_KEY / AI_API_URL / AI_MODEL，
    根据 URL 和模型名自动选择正确的请求格式和响应解析方式。

    参数：
        system_prompt  系统提示词
        user_prompt    用户提示词
        max_tokens     最大输出 token 数
        temperature    采样温度（None 则不传，让模型用默认值）
        timeout_secs   单次请求超时（秒）
        retries        可重试错误的最大重试次数
        semaphore      外部传入的并发信号量（None 则不限并发）
        sem_timeout    等待信号量的超时时间（秒）
        images         图片列表，元素为 {"media_type", "data"(base64)}；传入时请求为多模态
        model_override 指定本次调用的模型（如视觉模型），留空则用 AI_MODEL

    返回：
        模型输出的纯文本字符串

    异常：
        RuntimeError   配置缺失、信号量超时、全部重试耗尽
        ValueError     响应格式无法解析
        httpx.HTTPStatusError  API 返回 4xx/5xx 且不可重试
    """
    from tools.config import settings

    api_key, base_url, default_model = get_llm_credentials()
    model    = (model_override or "").strip() or default_model

    if not api_key or not base_url:
        raise RuntimeError("未配置 AI_API_KEY 或 AI_API_URL，请在大模型配置页填写后重试")

    fmt = _detect_format(base_url, model)
    url, headers, payload = _build_request(
        fmt, base_url, api_key, model,
        system_prompt, user_prompt,
        max_tokens=max_tokens,
        temperature=temperature,
        response_format=response_format,
        images=images,
    )

    logger.info(
        f"[llm_client] fmt={fmt} url={url} model={model}"
        + (f" images={len(images)}" if images else "")
    )

    # 可选并发保护
    if semaphore is not None:
        try:
            await asyncio.wait_for(semaphore.acquire(), timeout=sem_timeout)
        except asyncio.TimeoutError:
            raise RuntimeError(
                f"AI 服务繁忙，等待超过 {sem_timeout}s，请稍后重试"
            )

    last_exc: Exception = RuntimeError("未知错误")

    try:
        for attempt in range(1, retries + 1):
            try:
                async with httpx.AsyncClient(verify=False, timeout=timeout_secs) as client:
                    resp = await client.post(url, json=payload, headers=headers)
                    if resp.status_code in _RETRYABLE_STATUS:
                        raise httpx.HTTPStatusError(
                            f"Server error '{resp.status_code}' (retryable)",
                            request=resp.request, response=resp,
                        )
                    if resp.status_code >= 400:
                        logger.error(
                            f"[llm_client] API 返回错误 {resp.status_code}，"
                            f"响应体: {resp.text[:500]}"
                        )
                    resp.raise_for_status()
                    data = resp.json()
                break  # 成功退出重试

            except (httpx.TimeoutException, httpx.HTTPStatusError) as e:
                last_exc = e
                is_retryable = isinstance(e, httpx.TimeoutException) or (
                    isinstance(e, httpx.HTTPStatusError)
                    and e.response.status_code in _RETRYABLE_STATUS
                )
                if is_retryable and attempt < retries:
                    wait = attempt * 5
                    logger.warning(
                        f"[llm_client] 请求失败（第{attempt}次）: {e}，{wait}s 后重试..."
                    )
                    await asyncio.sleep(wait)
                    continue
                raise
        else:
            raise last_exc
    finally:
        if semaphore is not None:
            semaphore.release()

    return _parse_response(fmt, data)
