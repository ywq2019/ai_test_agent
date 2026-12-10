"""
数据集存储层（A5）离线单测：裁剪上限、元信息序列化、执行口径提示。

这些逻辑决定"数据到底存了多少、跑的时候用了几行"，出错的表现是
"用户以为 5000 行全跑了，其实只跑了 200 行"，属于必须钉死的行为。
"""
import json
import types

from skills.csv_driver import parse_csv_dataset
from skills.dataset_store import dataset_dict, describe_for_run, rows_hint, trim_rows


def _ds(**kw):
    """造一个够用的假 ORM 对象（字段与 ApiDataset 对齐）。"""
    base = dict(
        id=1, name="登录数据", project_id=7, workspace_id=3,
        columns=["username", "password"], rows=[],
        source_file="users.csv", encoding="utf-8", renamed={},
        row_count=0, source_rows=0, truncated=False, oversize=False,
        created_by="admin",
        created_at=types.SimpleNamespace(isoformat=lambda: "2026-10-27T00:00:00"),
    )
    base.update(kw)
    return types.SimpleNamespace(**base)


# ── trim_rows ────────────────────────────────────────────────────────────────

def test_trim_rows_keeps_small_dataset_whole():
    rows = [{"a": str(i)} for i in range(10)]
    kept, oversize = trim_rows(rows, max_rows=2000, max_bytes=2 * 1024 * 1024)
    assert kept == rows
    assert oversize is False


def test_trim_rows_caps_by_row_count():
    rows = [{"a": str(i)} for i in range(5000)]
    kept, oversize = trim_rows(rows, max_rows=2000, max_bytes=2 * 1024 * 1024)
    assert len(kept) == 2000
    assert oversize is True
    assert kept[0]["a"] == "0" and kept[-1]["a"] == "1999"


def test_trim_rows_caps_by_bytes():
    """行数没超但体积超了也要裁：中文字段一行就能有几 KB。"""
    big = "漢" * 4000  # ensure_ascii=False 下一个字符按 1 字符长度计
    rows = [{"a": big} for _ in range(50)]
    kept, oversize = trim_rows(rows, max_rows=2000, max_bytes=8000)
    assert oversize is True
    assert 0 < len(kept) < 50
    # 留下的字节数不能越过预算
    assert sum(len(json.dumps(r, ensure_ascii=False)) + 1 for r in kept) <= 8000


def test_trim_rows_empty_is_not_oversize():
    kept, oversize = trim_rows([], max_rows=10, max_bytes=10)
    assert kept == [] and oversize is False


def test_trim_rows_survives_unserializable_value():
    """行值来自 CSV 正常都是字符串，但入口不该因为一个怪对象直接 500。"""
    class Weird:
        pass

    rows = [{"a": Weird()}, {"a": "ok"}]
    kept, oversize = trim_rows(rows, max_rows=10, max_bytes=100_000)
    assert len(kept) == 2
    assert oversize is False


def test_trim_rows_from_parsed_csv():
    """走一遍真实解析链路：CSV 文本 → 行 → 裁剪，列名对齐不能丢。"""
    text = "用户名,user id\n张三,1\n李四,2\n"
    parsed = parse_csv_dataset(text, max_rows=500)
    kept, oversize = trim_rows(parsed["rows"], max_rows=1, max_bytes=10_000)
    assert oversize is True
    assert kept == [{parsed["columns"][0]: "张三", parsed["columns"][1]: "1"}]


# ── dataset_dict ─────────────────────────────────────────────────────────────

def test_dataset_dict_omits_rows_by_default():
    """列表接口绝不能把 rows 带出来，一次拉几十个数据集就是几十 MB 响应。"""
    d = dataset_dict(_ds(rows=[{"a": "1"}] * 500, row_count=500))
    assert "rows" not in d and "preview" not in d
    assert d["row_count"] == 500
    assert d["columns"] == ["username", "password"]


def test_dataset_dict_preview_limited():
    d = dataset_dict(_ds(rows=[{"a": str(i)} for i in range(30)], row_count=30), preview_rows=5)
    assert len(d["preview"]) == 5
    assert "rows" not in d


def test_dataset_dict_with_rows_full():
    d = dataset_dict(_ds(rows=[{"a": "1"}], row_count=1), with_rows=True)
    assert d["rows"] == [{"a": "1"}]


def test_dataset_dict_normalizes_none_fields():
    d = dataset_dict(_ds(columns=None, renamed=None, row_count=None,
                          source_file=None, encoding=None, created_by=None,
                          truncated=None, oversize=None, created_at=None))
    assert d["columns"] == [] and d["renamed"] == {}
    assert d["row_count"] == 0 and d["source_file"] == ""
    assert d["created_by"] == "" and d["created_at"] == ""
    assert d["truncated"] is False and d["oversize"] is False


# ── rows_hint / describe_for_run ─────────────────────────────────────────────

def test_rows_hint_plain():
    assert rows_hint(_ds(row_count=12, source_rows=12)) == "12 行"


def test_rows_hint_oversize_mentions_both_numbers():
    ds = _ds(row_count=2000, source_rows=9000, oversize=True)
    hint = rows_hint(ds)
    assert "9000" in hint and "2000" in hint


def test_rows_hint_truncated_at_parse_stage():
    ds = _ds(row_count=500, source_rows=4000, truncated=True)
    assert "仅保存并执行前 500 行" in rows_hint(ds)


def test_describe_for_run_caps_to_exec_limit():
    from tools.config import settings

    ds = _ds(rows=[{"a": str(i)} for i in range(settings.CSV_MAX_ROWS + 10)],
             row_count=settings.CSV_MAX_ROWS + 10)
    rows, note = describe_for_run(ds, exec_limit=settings.CSV_MAX_ROWS)
    assert len(rows) == settings.CSV_MAX_ROWS
    assert str(settings.CSV_MAX_ROWS) in note


def test_describe_for_run_no_note_when_fits():
    rows, note = describe_for_run(_ds(rows=[{"a": "1"}], row_count=1), exec_limit=500)
    assert rows == [{"a": "1"}] and note == ""


def test_describe_for_run_reports_storage_trim():
    rows, note = describe_for_run(
        _ds(rows=[{"a": str(i)} for i in range(3)], row_count=3,
            source_rows=99, oversize=True), exec_limit=500)
    assert len(rows) == 3
    assert "入库时被裁剪" in note


def test_describe_for_run_returns_separate_list():
    """返回的是自己的列表，执行链路截断时不会改到 ORM 里的 rows。"""
    ds = _ds(rows=[{"a": "1"}, {"a": "2"}])
    rows, _ = describe_for_run(ds, exec_limit=500)
    rows.append({"a": "3"})
    assert len(ds.rows) == 2
