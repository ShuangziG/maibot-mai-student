# -*- coding: utf-8 -*-
"""sim/memory.py —— 事件 → 回忆条目：沉淀、检索、回引打分

职责（架构文档五点五节 sim/memory.py 的签名合同）：

- `record()`：事件转回忆。**不是每条事件都进回忆**——按重要性打分，低分丢弃，
  再按 (时间, slot, 文本前缀) 去重，最后交给 `WorldState.add_memory` 按容量裁剪。
  这两道闸是「memory 不会爆炸」的全部保证。
- `pick_recall()`：按当前情绪 + 时间衰减 + 已被回引次数打分，挑一条能回引的。
  回引后 `recall_count += 1` 并降权（0.5 的幂），所以同一件事不会被反复提。
- `recall_line()`：给出一句骨架（「你记得12月3日那天…吗」），**不调 LLM**。
  措辞由 voice 层决定，这里只保证有日期、有事件、永不抛异常。
"""
from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Sequence

# 包内加载优先；单测/冒烟把插件目录放进 sys.path 时退回绝对导入
try:
    from ..core.models import LifeEvent, MemoryEntry, WorldState, now_iso
    from ..core.rng import seed_int, weighted
except ImportError:  # pragma: no cover - 单测/冒烟以插件目录为根
    from core.models import LifeEvent, MemoryEntry, WorldState, now_iso
    from core.rng import seed_int, weighted


# ---------------------------------------------------------------- 常量

#: 回忆条数上限（pinned 的会被 add_memory 优先保留）
MEMORY_CAP = 600

#: 重要性门槛：低于它的不进回忆（生活琐事基本都被挡在这里）
SCORE_THRESHOLD = 0.30

#: 重要到要钉住（不被容量裁剪挤掉）的分数
PIN_THRESHOLD = 0.72

#: 钉住名额上限。models.WorldState.add_memory 的 cap 只统计「非 pinned」条目，
#: 全都被钉住时它裁不动（pinned 是它的保护对象）。所以钉住名额必须由本模块封顶：
#: 超预算时最老的条目自动失去 pin（仍留在回忆里，只是可被容量裁掉）。
PIN_BUDGET = 120

#: 回引降权：每次回引权重乘这个数（0.35 < 候选门槛 0.55，回引过就掉出候选）
RECALL_PENALTY = 0.35

#: 时间衰减常数（天）。45 天前的条目权重降到约 37%
RECALL_TAU_DAYS = 45.0

#: 只看权重达到最优值这个比例的候选（防止总挑同一条，也防止总挑同一类）
RECALL_FRONTIER = 0.55

#: 各类事件的基底分量
_KIND_WEIGHT = {
    "制度": 0.30, "关系": 0.22, "学业": 0.18, "人际": 0.16,
    "身体": 0.14, "课堂": 0.08, "生活": 0.04,
}

#: 值得单独加分的标签
_TAG_BONUS = {"制度": 0.10, "冲突": 0.08, "月考": 0.08, "和解": 0.06, "生病": 0.06}


# ---------------------------------------------------------------- 小工具

def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return lo
    if v != v:
        return lo
    return max(lo, min(hi, v))


def _ref_dt(state: WorldState) -> datetime:
    stamp = str(getattr(getattr(state, "meta", None), "last_tick", "") or "")
    if stamp:
        try:
            return datetime.fromisoformat(stamp)
        except ValueError:
            pass
    return datetime.now().replace(microsecond=0)


def _parse_dt(text: Any) -> Optional[datetime]:
    text = str(text or "")
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _sig(entry: MemoryEntry) -> tuple:
    """去重指纹：同一 slot 内的同一句话只留一条。"""
    return (str(entry.at or "")[:16], str(entry.slot or ""), str(entry.text or "")[:24])


def _sig_of_event(ev: LifeEvent) -> tuple:
    return (str(ev.at or "")[:16], str(ev.slot or ""), str(ev.text or "")[:24])


