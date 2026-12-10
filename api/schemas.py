"""
Pydantic请求/响应模式定义
"""
from pydantic import BaseModel, Field, field_validator
from typing import List, Optional, Dict, Any
from datetime import datetime


class CommandRequest(BaseModel):
    message: str = Field(..., min_length=1, description="自然语言指令")


class CommandResponse(BaseModel):
    type: str
    message: Optional[str] = None
    results: Optional[List[Dict[str, Any]]] = None
    cases: Optional[List[Dict[str, Any]]] = None
    report: Optional[Dict[str, Any]] = None


class HealthResponse(BaseModel):
    status: str
    version: str
    agent_state: Dict[str, Any]
    task_queue: str = "fallback"  # redis | fallback | redis_error


class LLMConfigRequest(BaseModel):
    model: Optional[str] = None
    model_name: Optional[str] = None
    api_key: Optional[str] = None
    api_url: Optional[str] = None
    temperature: Optional[float] = None


class LLMTestRequest(BaseModel):
    model: Optional[str] = None
    api_key: Optional[str] = None
    api_url: Optional[str] = None


# ── AI 用例生成（ai_cases 模块）────────────────────────────────────────────────

class DocumentFromPathRequest(BaseModel):
    """引用本机已有的需求文件夹或需求文档。"""
    path: str


class _RequirementImages(BaseModel):
    """需求图片入口的公共约束。

    路径可以是上传批次内的图片，也可以是本机图片（只读，且仅限图片扩展名）；
    数量上限在此拦截，单张大小与总量上限由 DocumentParser 负责。
    """
    image_paths: List[str] = Field(default_factory=list)

    @field_validator("image_paths")
    @classmethod
    def _limit_image_paths(cls, v: List[str]) -> List[str]:
        # 去空、去重（保序）：同一张图重复提交只会让视觉模型多做一次解读
        cleaned = list(dict.fromkeys((p or "").strip() for p in v))
        cleaned = [p for p in cleaned if p]
        if len(cleaned) > 100:
            raise ValueError("单次最多提交 100 张需求图片")
        return cleaned


class AICaseGenerateRequest(_RequirementImages):
    task_name: str
    document_path: Optional[str] = None
    content: Optional[str] = None
    formats: List[str] = ["md", "xmind"]
    workspace_id: Optional[int] = None
    auto_coverage_check: bool = True   # 生成后默认跑一轮覆盖自检补盲，前端可关
    # 自然语言限定生成范围/自定义指令（如「只针对模型点赞这个需求点生成」），
    # 注入到模块识别阶段，AI 只挑选指令范围内的功能模块，下游自动跟随；留空=不限定
    scope_instruction: Optional[str] = None
    # 生成内容类型：cases=完整测试用例（默认）；points=精简测试点（易读简述，不跑冒烟/覆盖）
    gen_mode: str = "cases"

    @field_validator("gen_mode")
    @classmethod
    def _norm_gen_mode(cls, v: str) -> str:
        v = (v or "cases").strip().lower()
        if v not in ("cases", "points"):
            raise ValueError("gen_mode 只能是 cases 或 points")
        return v

    @field_validator("scope_instruction")
    @classmethod
    def _norm_scope_instruction(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if len(v) > 1000:
            raise ValueError("测试范围/自定义指令不超过 1000 字")
        return v


class AICaseFileResponse(BaseModel):
    id: int
    task_name: str
    case_count: int
    has_md: bool
    has_xmind: bool
    has_xlsx: bool = False
    modules: List[Dict[str, Any]] = []
    created_at: str = ""
    doc_hash: Optional[str] = None
    parent_id: Optional[int] = None
    diff_summary: Optional[str] = None
    record_status: str = "active"
    gen_status: str = "done"
    gen_progress: int = 0
    gen_mode: str = "cases"   # cases=测试用例 / points=测试点，前端据此切换预览渲染


class DiffCheckRequest(_RequirementImages):
    new_content: Optional[str] = None
    new_document_path: Optional[str] = None


class IncrementalUpdateRequest(_RequirementImages):
    new_content: Optional[str] = None
    new_document_path: Optional[str] = None
    diff: Optional[Dict[str, Any]] = None


# ── 渗透测试（pentest 模块）────────────────────────────────────────────────────

_VALID_PENTEST_MODULES = frozenset({
    "unauth", "idor", "sensitive", "sqli", "jwt",
    "ratelimit", "mass_assign", "cors", "verb_tamper",
    "ssrf", "fileupload", "filedownload",
})


class PentestTaskCreate(BaseModel):
    name: Optional[str] = None
    workspace_id: Optional[int] = None
    project_id: int
    scan_modules: List[str] = Field(default=["unauth", "sensitive"])
    case_ids: List[int] = Field(default_factory=list)
    concurrency: int = Field(default=3, ge=1, le=10)
    second_headers: Optional[dict] = None   # 越权检测第二账号认证头（横向越权 B 访问 A 资源）

    @field_validator("scan_modules")
    @classmethod
    def validate_modules(cls, v):
        invalid = [m for m in v if m not in _VALID_PENTEST_MODULES]
        if invalid:
            raise ValueError(f"无效扫描模块: {invalid}，可选: {sorted(_VALID_PENTEST_MODULES)}")
        if not v:
            raise ValueError("至少选择一个扫描模块")
        return v
