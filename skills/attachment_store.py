"""
接口测试附件库：把"文件参数"当一等公民管理，供 multipart 用例引用。

设计取舍：
  - 字节落盘（uploads/attachments/），数据库只存元信息。二进制进库会让报告 JSON、
    备份、导出 PDF 全部膨胀，而且执行时还得再写一次临时文件。
  - 引用格式统一为 att:<id>（也兼容裸数字），用例里写成
        {"文件字段名": {"__file__": "att:3"}}
    这样 body 仍是普通 JSON，不需要给 api_cases 加新列。
  - 不做字节缓存：500 行数据驱动重复读同一个 5MB 文件走的是 OS page cache，
    换来的是"替换附件立刻生效"，比省一次磁盘读更值钱。
"""
import hashlib
import mimetypes
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from loguru import logger

from tools.config import settings

_SUBDIR = "attachments"

# Windows/Linux 都安全的落盘名：保留中文与常见标点，其余替换为 _
_UNSAFE_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

# ── 文件引用语法 ──────────────────────────────────────────────────────────────
# 同一个字段名后面可能接“：文件名”，用于覆盖服务端校验的扩展名：
#   att:<附件id>[:文件名]   平台附件库里的文件
#   gen:<大小>[:文件名]     按需生成的填充文件（测上传大小边界），大小支持 1024 / 512k / 2m / 1g
_ATT_RE = re.compile(r"^att:(\d+)(?::(.{1,255}))?$", re.IGNORECASE)
_GEN_RE = re.compile(r"^gen:([^:]+)(?::(.{1,255}))?$", re.IGNORECASE)
_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([kmgt]?)i?b?$", re.IGNORECASE)
_UNITS = {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}


def attachments_root() -> Path:
    p = Path(settings.UPLOAD_DIR) / _SUBDIR
    p.mkdir(parents=True, exist_ok=True)
    return p


def sanitize_filename(name: str, fallback: str = "file.bin") -> str:
    """清洗上传文件名。客户端可任意伪造 filename，不能让它带路径分隔符逃出门禁目录。"""
    base = Path((name or "").strip()).name        # 只取最后一段，挡掉 ../../etc/passwd
    base = _UNSAFE_CHARS.sub("_", base).strip(" .")
    return base or fallback


def relative_path(att_id: int, filename: str) -> str:
    """相对 UPLOAD_DIR 的存储路径。带上 id 前缀避免同名覆盖，也方便肉眼定位。"""
    return f"{_SUBDIR}/{att_id}_{sanitize_filename(filename)}"


def resolve_abs(storage_path: str) -> Path:
    """把库里的相对路径解析成绝对路径，并做目录穿越校验。"""
    root = Path(settings.UPLOAD_DIR).resolve()
    p = Path(storage_path)
    target = (p if p.is_absolute() else root / p).resolve()
    if root not in target.parents and target != root:
        raise ValueError(f"非法的附件存储路径: {storage_path}")
    return target


def checksum_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:32]


def attachment_dict(a) -> Dict[str, Any]:
    """ORM → 纯 dict。路由返回与执行期快照共用，避免后台任务里懒加载。"""
    return {
        "id": a.id,
        "name": a.name or "",
        "filename": a.filename or "",
        "content_type": a.content_type or "application/octet-stream",
        "size": a.size or 0,
        "storage_path": a.storage_path or "",
        "checksum": a.checksum or "",
        "project_id": a.project_id,
        "workspace_id": a.workspace_id,
        "created_by": a.created_by or "",
        "created_at": a.created_at.isoformat() if a.created_at else "",
    }


def parse_ref(ref: Any) -> Optional[int]:
    """解析附件引用：att:3 / ATT:3 / att:3:name.pdf / 3 → 3；其它返回 None。"""
    if isinstance(ref, bool):
        return None
    if isinstance(ref, int):
        return ref if ref > 0 else None
    text = str(ref or "").strip()
    if not text:
        return None
    m = _ATT_RE.match(text)
    if m:
        return int(m.group(1))
    if text.isdigit():
        return int(text)
    return None


def parse_size(text: Any) -> Optional[int]:
    """把 1024 / 512k / 2m / 1.5mb / 2g 解成字节数；解不动返回 None。"""
    m = _SIZE_RE.match(str(text or "").strip().strip("'\""))
    if not m:
        return None
    num, unit = float(m.group(1)), _UNITS[m.group(2).upper()]
    n = int(round(num * unit))
    return n if n > 0 else None


def parse_gen_ref(ref: Any) -> Optional[Tuple[int, str]]:
    """解析生成式文件引用 gen:2m[:big.pdf] → (字节数, 文件名或空串)。"""
    m = _GEN_RE.match(str(ref or "").strip())
    if not m:
        return None
    n = parse_size(m.group(1))
    if n is None:
        return None
    return n, (m.group(2) or "")


