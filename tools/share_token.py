"""
只读分享令牌 —— 给 IM 通知卡片里的报告链接用的短期凭证。

为什么需要它：
飞书/钉钉卡片里的链接是在浏览器新窗口打开的，拿不到平台里的 JWT
（token 存在 localStorage，新窗口不会自动带上），直接跳报告页必然 401。
所以签发一个 HMAC 令牌，让「没登录的人」也能只读访问某一份报告。

安全边界（刻意为之）：
  - 令牌不携带任何资源信息，只含「过期时间 + 签名」；资源身份绑在签名里，
    想访问别的报告必须重新算签名，改一个字符就校验失败。
  - 只读：这套令牌只能换报告内容，任何写操作仍走 JWT。
  - 短期：默认 PLAN_REPORT_SHARE_HOURS（7 天）后自动失效。
  - 全量撤销：更换 SECRET_KEY 即可让所有已发出的链接立即失效。
  - 签名密钥用独立上下文派生，避免直接拿 SECRET_KEY 当 HMAC key
    与 JWT 的密钥材料混用（不同用途应派生不同密钥）。
"""
import hashlib
import hmac
import time
from typing import Optional, Tuple

from loguru import logger

from tools.config import settings

# 派生签名密钥的上下文标签：与 JWT 用同一 SECRET_KEY 但不同子密钥
_KEY_CONTEXT = b"ai-test-agent:report-share:v1"

# 资源类型常量（新增可分享的报告时在这里加，不要散落字符串）
RES_PLAN_REPORT = "plan_report"

_default_key_warned = False


def _signing_key() -> bytes:
    global _default_key_warned
    secret = settings.SECRET_KEY
    if secret == "ai-test-agent-secret-key-change-in-production-2024" and not _default_key_warned:
        # 用默认密钥签发链接等于任何人都能伪造，提醒一次就够，别刷屏
        _default_key_warned = True
        logger.warning(
            "[share_token] SECRET_KEY 仍是默认值，分享链接可被伪造；"
            "请在 .env 中改为随机长字符串"
        )
    return hmac.new(_KEY_CONTEXT, secret.encode("utf-8"), hashlib.sha256).digest()


def _signature(resource: str, resource_id: int, exp: int) -> str:
    payload = f"{resource}:{resource_id}:{exp}".encode("utf-8")
    return hmac.new(_signing_key(), payload, hashlib.sha256).hexdigest()


def make_token(resource: str, resource_id: int, hours: Optional[int] = None) -> str:
    """签发令牌，格式 "<过期秒级时间戳>.<hex签名>"。"""
    ttl_hours = settings.PLAN_REPORT_SHARE_HOURS if hours is None else hours
    exp = int(time.time()) + int(ttl_hours * 3600)
    return f"{exp}.{_signature(resource, resource_id, exp)}"


def verify_token(resource: str, resource_id: int, token: str) -> Tuple[bool, str]:
    """校验令牌。返回 (是否通过, 失败原因)，原因直接用于给访问者的提示文案。"""
    if not token:
        return False, "缺少访问令牌"
    parts = token.split(".")
    if len(parts) != 2:
        return False, "访问令牌格式错误"
    exp_s, sig = parts
    try:
        exp = int(exp_s)
    except ValueError:
        return False, "访问令牌格式错误"
    if exp < int(time.time()):
        return False, "访问链接已过期，请到平台内查看历史报告"
    if not hmac.compare_digest(_signature(resource, resource_id, exp), sig):
        return False, "访问令牌无效"
    return True, ""


def expires_at(token: str) -> Optional[int]:
    """从令牌里取过期时间戳（仅用于展示，不做校验）。"""
    try:
        return int(token.split(".")[0])
    except (ValueError, IndexError):
        return None
