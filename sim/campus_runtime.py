# -*- coding: utf-8 -*-
"""校园阶段运行层：初中 / 高中 / 大学的 24h 时段、课程与生活事件。

对外契约（由 core 引擎/世界层接线，不反向依赖它们）：
- plan_kind(stage, state, date, cfg=None) -> clock.PLAN_*
- slots_for(stage, difficulty, plan, bounds=None) -> tuple[clock.Slot, ...]
- plan_kind_for(state, day, cfg=None) / slots_for_day(state, day, cfg=None)
- generate(state, slot, r, *, stage=None, difficulty=None, in_school=None) -> list[LifeEvent]
- course_for(state, slot, *, stage=None, day=None) -> str

设计约束：
- 只读 state（meta / needs / self_state / recent），不写 state.evolution、meta 或 needs；
- 事件效果走 LifeEvent.meta（与 core/events.py 同一协议），由引擎落地；
- 随机性全部来自传入的 r；未传时按 (seed, day, slot.id) 取确定性流；
- senior 的时段直接委托 core.clock，保证旧存档与旧引擎行为不变。
"""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

try:  # 包内导入
    from ..core import clock
    from ..core import calendar as calendar_mod
    from ..core.models import (
        DIFFICULTY_EASY,
        DIFFICULTY_HARD,
        DIFFICULTY_NORMAL,
        LifeEvent,
        WorldState,
    )
    from ..core.rng import choice, rng_for, seed_int
    from ..core.stages import (
        STAGE_COLLEGE,
        STAGE_JUNIOR,
        STAGE_SENIOR,
        major_for,
        normalize_stage,
        parse_stage,
    )
    from . import campus_data as data
    from . import meals as meals_mod
except ImportError:  # 单测以插件目录为根
    from core import clock
    from core import calendar as calendar_mod
    from core.models import (
        DIFFICULTY_EASY,
        DIFFICULTY_HARD,
        DIFFICULTY_NORMAL,
        LifeEvent,
        WorldState,
    )
    from core.rng import choice, rng_for, seed_int
    from core.stages import (
        STAGE_COLLEGE,
        STAGE_JUNIOR,
        STAGE_SENIOR,
        major_for,
        normalize_stage,
        parse_stage,
    )
    from sim import campus_data as data
    from sim import meals as meals_mod


_Seg = clock._Seg
_ALL_KEYS = ("bedtime", "wake", "awake_until", "evening", "wake_jitter")

# ---------------------------------------------------------------- 时段名与类型

_EXTRA_NAMES: Dict[str, str] = {
    "campus_gap_am": "上午空档",
    "campus_gap_late": "上午空档",
    "campus_gap_pm": "下午空档",
    "campus_free_pm": "下午自由",
    "library_evening": "图书馆时光",
    "after_school": "放学自由",
    "home_evening": "在家·夜里",
    "dorm": "宿舍自由",
    "activity": "兴趣小组·社团",
    "morning_exercise": "早操·晨跑",
    "free_morning": "上午自由",
    "free_forenoon": "上午自由",
    "free_afternoon": "下午自由",
    "free_dusk": "傍晚自由",
    "free_evening": "晚间自由",
    "free_evening2": "晚间自由",
    "free_night": "晚间自由",
    "free_am": "上午自由",
    "free_pm": "下午自由",
    "sleep": "睡眠",
    "sleep_late": "睡眠",
    "arrive": "到校",
    "evening_free": "晚自习前",
}

_EXTRA_KINDS: Dict[str, str] = {
    "campus_gap_am": clock.KIND_FREE,
    "campus_gap_late": clock.KIND_FREE,
    "campus_gap_pm": clock.KIND_FREE,
    "campus_free_pm": clock.KIND_FREE,
    "library_evening": clock.KIND_FREE,
    "dorm": clock.KIND_FREE,
    "sleep": clock.KIND_SLEEP,
    "sleep_late": clock.KIND_SLEEP,
    "activity": clock.KIND_BREAK,
    "morning_exercise": clock.KIND_BREAK,
    "after_school": clock.KIND_FREE,
    "home_evening": clock.KIND_FREE,
    "free_morning": clock.KIND_FREE,
    "free_forenoon": clock.KIND_FREE,
    "free_afternoon": clock.KIND_FREE,
    "free_dusk": clock.KIND_FREE,
    "free_evening": clock.KIND_FREE,
    "free_evening2": clock.KIND_FREE,
    "free_night": clock.KIND_FREE,
    "free_am": clock.KIND_FREE,
    "free_pm": clock.KIND_FREE,
    "evening_free": clock.KIND_FREE,
}


def _slot_name(stage: str, key: str) -> str:
    if stage == STAGE_COLLEGE and key == "sleep_late":
        return "熄灯断电"
    if key in _EXTRA_NAMES:
        return _EXTRA_NAMES[key]
    return clock._NAMES.get(key, key)


def _slot_kind(stage: str, key: str) -> str:
    if key in _EXTRA_KINDS:
        return _EXTRA_KINDS[key]
    return clock._KINDS.get(key, clock.KIND_FREE)


# ---------------------------------------------------------------- 固定时段表

_JUNIOR_FIXED: Dict[Tuple[str, str], Tuple[Tuple[str, str, str], ...]] = {
    (DIFFICULTY_EASY, clock.PLAN_TEACHING): (
        ("sleep", "00:00", "06:50"),
        ("wake", "06:50", "07:15"),
        ("breakfast", "07:15", "07:35"),
        ("commute", "07:35", "07:50"),
        ("arrive", "07:50", "08:10"),
        ("period_1", "08:10", "08:55"),
        ("break_1", "08:55", "09:05"),
        ("period_2", "09:05", "09:50"),
        ("break_big", "09:50", "10:20"),
        ("period_3", "10:20", "11:05"),
        ("break_2", "11:05", "11:15"),
        ("period_4", "11:15", "12:00"),
        ("lunch", "12:00", "12:50"),
        ("nap", "12:50", "14:10"),
        ("prep", "14:10", "14:25"),
        ("period_5", "14:25", "15:10"),
        ("break_3", "15:10", "15:20"),
        ("period_6", "15:20", "16:05"),
        ("break_4", "16:05", "16:15"),
        ("activity", "16:15", "17:00"),
        ("after_school", "17:00", "17:40"),
        ("commute_home", "17:40", "18:10"),
        ("dinner", "18:10", "19:00"),
        ("free_evening", "19:00", "20:30"),
        ("free_evening2", "20:30", "21:30"),
        ("wash", "21:30", "22:00"),
        ("before_sleep", "22:00", "22:40"),
        ("sleep_late", "22:40", "24:00"),
    ),
    (DIFFICULTY_NORMAL, clock.PLAN_TEACHING): (
        ("sleep", "00:00", "06:40"),
        ("wake", "06:40", "07:00"),
        ("breakfast", "07:00", "07:20"),
        ("commute", "07:20", "07:35"),
        ("arrive", "07:35", "07:40"),
        ("morning_study", "07:40", "08:00"),
        ("period_1", "08:00", "08:45"),
        ("break_big", "08:45", "09:05"),
        ("period_2", "09:05", "09:50"),
        ("break_1", "09:50", "10:00"),
        ("period_3", "10:00", "10:45"),
        ("break_2", "10:45", "10:55"),
        ("period_4", "10:55", "11:40"),
        ("lunch", "11:40", "12:30"),
        ("nap", "12:30", "14:00"),
        ("prep", "14:00", "14:15"),
        ("period_5", "14:15", "15:00"),
        ("break_3", "15:00", "15:10"),
        ("period_6", "15:10", "15:55"),
        ("break_4", "15:55", "16:05"),
        ("period_7", "16:05", "16:50"),
        ("after_school", "16:50", "17:30"),
        ("dinner", "17:30", "18:20"),
        ("free_evening", "18:20", "19:00"),
        ("study_1", "19:00", "19:50"),
        ("commute_home", "19:50", "20:20"),
        ("home_evening", "20:20", "21:20"),
        ("wash", "21:20", "21:50"),
        ("before_sleep", "21:50", "22:40"),
        ("sleep_late", "22:40", "24:00"),
    ),
    (DIFFICULTY_HARD, clock.PLAN_TEACHING): (
        ("sleep", "00:00", "06:20"),
        ("wake", "06:20", "06:30"),
        ("morning_exercise", "06:30", "06:50"),
        ("breakfast", "06:50", "07:20"),
        ("morning_study", "07:20", "07:50"),
        ("period_1", "07:50", "08:35"),
        ("break_big", "08:35", "08:55"),
        ("period_2", "08:55", "09:40"),
        ("break_1", "09:40", "09:50"),
        ("period_3", "09:50", "10:35"),
        ("break_2", "10:35", "10:45"),
        ("period_4", "10:45", "11:30"),
        ("lunch", "11:30", "12:20"),
        ("nap", "12:20", "13:50"),
        ("prep", "13:50", "14:05"),
        ("period_5", "14:05", "14:50"),
        ("break_3", "14:50", "15:00"),
        ("period_6", "15:00", "15:45"),
        ("break_4", "15:45", "15:55"),
        ("period_7", "15:55", "16:40"),
        ("after_school", "16:40", "17:30"),
        ("dinner", "17:30", "18:20"),
        ("evening_free", "18:20", "19:00"),
        ("study_1", "19:00", "19:50"),
        ("break_evening", "19:50", "20:00"),
        ("study_2", "20:00", "20:50"),
        ("dorm", "20:50", "21:30"),
        ("wash", "21:30", "22:00"),
        ("before_sleep", "22:00", "22:40"),
        ("sleep_late", "22:40", "24:00"),
    ),
    (DIFFICULTY_HARD, clock.PLAN_WEEKEND_RETURN): (
        ("sleep", "00:00", "07:00"),
        ("wake", "07:00", "07:30"),
        ("breakfast", "07:30", "08:10"),
        ("free_morning", "08:10", "10:00"),
        ("free_forenoon", "10:00", "12:00"),
        ("lunch", "12:00", "12:50"),
        ("nap", "12:50", "14:00"),
        ("free_afternoon", "14:00", "15:00"),
        ("free_dusk", "15:00", "16:30"),
        ("return", "16:30", "17:30"),
        ("dinner", "17:30", "18:20"),
        ("evening_free", "18:20", "19:00"),
        ("study_1", "19:00", "19:50"),
        ("break_evening", "19:50", "20:00"),
        ("study_2", "20:00", "20:50"),
        ("dorm", "20:50", "21:30"),
        ("wash", "21:30", "22:00"),
        ("before_sleep", "22:00", "22:40"),
        ("sleep_late", "22:40", "24:00"),
    ),
}