def _mid(ev: LifeEvent) -> str:
    """稳定的记忆 id：同一个事件重复 record 得到同一个 id。"""
    key = "%s|%s|%s" % (ev.at or "", ev.slot or "", str(ev.text or "")[:48])
    return "m%09d" % (seed_int(key) % 10 ** 9)


def _body(state: WorldState) -> Dict[str, float]:
    """事件发生时的身体快照——日后回引可以带「那天你还困得不行」。"""
    n = getattr(state, "needs", None)
    if n is None:
        return {}
    return {
        "sleep_debt": round(float(getattr(n, "sleep_debt", 0.0)), 3),
        "fatigue": round(float(getattr(n, "fatigue", 0.0)), 3),
        "mood": round(float(getattr(n, "mood", 0.0)), 3),
        "focus": round(float(getattr(n, "focus", 0.0)), 3),
        "stress": round(float(getattr(n, "stress", 0.0)), 3),
    }


# ---------------------------------------------------------------- 重要性

def importance(ev: LifeEvent) -> float:
    """事件重要性 0..1：情绪强度 + 类型 + 是否涉及人 + 是否制度事件 + 权重。"""
    valence = abs(_clamp(getattr(ev, "valence", 0.0) or 0.0, -1.0, 1.0))
    kind = str(getattr(ev, "kind", "") or "生活")
    score = 0.34 * valence + _KIND_WEIGHT.get(kind, 0.06)
    if getattr(ev, "actors", None):
        score += 0.12                       # 涉及具体的人，更值得记住
    for tag in (getattr(ev, "tags", None) or []):
        score += _TAG_BONUS.get(str(tag), 0.0)
    try:
        weight = float(getattr(ev, "weight", 1.0) or 1.0)
    except (TypeError, ValueError):
        weight = 1.0
    score += 0.08 * min(2.0, max(0.0, weight))
    return round(min(1.0, score), 3)


# ---------------------------------------------------------------- 沉淀

def _enforce_cap(state: WorldState) -> None:
    """把回忆总量压到 MEMORY_CAP 以内，并先把 pin 名额压到 PIN_BUDGET。

    就地改写 `state.memory`（不换列表对象），保证持引用的人看到的还是同一份。
    """
    mem = state.memory
    pinned = [m for m in mem if m.pinned]
    if len(pinned) > PIN_BUDGET:
        ordered = sorted(pinned, key=lambda m: (str(m.at or ""), str(m.id or "")))
        for old in ordered[: len(pinned) - PIN_BUDGET]:
            old.pinned = False
        pinned = [m for m in mem if m.pinned]
    if len(mem) <= MEMORY_CAP:
        return
    others = [m for m in mem if not m.pinned]
    keep = max(0, MEMORY_CAP - len(pinned))
    others = others[-keep:] if keep > 0 else []
    mem[:] = sorted(pinned + others, key=lambda m: (str(m.at or ""), str(m.id or "")))


def record(state: WorldState, events: Optional[Sequence[LifeEvent]]) -> List[MemoryEntry]:
    """事件 → 回忆条目。返回真正入库的那些（低分/重复的不会出现）。"""
    out: List[MemoryEntry] = []
    mem = getattr(state, "memory", []) or []
    seen = {_sig(m) for m in mem[-200:]}

    for ev in events or []:
        if not isinstance(ev, LifeEvent):
            continue
        text = str(ev.text or "").strip()
        if not text:
            continue
        sig = _sig_of_event(ev)
        if sig in seen:
            continue
        score = importance(ev)
        if score < SCORE_THRESHOLD:
            continue

        entry = MemoryEntry(
            id=_mid(ev),
            at=str(ev.at or "") or now_iso(),
            slot=str(ev.slot or ""),
            kind=str(ev.kind or "生活"),
            valence=_clamp(getattr(ev, "valence", 0.0) or 0.0, -1.0, 1.0),
            text=text,
            tags=[str(t) for t in (ev.tags or [])],
            actors=[str(a) for a in (ev.actors or [])],
            body=_body(state),
            recall_count=0,
            pinned=score >= PIN_THRESHOLD,
        )
        state.add_memory(entry, cap=MEMORY_CAP)
        _enforce_cap(state)
        seen.add(sig)
        out.append(entry)
    return out


