"""
测试点「大点+小点」两级结构回归（无网络/无数据库依赖）。

背景：测试点模式原先每模块只产一批扁平单句，量偏少。现改为两级：
大点（需求点/功能主题，与需求点 1:1）+ 小点（具体检查项，带场景标签），
children 为可选字段 → 历史扁平数据完全兼容（展示/导出/计数均按旧形态兜底）。
计数口径统一为「有小点按小点计，无小点大点自身计 1」；编号 TP001 / TP001-1。

覆盖：重编号与叶子计数助手、XMind 两级分支与扁平兜底、Markdown 两级渲染与
统计口径、补盲轮 parent 挂载/新建大点/叶子去重。

纯函数 + asyncio.run + 打桩，不依赖 pytest，由 tests/run_offline.py 反射调用所有 test_*。
"""
import asyncio
import os
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from skills.ai_case_generator import AICaseGenerator

_NS = "{urn:xmind:xmap:xmlns:content:2.0}"


def _title(topic):
    node = topic.find(f"{_NS}title")
    return node.text if node is not None else ""


def _children(topic):
    holder = topic.find(f"{_NS}children/{_NS}topics")
    return list(holder) if holder is not None else []


def _labels(topic):
    holder = topic.find(f"{_NS}labels")
    return [n.text for n in holder] if holder is not None else []


def _hier_points():
    """两个大点：一个带 3 个小点，一个带 1 个小点。"""
    return [
        {"id": "TP001", "text": "耗材配置解析", "children": [
            {"id": "TP001-1", "text": "标准配置文件解析成功", "scene": "正向"},
            {"id": "TP001-2", "text": "配置文件缺字段时给出明确报错", "scene": "异常"},
            {"id": "TP001-3", "text": "字段值达到上限长度仍可解析", "scene": "边界"},
        ]},
        {"id": "TP002", "text": "权限控制", "children": [
            {"id": "TP002-1", "text": "无权限用户不可修改配置", "scene": "规则"},
        ]},
    ]


def _flat_points():
    """历史扁平数据：无 children。"""
    return [
        {"id": "TP001", "text": "正确账号密码可登录", "scene": "正向"},
        {"id": "TP002", "text": "密码错误提示不泄露账号是否存在", "scene": "异常"},
    ]


# ── 编号与计数助手 ────────────────────────────────────────────────────────────

def test_renumber_points_big_and_child_ids():
    raw = [
        {"text": "主题A", "children": [{"text": "a1"}, {"text": "a2"}]},
        {"text": "主题B"},
        {"text": "主题C", "children": [{"text": "c1"}]},
    ]
    out = AICaseGenerator._renumber_points(raw)
    assert [p["id"] for p in out] == ["TP001", "TP002", "TP003"]
    assert [c["id"] for c in out[0]["children"]] == ["TP001-1", "TP001-2"]
    assert [c["id"] for c in out[2]["children"]] == ["TP003-1"]
    assert "children" not in out[1]              # 无小点不补空键
    assert "id" not in raw[0]                    # 不改动入参


def test_point_leaf_count_hier_and_flat():
    assert AICaseGenerator._point_leaf_count(_hier_points()) == 4   # 3 + 1
    assert AICaseGenerator._point_leaf_count(_flat_points()) == 2   # 扁平各计 1
    assert AICaseGenerator._point_leaf_count(
        [{"text": "空大点", "children": []}]) == 1                  # children 空列表兜底
    assert AICaseGenerator._point_leaf_count([]) == 0


# ── XMind 导出 ────────────────────────────────────────────────────────────────

def _export_points(points):
    gen = AICaseGenerator()
    tmp = tempfile.TemporaryDirectory()
    gen.output_dir = Path(tmp.name)
    data = {"title": "登录需求", "gen_mode": "points",
            "modules": [{"name": "登录", "points": points}]}
    path = asyncio.run(gen._save_xmind(data, "登录需求", "test"))
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read("content.xml"))
    return root.find(f"{_NS}sheet/{_NS}topic"), tmp


def test_xmind_hier_points_big_branch_with_child_leaves():
    root, tmp = _export_points(_hier_points())
    try:
        mod = _children(root)[0]
        bigs = _children(mod)
        assert [_title(b) for b in bigs] == ["TP001 耗材配置解析", "TP002 权限控制"]
        kids = _children(bigs[0])
        assert [_title(k) for k in kids] == [
            "[正向] TP001-1 标准配置文件解析成功",
            "[异常] TP001-2 配置文件缺字段时给出明确报错",
            "[边界] TP001-3 字段值达到上限长度仍可解析",
        ]
        assert _labels(kids[1]) == ["异常"]      # 场景进 label 小标签
        assert _children(kids[0]) == []          # 小点是叶子
    finally:
        tmp.cleanup()


