"""
磁盘自动清理：临时上传孤儿批次 + 历史截图。

两项都是按 mtime 判定保留期的纯文件操作，供 main.py 的后台清理循环在
服务启动时与每天定时各调用一次；总开关与保留期由 settings 控制。

设计前提：需求上传的临时副本在生成链路解析后即被删除（见 ai_cases.py 的
_cleanup_temp_doc / _cleanup_temp_images），因此 uploads/documents 里仍能扫到、
且已超过保留期的，都是「上传后从未点生成」或「diff-check 后放弃增量更新」残留
的真孤儿批次，删除安全。本机路径导入的需求目录不在 uploads 下，永远不会被碰到。
"""
import shutil
import time
from pathlib import Path
from typing import Tuple

from loguru import logger

from tools.config import settings


def _last_activity(p: Path) -> float:
    """目录/文件的"最后活动时间"：目录取其自身与内部所有文件 mtime 的最大值。

    目录自身 mtime 只反映条目的增删，不代表内部需求文件真正被写入的时间；
    递归取最大值可避免误删仍在被复用的批次（例如刚补传了一张图、但批次目录
    本身创建于很久之前）。rglob 仅用于批次目录，文件数受上传上限约束，代价可控。
    """
    try:
        latest = p.stat().st_mtime
    except OSError:
        return 0.0
    if p.is_file():
        return latest
    for sub in p.rglob("*"):
        try:
            if sub.is_file():
                m = sub.stat().st_mtime
                if m > latest:
                    latest = m
        except OSError:
            continue
    return latest


def _tree_size(p: Path) -> int:
    """目录内所有文件字节数（用于统计释放空间，忽略读取异常）。"""
    total = 0
    for f in p.rglob("*"):
        try:
            if f.is_file():
                total += f.stat().st_size
        except OSError:
            continue
    return total


def clean_orphan_upload_batches(documents_dir: str, older_than_hours: int) -> Tuple[int, int]:
    """删除 uploads/documents 下超过保留期的孤儿批次（批次目录或哈希单文件）。

    只删 documents 目录下的直接子项，永不删除 documents 目录本身（启动时会重建，
    且解析链路以该目录为落盘根）。返回 (删除条目数, 释放字节数)。
    """
    root = Path(documents_dir)
    if not root.exists() or not root.is_dir():
        return 0, 0
    cutoff = time.time() - older_than_hours * 3600
    removed = freed = 0
    for entry in root.iterdir():
        try:
            if _last_activity(entry) >= cutoff:
                continue
            size = _tree_size(entry) if entry.is_dir() else entry.stat().st_size
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
            removed += 1
            freed += size
        except OSError as e:
            logger.debug(f"清理上传孤儿批次失败（忽略）{entry}: {e}")
    return removed, freed


def clean_old_screenshots(screenshot_dir: str, retention_days: int) -> Tuple[int, int]:
    """删除 screenshots 下超过保留期的截图文件，目录本身保留。

    main.py 把 /screenshots 作为 StaticFiles 挂载点，目录必须存在，因此只逐层
    删过期文件、不留空目录也不动根目录。返回 (删除文件数, 释放字节数)。
    """
    root = Path(screenshot_dir)
    if not root.exists() or not root.is_dir():
        return 0, 0
    cutoff = time.time() - retention_days * 86400
    removed = freed = 0
    for f in root.rglob("*"):
        try:
            if not f.is_file():
                continue
            st = f.stat()
            if st.st_mtime >= cutoff:
                continue
            f.unlink(missing_ok=True)
            removed += 1
            freed += st.st_size
        except OSError as e:
            logger.debug(f"清理历史截图失败（忽略）{f}: {e}")
    return removed, freed


def run_disk_cleanup() -> None:
    """执行全部磁盘清理项；受 settings.CLEANUP_ENABLED 总开关控制。

    同步函数，调用方（main.py 后台循环）用 asyncio.to_thread 包裹以免阻塞事件循环。
    """
    if not settings.CLEANUP_ENABLED:
        logger.debug("磁盘自动清理已禁用（CLEANUP_ENABLED=False），跳过")
        return

    documents_dir = str(Path(settings.UPLOAD_DIR) / "documents")
    n_batch, b_batch = clean_orphan_upload_batches(
        documents_dir, settings.UPLOAD_BATCH_RETENTION_HOURS
    )
    n_shot, b_shot = clean_old_screenshots(
        settings.SCREENSHOT_DIR, settings.SCREENSHOT_RETENTION_DAYS
    )

    if n_batch or n_shot:
        logger.info(
            f"磁盘自动清理: 删除 {n_batch} 个孤儿上传批次"
            f"({b_batch / 1024 / 1024:.1f}MB)、"
            f"{n_shot} 张过期截图({b_shot / 1024 / 1024:.1f}MB)"
        )
    else:
        logger.debug("磁盘自动清理: 无超期文件，无需清理")
