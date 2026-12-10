"""
disk_cleanup 单元测试：孤儿上传批次过期删除、截图保留期清理、总开关短路。

全部在临时目录里造文件并用 os.utime 精确控制 mtime，不碰网络、不建真实库。
"""
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from tools import disk_cleanup as dc


def _make_file(path: Path, size: int = 10, age_seconds: float = 0.0) -> Path:
    """创建文件并写入 size 字节，mtime 设为 age_seconds 之前。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    t = time.time() - age_seconds
    os.utime(path, (t, t))
    return path


def _set_age(path: Path, age_seconds: float) -> None:
    t = time.time() - age_seconds
    os.utime(path, (t, t))


# ── 孤儿上传批次 ──────────────────────────────────────────────────────────────

def test_orphan_batch_removes_old_dir_keeps_recent():
    with tempfile.TemporaryDirectory() as td:
        docs = Path(td)
        old = docs / "batch_old"
        _make_file(old / "a.txt", size=100, age_seconds=48 * 3600)
        _set_age(old, 48 * 3600)
        fresh = docs / "batch_fresh"
        _make_file(fresh / "b.txt", age_seconds=1 * 3600)
        _set_age(fresh, 1 * 3600)

        removed, freed = dc.clean_orphan_upload_batches(str(docs), older_than_hours=24)
        assert removed == 1
        assert freed == 100
        assert not old.exists()
        assert fresh.exists()
        # documents 目录本身绝不能被删
        assert docs.exists()


def test_orphan_batch_keeps_dir_with_recent_inner_file():
    """批次目录自身 mtime 很旧，但内部刚写入过文件 → 按最后活动判定应保留。"""
    with tempfile.TemporaryDirectory() as td:
        docs = Path(td)
        b = docs / "batch"
        _make_file(b / "old.txt", age_seconds=100 * 3600)
        _make_file(b / "new.txt", age_seconds=0)   # 内部有新鲜文件
        _set_age(b, 100 * 3600)                    # 但目录 mtime 很旧

        removed, _ = dc.clean_orphan_upload_batches(str(docs), older_than_hours=24)
        assert removed == 0
        assert b.exists()


def test_orphan_batch_removes_old_hash_single_file():
    """单文件上传落的是 documents/{hash}.ext，也要按过期删除。"""
    with tempfile.TemporaryDirectory() as td:
        docs = Path(td)
        _make_file(docs / "deadbeef.pdf", size=50, age_seconds=30 * 3600)
        _make_file(docs / "cafe1234.docx", size=50, age_seconds=1 * 3600)

        removed, freed = dc.clean_orphan_upload_batches(str(docs), older_than_hours=24)
        assert removed == 1
        assert freed == 50
        assert not (docs / "deadbeef.pdf").exists()
        assert (docs / "cafe1234.docx").exists()


def test_orphan_batch_missing_dir_is_noop():
    removed, freed = dc.clean_orphan_upload_batches("/nonexistent/path/xyz", 24)
    assert (removed, freed) == (0, 0)


# ── 历史截图 ──────────────────────────────────────────────────────────────────

def test_screenshots_removes_only_expired():
    with tempfile.TemporaryDirectory() as td:
        shots = Path(td)
        _make_file(shots / "old.png", size=200, age_seconds=40 * 86400)
        _make_file(shots / "keep.png", size=200, age_seconds=5 * 86400)
        # 子目录内的过期文件也要被递归删掉
        _make_file(shots / "2026" / "nested_old.jpg", size=100, age_seconds=40 * 86400)

        removed, freed = dc.clean_old_screenshots(str(shots), retention_days=30)
        assert removed == 2
        assert freed == 300
        assert not (shots / "old.png").exists()
        assert not (shots / "2026" / "nested_old.jpg").exists()
        assert (shots / "keep.png").exists()
        # 根目录保留（StaticFiles 挂载点）
        assert shots.exists()


def test_screenshots_missing_dir_is_noop():
    assert dc.clean_old_screenshots("/nonexistent/shots/xyz", 30) == (0, 0)


# ── run_disk_cleanup：总开关 + 集成 ───────────────────────────────────────────

def test_run_disk_cleanup_disabled_is_noop():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        docs = root / "uploads" / "documents"
        _make_file(docs / "oldbatch" / "a.txt", age_seconds=100 * 3600)
        _set_age(docs / "oldbatch", 100 * 3600)
        shots = root / "shots"
        _make_file(shots / "old.png", age_seconds=100 * 86400)

        with patch.object(dc, "settings", _fake_settings(root, enabled=False)):
            dc.run_disk_cleanup()

        assert (docs / "oldbatch").exists()   # 关闭开关 → 什么都不删
        assert (shots / "old.png").exists()


def test_run_disk_cleanup_enabled_removes_both():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        docs = root / "uploads" / "documents"
        _make_file(docs / "oldbatch" / "a.txt", size=10, age_seconds=100 * 3600)
        _set_age(docs / "oldbatch", 100 * 3600)
        _make_file(docs / "newbatch" / "b.txt", age_seconds=0)
        shots = root / "shots"
        _make_file(shots / "old.png", size=10, age_seconds=100 * 86400)
        _make_file(shots / "new.png", age_seconds=0)

        with patch.object(dc, "settings", _fake_settings(root, enabled=True)):
            dc.run_disk_cleanup()

        assert not (docs / "oldbatch").exists()
        assert (docs / "newbatch").exists()
        assert not (shots / "old.png").exists()
        assert (shots / "new.png").exists()


def _fake_settings(root: Path, enabled: bool):
    from types import SimpleNamespace
    return SimpleNamespace(
        CLEANUP_ENABLED=enabled,
        UPLOAD_DIR=str(root / "uploads"),
        SCREENSHOT_DIR=str(root / "shots"),
        UPLOAD_BATCH_RETENTION_HOURS=24,
        SCREENSHOT_RETENTION_DAYS=30,
    )
