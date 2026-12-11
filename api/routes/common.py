"""
共享路由 — 文档上传与解析 / 指令 / 技能管理 / 大模型配置
（原 WebUI 自动化模块移除后，这些端点供 AI 用例生成、技能管理、大模型配置等页面复用）
"""
import os
import re
import uuid
import shutil
from pathlib import Path
from typing import List

from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Depends
from loguru import logger

from api.schemas import (
    CommandRequest, CommandResponse,
    LLMConfigRequest, LLMTestRequest,
    DocumentFromPathRequest,
)
from tools.database import get_db, User
from agent.core import uitest_agent
from tools.config import settings
from tools.document_parser import document_parser
from api.auth import get_current_user

router = APIRouter()

# 需求文档扩展名与解析器保持单一来源（document_parser.SUPPORTED），
# 避免上传接口与解析器各持一份清单导致 js 等格式被误判为“不支持”而跳过
_ALLOWED_DOC_EXTS = document_parser.SUPPORTED

# 需求图片（原型图 / 界面截图 / 流程图）扩展名与解析器保持单一来源
_ALLOWED_IMAGE_EXTS = document_parser.SUPPORTED_IMAGE_EXTS

# 一个需求文件夹上传的总量上限（单文件上限沿用 MAX_UPLOAD_SIZE）
_MAX_BATCH_BYTES = 200 * 1024 * 1024
_BATCH_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,40}$")


def _safe_rel_path(rel: str, fallback: str) -> str:
    """把浏览器给的 webkitRelativePath 归一化为安全的相对路径。

    去掉盘符、前导 / 与 .. 片段，防止路径穿越写到 uploads 之外。
    """
    rel = (rel or "").replace("\\", "/").strip()
    segs = [s for s in rel.split("/") if s and s not in (".", "..")]
    return "/".join(segs) or fallback


# ── 文档上传 / 解析 ───────────────────────────────────────────────────────────

@router.post("/upload/document")
async def upload_document(file: UploadFile = File(...)):
    import hashlib
    original_name = file.filename or ""
    ext = Path(original_name).suffix.lower()
    if ext not in _ALLOWED_DOC_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件格式 '{ext}'，支持：PDF / Word / Excel / PPTX / Markdown / TXT / CSV / HTML / JSON",
        )
    raw = await file.read()
    if len(raw) > settings.MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=400, detail="文件过大，请上传 20MB 以内的文件")
    file_hash = hashlib.sha256(raw).hexdigest()[:16]
    upload_dir = Path(settings.UPLOAD_DIR) / "documents"
    upload_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{file_hash}{ext}"
    file_path = upload_dir / filename
    if not file_path.exists():
        file_path.write_bytes(raw)
    return {"path": str(file_path), "filename": filename}


