# -*- coding: utf-8 -*-
"""早晚安问候：纯逻辑层——时间窗、当日去重账本与冲动事实。

不写死要发出去的句子：这里只产出「刚起床 / 准备睡了」的事实与为什么想说，
具体说不说、怎么说交给 planner（首选）或 LLM（兜底）现场组织，模型都不接时
才用极短的「早安 / 晚安」兜底（见 voice/share.py 的 fallback）。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict

try:
    from ..core import clock as clock_mod
except ImportError:  # pragma: no cover - 单测以插件目录为根
    from core import clock as clock_mod

LEDGER_KEY = "greeting_ledger"
MORNING = "morning"
NIGHT = "night"


def _hhmm_min(text: Any) -> int:
    """"HH:MM" -> 当天分钟数；认不出返回 -1。"""
    s = str(text or "").strip()
    if ":" not in s:
        return -1
    head, _, tail = s.partition(":")
    try:
        h, m = int(head), int(tail[:2])
    except (TypeError, ValueError):
        return -1
    if not (0 <= h <= 24 and 0 <= m < 60):
        return -1
    return h * 60 + m


def wake_minute(now_view: Dict[str, Any], bounds: Dict[str, Any]) -> int:
    """今天几点起（分钟轴）。优先取真实日程第一格「起床」，再退作息参数。"""
    timeline = (now_view or {}).get("timeline")
    if isinstance(timeline, list):
        for row in timeline:
            if isinstance(row, dict) and str(row.get("id") or "") == "wake":
                m = _hhmm_min(row.get("start"))
                if m >= 0:
                    return m
    rhythm_view = (now_view or {}).get("rhythm") or {}
    if isinstance(rhythm_view, dict):
        m = _hhmm_min(rhythm_view.get("wake"))
        if m >= 0:
            return m
    b = bounds or {}
    try:
        w = int(b.get("wake") or 0)
    except (TypeError, ValueError):
        w = 0
    if w > 0:
        return w
    try:
        jitter = int(b.get("wake_jitter") or 0)
    except (TypeError, ValueError):
        jitter = 0
    return int(clock_mod.MORNING_WAKE_BASE) + max(-10, min(10, jitter))


def bedtime_minute(now_view: Dict[str, Any], bounds: Dict[str, Any]) -> int:
    """今晚几点睡（分钟轴，可 >= 1440）；取不到返回 -1。"""
    b = bounds or {}
    try:
        v = int(b.get("bedtime") or 0)
    except (TypeError, ValueError):
        v = 0
    if v > 0:
        return v
    rhythm_view = (now_view or {}).get("rhythm") or {}
    if isinstance(rhythm_view, dict):
        m = _hhmm_min(rhythm_view.get("bedtime"))
        if m >= 0:
            return m
    return -1


def morning_due(now: datetime, now_view: Dict[str, Any], bounds: Dict[str, Any],
                window_minutes: int = 45) -> bool:
    """当前是否落在「刚起床后」的问候窗口里（不含睡着时段）。"""
    if str((now_view or {}).get("kind") or "") == "sleep":
        return False
    minute = now.hour * 60 + now.minute
    wake = wake_minute(now_view, bounds)
    span = max(15, int(window_minutes or 45))
    return wake <= minute < wake + span


def night_bounds(today_bounds: Dict[str, Any], prev_bounds: Dict[str, Any],
                 now: datetime) -> Dict[str, Any]:
    """拼出今晚（含昨夜跨零点段）的窗口参数。

    `bounds(d)` 的 bedtime 是 d 当晚入睡点，awake_until 是 d 凌晨醒到几点。
    所以凌晨 3 点前属于昨夜那一段：bedtime 取昨夜的，awake_until 仍用今天的。
    """
    merged = dict(today_bounds or {})
    if now.hour < 3:
        try:
            prev_bt = int((prev_bounds or {}).get("bedtime") or 0)
        except (TypeError, ValueError):
            prev_bt = 0
        if prev_bt > 0:
            merged["bedtime"] = prev_bt
    return merged


def night_due(now: datetime, now_view: Dict[str, Any], bounds: Dict[str, Any],
              window_minutes: int = 45) -> bool:
    """当前是否落在「入睡前」的问候窗口里（入睡时刻前 window 到前 5 分钟）。

    跨零点时（比如 00:30 睡），凌晨那一小段只对「昨晚还没睡、仍在 awake_until 内」
    生效，避免把第二天凌晨刚熬完夜当成新的一晚。
    """
    if str((now_view or {}).get("kind") or "") == "sleep":
        return False
    bedtime = bedtime_minute(now_view, bounds)
    if bedtime <= 0:
        return False
    span = max(15, int(window_minutes or 45))
    start = bedtime - span
    end = max(start + 1, bedtime - 5)
    minute = now.hour * 60 + now.minute
    if start <= minute < end:
        return True
    if 0 <= minute < 180 and (start <= minute + 1440 < end):
        try:
            awake_until = int((bounds or {}).get("awake_until") or 0)
        except (TypeError, ValueError):
            awake_until = 0
        return minute < awake_until
    return False


def ledger_key(kind: str, now: datetime) -> str:
    """账本里的日期键：晚安按「哪一晚」记，凌晨 3 点前归到前一天晚上，防跨零点重复。"""
    if kind == NIGHT and now.hour < 3:
        return (now.date() - timedelta(days=1)).isoformat()
    return now.date().isoformat()


def done_for(state: Any, kind: str, key: str) -> bool:
    evo = getattr(state, "evolution", None)
    store = evo.get(LEDGER_KEY) if isinstance(evo, dict) else None
    if not isinstance(store, dict):
        return False
    if str(store.get("date") or "") != str(key):
        return False
    done = store.get("done")
    return isinstance(done, list) and kind in done


def mark_done(state: Any, kind: str, key: str) -> None:
    evo = getattr(state, "evolution", None)
    if not isinstance(evo, dict):
        return
    store = evo.get(LEDGER_KEY)
    if not isinstance(store, dict) or str(store.get("date") or "") != str(key):
        store = {"date": str(key), "done": []}
        evo[LEDGER_KEY] = store
    done = store.setdefault("done", [])
    if isinstance(done, list) and kind not in done:
        done.append(kind)


def pick_kind(state: Any, now: datetime, now_view: Dict[str, Any],
              bounds: Dict[str, Any], window_minutes: int = 45) -> str:
    """当前该递哪一种问候；不在窗口或本窗口已递过返回空串。"""
    view = dict(now_view or {})
    # timeline 挂在外层 snapshot["today"] 下时，由调用方塞进 now_view["timeline"]
    kind = ""
    if morning_due(now, view, bounds, window_minutes):
        kind = MORNING
    elif night_due(now, view, bounds, window_minutes):
        kind = NIGHT
    if kind and not done_for(state, kind, ledger_key(kind, now)):
        return kind
    return ""


def build_impulse(kind: str, now_view: Dict[str, Any]) -> Any:
    """把问候做成一股趋势冲动（fact 只写此刻真实状态，不写具体台词）。"""
    try:
        from . import share as share_mod
    except ImportError:  # pragma: no cover - 单测以插件目录为根
        from voice import share as share_mod
    slot_name = str((now_view or {}).get("slot_name") or "").strip()
    doing = ("这会儿在%s" % slot_name) if slot_name else ""
    if kind == NIGHT:
        fact = ("%s，差不多准备睡了" % doing) if doing else "差不多准备睡了"
        why = "临睡前，想主动跟对方道声晚安"
        ref = NIGHT
    else:
        fact = ("早上刚起床，%s" % doing) if doing else "早上刚起床，开始新的一天"
        why = "刚起床，想主动跟对方道个早安"
        ref = MORNING
    return share_mod.Impulse(kind="greeting", why=why, fact=fact, weight=0.9,
                             valence=0.2, ref_id=ref)
