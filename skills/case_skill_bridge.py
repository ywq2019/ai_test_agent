"""
用例生成技能桥接（case_skill_bridge）
────────────────────────────────────────────────────────────────────────
把「技能管理」菜单中声明了 `applies_to: ai_case_generation` 的技能，
按生成阶段（stage）汇聚成方法论提示词片段，注入 AI 用例生成流程。

设计目标（对旧机制的优化）：
  旧：ai_case_generator._load_pro_max_skill() 只把 test_case_pro_max 的
      prompt.yaml 当作「是否启用分段模式」的布尔开关，其内容从未真正进入
      提示词——技能与方法论是脱节的。
  新：技能是否生效由「目录是否存在 + metadata.yaml 的 applies_to/stage」
      数据驱动。菜单里看到的方法论技能 == 实际影响生成结果的技能。
      新增/删除技能目录即可改变生成行为，无需改动生成器代码。

约定（每个参与生成的技能目录下放置）：
  metadata.yaml:
      applies_to: ai_case_generation      # 或 api_case_generation，声明作用于哪条生成链路
      stage: module_extraction            # 作用阶段：见 STAGES / API_STAGES
      order: 10                           # 同阶段内拼接顺序（小者在前）
      enabled: true                       # 可选，缺省视为 true（可显式停用）
  methodology.md:
      纯文本方法论片段，会被拼接到对应阶段的提示词末尾。

功能用例生成（applies_to=ai_case_generation，AI 用例生成菜单）的阶段 STAGES：
  module_extraction  需求 → 功能模块拆分 / 范围收敛（brainstorming、axure2testcase）
  case_generation    单模块 → 用例设计方法论（test-case-pro-max：等价类/边界值/
                     决策表/状态转换/优先级矩阵）

接口用例生成（applies_to=api_case_generation，接口自动化菜单）的阶段 API_STAGES：
  api_scope           接口文档 → 模块/接口分组（api-test-skill）
  api_scene_planning  单接口 → 测试场景清单（api-test-skill：CRUD/鉴权/分页/过滤/排序矩阵）
  api_case_design     场景 → 具体用例与断言（api-call-generator：请求构造与响应校验规范）

本模块同时是「技能启停」的唯一事实来源：list_generation_skills() 供
接口/界面展示，set_skill_enabled() 把启停写回 metadata.yaml，
使界面开关与实际生成结果一致。
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml
from loguru import logger

SKILLS_ROOT = Path(__file__).resolve().parent

#: 两条生成链路各自的适用声明
APPLIES_TO = "ai_case_generation"          # 功能用例（AI 用例生成菜单）
APPLIES_TO_API = "api_case_generation"     # 接口用例（接口自动化菜单）
APPLIES_TO_ALL = (APPLIES_TO, APPLIES_TO_API)

#: 功能用例生成的阶段
STAGES = ("module_extraction", "case_generation")
#: 接口用例生成的阶段
API_STAGES = ("api_scope", "api_scene_planning", "api_case_design")
#: 全部合法阶段（load_methodology 的入参域）
ALL_STAGES = STAGES + API_STAGES

#: metadata.yaml 缺省值
_DEFAULTS = {"stage": "case_generation", "order": 100, "enabled": True}

#: 方法论片段缓存：一次生成会按模块多次调用 load_methodology，
#: 在 TTL 内且技能目录签名未变时复用结果，避免反复扫盘解析 yaml。
_CACHE_TTL = 20.0
_stage_cache: Dict[str, Tuple[float, int, str]] = {}


def _skills_signature() -> int:
    """技能目录结构签名（目录名 + metadata.yaml/methodology.md 修改时间）。

    新增/删除技能或改动其内容都会改变签名，使缓存无需等 TTL 即刻重建。
    """
    if not SKILLS_ROOT.is_dir():
        return 0
    names: List[str] = []
    mtime_sum = 0
    for item in SKILLS_ROOT.iterdir():
        if not item.is_dir() or item.name.startswith("_"):
            continue
        names.append(item.name)
        for fname in ("metadata.yaml", "methodology.md"):
            p = item / fname
            if p.exists():
                try:
                    mtime_sum += p.stat().st_mtime_ns // 1000
                except OSError:
                    pass
    return (hash(tuple(sorted(names))) & 0xFFFFFFFF) ^ (mtime_sum & 0xFFFFFFFF)


def invalidate_cache() -> None:
    """清空方法论片段缓存（写回 metadata.yaml 后调用，保证下次生成拿到新状态）。"""
    _stage_cache.clear()


def _read_raw_meta(skill_dir: Path) -> Optional[Dict]:
    """原始读取 metadata.yaml（不做合法性过滤），供展示与启停使用。"""
    meta_path = skill_dir / "metadata.yaml"
    if not meta_path.exists():
        return None
    try:
        with open(meta_path, encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
    except Exception as e:
        logger.warning(f"case_skill_bridge: 解析 {meta_path} 失败，跳过: {e}")
        return None
    return cfg if isinstance(cfg, dict) else None


def _read_meta(skill_dir: Path) -> Optional[Dict]:
    """读取技能目录下的 metadata.yaml，返回 applies_to/stage/order/enabled 规范化字典。"""
    cfg = _read_raw_meta(skill_dir)
    if cfg is None:
        return None
    applies_to = str(cfg.get("applies_to", "")).strip()
    if applies_to not in APPLIES_TO_ALL:
        return None
    stage = str(cfg.get("stage", _DEFAULTS["stage"])).strip()
    if stage not in ALL_STAGES:
        logger.warning(f"case_skill_bridge: {skill_dir.name} 的 stage='{stage}' 非法，跳过")
        return None
    try:
        order = int(cfg.get("order", _DEFAULTS["order"]))
    except (TypeError, ValueError):
        order = _DEFAULTS["order"]
    enabled = cfg.get("enabled", _DEFAULTS["enabled"])
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() not in ("false", "0", "no", "off")
    return {"applies_to": applies_to, "stage": stage, "order": order, "enabled": bool(enabled)}


def _iter_applicable_skills(applies_to: Optional[str] = None) -> List[Dict]:
    """扫描指定生成链路下已启用的技能，返回 [{dir, name, applies_to, stage, order}]。

    applies_to 为 None 时返回两条链路的全部技能。
    """
    found: List[Dict] = []
    if not SKILLS_ROOT.is_dir():
        return found
    for item in SKILLS_ROOT.iterdir():
        if not item.is_dir() or item.name.startswith("_"):
            continue
        meta = _read_meta(item)
        if not meta or not meta["enabled"]:
            continue
        if applies_to and meta["applies_to"] != applies_to:
            continue
        # 必须存在 methodology.md 才有实际注入内容
        if not (item / "methodology.md").exists():
            continue
        found.append({"dir": item, "name": item.name, **meta})
    return found


def load_methodology(stage: str) -> str:
    """返回某生成阶段所有启用技能拼接后的方法论片段；无匹配时返回空串。

    调用方把返回值追加到该阶段提示词末尾即可。空串表示"无增强"，
    使生成器在该目录缺失时保持原有行为，向后兼容、零风险。
    """
    if stage not in ALL_STAGES:
        return ""
    now = time.monotonic()
    sig = _skills_signature()
    cached = _stage_cache.get(stage)
    if cached and cached[1] == sig and now - cached[0] < _CACHE_TTL:
        return cached[2]
    applicable = [s for s in _iter_applicable_skills() if s["stage"] == stage]
    if not applicable:
        _stage_cache[stage] = (now, sig, "")
        return ""
    applicable.sort(key=lambda s: (s["order"], s["name"]))
    parts: List[str] = []
    for s in applicable:
        try:
            text = (s["dir"] / "methodology.md").read_text(encoding="utf-8").strip()
        except Exception as e:
            logger.warning(f"case_skill_bridge: 读取 {s['name']}/methodology.md 失败: {e}")
            continue
        if text:
            parts.append(text)
    result = "\n\n".join(parts)
    _stage_cache[stage] = (now, sig, result)
    logger.info(
        f"case_skill_bridge: 「{stage}」方法论已重建 → "
        f"{[s['name'] for s in applicable]}（{len(result)} 字）"
    )
    return result


def applied_skills(stage: str) -> List[str]:
    """返回某阶段实际生效的技能名列表（供日志/接口展示，便于用户确认菜单与生成一致）。"""
    return [
        s["name"]
        for s in sorted(
            (x for x in _iter_applicable_skills() if x["stage"] == stage),
            key=lambda x: (x["order"], x["name"]),
        )
    ]


def applied_summary(stages: Tuple[str, ...] = ALL_STAGES) -> Dict[str, List[str]]:
    """返回各阶段当前生效的技能名，形如 {"module_extraction": [...], ...}。

    默认覆盖两条链路的全部阶段；调用方按自己的链路传 STAGES / API_STAGES。
    """
    return {stage: applied_skills(stage) for stage in stages}


def list_generation_skills(applies_to: Optional[str] = None) -> List[Dict]:
    """列出所有声明了 applies_to 的技能及其生效状态（可按链路过滤）。

    与 applied_skills 的区别：本函数包含已禁用的技能与配置异常的技能，
    供界面把「开关状态」与「实际是否注入」一并展示。字段：
      name/display_name/description/applies_to/stage/order/enabled/
      has_methodology/methodology_chars/active
    """
    items: List[Dict] = []
    if not SKILLS_ROOT.is_dir():
        return items
    for item in sorted(SKILLS_ROOT.iterdir()):
        if not item.is_dir() or item.name.startswith("_"):
            continue
        raw = _read_raw_meta(item)
        if not raw or str(raw.get("applies_to", "")).strip() not in APPLIES_TO_ALL:
            continue
        if applies_to and str(raw.get("applies_to", "")).strip() != applies_to:
            continue
        meta = _read_meta(item) or {}
        mfile = item / "methodology.md"
        chars = 0
        if mfile.exists():
            try:
                chars = len(mfile.read_text(encoding="utf-8").strip())
            except Exception:
                chars = 0
        stage = meta.get("stage") or str(raw.get("stage", _DEFAULTS["stage"]))
        enabled = meta.get("enabled")
        if enabled is None:
            raw_en = raw.get("enabled", _DEFAULTS["enabled"])
            enabled = raw_en.strip().lower() not in ("false", "0", "no", "off") \
                if isinstance(raw_en, str) else bool(raw_en)
        items.append({
            "name": item.name,
            "display_name": str(raw.get("name") or item.name),
            "description": str(raw.get("description", "")),
            "applies_to": str(raw.get("applies_to", "")).strip(),
            "stage": stage,
            "order": meta.get("order", _DEFAULTS["order"]),
            "enabled": bool(enabled),
            "has_methodology": mfile.exists(),
            "methodology_chars": chars,
            # 真正会进入提示词的条件：启用 + stage 合法 + 有方法论内容
            "active": bool(enabled) and stage in ALL_STAGES and chars > 0,
        })
    # 与实际注入顺序一致（先 order 小再按名），界面读起来就是「先定测什么，再定怎么构造」
    items.sort(key=lambda s: (s["order"], s["name"]))
    return items


def set_skill_enabled(name: str, enabled: bool,
                     applies_to: Optional[str] = APPLIES_TO) -> Dict:
    """把 enabled 写回技能目录的 metadata.yaml（保留注释与其余字段）。

    匹配规则：先按目录名，再按 metadata.yaml 里的 name 字段。
    applies_to 限定只允许操作某一条链路的技能（传 None 表示两条链路都可）；
    找不到目标技能或链路不匹配时抛 ValueError，由调用方转成 404。
    写入后使缓存失效，下一次生成即刻拿到新状态。
    """
    target = None
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise ValueError(f"非法技能名：{name}")
    if SKILLS_ROOT.is_dir():
        cand = SKILLS_ROOT / name
        if cand.is_dir():
            target = cand
        else:
            for item in SKILLS_ROOT.iterdir():
                if not item.is_dir() or item.name.startswith("_"):
                    continue
                raw = _read_raw_meta(item) or {}
                if str(raw.get("name", "")).strip() == name:
                    target = item
                    break
    if target is None:
        raise ValueError(f"未找到技能目录：{name}")
    meta_target = ((_read_raw_meta(target) or {}).get("applies_to") or "").strip()
    if meta_target not in APPLIES_TO_ALL or (applies_to and meta_target != applies_to):
        raise ValueError(
            f"技能「{name}」未声明适用于该生成链路（applies_to={meta_target or '空'}），"
            "其开关不影响生成结果"
        )

    meta_path = target / "metadata.yaml"
    value = "true" if enabled else "false"
    if meta_path.exists():
        text = meta_path.read_text(encoding="utf-8")
        if re.search(r"(?m)^\s*enabled\s*:", text):
            new_text = re.sub(
                r"(?m)^(\s*enabled\s*:[ \t]*).*?$",
                lambda m: f"{m.group(1)}{value}",
                text,
                count=1,
            )
        else:
            new_text = text.rstrip() + f"\nenabled: {value}\n"
        meta_path.write_text(new_text, encoding="utf-8")
    else:
        meta_path.write_text(
            f"applies_to: {APPLIES_TO}\nstage: {_DEFAULTS['stage']}\n"
            f"order: {_DEFAULTS['order']}\nenabled: {value}\n",
            encoding="utf-8",
        )
    invalidate_cache()
    logger.info(f"case_skill_bridge: 技能「{target.name}」enabled={value} 已写回 metadata.yaml")
    return next(
        (s for s in list_generation_skills() if s["name"] == target.name),
        {"name": target.name, "enabled": bool(enabled)},
    )


__all__ = [
    "load_methodology", "applied_skills", "applied_summary",
    "list_generation_skills", "set_skill_enabled", "invalidate_cache",
    "STAGES", "API_STAGES", "ALL_STAGES", "APPLIES_TO", "APPLIES_TO_API",
]