@router.post("/upload/documents")
async def upload_documents(
    files: List[UploadFile] = File(...),
    rel_paths: List[str] = Form(default=[]),
    batch_id: str = Form(default=""),
    current_user: User = Depends(get_current_user),
):
    """上传需求文件夹或需求图片：前端把文件逐个带上相对路径一次提交。

    文档按原相对路径落在 uploads/documents/{batch_id}/…，图片统一落在同批次的
    images/ 子目录（与本机需求文件夹的结构一致，便于递归收集）；不可解析的
    文件只记录跳过原因不报错，仅当文档与图片都没有时返回 400。
    返回的 path 是批次目录，document_parser 会递归合并解析，image_paths 可直接
    作为生成请求的 image_paths 提交。
    """
    if not files:
        raise HTTPException(status_code=400, detail="未收到任何文件")
    if len(files) > document_parser.MAX_DIR_FILES:
        raise HTTPException(
            status_code=400,
            detail=f"文件夹内文件过多（{len(files)} 个），上限 {document_parser.MAX_DIR_FILES} 个",
        )

    batch = batch_id if _BATCH_ID_RE.match(batch_id or "") else uuid.uuid4().hex[:12]
    root = (Path(settings.UPLOAD_DIR) / "documents" / batch).resolve()
    root.mkdir(parents=True, exist_ok=True)

    saved, images, skipped, total = [], [], [], 0
    used_names = set()
    for i, file in enumerate(files):
        original_name = file.filename or ""
        ext = Path(original_name).suffix.lower()
        is_image = ext in _ALLOWED_IMAGE_EXTS
        rel = _safe_rel_path(rel_paths[i] if i < len(rel_paths) else "", original_name)
        if ext not in _ALLOWED_DOC_EXTS and not is_image:
            skipped.append({"path": rel, "reason": f"不支持的格式 {ext or '(无扩展名)'}"})
            continue
        raw = await file.read()
        if not raw:
            skipped.append({"path": rel, "reason": "空文件"})
            continue
        # 图片走视觉模型解读，单张限制比文档更严（base64 后请求体会膨胀）
        size_limit = (document_parser.MAX_IMAGE_BYTES if is_image
                      else settings.MAX_UPLOAD_SIZE)
        if len(raw) > size_limit:
            skipped.append({
                "path": rel,
                "reason": f"图片超过 {size_limit // 1024 // 1024}MB" if is_image
                        else "单文件超过 20MB",
            })
            continue
        if total + len(raw) > _MAX_BATCH_BYTES:
            skipped.append({"path": rel, "reason": "本次提交总量超出上限"})
            continue
        # 图片统一摆到 images/ 子目录，与本机需求文件夹内的图片结构保持一致
        rel_out = f"images/{Path(rel).name}" if is_image else rel
        if rel_out in used_names:
            # 不同子目录内的同名文件落到同一相对路径会被静默覆盖，自动加序号
            p_rel = Path(rel_out)
            seq = 2
            while str(p_rel.with_name(f"{p_rel.stem}-{seq}{p_rel.suffix}")) in used_names:
                seq += 1
            rel_out = str(p_rel.with_name(f"{p_rel.stem}-{seq}{p_rel.suffix}"))
        used_names.add(rel_out)
        target = (root / rel_out).resolve()
        if not str(target).startswith(str(root)):
            skipped.append({"path": rel, "reason": "非法路径"})
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        total += len(raw)
        item = {"path": rel_out, "abs_path": str(target), "size": len(raw)}
        (images if is_image else saved).append(item)

    if not saved and not images:
        shutil.rmtree(root, ignore_errors=True)
        detail = "没有可解析的需求文档或图片"
        if skipped:
            detail += "：" + "；".join(f"{s['path']}({s['reason']})" for s in skipped[:5])
        raise HTTPException(status_code=400, detail=detail)

    logger.info(
        f"用户 {current_user.username} 上传需求资料 batch={batch}："
        f"{len(saved)} 个文档、{len(images)} 张图片，跳过 {len(skipped)} 个，共 {total // 1024}KB"
    )
    return {"path": str(root), "batch_id": batch, "is_dir": True,
            "files": saved, "images": images,
            "image_paths": [it["abs_path"] for it in images],
            "skipped": skipped, "bytes": total}


@router.post("/upload/document-from-path")
async def import_document_from_path(
    request: DocumentFromPathRequest,
    current_user: User = Depends(get_current_user),
):
    """直接引用本机需求文件夹 / 文档（服务与文档同机的本地部署场景）。

    不做复制、不读内容，只校验可读性与可解析性并回报文件清单；原始目录
    永不删除（生成链路的临时清理只对 uploads 下的批次目录生效）。
    本端点按用户选择允许任意本地路径，因此必须登录，并把访问者写进日志便于审计。
    """
    raw = (request.path or "").strip().strip('"').strip("'")
    if not raw:
        raise HTTPException(status_code=400, detail="请填写需求文件夹或文档路径")
    p = Path(raw)
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"路径不存在: {raw}")
    if not os.access(p, os.R_OK):
        raise HTTPException(status_code=403, detail=f"没有读取权限: {raw}")

    if p.is_dir():
        picked, picked_images, skipped = document_parser.collect_directory_files(str(p))
        if not picked and not picked_images:
            raise HTTPException(
                status_code=400,
                detail=f"该文件夹内没有可解析的需求文档或图片（已跳过 {len(skipped)} 个文件）",
            )
        logger.info(
            f"用户 {current_user.username} 以本地路径导入需求文件夹: {p} → "
            f"{len(picked)} 个文档、{len(picked_images)} 张图片，跳过 {len(skipped)} 个"
        )
        return {
            "path": str(p), "is_dir": True, "local": True,
            "files": [{"path": f.relative_to(p).as_posix(), "size": f.stat().st_size}
                      for f in picked],
            "image_paths": [str(f) for f in picked_images],
            "skipped": skipped,
        }

    ext = p.suffix.lower()
    size = p.stat().st_size
    if ext in _ALLOWED_IMAGE_EXTS:
        # 本机单张图片（原型图/截图）：不作为文档解析，而是走视觉解读通道
        if size > document_parser.MAX_IMAGE_BYTES:
            raise HTTPException(
                status_code=400,
                detail=f"图片过大，请选用 {document_parser.MAX_IMAGE_BYTES // 1024 // 1024}MB 以内的图片",
            )
        logger.info(f"用户 {current_user.username} 以本地路径导入需求图片: {p}")
        return {"path": str(p), "is_dir": False, "local": True, "is_image": True,
                "files": [], "image_paths": [str(p)], "skipped": []}
    if ext not in _ALLOWED_DOC_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件格式 '{ext}'，支持：PDF / Word / Excel / PPTX / Markdown / TXT / CSV / HTML / JSON"
                   "，图片支持 PNG / JPG / GIF / WEBP / BMP",
        )
    if size > settings.MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=400, detail="文件过大，请选用 20MB 以内的文件")
    logger.info(f"用户 {current_user.username} 以本地路径导入需求文档: {p}")
    return {"path": str(p), "is_dir": False, "local": True,
            "files": [{"path": p.name, "size": size}], "image_paths": [], "skipped": []}


