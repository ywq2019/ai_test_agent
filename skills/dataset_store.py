"""
CSV 数据集存储层：把解析好的行数据落库，供数据驱动执行、定时任务与 CI webhook 复用。

设计取舍：
  - 只存"解析后的行"，不存原始 CSV 字节。列名规范化、编码探测在上传那一刻就定下来，
    之后每次执行不必再解一遍；缺点是改配置（如 keep_spaces）要重新上传，
    换来的是执行链路上不再依赖磁盘上的临时文件。
  - rows 进 JSON 列必须设上限：一张 5 万行的表整包进库，备份和报告导出会一起变慢，
    而且执行侧本来就有 CSV_MAX_ROWS 的闸，存再多也跑不到。超限只存前 N 行，
    并把"源文件到底有多少行"记进 source_rows，报告里能说清是被裁剪还是本来就这么点。
  - project_id / workspace_id 为 None 表示跨项目共用：测试计划可以跨项目引用来数据，
    绑死单个项目会让"一套登录用户表跑多个计划"变成重复上传 N 份。
"""
import json
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

from tools.config import settings


def dataset_dict(d, with_rows: bool = False, preview_rows: int = 0) -> Dict[str, Any]:
    """ORM → 纯 dict。

    列表接口只回元信息（rows 可能上百 KB，一次列表拉 50 个数据集会把响应打成 MB）；
    详情接口用 preview_rows 回前 N 行给前端确认列名和数据对不对。
    """
    out = {
        "id": d.id,
        "name": d.name or "",
        "project_id": d.project_id,
        "workspace_id": d.workspace_id,
        "columns": d.columns or [],
        "types": getattr(d, "types", None) or {},
        "source_file": d.source_file or "",
        "encoding": d.encoding or "",
        "renamed": d.renamed or {},
        "row_count": d.row_count or 0,
        "source_rows": d.source_rows or 0,
        "truncated": bool(d.truncated),
        "oversize": bool(d.oversize),
        "created_by": d.created_by or "",
        "created_at": d.created_at.isoformat() if d.created_at else "",
    }
    if with_rows:
        out["rows"] = d.rows or []
    elif preview_rows:
        out["preview"] = (d.rows or [])[:preview_rows]
    return out


def trim_rows(
    rows: List[Dict[str, Any]],
    max_rows: int = None,
    max_bytes: int = None,
) -> Tuple[List[Dict[str, Any]], bool]:
    """按行数 + 序列化字节双重上限裁剪，返回 (保留的行, 是否被裁)。

    逐行累加大小而不是整体 encode 一次，是为了避免"先构造再丢弃"——
    50 MB 的 CSV 解析出的 rows 已经在内存里了，再 encode 一遍容易 OOM。
    """
    max_rows = max_rows if max_rows is not None else settings.DATASET_MAX_ROWS
    max_bytes = max_bytes if max_bytes is not None else settings.DATASET_MAX_BYTES
    if not rows:
        return [], False

    kept: List[Dict[str, Any]] = []
    used = 2  # [] 两个字符
    oversize = False
    for row in rows:
        if len(kept) >= max_rows:
            oversize = True
            break
        try:
            cost = len(json.dumps(row, ensure_ascii=False)) + 1
        except (TypeError, ValueError):
            # 行值来自 CSV，正常都是字符串；真遇到不可序列化的对象就按 repr 估，
            # 不能让它把整个上传流程炸掉
            cost = len(repr(row)) + 1
        if used + cost > max_bytes:
            oversize = True
            break
        kept.append(row)
        used += cost
    return kept, oversize


def rows_hint(ds) -> str:
    """给前端/报告用的一句话：到底存了多少行、是不是被裁了。"""
    total = ds.source_rows or ds.row_count or 0
    if ds.oversize:
        return (
            f"源数据 {total} 行，超出落库上限，仅保存前 {ds.row_count} 行"
            f"（执行也只会跑这 {ds.row_count} 行）"
        )
    if ds.truncated:
        return f"源数据 {total} 行，超过单次执行行数上限，仅保存并执行前 {ds.row_count} 行"
    return f"{ds.row_count} 行"


def _typed_rows(d):
    """取行时补回列类型。

    int / bool / null / json 经 JSON 存读后类型自己还在，只有 :str 会被打回普通字符串，
    而它表达的正是“别帮我把这个 ID 转成数字”，丢了就等于后缀没写。
    """
    from skills.csv_driver import retype_rows

    return retype_rows(list(d.rows or []), getattr(d, "types", None) or {})


def describe_for_run(ds, exec_limit: int = None) -> Tuple[List[Dict[str, Any]], str]:
    """取数据集的行用于执行，附带一句给用户看的口径说明。

    执行行数取 min(库里存了多少, CSV_MAX_ROWS)：库里躺着 2000 行而执行上限 500 时，
    必须说清只跑前 500 行，否则用户会以为全跑了。
    """
    rows = _typed_rows(ds)
    limit = exec_limit if exec_limit is not None else settings.CSV_MAX_ROWS
    note = ""
    if len(rows) > limit:
        note = f"数据集有 {len(rows)} 行，受单次执行上限只跑前 {limit} 行"
        rows = rows[:limit]
    elif ds.oversize:
        note = f"入库时被裁剪，只保留了前 {len(rows)} 行"
    return rows, note


async def load_dataset(db, dataset_id: int):
    """按 id 取 ORM 对象（仅在请求上下文内使用，出了 session 不能访问懒加载属性）。"""
    from sqlalchemy import select
    from tools.database import ApiDataset

    return (await db.execute(
        select(ApiDataset).where(ApiDataset.id == dataset_id)
    )).scalar_one_or_none()


async def load_rows_map(db, dataset_ids: List[int]) -> Dict[int, List[Dict[str, Any]]]:
    """批量取多个数据集的行，供测试计划一次载入，避免逐步查库。"""
    ids = [i for i in {d for d in dataset_ids if d} if i]
    if not ids:
        return {}
    from sqlalchemy import select
    from tools.database import ApiDataset

    rows = (await db.execute(
        select(ApiDataset).where(ApiDataset.id.in_(ids))
    )).scalars().all()
    return {d.id: _typed_rows(d) for d in rows}


async def load_row_vars(dataset_id: Optional[int]) -> Optional[List[Dict[str, Any]]]:
    """独立 session 版取行，供后台任务用（那时请求的 db 已经关了）。"""
    if not dataset_id:
        return None
    from tools.database import async_session_maker

    async with async_session_maker() as s:
        ds = await load_dataset(s, dataset_id)
        if not ds:
            logger.warning(f"[dataset] #{dataset_id} 不存在，忽略该数据源")
            return None
        return _typed_rows(ds)
