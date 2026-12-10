"""
XMind 导出的分支树结构回归（无网络/无数据库依赖）。

背景：用例节点曾改成「单链横铺」（用例 → 前置条件 → 步骤1 → … → 预期结果，
每节点恰好一个孩子），默认布局下每条用例拉成一条水平行、观感如平铺表格。
现改回纵向分支树：用例 → 前置条件 / 步骤(组，下挂编号子节点) / 预期结果 三个兄弟分支；
根节点带思维导图 structure-class（模块左右分布）；优先级用 marker 图标、
场景类型/测试方法用 label 小标签承载，不进标题后缀也不占节点层。

覆盖：三分支顺序与步骤组子节点、元信息进 labels/marker 不进子节点、根布局属性、
前置条件为空或「无」/预期为空/无步骤时不挂空节点、步骤自带序号时不出现双重编号。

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


def _markers(topic):
    holder = topic.find(f"{_NS}marker-refs")
    return [n.get("marker-id") for n in holder] if holder is not None else []


def _export(cases_data):
    """跑一次 _save_xmind，返回 (根 topic, 临时目录上下文)。"""
    gen = AICaseGenerator()
    tmp = tempfile.TemporaryDirectory()
    gen.output_dir = Path(tmp.name)
    path = asyncio.run(gen._save_xmind(cases_data, "登录需求", "test"))
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read("content.xml"))
    return root.find(f"{_NS}sheet/{_NS}topic"), tmp


def _case_topics(root_topic):
    """根 → 模块 → 用例，收集所有用例节点。"""
    cases = []
    for mod in _children(root_topic):
        cases.extend(_children(mod))
    return cases


def _branch_titles(case_topic):
    """用例节点的直接分支标题（纵向兄弟分支，而非单链）。"""
    return [_title(k) for k in _children(case_topic)]


def _steps_group(case_topic):
    for k in _children(case_topic):
        if _title(k) == "步骤":
            return k
    return None


def _full_case():
    return {
        "title": "登录需求",
        "modules": [{
            "name": "登录",
            "cases": [{
                "id": "TC001",
                "name": "正确账号密码登录成功",
                "priority": "P0",
                "case_type": "正向",
                "test_method": "等价类划分",
                "preconditions": "已注册账号 user01",
                "steps": ["打开登录页", "输入账号与密码", "点击登录"],
                "expected": "跳转首页且右上角显示 user01",
            }],
        }],
    }


# ── 分支树结构 ────────────────────────────────────────────────────────────────

def test_case_branches_are_precondition_steps_expected():
    root, tmp = _export(_full_case())
    try:
        cases = _case_topics(root)
        assert len(cases) == 1
        assert _branch_titles(cases[0]) == [
            "前置条件：已注册账号 user01",
            "步骤",
            "预期结果：跳转首页且右上角显示 user01",
        ]
        grp = _steps_group(cases[0])
        assert grp is not None
        assert [_title(k) for k in _children(grp)] == [
            "1. 打开登录页", "2. 输入账号与密码", "3. 点击登录",
        ]
    finally:
        tmp.cleanup()


def test_meta_go_to_labels_and_priority_marker():
    root, tmp = _export(_full_case())
    try:
        case = _case_topics(root)[0]
        # 元信息不再进标题后缀，改由 label / marker 承载
        assert _title(case) == "[P0] TC001 正确账号密码登录成功"
        assert _labels(case) == ["正向", "等价类划分"]
        assert _markers(case) == ["priority-1"]
        titles = _branch_titles(case)
        assert not any("场景类型" in x for x in titles)
        assert not any("测试方法" in x for x in titles)
    finally:
        tmp.cleanup()


def test_root_uses_mindmap_structure():
    root, tmp = _export(_full_case())
    try:
        assert root.get("structure-class") == "org.xmind.ui.map.unbalanced"
    finally:
        tmp.cleanup()


# ── 缺字段的降级 ──────────────────────────────────────────────────────────────

def test_blank_precondition_and_expected_do_not_add_empty_nodes():
    data = _full_case()
    case = data["modules"][0]["cases"][0]
    case["preconditions"] = "无"
    case["expected"] = ""
    case["test_method"] = ""
    root, tmp = _export(data)
    try:
        node = _case_topics(root)[0]
        assert _branch_titles(node) == ["步骤"]
        assert _labels(node) == ["正向"]
    finally:
        tmp.cleanup()


def test_case_without_steps_has_no_steps_group():
    data = _full_case()
    data["modules"][0]["cases"][0]["steps"] = []
    root, tmp = _export(data)
    try:
        node = _case_topics(root)[0]
        assert _branch_titles(node) == [
            "前置条件：已注册账号 user01",
            "预期结果：跳转首页且右上角显示 user01",
        ]
        assert _steps_group(node) is None
    finally:
        tmp.cleanup()


# ── 步骤编号 ──────────────────────────────────────────────────────────────────

def test_step_prefix_is_stripped_to_avoid_double_numbering():
    data = _full_case()
    data["modules"][0]["cases"][0]["steps"] = ["1. 打开登录页", "  2.  输入账号与密码"]
    root, tmp = _export(data)
    try:
        grp = _steps_group(_case_topics(root)[0])
        assert [_title(k) for k in _children(grp)] == [
            "1. 打开登录页", "2. 输入账号与密码",
        ]
    finally:
        tmp.cleanup()


# ── 产物结构 ──────────────────────────────────────────────────────────────────

def test_multi_module_cases_each_keep_their_own_branches():
    data = _full_case()
    data["modules"].append({
        "name": "登出",
        "cases": [
            {"id": "TC002", "name": "退出登录", "priority": "P1", "case_type": "回归",
             "test_method": "", "preconditions": "", "steps": ["点击退出"], "expected": "回到登录页"},
            {"id": "TC003", "name": "会话失效", "priority": "P2", "case_type": "异常",
             "test_method": "错误推测", "preconditions": "会话已超时", "steps": [], "expected": "提示重新登录"},
        ],
    })
    root, tmp = _export(data)
    try:
        cases = _case_topics(root)
        assert len(cases) == 3                     # 模块扇形保留，用例内部为分支树
        assert _branch_titles(cases[1]) == ["步骤", "预期结果：回到登录页"]
        assert [_title(k) for k in _children(_steps_group(cases[1]))] == ["1. 点击退出"]
        assert _branch_titles(cases[2]) == ["前置条件：会话已超时", "预期结果：提示重新登录"]
        assert _markers(cases[1]) == ["priority-2"]
        assert _markers(cases[2]) == ["priority-3"]
        assert _labels(cases[2]) == ["异常", "错误推测"]
    finally:
        tmp.cleanup()


def test_points_mode_root_also_mindmap():
    data = {
        "title": "登录需求", "gen_mode": "points",
        "modules": [{"name": "登录", "points": [
            {"id": "TP001", "scene": "正向", "text": "正确账号密码可登录"},
        ]}],
    }
    root, tmp = _export(data)
    try:
        assert root.get("structure-class") == "org.xmind.ui.map.unbalanced"
        mod = _children(root)[0]
        assert [_title(k) for k in _children(mod)] == ["[正向] TP001 正确账号密码可登录"]
    finally:
        tmp.cleanup()


def test_package_contains_content_and_manifest_only():
    root, tmp = _export(_full_case())
    try:
        out_dir = tmp.name
        files = sorted(os.path.splitext(f)[0] for f in
                       [p.name for p in Path(out_dir).iterdir()])
        assert files == ["cases_test"]             # 只产出一个 .xmind
        with zipfile.ZipFile(os.path.join(out_dir, "cases_test.xmind")) as zf:
            assert sorted(zf.namelist()) == ["META-INF/manifest.xml", "content.xml"]
        assert _title(root) == "登录需求"
    finally:
        tmp.cleanup()