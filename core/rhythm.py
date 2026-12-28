# -*- coding: utf-8 -*-
"""作息（几点睡、几点起）——**不再写死在时段表里**。

为什么单独一层：

- 学校那一套是制度：几点的早读、几点的晚自习，改不了；但它只管**在校**那段。
- 睡多久不该由代码规定。熬夜到一点还是十一点半睡，是她自己的决定，
  也应该是模型能参与的决定。写死在 clock 里，等于每天 23:30 强行闭眼。

分工：
- clock 负责「给定 起床/入睡 两个时刻，把这一天铺满 24 小时」；
- 本模块负责「这两个时刻是多少」——按状态给一个确定的默认值，
  并允许 LLM（每晚问一次）或 WebUI 覆盖当晚的决定；
- 决定按日期记在 state.evolution["rhythm"] 里，落盘、可重放、跨重启不丢。

确定性：默认值只用 (seed, 日期) 派生随机 + 当前慢变量，同一份存档重算得到同一结果。
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, Mapping, Optional, Tuple

from . import calendar as calendar_mod
from . import clock
from .rng import jitter, rng_for

#: 记账位置：state.evolution[STORE_KEY] = {"2026-12-12": {...}, ...}
STORE_KEY = "rhythm"
#: 最多留多少天的记录（够回溯「昨晚几点睡」就行）
KEEP_DAYS = 21

HHMM_RE = re.compile(r"(\d{1,2})\s*[:：点时]\s*(\d{1,2})?")

#: 默认入睡时刻（分钟）：在学校那一晚 / 在家那一晚
_NIGHT_BASE_SCHOOL = 23 * 60 + 30     # 23:30（以前写死成 23:00/23:30 就闭眼）
_NIGHT_BASE_HOME = 24 * 60 + 5        # 次日 00:05
#: 默认「睡多久」（在家时用来反推起床）
_HOME_SLEEP_HOURS = 9.0


# ---------------------------------------------------------------- 配置读取

def _rc(cfg: Any, key: str, default: Any) -> Any:
    """从 cfg.rhythm 取字段；没有这一节（测试/旧配置）就用默认值。"""
    section = getattr(cfg, "rhythm", None)
    if section is None and isinstance(cfg, Mapping):
        section = cfg.get("rhythm")
    if section is None:
        return default
    value = section.get(key) if isinstance(section, Mapping) else getattr(section, key, None)
    return default if value is None else value


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- 存与取

def _store(state: Any) -> Dict[str, Any]:
    evolution = getattr(state, "evolution", None)
    if not isinstance(evolution, dict):
        return {}
    store = evolution.get(STORE_KEY)
    if not isinstance(store, dict):
        store = {}
        evolution[STORE_KEY] = store
    return store


def _seed(state: Any) -> int:
    meta = getattr(state, "meta", None)
    return _as_int(getattr(meta, "seed", 0), 0)


def _difficulty(state: Any) -> str:
    meta = getattr(state, "meta", None)
    return clock.normalize_difficulty(getattr(meta, "difficulty", "normal"))


def _tags(state: Any) -> set:
    self_state = getattr(state, "self_state", None)
    raw = getattr(self_state, "tags", None)
    if not isinstance(raw, (list, tuple)):
        return set()
    return {str(t) for t in raw if isinstance(t, str)}


def _fatigue(state: Any) -> float:
    needs = getattr(state, "needs", None)
    try:
        return max(0.0, min(1.0, float(getattr(needs, "fatigue", 0.4))))
    except (TypeError, ValueError):
        return 0.4


def _sleep_debt(state: Any) -> float:
    needs = getattr(state, "needs", None)
    try:
        return max(0.0, min(1.0, float(getattr(needs, "sleep_debt", 0.3))))
    except (TypeError, ValueError):
        return 0.3


def _clamp(value: int, lo: int, hi: int) -> int:
    return max(int(lo), min(int(hi), int(value)))


# ---------------------------------------------------------------- 时刻

def fmt(minute: int) -> str:
    """分钟 -> HH:MM；超过 24:00 的写成 00:xx（她看到的是钟点，不是「26:00」）。"""
    value = int(minute) % clock.MINUTES_PER_DAY
    return "%02d:%02d" % (value // 60, value % 60)


def parse_clock(text: Any) -> Optional[int]:
    """把「07:00」「7点」这类钟点解析成当天分钟（00:00~24:00），失败返回 None。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    match = HHMM_RE.search(raw)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    if not (0 <= hour <= 24 and 0 <= minute <= 59):
        return None
    value = hour * 60 + minute
    return value if 0 <= value <= clock.MINUTES_PER_DAY else None


