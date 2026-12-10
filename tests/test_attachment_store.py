"""
attachment_store 单元测试：文件名清洗、目录穿越门禁、引用解析、元信息快照。

全部是纯函数或对 settings 的最小 patch，不碰网络、不建真实库。
"""
from types import SimpleNamespace
from unittest.mock import patch

from skills import attachment_store as store


# ── sanitize_filename ─────────────────────────────────────────────────────────

def test_sanitize_blocks_path_traversal():
    assert store.sanitize_filename("../../etc/passwd") == "passwd"
    assert store.sanitize_filename(r"..\\..\\windows\\system32\\config") == "config"


def test_sanitize_strips_win_forbidden_chars():
    out = store.sanitize_filename('a/b\\c:d*e?f"g<h>i|j.txt')
    assert "/" not in out and "\\" not in out and ":" not in out
    assert "*" not in out and "?" not in out and '"' not in out
    assert "<" not in out and ">" not in out and "|" not in out
    assert out.endswith(".txt")


def test_sanitize_keeps_chinese_and_normal_punctuation():
    assert store.sanitize_filename("季度报告 2026(Q3).xlsx") == "季度报告 2026(Q3).xlsx"


def test_sanitize_fallback_on_empty_and_pure_dots():
    assert store.sanitize_filename("") == "file.bin"
    assert store.sanitize_filename("   ") == "file.bin"
    assert store.sanitize_filename("..") == "file.bin"
    assert store.sanitize_filename("...") == "file.bin"
    assert store.sanitize_filename("...", "x.dat") == "x.dat"


def test_sanitize_strips_control_chars():
    """控制字符属于 _UNSAFE_CHARS，会被替换成 _（不是删除，避免默默改变长度）。"""
    assert store.sanitize_filename("ab\x00cd\x1f.txt") == "ab_cd_.txt"
    assert all(ord(c) >= 0x20 for c in store.sanitize_filename("a\x01b\x02c"))


# ── relative_path ─────────────────────────────────────────────────────────────

def test_relative_path_prefixes_id():
    assert store.relative_path(3, "a.txt") == "attachments/3_a.txt"
    assert store.relative_path(10, "../b/c.pdf") == "attachments/10_c.pdf"


# ── resolve_abs 目录穿越门禁 ─────────────────────────────────────────────────

def test_resolve_abs_accepts_normal_relative():
    p = store.resolve_abs("attachments/1_a.txt")
    assert str(p).startswith(str(store.resolve_abs("attachments")))
    assert p.name == "1_a.txt"


def test_resolve_abs_rejects_escape():
    for bad in ("../evil.txt", "attachments/../../evil.txt", r"attachments\..\..\evil.txt"):
        try:
            store.resolve_abs(bad)
            raise AssertionError(f"应拦截: {bad}")
        except ValueError as e:
            assert "非法" in str(e)


def test_resolve_abs_rejects_absolute_outside():
    try:
        store.resolve_abs("C:\\Windows\\win.ini")
        raise AssertionError("绝对路径越界应拦截")
    except ValueError:
        pass


def test_resolve_abs_root_itself_is_ok():
    """UPLOAD_DIR 根目录本身不算越界（历史数据可能只存了文件名）。"""
    p = store.resolve_abs("legacy.bin")
    assert p.name == "legacy.bin"


# ── parse_ref ─────────────────────────────────────────────────────────────────

def test_parse_ref_accepts_expected_formats():
    assert store.parse_ref("att:3") == 3
    assert store.parse_ref("ATT:3") == 3
    assert store.parse_ref("  att:12  ") == 12
    assert store.parse_ref("3") == 3
    assert store.parse_ref(3) == 3


def test_parse_ref_rejects_junk():
    for bad in (None, "", "  ", "att:", "att:abc", "att:-1", 0, -5, "http://x/y",
                True, False, {"__file__": "att:1"}, [1]):
        assert store.parse_ref(bad) is None or bad is True or bad is False, bad


def test_parse_ref_bool_is_not_int():
    """bool 是 int 的子类，True 不能被当成附件 #1。"""
    assert store.parse_ref(True) is None
    assert store.parse_ref(False) is None


# ── checksum_of ───────────────────────────────────────────────────────────────

def test_checksum_stable_and_truncated():
    a = store.checksum_of(b"hello")
    assert a == store.checksum_of(b"hello")
    assert a != store.checksum_of(b"hello!")
    assert len(a) == 32


# ── attachment_dict ───────────────────────────────────────────────────────────

def test_attachment_dict_normalizes_none_fields():
    att = SimpleNamespace(
        id=1, name=None, filename=None, content_type=None, size=None,
        storage_path=None, checksum=None, project_id=None, workspace_id=None,
        created_by=None, created_at=None,
    )
    d = store.attachment_dict(att)
    assert d["content_type"] == "application/octet-stream"
    assert d["size"] == 0 and d["name"] == "" and d["checksum"] == ""
    assert d["created_at"] == ""
    assert d["project_id"] is None


def test_attachment_dict_keeps_values():
    from datetime import datetime
    att = SimpleNamespace(
        id=7, name="头像", filename="a.png", content_type="image/png", size=12,
        storage_path="attachments/7_a.png", checksum="abc", project_id=2,
        workspace_id=3, created_by="admin",
        created_at=datetime(2026, 10, 27, 1, 2, 3),
    )
    d = store.attachment_dict(att)
    assert d["filename"] == "a.png" and d["size"] == 12
    assert d["created_at"] == "2026-10-27T01:02:03"


# ── read_bytes ────────────────────────────────────────────────────────────────

def test_read_bytes_missing_meta():
    async def no_meta(att_id):
        return None

    with patch.object(store, "load_meta", no_meta):
        try:
            import asyncio
            asyncio.run(store.read_bytes(99))
            raise AssertionError("附件不存在应抛错")
        except ValueError as e:
            assert "不存在" in str(e)


def test_read_bytes_missing_file():
    async def ghost(att_id):
        return {"id": 1, "filename": "a.png", "storage_path": "attachments/1_a.png",
                "content_type": "image/png"}

    with patch.object(store, "load_meta", ghost):
        import asyncio
        try:
            asyncio.run(store.read_bytes(1))
            raise AssertionError("文件丢失应抛错")
        except ValueError as e:
            assert "已丢失" in str(e)


def test_read_bytes_happy_path():
    import asyncio
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        f = root / "attachments" / "5_a.txt"
        f.parent.mkdir(parents=True)
        f.write_bytes(b"payload")

        async def meta(att_id):
            return {"id": 5, "filename": "原名.txt",
                    "storage_path": "attachments/5_a.txt",
                    "content_type": "text/plain"}

        with patch.object(store, "load_meta", meta), \
             patch.object(store.settings, "UPLOAD_DIR", str(root)):
            name, raw, mime = asyncio.run(store.read_bytes(5))
        assert (name, raw, mime) == ("原名.txt", b"payload", "text/plain")


def test_delete_storage_swallows_errors():
    import asyncio
    with patch.object(store, "resolve_abs", side_effect=ValueError("bad")):
        assert asyncio.run(store.delete_storage({"storage_path": "x"})) is False