# ---------------------------------------------------------------- 检索

def pick_recall(state: WorldState, r: Any, mood: float,
                kind: Optional[str] = None) -> Optional[MemoryEntry]:
    """挑一条可回引的回忆，并把它标记为「说过一次」。

    `mood` 用 Needs.mood 的口径（0..1）：心情好偏挑positive的，坏偏挑负面的。
    权重 = 时间衰减 × 情绪匹配 × 回引降权 × 钉住加成 × 有多少人参与。
    """
    mem = list(getattr(state, "memory", []) or [])
    if not mem:
        return None
    centered = _clamp(mood, -1.0, 1.0) * 2.0 - 1.0
    ref = _ref_dt(state)

    cands: List[tuple] = []
    for m in mem:
        if kind and m.kind != kind:
            continue
        if not str(m.text or "").strip():
            continue
        at = _parse_dt(m.at)
        age_days = 0.0 if at is None else max(0.0, (ref - at).total_seconds() / 86400.0)
        decay = math.exp(-min(age_days, 3650.0) / RECALL_TAU_DAYS)
        tone = max(0.08, 1.0 + 0.65 * float(m.valence) * centered)
        penalty = RECALL_PENALTY ** max(0, int(m.recall_count))
        weight = decay * tone * penalty
        if m.pinned:
            weight *= 1.15
        weight *= 1.0 + 0.12 * min(2, len(m.actors or []))
        cands.append((m, max(1e-6, weight)))

    if not cands:
        return None
    best = max(w for _, w in cands)
    frontier = [(m, w) for m, w in cands if w >= best * RECALL_FRONTIER]
    if not frontier:                       # 兜底：全被回引过时放开限制
        frontier = cands
    entry = weighted(r, frontier)
    if not isinstance(entry, MemoryEntry):
        return None
    entry.recall_count = int(entry.recall_count) + 1
    return entry


# ---------------------------------------------------------------- 回引骨架

def _human_date(at: str) -> str:
    """把 ISO 时间说成人话：「12月3日」；跨年补「去年」。"""
    dt = _parse_dt(at)
    if dt is None:
        return "那天"
    today = date.today()
    if dt.year != today.year:
        return "去年%d月%d日" % (dt.month, dt.day)
    return "%d月%d日" % (dt.month, dt.day)


def _short_text(text: str, limit: int = 22) -> str:
    """截一段短句，避免整条拖进句子里。"""
    t = " ".join(str(text or "").split())
    if not t:
        return ""
    for sep in ("，", ",", "。", "；", ";", "！", "!"):
        idx = t.find(sep)
        if 0 < idx <= limit:
            t = t[:idx]
            break
    if len(t) > limit:
        t = t[:limit] + "…"
    return t.rstrip("吗呢吧啊")


def recall_line(entry: MemoryEntry) -> str:
    """一句可以直接说出口的骨架；不含 LLM，也不会抛异常。"""
    try:
        day = _human_date(getattr(entry, "at", "") or "")
        ev = _short_text(getattr(entry, "text", "") or "")
        valence = _clamp(getattr(entry, "valence", 0.0) or 0.0, -1.0, 1.0)
    except Exception:
        return "你还记得以前那些事吗"
    if not ev:
        return "你记得%s那天吗" % day
    if valence <= -0.40:
        return "你记得%s那天%s吗，那会儿还挺难受的" % (day, ev)
    if valence >= 0.40:
        return "你记得%s那天%s吗，那天挺开心的" % (day, ev)
    return "你记得%s那天%s吗" % (day, ev)


__all__ = [
    "MEMORY_CAP", "SCORE_THRESHOLD", "PIN_THRESHOLD", "PIN_BUDGET",
    "RECALL_PENALTY", "RECALL_TAU_DAYS", "importance", "record",
    "pick_recall", "recall_line",
]