def _minute_setting(cfg: Any, key: str, default: int) -> int:
    """配置里的时刻既可能是 '07:00' 也可能是分钟数，两种都认。"""
    raw = _rc(cfg, key, None)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return int(default)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return int(raw)
    value = parse_clock(raw)
    return int(default) if value is None else int(value)


def parse_hhmm(text: Any) -> Optional[int]:
    """把模型/用户写的时间解析成当天分钟轴上的值（允许次日 00:xx~02:00）。

    接受：23:30 / 23点30 / 23点 / 00:40 / 0:40 / 凌晨1点。
    认不出或超出 20:30~次日 02:00 就返回 None（宁可不改，也不瞎改）。
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    match = HHMM_RE.search(raw)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    if not (0 <= minute <= 59):
        return None
    if "凌晨" in raw and 1 <= hour <= 5:
        hour += 24
    elif hour < 12:
        # 「1点」「0:40」这种：睡的是今晚，不是今天中午
        hour += 24
    if not (0 <= hour <= 26):
        return None
    value = hour * 60 + minute
    if not (clock.BEDTIME_FLOOR <= value <= clock.BEDTIME_CEIL):
        return None
    return value


# ---------------------------------------------------------------- 计划与默认值

def plan_of(state: Any, day: date, cfg: Any = None) -> str:
    try:
        from .stages import stage_of_state
        stage = stage_of_state(state)
        if stage == "senior":
            return calendar_mod.day_plan_kind(day, state, cfg)
        from ..sim import campus_runtime
        return campus_runtime.plan_kind_for(state, day, cfg)
    except Exception:  # noqa: BLE001 - 旧高中兜底
        try:
            return calendar_mod.day_plan_kind(day, state, cfg)
        except Exception:
            return clock.day_kind(_difficulty(state), day.weekday())


def is_home_day(state: Any, day: date, cfg: Any = None) -> bool:
    return clock.is_home_plan(plan_of(state, day, cfg))


def _stored(state: Any, day: date) -> Optional[Dict[str, Any]]:
    rec = _store(state).get(day.isoformat())
    return dict(rec) if isinstance(rec, Mapping) else None


def _vacation_index(day: date) -> int:
    """这个日期是长假的第几天（0 起）；非寒暑假按 0 算。"""
    name = calendar_mod.holiday_name(day)
    if name == "寒假":
        return max(0, (day - calendar_mod.winter_vacation_begin(day.year)).days)
    if name == "暑假":
        return max(0, (day - date(day.year, 7, 10)).days)
    return 0


def _holiday_wind_progress(state: Any, day: date) -> Tuple[Optional[str], float]:
    """假期阶段与收心进度 p∈[0,1]：最后一个假期夜晚 p=1（对齐上学作息）。"""
    phase = calendar_mod.holiday_phase(day)
    if phase != calendar_mod.HOLIDAY_WINDDOWN:
        return phase, 0.0
    if calendar_mod.holiday_name(day) == "寒假":
        cny = calendar_mod.lunar_new_year(day.year)
        wind_start = (cny + timedelta(days=5)) if cny is not None else (calendar_mod.winter_vacation_begin(day.year) + timedelta(days=25))
    else:
        wind_start = date(day.year, 7, 10) + timedelta(days=40)
    try:
        target_day = calendar_mod.next_school_day(day, state)
    except Exception:  # noqa: BLE001
        target_day = wind_start + timedelta(days=14)
    last_night = target_day - timedelta(days=1)
    span = max(1, (last_night - wind_start).days)
    p = max(0.0, min(1.0, (day - wind_start).days / float(span)))
    return phase, p


def default_bedtime(state: Any, day: date, plan: Optional[str] = None,
                    cfg: Any = None) -> int:
    """这一晚默认几点睡：由「累不累、睡债、夜猫子标签」推出来，带一点确定性抖动。

    学校那晚按制度压着（第二天 06:50 要起），家里那晚放得开一些——
    但都只是**默认值**：真正生效的是 LLM/用户当天给出的决定。
    基线时刻可以在配置里改（school_bedtime / home_bedtime）。
    """
    plan = plan or plan_of(state, day, cfg)
    from .stages import stage_of_state
    stage = stage_of_state(state)
    home = clock.is_home_plan(plan)
    if stage == "college":
        # 宿舍熄灯是外部边界：23:30 断电，熬夜的念头不能把断电从一天里抹掉。
        # 没课的日子仍可夜猫一点，但默认入睡落在宿舍熄灯窗口内。
        r = rng_for(_seed(state), day.isoformat(), "rhythm", "bedtime")
        cutoff = 23 * 60 + 30
        configured = parse_hhmm(_rc(cfg, "home_bedtime", "")) if home else None
        base = configured if configured is not None and 22 * 60 + 30 <= configured <= cutoff else 22 * 60 + 50
        owl = any(("夜猫" in t) or ("熬夜" in t) for t in _tags(state))
        minutes = base + int(jitter(r, -10.0, 10.0)) + (8 if owl else 0) + int(12 * _fatigue(state))
        return _clamp(minutes, 22 * 60 + 45, cutoff)
    fallback = _NIGHT_BASE_HOME if home else _NIGHT_BASE_SCHOOL
    configured = _rc(cfg, "home_bedtime" if home else "school_bedtime", "")
    base = parse_hhmm(configured) or fallback
    r = rng_for(_seed(state), day.isoformat(), "rhythm", "bedtime")
    drift = jitter(r, -10.0, 12.0)
    fatigue = _fatigue(state)
    debt = _sleep_debt(state)
    owl = any(("夜猫" in t) or ("熬夜" in t) for t in _tags(state))
    minutes = base + int(50 * fatigue + 25 * debt) + (35 if owl else 0) + int(drift)

    if home:
        phase, p = _holiday_wind_progress(state, day)
        if phase == calendar_mod.HOLIDAY_REST:
            # 前两周「还睡债」先按平时在家基线睡；两周后「舍不得睡」逐步往后漂，最多漂约 55 分钟。
            mid_drift = min(55, max(0, _vacation_index(day) - 13) * 3)
            minutes += mid_drift
        elif phase == calendar_mod.HOLIDAY_CNY:
            # 过年热闹、守岁，比平常在家略晚一点。
            minutes += 10
        elif phase == calendar_mod.HOLIDAY_WINDDOWN:
            # 收心：不是开学当天硬切，而是每晚往上学基线拉近一截，最后一晚对齐。
            school_cfg = parse_hhmm(_rc(cfg, "school_bedtime", "")) or _NIGHT_BASE_SCHOOL
            school_target = school_cfg + int(jitter(r, -5.0, 5.0))
            minutes = int(round(school_target + (1.0 - p) * (minutes - school_target)))
        return _clamp(minutes, 22 * 60, clock.BEDTIME_CEIL)
    if clock.is_boarding(_difficulty(state)):
        # 住宿生有熄灯：再怎么熬，也不能熬到天亮
        return _clamp(minutes, 22 * 60 + 30, clock.MINUTES_PER_DAY)
    return _clamp(minutes, 22 * 60 + 30, clock.BEDTIME_CEIL)


def _bedtime_of(state: Any, day: date, cfg: Any = None) -> int:
    """某天晚上的入睡时刻（只看记录与默认值，不推起床——避免递归）。"""
    rec = _stored(state, day)
    if rec and isinstance(rec.get("bedtime"), int):
        return int(rec["bedtime"])
    return default_bedtime(state, day, plan_of(state, day, cfg), cfg)


# ---------------------------------------------------------------- 放学以后

def default_evening(state: Any, day: date, cfg: Any = None) -> str:
    """走读的教学日，放学后是照制度上晚自习，还是回家自己安排。

    制度只管在校那一段。第七节下课以后是她的时间：累不累、压力大不大、
    脑子清不清醒、明天有没有考试，都会影响她今天愿不愿意留在学校。
    配置可以把它钉死（上晚自习 / 放学回家）；自动就是让她自己决定。
    配置值是中文（下拉框直接显示），这里统一翻回内部 token；旧英文值照旧认。
    """
    raw = str(_rc(cfg, "evening_mode", "") or "").strip()
    mode = {"自动": "auto", "上晚自习": "school", "放学回家": "loose"}.get(raw, raw.lower())
    if mode in clock.EVENING_MODES:
        return mode
    if clock.is_boarding(_difficulty(state)):
        return clock.EVENING_SCHOOL          # 住宿生有晚自习与熄灯，不适用
    plan = plan_of(state, day, cfg)
    if plan != clock.PLAN_TEACHING:
        return clock.EVENING_SCHOOL          # 周末/返校日没有「放学后」这一段
    n = getattr(state, "needs", None)
    try:
        fatigue = max(0.0, min(1.0, float(getattr(n, "fatigue", 0.4))))
        stress = max(0.0, min(1.0, float(getattr(n, "stress", 0.4))))
        focus = max(0.0, min(1.0, float(getattr(n, "focus", 0.5))))
        mood = max(0.0, min(1.0, float(getattr(n, "mood", 0.5))))
    except (TypeError, ValueError):
        fatigue, stress, focus, mood = 0.4, 0.4, 0.5, 0.5
    r = rng_for(_seed(state), day.isoformat(), "rhythm", "evening")
    score = 0.46 + 0.45 * fatigue + 0.35 * stress + 0.20 * (1.0 - mood) - 0.30 * focus
    score += jitter(r, -0.12, 0.12)
    try:
        if calendar_mod.is_exam_day(day + timedelta(days=1), state):
            # 明天要考试：这条不是「倾向」，是硬约束——再怎么累也留在学校
            return clock.EVENING_SCHOOL
    except Exception:  # noqa: BLE001 - 校历给不出考试日就当没有考试
        pass
    return clock.EVENING_LOOSE if score >= 0.62 else clock.EVENING_SCHOOL


def evening_of(state: Any, day: date, cfg: Any = None) -> str:
    """这一天放学后怎么过：有记录用记录，没有就现算。"""
    rec = _stored(state, day) or {}
    value = str(rec.get("evening") or "")
    if value in clock.EVENING_MODES:
        return value
    return default_evening(state, day, cfg)


def set_evening(state: Any, day: date, mode: str, *, source: str = "manual",
                cfg: Any = None) -> Dict[str, Any]:
    """把某天放学后的安排钉死（WebUI 手动，或以后给模型决定）。"""
    value = str(mode or "").strip().lower()
    if value not in clock.EVENING_MODES:
        value = default_evening(state, day, cfg)
    return record(state, day, evening=value, source=source)


def default_wake(state: Any, day: date, cfg: Any = None) -> int:
    """在家那天默认几点起：按「昨晚几点睡 + 该睡够几小时」反推，不设闹钟。

    假期三阶段：前两周吃身体/本地 sleep_debt 多睡一会儿（还睡眠债）；中期随漂晚自然晚起；
    winddown 按进度往上学起床点（06:50）线性拉回，开学前一天不再一觉睡到十点。
    """
    hours = _as_float(_rc(cfg, "home_sleep_hours", _HOME_SLEEP_HOURS), _HOME_SLEEP_HOURS)
    hours = max(6.0, min(11.0, hours))
    phase, p = _holiday_wind_progress(state, day)
    if phase == calendar_mod.HOLIDAY_REST:
        # sleep_debt 已被 physiology 从身体侧 sleep_debt(小时) 归一化同步进来
        hours = min(11.0, hours + 2.0 * _sleep_debt(state))
    prev = _bedtime_of(state, day - timedelta(days=1), cfg)
    # 昨晚可能是 23:xx（当天轴）也可能是 01:xx（次日轴），取模回到「今天几点」
    wake = (prev + int(hours * 60)) % clock.MINUTES_PER_DAY
    # 上限只由配置决定：周末就该能睡懒觉，不必因为「明天要上学」提前叫醒今天
    from .stages import stage_of_state
    _college = stage_of_state(state) == "college"
    ceil = _minute_setting(cfg, "home_wake_latest", (12 * 60 if _college else 10 * 60 + 30))
    ceil = _clamp(ceil, 8 * 60, clock.HOME_WAKE_CEIL)
    if _college:
        ceil = max(ceil, 11 * 60 + 30)
    if phase == calendar_mod.HOLIDAY_REST:
        # 还睡债的日子里允许比配置上限多赖一会儿（仍在 clock 的 11:30 硬顶内）
        ceil = min(clock.HOME_WAKE_CEIL, ceil + int(45 * _sleep_debt(state)))
    floor = _clamp(_minute_setting(cfg, "home_wake_earliest", 8 * 60),
                   clock.HOME_WAKE_FLOOR, ceil)
    wake = _clamp(wake, floor, ceil)
    if phase == calendar_mod.HOLIDAY_WINDDOWN:
        school_wake = clock.MORNING_WAKE_BASE
        wake = int(round(school_wake + (1.0 - p) * (wake - school_wake)))
        wake = _clamp(wake, clock.HOME_WAKE_FLOOR, clock.HOME_WAKE_CEIL)
    return wake


# ---------------------------------------------------------------- 对外

def bounds(state: Any, day: date, cfg: Any = None) -> Dict[str, int]:
    """这一天给 clock 的参数：{bedtime, wake, awake_until, evening}。

    - bedtime     今晚几点睡（分钟轴，可 > 1440）
    - wake        今天几点起（只有在家那天会被 clock 采用）
    - awake_until 昨晚熬到几点：今天 00:00 到这一刻她其实还醒着
    - evening     走读教学日放学后：school（晚自习）/ loose（回家自由安排）
    """
    plan = plan_of(state, day, cfg)
    home = clock.is_home_plan(plan)
    rec = _stored(state, day) or {}
    bedtime = int(rec["bedtime"]) if isinstance(rec.get("bedtime"), int) else \
        default_bedtime(state, day, plan, cfg)
    # 旧存档或旧模型决策可能记了 00:xx；宿舍断电边界对它们同样生效。
    from .stages import stage_of_state
    if stage_of_state(state) == "college":
        bedtime = min(bedtime, 23 * 60 + 30)
    # 起床不存：它只由「昨晚几点睡 + 睡多久」决定。存下来会出现
    # 「昨晚改到 01:40 才睡，今天仍按改之前的 09:09 起」这种自相矛盾的账。
    wake = default_wake(state, day, cfg) if home else 0
    last_night = _bedtime_of(state, day - timedelta(days=1), cfg)
    awake_until = _clamp(last_night - clock.MINUTES_PER_DAY, 0, 5 * 60)
    if awake_until < 5:          # 差个一两分钟不值得单开一段
        awake_until = 0
    awake_until = (awake_until // 5) * 5
    if wake:
        awake_until = min(awake_until, max(0, wake - 40))
    # 上学日 06:50±5 分钟：纯函数落在每日边界里，不写回存档，也不扰动周末作息。
    wake_jitter = rng_for(_seed(state), day.isoformat(), "rhythm", "wake").randint(
        -clock.MORNING_WAKE_JITTER, clock.MORNING_WAKE_JITTER)
    return {"bedtime": bedtime, "wake": wake, "awake_until": awake_until,
            "evening": evening_of(state, day, cfg), "wake_jitter": wake_jitter}


def record(state: Any, day: date, *, bedtime: Optional[int] = None,
           wake: Optional[int] = None, source: str = "auto",
           decided: Optional[bool] = None,
           evening: Optional[str] = None) -> Dict[str, Any]:
    """把某天的作息写进 state.evolution（幂等；只覆盖给了的字段）。"""
    store = _store(state)
    key = day.isoformat()
    rec = dict(store.get(key) or {})
    plan = plan_of(state, day)
    rec["plan"] = plan
    if bedtime is not None:
        rec["bedtime"] = _clamp(int(bedtime), clock.BEDTIME_FLOOR, clock.BEDTIME_CEIL)
    if wake is not None:
        rec["wake"] = _clamp(int(wake), clock.HOME_WAKE_FLOOR, clock.HOME_WAKE_CEIL)
    if evening is not None:
        rec["evening"] = str(evening) if str(evening) in clock.EVENING_MODES else \
            default_evening(state, day)
    if decided is not None:
        rec["decided"] = bool(decided)
    rec["source"] = str(source)
    # 不记 wall-clock：存档必须与「什么时候算的」无关，否则两次重放会不一致
    store[key] = rec
    _prune(store)
    return rec


def _prune(store: Dict[str, Any]) -> None:
    if len(store) <= KEEP_DAYS:
        return
    for key in sorted(store.keys())[:-KEEP_DAYS]:
        store.pop(key, None)


def ensure_day(state: Any, day: date, cfg: Any = None) -> Dict[str, int]:
    """保证这一天的作息有记录（默认值也算记录），返回给 clock 的参数。

    傍晚的安排和入睡时间一起在这里定死：它们都依赖「此刻的状态」，如果一直现算，
    补算历史时「列时段表」和「结算」会用两套不同的状态，账就对不上了。
    """
    if _stored(state, day) is None:
        plan = plan_of(state, day, cfg)
        record(state, day, bedtime=default_bedtime(state, day, plan, cfg),
               evening=default_evening(state, day, cfg), source="auto")
    return bounds(state, day, cfg)


def set_bedtime(state: Any, day: date, minute: int, *, source: str = "manual",
                cfg: Any = None) -> Dict[str, Any]:
    """改当晚的入睡时间（LLM 的决定或 WebUI 的手动设置）。"""
    value = _clamp(int(minute), clock.BEDTIME_FLOOR, clock.BEDTIME_CEIL)
    from .stages import stage_of_state
    if stage_of_state(state) == "college":
        value = min(value, 23 * 60 + 30)            # 宿舍 23:30 断电，边界不随模型决策后移
    elif clock.is_boarding(_difficulty(state)):
        value = min(value, clock.MINUTES_PER_DAY)   # 宿舍有熄灯，熬不过零点
    rec = record(state, day, bedtime=value, source=source, decided=True)
    return rec


def needs_decision(state: Any, day: date, now: datetime, cfg: Any = None) -> bool:
    """今晚要不要问模型「几点睡」：开了开关、到了决策点、今天还没定过。"""
    if not bool(_rc(cfg, "llm_bedtime", True)):
        return False
    llm = getattr(cfg, "llm", None)
    if llm is not None and not bool(getattr(llm, "enabled", True)):
        return False
    hour = _as_int(_rc(cfg, "decide_hour", 20), 20)
    if now.hour < hour:
        return False
    rec = _stored(state, day)
    if rec and rec.get("decided"):
        return False
    if rec and str(rec.get("source")) in ("llm", "manual"):
        return False
    return True


def prompt(state: Any, day: date, now: datetime, cfg: Any = None) -> str:
    """问模型「今晚几点睡」的输入。只让它回一个钟点，别的不许说。"""
    name = str(getattr(getattr(state, "self_state", None), "nickname", "") or "她")
    needs = getattr(state, "needs", None)
    try:
        fatigue = float(getattr(needs, "fatigue", 0.4))
        debt = float(getattr(needs, "sleep_debt", 0.3))
        mood = float(getattr(needs, "mood", 0.5))
        stress = float(getattr(needs, "stress", 0.4))
    except (TypeError, ValueError):
        fatigue, debt, mood, stress = 0.4, 0.3, 0.5, 0.4
    plan = plan_of(state, day, cfg)
    home = clock.is_home_plan(plan)
    tomorrow = day + timedelta(days=1)
    try:
        school_tomorrow = calendar_mod.is_school_day(tomorrow, state)
    except Exception:  # noqa: BLE001
        school_tomorrow = not home
    tonight = "明天要上学" if school_tomorrow else "明天不用上学"
    where = "在家" if home else ("在宿舍" if clock.is_boarding(_difficulty(state)) else "在家")
    return "\n".join([
        "# 任务",
        "你现在是%s，一个中国高中生。现在是 %s，%s，%s。"
        % (name, now.strftime("%H:%M"), where, tonight),
        "决定今晚几点上床睡觉。这是你自己的选择，不用按学校的熄灯时间。",
        "",
        "# 此刻的状态",
        "- 疲劳：%.2f（0 一点不累，1 快撑不住）" % fatigue,
        "- 睡债：%.2f（越高越该早点躺）" % debt,
        "- 心情：%.2f；压力：%.2f" % (mood, stress),
        "",
        "# 规则",
        "- 只输出一个时间，24 小时制，格式 HH:MM，例如 23:40 或 00:35。",
        "- 允许范围 20:30 到次日 02:00。",
        "- 不要解释，不要加引号，不要写别的任何字。",
    ])


def describe(state: Any, day: date, cfg: Any = None) -> Dict[str, Any]:
    """给 WebUI / 调试看的一句话作息：几点睡、几点起、放学后怎么过、谁定的。"""
    plan = plan_of(state, day, cfg)
    rec = _stored(state, day) or {}
    bounds_now = bounds(state, day, cfg)
    return {
        "plan": plan,
        "home": clock.is_home_plan(plan),
        "bedtime": fmt(bounds_now["bedtime"]),
        "wake": fmt(bounds_now["wake"]) if bounds_now.get("wake") else "",
        "evening": str(bounds_now.get("evening") or clock.EVENING_SCHOOL),
        "source": str(rec.get("source") or "auto"),
        "decided": bool(rec.get("decided")),
    }


__all__ = [
    "STORE_KEY", "fmt", "parse_hhmm", "plan_of", "is_home_day",
    "default_bedtime", "default_wake", "default_evening", "evening_of",
    "set_evening", "bounds", "record", "ensure_day",
    "set_bedtime", "needs_decision", "prompt", "describe",
]