def test_xmind_flat_points_keep_legacy_leaf():
    root, tmp = _export_points(_flat_points())
    try:
        mod = _children(root)[0]
        leaves = _children(mod)
        assert [_title(k) for k in leaves] == [
            "[正向] TP001 正确账号密码可登录",
            "[异常] TP002 密码错误提示不泄露账号是否存在",
        ]
        assert all(_children(k) == [] for k in leaves)
    finally:
        tmp.cleanup()


# ── Markdown 导出 ─────────────────────────────────────────────────────────────

def _export_md(points):
    gen = AICaseGenerator()
    tmp = tempfile.TemporaryDirectory()
    gen.output_dir = Path(tmp.name)
    modules = [{"name": "登录", "points": points}]
    path = asyncio.run(gen._save_markdown_points(
        {"gen_mode": "points"}, "登录需求", modules, [], "登录需求", "test", "2026-12-09 10:00:00",
    ))
    return path.read_text(encoding="utf-8"), tmp


def test_markdown_hier_rendering_and_leaf_stats():
    md, tmp = _export_md(_hier_points())
    try:
        assert "| 大点数 | 2 |" in md
        assert "| 测试点总数 | 4 |" in md            # 叶子口径而非大点数
        assert "共 2 个大点 / 4 个测试点" in md
        assert "- **TP001 耗材配置解析**" in md
        assert "  - **[异常]** TP001-2 配置文件缺字段时给出明确报错" in md
        assert "| 场景 边界 | 1 |" in md             # 场景统计来自小点
        assert "| 场景 规则 | 1 |" in md
    finally:
        tmp.cleanup()


def test_markdown_flat_legacy_rendering():
    md, tmp = _export_md(_flat_points())
    try:
        assert "| 大点数 | 2 |" in md
        assert "| 测试点总数 | 2 |" in md
        assert "- **[正向]** TP001 正确账号密码可登录" in md
        assert "- **[异常]** TP002 密码错误提示不泄露账号是否存在" in md
    finally:
        tmp.cleanup()


# ── 补盲轮合并 ────────────────────────────────────────────────────────────────

def _run_supplement(existing, new_pts):
    gen = AICaseGenerator()

    async def _fake_opt(module_name, points):
        return new_pts

    gen._optimize_one_module_points = _fake_opt
    data = {"gen_mode": "points",
            "modules": [{"name": "登录", "points": existing}]}
    return asyncio.run(gen._coverage_supplement_round_points(data))["modules"][0]["points"]


def test_supplement_parent_attaches_children_to_existing_big_point():
    out = _run_supplement(_hier_points(), [
        {"parent": "权限控制", "children": [
            {"text": "越权访问返回 403 而非 500", "scene": "异常"},
        ]},
    ])
    assert len(out) == 2                          # 不新建大点
    assert out[1]["text"] == "权限控制"
    assert [c["text"] for c in out[1]["children"]] == [
        "无权限用户不可修改配置", "越权访问返回 403 而非 500",
    ]
    assert [c["id"] for c in out[1]["children"]] == ["TP002-1", "TP002-2"]


def test_supplement_new_big_point_and_renumber():
    out = _run_supplement(_hier_points(), [
        {"text": "会话管理", "children": [
            {"text": "会话超时后操作要求重新登录", "scene": "规则"},
            {"text": "并发登录踢出旧会话", "scene": "回归"},
        ]},
    ])
    assert [p["id"] for p in out] == ["TP001", "TP002", "TP003"]
    assert out[2]["text"] == "会话管理"
    assert [c["id"] for c in out[2]["children"]] == ["TP003-1", "TP003-2"]


def test_supplement_dedupes_leaf_text_globally():
    out = _run_supplement(_hier_points(), [
        {"parent": "耗材配置解析", "children": [
            {"text": "标准配置文件解析成功", "scene": "正向"},   # 与已有小点重复
            {"text": "配置文件为空文件时提示格式错误", "scene": "异常"},
        ]},
        {"text": "耗材配置解析", "children": [                    # 大点也重复
            {"text": "另一个不该出现的小点", "scene": "边界"},
        ]},
    ])
    big = next(p for p in out if p["text"] == "耗材配置解析")
    texts = [c["text"] for c in big["children"]]
    assert texts.count("标准配置文件解析成功") == 1
    assert "配置文件为空文件时提示格式错误" in texts
    # 重复大点整组丢弃（其小点不迁移），大点数不变
    assert len(out) == 2
    assert "另一个不该出现的小点" not in texts


def test_supplement_flat_single_sentence_fallback():
    out = _run_supplement(_flat_points(), [
        {"text": "连续失败 5 次锁定账号", "scene": "规则"},      # 旧扁平形态兜底
    ])
    assert len(out) == 3
    assert out[2]["id"] == "TP003"
    assert out[2]["scene"] == "规则"
    assert "children" not in out[2]