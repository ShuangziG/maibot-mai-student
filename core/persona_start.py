# -*- coding: utf-8 -*-
"""首次开局：从明确配置或 MaiBot 人设带入学段、专业、兴趣与既有手工线索。"""
from __future__ import annotations

from typing import Any, Dict, Mapping

try:
    from . import stages
    from .intent import THREAD_TITLE
    from ..sim.evolution import SRC_LEGACY
except ImportError:
    from core import stages
    from core.intent import THREAD_TITLE
    from sim.evolution import SRC_LEGACY

_INTEREST_CANON = {"拍照": "摄影", "做手工": "折纸", "阅读": "看小说"}
# 这些是意图引擎已有专属动作的爱好；不把普通学科或泛泛的“爱玩”硬当手工。
_PROJECT_TARGETS = {"拼模型": 900, "拼乐高": 780, "织围巾": 520, "烘焙": 360, "画画": 390}

def _val(obj: Any, key: str, default: Any = "") -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)

def _canon(tag: Any) -> str:
    raw = str(tag or "").strip()[:24]
    return _INTEREST_CANON.get(raw, raw)

def choose_stage(cfg: Any, profile: Any) -> tuple[str, str]:
    """显式配置优先；自动时只认人设里的明确现读身份，证据不够保持高中。"""
    asked = stages.parse_stage(_val(cfg, "stage", "auto"))
    if asked:
        return asked, "config"
    try:
        guessed = infer_stage(profile) if getattr(profile, "available", False) else None
    except Exception:
        guessed = None
    if guessed in stages.STAGES:
        return guessed, "persona"
    return stages.STAGE_SENIOR, "default"

def infer_stage(profile: Any) -> str | None:
    """延迟导入，允许从脚本或测试按插件目录加载 core.persona_start。"""
    try:
        from .persona_bridge import infer_stage as infer
    except ImportError:
        from persona_bridge import infer_stage as infer
    return infer(profile)

def choose_major(cfg: Any, profile: Any, stage: str, grade: int, seed: int) -> str:
    if stage != stages.STAGE_COLLEGE:
        return ""
    explicit = str(_val(cfg, "major", "") or "").strip()[:40]
    if explicit and explicit != "自动":
        return explicit
    if getattr(profile, "major", "") and getattr(profile, "major_status", "") == "current":
        return str(profile.major).strip()[:40]
    # 没说明现读专业时，从兴趣与向往方向里找线索；无关键词则稳定抽样。
    parts = [str(getattr(profile, "summary", "") or "")]
    parts += [str(getattr(item, "tag", "") or "") for item in (getattr(profile, "interests", ()) or ())]
    parts += [str(getattr(profile, "major", "") or "")]
    return stages.major_for(seed, stage, grade, " ".join(parts))

def seed_interests(state: Any, profile: Any, day: str) -> list[str]:
    """仅首次调用；已有兴趣不覆盖。无可用人设兴趣时保留演化层的随机开局。"""
    self_state = state.self_state
    if getattr(self_state, "interests", None):
        return list(self_state.interests)
    box = state.evolution if isinstance(state.evolution, dict) else {}
    state.evolution = box
    if box.get("seeded"):
        return []
    hints = list(getattr(profile, "interests", ()) or ()) if getattr(profile, "available", False) else []
    chosen: Dict[str, float] = {}
    for hint in hints:
        tag = _canon(_val(hint, "tag", ""))
        if not tag or tag in chosen:
            continue
        try:
            affinity = float(_val(hint, "affinity", 0.5))
        except (TypeError, ValueError):
            affinity = 0.5
        freq = str(_val(hint, "frequency", "unknown"))
        # 很淡的好感不至于开局就变成唯一执念；偶尔/很少仍可保留为较轻的兴趣。
        strength = max(0.30, min(0.88, affinity)) * {"often": 1.0, "sometimes": 0.92, "rarely": 0.76}.get(freq, 0.88)
        chosen[tag] = round(max(0.24, min(0.88, strength)), 4)
        if len(chosen) >= 5:
            break
    if not chosen:
        return []
    self_state.interests = chosen
    meta = box.setdefault("interest_meta", {})
    if not isinstance(meta, dict):
        meta = {}
        box["interest_meta"] = meta
    for tag, strength in chosen.items():
        meta[tag] = {"born": day, "src": SRC_LEGACY, "note": "人设里本来就喜欢" + tag,
                     "last": day, "peak": strength}
    box["seeded"] = True
    return list(chosen)