def is_file_ref(val: Any) -> bool:
    """这个值是不是想当文件引用用（而不是一个普通文本字段）。

    只看 att: / gen: 前缀，裸数字不算：body 里的 "3" 应照旧当普通字段发出去。
    但 att:abc 这种“摆明了想写引用却写错了”的形态必须算，否则引用会被静默当文本发出去，
    报告里只多一个怪字段，很难联想到写错了。
    """
    if not isinstance(val, str):
        return False
    text = val.strip().lower()
    return text.startswith("att:") or text.startswith("gen:")


def build_gen_ref(args: list) -> Tuple[Optional[str], str]:
    """把 file_bytes / file_of_size 的入参组装成 gen 引用，返回 (ref, 错误信息)。"""
    if not args:
        return None, "必须给出文件大小，例：file_bytes(1024) / file_of_size('2m')"
    n = parse_size(args[0])
    if n is None:
        return None, f"无法识别的文件大小：{args[0]}（支持 1024 / 512k / 2m / 1g）"
    if n > settings.FILE_GEN_MAX_BYTES:
        return None, (f"生成式文件大小上限 {settings.FILE_GEN_MAX_BYTES} 字节，"
                      f"请求的 {n} 字节超出；要更大的文件请先传到附件库")
    name = sanitize_filename(args[1]) if len(args) > 1 and args[1] else ""
    ref = f"gen:{n}"
    return (f"{ref}:{name}" if name else ref), ""


def generated_bytes(n: int) -> bytes:
    """按需生成定长填充内容（测上传大小边界用）。

    用 ASCII 填充而不是全 0：全 0 会被部分服务端的内容探测当成二进制而直接拒掉，
    那就测不到“体积超限”这个真正想测的分支了。
    """
    if n < 0 or n > settings.FILE_GEN_MAX_BYTES:
        raise ValueError(
            f"生成式文件大小 {n} 超出上限 {settings.FILE_GEN_MAX_BYTES} 字节"
        )
    unit = b"ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    reps, rem = divmod(n, len(unit))
    return unit * reps + unit[:rem]


async def resolve_file(
    ref: Any, filename: str = "", content_type: str = ""
) -> Tuple[str, bytes, str]:
    """把文件引用解析成 (filename, bytes, content_type)，附件库与生成式共用一个入口。

    调用方（multipart / raw body 组装）不该关心背地是个真文件还是一堆填充字节。
    """
    text = str(ref or "").strip()
    gen = parse_gen_ref(text)
    if gen:
        size, inline_name = gen
        raw = generated_bytes(size)
        name = filename or inline_name or f"generated_{size}.bin"
        mime = content_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        return name, raw, mime
    att_id = parse_ref(text)
    if not att_id:
        raise ValueError(f"无效的文件引用：{ref}（应为 att:<id> 或 gen:<大小>）")
    name, raw, mime = await read_bytes(att_id)
    return (filename or name), raw, (content_type or mime)


async def load_meta(att_id: int) -> Optional[Dict[str, Any]]:
    from tools.database import async_session_maker, ApiAttachment
    from sqlalchemy import select

    async with async_session_maker() as db:
        row = await db.execute(select(ApiAttachment).where(ApiAttachment.id == att_id))
        att = row.scalar_one_or_none()
        return attachment_dict(att) if att else None


async def read_bytes(att_id: int) -> Tuple[str, bytes, str]:
    """按 id 读出 (filename, bytes, content_type)，供执行器组装 multipart。

    任何一步失败都抛带业务语义的 ValueError，让用例结果里能看清是
    "附件不存在"还是"文件被删了"，而不是一个裸 OSError。
    """
    meta = await load_meta(att_id)
    if not meta:
        raise ValueError(f"附件 #{att_id} 不存在，请重新在附件库中选择")
    path = resolve_abs(meta["storage_path"])
    if not path.exists():
        raise ValueError(f"附件 #{att_id}（{meta['filename']}）的文件已丢失：{path}")
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise ValueError(f"读取附件 #{att_id} 失败：{e}")
    return meta["filename"], raw, meta["content_type"]


async def delete_storage(meta: Dict[str, Any]) -> bool:
    """删除落盘文件；失败只告警不抛错（元数据已不在库里，重试无意义）。"""
    try:
        p = resolve_abs(meta["storage_path"])
        if p.exists():
            p.unlink()
            return True
    except (OSError, ValueError) as e:
        logger.warning(f"[attachment] 删除落盘文件失败 {meta.get('storage_path')}: {e}")
    return False