@router.post("/parse/document")
async def parse_document(
    document_path: str,
    current_user: User = Depends(get_current_user),
):
    from pathlib import Path as _Path
    safe_root = _Path(settings.UPLOAD_DIR).resolve()
    target = (_Path(document_path) if _Path(document_path).is_absolute()
              else safe_root / document_path).resolve()
    if not str(target).startswith(str(safe_root)):
        # uploads 之外的路径：允许解析本机的需求文件夹 / 文档（本地部署场景），
        # 前提是该用户已通过登录校验，此处记录访问轨迹便于审计。
        if not target.exists():
            raise HTTPException(status_code=404, detail="路径不存在")
        logger.info(f"用户 {current_user.username} 解析 uploads 之外的本地需求路径: {target}")
    try:
        document_data = await uitest_agent.parse_document(document_path)
        return document_data
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="文档解析失败，请检查文件格式或路径")


# ── Agent 指令 / 状态 ─────────────────────────────────────────────────────────

@router.post("/command", response_model=CommandResponse)
async def send_command(request: CommandRequest):
    result = await uitest_agent.handle_command(request.message)
    return CommandResponse(**result)


@router.get("/agent/state")
async def get_agent_state():
    return uitest_agent.get_state()


# ── 技能管理 ──────────────────────────────────────────────────────────────────

@router.get("/skills")
async def list_skills():
    uitest_agent.load_skills()
    return {"skills": uitest_agent.get_skills(), "total": len(uitest_agent.get_skills())}


@router.get("/skills/{skill_name}")
async def get_skill(skill_name: str):
    uitest_agent.load_skills()
    for s in uitest_agent.get_skills():
        if s["name"] == skill_name:
            return s
    raise HTTPException(status_code=404, detail="技能不存在")


@router.post("/skills/{skill_name}/reload")
async def reload_skill(skill_name: str):
    from skills.skill_loader import skill_loader
    skill_loader.reload()
    uitest_agent._skills_loaded = False
    uitest_agent.load_skills()
    return {"message": f"Skill {skill_name} reloaded", "skills": uitest_agent.get_skills()}


@router.get("/skills/{skill_name}/file-content")
async def get_skill_file_content(skill_name: str, path: str = "SKILL.md"):
    allowed_exts = {".md", ".yaml", ".yml", ".txt"}
    uitest_agent.load_skills()
    for skill in uitest_agent.get_skills():
        if skill["name"] == skill_name and skill.get("file_path"):
            skill_root = Path(skill["file_path"]).parent
            target = (skill_root / path).resolve()
            if not str(target).startswith(str(skill_root.resolve())):
                raise HTTPException(status_code=403, detail="Access denied")
            if target.suffix not in allowed_exts:
                raise HTTPException(status_code=400, detail="File type not allowed")
            if not target.exists():
                raise HTTPException(status_code=404, detail="文件不存在")
            return {"content": target.read_text(encoding="utf-8"), "path": path}
    raise HTTPException(status_code=404, detail="技能不存在")


@router.get("/skills/{skill_name}/files")
async def get_skill_files(skill_name: str):
    uitest_agent.load_skills()
    for skill in uitest_agent.get_skills():
        if skill["name"] == skill_name and skill.get("file_path"):
            skill_path = Path(skill["file_path"]).parent
            if skill_path.exists():
                files = [
                    {"name": f.name, "path": str(f.relative_to(skill_path)),
                     "size": f.stat().st_size, "type": f.suffix}
                    for f in skill_path.rglob("*") if f.is_file()
                ]
                return {"skill_name": skill_name, "path": str(skill_path), "files": files}
    raise HTTPException(status_code=404, detail="技能不存在")


