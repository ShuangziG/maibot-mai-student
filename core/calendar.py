# -*- coding: utf-8 -*-
"""校历：学期推进、教学日、节假日、考试安排。

三条原则：

1. **校历规则是数据**：节假日、考试节奏都写在下面的表里（_FIXED_HOLIDAYS /
   _VACATIONS / _EXAM_PLAN），改校历改表，不要在函数里加 if。
2. **日期是推出来的，不是存下来的**：给定一个日期，学期起点必然可由
   semester_start_for() 算出；给定学期起点 + 第几天，日期也必然算得出。
   存档里只存 career（学期/周次/第几天），不存一堆派生日期。
3. **难度档只影响「上不上周六」**：其余（节假日、考试周）三档一致。

合同签名（不许改）：
    is_school_day(d, cfg) -> bool
    stage_of(d, state) -> str
    next_exam(state) -> date | None
    advance_day(state) -> list[str]
    semester_start_for(d) -> date
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from . import clock
from .models import (
    DIFFICULTY_EASY,
    DIFFICULTY_HARD,
    DIFFICULTY_NORMAL,
    GRADE_LABEL,
    TERM_LABEL,
    Career,
    WorldState,
)

#: 每学期周数、总学期数（高一上 … 高三下）
SEMESTER_WEEKS = 20
TOTAL_TERMS = 6

#: 固定的公历节假日（农历节日不推定，避免每年都要改表）
_FIXED_HOLIDAYS: Tuple[Dict[str, object], ...] = (
    {"name": "元旦", "month": 1, "day": 1, "days": 3},
    {"name": "清明", "month": 4, "day": 4, "days": 3},
    {"name": "劳动节", "month": 5, "day": 1, "days": 5},
    {"name": "国庆", "month": 10, "day": 1, "days": 7},
)

#: 长假（寒暑假）；学期之外的日期本来就判非教学日，这里给的是「叫得出名字」的区间
_VACATIONS: Tuple[Dict[str, object], ...] = (
    {"name": "寒假", "month": 1, "day": 25, "days": 35},
    {"name": "暑假", "month": 7, "day": 10, "days": 50},
)

#: 正月初一（农历新年，纯数据表；表外年份返回 None，不硬猜）
_LUNAR_NEW_YEAR: Tuple[str, ...] = (
    "2024-02-10", "2025-01-29", "2026-02-17", "2027-02-06",
    "2028-01-26", "2029-02-13", "2030-02-03", "2031-01-23",
    "2032-02-11", "2033-01-31", "2034-02-19", "2035-02-08",
    "2036-01-28", "2037-02-15",
)

#: 假期三阶段：rest（含年前还睡债/中期漂移） / cny（除夕到初五） / winddown（初六起收心）
HOLIDAY_REST = "rest"
HOLIDAY_CNY = "cny"
HOLIDAY_WINDDOWN = "winddown"

#: 一学期六次大考：每月一次月考 + 期中 + 期末
#: week 从 1 起；weekday 1=周一 … 7=周日；span 跨几天
_EXAM_PLAN: Tuple[Dict[str, object], ...] = (
    {"week": 3, "weekday": 4, "span": 1, "name": "第一次月考"},
    {"week": 7, "weekday": 4, "span": 1, "name": "第二次月考"},
    {"week": 10, "weekday": 3, "span": 2, "name": "期中考试"},
    {"week": 14, "weekday": 4, "span": 1, "name": "第三次月考"},
    {"week": 17, "weekday": 4, "span": 1, "name": "第四次月考"},
    {"week": 19, "weekday": 3, "span": 2, "name": "期末考试"},
)

#: 难度档的压力基底（设计文档第二节：简单 -0.15 / 普通 0 / 困难 +0.15）
DIFFICULTY_PRESSURE: Dict[str, float] = {
    DIFFICULTY_EASY: -0.15,
    DIFFICULTY_NORMAL: 0.0,
    DIFFICULTY_HARD: 0.15,
}

STAGE_TEACHING = "teaching"
STAGE_WEEKEND = "weekend"
STAGE_HOLIDAY = "holiday"
STAGE_EXAM = "exam"


# ---------------------------------------------------------------- 配置读取

def _cfg_get(cfg: Any, key: str, default: Any = None) -> Any:
    """配置读取：dict / 对象 / None 都能吃，脏值不抛异常。"""
    if cfg is None:
        return default
    if isinstance(cfg, dict):
        return cfg.get(key, default)
    return getattr(cfg, key, default)


def difficulty_of(cfg: Any, default: str = DIFFICULTY_NORMAL) -> str:
    """从配置对象取难度档；也容忍直接传 WorldState。"""
    raw = _cfg_get(cfg, "difficulty", None)
    if raw is None and hasattr(cfg, "meta"):
        raw = getattr(getattr(cfg, "meta"), "difficulty", None)
    return clock.normalize_difficulty(raw if raw is not None else default)


# ---------------------------------------------------------------- 日期工具

def _first_weekday_on_or_after(d: date, weekday: int) -> date:
    return d + timedelta(days=(weekday - d.weekday()) % 7)


#: 学期与真实日期同步旗标：代码层默认 False（纯函数与旧规则保持原样），
#: 由插件 / 引擎按 [world].sync_calendar 配置注入 True / False（配置默认 False）。
_SYNC_CALENDAR = False


def set_sync_calendar(enabled: bool) -> None:
    global _SYNC_CALENDAR
    _SYNC_CALENDAR = bool(enabled)


def sync_calendar_enabled() -> bool:
    return bool(_SYNC_CALENDAR)


def sync_autumn_start(year: int) -> date:
    """同步模式秋季开学：9 月 1 日（逢周六顺延到下周一，逢周日顺延到周一）。"""
    d = date(int(year), 9, 1)
    if d.weekday() == 5:
        return d + timedelta(days=2)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def sync_spring_start(year: int) -> date:
    """同步模式春季开学：元宵节之后的第一个周一（春节表外回退 3 月第一个周一）。"""
    y = int(year)
    cny = lunar_new_year(y)
    if cny is None:
        return _first_weekday_on_or_after(date(y, 3, 1), 0)
    lantern = cny + timedelta(days=14)
    return _first_weekday_on_or_after(lantern + timedelta(days=1), 0)


def winter_vacation_begin(year: int) -> date:
    """寒假起始日：同步开启且春节表内为正月初一前 14 天；否则保持原 1 月 25 日。"""
    y = int(year)
    if _SYNC_CALENDAR:
        cny = lunar_new_year(y)
        if cny is not None:
            return cny - timedelta(days=14)
    return date(y, 1, 25)


def _winter_vacation_span(year: int) -> tuple:
    """寒假 [起, 止) 区间：同步模式下放到春季开学前一天，春节表外退回原固定区间。"""
    y = int(year)
    if _SYNC_CALENDAR and lunar_new_year(y) is not None:
        return winter_vacation_begin(y), spring_start(y)
    begin = date(y, 1, 25)
    return begin, begin + timedelta(days=35)


def autumn_start(year: int) -> date:
    """秋季学期开学：同步模式为 9 月 1 日（周末顺延），否则为 9 月第一个周一。"""
    if _SYNC_CALENDAR:
        return sync_autumn_start(year)
    return _first_weekday_on_or_after(date(int(year), 9, 1), 0)


def spring_start(year: int) -> date:
    """春季学期开学：同步模式跟寒假结束（元宵后首个周一），否则为 3 月第一个周一。"""
    if _SYNC_CALENDAR:
        return sync_spring_start(year)
    return _first_weekday_on_or_after(date(int(year), 3, 1), 0)


def semester_start_for(d: date) -> date:
    """该日期所属学期的起始日。

    同步模式：秋季开学起属上学期，春季开学起属下学期；寒假期间仍归属上一秋季学期
    （周次封顶在 20 周），春季开学日才切到下学期第 1 周。
    关闭同步：9 月及以后算当年秋季，1-2 月算上一年秋季，3-8 月算当年春季。
    """
    if not isinstance(d, date):
        raise TypeError("semester_start_for 需要 date")
    d = _as_date(d)
    if _SYNC_CALENDAR:
        if d >= autumn_start(d.year):
            return autumn_start(d.year)
        if d >= spring_start(d.year):
            return spring_start(d.year)
        return autumn_start(d.year - 1)
    if d.month >= 9:
        return autumn_start(d.year)
    if d.month <= 2:
        return autumn_start(d.year - 1)
    return spring_start(d.year)


def next_semester_start(start: date) -> date:
    """本学期结束后的下一个学期起点（秋季 -> 次年春季；春季 -> 当年秋季）。"""
    if start.month >= 9:
        return spring_start(start.year + 1)
    return autumn_start(start.year)


def week_of(d: date, start: Optional[date] = None) -> int:
    """这个日期是学期第几周（第 1 周起；学期之前的算 1）。"""
    base = start or semester_start_for(d)
    return max(1, (d - base).days // 7 + 1)


def _parse_iso(text: str) -> Optional[date]:
    try:
        return datetime.strptime(str(text)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------- 节假日

def _as_date(d) -> date:
    """同时容忍 date 与 datetime（上游 _bedtime_of 偶尔传 datetime 对象）。"""
    return d.date() if isinstance(d, datetime) else d


def holiday_name(d: date) -> Optional[str]:
    d = _as_date(d)
    """这一天是什么假；不放假返回 None。"""
    for item in tuple(_FIXED_HOLIDAYS) + tuple(_VACATIONS):
        is_winter = item["name"] == "寒假"
        for year in (d.year - 1, d.year):
            if is_winter and _SYNC_CALENDAR:
                begin, end = _winter_vacation_span(year)
            else:
                try:
                    begin = date(year, int(item["month"]), int(item["day"]))
                except ValueError:
                    continue
                end = begin + timedelta(days=int(item["days"]))
            if begin <= d < end:
                return str(item["name"])
    return None


def outside_semester(d: date) -> bool:
    """是否在学期区间之外（开学前 / 20 周之后）。"""
    start = semester_start_for(d)
    if d < start:
        return True
    return (d - start).days >= SEMESTER_WEEKS * 7


def lunar_new_year(year: int) -> Optional[date]:
    """某年的正月初一；不在表内返回 None。"""
    prefix = "%04d-" % int(year)
    for text in _LUNAR_NEW_YEAR:
        if text.startswith(prefix):
            return _parse_iso(text)
    return None


def cny_offset(d: date) -> Optional[int]:
    d = _as_date(d)
    """相对正月初一的天数偏移：除夕 -1、初一 0、初五 4、初六 5；离春节太远返回 None。"""
    cny = lunar_new_year(d.year)
    if cny is None:
        return None
    offset = (d - cny).days
    if -20 <= offset <= 25:
        return offset
    return None


def is_cny_eve(d: date) -> bool:
    """是不是除夕。"""
    return cny_offset(d) == -1


def holiday_phase(d: date) -> Optional[str]:
    d = _as_date(d)
    """假期三阶段：rest / cny / winddown；非寒暑假（含普通周末、法定节假日）返回 None。

    寒假以除夕划 cny 起点、初六划 winddown 起点（「初五后收心」）；暑假没有春节，
    最后 10 天算 winddown，前面都是 rest。收心拉多少天看 winddown 实际长度线性插值，
    不要求每年固定天数。
    """
    name = holiday_name(d)
    if name == "寒假":
        if _SYNC_CALENDAR:
            begin, end = _winter_vacation_span(d.year)
        else:
            begin = date(d.year, 1, 25)
            end = begin + timedelta(days=35)
        cny = lunar_new_year(d.year)
        if cny is not None:
            cny_start = cny - timedelta(days=1)
            wind_start = cny + timedelta(days=5)
            if wind_start < begin:
                wind_start = begin
            if d >= wind_start:
                return HOLIDAY_WINDDOWN
            if d >= cny_start:
                return HOLIDAY_CNY
        return HOLIDAY_REST if begin <= d < end else None
    if name == "暑假":
        begin = date(d.year, 7, 10)
        end = begin + timedelta(days=50)
        wind_start = end - timedelta(days=10)
        if d >= wind_start:
            return HOLIDAY_WINDDOWN
        return HOLIDAY_REST
    return None


def next_school_day(d: date, cfg: Any = None) -> date:
    d = _as_date(d)
    """d 之后的第一个教学日（给收心作息当终点锚点，不是拿普通周末硬凑）。"""
    cur = d + timedelta(days=1)
    for _ in range(45):
        if is_school_day(cur, cfg):
            return cur
        cur += timedelta(days=1)
    return d + timedelta(days=1)


# ---------------------------------------------------------------- 教学日

def is_school_day(d: date, cfg: Any = None) -> bool:
    """是不是教学日（合同签名）。

    规则顺序：节假日 -> 学期区间 -> 周末/周六补课。
    难度档只影响周六：困难档周六要上课（补课）。
    """
    if holiday_name(d):
        return False
    if outside_semester(d):
        return False
    wd = d.weekday()
    if wd <= 4:
        return True
    if wd == 5:
        return difficulty_of(cfg) == DIFFICULTY_HARD
    return False


def saturday_makeup(d: date, cfg: Any = None) -> bool:
    """周六补课（只有困难档有）。"""
    return d.weekday() == 5 and is_school_day(d, cfg) and difficulty_of(cfg) == DIFFICULTY_HARD


def day_plan_kind(d: date, state: Any = None, cfg: Any = None) -> str:
    """这一天用 clock 的哪张时段表。引擎逐格结算就靠它挑表。"""
    source = cfg if cfg is not None else state
    diff = difficulty_of(source)
    if d.weekday() == 6 and diff == DIFFICULTY_HARD and not holiday_name(d):
        # 困难档周日晚返校：白天不上课，晚上回学校上两节晚自习
        return clock.PLAN_WEEKEND_RETURN
    if not is_school_day(d, source):
        return clock.PLAN_WEEKEND
    return clock.PLAN_TEACHING


# ---------------------------------------------------------------- 考试

def _career_start(state: WorldState) -> Optional[date]:
    career = getattr(state, "career", None)
    if career is None:
        return None
    return _parse_iso(getattr(career, "semester_start", "") or "")


def exam_dates(
    state: WorldState, semester_start: Optional[date] = None
) -> List[Tuple[date, str]]:
    """本学期全部考试日期（含跨天的第二天），按日期排序。"""
    start = semester_start or _career_start(state) or semester_start_for(date.today())
    out: List[Tuple[date, str]] = []
    for item in _EXAM_PLAN:
        week = int(item["week"])
        weekday = int(item["weekday"])
        span = int(item.get("span", 1) or 1)
        base = start + timedelta(days=(week - 1) * 7 + (weekday - 1))
        for k in range(span):
            out.append((base + timedelta(days=k), str(item["name"])))
    return sorted(out, key=lambda x: x[0])


def is_exam_day(d: date, state: WorldState) -> bool:
    return any(day == d for day, _ in exam_dates(state))


def exam_name(d: date, state: WorldState) -> Optional[str]:
    for day, name in exam_dates(state):
        if day == d:
            return name
    return None


def next_exam(state: WorldState, today: Optional[date] = None) -> Optional[date]:
    """下一次考试的日期（合同签名）。今天是考试日则返回今天。"""
    ref = today or date.today()
    upcoming = [day for day, _ in exam_dates(state) if day >= ref]
    return upcoming[0] if upcoming else None


def days_until_exam(state: WorldState, today: Optional[date] = None) -> Optional[int]:
    """距下一次考试还有几天；没有考试返回 None。"""
    ref = today or date.today()
    nxt = next_exam(state, ref)
    return None if nxt is None else (nxt - ref).days


def exam_days_in_week(state: WorldState, week_no: Optional[int] = None) -> List[str]:
    """本周的考试日期（ISO 字符串），给 WebUI 在课表上标红用。"""
    start = _career_start(state) or semester_start_for(date.today())
    week = int(week_no or getattr(getattr(state, "career", None), "week_no", 1) or 1)
    begin = start + timedelta(days=(week - 1) * 7)
    end = begin + timedelta(days=7)
    return [d.isoformat() for d, _ in exam_dates(state) if begin <= d < end]


# ---------------------------------------------------------------- 阶段

def stage_of(d: date, state: WorldState) -> str:
    """'exam' | 'holiday' | 'weekend' | 'teaching'（合同签名）。"""
    if is_exam_day(d, state):
        return STAGE_EXAM
    if holiday_name(d):
        return STAGE_HOLIDAY
    if not is_school_day(d, state):
        return STAGE_HOLIDAY if outside_semester(d) else STAGE_WEEKEND
    return STAGE_TEACHING


# ---------------------------------------------------------------- 学期推进

def career_date(state: WorldState) -> Optional[date]:
    """career 指向的那一天（学期起点 + 第几天）。"""
    start = _career_start(state)
    if start is None:
        return None
    day_no = max(1, int(getattr(state.career, "day_no", 1) or 1))
    return start + timedelta(days=day_no - 1)


def semester_label(term: int, stage: str = "senior") -> str:
    """按学段把学期编号写成 初一上…/高一上…/大一上…；省略学段保持旧高中口径。"""
    from .stages import grade_label, max_grade, normalize_stage
    st = normalize_stage(stage)
    t = max(1, min(max_grade(st) * 2, int(term or 1)))
    half = 1 if t % 2 == 1 else 2
    return "%s%s" % (grade_label(st, (t + 1) // 2), TERM_LABEL.get(half, "上"))


def sync_career_to_date(state: WorldState, today: date) -> bool:
    """同步模式：保留当前学段与年级，把上/下学期、学期起点、周次和第几天对齐真实日期。

    秋季（含随后的寒假）算上学期，春季开学起算下学期；寒假里周次封顶在 total_weeks，
    不自动跨学年升年级。开关未开启时不改任何字段并返回 False。
    """
    if not _SYNC_CALENDAR:
        return False
    d = _as_date(today)
    if not isinstance(d, date):
        return False
    from .stages import max_grade, normalize_stage, stage_of_state
    career: Career = state.career
    stage = normalize_stage(getattr(career, "stage", None) or stage_of_state(state))
    max_g = max_grade(stage)
    g = max(1, min(max_g, int(getattr(career, "grade", 1) or 1)))
    start = semester_start_for(d)
    half = 1 if start.month >= 7 else 2
    term = min(max_g * 2, (g - 1) * 2 + half)
    total = max(1, int(getattr(career, "total_weeks", 20) or SEMESTER_WEEKS))
    offset = max(0, (d - start).days)
    day_no = max(1, min(total * 7, offset + 1))
    week_no = max(1, min(total, offset // 7 + 1))
    changed = (int(career.term or 1) != term
               or int(career.grade or 1) != g
               or str(career.semester_start or "") != start.isoformat()
               or int(career.week_no or 1) != week_no
               or int(career.day_no or 1) != day_no)
    career.stage = stage
    career.grade = g
    career.term = term
    career.semester_start = start.isoformat()
    career.week_no = week_no
    career.day_no = day_no
    return changed


def _advance_day_synced(state: WorldState, day: Optional[date] = None) -> List[str]:
    notes: List[str] = []
    from .stages import normalize_stage, stage_of_state
    career: Career = state.career
    prev_term = int(career.term or 1)
    prev_week = int(career.week_no or 1)
    base_day = _as_date(day) if day is not None else career_date(state)
    if not isinstance(base_day, date):
        base_day = date.today()
    nxt = base_day + timedelta(days=1)
    sync_career_to_date(state, nxt)
    stage = normalize_stage(getattr(career, "stage", None) or stage_of_state(state))
    if int(career.term or 1) != prev_term:
        notes.append("进入%s" % semester_label(career.term, stage))
    elif int(career.week_no or 1) != prev_week:
        notes.append("进入第 %d 周" % int(career.week_no))
    name = exam_name(nxt, state)
    if name:
        notes.append("今天有%s" % name)
    holiday = holiday_name(nxt)
    if holiday:
        notes.append("放假了：%s" % holiday)
    if saturday_makeup(nxt, state):
        notes.append("周六补课")
    return notes


def advance_day(state: WorldState, day: Optional[date] = None) -> List[str]:
    """推进一个自然日，返回今日的制度性提示（空列表＝无事）。

    只动 state.career：学期切换、周次、第几天。不碰 needs、不产事件——
    那些属于引擎与仿真层。同步模式下 day 为刚结算的那一天（推进到其次日）。
    """
    if _SYNC_CALENDAR:
        return _advance_day_synced(state, day)
    notes: List[str] = []
    from .stages import max_grade, normalize_stage, stage_of_state
    career: Career = state.career
    stage = normalize_stage(getattr(career, "stage", None) or stage_of_state(state))
    total_terms = max_grade(stage) * 2
    if stage == "college":
        career.stage = stage
    start = _career_start(state) or semester_start_for(date.today())
    career.semester_start = start.isoformat()

    current = start + timedelta(days=max(0, int(career.day_no or 1) - 1))
    nxt = current + timedelta(days=1)
    career.day_no = int(career.day_no or 1) + 1
    week = (nxt - start).days // 7 + 1

    if week > int(career.total_weeks or SEMESTER_WEEKS):
        if int(career.term or 1) >= total_terms:
            # 该学段读满（初中/高中三年、大学四年）：停在最后一个学期，不越出学段。
            career.week_no = int(career.total_weeks or SEMESTER_WEEKS)
            career.semester_start = start.isoformat()
            end_note = {"junior": "初中三年结束了", "senior": "高中三年结束了", "college": "大学四年结束了"}[stage]
            if end_note not in notes:
                notes.append(end_note)
            return notes
        old_label = semester_label(career.term, stage)
        start = next_semester_start(start)
        career.term = min(total_terms, int(career.term or 1) + 1)
        career.grade = (career.term + 1) // 2
        career.semester_start = start.isoformat()
        career.week_no = 1
        career.day_no = 1
        notes.append("%s 结束了，进入%s" % (old_label, semester_label(career.term, stage)))
        return notes

    if week != int(career.week_no or 1):
        notes.append("进入第 %d 周" % week)
    career.week_no = max(1, week)

    name = exam_name(nxt, state)
    if name:
        notes.append("今天有%s" % name)
    holiday = holiday_name(nxt)
    if holiday:
        notes.append("放假了：%s" % holiday)
    if saturday_makeup(nxt, state):
        notes.append("周六补课")
    return notes


__all__ = [
    "SEMESTER_WEEKS", "TOTAL_TERMS", "DIFFICULTY_PRESSURE", "STAGE_TEACHING", "STAGE_WEEKEND",
    "STAGE_HOLIDAY", "STAGE_EXAM", "difficulty_of", "autumn_start",
    "spring_start", "semester_start_for", "next_semester_start", "week_of",
    "holiday_name", "outside_semester", "is_school_day", "saturday_makeup",
    "day_plan_kind", "lunar_new_year", "cny_offset", "is_cny_eve", "holiday_phase",
    "next_school_day", "HOLIDAY_REST", "HOLIDAY_CNY", "HOLIDAY_WINDDOWN",
    "exam_dates", "is_exam_day", "exam_name", "next_exam",
    "days_until_exam", "exam_days_in_week", "stage_of", "career_date",
    "semester_label", "advance_day", "set_sync_calendar", "sync_calendar_enabled",
    "sync_career_to_date", "winter_vacation_begin", "sync_autumn_start", "sync_spring_start",
]
