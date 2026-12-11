"""
AI 测试用例生成器 — 通过本地 claude CLI 调用大模型生成 Markdown / XMind 格式用例文件
"""
import asyncio
import hashlib
import json
import shutil
import zipfile
import uuid
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple
from loguru import logger

# ── 全局 LLM 并发限制 ────────────────────────────────────────────────────────
# 限制整个系统同时进行的 LLM 调用总数，防止多用户并发时超出代理 QPS 导致 502 风暴
# 值 = 代理能稳定承受的最大并发数，可通过 .env LLM_CONCURRENCY 调整
from tools.config import settings as _settings
_LLM_CONCURRENCY = _settings.LLM_CONCURRENCY
_GLOBAL_LLM_SEM  = asyncio.Semaphore(_LLM_CONCURRENCY)
# Semaphore 等待超时（秒）：超过此时长说明系统过载，直接返回友好错误而非无限挂起
_LLM_SEM_TIMEOUT = _settings.LLM_SEM_TIMEOUT

# ── 后台生成任务并发计数 ──────────────────────────────────────────────────────
# 限制同时进行的 AI 生成任务数（每个任务内部会占用多个 LLM 调用槽位）
# 超出上限时接口直接返回 429，避免任务无限堆积
_MAX_ACTIVE_GENERATE = _settings.MAX_ACTIVE_GENERATE
_active_generate_count = 0
_active_generate_lock  = asyncio.Lock()


async def acquire_generate_slot() -> bool:
    """尝试获取一个生成任务槽位。返回 True 表示成功，False 表示已满。"""
    global _active_generate_count
    async with _active_generate_lock:
        if _active_generate_count >= _MAX_ACTIVE_GENERATE:
            return False
        _active_generate_count += 1
        return True


async def release_generate_slot() -> None:
    """释放一个生成任务槽位。"""
    global _active_generate_count
    async with _active_generate_lock:
        _active_generate_count = max(0, _active_generate_count - 1)


def get_active_generate_count() -> int:
    """返回当前正在进行的生成任务数（用于健康检查接口）。"""
    return _active_generate_count


def _uid() -> str:
    return uuid.uuid4().hex[:16]


# ── 需求图片解读：视觉模型 → 文字 ──────────────────────────────────────
# 图片不直接进用例生成 prompt：先让支持视觉的模型逐张解读为结构化文字，
# 再并入需求文本，这样模块识别、分段索引、逐模块生成链路全部保持不变。
IMAGE_DESC_BATCH = 3            # 单次请求最多带几张图（控制请求体大小与耗时）
IMAGE_DESC_CONCURRENCY = 2      # 图片解读并发批次数
IMAGE_DESC_MAX_CHARS = 80_000   # 解读文本并入需求时的总量上限（支持更多交互图）


async def describe_requirement_images(
    payloads: List[Dict[str, Any]],
    doc_text: str = "",
) -> Tuple[str, str]:
    """把需求图片交给视觉模型逐张解读为文字。

    payloads 元素为 DocumentParser.load_images 的输出（含 name/media_type/data）。
    返回 (合并后的解读文本, 面向用户的提示串)：模型不支持图片或请求失败时
    不抛异常，只返回已成功部分与原因，因为缺图不应阻断纯文本需求的用例生成。
    """
    if not payloads:
        return "", ""

    from tools.llm_client import call_llm
    from skills.prompt_loader import get_system, render_user

    vision_model = (_settings.AI_VISION_MODEL or "").strip() or None
    system_prompt = get_system("ai_case_gen.yaml", "describe_images")
    context = (doc_text or "").strip()[:1200] or "（无文字需求，仅依据图片解读）"

    batches = [
        payloads[i:i + IMAGE_DESC_BATCH] for i in range(0, len(payloads), IMAGE_DESC_BATCH)
    ]
    # 图片请求体大、耗时长，额外限制批次并发，避免挤占文本生成的 LLM 槽位
    batch_sem = asyncio.Semaphore(IMAGE_DESC_CONCURRENCY)

    async def _run(batch: List[Dict[str, Any]]) -> str:
        async with batch_sem:
            names = "\n".join(f"{k}. {it['name']}" for k, it in enumerate(batch, 1))
            prompt = render_user(
                "ai_case_gen.yaml", "describe_images",
                image_count=len(batch), image_names=names, context=context,
            )
            return await call_llm(
                system_prompt, prompt,
                max_tokens=4000,
                temperature=0,
                timeout_secs=180,
                retries=2,
                semaphore=_GLOBAL_LLM_SEM,
                sem_timeout=_LLM_SEM_TIMEOUT,
                images=[{"media_type": it["media_type"], "data": it["data"]} for it in batch],
                model_override=vision_model,
            )

    results = await asyncio.gather(*[_run(b) for b in batches], return_exceptions=True)

    parts: List[str] = []
    failed = 0
    first_err = ""
    for b, res in zip(batches, results):
        if isinstance(res, BaseException):
            failed += len(b)
            if not first_err:
                first_err = f"{type(res).__name__}: {res}"
            logger.warning(f"需求图片解读失败（{len(b)} 张）: {type(res).__name__}: {res}")
            continue
        text = (res or "").strip()
        if text:
            parts.append(text)

    merged = "\n\n".join(parts)
    if len(merged) > IMAGE_DESC_MAX_CHARS:
        merged = merged[:IMAGE_DESC_MAX_CHARS] + "\n（图片解读内容超出上限，已截断）"
    body = f"# 需求图片解读\n\n{merged}\n" if merged else ""

    total = len(payloads)
    note = ""
    if failed and not parts:
        note = (f"{total} 张图片均未解读成功（{first_err[:180]}）；"
                "若所用模型不支持图片，请在 .env 配置 AI_VISION_MODEL 指定视觉模型后重试")
    elif failed:
        note = f"{failed}/{total} 张图片解读失败（{first_err[:120]}），已并入成功部分"

    logger.info(
        f"需求图片解读：{total - failed}/{total} 张成功，产出 {len(merged)} 字"
        + (f"，提示：{note}" if note else "")
    )
    return body, note


def _repair_truncated_json(raw: str) -> str:
    """尝试修复因 max_tokens 截断导致的不完整 JSON。
    策略：找到最后一个完整的顶层数组/对象元素，截断到那里并补齐闭合括号。
    """
    if not raw:
        return raw
    try:
        json.loads(raw)
        return raw  # 本来就合法，直接返回
    except json.JSONDecodeError:
        pass

    # 逐步从尾部裁剪，找到最后一个能合法闭合的位置
    # 策略：找最后一个 },  或 }] 的位置，在那里截断后补齐括号
    depth_map = {'{': '}', '[': ']'}
    stack = []
    last_good_pos = -1

    i = 0
    in_string = False
    escape = False
    while i < len(raw):
        c = raw[i]
        if escape:
            escape = False
        elif c == '\\' and in_string:
            escape = True
        elif c == '"':
            in_string = not in_string
        elif not in_string:
            if c in ('{', '['):
                stack.append(c)
            elif c in ('}', ']'):
                if stack and depth_map.get(stack[-1]) == c:
                    stack.pop()
                    if not stack:
                        last_good_pos = i  # 顶层完整闭合位置
        i += 1

    if last_good_pos > 0:
        # 截断到最后一个完整顶层元素结束位置，然后补齐外层括号
        truncated = raw[:last_good_pos + 1]
    else:
        # 没找到任何完整闭合点：去掉尾部残缺内容（逗号及之后），直到遇到 } 或 ]
        truncated = raw.rstrip()
        # 从尾部往前找，去掉最后一个不完整的元素
        for end in range(len(truncated) - 1, -1, -1):
            if truncated[end] in ('}', ']'):
                truncated = truncated[:end + 1]
                break
        else:
            return raw  # 完全无法修复

    # 重新计算还需要补什么括号
    stack2 = []
    in_string2 = False
    escape2 = False
    for c in truncated:
        if escape2:
            escape2 = False
        elif c == '\\' and in_string2:
            escape2 = True
        elif c == '"':
            in_string2 = not in_string2
        elif not in_string2:
            if c in ('{', '['):
                stack2.append(depth_map[c])
            elif c in ('}', ']'):
                if stack2 and stack2[-1] == c:
                    stack2.pop()
    suffix = ''.join(reversed(stack2))
    repaired = truncated + suffix
    try:
        json.loads(repaired)
        logger.warning(f"JSON 截断修复成功: 原始 {len(raw)} 字符 → 修复后 {len(repaired)} 字符")
        return repaired
    except json.JSONDecodeError:
        pass

    return raw  # 修复失败，返回原始内容让调用方处理


def _sanitize_json_string(raw: str) -> str:
    """修复 AI 在 JSON 字符串值内部输出的未转义控制字符和裸引号。

    两类问题都处理：
    1. 控制字符（换行/制表/回车等）→ 转为对应转义序列
    2. 字符串值内的裸 " 引号 → 转为 \\"

    对裸引号的判断策略：
    当 in_string=True 时遇到 "，向后扫描跳过空白，若下一个非空白字符
    是合法的 JSON 分隔符（, } ] :）或到达字符串末尾，则视为合法的
    闭合引号；否则视为嵌入式裸引号，替换为 \\"。
    """
    if not raw:
        return raw

    _escape_map = {'\n': '\\n', '\r': '\\r', '\t': '\\t', '\b': '\\b', '\f': '\\f'}
    # 紧跟闭合引号后合法的首个非空字符集合
    _CLOSING_FOLLOWERS = set(',}]:')

    result = []
    in_string = False
    escape = False
    n = len(raw)

    i = 0
    while i < n:
        ch = raw[i]
        if escape:
            result.append(ch)
            escape = False
        elif ch == '\\' and in_string:
            result.append(ch)
            escape = True
        elif ch == '"':
            if not in_string:
                # 开启字符串
                result.append(ch)
                in_string = True
            else:
                # 判断是闭合引号还是内嵌裸引号
                # 向前看：跳过空白，看下一个有效字符
                j = i + 1
                while j < n and raw[j] in (' ', '\t', '\n', '\r'):
                    j += 1
                next_ch = raw[j] if j < n else ''
                if next_ch in _CLOSING_FOLLOWERS or next_ch == '':
                    # 合法闭合
                    result.append(ch)
                    in_string = False
                else:
                    # 嵌入式裸引号，转义之
                    result.append('\\"')
        elif in_string and ch in _escape_map:
            result.append(_escape_map[ch])
        else:
            result.append(ch)
        i += 1

    return ''.join(result)