# ── 大模型配置 ────────────────────────────────────────────────────────────────

@router.get("/llm/models")
async def get_llm_models():
    available_models = [
        {"id": "gpt-4o",               "name": "GPT-4o",              "provider": "OpenAI"},
        {"id": "gpt-4o-mini",          "name": "GPT-4o Mini",         "provider": "OpenAI"},
        {"id": "gpt-4-turbo",          "name": "GPT-4 Turbo",         "provider": "OpenAI"},
        {"id": "gpt-3.5-turbo",        "name": "GPT-3.5 Turbo",       "provider": "OpenAI"},
        {"id": "claude-sonnet-4-6",    "name": "Claude Sonnet 4.6",   "provider": "Anthropic"},
        {"id": "claude-haiku-4-5-20251001", "name": "Claude Haiku 4.5", "provider": "Anthropic"},
        {"id": "claude-opus-4-8",      "name": "Claude Opus 4.8",     "provider": "Anthropic"},
        {"id": "gemini-2.0-flash",     "name": "Gemini 2.0 Flash",    "provider": "Google"},
        {"id": "moonshot-v1-8k",       "name": "Moonshot 8K",         "provider": "Moonshot"},
        {"id": "moonshot-v1-32k",      "name": "Moonshot 32K",        "provider": "Moonshot"},
        {"id": "moonshot-v1-128k",     "name": "Moonshot 128K",       "provider": "Moonshot"},
        {"id": "deepseek-v4-flash",    "name": "DeepSeek V4 Flash",   "provider": "DeepSeek"},
        {"id": "deepseek-reasoner",    "name": "DeepSeek Reasoner",   "provider": "DeepSeek"},
        {"id": "qwen-turbo",           "name": "Qwen Turbo",          "provider": "Alibaba"},
        {"id": "qwen-plus",            "name": "Qwen Plus",           "provider": "Alibaba"},
        {"id": "qwen-max",             "name": "Qwen Max",            "provider": "Alibaba"},
        {"id": "yi-lightning",         "name": "Yi Lightning",        "provider": "01AI"},
    ]
    temperature = getattr(settings, "AI_TEMPERATURE", 0.5)
    from tools.llm_client import get_llm_credentials, load_runtime_llm_config
    cfg = load_runtime_llm_config()
    cur_key, cur_url, cur_model = get_llm_credentials()
    return {
        "current_model": cur_model,
        "current_model_name": cfg.get("AI_MODEL_NAME") or settings.AI_MODEL_NAME,
        "current_api_url": cur_url, "api_key_configured": bool(cur_key),
        "temperature": cfg.get("AI_TEMPERATURE", temperature), "models": available_models,
    }


@router.put("/llm/model")
async def update_llm_model(config: LLMConfigRequest):
    model     = config.model
    api_key   = config.api_key
    api_url   = config.api_url
    env_path  = Path(__file__).parent.parent.parent / ".env"
    env_lines = []
    if env_path.exists():
        with open(env_path, "r", encoding="utf-8") as f:
            env_lines = f.readlines()

    def _upsert(lines, key, val):
        for i, line in enumerate(lines):
            if line.startswith(f"{key}="):
                lines[i] = f"{key}={val}\n"
                return lines
        lines.append(f"{key}={val}\n")
        return lines

    if model:
        env_lines = _upsert(env_lines, "AI_MODEL", model)
        settings.AI_MODEL = model
    if api_key:
        env_lines = _upsert(env_lines, "AI_API_KEY", api_key)
        settings.AI_API_KEY = api_key
    if api_url:
        env_lines = _upsert(env_lines, "AI_API_URL", api_url)
        settings.AI_API_URL = api_url
    if config.model_name:
        env_lines = _upsert(env_lines, "AI_MODEL_NAME", config.model_name)
        settings.AI_MODEL_NAME = config.model_name
    if config.temperature is not None:
        env_lines = _upsert(env_lines, "AI_TEMPERATURE", config.temperature)
        if hasattr(settings, "AI_TEMPERATURE"):
            settings.AI_TEMPERATURE = config.temperature
    env_lines = [line for line in env_lines if line.strip() or line == "\n"]
    with open(env_path, "w", encoding="utf-8") as f:
        f.writelines(env_lines)
    # 同步落盘数据卷共享配置：容器部署下 worker 是独立进程独立文件系统，
    # 只改本进程 settings 会让 worker 继续拿旧 Key（401）；落盘后两进程免重启生效
    from tools.llm_client import save_runtime_llm_config
    save_runtime_llm_config(
        AI_MODEL=model or None,
        AI_API_KEY=api_key or None,
        AI_API_URL=api_url or None,
        AI_MODEL_NAME=config.model_name or None,
        AI_TEMPERATURE=config.temperature,
    )
    return {"message": "LLM configuration updated", "model": settings.AI_MODEL, "api_url": settings.AI_API_URL}