_COLLEGE_FIXED: Dict[Tuple[str, str], Tuple[Tuple[str, str, str], ...]] = {
    (DIFFICULTY_EASY, clock.PLAN_TEACHING): (
        ("sleep", "00:00", "07:40"),
        ("wake", "07:40", "08:10"),
        ("breakfast", "08:10", "08:40"),
        ("campus_gap_am", "08:40", "09:00"),
        ("period_1", "09:00", "09:45"),
        ("break_1", "09:45", "09:55"),
        ("period_2", "09:55", "10:40"),
        ("campus_gap_late", "10:40", "12:00"),
        ("lunch", "12:00", "12:50"),
        ("nap", "12:50", "14:10"),
        ("campus_gap_pm", "14:10", "14:30"),
        ("period_3", "14:30", "15:15"),
        ("break_2", "15:15", "15:25"),
        ("period_4", "15:25", "16:10"),
        ("campus_free_pm", "16:10", "17:40"),
        ("dinner", "17:40", "18:30"),
        ("free_evening", "18:30", "19:30"),
        ("library_evening", "19:30", "21:00"),
        ("free_night", "21:00", "22:20"),
        ("wash", "22:20", "22:50"),
        ("before_sleep", "22:50", "23:30"),
        ("sleep_late", "23:30", "24:00"),
    ),
    (DIFFICULTY_NORMAL, clock.PLAN_TEACHING): (
        ("sleep", "00:00", "07:10"),
        ("wake", "07:10", "07:35"),
        ("breakfast", "07:35", "08:00"),
        ("period_1", "08:00", "08:45"),
        ("break_1", "08:45", "08:55"),
        ("period_2", "08:55", "09:40"),
        ("campus_gap_am", "09:40", "10:20"),
        ("period_3", "10:20", "11:05"),
        ("campus_gap_late", "11:05", "12:00"),
        ("lunch", "12:00", "12:50"),
        ("nap", "12:50", "14:10"),
        ("campus_gap_pm", "14:10", "14:30"),
        ("period_4", "14:30", "15:15"),
        ("break_2", "15:15", "15:25"),
        ("period_5", "15:25", "16:10"),
        ("campus_free_pm", "16:10", "17:40"),
        ("dinner", "17:40", "18:30"),
        ("free_evening", "18:30", "19:30"),
        ("library_evening", "19:30", "21:00"),
        ("free_night", "21:00", "22:20"),
        ("wash", "22:20", "22:50"),
        ("before_sleep", "22:50", "23:30"),
        ("sleep_late", "23:30", "24:00"),
    ),
    (DIFFICULTY_HARD, clock.PLAN_TEACHING): (
        ("sleep", "00:00", "07:00"),
        ("wake", "07:00", "07:25"),
        ("breakfast", "07:25", "08:00"),
        ("period_1", "08:00", "08:45"),
        ("break_1", "08:45", "08:55"),
        ("period_2", "08:55", "09:40"),
        ("break_2", "09:40", "09:50"),
        ("period_3", "09:50", "10:35"),
        ("campus_gap_am", "10:35", "10:55"),
        ("period_4", "10:55", "11:40"),
        ("lunch", "11:40", "12:30"),
        ("nap", "12:30", "14:00"),
        ("prep", "14:00", "14:15"),
        ("period_5", "14:15", "15:00"),
        ("break_3", "15:00", "15:10"),
        ("period_6", "15:10", "15:55"),
        ("campus_free_pm", "15:55", "17:40"),
        ("dinner", "17:40", "18:30"),
        ("free_evening", "18:30", "19:30"),
        ("library_evening", "19:30", "21:00"),
        ("free_night", "21:00", "22:20"),
        ("wash", "22:20", "22:50"),
        ("before_sleep", "22:50", "23:30"),
        ("sleep_late", "23:30", "24:00"),
    ),
}


# ---------------------------------------------------------------- 工具

def _to_date(day: Any) -> date:
    if isinstance(day, datetime):
        return day.date()
    if isinstance(day, date):
        return day
    if isinstance(day, str):
        try:
            return date.fromisoformat(day[:10])
        except ValueError:
            pass
    return date.today()