def seed_projects(state: Any, profile: Any, day: str, *, seeded_interests: list[str] | None = None) -> list[str]:
    """把明确写到“正在做/搁置”的项目带入意图账本；完成、计划中不伪造在制。"""
    hints = list(getattr(profile, "project_hints", ()) or ()) if getattr(profile, "available", False) else []
    if not hints:
        return []
    box = state.evolution if isinstance(state.evolution, dict) else {}
    state.evolution = box
    intent = box.setdefault("intent", {})
    if not isinstance(intent, dict):
        intent = {}
        box["intent"] = intent
    rows = intent.setdefault("threads", [])
    if not isinstance(rows, list):
        rows = []
        intent["threads"] = rows
    ids: list[str] = []
    for hint in hints:
        tag = _canon(_val(hint, "tag", ""))
        status = str(_val(hint, "status", ""))
        if tag not in _PROJECT_TARGETS or status not in ("in_progress", "paused"):
            continue
        if any(row.get("interest") == tag and row.get("status") == "active" for row in rows if isinstance(row, dict)):
            continue
        interests = state.self_state.interests
        if tag not in interests:
            value = 0.62 if status == "in_progress" else 0.50
            # 兴趣表最多保留五门；人设明确在做的作品不能被第五门泛爱好挤出模拟。
            # 只在这个新开局里腾位，不动已有存档；被替换的冷门爱好仍留在原人设里。
            if len(interests) >= 5:
                removable = [(k, v) for k, v in interests.items() if k not in _PROJECT_TARGETS]
                if removable:
                    weakest = min(removable, key=lambda pair: float(pair[1]))[0]
                    interests.pop(weakest, None)
            if len(interests) < 5:
                interests[tag] = value
                meta = box.setdefault("interest_meta", {})
                if isinstance(meta, dict):
                    meta[tag] = {"born": day, "src": SRC_LEGACY, "note": "从人设里正在做的手工作品认识",
                                 "last": day, "peak": value}
        target = _PROJECT_TARGETS[tag]
        progress = 0.32 if status == "in_progress" else 0.52
        title = THREAD_TITLE.get(tag, tag)
        tid = "persona-%s-%s" % (tag, day)
        rows.append({"id": tid, "tag": "hobby", "title": title, "progress": progress,
                     "segments": 2, "minutes": int(round(target * progress)), "status": "active",
                     "created": day, "last": day, "interrupted": status == "paused", "enjoy": 0.58,
                     "interest": tag, "target_minutes": target, "next_action": "",
                     "why": "人设里写着还在做" if status == "in_progress" else "人设里写着先搁着了"})
        ids.append(tid)
    return ids

def apply_new_student(state: Any, cfg: Any, profile: Any, *, seed: int, now_iso: str) -> Dict[str, Any]:
    """为新 WorldState 一次写入稳定元数据；不触碰已有存档的进度。"""
    day = now_iso[:10]
    stage, source = choose_stage(cfg, profile)
    try:
        wanted_grade = int(_val(cfg, "grade", 1) or 1)
    except (TypeError, ValueError):
        wanted_grade = 1
    grade = max(1, min(stages.max_grade(stage), wanted_grade))
    major = choose_major(cfg, profile, stage, grade, seed)
    for owner in (state.career, state.meta):
        owner.stage = stage
        owner.major = major
    state.career.grade = grade
    state.evolution["student_stage"] = {"stage": stage, "major": major, "source": source}
    named = str(_val(cfg, "student_name", "麦麦") or "麦麦").strip()
    persona_name = str(getattr(profile, "name", "") or "").strip() if getattr(profile, "available", False) else ""
    state.self_state.nickname = persona_name if named == "麦麦" and persona_name else named or persona_name or "麦麦"
    seeded = seed_interests(state, profile, day)
    projects = seed_projects(state, profile, day, seeded_interests=seeded)
    return {"stage": stage, "stage_source": source, "grade": grade, "major": major,
            "interests": seeded, "projects": projects}

__all__ = ["apply_new_student", "choose_stage", "choose_major", "seed_interests", "seed_projects"]