def _repair_invalid_escapes(raw: str) -> str:
    r"""修复 AI 在 JSON 字符串值里输出的非法转义序列。

    JSON 规范只允许 \" \\ \/ \b \f \n \r \t \uXXXX 这些转义。LLM 常把 Windows
    路径、日期、单位符号、正则等文本里的反斜杠原样写进字符串，形成非法转义
    （如 \\2、\\x、\\ 空格、\\u 后不足 4 位十六进制），导致 json.loads 抛
    `Invalid \\escape` 而整段用例被丢弃。这里把非法的 `\\X` 补成 `\\\\X`
    （保留字面反斜杠），非法的 `\\u`（后不足 4 位 hex）同样补成 `\\\\u`。
    合法转义与 `\\uXXXX` 原样保留。
    """
    if not raw or "\\" not in raw:
        return raw
    _VALID = set('"\\/bfnrt')
    _HEXDIG = set("0123456789abcdefABCDEF")
    out: List[str] = []
    in_string = False
    n = len(raw)
    i = 0
    while i < n:
        ch = raw[i]
        if in_string and ch == "\\":
            nxt = raw[i + 1] if i + 1 < n else ""
            if nxt in _VALID:
                out.append(ch)
                out.append(nxt)
                i += 2
                continue
            if nxt == "u":
                hexpart = raw[i + 2:i + 6]
                if len(hexpart) == 4 and all(c in _HEXDIG for c in hexpart):
                    out.append("\\u" + hexpart)
                    i += 6
                    continue
            # 非法转义：把单个反斜杠补成双反斜杠，下一个字符按普通内容重新处理
            out.append("\\\\")
            i += 1
            continue
        if ch == '"':
            in_string = not in_string
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _xml_escape(text: str) -> str:
    return (str(text)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&apos;"))


class AICaseGenerator:
    # 全文分段常量：每段 2 万字，段间 2000 字重叠，确保功能描述不被切割
    _SEGMENT_SIZE    = 20000
    _SEGMENT_OVERLAP =  2000

    def __init__(self):
        # 优先读 settings.AI_CASES_DIR，再兜底用相对路径
        # Docker 部署时 Volume 挂载 /data，在 .env.docker 设置 AI_CASES_DIR=/data/ai_cases 即可持久化
        import os as _os
        from tools.config import settings as _settings
        _default = _os.path.join(
            _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
            "ai_cases"
        )
        self.output_dir = Path(_settings.AI_CASES_DIR or _os.environ.get("AI_CASES_DIR", _default))
        self.output_dir.mkdir(parents=True, exist_ok=True)
        # 进程内分段索引缓存（doc_hash → segments 列表），避免重复切分
        self._segment_cache: Dict[str, list] = {}

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------
    async def generate(
        self,
        task_name: str,
        document_path: Optional[str] = None,
        content: Optional[str] = None,
        formats: Optional[List[str]] = None,
        progress_cb=None,
        rag_source_id: Optional[int] = None,   # 传入时先入库 RAG，生成时检索
        images: Optional[List[str]] = None,     # 需求图片路径（上传批次或本机目录），可为空
        auto_coverage_check: bool = True,       # 生成后默认跑一轮覆盖自检补盲，可关
        scope_instruction: Optional[str] = None,  # 自然语言限定生成范围/自定义指令，注入模块识别；留空=不限定
        gen_mode: str = "cases",                  # "cases"=完整测试用例（默认）；"points"=精简测试点（易读简述，不跑冒烟/覆盖）
        cancel_check=None,                      # async () -> bool：True 表示用户已请求取消
    ) -> Dict[str, Any]:
        """
        生成 AI 测试用例并保存为文件。
        document_path 和 content 二选一；都传时优先解析文档。
        images 为需求图片路径列表；document_path 是需求文件夹时，目录内图片会自动纳入。
        progress_cb: 可选异步回调 async (pct: int, stage: str)
        auto_coverage_check: True 时生成完成后逐模块跑一轮覆盖自检补充缺失场景。
        cancel_check: 协作式取消探针。命中后只在阶段边界与「每个模块开跑前」生效，
            已经飞出去的 LLM 调用不打断（打断会留下半截 JSON），等它自然返回后停；
            已完成的模块与导出文件照常保留，结果里带 cancelled=True。
        """
        if formats is None:
            formats = ["md", "xmind"]
        # 生成内容类型归一：只认 cases / points，其它值一律回退到用例
        if gen_mode not in ("cases", "points"):
            gen_mode = "cases"
        is_points = gen_mode == "points"

        # 记住最近一次进度值：取消收尾时要原地更新 stage 文案，
        # 绝不能把 percent 抬到 100（否则「已取消」配一条绿色满进度条自相矛盾）
        _last_pct = [0]

        async def _p(pct: int, stage: str):
            _last_pct[0] = pct
            if progress_cb:
                try:
                    await progress_cb(pct, stage)
                except Exception as _e:
                    logger.debug(f"progress_cb 推送失败（忽略）: {_e}")

        # ── 协作式取消 ──────────────────────────────────────────────────
        # 取消状态必须是本次调用的局部变量：ai_case_generator 是模块级单例，
        # 而平台允许同时跑多个生成任务，挂到 self 上会让一个任务的取消把另一个也带停。
        # 探针命中一次后就短路，不再反复查库。
        _cancel = {"hit": False}

        async def _cancelled() -> bool:
            if _cancel["hit"]:
                return True
            if cancel_check is None:
                return False
            try:
                if await cancel_check():
                    _cancel["hit"] = True
                    logger.info(f"AI 用例生成收到取消请求，将在当前阶段结束后停止: {task_name}")
                    return True
            except Exception as _ce:
                logger.debug(f"取消探针异常（忽略，继续生成）: {_ce}")
            return False

        def _cancelled_result(note: str) -> Dict[str, Any]:
            """取消时尚无任何用例产出：不导出空文件，只回一个合法的空结果。"""
            return {
                "task_name": task_name,
                "cases_data": {"title": f"{task_name} 完整测试用例集", "modules": []},
                "files": {},
                "case_count": 0,
                "cancelled": True,
                "cancel_note": note,
            }

        if await _cancelled():
            return _cancelled_result("取消时尚未开始解析需求文档")

        await _p(5, "文档上传完成，正在解析需求文档与图片...")
        doc_text, image_payloads, image_skipped, skipped_docs = await self._get_content(
            document_path, content, images
        )
        if not doc_text and not image_payloads:
            raise ValueError("未提供需求内容（文档路径、文本或图片均为空）")

        # HTML 深度清洗：document_parser 提取的 content 可能仍含大量 CSS/JS 噪音
        # 优先用 BeautifulSoup 精准提取正文，回退到正则清洗
        original_len = len(doc_text)
        try:
            from bs4 import BeautifulSoup, Comment
            import re as _re
            soup = BeautifulSoup(doc_text, "html.parser")

            # ── Step1: 只删语义明确的噪音标签，不做 class 关键词匹配（避免误伤正文）
            _NOISE_TAGS = [
                "script", "style", "head", "meta", "link", "noscript",
                "nav", "footer", "aside", "iframe", "svg", "canvas",
            ]
            for tag in soup(_NOISE_TAGS):
                tag.decompose()
            # 删除 HTML 注释
            for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
                comment.extract()

            # ── Step2: 优先从语义主内容区提取 ───────────────────────────
            _MAIN_SELECTORS = [
                "main", "article",
                "[role='main']",
                "#content", "#main", "#main-content", "#page-content",
                "#app-content", "#editor-content",
                ".main-content", ".page-content", ".article-content",
                ".wiki-content", ".doc-content", ".markdown-body",
                ".ql-editor", ".ProseMirror",
                ".requirement-content", ".spec-content",
            ]
            main_text = ""
            for sel in _MAIN_SELECTORS:
                try:
                    node = soup.select_one(sel)
                    if node:
                        candidate = node.get_text(separator="\n", strip=True)
                        if len(candidate) >= 200:
                            main_text = candidate
                            logger.info(f"主内容区命中选择器: {sel}，{len(main_text)} 字")
                            break
                except Exception as _e:
                    logger.debug(f"HTML 选择器 '{sel}' 匹配失败（跳过）: {_e}")
                    continue

            # 没有找到主内容区，退回全文 get_text
            if not main_text:
                main_text = soup.get_text(separator="\n", strip=True)
                logger.info(f"未命中主内容区，使用全文 get_text，{len(main_text)} 字")

            # ── Step3: 行级过滤——只去掉极短碎片和纯符号行，保留所有正文 ──
            lines_kept = []
            for line in main_text.splitlines():
                line = line.strip()
                if not line:
                    continue
                # 只过滤：纯符号/数字行 或 极短行（≤3字）
                if _re.fullmatch(r'[\d\s\-–—|/\\·•○●□■◆▷▶→←★☆※…。，,\.]+', line):
                    continue
                if len(line) <= 3:
                    continue
                lines_kept.append(line)

            # ── Step4: 合并多余空行 ───────────────────────────────────────
            cleaned = "\n".join(lines_kept)
            cleaned = _re.sub(r'\n{3,}', '\n\n', cleaned).strip()

            if len(cleaned) >= 200:
                doc_text = cleaned
                logger.info(f"BeautifulSoup 主内容提取: {original_len} → {len(doc_text)} 字")
            else:
                logger.warning(f"主内容提取结果过短({len(cleaned)}字)，保留原始内容")

        except ImportError:
            # BeautifulSoup 不可用，用 rag.clean_text 正则清洗
            try:
                from skills.rag import clean_text as _clean_text
                cleaned = _clean_text(doc_text)
                if len(cleaned) >= 200:
                    doc_text = cleaned
                    logger.info(f"正则清洗: {original_len} → {len(doc_text)} 字")
            except Exception as _e:
                logger.debug(f"正则清洗降级失败（忽略）: {_e}")
        except Exception as e:
            logger.warning(f"HTML 清洗失败，使用原始内容: {e}")

        if await _cancelled():
            return _cancelled_result("取消时尚未完成需求解析")

        # 需求图片：先由视觉模型逐张解读为文字，再并入需求文本，
        # 后续的模块识别与逐模块生成链路因此无需感知图片。
        image_note = ""
        if image_payloads:
            await _p(12, f"正在解读 {len(image_payloads)} 张需求图片...")
            img_text, image_note = await describe_requirement_images(image_payloads, doc_text)
            if img_text:
                doc_text = (doc_text + "\n\n" if doc_text else "") + img_text
            if image_skipped:
                skip_note = (
                    f"另有 {len(image_skipped)} 张图片未参与分析"
                    f"（{image_skipped[0].get('reason', '')}）"
                )
                image_note = f"{image_note}；{skip_note}" if image_note else skip_note
            logger.info(f"图片解读完成，需求文本增至 {len(doc_text)} 字")
        elif image_skipped:
            image_note = f"{len(image_skipped)} 张图片未能读取，未参与需求分析"

        # 计算文档哈希（用于变更检测 & 分段缓存 key）
        doc_hash = self._compute_doc_hash(doc_text)

        # RAG 入库：对全文（不截断）建立向量索引，覆盖文档所有章节
        if rag_source_id is not None:
            try:
                from skills.rag import index_document
                await index_document(rag_source_id, "ai_case", doc_text)
                logger.info(f"RAG: indexed full doc ({len(doc_text)}字) for ai_case:{rag_source_id}")
            except Exception as e:
                logger.warning(f"RAG index failed, will use segment index: {e}")

        # 构建全文分段索引（内存缓存），供各模块精准定位需求上下文
        doc_segments = self._build_segment_index(doc_text, doc_hash)

        # 打印本次生成实际生效的技能方法论，便于从日志确认“菜单 = 生成结果”
        try:
            from skills.case_skill_bridge import applied_summary
            logger.info(f"本次生成启用的技能方法论: {applied_summary()}")
        except Exception as _e:
            logger.debug(f"技能生效情况输出失败（忽略）: {_e}")

        # 分段生成优先：只要文档有内容就先做模块识别 + 逐模块生成，不再以
        # test_case_pro_max/prompt.yaml 是否存在作为总开关（方法论注入已由
        # case_skill_bridge 覆盖全部生成阶段）。文档为空时走 else 分支，
        # 由 _call_llm 给出“内容太少”的用户提示。
        # cancelled 先给默认值：只有分段调度能中途跳过模块，
        # 回退单次生成与空文档分支都是一次 LLM 调用，没有“部分完成”的概念。
        cancelled = False
        if doc_text.strip():
            # ── 分段生成模式 ──────────────────────────────────────────
            if await _cancelled():
                return _cancelled_result("取消时尚未开始识别功能模块")
            await _p(15, "正在分析需求文档，识别功能模块...")
            logger.info(f"AI 用例分段生成开始: {task_name}，内容 {len(doc_text)} 字，"
                        f"共 {len(doc_segments)} 个分段")

            # 模块提取：传全文，内部按段分批让 AI 识别所有模块
            # scope_instruction 非空时，AI 只识别指令范围内的功能模块，下游随之只覆盖这些模块
            try:
                if scope_instruction:
                    logger.info(f"已启用范围限定指令，模块识别将收窄: {scope_instruction[:120]}")
                modules_info = await self._extract_modules(
                    doc_text, rag_source_id=rag_source_id, scope_instruction=scope_instruction
                )
            except Exception as _e:
                modules_info = []
                logger.warning(f"模块识别异常，将进入回退分支（范围限定下会直接失败）: {_e}")
                await _p(20, "正在调用 AI 整体生成用例...")

            requirements: list = []
            if modules_info:
                total_mod = len(modules_info)
                await _p(20, f"识别到 {total_mod} 个功能模块，正在拆解需求点...")
                logger.info(f"提取模块: {[m['name'] for m in modules_info]}")
                # 需求点驱动：抽取结构化需求点清单，按模块归组挂到各模块，
                # 让逐模块生成以「每个需求点铺满正向/异常/边界/规则」为目标。
                try:
                    modules_hint = "\n".join(
                        f"  - {m.get('name','')}：{'、'.join((m.get('features') or [])[:6])}"
                        for m in modules_info if m.get("name")
                    )
                    requirements = await self.extract_requirements_segmented(
                        doc_text, modules_hint, cases_hint="",
                        scope_instruction=scope_instruction,
                    )
                except Exception as _re:
                    logger.warning(f"需求点拆解失败，回退功能点驱动: {_re}")
                    requirements = []
                if requirements:
                    # 范围限定下不允许新建「其他需求」兜底模块：否则被收窄掉的
                    # 范围外需求点会全灌进该模块照样生成用例，令收窄形同虚设。
                    _allow_other = not scope_instruction
                    self._attach_requirements(
                        modules_info, requirements, allow_other=_allow_other
                    )
                    logger.info(
                        f"需求点拆解完成: {len(requirements)} 条，已按模块归组"
                        + ("" if _allow_other else "（范围限定：范围外需求点已丢弃，不建「其他需求」）")
                    )
                if await _cancelled():
                    return _cancelled_result("取消时尚未开始逐模块生成")
                if is_points:
                    await _p(22, "开始逐模块生成测试点...")
                    cases_data = await self._call_llm_points_staged(
                        doc_text, task_name, modules_info, _p,
                        rag_source_id=rag_source_id,
                        doc_segments=doc_segments,
                        cancel_check=_cancelled,
                    )
                else:
                    await _p(22, "开始逐模块生成用例...")
                    # 传全文 + 分段索引给各模块生成（模块已携带 requirements）
                    cases_data = await self._call_llm_staged(
                        doc_text, task_name, modules_info, _p,
                        rag_source_id=rag_source_id,
                        doc_segments=doc_segments,
                        cancel_check=_cancelled,
                    )
                # cancelled 是内部标记，得先摘出来，不能跟着 cases_data 一起落库
                cancelled = bool(cases_data.pop("cancelled", False))
                cases_data["requirements"] = requirements
                cases_data["gen_mode"] = gen_mode
                if scope_instruction:
                    # 记录本次为范围限定生成，供导出/详情展示与事后复现
                    cases_data["scope_instruction"] = scope_instruction.strip()
            else:
                # 范围限定下识别为空：绝不回退全量生成（否则用户"只测 A"却得到全测，
                # 与意图正相反）。快速失败并提示调整描述，让结果可解释。
                if scope_instruction:
                    logger.warning("范围限定指令下未识别到任何功能模块，停止生成（不回退全量）")
                    raise ValueError(
                        "在指定范围内未识别到任何功能模块，已停止生成（不会回退为全量）。"
                        f"请让「指定测试范围」更贴近需求文档里的措辞后重试：{scope_instruction[:60]}"
                    )
                if is_points:
                    # 测试点模式没有整篇单次兜底生成器：把全文当作单一模块产出测试点
                    logger.warning("模块识别返回空，测试点模式按单模块整体生成")
                    if await _cancelled():
                        return _cancelled_result("取消时尚未开始生成测试点")
                    await _p(20, "正在调用 AI 整体生成测试点...")
                    cases_data = await self._call_llm_points_staged(
                        doc_text, task_name,
                        [{"name": task_name, "features": [], "requirements": []}], _p,
                        rag_source_id=rag_source_id, doc_segments=doc_segments,
                        cancel_check=_cancelled,
                    )
                    cancelled = bool(cases_data.pop("cancelled", False))
                    cases_data["gen_mode"] = gen_mode
                else:
                    logger.warning("模块识别返回空，回退到单次生成")
                    if await _cancelled():
                        return _cancelled_result("取消时尚未开始生成用例")
                    await _p(20, "正在调用 AI 整体生成用例...")
                    cases_data = await self._call_llm(doc_text, task_name, _p)
        else:
            # ── 默认单次生成模式 ─────────────────────────────────────
            if await _cancelled():
                return _cancelled_result("取消时尚未开始生成用例")
            if is_points:
                await _p(20, "文档解析完成，正在调用 AI 生成测试点...")
                logger.info(f"AI 测试点生成开始: {task_name}，内容长度 {len(doc_text)}")
                cases_data = await self._call_llm_points_staged(
                    doc_text, task_name,
                    [{"name": task_name, "features": [], "requirements": []}], _p,
                    rag_source_id=rag_source_id, doc_segments=doc_segments,
                    cancel_check=_cancelled,
                )
                cancelled = bool(cases_data.pop("cancelled", False))
                cases_data["gen_mode"] = gen_mode
            else:
                await _p(20, "文档解析完成，正在调用 AI 生成用例...")
                logger.info(f"AI 用例生成开始: {task_name}，内容长度 {len(doc_text)}")
                cases_data = await self._call_llm(doc_text, task_name, _p)

        # 兜底整体生成路径没有分段调度，这里补上「冒烟测试」模块，保证无论走
        # 哪条路径，用例集都自带一份可快速验证的主流程集（已有则自动跳过）
        # 取消后不再追加冒烟与补盲：这两步是锦上添花，用户既然叫停就别再烧 token
        # 测试点模式只产出精简要点，不追加冒烟模块（用户明确只要测试点）
        if cases_data.get("modules") and not cancelled and not is_points:
            await _p(85, "正在生成冒烟测试用例...")
            cases_data = await self._append_smoke_module(cases_data, doc_text, task_name)

        # 覆盖自检补盲（默认开启）：逐功能模块分析盲区补充缺失场景，突破单轮生成的覆盖上限。
        # 测试点模式同样支持：走 _coverage_supplement_round_points，补的是精简测试点而非用例。
        if cases_data.get("modules") and auto_coverage_check and not cancelled:
            _gap_word = "测试点" if is_points else "场景"
            await _p(87, f"正在做覆盖自检，补充缺失{_gap_word}...")
            try:
                _round = (
                    self._coverage_supplement_round_points if is_points
                    else self._coverage_supplement_round
                )
                cases_data = await _round(cases_data, _p, cancel_check=_cancelled)
            except Exception as _ce:
                logger.warning(f"覆盖自检补充失败（忽略，保留已生成内容）: {_ce}")

        if cancelled:
            await _p(_last_pct[0], "已收到取消请求，正在保存已生成的部分...")
        else:
            await _p(90, "AI 生成完成，正在保存文件...")
        # 汇总未纳入解析的文件（文档 + 图片）：随结果与 Markdown 一并给出，
        # 让用户明确知道需求文件夹里哪些文件被跳过及原因。
        skipped_files = []
        for s in (skipped_docs or []):
            skipped_files.append({
                "path": str(s.get("path", "")),
                "reason": str(s.get("reason", "")),
                "kind": "文档",
            })
        for s in (image_skipped or []):
            skipped_files.append({
                "path": str(s.get("path", "")),
                "reason": str(s.get("reason", "")),
                "kind": "图片",
            })
        cases_data["skipped_files"] = skipped_files
        if is_points:
            case_count = sum(
                self._point_leaf_count(m.get("points", []))
                for m in cases_data.get("modules", [])
            )
        else:
            case_count = sum(
                len(m.get("cases", [])) for m in cases_data.get("modules", [])
            )

        # 取消时一条都没落地：不产出只有表头的空文件（下载按钮点开反而更迷惑），
        # 直接回空结果，由路由层把状态写成 cancelled。
        if cancelled and case_count == 0:
            logger.info(f"AI 用例生成已取消（无任何模块完成）: {task_name}")
            _empty = _cancelled_result("取消时还没有模块生成完成，未保留用例")
            _empty["skipped_files"] = skipped_files
            _empty["doc_hash"] = doc_hash
            return _empty

        ts = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
        result: Dict[str, Any] = {
            "task_name": task_name,
            "cases_data": cases_data,
            "files": {},
            "requirements_data": locals().get("requirements") or None,
            "skipped_files": skipped_files,
        }

        if "md" in formats:
            md_path = await self._save_markdown(cases_data, task_name, ts)
            result["files"]["md"] = str(md_path)

        if "xmind" in formats:
            xmind_path = await self._save_xmind(cases_data, task_name, ts)
            result["files"]["xmind"] = str(xmind_path)

        await self._cleanup_old_files(ts)

        result["case_count"] = case_count
        # 将文档哈希和截断内容一并返回，由 routes.py 写入数据库
        result["doc_hash"] = doc_hash
        result["doc_content"] = doc_text[:40000]   # 最多保存 4 万字，供 Diff 分析完整覆盖
        if image_note:
            # 图片解读的异常情况需要让用户看到（模型不支持 / 部分被跳过）
            result["image_note"] = image_note
        if cancelled:
            result["cancelled"] = True
            result["cancel_note"] = (
                f"已取消：保留 {len(cases_data.get('modules', []))} 个模块共 {case_count} 条用例，"
                f"其余模块已跳过"
            )
            # 进度条停在取消时的位置，完成与否由 gen_status 表达
            await _p(_last_pct[0], result["cancel_note"])
            logger.warning(
                f"AI 用例生成已被用户取消: 保留 {case_count} 条，文件: {result['files']}"
            )
            return result
        _unit = "个测试点" if is_points else "条用例"
        done_stage = f"完成！共生成 {result['case_count']} {_unit}"
        if image_note:
            done_stage = f"{done_stage}（{image_note}）"
        if skipped_files:
            done_stage = f"{done_stage}（另有 {len(skipped_files)} 个文件未纳入解析）"
        await _p(100, done_stage)
        logger.info(f"AI 用例生成完成: {result['case_count']} 条，文件: {result['files']}")
        return result

    # ------------------------------------------------------------------
    # 文档哈希计算（MD5，16 位短哈希，用于快速判断文档是否变更）
    # ------------------------------------------------------------------
    @staticmethod
    def _compute_doc_hash(text: str) -> str:
        """计算需求文档内容的 MD5 哈希（16 位十六进制），用于变更检测。"""
        return hashlib.md5(text.encode("utf-8")).hexdigest()[:16]

    # ------------------------------------------------------------------
    # AI Diff 分析：对比新旧文档，识别变更模块清单
    # ------------------------------------------------------------------
    async def analyze_document_diff(
        self,
        old_doc_content: str,
        new_doc_content: str,
        existing_module_names: Optional[List[str]] = None,   # 旧用例的实际模块名列表
    ) -> Dict[str, Any]:
        """
        调用 LLM 对比新旧需求文档，返回结构化变更清单。
        existing_module_names: 传入旧用例的真实模块名列表，
                               强制 AI 使用这些名字，防止自创新名导致模块找不到。
        """
        old_snip = old_doc_content[:6000]
        new_snip = new_doc_content[:6000]

        # 如果有旧模块名列表，注入到 prompt 里作为强约束
        module_names_hint = ""
        if existing_module_names:
            names_str = "\n".join(f"  - {n}" for n in existing_module_names)
            module_names_hint = f"""
## 重要约束：旧用例的实际模块名列表
以下是旧测试用例中真实存在的模块名（必须用这些原始名字，不能自创新名称）：
{names_str}

在 changed / removed / unchanged 中填写模块名时，**必须从上面列表中选取**，不得使用其他名称。
如果某个旧模块的需求在新文档里发生了变更，用列表中的原名，在 summary 字段描述变更内容。
"""

        system_prompt = (
            "You are a senior QA analyst. Your task is to compare two versions of a requirements document "
            "and produce a COMPLETE classification of every functional module that existed in the old version. "
            "EVERY module from the old document MUST appear in exactly one of: changed, removed, or unchanged. "
            "CRITICAL: When existing module names are provided, you MUST use those exact names. "
            "Output ONLY valid JSON. No markdown, no explanation."
        )
        # 变更模块识别复用与初次生成相同的「需求 → 模块」方法论，避免两次判断口径不一致
        system_prompt = self._inject_methodology(
            system_prompt, "module_extraction", self._HDR_MODULE
        )
        prompt = f"""对比以下新旧两版需求文档，对旧文档中的每一个功能模块进行完整分类，用于指导测试用例的增量更新。
{module_names_hint}
【旧版文档】
---
{old_snip}
---

【新版文档】
---
{new_snip}
---

## 分析步骤（必须严格按照以下步骤执行）

Step 1：从【旧用例模块名列表】（若已提供）或【旧版文档】中列出所有功能模块名称。
Step 2：逐一判断每个旧模块在新文档中的状态：
  - **removed（删除）**：该模块在新文档中完全不存在，相关功能/需求被整体删除
  - **changed（变更）**：模块仍存在，但需求内容有实质修改（新增/修改/删除了具体需求点、字段、逻辑）
  - **unchanged（未变）**：模块仍存在，内容几乎完全相同，旧测试用例可以直接复用
Step 3：新文档中有但旧文档没有的模块归入 added。

## 关键规则
- **每个旧模块必须出现在 changed、removed、unchanged 三者之一中，不能遗漏**
- **模块名必须使用旧用例列表中的原始名称，禁止重命名或合并模块**
- removed 判断标准：在新文档中搜索不到该模块名称及其相关需求描述

只输出纯 JSON：
{{
  "changed":   [{{"module": "旧模块原始名称", "summary": "变更描述（一句话）"}}],
  "added":     [{{"module": "新模块名称", "summary": "新增描述（一句话）"}}],
  "removed":   ["旧模块原始名称"],
  "unchanged": ["旧模块原始名称"],
  "impact_level": "high",
  "diff_summary": "本次变更的一句话总结"
}}"""

        try:
            raw = await self._run_claude_subprocess(system_prompt, prompt, timeout_secs=180)
            result = json.loads(raw)
            # 字段保底，防止 LLM 漏字段
            result.setdefault("changed", [])
            result.setdefault("added", [])
            result.setdefault("removed", [])
            result.setdefault("unchanged", [])
            result.setdefault("impact_level", "medium")
            result.setdefault("diff_summary", "需求文档已更新")
            logger.info(
                f"文档 Diff 分析完成: changed={len(result['changed'])} "
                f"added={len(result['added'])} removed={len(result['removed'])} "
                f"unchanged={len(result['unchanged'])}"
            )
            logger.debug(f"Diff 原始结果: {json.dumps(result, ensure_ascii=False)}")
            return result
        except json.JSONDecodeError as e:
            logger.error(f"Diff 分析返回非法 JSON: {e}")
            raise RuntimeError(f"Diff 分析失败，AI 返回非 JSON 内容: {e}")
        except Exception as e:
            logger.error(f"Diff 分析异常: {type(e).__name__}: {e}", exc_info=True)
            raise RuntimeError(f"Diff 分析异常: {type(e).__name__}: {e}")

    # ------------------------------------------------------------------
    # 清理旧生成文件，只保留当前批次
    # ------------------------------------------------------------------
    async def _cleanup_old_files(self, keep_ts: str) -> None:
        try:
            for pattern in ("cases_*.md", "cases_*.xmind"):
                for f in self.output_dir.glob(pattern):
                    if keep_ts not in f.name:
                        f.unlink(missing_ok=True)
                        logger.info(f"已清理旧文件: {f.name}")
        except Exception as e:
            logger.warning(f"清理旧文件失败: {e}")

    # ------------------------------------------------------------------
    # 获取需求文本
    # ------------------------------------------------------------------
    async def _get_content(
        self,
        document_path: Optional[str],
        content: Optional[str],
        images: Optional[List[str]] = None,
    ) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]]]:
        """获取需求文本，并把需求图片读成 base64 负载。

        返回 (需求文本, 图片负载, 图片跳过明细)。图片必须在临时副本删除之前读取，
        否则文件已不存在；需求文件夹内的图片由 parse_directory 一并给出。
        """
        from tools.document_parser import document_parser

        if document_path:
            try:
                parsed = await document_parser.parse(document_path)
                text = parsed.get("content", "")
                # 目录内图片与请求显式指定的图片合并（去重保序）
                raw_images = list(dict.fromkeys(
                    (parsed.get("image_paths") or []) + list(images or [])
                ))
                payloads, img_skipped = (
                    document_parser.load_images(raw_images) if raw_images else ([], [])
                )
                if text or payloads:
                    meta = parsed.get("metadata") or {}
                    if meta.get("format") == "directory":
                        # 需求文件夹来源：从日志确认到底纳入了几个文件、有没有被上限截断
                        logger.info(
                            f"需求文件夹解析：纳入 {meta.get('files')} 个文档（合并 {len(text)} 字）、"
                            f"图片 {meta.get('images')} 张、跳过 {meta.get('skipped')} 个"
                            + ("，部分文档因总量上限被截断" if meta.get("truncated") else "")
                        )
                    if payloads or img_skipped:
                        logger.info(
                            f"需求图片载入 {len(payloads)} 张待解读"
                            + (f"，跳过 {len(img_skipped)} 张" if img_skipped else "")
                        )
                    # 解析完即删除临时上传文件（uploads/documents 目录下）。
                    # 文件夹来源删的是 uploads 下的整个批次目录（含其 images 子目录）；
                    # 用户本机路径（如 D:\...\需求目录）不属于临时副本，一律不删除。
                    try:
                        p = Path(document_path)
                        if "uploads" in p.parts and "documents" in p.parts:
                            if p.is_dir():
                                shutil.rmtree(p, ignore_errors=True)
                            else:
                                p.unlink(missing_ok=True)
                            logger.info(f"临时文档已删除: {document_path}")
                    except Exception as _e:
                        logger.debug(f"临时文档删除失败（忽略）: {_e}")
                    return text, payloads, img_skipped, (parsed.get("skipped") or [])
            except Exception as e:
                logger.warning(f"文档解析失败，回退到纯文本: {e}")

        # 无文档来源（手动文本 / 仅图片）：只读显式指定的图片
        payloads, img_skipped = (
            document_parser.load_images(list(images or [])) if images else ([], [])
        )
        return content or "", payloads, img_skipped, []

    # ------------------------------------------------------------------
    # 加载 test-case-pro-max 技能的增强提示词（仅供「兑底整体生成」使用）
    # 注：方法论由 skills/case_skill_bridge.py 数据驱动注入到所有生成阶段；
    #     分段生成流程也不再依赖本方法（prompt.yaml 缺失照样逐模块生成）。
    # ------------------------------------------------------------------
    def _load_pro_max_skill(self) -> Optional[Dict[str, str]]:
        """尝试加载 test_case_pro_max 技能的 prompt.yaml，返回 {system_prompt, user_prompt_template} 或 None"""
        try:
            import yaml
            skill_dir = Path(__file__).parent / "test_case_pro_max"
            prompt_yaml = skill_dir / "prompt.yaml"
            if not prompt_yaml.exists():
                return None
            with open(prompt_yaml, encoding="utf-8") as f:
                cfg = yaml.safe_load(f)
            system_prompt = cfg.get("system_prompt", "").strip()
            user_tpl = cfg.get("user_prompt_template", "").strip()
            if system_prompt and user_tpl:
                logger.info("已加载 test-case-pro-max 技能增强提示词")
                return {"system_prompt": system_prompt, "user_prompt_template": user_tpl}
        except Exception as e:
            logger.warning(f"加载 test-case-pro-max 技能失败，回退到默认提示词: {e}")
        return None

    # ------------------------------------------------------------------
    # 统一方法论注入入口：把技能方法论拼到任意阶段的 system_prompt 末尾
    # 目标：无论走分段生成、兑底整体生成、增量更新还是覆盖度优化，
    #       已启用的用例生成技能都一致生效（不再只覆盖两个主路径）。
    # ------------------------------------------------------------------
    _HDR_MODULE = (
        "## 模块拆分方法论（来自已启用技能，请在拆分时系统应用，最终仍只输出约定的 JSON）"
    )
    _HDR_CASE = (
        "## 用例设计方法论（来自已启用技能，必须系统应用，最终仍只输出约定的 JSON）"
    )

    @staticmethod
    def _inject_methodology(system_prompt: Optional[str], stage: str, header: str) -> str:
        """返回追加了该阶段技能方法论的 system_prompt。

        技能目录缺失、已禁用或无方法论内容时片段为空，直接返回原文，
        保持原有行为；桥接层异常只降级，不阻断生成。
        """
        base = (system_prompt or "").rstrip()
        try:
            from skills.case_skill_bridge import load_methodology
            frag = load_methodology(stage)
        except Exception as e:
            logger.debug(f"case_skill_bridge 注入 {stage} 方法论跳过: {e}")
            return base
        if not frag:
            return base
        return f"{base}\n\n{header}\n{frag}"

    # ------------------------------------------------------------------
    # LLM 调用（统一入口，支持 Anthropic / OpenAI 兼容格式）
    # ------------------------------------------------------------------
    async def _run_claude_subprocess(
        self, system_prompt: str, prompt: str, timeout_secs: int = 90, retries: int = 3
    ) -> str:
        """调用 LLM API，自动根据模型和 URL 选择正确格式。
        受全局 Semaphore 保护，防止多用户并发超出代理 QPS。
        """
        from tools.llm_client import call_llm

        raw = await call_llm(
            system_prompt, prompt,
            max_tokens=16000,
            timeout_secs=timeout_secs,
            retries=retries,
            semaphore=_GLOBAL_LLM_SEM,
            sem_timeout=_LLM_SEM_TIMEOUT,
        )

        raw = raw.strip()
        if "```json" in raw:
            raw = raw.split("```json", 1)[1].split("```", 1)[0].strip()
        elif "```" in raw:
            raw = raw.split("```", 1)[1].split("```", 1)[0].strip()
        # Step1: 修复字符串值内部的裸控制字符（换行/制表符等破坏JSON结构）
        raw = _sanitize_json_string(raw)
        # Step1.5: 修复非法转义序列（\\2、\\x、\\ 空格、\\u 后不足 4 位 hex 等），
        # 否则 json.loads 会抛 Invalid \escape 导致整段用例被丢弃。
        raw = _repair_invalid_escapes(raw)
        # Step2: 修复因 max_tokens 截断导致的不完整 JSON
        raw = _repair_truncated_json(raw)
        return raw

    # ------------------------------------------------------------------
    # LLM JSON 调用 + 瞬时失败重试（供冒烟/补盲/模块识别等「失败即 return []」的阶段共用）
    # 底层 call_llm 只重试 httpx 超时与 429/5xx；而全局信号量排队超时（"AI 服务繁忙"）
    # 在重试循环之前直接抛错、非法 JSON 也不在其覆盖范围。故外层再包一层重试：换时间点
    # 重新排队 + 重新采样通常能救回，避免整批/整模块用例被静默丢弃。CancelledError 属
    # BaseException，不在捕获范围，用户取消照常中断。
    # ------------------------------------------------------------------
    _JSON_RETRY = 2

    async def _call_llm_json_retry(
        self, system_prompt: str, prompt: str, *,
        timeout_secs: int, what: str, retries: Optional[int] = None,
    ) -> Dict[str, Any]:
        reps = self._JSON_RETRY if retries is None else retries
        last_exc: Optional[BaseException] = None
        raw = ""
        for attempt in range(reps + 1):
            try:
                raw = await self._run_claude_subprocess(
                    system_prompt, prompt, timeout_secs=timeout_secs
                )
                return json.loads(raw)
            except json.JSONDecodeError as e:
                last_exc = e
                logger.warning(
                    f"{what} 返回非法 JSON（第 {attempt + 1}/{reps + 1} 次）: {e}\n"
                    f"原始内容(前300字): {raw[:300]}"
                )
            except Exception as e:
                last_exc = e
                logger.warning(
                    f"{what} 调用失败（第 {attempt + 1}/{reps + 1} 次）: {type(e).__name__}: {e}"
                )
            if attempt < reps:
                await asyncio.sleep(3 * (attempt + 1))
        assert last_exc is not None
        raise last_exc

    # ------------------------------------------------------------------
    # 专项测试模块过滤：性能/兼容/安全/冒烟不是功能模块
    # 前三个属于各模块内部的测试维度（由模块 prompt 适度融入），
    # 冒烟集由 _call_llm_for_smoke 跨模块统一生成，因此这里兼做防御式剔除。
    # ------------------------------------------------------------------
    _NON_FEATURE_MODULE_KEYWORDS = (
        "性能测试", "兼容性测试", "安全测试", "压力测试", "负载测试", "冒烟",
    )

    def _filter_non_feature_modules(self, modules: list) -> list:
        kept, dropped = [], []
        for m in modules or []:
            name = (m.get("name") or "").strip()
            if name and any(kw in name for kw in self._NON_FEATURE_MODULE_KEYWORDS):
                dropped.append(name)
            else:
                kept.append(m)
        if dropped:
            logger.info(
                f"已剔除专项测试模块（性能/兼容/安全归入模块内维度，冒烟由系统统一追加）: {dropped}"
            )
        return kept

    # ------------------------------------------------------------------
    # 分段生成 Step-1：提取功能模块列表（并行分批）
    # ------------------------------------------------------------------
    async def _extract_modules(self, content: str, rag_source_id: Optional[int] = None,
                               scope_instruction: Optional[str] = None) -> list:
        """从需求文档中提取功能模块列表。
        - 文档 ≤30000字：一次性全文提取
        - 文档 >30000字：按 20000字/批 并行提取，全部批次同时发出，结果合并去重
        失败时抛出异常，由调用方决定如何处理。
        """
        system_prompt = (
            "You are a product QA analyst. Your job is to extract testable functional modules from a requirements document. "
            "A testable module is something a tester can open in a browser/app and verify behavior. "
            "Include: any page, screen, feature, workflow, or admin panel that a human user interacts with. "
            "Exclude ONLY pure backend/infra topics that have NO user interface and NO user-visible behavior: "
            "e.g. database schema, CI/CD pipeline, code deployment, server configuration. "
            "When in doubt, INCLUDE the module — it is better to have extra modules than to miss real features. "
            "Output ONLY valid JSON. No markdown, no explanation."
        )
        # 注入「需求 → 模块拆分」阶段启用技能的方法论（brainstorming / axure2testcase 等）
        # 由 skills 目录数据驱动：技能被删除或未启用时片段为空，保持原有行为。
        system_prompt = self._inject_methodology(
            system_prompt, "module_extraction", self._HDR_MODULE
        )

        # 范围限定指令：非空时把它作为硬约束拼进提取提示词，
        # 让 AI 只输出指令范围内的功能模块，范围外的一律不提取。
        # 空指令时 scope_directive 为空串，_build_prompt 输出与改造前逐字一致（行为零变化）。
        scope_directive = ""
        if scope_instruction and scope_instruction.strip():
            scope_directive = (
                "\n\n## 本次生成范围限定（最高优先级，必须严格遵守）\n"
                f"用户对本次测试范围提出了明确要求：{scope_instruction.strip()}\n"
                "请只提取符合上述范围的功能模块；不在该范围内的模块，即使文档中存在，"
                "也一律不要输出。若整段文字都不属于该范围，返回 {\"modules\": []}。\n"
            )

        def _build_prompt(text: str, batch_hint: str = "") -> str:
            hint = f"\n注意：这是文档的{batch_hint}部分，请提取其中出现的功能模块。" if batch_hint else ""
            return f"""分析以下需求文档，提取所有可测试的功能模块。{hint}{scope_directive}

判断标准（满足任意一条即提取）：
✅ 用户/管理员能在浏览器或App上看到并操作的页面或功能
✅ 有具体交互流程的功能（如：登录、搜索、下单、报表查看）
✅ 后台管理界面（如：CRM配置、Admin后台、数据埋点配置）
✅ 有用户可感知结果的业务功能（如：周报推送、消息通知、用例生成）

排除标准（同时满足以下两条才排除）：
❌ 完全没有用户界面，纯粹是服务端/基础设施实现
❌ 测试人员无法通过界面操作来验证其行为（如：数据库 Schema、CI/CD 流水线、服务器部署脚本）

遇到模糊情况时，倾向于【保留】而非排除。

额外禁止：不要把「性能测试」「兼容性测试」「安全测试」「冒烟测试」这类测试活动
本身当作功能模块输出，它们是各业务模块内部的测试维度，不是独立模块。

需求文档：
---
{text}
---

只输出纯JSON：
{{
  "modules": [
    {{
      "name": "模块名称",
      "features": ["核心功能点1", "核心功能点2", "核心功能点3"],
      "anchor_keywords": ["该模块在文档中的特征词1", "特征词2"]
    }}
  ]
}}

识别所有可测试的功能模块（不限数量），每个模块列出3-8个功能点，anchor_keywords填写该模块在需求文档中独有的标识性词汇。若本段文字确实全部是无界面的纯技术实现内容，返回 {{"modules": []}}。"""

        BATCH_SIZE = 20000   # 每批 2 万字，与 _SEGMENT_SIZE 对齐
        # 不再设置 MAX_BATCHES 上限，覆盖全文所有内容
        MAX_CONCURRENT_EXTRACT = 3  # 并发数，防止 API 过载（qwen-plus 高并发易撞 429 限流）

        # 单段提取：带重试调用；整段仍失败则对半拆分递归降级抢救，只有细到无法
        # 再拆仍失败才放弃该小段并记 ERROR。旧逻辑一处失败就 return [] 丢整段模块。
        _SPLIT_DEPTH = 1
        _MIN_SPLIT = 3000

        async def _extract_resilient(text: str, hint: str, depth: int = 0) -> list:
            try:
                data = await self._call_llm_json_retry(
                    system_prompt, _build_prompt(text, hint),
                    timeout_secs=90, what=(f"模块提取 {hint}").strip(),
                )
            except Exception as e:            # CancelledError 属 BaseException，不吞
                if depth < _SPLIT_DEPTH and len(text) > _MIN_SPLIT:
                    mid = len(text) // 2
                    logger.warning(
                        f"模块提取失败({type(e).__name__})，本段 {len(text)} 字对半拆分降级重试"
                    )
                    left = await _extract_resilient(text[:mid], f"{hint}·左", depth + 1)
                    right = await _extract_resilient(text[mid:], f"{hint}·右", depth + 1)
                    return left + right
                logger.error(
                    f"模块提取该段最终失败: {type(e).__name__}: {e} —— 该段（{len(text)}字）模块可能缺失"
                )
                return []
            mods = data.get("modules", [])
            return mods if isinstance(mods, list) else []

        try:
            if len(content) <= BATCH_SIZE:
                modules = await _extract_resilient(content, "")
                if modules:
                    modules = self._filter_non_feature_modules(modules)
                    logger.info(f"模块提取成功: {len(modules)} 个模块")
                    return modules
            else:
                # 切分批次，覆盖全文（无上限）
                batches = []
                for i in range(0, len(content), BATCH_SIZE):
                    batches.append((len(batches) + 1, content[i:i + BATCH_SIZE]))
                total_batch = len(batches)
                logger.info(f"文档较长({len(content)}字)，并行提取 {total_batch} 批模块（全文覆盖）...")

                sem = asyncio.Semaphore(MAX_CONCURRENT_EXTRACT)

                async def _extract_one(batch_num: int, text: str):
                    async with sem:
                        logger.info(f"提取模块 批次 {batch_num}/{total_batch}")
                        return await _extract_resilient(
                            text, f"第{batch_num}/{total_batch}批"
                        )

                # 全部批次并行发出（受 sem 限流，避免 API 过载）
                all_batch_results = await asyncio.gather(
                    *[_extract_one(bn, text) for bn, text in batches]
                )

                # 合并去重：同名或高相似度模块合并功能点，避免不同批次因名字微差产生重复
                all_modules: Dict[str, Dict] = {}

                def _find_existing_key(name: str) -> Optional[str]:
                    """在 all_modules 中找与 name 高度相似的 key，找不到返回 None"""
                    if name in all_modules:
                        return name
                    name_lower = name.lower()
                    for key in all_modules:
                        key_lower = key.lower()
                        # 包含匹配：「名师专区」vs「名师专区模块」
                        if name_lower in key_lower or key_lower in name_lower:
                            return key
                        # 字符重叠率 ≥ 70%
                        common = sum(1 for c in name if c in key)
                        if common / max(len(name), 1) >= 0.7:
                            return key
                    return None

                for batch_modules in all_batch_results:
                    for mod in batch_modules:
                        name = mod.get("name", "").strip()
                        if not name:
                            continue
                        existing_key = _find_existing_key(name)
                        if existing_key is None:
                            all_modules[name] = mod
                        else:
                            # 合并 features 和 anchor_keywords
                            existing_feats = set(all_modules[existing_key].get("features", []))
                            merged_feats = list(existing_feats | set(mod.get("features", [])))
                            all_modules[existing_key]["features"] = merged_feats
                            existing_anchors = set(all_modules[existing_key].get("anchor_keywords", []))
                            merged_anchors = list(existing_anchors | set(mod.get("anchor_keywords", [])))
                            all_modules[existing_key]["anchor_keywords"] = merged_anchors
                            if existing_key != name:
                                logger.debug(f"模块合并: 「{name}」→「{existing_key}」，"
                                             f"功能点合并至 {len(merged_feats)} 个")

                modules = self._filter_non_feature_modules(list(all_modules.values()))
                if modules:
                    logger.info(f"并行分批提取完成，共识别 {len(modules)} 个模块")
                    return modules

        except Exception as e:
            logger.error(f"模块提取失败（将回退到单次生成）: {e}")
            raise
        return []

    # ------------------------------------------------------------------
    # 需求追踪：提取需求条目（大文档分段并发提取 + 合并去重 + ID 重分配）
    # ------------------------------------------------------------------
    async def extract_requirements_segmented(
        self,
        content: str,
        modules_hint: str,
        cases_hint: str,
        on_progress=None,
        scope_instruction: Optional[str] = None,
    ) -> list:
        """从需求文档提取结构化需求条目。

        文档较长时单次调用易超时/截断，这里复用模块提取的分段思路：
        按固定长度切分 + 段间重叠，各批并发提取后合并去重并重新编号。
        on_progress 为可选回调 async (pct:int, stage:str)。
        scope_instruction 非空时把范围约束并入 modules_hint，让每批都只提取范围内需求点。
        """
        from skills.prompt_loader import get_system, render_user

        # 范围限定：把硬约束拼进 modules_hint（各批 render_user 复用同一 modules_hint），
        # 使需求点拆解与模块识别保持同一收窄口径，避免范围外需求点被重新引入。
        if scope_instruction and scope_instruction.strip():
            modules_hint = (
                f"{modules_hint}\n\n【本次生成范围限定，必须严格遵守】"
                f"只提取符合以下范围的需求条目，范围之外的内容一律不要提取："
                f"{scope_instruction.strip()}"
            )

        system_prompt = get_system("ai_case_gen.yaml", "extract_requirements")
        # 需求条目拆解同样应用已启用技能的方法论，与模块识别保持同一口径
        system_prompt = self._inject_methodology(
            system_prompt, "module_extraction", self._HDR_MODULE
        )

        BATCH_SIZE = 15000     # 每批字数
        OVERLAP = 1500         # 段间重叠字数，避免边界切断需求
        MAX_CONCURRENT = 2     # 并发批数，避免代理过载（与全局 LLM 槽位对齐，防排队超时）

        async def _extract_one(text: str, batch_hint: str, timeout_secs: int):
            user_prompt = render_user(
                "ai_case_gen.yaml", "extract_requirements",
                modules_hint=modules_hint,
                cases_hint=cases_hint,
                batch_hint=batch_hint,
                content=text,
            )
            raw = await self._run_claude_subprocess(
                system_prompt, user_prompt, timeout_secs=timeout_secs, retries=1
            )
            data = json.loads(raw)
            return data.get("requirements", [])

        # 切分：覆盖全文，段间重叠
        batches = []
        start = 0
        n = len(content)
        while start < n:
            end = min(start + BATCH_SIZE, n)
            batches.append(content[start:end])
            if end >= n:
                break
            start = end - OVERLAP
        total = len(batches)

        sem = asyncio.Semaphore(MAX_CONCURRENT)

        async def _extract_batch(idx: int, text: str):
            async with sem:
                batch_hint = (
                    f"注意：本次仅处理完整需求文档的第 {idx + 1}/{total} 部分，"
                    f"请只提取该部分明确描述的需求条目，避免与其他部分重复。"
                )
                try:
                    reqs = await _extract_one(text, batch_hint, timeout_secs=180)
                    if on_progress:
                        await on_progress(
                            20 + int((idx + 1) / total * 70),
                            f"正在提取需求条目（{idx + 1}/{total} 批）...",
                        )
                    return reqs
                except Exception as e:
                    logger.warning(f"需求提取批次 {idx + 1}/{total} 失败: {e}")
                    if on_progress:
                        await on_progress(
                            20 + int((idx + 1) / total * 70),
                            f"第 {idx + 1}/{total} 批提取失败，已跳过",
                        )
                    return []

        batch_results = await asyncio.gather(
            *[_extract_batch(i, text) for i, text in enumerate(batches)]
        )

        return self._merge_and_reindex_requirements(batch_results)

    def _merge_and_reindex_requirements(self, batch_results: list) -> list:
        """合并分批需求：按标题相似度去重，并按模块重新分配全局唯一 ID。"""
        import re as _re

        dedup: Dict[str, Dict] = {}

        def _find_existing(req: Dict) -> Optional[str]:
            title = (req.get("title") or "").strip().lower()
            if not title:
                return None
            for key, existing in dedup.items():
                etitle = (existing.get("title") or "").strip().lower()
                if not etitle:
                    continue
                if title in etitle or etitle in title:
                    return key
                common = sum(1 for c in title if c in etitle)
                if common / max(len(title), 1) >= 0.7:
                    return key
            return None

        for batch in batch_results:
            for req in (batch or []):
                if not isinstance(req, dict):
                    continue
                title = (req.get("title") or "").strip()
                if not title:
                    continue
                key = _find_existing(req)
                if key is None:
                    dedup[title] = req
                else:
                    # 合并关键词（并集）
                    existing = dedup[key]
                    kws = set(existing.get("keywords") or []) | set(req.get("keywords") or [])
                    existing["keywords"] = list(kws)

        # 按 module 分组后重新编号，保证 ID 全局唯一
        by_module: Dict[str, list] = {}
        for req in dedup.values():
            module = (req.get("module") or "未分类").strip()
            by_module.setdefault(module, []).append(req)

        result = []
        for module, reqs in by_module.items():
            abbr = self._module_abbr(reqs, module, _re)
            for i, req in enumerate(reqs, 1):
                req["id"] = f"{abbr}-{i:03d}"
                result.append(req)
        return result

    @staticmethod
    def _module_abbr(reqs: list, module: str, _re) -> str:
        """从该模块第一条原始 id 提取缩写前缀，否则回退用模块名。"""
        for r in reqs:
            raw = (r.get("id") or "").strip()
            if raw:
                prefix = _re.split(r'[-_]\d+$', raw)[0].strip()
                if prefix:
                    return prefix.upper()
        fallback = _re.sub(r'[^A-Za-z0-9]', '', module).upper()
        return fallback[:6] or "REQ"

    # ------------------------------------------------------------------
    # 场景类型枚举：与参考用例一致的正向/异常/边界/规则/回归
    _CASE_TYPE_ENUM = ("正向", "异常", "边界", "规则", "回归")

    def _normalize_case_type(self, case: Dict[str, Any]) -> None:
        """保证用例带合法 case_type：模型漏输出时按 test_method/名称/预期推断，兜底「正向」。
        旧数据与新数据都能兼容，导出与覆盖统计不会因缺字段报错。
        """
        ct = (case.get("case_type") or "").strip()
        if ct in self._CASE_TYPE_ENUM:
            case["case_type"] = ct
            return
        blob = f"{case.get('test_method', '')}|{case.get('name', '')}|{case.get('expected', '')}"
        for t in ("边界", "异常", "规则", "回归", "正向"):
            if t in blob:
                case["case_type"] = t
                return
        if any(k in blob for k in ("越权", "权限", "未登录", "鉴权", "注入", "XSS", "安全")):
            case["case_type"] = "规则"
            return
        if any(k in blob for k in ("失败", "错误", "超时", "无效", "报错", "异常")):
            case["case_type"] = "异常"
            return
        if any(k in blob for k in ("最大", "最小", "临界", "空值", "超长", "边界")):
            case["case_type"] = "边界"
            return
        case.setdefault("case_type", "正向")

    def _attach_requirements(self, modules_info: list, requirements: list,
                             allow_other: bool = True) -> None:
        """把结构化需求点按模块归组挂到 modules_info[i]['requirements']。
        匹配优先级：模块名互相包含 > 与模块 anchor_keywords/features/关键词有词重叠 > 归入「其他需求」。
        无法匹配的需求点单独归入一个「其他需求」模块，保证需求点不丢。
        allow_other=False（范围限定时）：不新建「其他需求」兜底，匹配不上的需求点直接丢弃，
        避免被收窄掉的范围外内容以此名义重新进入逐模块生成，令收窄形同虚设。
        """
        for m in modules_info:
            m.setdefault("requirements", [])

        def _match(req: Dict[str, Any]):
            rmod = (req.get("module") or "").strip()
            rkw = [k for k in (req.get("keywords") or []) if k]
            best, best_score = None, 0
            for m in modules_info:
                name = (m.get("name") or "").strip()
                score = 0
                if rmod and (rmod in name or name in rmod):
                    score += 10
                anchors = set(m.get("anchor_keywords") or []) | set(m.get("features") or [])
                overlap = sum(1 for k in rkw if any(k in a or a in k for a in anchors))
                score += overlap
                if score > best_score:
                    best, best_score = m, score
            return best if best_score > 0 else None

        other = None
        dropped = 0
        for req in requirements:
            tgt = _match(req)
            if tgt is None:
                if not allow_other:
                    dropped += 1
                    continue
                if other is None:
                    other = {"name": "其他需求", "features": [], "anchor_keywords": [], "requirements": []}
                    modules_info.append(other)
                tgt = other
            tgt["requirements"].append(req)
        if dropped:
            logger.info(f"范围限定：丢弃 {dropped} 条范围外需求点（未建「其他需求」）")

    def _module_prefix(self, mod_name: str) -> str:
        """从模块名生成 2-5 位大写前缀，供用例 ID 使用（供分片合并与覆盖补盲重编号复用）。"""
        _ABBR = {
            "登录": "LOGIN", "注册": "REG", "用户": "USER", "权限": "AUTH",
            "支付": "PAY", "订单": "ORDER", "购物车": "CART", "商品": "PROD",
            "搜索": "SRCH", "首页": "HOME", "名师": "TCHR", "课程": "COUR",
            "评论": "CMT", "消息": "MSG", "通知": "NOTF", "上传": "UPLD",
            "下载": "DWNL", "设置": "SET", "统计": "STAT", "报表": "RPT",
            "性能测试": "PERF", "兼容性测试": "COMPAT", "安全测试": "SEC",
            "冒烟测试": "SMOKE", "其他需求": "MISC",
        }
        for key, abbr in _ABBR.items():
            if key in mod_name:
                return abbr
        chars = [c for c in mod_name if c.strip()][:4]
        prefix = "".join(chars).upper()
        return prefix if prefix else "MOD"

    # ------------------------------------------------------------------
    # 分段生成 Step-2：单模块用例生成
    # ------------------------------------------------------------------
    async def _call_llm_for_module(
        self,
        module_name: str,
        features: list,
        content: str,
        rag_source_id: Optional[int] = None,
        rag_source_type: str = "ai_case",
        doc_segments: Optional[list] = None,       # 全文分段索引，用于精准定位
        anchor_keywords: Optional[List[str]] = None,  # 该模块在文档中的标识性词汇
        requirements: Optional[list] = None,       # 需求点驱动：优先用需求点作为覆盖单元
    ) -> Dict[str, Any]:
        """为单个功能模块生成测试用例。
        - 覆盖单元优先取「需求点」（需求点驱动），无需求点时退回功能点，两者均不再截断到 10 个。
        - 用例上限按覆盖单元数动态放大（去掉旧的 25/35 硬顶）；大模块按需求点分片并发生成后合并去重。
        上下文优先级：RAG向量检索 > 分段精准定位 > 全文开头截断（兜底）
        """
        # ── 覆盖单元：需求点优先，其次功能点（不截断）──
        if requirements:
            units = [
                {
                    "id": (r.get("id") or "").strip(),
                    "title": ((r.get("title") or (r.get("description") or "")[:40]) or "").strip(),
                    "desc": (r.get("description") or "").strip(),
                }
                for r in requirements if (r.get("title") or r.get("description"))
            ]
        else:
            units = [{"id": "", "title": (f or "").strip(), "desc": ""}
                     for f in (features or []) if (f or "").strip()]
        if not units:
            return {"name": module_name, "cases": []}

        # ── 动态上限：覆盖单元数 × 每单元目标用例，去掉旧的 25/35 硬顶 ──
        _CORE_KEYWORDS = {
            "登录", "注册", "支付", "下单", "购买", "结算", "权限", "鉴权",
            "认证", "审批", "审核", "订单", "用户", "账户", "密码", "安全",
        }
        is_core = any(kw in module_name for kw in _CORE_KEYWORDS)
        per_unit = 5 if is_core else 4
        cap = 80 if is_core else 45
        floor_ = 20 if is_core else 12
        n_units = len(units)
        case_limit = max(floor_, min(n_units * per_unit, cap))

        # 供 RAG/分段定位用的检索词（需求点标题 + 原功能点，提升语义匹配召回）
        feature_terms = list(features or []) + [u["title"] for u in units]

        # RAG 检索：注入上下文上限 8000 字
        context = None
        if rag_source_id is not None:
            try:
                from skills.rag import search_chunks
                query = f"{module_name} {' '.join(feature_terms[:8])}"
                retrieved = await search_chunks(query, rag_source_id, rag_source_type, top_k=10)
                if retrieved:
                    joined = "\n\n".join(retrieved)
                    context = joined[:8000]
                    logger.info(f"RAG: module '{module_name}' retrieved {len(retrieved)} chunks ({len(context)}字)")
            except Exception as e:
                logger.warning(f"RAG search failed for '{module_name}': {e}")

        if context is None:
            if doc_segments:
                context = self._locate_module_context(
                    module_name, feature_terms, doc_segments,
                    anchor_keywords=anchor_keywords,
                    window=8000,
                )
                logger.info(f"模块「{module_name}」使用分段定位上下文 ({len(context)}字)")
            else:
                context = content[:8000]
                logger.debug(f"模块「{module_name}」无分段索引，使用文档开头 8000 字")

        from skills.prompt_loader import get_system, render_user
        system_prompt = get_system("ai_case_gen.yaml", "generate_module_cases")
        # 注入「单模块 → 用例设计」阶段启用技能的方法论（test-case-pro-max 等价类/边界值/
        # 决策表/状态转换/优先级矩阵等）。技能目录缺失或未启用时保持原有行为。
        system_prompt = self._inject_methodology(
            system_prompt, "case_generation", self._HDR_CASE
        )

        # ── 分片并发：每片最多 _UNIT_SHARD 个覆盖单元，单模块突破旧硬顶 ──
        _UNIT_SHARD = 8
        shards = [units[i:i + _UNIT_SHARD] for i in range(0, n_units, _UNIT_SHARD)]
        sub_sem = asyncio.Semaphore(2)   # 单模块内分片并发；与模块级并发相乘需 ≤ 全局 LLM 槽位，否则撞 60s 排队超时
        import re as _re_step

        def _units_text(shard: list) -> str:
            lines = []
            for u in shard:
                if u["id"]:
                    line = f"  - [{u['id']}] {u['title']}"
                    if u["desc"]:
                        line += f"：{u['desc']}"
                else:
                    line = f"  - {u['title']}"
                lines.append(line)
            return "\n".join(lines)

        async def _gen_once(shard: list) -> list:
            shard_limit = min(cap, max(6, len(shard) * per_unit))
            prompt = render_user(
                "ai_case_gen.yaml", "generate_module_cases",
                module_name=module_name,
                features_text=_units_text(shard),
                content=context,
                case_limit=shard_limit,
            )
            raw = await self._run_claude_subprocess(system_prompt, prompt, timeout_secs=180)
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as e:
                logger.warning(f"模块「{module_name}」分片返回非法 JSON: {e}\n"
                               f"原始内容(前600字):\n{raw[:600]}")
                raise
            return data.get("cases", []) or []

        # 分片失败重试：限流/排队超时/读超时这类瞬时错误很常见，而旧逻辑一旦
        # 失败就 return []，把整片（最多 _UNIT_SHARD 个需求点）的用例静默丢弃 →
        # 用例不全。重试 + 逐单元降级确保只有真正失败的单个需求点才算缺失。
        SHARD_RETRY = 2

        async def _run_shard(shard: list) -> list:
            async with sub_sem:
                last_err = ""
                for attempt in range(SHARD_RETRY + 1):
                    try:
                        return await _gen_once(shard)
                    except Exception as e:            # CancelledError 属 BaseException，不在此吞掉
                        last_err = f"{type(e).__name__}: {e}"
                        logger.warning(
                            f"模块「{module_name}」分片生成失败"
                            f"(第 {attempt + 1}/{SHARD_RETRY + 1} 次): {last_err}")
                    if attempt < SHARD_RETRY:
                        await asyncio.sleep(3 * (attempt + 1))   # 退避，缓解限流与排队拥塞
                # 多次仍失败：降级为逐需求点单独生成，不再让一个坏单元拖垮同片其它单元。
                if len(shard) > 1:
                    logger.warning(f"模块「{module_name}」分片({len(shard)} 个需求点)整片失败，降级逐单元生成")
                    recovered: list = []
                    for u in shard:
                        tag = u.get("id") or u.get("title", "")
                        try:
                            recovered.extend(await _gen_once([u]))
                        except Exception as e2:
                            logger.error(
                                f"模块「{module_name}」需求点[{tag}]最终生成失败: "
                                f"{type(e2).__name__}: {e2} —— 该需求点用例缺失")
                    return recovered
                logger.error(
                    f"模块「{module_name}」需求点[{shard[0].get('id') or shard[0].get('title', '')}]"
                    f"最终生成失败: {last_err} —— 该需求点用例缺失")
                return []

        shard_cases = await asyncio.gather(*[_run_shard(s) for s in shards])
        cases: list = []
        seen_fp: set = set()
        for sc in shard_cases:
            for case in sc:
                steps = case.get("steps", [])
                if isinstance(steps, list):
                    case["steps"] = [_re_step.sub(r'^\s*\d+\.\s*', '', str(s)) for s in steps]
                self._normalize_case_type(case)
                fp = ((case.get("name") or "").strip(),
                      str((case.get("steps") or [""])[0])[:60])
                if fp in seen_fp:
                    continue
                seen_fp.add(fp)
                cases.append(case)
        cases = cases[:case_limit]   # 尊重动态上限
        if not cases:
            logger.warning(f"模块「{module_name}」生成为空（{n_units} 个覆盖单元）")
        return {"name": module_name, "cases": cases}

    # ------------------------------------------------------------------
    # 分段生成 Step-2b：冒烟测试模块生成
    # 策略调整：性能 / 兼容性 / 安全不再单列专项模块，而是由各功能模块的
    # 用例生成 prompt 以「融入式维度」少量产出（见 prompts/ai_case_gen.yaml
    # 的 generate_module_cases），这里只额外维护一个跨模块的冒烟集。
    # ------------------------------------------------------------------
    SMOKE_MODULE_NAME = "冒烟测试"

    async def _call_llm_for_smoke(
        self, content: str, task_name: str, modules_info: list
    ) -> Dict[str, Any]:
        """生成「冒烟测试」模块：各模块主流程成功路径，用于版本快速验证。

        modules_info 提供已识别的功能模块与功能点；content 为需求原文节选
        （优化场景可传空串，此时仅依据模块与功能点设计）。
        """
        module_lines = "\n".join(
            f"  - {m.get('name', '')}：{'、'.join((m.get('features') or [])[:4])}"
            for m in (modules_info or []) if m.get("name")
        ) or "  （无模块清单，请从需求中识别核心功能）"
        doc_snip = content[:6000] if content else "（未提供需求原文，请仅依据模块清单设计主流程）"

        # 冒烟 prompt 与其他生成阶段统一存放于 prompts/ai_case_gen.yaml，便于调优
        from skills.prompt_loader import get_system, render_user
        system_prompt = get_system("ai_case_gen.yaml", "generate_smoke_cases")
        system_prompt = self._inject_methodology(
            system_prompt, "case_generation", self._HDR_CASE
        )
        prompt = render_user(
            "ai_case_gen.yaml", "generate_smoke_cases",
            task_name=task_name,
            modules_text=module_lines,
            content=doc_snip,
        )
        try:
            data = await self._call_llm_json_retry(
                system_prompt, prompt, timeout_secs=180, what="冒烟测试用例"
            )
            data["name"] = self.SMOKE_MODULE_NAME
            for c in data.get("cases", []):
                c["is_smoke"] = True
                c["priority"] = "P0"
                steps = c.get("steps", [])
                if isinstance(steps, list):
                    import re as _re_step
                    c["steps"] = [_re_step.sub(r'^\s*\d+\.\s*', '', str(s)) for s in steps]
            return data
        except Exception as e:
            # 冒烟是从已生成功能模块里挑主流程，属附加模块；重试后仍失败才放弃，
            # 且记 ERROR 而非静默——不影响已生成的功能用例覆盖。
            logger.error(
                f"冒烟测试用例生成失败（重试后仍失败，跳过冒烟模块）: {type(e).__name__}: {e}"
            )
        return {"name": self.SMOKE_MODULE_NAME, "cases": []}

    async def _append_smoke_module(
        self, cases_data: Dict[str, Any], content: str, task_name: str
    ) -> Dict[str, Any]:
        """为不含冒烟模块的用例集追加「冒烟测试」模块（兜底整体生成路径使用）。"""
        modules = list((cases_data or {}).get("modules", []))
        if any("冒烟" in (m.get("name") or "") for m in modules):
            return cases_data
        modules_info = [
            {
                "name": m.get("name", ""),
                "features": [c.get("name", "") for c in (m.get("cases") or [])[:3]],
            }
            for m in modules
            if m.get("name") and "冒烟" not in (m.get("name") or "")
        ]
        smoke = await self._call_llm_for_smoke(content, task_name, modules_info)
        cases = smoke.get("cases", [])
        if not cases:
            logger.warning("冒烟模块生成为空，跳过追加")
            return cases_data
        renamed = []
        for idx, c in enumerate(cases, 1):
            c = dict(c)
            c["id"] = f"SMOKE-{idx:03d}"
            renamed.append(c)
        modules.append({"name": self.SMOKE_MODULE_NAME, "cases": renamed})
        out = dict(cases_data)
        out["modules"] = modules
        logger.info(f"已追加冒烟测试模块：{len(renamed)} 条")
        return out

    # ------------------------------------------------------------------
    # 生成后覆盖自检补盲（单轮，逐功能模块补缺失场景，控成本）
    # ------------------------------------------------------------------
    async def _coverage_supplement_round(
        self, cases_data: Dict[str, Any], _p=None, cancel_check=None
    ) -> Dict[str, Any]:
        """逐功能模块跑一轮覆盖盲区分析并补充新用例（最多 1 轮，冒烟模块跳过）。
        仅对有需求点驱动产出不足的小/中模块起补充作用；新增用例归一 case_type，
        同模块内统一重编号。失败只影响补充，不丢已生成用例。
        cancel_check: async () -> bool，命中后未开跑的模块直接跳过（不补用例，
        已生成的用例照常保留）。
        """
        modules = cases_data.get("modules", [])
        targets = [m for m in modules if "冒烟" not in (m.get("name") or "")]
        MAX_MODULES = 8   # 成本权衡：最多补 8 个模块，优先用例多的模块
        if len(targets) > MAX_MODULES:
            targets = sorted(
                targets, key=lambda m: len(m.get("cases", [])), reverse=True
            )[:MAX_MODULES]
        if not targets:
            return cases_data

        sem = asyncio.Semaphore(2)
        completed = [0]

        async def _one(mod: Dict[str, Any]):
            async with sem:
                # 拿到并发槽后再查一次取消：排队期间用户可能已经叫停，
                # 此时直接放弃补盲，别再发 LLM 请求。
                if cancel_check and await cancel_check():
                    return (mod, [])
                try:
                    new_cases = await self._optimize_one_module(
                        mod.get("name", ""), mod.get("cases", [])
                    )
                except Exception as e:
                    logger.warning(f"覆盖自检模块「{mod.get('name','')}」失败（忽略）: {e}")
                    new_cases = []
                for c in new_cases:
                    self._normalize_case_type(c)
                completed[0] += 1
                if _p:
                    try:
                        await _p(87, f"覆盖自检 {completed[0]}/{len(targets)}：{mod.get('name','')}")
                    except Exception:
                        pass
                return (mod, new_cases)

        results = await asyncio.gather(*[_one(m) for m in targets], return_exceptions=True)
        added_total = 0
        for r in results:
            if isinstance(r, Exception):
                continue
            mod, new_cases = r
            if not new_cases:
                continue
            combined = list(mod.get("cases", [])) + list(new_cases)
            first_id = str((combined[0].get("id") if combined else "") or "")
            prefix = first_id.rsplit("-", 1)[0] if "-" in first_id else self._module_prefix(mod.get("name", ""))
            renamed = []
            for idx, c in enumerate(combined, 1):
                c = dict(c)
                c["id"] = f"{prefix}-{idx:03d}"
                renamed.append(c)
            mod["cases"] = renamed
            added_total += len(new_cases)
        if added_total:
            logger.info(f"覆盖自检补充完成：新增 {added_total} 条（补盲 {len(targets)} 个模块）")
        return cases_data

    @staticmethod
    def _renumber_points(points: list) -> list:
        """大点 TP001… 连续编号；小点继承父编号加后缀（TP001-1…）。"""
        out = []
        for idx, p in enumerate(points, 1):
            q = dict(p)
            q["id"] = f"TP{idx:03d}"
            kids = q.get("children") or []
            if kids:
                q["children"] = [
                    {**c, "id": f"{q['id']}-{j}"} for j, c in enumerate(kids, 1)
                ]
            out.append(q)
        return out

    @staticmethod
    def _point_leaf_count(points: list) -> int:
        """测试点计数口径：有小点按小点计；无小点（含历史扁平数据）大点自身计 1。"""
        return sum(len(p.get("children") or []) or 1 for p in points)

    async def _coverage_supplement_round_points(
        self, cases_data: Dict[str, Any], _p=None, cancel_check=None
    ) -> Dict[str, Any]:
        """测试点模式的覆盖补盲：逐模块跑一轮盲区分析并补充缺失测试点（最多 1 轮）。
        与 _coverage_supplement_round 同构，只是数据形态是 modules[].points（{id,text,scene}）。
        新增测试点按文本去重后，模块内统一重编号 TP001...。失败只影响补充，不丢已生成测试点。
        cancel_check: async () -> bool，命中后未开跑的模块直接跳过。
        """
        modules = cases_data.get("modules", [])
        MAX_MODULES = 8   # 成本权衡：最多补 8 个模块，优先测试点多的模块
        targets = list(modules)
        if len(targets) > MAX_MODULES:
            targets = sorted(
                targets, key=lambda m: self._point_leaf_count(m.get("points", [])), reverse=True
            )[:MAX_MODULES]
        if not targets:
            return cases_data

        sem = asyncio.Semaphore(2)
        completed = [0]

        async def _one(mod: Dict[str, Any]):
            async with sem:
                # 拿到并发槽后再查一次取消：排队期间用户可能已叫停，别再发 LLM 请求
                if cancel_check and await cancel_check():
                    return (mod, [])
                try:
                    new_pts = await self._optimize_one_module_points(
                        mod.get("name", ""), mod.get("points", [])
                    )
                except Exception as e:
                    logger.warning(f"测试点覆盖自检模块「{mod.get('name','')}」失败（忽略）: {e}")
                    new_pts = []
                completed[0] += 1
                if _p:
                    try:
                        await _p(87, f"测试点覆盖自检 {completed[0]}/{len(targets)}：{mod.get('name','')}")
                    except Exception:
                        pass
                return (mod, new_pts)

        results = await asyncio.gather(*[_one(m) for m in targets], return_exceptions=True)
        added_total = 0
        for r in results:
            if isinstance(r, Exception):
                continue
            mod, new_pts = r
            if not new_pts:
                continue
            combined = list(mod.get("points", []))
            seen = {(p.get("text") or "").strip() for p in combined}
            seen_leaf = {
                (c.get("text") or "").strip()
                for p in combined for c in (p.get("children") or [])
            }
            real_added = 0
            for p in new_pts:
                kids = []
                for c in (p.get("children") or []):
                    ct = (c.get("text") or "").strip()
                    if not ct or ct in seen_leaf:
                        continue
                    seen_leaf.add(ct)
                    kids.append({"text": ct, "scene": c.get("scene", "正向")})
                # parent 命中已有大点就把小点挂进去，否则新建大点
                parent = (p.get("parent") or "").strip()
                target = next(
                    (q for q in combined if (q.get("text") or "").strip() == parent),
                    None,
                ) if parent else None
                if target is not None and kids:
                    target.setdefault("children", []).extend(kids)
                    real_added += len(kids)
                    continue
                fp = (p.get("text") or "").strip()
                if not fp or fp in seen:
                    continue
                seen.add(fp)
                entry = {"text": fp, "scene": p.get("scene", "正向")}
                if kids:
                    entry["children"] = kids
                combined.append(entry)
                real_added += len(kids) or 1
            mod["points"] = self._renumber_points(combined)
            added_total += real_added
        if added_total:
            logger.info(f"测试点覆盖自检补充完成：新增 {added_total} 个（补盲 {len(targets)} 个模块）")
        return cases_data

    async def _optimize_one_module_points(
        self, module_name: str, existing_points: list
    ) -> list:
        """分析单模块现有测试点的覆盖盲区，补充缺失场景（单轮，控制耗时）。
        产出与生成阶段同构的精简测试点 {text, scene}，不带 id（编号在补盲轮末尾统一做）。
        """
        _VALID_SCENE = {"正向", "异常", "边界", "规则", "回归"}
        _sum_lines = []
        for p in existing_points[:60]:
            _sum_lines.append(f"  [{p.get('scene') or '正向'}] {p.get('text','')}")
            for c in (p.get("children") or [])[:12]:
                _sum_lines.append(f"    - [{c.get('scene') or '正向'}] {c.get('text','')}")
        point_summary = "\n".join(_sum_lines)
        system_prompt = (
            "You are a QA coverage expert. Given existing test points for one module, "
            "identify coverage gaps and output ONLY NEW test points to add. "
            "Never repeat or copy existing points. Output ONLY valid JSON."
        )
        # 补盲本质是「继续设计测试点」，注入与生成阶段一致的方法论链路
        system_prompt = self._inject_methodology(
            system_prompt, "case_generation", self._HDR_CASE
        )
        prompt = f"""深度分析「{module_name}」模块现有测试点（大点+小点）的覆盖盲区，补充缺失内容（2-5 组）。

已有测试点（{len(existing_points)} 个大点）：
{point_summary}

请逐项检查以下场景维度，找出还没被覆盖的小点：
1. **正向主流程**：关键路径是否都有对应测试点？
2. **异常分支**：操作失败、校验不通过、数据缺失、接口报错是否覆盖？
3. **边界值**：空值、超长、最大/最小、临界条件是否覆盖？
4. **规则/约束**：权限、状态流转、业务规则、互斥条件是否区分？
5. **回归**：与已有功能相互影响、易被改坏的点是否覆盖？

只在真正发现盲区时才补充，已覆盖充分则返回空列表（最多5组）。
补盲应优先补齐缺失的 异常/边界/规则 场景，而不是再来一批正向。
演示/原型辅助交互（如「重置示例数据」「载入演示数据」等仅为演示方便而存在的控件）
不是产品需求，不要为其补充测试点；「恢复出厂设置」等正式功能不受影响。
补充方式两种：① parent 填已有大点原文，children 为给它补的小点；
② 全新主题才新建大点（text + children）。每个小点必须带 scene 字段，
取值严格为：正向 / 异常 / 边界 / 规则 / 回归。文字精简成一句话，不要写完整步骤，也不要与已有测试点重复。

只输出纯JSON：
{{
  "new_points": [
    {{ "parent": "已有大点原文", "children": [ {{ "text": "小点一句话描述", "scene": "边界" }} ] }},
    {{ "text": "新大点概括", "children": [ {{ "text": "小点一句话描述", "scene": "异常" }} ] }}
  ]
}}"""
        try:
            data = await self._call_llm_json_retry(
                system_prompt, prompt, timeout_secs=60,
                what=f"模块「{module_name}」测试点补盲",
            )
            raw = data.get("new_points", []) or []
            out = []
            for p in raw:
                kids = []
                for c in (p.get("children") or []):
                    ct = (c.get("text") or c.get("name") or "").strip()
                    if not ct:
                        continue
                    cs = (c.get("scene") or c.get("case_type") or "正向").strip()
                    if cs not in _VALID_SCENE:
                        cs = "正向"
                    kids.append({"text": ct, "scene": cs})
                text = (p.get("text") or p.get("name") or "").strip()
                parent = (p.get("parent") or "").strip()
                if kids:
                    entry = {"children": kids}
                    if text:
                        entry["text"] = text
                    if parent:
                        entry["parent"] = parent
                    out.append(entry)
                elif text:
                    # 兼容模型仍输出扁平单句的旧形态：当作无小点的大点
                    scene = (p.get("scene") or p.get("case_type") or "正向").strip()
                    if scene not in _VALID_SCENE:
                        scene = "正向"
                    out.append({"text": text, "scene": scene})
            logger.info(f"模块「{module_name}」测试点补盲: 新增 {len(out)} 个")
            return out
        except Exception as e:
            # 补盲只在已有测试点上做增量，重试后仍失败则放弃本模块补充（不丢已有测试点）
            logger.error(
                f"模块「{module_name}」测试点补盲失败（重试后仍失败，跳过本模块）: {type(e).__name__}: {e}"
            )
            return []

    # ------------------------------------------------------------------
    # 分段生成 Step-3：并发调度 + 合并结果（功能模块 + 冒烟测试）
    # ------------------------------------------------------------------
    async def _call_llm_staged(
        self,
        content: str,
        task_name: str,
        modules_info: list,
        _p,
        rag_source_id: Optional[int] = None,
        doc_segments: Optional[list] = None,
        cancel_check=None,
    ) -> Dict[str, Any]:
        """并发（最多4路）逐模块生成功能用例，并生成跨模块冒烟集，统一编号合并。
        性能/兼容性/安全不再单列专项模块，而是由各功能模块用例适度融入（见模块 prompt）。
        生成失败的模块自动重试一次（换更短的 prompt 兜底）。
        doc_segments: 全文分段索引，用于精准定位各模块专属需求文本。
        cancel_check: async () -> bool。命中后未开跑的模块返回 None 被跳过，
        已在飞的调用等它自然返回（强行打断会留下半截 JSON），返回结果带
        cancelled=True 供上层摘除。
        """
        total_all = len(modules_info) + 1   # +1：冒烟测试
        sem = asyncio.Semaphore(2)           # 逐模块并发；× 分片并发(2) = 峰值 4 路，留余量给全局 6 槽，避免排队超时雪崩
        completed = [0]
        skipped = [0]   # 因取消而未生成的任务数（含冒烟）

        async def _progress_done(label: str):
            completed[0] += 1
            await _p(
                20 + int(completed[0] / total_all * 65),
                f"已完成 {completed[0]}/{total_all}：{label}",
            )

        async def _gen_func(i: int, module: dict):
            async with sem:
                # 排队期间用户可能已取消：拿到槽位先探一次，未开跑就不发请求。
                # 返回 None 会被合并处的 `if not mod` 过滤掉，不影响编号。
                if cancel_check and await cancel_check():
                    skipped[0] += 1
                    logger.info(f"模块「{module.get('name', f'模块{i+1}')}」已跳过（用户取消）")
                    return None
                name            = module.get("name", f"模块{i+1}")
                features        = module.get("features", [])
                anchor_keywords = module.get("anchor_keywords", [])
                requirements    = module.get("requirements")
                await _p(
                    20 + int(i / total_all * 65),
                    f"正在生成模块 {i+1}/{len(modules_info)}：{name}...",
                )
                result = await self._call_llm_for_module(
                    name, features, content,
                    rag_source_id=rag_source_id,
                    doc_segments=doc_segments,
                    anchor_keywords=anchor_keywords,
                    requirements=requirements,
                )
                # 生成0条时自动重试一次（用更简短的 prompt）
                if not result.get("cases"):
                    logger.warning(f"模块「{name}」生成0条，触发重试...")
                    await asyncio.sleep(3)
                    result = await self._call_llm_for_module(
                        name, features[:3], content,
                        rag_source_id=rag_source_id,
                        doc_segments=doc_segments,
                        anchor_keywords=anchor_keywords,
                        requirements=(requirements or [])[:3],
                    )
                    if result.get("cases"):
                        logger.info(f"模块「{name}」重试成功，生成 {len(result['cases'])} 条")
                    else:
                        logger.warning(f"模块「{name}」重试仍为0条，跳过")
                await _progress_done(name)
                return result

        async def _gen_smoke():
            async with sem:
                if cancel_check and await cancel_check():
                    skipped[0] += 1
                    return None
                await _p(20, "正在生成冒烟测试用例...")
                result = await self._call_llm_for_smoke(content, task_name, modules_info)
                await _progress_done(self.SMOKE_MODULE_NAME)
                return result

        all_tasks = (
            [_gen_func(i, m) for i, m in enumerate(modules_info)]
            + [_gen_smoke()]
        )
        all_results = await asyncio.gather(*all_tasks, return_exceptions=True)

        func_results  = all_results[:len(modules_info)]
        smoke_result  = all_results[-1]

        # 统一重新编号（模块前缀-序号），并做跨模块去重
        # ID 格式：模块拼音/首字母缩写-序号，如 LOGIN-001，便于需求追踪
        # 去重指纹：用例名称 + 步骤第一条，相同视为重复（保留先出现的）
        seen_fingerprints: set = set()
        merged_modules = []
        dup_count = 0

        def _fingerprint(case: dict) -> str:
            name = (case.get("name") or "").strip()
            steps = case.get("steps") or []
            first_step = (steps[0] if isinstance(steps, list) and steps else str(steps)).strip()[:60]
            return f"{name}||{first_step}"

        def _module_prefix(mod_name: str) -> str:
            """从模块名生成 2-5 位大写前缀，供用例 ID 使用。
            优先用常见模块的固定缩写，其次取中文首字符拼音首字母，兜底取前4个字符。
            """
            _ABBR = {
                "登录": "LOGIN", "注册": "REG", "用户": "USER", "权限": "AUTH",
                "支付": "PAY", "订单": "ORDER", "购物车": "CART", "商品": "PROD",
                "搜索": "SRCH", "首页": "HOME", "名师": "TCHR", "课程": "COUR",
                "评论": "CMT", "消息": "MSG", "通知": "NOTF", "上传": "UPLD",
                "下载": "DWNL", "设置": "SET", "统计": "STAT", "报表": "RPT",
                "性能测试": "PERF", "兼容性测试": "COMPAT", "安全测试": "SEC",
                "冒烟测试": "SMOKE",
            }
            for key, abbr in _ABBR.items():
                if key in mod_name:
                    return abbr
            # 取模块名前 4 个非空字符（中文或英文），转大写
            chars = [c for c in mod_name if c.strip()][:4]
            prefix = "".join(chars).upper()
            return prefix if prefix else "MOD"

        # 冒烟模块与功能模块的用例在主流程上有意重叠（冒烟就是从中挑重点），
        # 因此对它跳过跨模块去重，避免冒烟用例被当作重复项静默丢弃
        merge_order = [(m, False) for m in func_results] + [(smoke_result, True)]
        for mod, skip_dedup in merge_order:
            if not mod or isinstance(mod, Exception):
                continue
            cases = mod.get("cases", [])
            if not cases:
                continue
            prefix = _module_prefix(mod["name"])
            idx = 1
            renamed = []
            for case in cases:
                fp = _fingerprint(case)
                if not skip_dedup and fp in seen_fingerprints:
                    dup_count += 1
                    continue
                seen_fingerprints.add(fp)
                c = dict(case)
                c["id"] = f"{prefix}-{idx:03d}"
                idx += 1
                renamed.append(c)
            if renamed:
                merged_modules.append({"name": mod["name"], "cases": renamed})

        total_cases = sum(len(m["cases"]) for m in merged_modules)
        if dup_count:
            logger.info(f"跨模块去重：移除 {dup_count} 条重复用例")
        if skipped[0]:
            logger.warning(
                f"分段生成因用户取消提前结束: 跳过 {skipped[0]} 个任务，"
                f"保留 {len(merged_modules)} 个模块共 {total_cases} 条"
            )
        else:
            logger.info(f"分段生成完成: {len(merged_modules)} 个模块，共 {total_cases} 条用例")
        out: Dict[str, Any] = {
            "title": f"{task_name} 完整测试用例集",
            "modules": merged_modules,
        }
        if skipped[0]:
            # 内部标记：由 generate() pop 掉后再落库，不进 cases_data
            out["cancelled"] = True
        return out
    # ------------------------------------------------------------------
    # 测试点模式：结构与用例生成一致，只是逐模块产出精简「测试点」而非完整用例
    # ------------------------------------------------------------------
    async def _call_llm_points_staged(
        self,
        content: str,
        task_name: str,
        modules_info: list,
        _p,
        rag_source_id: Optional[int] = None,
        doc_segments: Optional[list] = None,
        cancel_check=None,
    ) -> Dict[str, Any]:
        """并发（最多2路）逐模块生成测试点，跨模块按文本去重后统一编号。
        与 _call_llm_staged 同构，但不生成冒烟模块——测试点追求轻快易读。
        覆盖补盲不在这里做，统一由 generate() 末尾按 auto_coverage_check 分派到
        _coverage_supplement_round_points（测试点模式同样支持，默认开启）。
        返回的 modules 每项形如 {"name": 模块名, "points": [{"id","text","scene"}]}。
        """
        total_all = max(len(modules_info), 1)
        sem = asyncio.Semaphore(2)
        completed = [0]
        skipped = [0]

        async def _progress_done(label: str):
            completed[0] += 1
            await _p(
                20 + int(completed[0] / total_all * 60),
                f"已完成 {completed[0]}/{len(modules_info)}：{label}",
            )

        async def _gen(i: int, module: dict):
            async with sem:
                if cancel_check and await cancel_check():
                    skipped[0] += 1
                    logger.info(f"模块「{module.get('name', f'模块{i+1}')}」测试点已跳过（用户取消）")
                    return None
                name = module.get("name", f"模块{i+1}")
                features = module.get("features", [])
                anchor_keywords = module.get("anchor_keywords", [])
                reqs = module.get("requirements")
                await _p(
                    20 + int(i / total_all * 60),
                    f"正在生成测试点 {i+1}/{len(modules_info)}：{name}...",
                )
                result = await self._call_llm_for_module_points(
                    name, features, content,
                    rag_source_id=rag_source_id, doc_segments=doc_segments,
                    anchor_keywords=anchor_keywords, requirements=reqs,
                )
                if not result.get("points"):
                    logger.warning(f"模块「{name}」测试点0条，触发重试...")
                    await asyncio.sleep(3)
                    result = await self._call_llm_for_module_points(
                        name, features[:3], content,
                        rag_source_id=rag_source_id, doc_segments=doc_segments,
                        anchor_keywords=anchor_keywords, requirements=(reqs or [])[:3],
                    )
                await _progress_done(name)
                return result

        results = await asyncio.gather(
            *[_gen(i, m) for i, m in enumerate(modules_info)], return_exceptions=True
        )

        seen: set = set()
        merged: list = []
        dup = 0
        for mod in results:
            if not mod or isinstance(mod, Exception):
                continue
            pts = mod.get("points", [])
            if not pts:
                continue
            kept = []
            for p in pts:
                fp = (p.get("text") or "").strip()
                if not fp:
                    continue
                if fp in seen:
                    dup += 1
                    continue
                seen.add(fp)
                kept.append(dict(p))
            if kept:
                merged.append({"name": mod["name"], "points": self._renumber_points(kept)})

        total_pts = sum(self._point_leaf_count(m["points"]) for m in merged)
        if dup:
            logger.info(f"跨模块测试点去重：移除 {dup} 条重复")
        logger.info(f"测试点分段生成完成: {len(merged)} 个模块，共 {total_pts} 个测试点")
        out: Dict[str, Any] = {
            "title": f"{task_name} 测试点清单",
            "modules": merged,
            "gen_mode": "points",
        }
        if skipped[0]:
            out["cancelled"] = True
        return out

    async def _call_llm_for_module_points(
        self,
        module_name: str,
        features: list,
        content: str,
        rag_source_id: Optional[int] = None,
        rag_source_type: str = "ai_case",
        doc_segments: Optional[list] = None,
        anchor_keywords: Optional[List[str]] = None,
        requirements: Optional[list] = None,
    ) -> Dict[str, Any]:
        """为单个功能模块生成精简测试点。复用与 _call_llm_for_module 相同的
        需求点驱动、上下文定位（RAG>分段>截断）与分片重试基础设施，只把产出
        从完整用例换成 {text, scene} 测试点。
        """
        if requirements:
            units = [
                {
                    "id": (r.get("id") or "").strip(),
                    "title": ((r.get("title") or (r.get("description") or "")[:40]) or "").strip(),
                    "desc": (r.get("description") or "").strip(),
                }
                for r in requirements if (r.get("title") or r.get("description"))
            ]
        else:
            units = [{"id": "", "title": (f or "").strip(), "desc": ""}
                     for f in (features or []) if (f or "").strip()]
        if not units:
            return {"name": module_name, "points": []}

        _CORE_KEYWORDS = {
            "登录", "注册", "支付", "下单", "购买", "结算", "权限", "鉴权",
            "认证", "审批", "审核", "订单", "用户", "账户", "密码", "安全",
        }
        is_core = any(kw in module_name for kw in _CORE_KEYWORDS)
        # 大点与需求点 1:1；加量体现在每个大点下的小点数（核心模块更多）
        children_hint = "4-6" if is_core else "3-5"
        cap = 60 if is_core else 40
        n_units = len(units)
        points_limit = max(2, min(n_units, cap))

        feature_terms = list(features or []) + [u["title"] for u in units]
        context = None
        if rag_source_id is not None:
            try:
                from skills.rag import search_chunks
                query = f"{module_name} {' '.join(feature_terms[:8])}"
                retrieved = await search_chunks(query, rag_source_id, rag_source_type, top_k=10)
                if retrieved:
                    context = "\n\n".join(retrieved)[:8000]
            except Exception as e:
                logger.warning(f"RAG search failed for points '{module_name}': {e}")
        if context is None:
            if doc_segments:
                context = self._locate_module_context(
                    module_name, feature_terms, doc_segments,
                    anchor_keywords=anchor_keywords, window=8000,
                )
            else:
                context = content[:8000]

        from skills.prompt_loader import get_system, render_user
        system_prompt = get_system("ai_case_gen.yaml", "generate_module_points")
        system_prompt = self._inject_methodology(
            system_prompt, "case_generation", self._HDR_CASE
        )

        _VALID_SCENE = {"正向", "异常", "边界", "规则", "回归"}
        _UNIT_SHARD = 10
        shards = [units[i:i + _UNIT_SHARD] for i in range(0, n_units, _UNIT_SHARD)]
        sub_sem = asyncio.Semaphore(2)

        def _units_text(shard: list) -> str:
            lines = []
            for u in shard:
                if u["id"]:
                    line = f"  - [{u['id']}] {u['title']}"
                    if u["desc"]:
                        line += f"：{u['desc']}"
                else:
                    line = f"  - {u['title']}"
                lines.append(line)
            return "\n".join(lines)

        async def _gen_once(shard: list) -> list:
            shard_limit = min(cap, max(2, len(shard)))
            prompt = render_user(
                "ai_case_gen.yaml", "generate_module_points",
                module_name=module_name,
                features_text=_units_text(shard),
                content=context,
                points_limit=shard_limit,
                children_hint=children_hint,
            )
            raw = await self._run_claude_subprocess(system_prompt, prompt, timeout_secs=150)
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as e:
                logger.warning(f"模块「{module_name}」测试点分片返回非法 JSON: {e}\n"
                               f"原始内容(前600字):\n{raw[:600]}")
                raise
            return data.get("points", []) or []

        SHARD_RETRY = 2

        async def _run_shard(shard: list) -> list:
            async with sub_sem:
                last_err = ""
                for attempt in range(SHARD_RETRY + 1):
                    try:
                        return await _gen_once(shard)
                    except Exception as e:
                        last_err = f"{type(e).__name__}: {e}"
                        logger.warning(
                            f"模块「{module_name}」测试点分片生成失败"
                            f"(第 {attempt + 1}/{SHARD_RETRY + 1} 次): {last_err}")
                    if attempt < SHARD_RETRY:
                        await asyncio.sleep(3 * (attempt + 1))
                if len(shard) > 1:
                    logger.warning(f"模块「{module_name}」测试点分片({len(shard)})整片失败，降级逐单元生成")
                    recovered: list = []
                    for u in shard:
                        try:
                            recovered.extend(await _gen_once([u]))
                        except Exception as e2:
                            logger.error(
                                f"模块「{module_name}」测试点需求点[{u.get('id') or u.get('title','')}]"
                                f"最终生成失败: {type(e2).__name__}: {e2}")
                    return recovered
                logger.error(f"模块「{module_name}」测试点单单元最终失败: {last_err}")
                return []

        shard_points = await asyncio.gather(*[_run_shard(s) for s in shards])
        points: list = []
        seen_fp: set = set()
        for sp in shard_points:
            for p in sp:
                text = (p.get("text") or p.get("name") or "").strip()
                if not text or text in seen_fp:
                    continue
                seen_fp.add(text)
                kids = []
                seen_kid: set = set()
                for c in (p.get("children") or []):
                    ct = (c.get("text") or c.get("name") or "").strip()
                    if not ct or ct in seen_kid:
                        continue
                    seen_kid.add(ct)
                    cs = (c.get("scene") or c.get("case_type") or "正向").strip()
                    if cs not in _VALID_SCENE:
                        cs = "正向"
                    kids.append({"text": ct, "scene": cs})
                entry = {"text": text}
                scene = (p.get("scene") or "").strip()
                if scene in _VALID_SCENE:
                    entry["scene"] = scene
                if kids:
                    entry["children"] = kids
                points.append(entry)
        points = points[:points_limit]
        if not points:
            logger.warning(f"模块「{module_name}」测试点生成为空（{n_units} 个覆盖单元）")
        return {"name": module_name, "points": points}

    async def _call_llm(self, content: str, task_name: str, _p=None) -> Dict[str, Any]:
        # 内容截断：2 万字（与分段批大小对齐）。qwen-max 等模型上下文仅 32k token，
        # 3 万字中文加上系统词/方法论会贴边甚至超输入上限被 dashscope 拒 400；
        # 长文档的主路径是分段生成，这里只是兜底，不必塞满。
        max_content = 20000
        if len(content) > max_content:
            content = content[:max_content] + f"\n\n[内容已截断，以上为前 {max_content} 字]"

        if len(content.strip()) < 50:
            raise RuntimeError(
                f"文档内容太少（仅 {len(content.strip())} 字），无法生成用例。"
                "请确认上传了正确的需求文档，或直接在文本框粘贴需求内容。"
            )

        # 优先加载 test-case-pro-max 技能的增强提示词
        pro_max = self._load_pro_max_skill()
        if pro_max:
            try:
                # 模板里的字面花括号必须写成 {{ }}，否则 .format 会把它们当占位符抛 KeyError
                prompt = pro_max["user_prompt_template"].format(
                    task_name=task_name,
                    content=content,
                )
                system_prompt = pro_max["system_prompt"]
            except (KeyError, ValueError, IndexError) as e:
                # 提示词模板写坏（残留未转义花括号）不该让整个生成任务失败：
                # 降级到下面的默认提示词继续跑，只记一条告警。
                logger.warning(f"test-case-pro-max 模板 format 失败，回退默认提示词: {e}")
                pro_max = None
        if pro_max:
            if _p:
                await _p(25, "已加载 test-case-pro-max 技能，正在调用 AI 生成专业级用例...")
        else:
            system_prompt = (
                "You are a test case JSON generator. "
                "Your only job is to output a single valid JSON object matching the schema the user provides. "
                "Never output explanations, markdown, or any text outside the JSON object."
            )
            prompt = f"""根据以下需求文档，为任务「{task_name}」生成完整测试用例集。

需求文档：
---
{content}
---

输出要求：
- 只输出纯 JSON，不加任何说明文字或 markdown 代码块
- 严格匹配如下结构：
{{
  "title": "测试用例集名称",
  "modules": [
    {{
      "name": "模块名称",
      "cases": [
        {{
          "id": "TC001",
          "name": "用例名称",
          "priority": "P0",
          "type": "功能测试",
          "preconditions": "前置条件",
          "steps": ["步骤1", "步骤2"],
          "expected": "预期结果"
        }}
      ]
    }}
  ]
}}

生成要求：
1. 优先级：P0（核心主流程）、P1（主要功能）、P2（边界/异常）
2. 覆盖正常流程 + 异常场景 + 边界值，不设总数上限，充分覆盖所有功能点
3. 安全/性能/兼容作为模块内维度适度融入（type 仍填「功能测试」，在 test_method 里标明），
   不要单列「性能测试」「兼容性测试」「安全测试」「冒烟测试」模块，冒烟集由系统另行统一生成
4. 步骤具体可操作，预期结果可量化验证
5. 第一个字符必须是 {{，最后一个字符必须是 }}"""

        # 兜底整体生成路径同样注入技能方法论：避免 test_case_pro_max/prompt.yaml 缺失时
        # 生成类技能集体失效（此时 system_prompt 来自 prompt.yaml 或上方默认提示词）。
        system_prompt = self._inject_methodology(
            system_prompt, "case_generation", self._HDR_CASE
        )

        logger.info("调用 LLM API 生成用例...")
        from tools.llm_client import call_llm

        # 后台模拟进度推送 30→88%（AI 生成期间）
        _done_flag = [False]
        async def _simulate_progress():
            pct = 30
            while not _done_flag[0] and pct < 88:
                await asyncio.sleep(6)
                pct = min(pct + 4, 88)
                if not _done_flag[0] and _p:
                    await _p(pct, f"AI 正在生成用例，请耐心等候... ({pct}%)")

        sim_task = asyncio.ensure_future(_simulate_progress())
        try:
            raw = await call_llm(system_prompt, prompt, max_tokens=16000, timeout_secs=360)
        finally:
            _done_flag[0] = True
            sim_task.cancel()

        raw = raw.strip()
        if "```json" in raw:
            raw = raw.split("```json", 1)[1].split("```", 1)[0].strip()
        elif "```" in raw:
            raw = raw.split("```", 1)[1].split("```", 1)[0].strip()

        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            logger.error("LLM 返回非法 JSON: {}\n原文(前500): {}", e, raw[:500])
            raise RuntimeError(
                f"AI 返回内容不是 JSON 格式，无法解析。\n"
                f"AI 实际返回（前200字）：{raw[:200]}"
            )

    # ------------------------------------------------------------------
    # 增量更新入口：文档变更后只重生成 changed/added 模块
    # ------------------------------------------------------------------
    async def incremental_update(
        self,
        task_name: str,
        old_cases_data: Dict[str, Any],
        new_doc_content: str,
        diff_result: Dict[str, Any],
        formats: Optional[List[str]] = None,
        progress_cb=None,
    ) -> Dict[str, Any]:
        """
        根据 diff_result 只对变更/新增模块重生成用例，未变更模块直接保留，
        删除模块用例打上 deprecated 标记后追加到末尾（审计追踪）。

        返回与 generate() 相同的结构，额外包含 diff_summary。
        """
        if formats is None:
            formats = ["md", "xmind"]

        async def _p(pct: int, stage: str):
            if progress_cb:
                try:
                    await progress_cb(pct, stage)
                except Exception as _e:
                    logger.debug(f"progress_cb 推送失败（忽略）: {_e}")

        changed_mods   = diff_result.get("changed", [])
        added_mods     = diff_result.get("added", [])
        removed_names  = diff_result.get("removed", [])
        unchanged_names = diff_result.get("unchanged", [])
        diff_summary   = diff_result.get("diff_summary", "需求文档已更新")

        # 旧用例按模块分布情况（方便排查）
        old_modules_list = (old_cases_data or {}).get("modules", [])
        logger.info(
            f"旧用例数据: 共 {len(old_modules_list)} 个模块, "
            f"各模块用例数: { {m.get('name','?'): len(m.get('cases',[])) for m in old_modules_list} }"
        )

        # 需要重生成的模块列表（added 仍然全量生成）
        total_changed = len(changed_mods)
        total_added   = len(added_mods)
        total_tasks   = max(total_changed + total_added, 1)

        await _p(10, f"共 {total_changed} 个变更模块（用例级合并）、{total_added} 个新增模块...")
        logger.info(
            f"增量更新: changed={len(changed_mods)} added={len(added_mods)} "
            f"removed={len(removed_names)} unchanged={len(unchanged_names)}"
        )

        # 旧用例按模块名建索引（用于 changed 模块的用例级合并）
        old_modules_index = {
            m.get("name", ""): m
            for m in (old_cases_data or {}).get("modules", [])
        }

        # ── 名字校正：若 AI Diff 返回的 changed 模块名在旧用例里找不到，
        # 做模糊匹配（包含关系），找到最接近的旧模块名替换 ─────────────────
        def _fuzzy_match(ai_name: str, real_names: List[str]) -> Optional[str]:
            """从真实模块名里找与 ai_name 最匹配的，返回 None 表示找不到"""
            ai_lower = ai_name.lower()
            # 精确匹配
            if ai_name in real_names:
                return ai_name
            # 包含匹配：旧名包含 AI 名的关键词，或 AI 名包含旧名的关键词
            for real in real_names:
                r_lower = real.lower()
                if ai_lower in r_lower or r_lower in ai_lower:
                    return real
            # 字符重叠率：超过 60% 的字符相同
            for real in real_names:
                common = sum(1 for c in ai_name if c in real)
                ratio  = common / max(len(ai_name), 1)
                if ratio >= 0.6:
                    return real
            return None

        real_names = list(old_modules_index.keys())
        corrected_changed = []
        for mod_info in changed_mods:
            ai_name = mod_info.get("module", "")
            if ai_name in old_modules_index:
                corrected_changed.append(mod_info)
            else:
                matched = _fuzzy_match(ai_name, real_names)
                if matched:
                    logger.info(f"模块名校正: AI返回「{ai_name}」→ 旧用例实际名「{matched}」")
                    corrected_changed.append({**mod_info, "module": matched})
                else:
                    # 找不到匹配则当作 added（新增模块），不丢弃
                    logger.warning(f"模块「{ai_name}」在旧用例中找不到匹配，当作新增模块处理")
                    added_mods = list(added_mods) + [mod_info]
        changed_mods = corrected_changed

        sem = asyncio.Semaphore(2)
        completed = [0]

        async def _progress_done(label: str):
            completed[0] += 1
            await _p(
                10 + int(completed[0] / total_tasks * 75),
                f"已完成 {completed[0]}/{total_tasks}：{label}",
            )

        # ── 变更模块：用例级合并（keep/deprecated/new） ──────────────────
        async def _merge_changed(i: int, mod_info: dict):
            async with sem:
                name    = mod_info["module"]
                summary = mod_info.get("summary", "")
                old_mod = old_modules_index.get(name, {})
                old_cases = old_mod.get("cases", [])
                logger.info(f"changed 模块「{name}」: 找到旧用例 {len(old_cases)} 条, 旧模块索引 keys={list(old_modules_index.keys())}")
                await _p(
                    10 + int(i / total_tasks * 75),
                    f"用例级合并 {i + 1}/{total_tasks}：{name}...",
                )
                result = await self._merge_module_cases(
                    module_name    = name,
                    old_cases      = old_cases,
                    new_doc_content= new_doc_content,
                    change_summary = summary,
                )
                await _progress_done(name)
                return name, old_cases, result

        # ── 新增模块：全量生成 ────────────────────────────────────────────
        async def _regen_added(i: int, mod_info: dict):
            async with sem:
                name     = mod_info["module"]
                features = [mod_info.get("summary", "")]
                idx      = total_changed + i
                await _p(
                    10 + int(idx / total_tasks * 75),
                    f"生成新增模块 {i + 1}/{total_added}：{name}...",
                )
                result = await self._call_llm_for_module(name, features, new_doc_content)
                await _progress_done(name)
                return result

        changed_results: List = []
        added_results:   List = []

        if changed_mods:
            changed_results = await asyncio.gather(
                *[_merge_changed(i, m) for i, m in enumerate(changed_mods)]
            )
        if added_mods:
            added_results = await asyncio.gather(
                *[_regen_added(i, m) for i, m in enumerate(added_mods)]
            )

        # ── 合并用例 ──────────────────────────────────────────────────
        await _p(87, "正在合并用例，统一编号...")
        merged = self._merge_cases(
            old_cases_data  = old_cases_data,
            changed_results = changed_results,   # [(name, old_cases, merge_result), ...]
            added_results   = added_results,     # [{name, cases}, ...]
            added_names     = [m["module"] for m in added_mods],
            unchanged_names = unchanged_names,
            removed_names   = removed_names,
            new_doc_content = new_doc_content,
        )

        # 增量更新后同样保证用例集自带一份冒烟集（旧数据没有时用新需求补一个）
        await _p(88, "正在检查冒烟测试模块...")
        merged = await self._append_smoke_module(merged, new_doc_content, task_name)

        # ── 保存文件 ──────────────────────────────────────────────────
        await _p(90, "保存文件...")
        ts = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
        result: Dict[str, Any] = {
            "task_name": task_name,
            "cases_data": merged,
            "files": {},
            "diff_summary": diff_summary,
            "doc_hash": self._compute_doc_hash(new_doc_content),
            "doc_content": new_doc_content[:40000],
        }

        if "md" in formats:
            md_path = await self._save_markdown(merged, task_name, ts)
            result["files"]["md"] = str(md_path)
        if "xmind" in formats:
            xmind_path = await self._save_xmind(merged, task_name, ts)
            result["files"]["xmind"] = str(xmind_path)

        await self._cleanup_old_files(ts)

        # 统计活跃用例数（不含 deprecated）
        active_count = sum(
            len([c for c in m.get("cases", []) if c.get("status") != "deprecated"])
            for m in merged.get("modules", [])
        )
        result["case_count"] = active_count
        await _p(100, f"增量更新完成！共 {active_count} 条有效用例")
        logger.info(f"增量更新完成: {task_name}，有效用例 {active_count} 条")
        return result

    # ------------------------------------------------------------------
    # 用例级别合并：changed 模块内精确找「失效用例」+「新增场景」
    # ------------------------------------------------------------------
    async def _merge_module_cases(
        self,
        module_name: str,
        old_cases: List[Dict],
        new_doc_content: str,
        change_summary: str = "",
    ) -> Dict[str, Any]:
        """
        策略：默认保留所有旧用例，只让 LLM 识别两件事：
        1. deprecated_ids：因变更导致「功能点已从新需求中删除」的旧用例 ID（少数）
        2. new_cases：新需求中出现的、旧用例未覆盖的新场景

        判断标准（严格）：
        - 只有当旧用例测试的功能点在新文档中「完全消失」时，才标 deprecated
        - 功能点仍然存在（即使逻辑有调整）→ 保留旧用例，由测试人员手动调整步骤
        - 不确定是否删除 → 保留（保守原则）
        """
        cases_summary = "\n".join(
            f"  {c.get('id','?')} | {c.get('name','')} | {c.get('test_method') or c.get('type','')} | {c.get('priority','')}"
            for c in old_cases[:30]
        )

        system_prompt = (
            "You are a senior QA engineer performing a conservative test case review. "
            "Your default is to KEEP existing test cases unless the feature they test "
            "has been COMPLETELY REMOVED from the new requirements. "
            "Output ONLY valid JSON. No markdown."
        )
        # 审查过程中识别出的「新增场景」也需按已启用技能的方法论设计
        system_prompt = self._inject_methodology(
            system_prompt, "case_generation", self._HDR_CASE
        )
        prompt = f"""需求模块「{module_name}」发生了变更，请对现有测试用例做保守式审查。

变更说明：{change_summary or '需求有局部更新'}

【新版需求文档】
---
{new_doc_content[:8000]}
---

【现有测试用例】（用例ID | 用例名称 | 测试方法 | 优先级）
{cases_summary}

## 审查原则（请严格遵守）

**废弃标准（必须同时满足以下两条才能废弃）**：
1. 该用例测试的功能点在新版需求文档中「完全不存在」——不是调整了，是彻底删掉了
2. 你能在新文档中明确找到"该功能已被移除"的依据

**保留原则（满足任意一条就应保留）**：
- 功能点仍然存在，只是需求描述有所调整 → 保留（测试人员手动更新步骤）
- 无法确定该功能是否被删除 → 保留
- 该用例测试的是边界值、异常流程、兼容性等通用场景 → 保留

**新增用例**：只针对新文档中出现的、旧用例完全没有覆盖的全新功能场景。

## 输出格式（只输出纯JSON）
{{
  "deprecated": ["TC002"],
  "new_cases": [
    {{
      "name": "新场景用例名称",
      "priority": "P1",
      "type": "功能测试",
      "test_method": "等价类划分",
      "preconditions": "前置条件",
      "steps": ["1. 操作步骤"],
      "expected": "预期结果"
    }}
  ],
  "reason": "一句话说明废弃了哪些用例及原因"
}}

注意：deprecated 列表应该很小（通常0-3条），如果你发现自己要废弃很多用例，请重新检查是否符合废弃标准。"""

        try:
            raw = await self._run_claude_subprocess(system_prompt, prompt, timeout_secs=90)
            result = json.loads(raw)
            deprecated = result.get("deprecated", [])
            new_cases  = result.get("new_cases", [])

            # 安全校验：deprecated 不能超过旧用例总数的 50%（超出说明 LLM 判断过激）
            max_deprecated = max(1, len(old_cases) // 2)
            if len(deprecated) > max_deprecated:
                logger.warning(
                    f"模块「{module_name}」废弃用例过多({len(deprecated)}/{len(old_cases)})，"
                    f"超过50%阈值，重置为空（全部保留）"
                )
                deprecated = []

            logger.info(
                f"模块「{module_name}」用例级合并: "
                f"keep={len(old_cases)-len(deprecated)} "
                f"deprecated={len(deprecated)} new={len(new_cases)} "
                f"reason={result.get('reason','')}"
            )
            return {
                "deprecated": deprecated,
                "new_cases":  new_cases,
            }
        except Exception as e:
            logger.warning(f"模块「{module_name}」用例级合并失败: {e}，全部保留旧用例")
            return {"deprecated": [], "new_cases": []}

    # ------------------------------------------------------------------
    # 用例合并：unchanged 保留 + changed/added 用新生成替换 + removed 打标记
    # ------------------------------------------------------------------
    def _merge_cases(
        self,
        old_cases_data: Dict[str, Any],
        changed_results: List,           # [(name, old_cases, {keep,deprecated,new_cases}), ...]
        added_results: List,             # [{name, cases}, ...]  全量新模块
        added_names: List[str],
        unchanged_names: List[str],
        removed_names: List[str],
        new_doc_content: str = "",
    ) -> Dict[str, Any]:
        """
        合并规则：
        1. unchanged 模块：直接保留旧用例
        2. changed 模块：旧用例按 keep/deprecated 分别处理 + 追加新用例
        3. added 模块：全量新用例
        4. removed 模块：旧用例全部标 deprecated
        5. 未分类旧模块：文本搜索二次判断 unchanged/removed

        编号规则：active 用例统一重编 TC001…；deprecated 用例追加在模块末尾，
        保留原始 id 前缀并加 (废弃) 后缀区分，不参与重编号。
        """
        old_modules: List[Dict] = (old_cases_data or {}).get("modules", [])
        old_index = {m.get("name", ""): m for m in old_modules}

        # ── 专项测试类型保护：性能/兼容性/安全等历史专项模块与冒烟集与需求文字无关，永远不废弃 ─
        # （新策略下不再生成性能/兼容/安全专项模块，但旧数据里的仍需保护不被误判删除）
        ALWAYS_KEEP_KEYWORDS = ("性能", "兼容", "安全", "压力", "负载", "可靠性", "稳定性", "冒烟")

        def _is_generic_test(name: str) -> bool:
            return any(kw in name for kw in ALWAYS_KEEP_KEYWORDS)

        # 把 removed 里的通用测试类型模块移回 unchanged
        protected: List[str] = []
        filtered_removed = []
        for name in removed_names:
            if _is_generic_test(name):
                protected.append(name)
            else:
                filtered_removed.append(name)
        if protected:
            logger.info(f"通用测试模块不随需求删除，强制保留: {protected}")
        removed_names = filtered_removed

        # ── 兜底：未分类旧模块用文本搜索二次判断 ──────────────────────────
        changed_names_set = {r[0] for r in changed_results}
        explicitly_classified = (
            changed_names_set | set(added_names) | set(removed_names) | set(unchanged_names)
            | set(protected)
        )
        implicit_unchanged: List[str] = []
        implicit_removed:   List[str] = []

        if new_doc_content:
            doc_text_lower = new_doc_content.lower()
            for name in old_index:
                if name in explicitly_classified:
                    continue
                # 通用测试类型：无论文本搜索结果如何，一律保留
                if _is_generic_test(name):
                    implicit_unchanged.append(name)
                    continue
                keyword = (name.replace("模块", "").replace("测试", "")
                           .replace("管理", "").replace("功能", "").strip())
                if bool(keyword) and keyword.lower() in doc_text_lower:
                    implicit_unchanged.append(name)
                else:
                    implicit_removed.append(name)
            if implicit_unchanged:
                logger.info(f"Diff 未分类 → 文本搜索确认保留: {implicit_unchanged}")
            if implicit_removed:
                logger.info(f"Diff 未分类 → 文本搜索确认废弃: {implicit_removed}")

        all_unchanged = list(unchanged_names) + implicit_unchanged + protected
        all_removed   = list(removed_names)   + implicit_removed

        result_modules: List[Dict] = []
        tc_counter = 1

        # 1. unchanged 模块：全部旧用例保留，重新编号
        for name in all_unchanged:
            old_mod = old_index.get(name)
            if not old_mod:
                continue
            active = []
            for c in old_mod.get("cases", []):
                c = dict(c)
                c["id"] = f"TC{tc_counter:03d}"
                c.pop("status", None)
                c.pop("is_new", None)
                c.pop("is_updated", None)
                tc_counter += 1
                active.append(c)
            if active:
                result_modules.append({"name": name, "cases": active})

        # 2. changed 模块：默认保留所有旧用例，只排除 deprecated，再追加新用例
        for (mod_name, old_cases, merge_result) in changed_results:
            if not merge_result:
                continue
            deprecated_ids = set(merge_result.get("deprecated", []))
            new_case_defs  = merge_result.get("new_cases", [])

            old_case_index = {c.get("id", ""): c for c in old_cases}

            active: List[Dict] = []
            dep:    List[Dict] = []

            # 所有旧用例：不在 deprecated_ids 里的全部保留
            for c in old_cases:
                cid = c.get("id", "")
                c = dict(c)
                if cid in deprecated_ids:
                    c["status"] = "deprecated"
                    dep.append(c)
                else:
                    c["id"] = f"TC{tc_counter:03d}"
                    c.pop("status", None)
                    c.pop("is_new", None)
                    c.pop("is_updated", None)
                    tc_counter += 1
                    active.append(c)

            # 新场景用例：标 is_new，追加到 active
            for nc in new_case_defs:
                nc = dict(nc)
                nc["id"] = f"TC{tc_counter:03d}"
                nc["is_new"] = True
                if "expected" in nc and "expected_results" not in nc:
                    nc["expected_results"] = nc.pop("expected")
                tc_counter += 1
                active.append(nc)

            all_cases = active + dep
            if all_cases:
                result_modules.append({"name": mod_name, "cases": all_cases})

        # 3. added 模块：全量新用例，标记 is_new
        for i, mod_result in enumerate(added_results):
            if not mod_result:
                continue
            name = added_names[i] if i < len(added_names) else mod_result.get("name", "")
            active = []
            for c in mod_result.get("cases", []):
                c = dict(c)
                c["id"] = f"TC{tc_counter:03d}"
                c["is_new"] = True
                tc_counter += 1
                active.append(c)
            if active:
                result_modules.append({"name": name, "cases": active})

        # 4. removed 模块：全部旧用例标 deprecated，追加到末尾
        for name in all_removed:
            old_mod = old_index.get(name)
            if not old_mod:
                continue
            dep_cases = []
            for c in old_mod.get("cases", []):
                c = dict(c)
                c["status"] = "deprecated"
                dep_cases.append(c)
            if dep_cases:
                result_modules.append({"name": f"{name}（已废弃）", "cases": dep_cases})

        title = (old_cases_data or {}).get("title", "测试用例集")
        return {"title": title, "modules": result_modules}

    # ------------------------------------------------------------------
    # 用例优化入口
    # ------------------------------------------------------------------
    async def optimize(
        self,
        task_name: str,
        cases_data: Dict[str, Any],
        formats: Optional[List[str]] = None,
        progress_cb=None,
    ) -> Dict[str, Any]:
        """
        分段覆盖度优化：逐模块分析盲区 + 补充缺失的冒烟测试模块（若没有）。
        性能/兼容/安全不再作为专项模块补充，它们属于各功能模块内部的维度。
        """
        if formats is None:
            formats = ["md", "xmind"]

        async def _p(pct: int, stage: str):
            if progress_cb:
                try:
                    await progress_cb(pct, stage)
                except Exception as _e:
                    logger.debug(f"progress_cb 推送失败（忽略）: {_e}")

        input_modules = cases_data.get("modules", [])
        existing_modules = input_modules
        total_existing = sum(len(m.get("cases", [])) for m in existing_modules)
        await _p(10, f"分析现有 {total_existing} 条用例，开始逐模块补充覆盖盲区...")

        # 性能/兼容/安全不再单独补模块；仅在当前用例集缺少冒烟模块时补一个
        existing_names = {m.get("name", "") for m in existing_modules}
        has_smoke = any("冒烟" in n for n in existing_names)
        extra_tasks = [] if has_smoke else ["smoke"]

        # 冒烟模块只要主流程，对它再做盲区补充只会制造冗余 P0，因此跳过
        opt_targets = [m for m in existing_modules if "冒烟" not in (m.get("name") or "")]

        # 模块数量过多时只取前 8 个（按模块用例数降序，优先覆盖大模块）
        MAX_MODULES = 8
        if len(opt_targets) > MAX_MODULES:
            sorted_modules = sorted(opt_targets, key=lambda m: len(m.get("cases", [])), reverse=True)
            skipped = len(opt_targets) - MAX_MODULES
            opt_targets = sorted_modules[:MAX_MODULES]
            logger.info(f"模块过多，跳过 {skipped} 个小模块，只优化前 {MAX_MODULES} 个")
        existing_modules = opt_targets
        # 未参与优化的模块（冒烟模块 + 超出 MAX_MODULES 的小模块）原样保留，不能丢用例
        _opt_names = {m.get("name") for m in existing_modules}
        passthrough = [m for m in input_modules if m.get("name") not in _opt_names]

        total_tasks = len(existing_modules) + len(extra_tasks)
        sem = asyncio.Semaphore(4)   # 提升并发：模块间互不依赖
        completed = [0]

        async def _progress_done(label: str):
            completed[0] += 1
            await _p(
                10 + int(completed[0] / total_tasks * 75),
                f"已完成 {completed[0]}/{total_tasks}：{label}",
            )

        async def _opt_module(i: int, module: dict):
            async with sem:
                name = module.get("name", f"模块{i+1}")
                await _p(
                    10 + int(i / total_tasks * 75),
                    f"补充模块 {i+1}/{len(existing_modules)}：{name} 的覆盖盲区...",
                )
                new_cases = await self._optimize_one_module(name, module.get("cases", []))
                await _progress_done(name)
                return (module, new_cases)

        async def _gen_missing(dim_type: str):
            async with sem:
                await _p(10, f"补充缺失的{self.SMOKE_MODULE_NAME}模块...")
                modules_info = [
                    {
                        "name": m.get("name", ""),
                        "features": [c.get("name", "") for c in (m.get("cases") or [])[:3]],
                    }
                    for m in existing_modules
                    if m.get("name") and "冒烟" not in (m.get("name") or "")
                ]
                # 优化场景不读需求原文，仅根据现有模块与功能点提炼主流程
                result = await self._call_llm_for_smoke("", task_name, modules_info)
                await _progress_done(self.SMOKE_MODULE_NAME)
                return result

        all_tasks = (
            [_opt_module(i, m) for i, m in enumerate(existing_modules)]
            + [_gen_missing(d) for d in extra_tasks]
        )
        all_results = await asyncio.gather(*all_tasks)

        opt_results    = all_results[:len(existing_modules)]
        extra_results  = all_results[len(existing_modules):]

        # 合并：原有用例 + 新增用例，重新按模块前缀编号
        def _mod_prefix(mod_name: str) -> str:
            _ABBR = {
                "登录": "LOGIN", "注册": "REG", "用户": "USER", "权限": "AUTH",
                "支付": "PAY", "订单": "ORDER", "购物车": "CART", "商品": "PROD",
                "搜索": "SRCH", "首页": "HOME", "名师": "TCHR", "课程": "COUR",
                "评论": "CMT", "消息": "MSG", "通知": "NOTF", "上传": "UPLD",
                "下载": "DWNL", "设置": "SET", "统计": "STAT", "报表": "RPT",
                "性能测试": "PERF", "兼容性测试": "COMPAT", "安全测试": "SEC",
                "冒烟测试": "SMOKE",
            }
            for key, abbr in _ABBR.items():
                if key in mod_name:
                    return abbr
            chars = [c for c in mod_name if c.strip()][:4]
            prefix = "".join(chars).upper()
            return prefix if prefix else "MOD"

        merged_modules = []
        for module, new_cases in opt_results:
            combined = list(module.get("cases", [])) + list(new_cases)
            prefix = _mod_prefix(module["name"])
            renamed = []
            for idx, c in enumerate(combined, 1):
                c = dict(c)
                c["id"] = f"{prefix}-{idx:03d}"
                renamed.append(c)
            merged_modules.append({"name": module["name"], "cases": renamed})

        for extra_mod in extra_results:
            if extra_mod and extra_mod.get("cases"):
                prefix = _mod_prefix(extra_mod["name"])
                renamed = []
                for idx, c in enumerate(extra_mod["cases"], 1):
                    c = dict(c)
                    c["id"] = f"{prefix}-{idx:03d}"
                    renamed.append(c)
                merged_modules.append({"name": extra_mod["name"], "cases": renamed})

        # 本次未做盲区补充的模块保持原用例与原编号
        for mod in passthrough:
            if mod.get("cases"):
                merged_modules.append({"name": mod["name"], "cases": list(mod["cases"])})

        optimized = {
            "title": cases_data.get("title", task_name),
            "modules": merged_modules,
        }

        await _p(90, "优化完成，正在保存文件...")
        ts = datetime.utcnow().strftime('%Y%m%d_%H%M%S')
        result: Dict[str, Any] = {"task_name": task_name, "cases_data": optimized, "files": {}}

        if "md" in formats:
            md_path = await self._save_markdown(optimized, task_name, ts)
            result["files"]["md"] = str(md_path)
        if "xmind" in formats:
            xmind_path = await self._save_xmind(optimized, task_name, ts)
            result["files"]["xmind"] = str(xmind_path)

        new_total = sum(len(m.get("cases", [])) for m in merged_modules)
        result["case_count"] = new_total
        await _p(100, f"优化完成！{total_existing} → {new_total} 条用例")
        logger.info(f"用例优化完成: {task_name}，{total_existing} → {new_total} 条")
        return result

    async def _optimize_one_module(
        self, module_name: str, existing_cases: list
    ) -> list:
        """分析单模块现有用例的覆盖盲区，补充缺失场景（单轮，控制耗时）。"""
        # 展示全部已有用例（最多 40 条），让 LLM 充分了解已有覆盖
        case_summary = "\n".join(
            f"  [{c.get('id','')}] {c.get('name','')} "
            f"| {c.get('test_method') or c.get('type','')} "
            f"| {c.get('priority','')}"
            for c in existing_cases[:40]
        )
        system_prompt = (
            "You are a QA coverage expert. Given existing test cases for one module, "
            "identify coverage gaps and output ONLY NEW test cases to add. "
            "Never repeat or copy existing cases. Output ONLY valid JSON."
        )
        # 覆盖度优化本质是「继续设计用例」，同样必须应用已启用技能的方法论
        system_prompt = self._inject_methodology(
            system_prompt, "case_generation", self._HDR_CASE
        )

        prompt = f"""深度分析「{module_name}」模块现有用例的覆盖盲区，补充缺失场景（3-6条新用例）。

已有用例（{len(existing_cases)}条）：
{case_summary}

请逐项检查以下维度，找出还没有被覆盖的场景：
1. **等价类/边界值**：无效输入、空值、超长字符串、最大/最小值是否覆盖？
2. **异常分支**：操作失败、接口报错、数据缺失是否有对应用例？
3. **权限/状态**：不同角色、状态流转（如未登录/已登录）是否区分？
4. **数据完整性**：特殊字符（`<>'"&`）、重复提交、并发操作是否验证？
5. **UI交互**：分页、排序、筛选、搜索等交互操作是否覆盖？
6. **性能/兼容/安全轻量校验**（仅在本模块确实相干时补 1-2 条）：大数据量列表加载与翻页、
   常见浏览器/分辨率下布局与可用性、输入注入与越权。这些用例仍归本模块，
   type 保持「功能测试」，在 test_method 里写明维度即可。

不要为了补充盲区而新建「性能测试」「兼容性测试」「安全测试」这类专项模块。

只在真正发现盲区时才补充，已覆盖充分则返回空列表（最多6条）。
每条新用例必须带 case_type 字段，取值严格为：正向 / 异常 / 边界 / 规则 / 回归。
补盲应优先补齐缺失的 异常/边界/规则 场景，而不是再来一批正向。

只输出纯JSON：
{{
  "new_cases": [
    {{
      "id": "NEW001",
      "name": "用例名称（格式：功能点-测试维度-具体场景）",
      "priority": "P1",
      "type": "功能测试",
      "case_type": "边界",
      "test_method": "等价类划分",
      "preconditions": "前置条件",
      "steps": ["1. 具体操作（含测试数据）", "2. 操作"],
      "expected": "预期结果（可量化验证）"
    }}
  ]
}}"""

        try:
            data = await self._call_llm_json_retry(
                system_prompt, prompt, timeout_secs=60,
                what=f"模块「{module_name}」补盲",
            )
            new_cases = data.get("new_cases", [])
            logger.info(f"模块「{module_name}」优化: 新增 {len(new_cases)} 条")
            return new_cases
        except Exception as e:
            # 补盲只在已有用例上做增量，重试后仍失败则放弃本模块补充（不丢已有用例），
            # 但记 ERROR 让“没补上”可见，不再静默 warning。
            logger.error(
                f"模块「{module_name}」优化失败（重试后仍失败，跳过本模块补盲）: {type(e).__name__}: {e}"
            )
            return []

    # ------------------------------------------------------------------
    # 全文分段索引：覆盖任意长度文档，供精准上下文定位使用
    # ------------------------------------------------------------------
    def _build_segment_index(self, doc_text: str, doc_hash: str = "") -> list:
        """将文档切为覆盖全文的滑动窗口段落列表。

        每段 _SEGMENT_SIZE 字，相邻段重叠 _SEGMENT_OVERLAP 字，避免功能描述
        被切割到两段边界而两边都只看到半截。结果以 doc_hash 为 key 缓存。

        返回：[{"seg_id": 0, "start": 0, "end": 22000, "text": "..."}, ...]
        """
        if doc_hash and doc_hash in self._segment_cache:
            return self._segment_cache[doc_hash]

        size    = self._SEGMENT_SIZE
        overlap = self._SEGMENT_OVERLAP
        step    = size - overlap
        total   = len(doc_text)
        segments = []
        i = 0
        while i < total:
            end = min(i + size, total)
            segments.append({
                "seg_id": len(segments),
                "start":  i,
                "end":    end,
                "text":   doc_text[i:end],
            })
            if end >= total:
                break
            i += step

        logger.info(f"文档分段索引构建完成: {total} 字 → {len(segments)} 段 "
                    f"（每段 {size} 字，重叠 {overlap} 字）")
        if doc_hash:
            self._segment_cache[doc_hash] = segments
        return segments

    def _locate_module_context(
        self,
        module_name: str,
        features: list,
        segments: list,
        anchor_keywords: Optional[List[str]] = None,
        window: int = 8000,
    ) -> str:
        """在分段索引中定位模块专属需求段落，返回 window 字的上下文字符串。

        打分规则：
        - 模块名命中次数 × 3（最高权重）
        - anchor_keywords 命中次数 × 2
        - features 关键词命中次数 × 1

        命中后从首次命中位置向前后各延伸 window/2 字，保证关键内容居中。
        若全段无命中，回退为文档第一段前 window 字（保底）。
        """
        if not segments:
            return ""

        # 组装关键词列表，过短的词（1字）排除以降低噪音
        kw_weighted: List[tuple] = []
        if module_name and len(module_name) >= 2:
            kw_weighted.append((module_name, 3))
        for kw in (anchor_keywords or []):
            if len(kw) >= 2:
                kw_weighted.append((kw, 2))
        for feat in (features or [])[:6]:
            if len(feat) >= 2:
                kw_weighted.append((feat, 1))

        if not kw_weighted:
            return segments[0]["text"][:window]

        # 对每段打分
        scored = []
        for seg in segments:
            text = seg["text"]
            score = sum(text.count(kw) * w for kw, w in kw_weighted)
            if score > 0:
                scored.append((score, seg))

        if not scored:
            logger.debug(f"模块「{module_name}」在文档中无关键词命中，使用文档开头")
            return segments[0]["text"][:window]

        # 得分最高的段；若相邻段也有命中，合并以扩大上下文
        scored.sort(key=lambda x: x[0], reverse=True)
        best = scored[0][1]
        best_text = best["text"]

        # 尝试与得分第2高的相邻段合并（提供更多上下文）
        if len(scored) > 1:
            second = scored[1][1]
            if abs(second["seg_id"] - best["seg_id"]) == 1:
                if second["seg_id"] < best["seg_id"]:
                    best_text = second["text"] + best_text
                else:
                    best_text = best_text + second["text"]

        # 在合并文本中找第一个关键词的位置，以此为中心截取 window 字
        first_hit = len(best_text)
        for kw, _ in kw_weighted:
            pos = best_text.find(kw)
            if pos != -1:
                first_hit = min(first_hit, pos)

        half  = window // 2
        start = max(0, first_hit - half)
        end   = min(len(best_text), start + window)
        result = best_text[start:end]
        logger.debug(f"模块「{module_name}」精准定位: 段{best['seg_id']} "
                     f"score={scored[0][0]} context={len(result)}字")
        return result

    # ------------------------------------------------------------------
    # 保存 Markdown
    # ------------------------------------------------------------------
    async def _save_markdown(
        self, cases_data: Dict, task_name: str, ts: str
    ) -> Path:
        title = cases_data.get("title", task_name)
        modules = cases_data.get("modules", [])
        requirements = cases_data.get("requirements") or []
        all_cases = [c for m in modules for c in m.get("cases", [])]
        total = len(all_cases)
        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")

        # 测试点模式：输出精简大纲（模块 → 一句话测试点），不复用例的字段表格
        if (cases_data.get("gen_mode") or "") == "points":
            return await self._save_markdown_points(
                cases_data, title, modules, requirements, task_name, ts, now
            )

        # 优先级 / 场景类型分布统计（case_type 缺省按「正向」）
        prio_count: Dict[str, int] = {}
        scene_count: Dict[str, int] = {}
        for c in all_cases:
            p = c.get("priority", "P1") or "P1"
            prio_count[p] = prio_count.get(p, 0) + 1
            sc = (c.get("case_type") or "正向").strip() or "正向"
            scene_count[sc] = scene_count.get(sc, 0) + 1

        lines = [
            f"# {title}",
            "",
            f"> 生成时间：{now}　　任务：{task_name}",
            "",
        ]
        # 范围限定生成时在顶部显著标注，避免读者误把「只覆盖几个模块」当成大面积遗漏
        _scope = (cases_data.get("scope_instruction") or "").strip()
        if _scope:
            lines += [
                "> ⚠️ 本次为**指定测试范围**生成，仅覆盖下述范围内的需求点，"
                "其余模块与用例被有意排除，非遗漏：",
                ">",
                f"> {len(modules)} 个范围内模块 ｜ 指令：{_scope}",
                "",
            ]
        lines += [
            "## 概览",
            "",
            "| 指标 | 数值 |",
            "|------|------|",
            f"| 模块数 | {len(modules)} |",
            f"| 用例总数 | {total} |",
            "",
        ]

        # 需求点清单表（需求点驱动时输出，方便回溯用例与需求的对应）
        if requirements:
            lines += ["## 需求点清单", "", "| 需求ID | 需求摘要 | 优先级 |", "|------|------|------|"]
            for r in requirements:
                rid = (r.get("id") or "").strip() or "-"
                rtitle = (r.get("title") or (r.get("description") or "")[:40] or "").strip() or "-"
                rpri = (r.get("priority") or "").strip() or "-"
                lines.append(f"| {rid} | {rtitle} | {rpri} |")
            lines.append("")

        # 用例统计表
        lines += ["## 用例统计", "", "| 统计项 | 数量 |", "|------|------|"]
        lines.append(f"| 用例总数 | {total} |")
        for p in ("P0", "P1", "P2"):
            if prio_count.get(p):
                lines.append(f"| 优先级 {p} | {prio_count[p]} |")
        for sc in ("正向", "异常", "边界", "规则", "回归"):
            if scene_count.get(sc):
                lines.append(f"| 场景类型 {sc} | {scene_count[sc]} |")
        lines.append("")

        # 未纳入解析的文件清单（需求文件夹里被跳过的文档/图片，附原因）
        skipped_files = cases_data.get("skipped_files") or []
        if skipped_files:
            lines += [
                "## 未纳入解析的文件",
                "",
                f"> 需求来源中有 {len(skipped_files)} 个文件未参与本次解析（如不可提取文本的格式、"
                "超出大小/数量上限等），列出以便确认是否有需求遗漏。",
                "",
                "| 类型 | 文件 | 原因 |",
                "|------|------|------|",
            ]
            for s in skipped_files:
                lines.append(
                    f"| {s.get('kind','')} | {s.get('path','') or '-'} | {s.get('reason','') or '-'} |"
                )
            lines.append("")

        for mod in modules:
            mod_name = mod.get("name", "未知模块")
            cases = mod.get("cases", [])
            lines += [f"## {mod_name}", "", f"共 {len(cases)} 个用例", ""]

            for case in cases:
                cid = case.get("id", "")
                name = case.get("name", "")
                priority = case.get("priority", "P1")
                ctype = case.get("type", "功能测试")
                case_type = (case.get("case_type") or "正向").strip() or "正向"
                method = case.get("test_method", "")
                pre = case.get("preconditions", "无")
                steps = case.get("steps", [])
                expected = case.get("expected", "")

                lines += [
                    f"### {cid} {name}",
                    "",
                    f"| 字段 | 内容 |",
                    f"|------|------|",
                    f"| 优先级 | {priority} |",
                    f"| 测试类型 | {ctype} |",
                    f"| 场景类型 | {case_type} |",
                ]
                if method:
                    lines.append(f"| 测试方法 | {method} |")
                lines += [
                    f"| 前置条件 | {pre} |",
                    "",
                    "**测试步骤：**",
                    "",
                ]
                for i, step in enumerate(steps, 1):
                    # 去掉 AI 返回步骤文本中已有的 "1. " "2. " 前缀，避免双重编号
                    import re as _re_step
                    step_text = _re_step.sub(r'^\d+\.\s*', '', str(step))
                    lines.append(f"{i}. {step_text}")
                lines += ["", f"**预期结果：** {expected}", "", "---", ""]

        md_path = self.output_dir / f"cases_{ts}.md"
        md_path.write_text("\n".join(lines), encoding="utf-8")
        return md_path

    # ------------------------------------------------------------------
    # 保存 XMind
    # ------------------------------------------------------------------
    async def _save_xmind(
        self, cases_data: Dict, task_name: str, ts: str
    ) -> Path:
        title = cases_data.get("title", task_name)
        modules = cases_data.get("modules", [])
        now_ts = str(int(time.time() * 1000))

        # 思维导图布局：模块自动左右分布，纵向高度减半；分支纵向堆叠而非横铺
        map_structure = "org.xmind.ui.map.unbalanced"

        def topic(label: str, children_xml: str = "", markers=(), labels=(),
                  structure: str = "") -> str:
            inner = (
                f"<children><topics type=\"attached\">{children_xml}</topics></children>"
                if children_xml else ""
            )
            # marker-refs / labels 跟在 children 后，符合 XMind content schema 顺序
            if markers:
                inner += "<marker-refs>" + "".join(
                    f'<marker-ref marker-id="{m}"/>' for m in markers) + "</marker-refs>"
            if labels:
                inner += "<labels>" + "".join(
                    f"<label>{_xml_escape(x)}</label>" for x in labels) + "</labels>"
            attr = f' structure-class="{structure}"' if structure else ""
            return (
                f'<topic id="{_uid()}" timestamp="{now_ts}"{attr}>'
                f"<title>{_xml_escape(label)}</title>"
                f"{inner}</topic>"
            )

        # 测试点模式：脑图为 模块 → 每个测试点一条叶子（[场景] 文本），不再展开步骤链
        if (cases_data.get("gen_mode") or "") == "points":
            mod_topics = ""
            for mod in modules:
                pt_topics = ""
                for p in mod.get("points", []):
                    text = (p.get("text") or "").strip()
                    if not text:
                        continue
                    pid = (p.get("id") or "").strip()
                    kids = p.get("children") or []
                    if kids:
                        # 大点作分支节点、小点作叶子（带场景标签）
                        kid_xml = ""
                        for c in kids:
                            ct = (c.get("text") or "").strip()
                            if not ct:
                                continue
                            cs = (c.get("scene") or "正向").strip()
                            cid = (c.get("id") or "").strip()
                            kid_xml += topic(f"[{cs}] {cid} {ct}".strip(), labels=[cs])
                        pt_topics += topic(f"{pid} {text}".strip(), kid_xml)
                    else:
                        scene = (p.get("scene") or "正向").strip()
                        pt_topics += topic(f"[{scene}] {pid} {text}".strip())
                mod_topics += topic(mod.get("name", "模块"), pt_topics)
            root = topic(title, mod_topics, structure=map_structure)
            return await self._write_xmind(root, now_ts, ts)

        # 用例节点纵向分支：前置条件 / 步骤(组) / 预期结果 三个兄弟分支，步骤组下挂
        # 编号子节点、可在 XMind 里整组折叠。旧的「单链横铺」让每条用例在默认布局下
        # 拉成一条水平行、观感如平铺表格，故改回分支树并配思维导图布局。
        # 优先级用图标 marker、场景/测试方法用 label 小标签承载，不再占节点层或标题后缀。
        import re as _re_step
        _pri_marker = {"P0": "priority-1", "P1": "priority-2",
                       "P2": "priority-3", "P3": "priority-4"}
        mod_topics = ""
        for mod in modules:
            case_topics = ""
            for case in mod.get("cases", []):
                cid = case.get("id", "")
                name = case.get("name", "")
                priority = case.get("priority", "P1")
                method = (case.get("test_method") or "").strip()
                case_type = (case.get("case_type") or "正向").strip() or "正向"
                pre = (case.get("preconditions") or "").strip()
                steps = case.get("steps", []) or []
                expected = (case.get("expected") or "").strip()

                case_title = f"[{priority}] {cid} {name}"
                labels = [x for x in (case_type, method) if x]
                markers = [_pri_marker[priority]] if priority in _pri_marker else []

                # 前置条件为空或「无」、预期结果为空时不占分支，免得树上挂空节点
                branches = ""
                if pre and pre != "无":
                    branches += topic(f"前置条件：{pre}")
                if steps:
                    step_xml = ""
                    for i, s in enumerate(steps, 1):
                        # 剥掉步骤文本自带的序号，避免「1. 1. xxx」双重编号
                        # 正则替换提到 f-string 外：表达式内含反斜杠在 Python 3.12 以下会 SyntaxError
                        step_text = _re_step.sub(r'^\d+\.\s*', '', str(s).strip())
                        step_xml += topic(f"{i}. {step_text}")
                    branches += topic("步骤", step_xml)
                if expected:
                    branches += topic(f"预期结果：{expected}")
                case_topics += topic(case_title, branches, markers=markers, labels=labels)

            mod_topics += topic(mod.get("name", "模块"), case_topics)

        root = topic(title, mod_topics, structure=map_structure)
        return await self._write_xmind(root, now_ts, ts)

    async def _write_xmind(self, root: str, now_ts: str, ts: str) -> Path:
        """把已构造好的根 topic 序列化为 XMind 包（content.xml + manifest）并落盘。"""
        content_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
            '<xmap-content xmlns="urn:xmind:xmap:xmlns:content:2.0" '
            'xmlns:fo="http://www.w3.org/1999/XSL/Format" '
            'xmlns:svg="http://www.w3.org/2000/svg" '
            'xmlns:xhtml="http://www.w3.org/1999/xhtml" '
            'xmlns:xlink="http://www.w3.org/1999/xlink" version="2.0">\n'
            f'  <sheet id="{_uid()}" timestamp="{now_ts}">\n'
            f"    {root}\n"
            f"    <title>Sheet 1</title>\n"
            "  </sheet>\n"
            "</xmap-content>"
        )
        manifest_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
            '<manifest xmlns="urn:xmind:xmap:xmlns:manifest:1.0">\n'
            '  <file-entry full-path="content.xml" media-type="text/xml"/>\n'
            '  <file-entry full-path="META-INF/" media-type=""/>\n'
            '  <file-entry full-path="META-INF/manifest.xml" media-type="text/xml"/>\n'
            "</manifest>"
        )
        xmind_path = self.output_dir / f"cases_{ts}.xmind"
        with zipfile.ZipFile(xmind_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("content.xml", content_xml)
            zf.writestr("META-INF/manifest.xml", manifest_xml)
        return xmind_path

    async def _save_markdown_points(
        self, cases_data: Dict, title: str, modules: list,
        requirements: list, task_name: str, ts: str, now: str,
    ) -> Path:
        """测试点模式的 Markdown：模块 → 一句话测试点（带场景标签）的精简大纲。"""
        all_pts = [p for m in modules for p in m.get("points", [])]
        # 计数口径：有小点按小点计；历史扁平数据大点自身计 1
        total = sum(self._point_leaf_count(m.get("points", [])) for m in modules)
        scene_count: Dict[str, int] = {}
        for p in all_pts:
            for c in (p.get("children") or [p]):
                sc = (c.get("scene") or "正向").strip() or "正向"
                scene_count[sc] = scene_count.get(sc, 0) + 1

        lines = [
            f"# {title}",
            "",
            f"> 生成时间：{now}　　任务：{task_name}",
            "",
            "> 本清单为**测试点**（易读简述），只列出要验证什么，不含详细步骤与预期结果；"
            "需要完整用例请改用「测试用例」生成模式。",
            "",
        ]
        _scope = (cases_data.get("scope_instruction") or "").strip()
        if _scope:
            lines += [
                "> ⚠️ 本次为**指定测试范围**生成，仅覆盖下述范围内的需求点，"
                "其余模块与测试点被有意排除，非遗漏：",
                ">",
                f"> {len(modules)} 个范围内模块 ｜ 指令：{_scope}",
                "",
            ]
        lines += [
            "## 概览",
            "",
            "| 指标 | 数值 |",
            "|------|------|",
            f"| 模块数 | {len(modules)} |",
            f"| 大点数 | {len(all_pts)} |",
            f"| 测试点总数 | {total} |",
            "",
        ]
        if requirements:
            lines += ["## 需求点清单", "", "| 需求ID | 需求摘要 | 优先级 |", "|------|------|------|"]
            for r in requirements:
                rid = (r.get("id") or "").strip() or "-"
                rtitle = (r.get("title") or (r.get("description") or "")[:40] or "").strip() or "-"
                rpri = (r.get("priority") or "").strip() or "-"
                lines.append(f"| {rid} | {rtitle} | {rpri} |")
            lines.append("")

        lines += ["## 测试点统计", "", "| 统计项 | 数量 |", "|------|------|"]
        lines.append(f"| 测试点总数 | {total} |")
        for sc in ("正向", "异常", "边界", "规则", "回归"):
            if scene_count.get(sc):
                lines.append(f"| 场景 {sc} | {scene_count[sc]} |")
        lines.append("")

        skipped_files = cases_data.get("skipped_files") or []
        if skipped_files:
            lines += [
                "## 未纳入解析的文件", "",
                f"> 需求来源中有 {len(skipped_files)} 个文件未参与本次解析。", "",
                "| 类型 | 文件 | 原因 |", "|------|------|------|",
            ]
            for s in skipped_files:
                lines.append(
                    f"| {s.get('kind','')} | {s.get('path','') or '-'} | {s.get('reason','') or '-'} |"
                )
            lines.append("")

        for mod in modules:
            pts = mod.get("points", [])
            lines += [
                f"## {mod.get('name', '未知模块')}", "",
                f"共 {len(pts)} 个大点 / {self._point_leaf_count(pts)} 个测试点", "",
            ]
            for p in pts:
                text = (p.get("text") or "").strip()
                if not text:
                    continue
                pid = (p.get("id") or "").strip()
                head = f"{pid} " if pid else ""
                kids = p.get("children") or []
                if kids:
                    lines.append(f"- **{head}{text}**")
                    for c in kids:
                        ct = (c.get("text") or "").strip()
                        if not ct:
                            continue
                        cs = (c.get("scene") or "正向").strip()
                        cid = (c.get("id") or "").strip()
                        chead = f"{cid} " if cid else ""
                        lines.append(f"  - **[{cs}]** {chead}{ct}")
                else:
                    scene = (p.get("scene") or "正向").strip()
                    lines.append(f"- **[{scene}]** {head}{text}")
            lines.append("")

        md_path = self.output_dir / f"cases_{ts}.md"
        md_path.write_text("\n".join(lines), encoding="utf-8")
        return md_path


ai_case_generator = AICaseGenerator()