def _int_or_none(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _bounds_get(bounds: Any, key: str) -> Optional[int]:
    if bounds is None:
        return None
    if isinstance(bounds, Mapping):
        return _int_or_none(bounds.get(key))
    return _int_or_none(getattr(bounds, key, None))


def _state_difficulty(state: Any) -> str:
    if state is None:
        return DIFFICULTY_NORMAL
    if isinstance(state, Mapping):
        raw = state.get("difficulty")
        if raw is None and isinstance(state.get("meta"), Mapping):
            raw = state["meta"].get("difficulty")
        return clock.normalize_difficulty(raw)
    meta = getattr(state, "meta", None)
    raw = getattr(meta, "difficulty", None) if meta is not None else None
    if raw is None:
        raw = getattr(state, "difficulty", None)
    return clock.normalize_difficulty(raw)


def _valid_stage(raw: Any) -> Optional[str]:
    """只认能解析成三学段之一的值；None/脏值继续看下一个候选字段。"""
    return parse_stage(raw)


def _state_stage(state: Any) -> str:
    if state is None:
        return STAGE_SENIOR
    candidates: List[Any] = []
    if isinstance(state, Mapping):
        career = state.get("career")
        if isinstance(career, Mapping):
            candidates.append(career.get("stage"))
        candidates.append(state.get("stage"))
        evo = state.get("evolution")
        if isinstance(evo, Mapping):
            record = evo.get("student_stage")
            candidates.append(record.get("stage") if isinstance(record, Mapping) else record)
            if not isinstance(record, Mapping):
                candidates.append(evo.get("stage"))
        meta = state.get("meta")
        if isinstance(meta, Mapping):
            candidates.append(meta.get("stage") or meta.get("school_stage"))
    else:
        career = getattr(state, "career", None)
        candidates.append(getattr(career, "stage", None) if career is not None else None)
        candidates.append(getattr(state, "stage", None))
        evo = getattr(state, "evolution", None)
        if isinstance(evo, dict):
            record = evo.get("student_stage")
            if isinstance(record, dict):
                candidates.append(record.get("stage"))
            else:
                candidates.append(record)
                candidates.append(evo.get("stage"))
        meta = getattr(state, "meta", None)
        if meta is not None:
            candidates.append(getattr(meta, "stage", None))
            candidates.append(getattr(meta, "school_stage", None))
    for raw in candidates:
        st = _valid_stage(raw)
        if st is not None:
            return st
    return STAGE_SENIOR


def _state_seed(state: Any) -> int:
    try:
        meta = getattr(state, "meta", None)
        return int(getattr(meta, "seed", 0) or 0)
    except (TypeError, ValueError):
        return 0


def stage_of_state(state: Any) -> str:
    """公开只读学段解析：career.stage / evolution.student_stage / meta 别名归一。"""
    return _state_stage(state)


def _state_day(state: Any) -> date:
    meta = getattr(state, "meta", None)
    stamp = str(getattr(meta, "last_tick", "") or "")
    return _to_date(stamp) if stamp else date.today()


def _clamp01(v: float) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return 0.0
    if v != v:
        return 0.0
    return max(0.0, min(1.0, v))


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


# ---------------------------------------------------------------- 计划种类

def plan_kind(stage: Any, state: Any = None, day: Any = None, cfg: Any = None) -> str:
    """按学段/难度/日期给出 clock.PLAN_*。

    兼容两种调用：plan_kind(stage, state, date[, cfg]) 与 plan_kind(state, date[, cfg])。
    - senior：沿用 calendar.day_plan_kind（含假期/困难档周日晚返校）。
    - junior：同样沿用 calendar 的校历规则，只是时段表由本模块重解释。
    - college：周一至周五教学日；周末、节假日、学期外一律 PLAN_WEEKEND（开放自由）。
    """
    if not isinstance(stage, str) and isinstance(state, (date, datetime)):
        # (state, day, cfg)
        real_state = stage
        real_day = state
        real_cfg = day if cfg is None else cfg
        stage = _state_stage(real_state)
        state = real_state
        day = real_day
        cfg = real_cfg
    st = normalize_stage(stage)
    d = _to_date(day)
    if st == STAGE_COLLEGE:
        if d.weekday() >= 5 or calendar_mod.holiday_name(d) or calendar_mod.outside_semester(d):
            return clock.PLAN_WEEKEND
        return clock.PLAN_TEACHING
    # junior / senior：校历规则一致，困难档周日 PLAN_WEEKEND_RETURN
    if cfg is not None:
        return calendar_mod.day_plan_kind(d, state, cfg)
    return calendar_mod.day_plan_kind(d, state)


def plan_kind_for(state: Any, day: Any, cfg: Any = None) -> str:
    return plan_kind(_state_stage(state), state, day, cfg)


# ---------------------------------------------------------------- 时段表生成

def _spec_to_segs(spec: Sequence[Tuple[str, str, str]]) -> List[Any]:
    return [
        _Seg(key, clock._parse_hm(start), clock._parse_hm(end))
        for key, start, end in spec
    ]


def _append(segs: List[Any], key: str, start: int, end: int) -> None:
    start, end = int(start), int(end)
    if end > start:
        segs.append(_Seg(key, start, end))


def _split_span(segs: List[Any], start: int, end: int, keys: Sequence[str]) -> None:
    span = int(end) - int(start)
    if span <= 0 or not keys:
        return
    n = len(keys)
    while n > 1 and span < 25 * n:
        n -= 1
    for i in range(n):
        a = int(start) + int(round(span * i / float(n)))
        b = int(start) + int(round(span * (i + 1) / float(n)))
        _append(segs, keys[i], a, b)


def _weekend_segs(stage: str, diff: str, bounds: Any) -> List[Any]:
    """周末/假期：只有吃饭睡觉是锚，其余全是自由时间；大学保留 23:30 断电。"""
    if stage == STAGE_COLLEGE:
        default_wake = {DIFFICULTY_EASY: 9 * 60, DIFFICULTY_NORMAL: 8 * 60 + 30, DIFFICULTY_HARD: 8 * 60}.get(diff, 8 * 60 + 30)
        default_bed = 23 * 60 + 30
        bed_lo, bed_hi = 21 * 60 + 30, 24 * 60
    else:
        default_wake = {DIFFICULTY_EASY: 8 * 60, DIFFICULTY_NORMAL: 7 * 60 + 50, DIFFICULTY_HARD: 7 * 60 + 30}.get(diff, 7 * 60 + 50)
        default_bed = 22 * 60 + 40
        bed_lo, bed_hi = 21 * 60, 24 * 60
    wake = _bounds_get(bounds, "wake")
    if wake is None:
        wake = default_wake
    wake = max(6 * 60 + 30, min(10 * 60 + 30, int(wake)))
    bed = _bounds_get(bounds, "bedtime")
    if bed is None:
        bed = default_bed
    bed = max(bed_lo, min(bed_hi, int(bed)))
    if bed <= wake + 8 * 60:
        bed = min(bed_hi, wake + 13 * 60)
    segs: List[Any] = []
    _append(segs, "sleep", 0, wake)
    _append(segs, "wake", wake, wake + 30)
    _append(segs, "breakfast", wake + 30, wake + 70)
    _split_span(segs, wake + 70, 12 * 60, ("free_morning", "free_forenoon"))
    _append(segs, "lunch", 12 * 60, 12 * 60 + 50)
    _append(segs, "nap", 12 * 60 + 50, 14 * 60)
    _split_span(segs, 14 * 60, 17 * 60 + 30, ("free_afternoon", "free_dusk"))
    _append(segs, "dinner", 17 * 60 + 30, 18 * 60 + 20)
    tail_start = max(18 * 60 + 40, bed - 70)
    if stage == STAGE_COLLEGE:
        _split_span(segs, 18 * 60 + 20, tail_start, ("free_evening", "free_evening2", "free_night"))
    else:
        _split_span(segs, 18 * 60 + 20, tail_start, ("free_evening", "free_evening2"))
    _append(segs, "wash", tail_start, tail_start + 30)
    _append(segs, "before_sleep", tail_start + 30, bed)
    _append(segs, "sleep_late", bed, 24 * 60)
    return segs


def _apply_bounds_to_segs(segs: List[Any], bounds: Any, *, allow_bedtime: bool = True) -> List[Any]:
    """把晚睡边界落进表里；清晨的 wake_jitter 已在 morning_segments 中使用。"""
    if allow_bedtime:
        bed = _bounds_get(bounds, "bedtime")
        if bed is not None:
            bed = max(20 * 60 + 30, min(24 * 60, int(bed)))
            segs = clock._set_sleep_onset(segs, bed)
    awake = _bounds_get(bounds, "awake_until")
    if awake:
        cut = max(0, min(24 * 60, int(awake)))
        if cut > 0:
            segs = clock._apply_edit(segs, 0, cut, "free_night")
    return segs


def _build_slots(stage: str, segs: Sequence[Any]) -> Tuple[clock.Slot, ...]:
    ordered = sorted(segs, key=lambda s: s.start_min)
    seen: Dict[str, int] = {}
    slots: List[clock.Slot] = []
    for index, seg in enumerate(ordered):
        n = seen.get(seg.key, 0) + 1
        seen[seg.key] = n
        sid = seg.key if n == 1 else "%s_%d" % (seg.key, n)
        slots.append(
            clock.Slot(
                id=sid,
                name=_slot_name(stage, seg.key),
                start=clock._fmt_hm(seg.start_min),
                end=clock._fmt_hm(seg.end_min),
                kind=_slot_kind(stage, seg.key),
                index=index,
            )
        )
    return tuple(slots)


def _senior_slots(diff: str, plan: str, bounds: Any) -> Tuple[clock.Slot, ...]:
    kwargs: Dict[str, Any] = {}
    for key in _ALL_KEYS:
        val = _bounds_get(bounds, key)
        if key == "evening":
            if bounds is not None:
                raw = bounds.get("evening") if isinstance(bounds, Mapping) else getattr(bounds, "evening", None)
                if raw is not None:
                    kwargs["evening"] = str(raw)
            continue
        if val is not None:
            kwargs[key] = val
    return tuple(clock.slots_for_kind(plan, diff, **kwargs))


def slots_for(stage: Any, difficulty: Any = None, plan: Any = None, bounds: Any = None) -> Tuple[clock.Slot, ...]:
    """生成当天完整 24h 时段表（tuple[clock.Slot, ...]）。

    标准调用：slots_for(stage, difficulty, plan, bounds=None)
    也接受：slots_for(state, day, cfg=None)（等价于 slots_for_day）。
    - senior 委托 clock.slots_for_kind，完全保留旧行为；
    - junior / college 使用本模块的阶段表，仍保证 00:00-24:00 平铺、id 唯一。
    """
    if not isinstance(stage, str) and isinstance(difficulty, (date, datetime)):
        return slots_for_day(stage, difficulty, plan)
    st = normalize_stage(stage)
    diff = clock.normalize_difficulty(difficulty)
    plan_key = plan if plan in clock.PLAN_KINDS else clock.PLAN_WEEKEND
    if st == STAGE_COLLEGE and isinstance(bounds, Mapping):
        # 熄灯断电是宿舍的硬边界，独立于个人打算几点睡。把外部晚睡决定
        # 截在 23:30，并丢掉「昨夜熬到几点」对零点的覆盖；否则断电段会被自由段吞掉。
        clamped = dict(bounds)
        raw_bed = _bounds_get(bounds, "bedtime")
        clamped["bedtime"] = min(int(raw_bed), 23 * 60 + 30) if raw_bed is not None else 23 * 60 + 30
        clamped.pop("awake_until", None)
        bounds = clamped
    if st == STAGE_SENIOR:
        return _senior_slots(diff, plan_key, bounds)
    if st == STAGE_JUNIOR:
        if plan_key == clock.PLAN_TEACHING:
            old = _spec_to_segs(_JUNIOR_FIXED[(diff, clock.PLAN_TEACHING)])
            drop = {"sleep", "wake", "breakfast", "commute", "arrive", "morning_exercise"}
            rest = [s for s in old if s.start_min >= clock.SCHOOL_ARRIVAL_MIN and s.key not in drop]
            segs = clock.morning_segments(st, diff, _bounds_get(bounds, "wake_jitter"))
            if rest:
                _append(segs, "free_morning", segs[-1].end_min, rest[0].start_min)
                segs.extend(rest)
            segs = _apply_bounds_to_segs(segs, bounds)
        elif plan_key == clock.PLAN_WEEKEND_RETURN:
            segs = _spec_to_segs(_JUNIOR_FIXED[(DIFFICULTY_HARD, clock.PLAN_WEEKEND_RETURN)])
            segs = _apply_bounds_to_segs(segs, bounds)
        else:
            segs = _weekend_segs(st, diff, bounds)
            segs = _apply_bounds_to_segs(segs, bounds, allow_bedtime=False)
        return _build_slots(st, segs)
    # college
    if plan_key == clock.PLAN_TEACHING:
        old = _spec_to_segs(_COLLEGE_FIXED[(diff, clock.PLAN_TEACHING)])
        drop = {"sleep", "wake", "breakfast", "commute", "arrive", "morning_exercise"}
        rest = [s for s in old if s.start_min >= clock.SCHOOL_ARRIVAL_MIN and s.key not in drop]
        segs = clock.morning_segments(st, diff, _bounds_get(bounds, "wake_jitter"))
        if rest:
            _append(segs, "free_morning", segs[-1].end_min, rest[0].start_min)
            segs.extend(rest)
        segs = _apply_bounds_to_segs(segs, bounds)
    else:
        # 大学周末/节假日/开放日：PLAN_WEEKEND_RETURN 也按开放周末处理
        segs = _weekend_segs(st, diff, bounds)
        segs = _apply_bounds_to_segs(segs, bounds, allow_bedtime=False)
    return _build_slots(st, segs)


def slots_for_day(state: Any, day: Any, cfg: Any = None) -> Tuple[clock.Slot, ...]:
    """引擎接线入口：自动读取 state 的学段/难度与当天计划。"""
    st = _state_stage(state)
    diff = _state_difficulty(state)
    if cfg is not None:
        # cfg 可能带 difficulty（WorldMeta / dict / 配置对象）
        raw = None
        if isinstance(cfg, Mapping):
            raw = cfg.get("difficulty")
        else:
            raw = getattr(cfg, "difficulty", None)
            if raw is None and getattr(cfg, "meta", None) is not None:
                raw = getattr(cfg.meta, "difficulty", None)
        if raw is not None:
            diff = clock.normalize_difficulty(raw)
    d = _to_date(day)
    plan = plan_kind_for(state, d, cfg)
    bounds: Any = None
    try:
        from core import rhythm as rhythm_mod  # type: ignore
        bounds = rhythm_mod.bounds(state, d, cfg)
    except Exception:
        try:
            from ..core import rhythm as rhythm_mod  # type: ignore
            bounds = rhythm_mod.bounds(state, d, cfg)
        except Exception:
            bounds = None
    return slots_for(st, diff, plan, bounds=bounds)


# ---------------------------------------------------------------- 课程名（专业/选修/学科）

_MAJOR_COURSES: Dict[str, Tuple[str, ...]] = {
    "计算机科学与技术": ("数据结构与算法", "操作系统", "计算机网络", "数据库原理", "C++程序设计", "离散数学"),
    "软件工程": ("软件工程导论", "面向对象程序设计", "软件测试", "数据库系统", "人机交互", "设计模式"),
    "电子信息工程": ("电路分析", "模拟电子技术", "数字电路", "信号与系统", "单片机原理", "通信原理"),
    "临床医学": ("系统解剖学", "生理学", "病理学", "药理学", "诊断学", "内科学"),
    "口腔医学": ("口腔解剖生理学", "口腔组织病理学", "牙体牙髓病学", "口腔修复学", "口腔正畸学", "口腔颌面外科学"),
    "护理学": ("基础护理学", "内科护理学", "外科护理学", "妇产科护理学", "急危重症护理学", "护理心理学"),
    "药学": ("药物化学", "药剂学", "药理学", "药物分析", "生药学", "临床药学"),
    "法学": ("法理学", "宪法学", "民法总论", "刑法学", "民事诉讼法", "国际法"),
    "汉语言文学": ("现代汉语", "古代汉语", "中国古代文学", "中国现当代文学", "文学概论", "外国文学"),
    "新闻学": ("新闻学概论", "新闻采访与写作", "传播学原理", "媒介伦理与法规", "新媒体编辑", "新闻摄影"),
    "英语": ("综合英语", "英语听力", "英语口语", "翻译理论与实践", "英美文学", "跨文化交际"),
    "会计学": ("基础会计", "中级财务会计", "成本会计", "审计学", "财务管理", "税法"),
    "金融学": ("微观经济学", "宏观经济学", "货币银行学", "证券投资学", "公司金融", "计量经济学"),
    "机械工程": ("工程制图", "理论力学", "材料力学", "机械原理", "机械设计", "机械制造技术基础"),
    "建筑学": ("建筑设计基础", "建筑构造", "中外建筑史", "建筑物理", "城市设计", "建筑结构"),
    "化学": ("无机化学", "有机化学", "分析化学", "物理化学", "仪器分析", "化工原理"),
    "数学与应用数学": ("数学分析", "高等代数", "解析几何", "常微分方程", "复变函数", "实变函数"),
    "心理学": ("普通心理学", "发展心理学", "实验心理学", "心理统计学", "社会心理学", "心理咨询与治疗"),
    "视觉传达设计": ("平面构成", "色彩构成", "字体设计", "标志设计", "包装设计", "品牌视觉设计"),
    "音乐学": ("乐理与视唱练耳", "和声学", "中国音乐史", "西方音乐史", "曲式与作品分析", "合唱与指挥"),
    "天文学": ("天文学导论", "天体物理", "恒星物理", "星系天文学", "天体力学基础", "观测天文学"),
    "电气工程及其自动化": ("电路原理", "模拟电子技术", "数字电子技术", "电机学", "电力电子技术", "电力系统分析"),
    "土木工程": ("材料力学", "结构力学", "土力学", "钢筋混凝土结构", "房屋建筑学", "土木工程施工"),
    "自动化": ("自动控制原理", "现代控制理论", "传感器与检测技术", "过程控制系统", "运动控制", "嵌入式系统"),
    "数据科学与大数据技术": ("数据结构与算法", "大数据技术原理", "分布式系统", "数据挖掘", "机器学习基础", "统计计算"),
    "物理学": ("力学", "电磁学", "热学", "光学", "量子力学", "理论力学"),
    "生物科学": ("普通生物学", "生物化学", "分子生物学", "细胞生物学", "遗传学", "生态学"),
    "历史学": ("中国古代史", "中国近现代史", "世界古代史", "世界近现代史", "史学概论", "考古学概论"),
    "哲学": ("哲学导论", "中国哲学史", "西方哲学史", "逻辑学", "伦理学", "美学原理"),
    "日语": ("基础日语", "高级日语", "日语听力", "日语会话", "日本文学选读", "中日翻译理论与实践"),
    "教育学": ("教育学原理", "教育心理学", "中国教育史", "外国教育史", "课程与教学论", "班级管理"),
    "工商管理": ("管理学原理", "组织行为学", "市场营销学", "企业战略管理", "人力资源管理", "运营管理"),
    "中医学": ("中医基础理论", "中医诊断学", "中药学", "方剂学", "中医内科学", "针灸推拿学"),
    "数字媒体艺术": ("数字媒体艺术概论", "数字图像处理", "三维动画设计", "交互媒体设计", "游戏美术基础", "影视后期合成"),
    "环境工程": ("环境工程原理", "水污染控制工程", "大气污染控制工程", "固体废物处理", "环境监测", "环境影响评价"),
    "统计学": ("概率论基础", "数理统计", "应用回归分析", "多元统计分析", "时间序列分析", "抽样技术"),
}

_COLLEGE_PUBLIC = (
    "高等数学", "大学英语", "线性代数", "概率论与数理统计",
    "思想道德与法治", "大学体育", "大学物理", "程序设计基础",
)
_COLLEGE_ELECTIVES = (
    "心理学导论", "中国现当代文学赏析", "电影鉴赏", "摄影基础",
    "公共演讲", "人工智能通识", "创业管理", "世界音乐", "书法艺术", "葡萄酒文化",
)
_JUNIOR_SUBJECTS = ("语文", "数学", "英语", "物理", "化学", "生物", "道法", "历史", "地理", "体育", "音乐", "美术", "信息")
_SENIOR_SUBJECTS = ("语文", "数学", "英语", "物理", "化学", "生物", "政治", "历史", "地理", "体育", "音乐", "美术", "信息")


def _state_major(state: Any, stage: str) -> str:
    career = getattr(state, "career", None)
    meta = getattr(state, "meta", None)
    evo = getattr(state, "evolution", None)
    record = evo.get("student_stage") if isinstance(evo, dict) else None
    candidates = (
        getattr(career, "major", None),
        getattr(state, "major", None),
        getattr(meta, "major", None),
        record.get("major") if isinstance(record, dict) else None,
        evo.get("major") if isinstance(evo, dict) else None,
    )
    for val in candidates:
        if isinstance(val, str) and val.strip():
            return val.strip()
    grade = getattr(career, "grade", None)
    if grade is None and isinstance(record, dict):
        grade = record.get("grade")
    if grade is None:
        grade = getattr(state, "grade", None)
    grade = grade or 1
    return major_for(_state_seed(state), stage, grade, "")


def course_for(state: Any, slot: Any, *, stage: Any = None, day: Any = None) -> str:
    """给 class 时段一个稳定的课程名；非上课时段返回空串。

    college：按专业/公共课/选修混合抽取（专业 60%，公共 25%，选修 15%），
    同一 seed、日期、slot.id 恒定；junior/senior：从该学段学科池抽取。
    只做课程名替换参考，不修改 timetable 或 state。
    """
    if slot is None:
        return ""
    sid = str(getattr(slot, "id", "") or "")
    kind = str(getattr(slot, "kind", "") or "")
    if kind != clock.KIND_CLASS and not sid.startswith("period_"):
        return ""
    st = normalize_stage(stage if stage is not None else _state_stage(state))
    seed = _state_seed(state)
    d = _to_date(day if day is not None else _state_day(state))
    period = getattr(slot, "period", None) or 1
    if st == STAGE_COLLEGE:
        major = _state_major(state, st)
        courses = _MAJOR_COURSES.get(major, ())
        idx = seed_int("campus-course", seed, d.isoformat(), sid, period)
        roll = idx % 100
        pick = (idx // 100)
        if courses and roll < 60:
            return courses[pick % len(courses)]
        if roll < 85:
            return _COLLEGE_PUBLIC[pick % len(_COLLEGE_PUBLIC)]
        return _COLLEGE_ELECTIVES[pick % len(_COLLEGE_ELECTIVES)]
    pool = _JUNIOR_SUBJECTS if st == STAGE_JUNIOR else _SENIOR_SUBJECTS
    idx = seed_int("campus-course", seed, d.isoformat(), sid, period)
    return pool[idx % len(pool)]


# ---------------------------------------------------------------- 事件生成

_STAGE_TAG = {STAGE_JUNIOR: "初中", STAGE_SENIOR: "高中", STAGE_COLLEGE: "大学"}
_PLACE = {STAGE_JUNIOR: "校园", STAGE_SENIOR: "校园", STAGE_COLLEGE: "校园"}


def _recent_texts(state: Any) -> set:
    out = set()
    recent = getattr(state, "recent", None) or []
    if isinstance(recent, list):
        for row in recent:
            if isinstance(row, Mapping):
                text = row.get("text")
                if text:
                    out.add(str(text))
    return out


def _interest(state: Any, r: Any) -> str:
    try:
        ss = getattr(state, "self_state", None)
        top = ss.top_interests(1) if ss is not None else []
        if top and top[0][1] > 0:
            return str(top[0][0])
    except Exception:
        pass
    return choice(r, data.JUNIOR_HOBBIES)


def _format_text(template: str, r: Any, state: Any, stage: str) -> str:
    if "{" not in template:
        return template
    friends = data.JUNIOR_FRIENDS if stage != STAGE_COLLEGE else data.COLLEGE_ROOMMATES
    friend = choice(r, friends)
    roommate = choice(r, data.COLLEGE_ROOMMATES)
    interest = _interest(state, r)
    return template.format(friend=friend, roommate=roommate, interest=interest)


def _pick_text(r: Any, pool: Sequence[str], used: set, state: Any, stage: str) -> str:
    candidates: List[str] = []
    for tpl in pool:
        text = _format_text(tpl, r, state, stage)
        if text not in used:
            candidates.append(text)
    if not candidates:
        for tpl in pool:
            candidates.append(_format_text(tpl, r, state, stage))
    if not candidates:
        return ""
    text = choice(r, candidates)
    used.add(text)
    return text


def _pick_entry(r: Any, entries: Sequence[Tuple[str, str, float, float]], used: set, state: Any, stage: str):
    candidates = []
    for entry in entries:
        text = _format_text(entry[0], r, state, stage)
        if text not in used:
            candidates.append((text, entry))
    if not candidates:
        candidates = [(_format_text(entry[0], r, state, stage), entry) for entry in entries]
    text, entry = choice(r, candidates)
    used.add(text)
    return text, str(entry[1]), float(entry[2]), float(entry[3])


def _tier_stress(diff: str, base: float) -> float:
    """easy 为负（放松），normal 温和，hard 略高但始终克制。"""
    if diff == DIFFICULTY_EASY:
        return round(-base * 0.40, 4)
    if diff == DIFFICULTY_HARD:
        return round(base * 1.20, 4)
    return round(base * 0.80, 4)


def _relief(diff: str, base: float) -> float:
    """休息/兴趣/吃饭的减压量：easy 最多，normal 次之，hard 仍保留一点。"""
    if diff == DIFFICULTY_EASY:
        return round(-base * 1.15, 4)
    if diff == DIFFICULTY_HARD:
        return round(-base * 0.80, 4)
    return round(-base, 4)


def _at_str(state: Any) -> str:
    meta = getattr(state, "meta", None)
    stamp = str(getattr(meta, "last_tick", "") or "")
    if stamp and "T" in stamp:
        return stamp
    if stamp and len(stamp) >= 10:
        # date-only / "YYYY-MM-DD HH:MM:SS" 都归一成确定性的 ISO 时间，避免混入墙钟。
        return stamp[:10] + "T" + (stamp[11:19] if len(stamp) >= 19 else "00:00:00")
    return _state_day(state).isoformat() + "T00:00:00"


def _base_meta(state: Any, slot: Any, stage: str, category: str, in_school: bool, place: str) -> Dict[str, Any]:
    meta = getattr(state, "meta", None)
    day_key = str(getattr(meta, "last_tick", "") or "")[:10] or _state_day(state).isoformat()
    info = {
        "stage": stage,
        "slot_id": str(getattr(slot, "id", "") or ""),
        "slot_name": str(getattr(slot, "name", "") or ""),
        "category": category,
        "place": place,
        "day": day_key,
        "tone": "轻松" if stage == STAGE_COLLEGE else "青春日常",
    }
    meta_out: Dict[str, Any] = {"campus": info}
    if not in_school:
        meta_out["home"] = True
    return meta_out


def _place_of(stage: str, category: str, in_school: bool) -> str:
    if category == "blackout":
        return "宿舍"
    if not in_school:
        return "宿舍" if stage == STAGE_COLLEGE and category in ("wake", "night", "free", "dorm") else "校外/家里"
    if category == "meal":
        return "食堂"
    if category in ("class", "study", "library"):
        return "教室/图书馆"
    return "校园"


def _plan_for_scene(state: Any, stage: str) -> str:
    """取当前校园日计划；仅用于选对场景，不让异常拖垮事件生成。"""
    try:
        return plan_kind(stage, state, _state_day(state))
    except Exception:
        return clock.PLAN_TEACHING


def _slot_minute(slot: Any) -> Optional[int]:
    """取时段的开始分钟（0..1439），优先用 Slot.start_min。"""
    raw = getattr(slot, "start_min", None)
    if isinstance(raw, (int, float)):
        return int(raw) % clock.MINUTES_PER_DAY
    text = str(getattr(slot, "start", "") or "").strip()
    try:
        parts = text.split(":")
        return (int(parts[0]) * 60 + int(parts[1])) % clock.MINUTES_PER_DAY
    except (ValueError, IndexError):
        return None


def meal_at_home(state: Any, slot: Any, *, stage: Any = None,
                 difficulty: Any = None, bounds: Optional[Mapping] = None) -> bool:
    """这一顿是否按“不在校”的餐食场景规划（权威口径，供 generate/world 共用）。

    返回 True 时调用 plan_meal(at_home=True)，False 时传 at_home=False。
    对中学这意味着走读在家吃 / 周末假期在家；对大学则是不受住校日常约束的
    时段：周末、夜间（夜宵/晚间餐或 21:30 以后、凌晨 5 点以前）。大学周末
    的 at_home=True 仍可吃食堂或校外小店，并不强迫在家做饭。

    规则按状态日（meta.last_tick 的日期）的校园 PLAN + 学段 + 档位 + 餐段：
      * junior easy  教学日：早饭、晚饭在家，午饭在校；
      * junior normal教学日：早饭在家，午晚饭在校（晚饭后单节晚自习再走读回家）；
      * junior hard  教学日/周六补课：三餐在校；周日 PLAN_WEEKEND_RETURN 早饭、
        午饭在家，傍晚返校后的晚饭在校；
      * 周末/节假日：中学在家；
      * college 教学日：早、午、晚饭在学校作息内（食堂/校外自由选），夜间餐
        及周末按不在校场景；菜色、余额约束和真实味评由 plan_meal 决定。
    stage/difficulty 省略时从 state 读取；bounds 为 rhythm.bounds 的口径，接受
    其中的 bedtime 分钟轴来提前夜间阈值，缺省/非法时用大学常规 23:30。
    """
    if slot is None:
        return False
    st = normalize_stage(stage if stage is not None else (_state_stage(state) if state is not None else None))
    diff = clock.normalize_difficulty(difficulty if difficulty is not None else (_state_difficulty(state) if state is not None else None))
    plan = _plan_for_scene(state, st)
    sid = str(getattr(slot, "id", "") or "")
    if plan == clock.PLAN_WEEKEND:
        return True
    if st == STAGE_COLLEGE:
        name = str(getattr(slot, "name", "") or "")
        low_id = sid.lower()
        if sid == "breakfast":
            # 早起够时间才坐下吃；短早餐是楼下买了带走，不当作校园食堂或家里现做。
            return int(getattr(slot, "minutes", 0) or 0) >= clock.HOME_BREAKFAST_MINUTES
        if any(word in name for word in ("夜宵", "宵夜", "夜间", "半夜", "深夜")) or any(
                word in low_id for word in ("supper", "midnight", "night_snack", "late_night")):
            return True
        minute = _slot_minute(slot)
        if minute is None:
            return False
        bedtime = 23 * 60 + 30
        if isinstance(bounds, Mapping):
            try:
                raw = int(bounds.get("bedtime"))
                bed_clock = raw % clock.MINUTES_PER_DAY
                if raw >= clock.MINUTES_PER_DAY and bed_clock == 0:
                    bed_clock = clock.MINUTES_PER_DAY
                if bed_clock >= 20 * 60:
                    bedtime = bed_clock
            except (TypeError, ValueError):
                pass
        night_after = min(21 * 60 + 30, bedtime)
        # 大学生夜间在宿舍/校外自由解决，不再套白天的学校食堂作息。
        return minute >= night_after or minute < 5 * 60
    if st == STAGE_JUNIOR or st == STAGE_SENIOR:
        if plan == clock.PLAN_WEEKEND_RETURN:
            # 周日傍晚返校后，晚饭和晚自习都在学校。
            return sid != "dinner"
        if st == STAGE_SENIOR:
            # 高中不再把早饭算进「到校后的在校日程」。困难档住宿在校吃；
            # 简单/普通档走读：早饭在家，午晚饭按当天是否已离校判断。
            if diff == DIFFICULTY_HARD:
                return False
            if sid == "breakfast":
                # 足够长才是坐下来在家吃；起迟了在楼下买了路上吃，不是在家场景。
                return int(getattr(slot, "minutes", 0) or 0) >= clock.HOME_BREAKFAST_MINUTES
            if sid == "dinner":
                evening = str(bounds.get("evening") or "") if isinstance(bounds, Mapping) else ""
                minute = _slot_minute(slot)
                return bool(evening == clock.EVENING_LOOSE and minute is not None
                            and minute >= clock.LOOSE_CUT_MIN)
            return False
        if diff == DIFFICULTY_HARD:
            return False  # 寄宿初中的早中晚都在校；短早饭也由学校食堂准备带走。
        if sid == "breakfast":
            return int(getattr(slot, "minutes", 0) or 0) >= clock.HOME_BREAKFAST_MINUTES
        if diff == DIFFICULTY_EASY:
            return sid == "dinner"
        return False
    return False


def _scene_place(state: Any, slot: Any, stage: str, diff: str, category: str, in_school: bool) -> str:
    """叙事里的真实地点。上游的 in_school 对初中表示“仍受在校管理”，
    并不等价于人在教室；这里按学段/档位/时段纠正旁白地点。"""
    sid = str(getattr(slot, "id", "") or "")
    plan = _plan_for_scene(state, stage)
    if stage == STAGE_COLLEGE:
        if sid.startswith("free_night") and category in ("free", "dorm", "night"):
            return "宿舍"
        if category in ("wake", "night", "dorm", "blackout"):
            return "宿舍"
        if category == "nap":
            return "宿舍/教室"
        if category == "free":
            if plan == clock.PLAN_WEEKEND or not in_school:
                return "校外/校内自由安排"
            if sid in ("campus_gap_am", "campus_gap_late", "campus_gap_pm"):
                return "校园"
            return "校园及周边"
        if category == "library":
            return "图书馆"
        if category == "meal":
            return _place_of(stage, category, in_school)
        if category == "class":
            return "教室/实验室/球场"
        return "校园"
    if category == "dorm":
        return "宿舍"
    if category == "nap":
        return "教室" if plan == clock.PLAN_TEACHING else "家里"
    if category == "wake":
        return "宿舍" if diff == DIFFICULTY_HARD and plan == clock.PLAN_TEACHING else "家里"
    if category == "night":
        return "宿舍" if diff == DIFFICULTY_HARD and plan in (clock.PLAN_TEACHING, clock.PLAN_WEEKEND_RETURN) else "家里"
    if category == "free":
        if sid == "dorm" or (sid.startswith("free_night") and in_school):
            return "宿舍"
        if sid == "after_school":
            return "校园"
        if sid == "evening_free" and plan in (clock.PLAN_TEACHING, clock.PLAN_WEEKEND_RETURN):
            return "校园"
        if sid == "free_evening" and plan == clock.PLAN_TEACHING and diff != DIFFICULTY_EASY:
            return "校园"
        if plan == clock.PLAN_TEACHING and diff == DIFFICULTY_EASY and sid in ("free_evening", "free_evening2"):
            return "家里"
        if plan == clock.PLAN_WEEKEND or sid == "home_evening":
            return "家里/周末外出"
        if sid.startswith("free_night"):
            return "家里"
        if plan == clock.PLAN_WEEKEND_RETURN and sid != "evening_free":
            return "家里/周末外出"
        return "校园"
    if category == "meal":
        return "家里" if meal_at_home(state, slot, stage=stage, difficulty=diff) else "学校食堂"
    if category == "commute":
        return "返校路上" if sid == "return" else ("回家路上" if sid == "commute_home" else "上学路上")
    if not in_school:
        return "校外/家里"
    return _place_of(stage, category, in_school)


def _make_event(state: Any, slot: Any, stage: str, category: str, in_school: bool,
                text: str, kind: str, valence: float, meta: Dict[str, Any],
                weight: float = 0.8, tags: Sequence[str] = ()) -> LifeEvent:
    place = _place_of(stage, category, in_school)
    meta.setdefault("campus", {}).setdefault("place", place)
    meta["narrative"] = {
        "scene": category,
        "place": meta["campus"].get("place", place),
        "cue": text,
        "tone": meta["campus"].get("tone", "青春日常"),
    }
    return LifeEvent(
        at=_at_str(state),
        slot=str(getattr(slot, "id", "") or ""),
        kind=kind,
        subject=None,
        actors=[],
        valence=round(_clamp(valence, -1.0, 1.0), 3),
        text=text,
        tags=["校园", _STAGE_TAG.get(stage, "高中"), category, *[str(t) for t in tags]],
        meta=meta,
        weight=round(float(weight), 2),
    )


def _meal_view(state: Any, stage: str, difficulty: Optional[str] = None) -> Any:
    """给 plan_meal 的只读视图：固定本次显式学段/档位，共享真实钱包且不改它。"""
    return SimpleNamespace(
        stage=stage,
        career=None,
        evolution=None,
        meta=SimpleNamespace(stage=stage,
            difficulty=(difficulty or clock.normalize_difficulty(_state_difficulty(state)))),
        needs=getattr(state, "needs", None),
    )


def _meal_event(state: Any, slot: Any, r: Any, *, stage: str, diff: str, in_school: bool, used: set) -> List[LifeEvent]:
    """餐食统一委托 sim.meals.plan_meal：选菜、预算、真实缺陷和味评只有一处来源。

    campus.generate 只做规划，不直接改 state.needs.money；事件只带一次
    meta.money = -price（同 price/cost），由接线后的 engine 全额记账一次。
    """
    # 与 world 共用同一个权威场景判定；上游的制度性 in_school 不再决定
    # 走读生饭菜地点或大学夜间/周末的餐食自由度。
    at_home = meal_at_home(state, slot, stage=stage, difficulty=diff)
    plan = meals_mod.plan_meal(_meal_view(state, stage, diff), slot, r, at_home=at_home)
    text = str(plan["text"])
    menu = str(plan["name"])
    venue = str(plan["venue"])
    quality = float(plan["quality"])
    taste = str(plan["taste"])
    defect = plan.get("defect")
    reason = plan.get("reason")
    poor = bool(plan["poor"])
    label = str(plan.get("label") or "这一顿")
    meal = str(plan.get("meal") or "其他")
    price = round(max(0.0, float(plan["price"])), 2)
    quality2 = round(quality, 2)
    used.add(text)
    warm = {DIFFICULTY_EASY: 0.07, DIFFICULTY_NORMAL: 0.035, DIFFICULTY_HARD: 0.02}.get(diff, 0.035)
    valence = _clamp(warm + (quality - 0.55) * 0.16, -0.12, 0.22)
    # narrative 的地点跟 plan_meal 实际选择的 venue 走（食堂/家/校外小店），
    # 不能用 at_home 一刀切写成“家里”。home 同样以权威 helper 为准。
    meta = _base_meta(state, slot, stage, "meal", in_school, venue)
    if at_home:
        meta["home"] = True
    else:
        meta.pop("home", None)
    meta.update({
        "hunger": -0.30,
        "mood": round(valence * 0.14, 4),
        "stress": _relief(diff, 0.012),
        # 唯一记账信号：engine 对带 campus 的餐食按 price 全额扣，不再乘 0.4。
        "money": -price if price else 0.0,
        "price": price,
        "cost": price,
        "menu": menu,
        "meal": meal,
        "label": label,
        "taste": taste,
        "food_quality": quality2,
        "quality": round(quality, 3),
        "poor": poor,
        "venue": venue,
        "defect": defect,
        "reason": reason,
        "writeback": True,
        "at_home": at_home,
        "canteen": {
            "when": str(getattr(slot, "name", "") or ""),
            "quality": quality2, "taste": taste, "dish": menu, "venue": venue,
            "price": price, "defect": defect, "reason": reason, "poor": poor,
        },
    })
    ev = _make_event(state, slot, stage, "meal", in_school, text, "身体", valence, meta,
                     weight=0.85, tags=(label, menu, venue))
    return [ev]


def _category_of(stage: str, slot: Any, in_school: bool) -> Optional[str]:
    sid = str(getattr(slot, "id", "") or "")
    kind = str(getattr(slot, "kind", "") or "")
    if kind == clock.KIND_SLEEP:
        if stage == STAGE_COLLEGE and sid == "sleep_late":
            return "blackout"
        return None
    if kind == clock.KIND_MEAL:
        return "meal"
    if kind == clock.KIND_CLASS:
        return "class"
    if kind == clock.KIND_STUDY:
        return "study"
    if sid == "wake":
        return "wake"
    if sid == "nap":
        return "nap"
    if sid in ("wash", "before_sleep"):
        return "night"
    if sid == "arrive":
        return "arrive"
    if sid in ("commute", "commute_home", "return"):
        return "commute"
    if sid == "morning_exercise":
        return "exercise"
    if sid == "library_evening":
        return "library"
    if sid == "dorm":
        return "dorm"
    if sid in ("break_1", "break_2", "break_3", "break_4", "break_big", "break_evening", "prep", "morning_study"):
        return "study" if sid == "morning_study" else "break"
    if sid == "activity":
        return "interest"
    if sid == "after_school":
        return "after_school"
    if kind == clock.KIND_REST:
        return "nap" if sid == "nap" else "break"
    if kind == clock.KIND_BREAK:
        return "break"
    if kind == clock.KIND_FREE:
        return "free"
    return "free"


def _is_weekend(state: Any) -> bool:
    return _state_day(state).weekday() >= 5


def _class_event(state: Any, slot: Any, r: Any, *, stage: str, diff: str, in_school: bool, used: set) -> List[LifeEvent]:
    sid = str(getattr(slot, "id", "") or "")
    if stage == STAGE_COLLEGE:
        early = sid == "period_1" and int(getattr(slot, "start_min", 999)) <= 8 * 60 + 10
        if diff == DIFFICULTY_EASY:
            pool = data.COLLEGE_CLASS_EASY_EARLY if early else data.COLLEGE_CLASS_EASY
        else:
            pool = data.COLLEGE_CLASS_EARLY if early else data.COLLEGE_CLASS
        text = _pick_text(r, pool, used, state, stage)
        val_base = {DIFFICULTY_EASY: 0.09, DIFFICULTY_NORMAL: 0.05, DIFFICULTY_HARD: 0.015}.get(diff, 0.05)
        if early:
            val_base -= 0.02
        valence = val_base + choice(r, (-0.015, 0.0, 0.015))
        focus = {DIFFICULTY_EASY: 0.020, DIFFICULTY_NORMAL: 0.010, DIFFICULTY_HARD: 0.004}.get(diff, 0.010)
        if early and diff == DIFFICULTY_HARD:
            focus = -0.003
        tags = ("上课", "早八" if early else "专业课")
        weight = 0.8
    else:
        pool = data.JUNIOR_CLASS_EASY if diff == DIFFICULTY_EASY else data.JUNIOR_CLASS
        text = _pick_text(r, pool, used, state, stage)
        val_base = {DIFFICULTY_EASY: 0.10, DIFFICULTY_NORMAL: 0.05, DIFFICULTY_HARD: 0.015}.get(diff, 0.05)
        valence = val_base + choice(r, (-0.015, 0.0, 0.015))
        focus = {DIFFICULTY_EASY: 0.022, DIFFICULTY_NORMAL: 0.012, DIFFICULTY_HARD: 0.005}.get(diff, 0.012)
        tags = ("上课",)
        weight = 0.78
    meta = _base_meta(state, slot, stage, "class", in_school, _scene_place(state, slot, stage, diff, "class", in_school))
    meta.update({
        "stress": _tier_stress(diff, 0.012),
        "mood": round(valence * 0.15, 4),
        "focus": focus,
        "fatigue": 0.003,
    })
    ev = _make_event(state, slot, stage, "class", in_school, text, "课堂", valence, meta,
                     weight=weight, tags=tags)
    return [ev]


def _study_event(state: Any, slot: Any, r: Any, *, stage: str, diff: str, in_school: bool, used: set) -> List[LifeEvent]:
    sid = str(getattr(slot, "id", "") or "")
    if sid == "morning_study":
        pool = data.JUNIOR_MORNING_STUDY
        weight, tag, base_stress, base_val, fatigue = 0.72, "早读", 0.012, 0.03, 0.002
    elif sid == "study_1" and diff != DIFFICULTY_HARD:
        # 中档只上一节晚自习，不拿“两节连上”的文案错配。
        pool = data.JUNIOR_STUDY_ONE
        weight, tag, base_stress, base_val, fatigue = 0.76, "晚自习", 0.016, 0.0, 0.003
    else:
        pool = data.JUNIOR_STUDY
        weight, tag, base_stress, base_val, fatigue = 0.8, "晚自习", 0.020, -0.02, 0.004
    text = _pick_text(r, pool, used, state, stage)
    val_base = {DIFFICULTY_EASY: max(base_val, 0.05), DIFFICULTY_NORMAL: base_val, DIFFICULTY_HARD: -0.03}.get(diff, base_val)
    valence = val_base + choice(r, (-0.015, 0.0, 0.015))
    focus = {DIFFICULTY_EASY: 0.016, DIFFICULTY_NORMAL: 0.005, DIFFICULTY_HARD: -0.004}.get(diff, 0.005)
    meta = _base_meta(state, slot, stage, "study", in_school, _scene_place(state, slot, stage, diff, "study", in_school))
    meta.update({
        "stress": _tier_stress(diff, base_stress),
        "mood": round(valence * 0.12, 4),
        "focus": focus,
        "fatigue": fatigue,
    })
    return [_make_event(state, slot, stage, "study", in_school, text, "学业", valence, meta,
                        weight=weight, tags=(tag,))]


def _library_event(state: Any, slot: Any, r: Any, *, stage: str, diff: str, in_school: bool, used: set) -> List[LifeEvent]:
    # 轻松档也去图书馆，但只是阅读、闲逛和摸鱼，不拿作业/赶进度吓人。
    pool = data.COLLEGE_LIBRARY_EASY if diff == DIFFICULTY_EASY else data.COLLEGE_LIBRARY
    text = _pick_text(r, pool, used, state, stage)
    valence = 0.07 + (0.02 if diff == DIFFICULTY_EASY else 0.0) + choice(r, (-0.02, 0.0, 0.02))
    focus = {DIFFICULTY_EASY: 0.02, DIFFICULTY_NORMAL: 0.01, DIFFICULTY_HARD: 0.0}.get(diff, 0.01)
    meta = _base_meta(state, slot, stage, "library", in_school, _scene_place(state, slot, stage, diff, "library", in_school))
    meta.update({
        "stress": _relief(diff, 0.016),
        "mood": round(valence * 0.15, 4),
        "focus": focus,
    })
    return [_make_event(state, slot, stage, "library", in_school, text, "生活", valence, meta,
                        weight=0.82, tags=("图书馆",))]


def _free_event(state: Any, slot: Any, r: Any, *, stage: str, diff: str, in_school: bool, used: set) -> List[LifeEvent]:
    sid = str(getattr(slot, "id", "") or "")
    if stage == STAGE_COLLEGE:
        easy = diff == DIFFICULTY_EASY
        plan = _plan_for_scene(state, stage)
        # 周五傍晚起就进入放松模式；周末/节假日整天开放（即使上游 still 传 in_school=True）。
        try:
            friday_eve = plan == clock.PLAN_TEACHING and _state_day(state).weekday() == 4
        except Exception:
            friday_eve = False
        relax = easy or friday_eve
        if plan == clock.PLAN_WEEKEND:
            pool = data.COLLEGE_WEEKEND_EASY if easy else data.COLLEGE_WEEKEND_FREE
            kind, weight, tag = "生活", 0.9, "周末"
        elif sid in ("campus_gap_am", "campus_gap_late", "campus_gap_pm"):
            pool, kind, weight, tag = data.COLLEGE_GAP_FREE, "生活", 0.75, "空档"
        elif sid.startswith("free_night") or sid == "dorm":
            pool = data.COLLEGE_DORM_NIGHT_EASY if relax else data.COLLEGE_DORM_NIGHT
            kind, weight, tag = "生活", 0.86, "宿舍"
        elif sid in ("free_evening", "free_evening2", "evening_free"):
            pool = data.COLLEGE_EVENING_EASY if relax else data.COLLEGE_FREE_EVENING
            kind, weight, tag = "生活", 0.86, "傍晚"
        elif sid in ("free_afternoon", "campus_free_pm", "free_dusk"):
            pool, kind, weight, tag = data.COLLEGE_FREE_AFTERNOON, "生活", 0.9, "课后"
        else:
            pool, kind, weight, tag = data.COLLEGE_EVENING_EASY if relax else data.COLLEGE_FREE_EVENING, "生活", 0.85, "自由"
    else:
        try:
            plan = plan_kind(stage, state, _state_day(state))
        except Exception:
            plan = clock.PLAN_TEACHING
        if sid == "activity":
            pool, kind, weight, tag = data.JUNIOR_INTEREST, "生活", 0.9, "社团"
        elif sid == "dorm" or (sid.startswith("free_night") and in_school):
            pool, kind, weight, tag = data.JUNIOR_DORM, "人际", 0.86, "宿舍"
        elif sid == "after_school":
            pool, kind, weight, tag = data.JUNIOR_AFTER_SCHOOL, "人际", 0.9, "放学"
        elif sid == "home_evening":
            pool, kind, weight, tag = data.JUNIOR_HOME_EVENING, "生活", 0.85, "在家"
        elif not in_school:
            if sid == "return":
                pool, kind, weight, tag = data.JUNIOR_RETURN, "生活", 0.82, "返校"
            elif plan == clock.PLAN_WEEKEND:
                pool, kind, weight, tag = data.JUNIOR_WEEKEND, "生活", 0.88, "周末"
            else:
                pool, kind, weight, tag = data.JUNIOR_HOME_EVENING, "生活", 0.85, "在家"
        elif sid in ("evening_free", "free_evening") and plan == clock.PLAN_TEACHING and diff != DIFFICULTY_EASY:
            # 困难档晚饭后、中档晚自习前的在校自由空档。
            pool, kind, weight, tag = data.JUNIOR_EVENING_FREE, "生活", 0.82, "傍晚"
        else:
            pool, kind, weight, tag = data.JUNIOR_AFTER_SCHOOL, "生活", 0.86, "课后"
    text = _pick_text(r, pool, used, state, stage)
    valence = 0.12 + (0.03 if diff == DIFFICULTY_EASY else 0.0) + choice(r, (-0.02, 0.0, 0.02))
    meta = _base_meta(state, slot, stage, "free", in_school, _scene_place(state, slot, stage, diff, "free", in_school))
    if stage == STAGE_COLLEGE and _plan_for_scene(state, stage) == clock.PLAN_WEEKEND:
        meta["home"] = True
    meta.update({
        "stress": _relief(diff, 0.022),
        "mood": round(valence * 0.16, 4),
        "focus": 0.008 if diff != DIFFICULTY_HARD else 0.004,
        "fatigue": -0.006,
    })
    return [_make_event(state, slot, stage, "free", in_school, text, kind, valence, meta,
                        weight=weight, tags=(tag,))]


def _simple_event(state: Any, slot: Any, r: Any, *, stage: str, diff: str, in_school: bool,
                  used: set, category: str) -> List[LifeEvent]:
    sid = str(getattr(slot, "id", "") or "")
    relax = diff == DIFFICULTY_EASY
    if stage == STAGE_COLLEGE and not relax:
        # 周五傍晚起与周末属于自由生活，不复用工作日晚间档的赶作业/定闹钟叙述。
        plan = _plan_for_scene(state, stage)
        try:
            friday = _state_day(state).weekday() == 4
        except Exception:
            friday = False
        relax = plan == clock.PLAN_WEEKEND or (plan == clock.PLAN_TEACHING and friday)
    if category == "wake":
        if stage == STAGE_COLLEGE:
            try:
                plan = plan_kind(stage, state, _state_day(state))
            except Exception:
                plan = clock.PLAN_TEACHING
            if plan == clock.PLAN_WEEKEND:
                pool = data.COLLEGE_WAKE_WEEKEND
            elif diff == DIFFICULTY_EASY:
                pool = data.COLLEGE_WAKE_EASY
            else:
                pool = data.COLLEGE_WAKE_WEEKDAY
            kind, weight = "生活", 0.8
        else:
            pool, kind, weight = (data.JUNIOR_WAKE_DORM if in_school else data.JUNIOR_WAKE), "生活", 0.78
        text = _pick_text(r, pool, used, state, stage)
        valence = 0.05 + (0.02 if diff == DIFFICULTY_EASY else 0.0) + choice(r, (-0.015, 0.0, 0.015))
        stress = _tier_stress(diff, 0.003)
        focus = {DIFFICULTY_EASY: 0.012, DIFFICULTY_NORMAL: 0.008, DIFFICULTY_HARD: 0.004}.get(diff, 0.008)
    elif category == "break":
        if stage == STAGE_COLLEGE:
            pool = data.COLLEGE_BREAK
        elif sid == "break_evening" and stage == STAGE_JUNIOR:
            pool = data.JUNIOR_EVENING_BREAK
        else:
            pool = data.JUNIOR_BREAK
        kind, weight = "人际", 0.8
        text = _pick_text(r, pool, used, state, stage)
        valence = 0.11 + (0.02 if diff == DIFFICULTY_EASY else 0.0) + choice(r, (-0.02, 0.0, 0.02))
        stress = _relief(diff, 0.020)
        focus = 0.012
    elif category == "nap":
        if stage == STAGE_COLLEGE:
            if diff == DIFFICULTY_EASY:
                pool = data.COLLEGE_NAP_EASY
            elif _plan_for_scene(state, stage) == clock.PLAN_WEEKEND:
                pool = data.COLLEGE_NAP
            else:
                pool = data.COLLEGE_NAP_WEEKDAY
        else:
            pool = data.JUNIOR_NAP if in_school else data.JUNIOR_NAP_HOME
        kind, weight = "生活", 0.75
        text = _pick_text(r, pool, used, state, stage)
        valence = 0.08 + (0.02 if diff == DIFFICULTY_EASY else 0.0) + choice(r, (-0.015, 0.0, 0.015))
        stress = _relief(diff, 0.018)
        focus = 0.015
    elif category == "blackout":
        pool = data.COLLEGE_BLACKOUT_EASY if relax else data.COLLEGE_BLACKOUT
        text = _pick_text(r, pool, used, state, stage)
        kind, weight = "生活", 0.9
        valence = 0.12 + (0.02 if diff == DIFFICULTY_EASY else 0.0) + choice(r, (-0.02, 0.0, 0.02))
        stress = _relief(diff, 0.010)
        focus = 0.0
    elif category == "arrive":
        text = _pick_text(r, data.JUNIOR_ARRIVE, used, state, stage)
        kind, weight = "生活", 0.78
        valence = 0.07 + (0.02 if diff == DIFFICULTY_EASY else 0.0)
        stress = _tier_stress(diff, 0.003)
        focus = 0.008
    elif category == "commute":
        if sid == "commute":
            pool = data.JUNIOR_COMMUTE
        elif sid == "return":
            pool = data.JUNIOR_RETURN
        else:
            pool = data.JUNIOR_COMMUTE_HOME
        kind, weight = "生活", 0.76
        text = _pick_text(r, pool, used, state, stage)
        valence = 0.07 + (0.02 if diff == DIFFICULTY_EASY else 0.0) + choice(r, (-0.015, 0.0, 0.015))
        stress = _tier_stress(diff, 0.002)
        focus = 0.004
    elif category == "exercise":
        text = _pick_text(r, data.JUNIOR_MORNING_EXERCISE, used, state, stage)
        kind, weight = "身体", 0.82
        valence = 0.10 + (0.02 if diff == DIFFICULTY_EASY else 0.0) + choice(r, (-0.02, 0.0, 0.02))
        stress = _relief(diff, 0.018)
        focus = 0.012
    elif category == "night":
        if stage == STAGE_COLLEGE:
            pool = data.COLLEGE_WASH_EASY if relax else data.COLLEGE_WASH_BEFORE
        else:
            pool = data.JUNIOR_WASH_BEFORE
        kind, weight = "生活", 0.68
        text = _pick_text(r, pool, used, state, stage)
        valence = 0.05 + (0.02 if diff == DIFFICULTY_EASY else 0.0) + choice(r, (-0.01, 0.0, 0.01))
        stress = _relief(diff, 0.012)
        focus = 0.0
    elif category == "dorm":
        if stage == STAGE_COLLEGE:
            pool = data.COLLEGE_DORM_NIGHT_EASY if relax else data.COLLEGE_DORM_NIGHT
        else:
            pool = data.JUNIOR_DORM
        kind, weight = "人际", 0.86
        text = _pick_text(r, pool, used, state, stage)
        valence = 0.12 + (0.02 if diff == DIFFICULTY_EASY else 0.0) + choice(r, (-0.02, 0.0, 0.02))
        stress = _relief(diff, 0.022)
        focus = 0.004
    else:
        return []
    meta = _base_meta(state, slot, stage, category, in_school, _scene_place(state, slot, stage, diff, category, in_school))
    meta.update({
        "stress": stress,
        "mood": round(valence * 0.14, 4),
        "focus": focus,
    })
    return [_make_event(state, slot, stage, category, in_school, text, kind, valence, meta,
                        weight=weight, tags=(category,))]


def _infer_in_school(state: Any, slot: Any, stage: str, diff: str) -> bool:
    sid = str(getattr(slot, "id", "") or "")
    if sid in ("commute", "commute_home", "return", "home_evening", "free_morning", "free_forenoon", "free_afternoon", "free_dusk"):
        return False
    try:
        d = _state_day(state)
        plan = plan_kind(stage, state, d)
        if plan == clock.PLAN_WEEKEND:
            return False
        if stage == STAGE_JUNIOR and diff == DIFFICULTY_EASY and sid in ("breakfast", "dinner", "free_evening", "free_evening2", "wash", "before_sleep", "sleep", "sleep_late", "wake", "commute"):
            return False
        if stage == STAGE_JUNIOR and diff == DIFFICULTY_NORMAL and sid in ("breakfast", "home_evening", "commute_home", "wash", "before_sleep", "sleep_late", "sleep"):
            return False
    except Exception:
        pass
    if sid in ("sleep", "sleep_late", "wake", "wash", "before_sleep"):
        if stage == STAGE_COLLEGE:
            return True
        return stage == STAGE_JUNIOR and diff == DIFFICULTY_HARD
    if sid.startswith("free_night") or sid == "dorm":
        return stage == STAGE_COLLEGE or (stage == STAGE_JUNIOR and diff == DIFFICULTY_HARD)
    return True


def generate(state: Any, slot: Any, r: Any = None, *, stage: Any = None,
             difficulty: Any = None, in_school: Optional[bool] = None) -> List[LifeEvent]:
    """为指定时段产出 0~1 条中文校园事件（sleep 整夜时段返回 []）。

    stage/difficulty/in_school 省略时自动推断；所有效果放 LifeEvent.meta，
    不修改 state.evolution / state.meta / state.needs。同一 (state, slot, r)
    调用结果确定；会读取 state.recent 避免近期文案重复。
    """
    if state is None or slot is None:
        return []
    st = normalize_stage(stage if stage is not None else _state_stage(state))
    diff = clock.normalize_difficulty(difficulty if difficulty is not None else _state_difficulty(state))
    if r is None:
        r = rng_for(_state_seed(state), _state_day(state).isoformat(), str(getattr(slot, "id", "") or ""), "campus")
    if in_school is None:
        in_school = _infer_in_school(state, slot, st, diff)
    in_school = bool(in_school)
    category = _category_of(st, slot, in_school)
    if not category:
        return []
    used = _recent_texts(state)
    if category == "meal":
        return _meal_event(state, slot, r, stage=st, diff=diff, in_school=in_school, used=used)
    if category == "class":
        return _class_event(state, slot, r, stage=st, diff=diff, in_school=in_school, used=used)
    if category == "study":
        return _study_event(state, slot, r, stage=st, diff=diff, in_school=in_school, used=used)
    if category == "library":
        return _library_event(state, slot, r, stage=st, diff=diff, in_school=in_school, used=used)
    if category == "interest":
        # activity 复用自由事件里的兴趣池
        text = _pick_text(r, data.JUNIOR_INTEREST, used, state, st)
        valence = 0.14 + (0.03 if diff == DIFFICULTY_EASY else 0.0) + choice(r, (-0.02, 0.0, 0.02))
        meta = _base_meta(state, slot, st, "interest", in_school, _scene_place(state, slot, st, diff, "interest", in_school))
        meta.update({
            "stress": _relief(diff, 0.022),
            "mood": round(valence * 0.16, 4),
            "focus": 0.01,
        })
        return [_make_event(state, slot, st, "interest", in_school, text, "生活", valence, meta,
                            weight=0.9, tags=("兴趣小组",))]
    if category == "after_school":
        return _free_event(state, slot, r, stage=st, diff=diff, in_school=in_school, used=used)
    if category == "free":
        return _free_event(state, slot, r, stage=st, diff=diff, in_school=in_school, used=used)
    return _simple_event(state, slot, r, stage=st, diff=diff, in_school=in_school, used=used, category=category)


__all__ = [
    "plan_kind", "plan_kind_for", "slots_for", "slots_for_day", "generate", "course_for",
    "stage_of_state", "meal_at_home",
]