@router.post("/llm/test")
async def test_llm_connection(request: LLMTestRequest):
    import httpx
    from tools.llm_client import get_llm_credentials
    cred_key, cred_url, cred_model = get_llm_credentials()
    test_model   = request.model   or cred_model
    test_api_url = (request.api_url or cred_url).rstrip("/")
    test_api_key = request.api_key or cred_key
    if not test_api_key:
        return {"success": False, "error": "API key is required"}

    # 根据 API URL 判断是否 Anthropic，优先用匹配的端点格式
    is_anthropic = "anthropic.com" in test_api_url
    if is_anthropic:
        candidates = [
            (f"{test_api_url}/v1/messages",
             {"x-api-key": test_api_key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"},
             {"model": test_model, "max_tokens": 10, "messages": [{"role": "user", "content": "reply: ok"}]}),
            (f"{test_api_url}/v1/chat/completions",
             {"Authorization": f"Bearer {test_api_key}", "Content-Type": "application/json"},
             {"model": test_model, "messages": [{"role": "user", "content": "reply: ok"}], "max_tokens": 10}),
        ]
    else:
        candidates = [
            (f"{test_api_url}/v1/chat/completions",
             {"Authorization": f"Bearer {test_api_key}", "Content-Type": "application/json"},
             {"model": test_model, "messages": [{"role": "user", "content": "reply: ok"}], "max_tokens": 10}),
            (f"{test_api_url}/v1/messages",
             {"x-api-key": test_api_key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"},
             {"model": test_model, "max_tokens": 10, "messages": [{"role": "user", "content": "reply: ok"}]}),
        ]

    last_err = "连接失败"
    # 每个端点最多等 15 秒，两个端点合计不超过 30 秒，前端 60s 超时足够
    async with httpx.AsyncClient(timeout=15.0, verify=False) as client:
        for endpoint, headers, body in candidates:
            try:
                resp = await client.post(endpoint, headers=headers, json=body)
            except Exception as e:
                last_err = f"请求异常: {e}"
                continue
            if resp.status_code not in (200, 201):
                ct = resp.headers.get("content-type", "")
                if "html" in ct or resp.text.lstrip().startswith("<"):
                    status_hints = {
                        403: "403 Forbidden —— 服务器拒绝访问，可能原因：① 当前服务器 IP 被 Anthropic 地区限制，需使用中转代理；② API Key 已失效",
                        401: "401 Unauthorized —— API Key 无效或已过期，请检查 Key 是否正确",
                        429: "429 Too Many Requests —— 请求频率超限或账户余额不足",
                        404: "404 Not Found —— API 地址不正确，请确认 URL 格式",
                    }
                    last_err = status_hints.get(resp.status_code, f"HTTP {resp.status_code} 错误，服务器返回了 HTML 页面")
                else:
                    last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
                continue
            ct = resp.headers.get("content-type", "")
            if "html" in ct or resp.text.lstrip().startswith("<"):
                last_err = "API 返回了 HTML 页面，不是有效的 AI 接口响应"
                continue
            try:
                data = resp.json()
            except Exception:
                last_err = "响应不是有效 JSON"
                continue
            # 兼容 OpenAI 格式 choices；choices[0] / message.content 可能为 None
            # （如 deepseek-reasoner 等推理模型 content 为 null，内容在 reasoning_content）
            choices = data.get("choices") or []
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                if isinstance(msg, dict):
                    reply = msg.get("content") or msg.get("reasoning_content") or ""
                    if reply:
                        return {"success": True, "model": test_model, "message": f"连接成功，模型回复: {reply[:50]}"}
            # 兼容 Anthropic 格式 content
            content_val = data.get("content")
            if content_val:
                if isinstance(content_val, list) and content_val and isinstance(content_val[0], dict):
                    reply = content_val[0].get("text") or ""
                else:
                    reply = str(content_val)
                if reply:
                    return {"success": True, "model": test_model, "message": f"连接成功，模型回复: {reply[:50]}"}
            last_err = f"响应格式未知: {str(data)[:200]}"
    return {"success": False, "error": last_err}
