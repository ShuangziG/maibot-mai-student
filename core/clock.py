# -*- coding: utf-8 -*-
"""时段骨架：制度即数据。

设计文档第二节的时段表在这里落地成三样东西：

1. 一张 **24 小时完整平铺** 的基准表（_PLANS），每行只有 (key, 起, 止)；
2. 三档难度的 **窗口裁剪规则**（_EDITS）：把某段时间整体换成另一种内容，
   而不是在代码里写 if —— 简单档没有早自习，就是「07:10-07:40 换成通勤」；
3. 一个 **收口函数**（slots_for_kind）：裁剪后重新排序、合并相邻同期段、编号，
   保证结果仍然是一张无重叠无空隙的 24 小时平铺表。

为什么必须平铺：elapsed_slots 要能跨午夜、跨周末、跨周地把「该结算的时段」
一个不多一个不少地列出来。只要每天的表都是平铺，就不可能「同一时段被算两次」，
也不可能有一段时间没人管。

命名约定：
- key  ：语义键，稳定、跨档一致，用来生成 Slot.id（同时也是 rng 的盐之一）
- name ：给人看的中文名
- kind ：class / break / meal / rest / study / sleep / free
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .models import DIFFICULTIES, DIFFICULTY_EASY, DIFFICULTY_HARD, DIFFICULTY_NORMAL

# ---------------------------------------------------------------- 常量

KIND_CLASS = "class"
KIND_BREAK = "break"
KIND_MEAL = "meal"
KIND_REST = "rest"
KIND_STUDY = "study"
KIND_SLEEP = "sleep"
KIND_FREE = "free"

MINUTES_PER_DAY = 24 * 60

#: 计划种类（由难度档 + 星期几决定；节假日由 calendar 覆盖成 weekend）
PLAN_TEACHING = "teaching"
PLAN_WEEKEND = "weekend"
PLAN_WEEKEND_RETURN = "weekend_return"

PLAN_KINDS = (PLAN_TEACHING, PLAN_WEEKEND, PLAN_WEEKEND_RETURN)

#: 时段的中文名（单一真源：中文名只在这里出现一次）
_NAMES: Dict[str, str] = {
    "sleep": "睡眠",
    "sleep_late": "睡眠",
    "wake": "起床洗漱",
    "morning_exercise": "早操·晨跑",
    "commute": "出门通勤",
    "arrive": "到校",
    "before_class": "课前自由",
    "morning_study": "早读",
    "exercise": "大课间·出操",
    "break_1": "课间",
    "break_2": "课间",
    "break_3": "课间",
    "break_4": "课间",
    "break_big": "大课间·跑操",
    "break_evening": "课间",
    "lunch": "午餐",
    "dinner": "晚餐",
    "breakfast": "早饭",
    "nap": "午休",
    "prep": "预备",
    "activity": "大课间·活动课",
    "self_study": "课后自习",
    "evening_read": "晚读",
    "study_1": "晚自习一",
    "study_2": "晚自习二",
    "evening_free": "晚间自由",
    "afternoon_free": "放学自由",
    "wash": "洗漱",
    "dorm": "宿舍卧谈",
    "before_sleep": "睡前",
    "free_am": "自由",
    "free_pm": "自由",
    "free_evening": "自由",
    "free_night": "自由",
    # 在家的一天（周末/假期）：只有吃饭睡觉是锚，其余都是一段段自由时间
    "free_morning": "自由",
    "free_forenoon": "自由",
    "free_noon": "自由",
    "free_afternoon": "自由",
    "free_dusk": "自由",
    "free_evening2": "自由",
    "free_late": "自由",
    "return": "返校路上",
    "after_school": "放学后",
    "cleaning_daily": "值日扫除",
    "commute_home": "回家路上",
    "home_evening": "在家·夜里",
}
for _i, _cn in enumerate(
    ("第一节", "第二节", "第三节", "第四节", "第五节", "第六节", "第七节"), start=1
):
    _NAMES["period_%d" % _i] = _cn

#: 时段类型（同样单一真源）
_KINDS: Dict[str, str] = {
    "sleep": KIND_SLEEP,
    "sleep_late": KIND_SLEEP,
    "wake": KIND_REST,
    "morning_exercise": KIND_BREAK,
    "commute": KIND_FREE,
    "arrive": KIND_BREAK,
    "morning_study": KIND_STUDY,
    "exercise": KIND_BREAK,
    "break_1": KIND_BREAK,
    "break_2": KIND_BREAK,
    "break_3": KIND_BREAK,
    "break_4": KIND_BREAK,
    "break_big": KIND_BREAK,
    "break_evening": KIND_BREAK,
    "lunch": KIND_MEAL,
    "dinner": KIND_MEAL,
    "breakfast": KIND_MEAL,
    "nap": KIND_REST,
    "prep": KIND_BREAK,
    "activity": KIND_BREAK,
    "self_study": KIND_STUDY,
    "evening_read": KIND_STUDY,
    "study_1": KIND_STUDY,
    "study_2": KIND_STUDY,
    "evening_free": KIND_FREE,
    "afternoon_free": KIND_FREE,
    "wash": KIND_REST,
    "dorm": KIND_FREE,
    "before_sleep": KIND_REST,
    "free_am": KIND_FREE,
    "free_pm": KIND_FREE,
    "free_evening": KIND_FREE,
    "free_night": KIND_FREE,
    "free_morning": KIND_FREE,
    "free_forenoon": KIND_FREE,
    "free_noon": KIND_FREE,
    "free_afternoon": KIND_FREE,
    "free_dusk": KIND_FREE,
    "free_evening2": KIND_FREE,
    "free_late": KIND_FREE,
    "return": KIND_FREE,
    "after_school": KIND_FREE,
    "cleaning_daily": KIND_REST,
    "commute_home": KIND_FREE,
    "home_evening": KIND_FREE,
}
for _i in range(1, 8):
    _KINDS["period_%d" % _i] = KIND_CLASS


# ---------------------------------------------------------------- 基准表

#: 普通档的教学日：7 节课 + 三处大课间 + 四段课间 + 午餐午休 + 一节晚自习
_PLANS: Dict[str, Tuple[Tuple[str, str, str], ...]] = {
    #: 按真实课表排：早读 7:40、七节正课、大课间固定在第一节下课后、
    #: 下午没有大课间、晚自习两节各 40 分钟（20:10 / 21:00），21:40 放学。
    PLAN_TEACHING: (
        ("sleep", "00:00", "06:20"),
        ("wake", "06:20", "06:40"),             # 洗漱、穿衣、找校牌
        ("breakfast", "06:40", "07:00"),        # 在家吃早饭，不拿通勤时间凑一顿饭
        ("commute", "07:00", "07:20"),          # 走读出门
        ("arrive", "07:20", "07:40"),           # 到校、交作业、抄板报
        ("morning_study", "07:40", "08:00"),    # 早读
        ("period_1", "08:00", "08:45"),
        ("break_big", "08:45", "09:05"),        # 大课间：下楼长跑 + 广播体操
        ("period_2", "09:05", "09:50"),
        ("break_1", "09:50", "10:00"),
        ("period_3", "10:00", "10:45"),
        ("break_2", "10:45", "10:55"),
        ("period_4", "10:55", "11:40"),
        ("lunch", "11:40", "12:30"),
        ("nap", "12:30", "14:15"),              # 午休到 14:15
        ("prep", "14:15", "14:30"),
        ("period_5", "14:30", "15:15"),
        ("break_3", "15:15", "15:25"),
        ("period_6", "15:25", "16:10"),
        ("break_4", "16:10", "16:20"),
        ("period_7", "16:20", "17:05"),         # 周一=班会、周五=大扫除（由 timetable 决定科目）
        ("after_school", "17:05", "18:00"),     # 放学后：打球、买零食、回宿舍
        ("dinner", "18:00", "18:50"),
        ("evening_free", "18:50", "20:10"),     # 晚自习前
        ("study_1", "20:10", "20:50"),
        ("break_evening", "20:50", "21:00"),
        ("study_2", "21:00", "21:40"),
        ("cleaning_daily", "21:40", "21:55"),   # 值日扫除（按学号轮）
        ("wash", "21:55", "22:30"),
        ("dorm", "22:30", "23:00"),
        ("before_sleep", "23:00", "23:30"),
        ("sleep_late", "23:30", "24:00"),
    ),
    #: 周末/假期（走读在家）：**不再是一张学校作息的翻版**。
    #: 这一天的表由 core/rhythm 按「几点起、几点睡」现算（见 _home_segs）：
    #: 只有睡眠、早饭、午饭、晚饭、洗漱是锚，其余全是自由时间。
    #: 以前这里写死 08:30 起床 / 11:30 午饭 / 12:30 午休，等于把学校节奏搬到家里。

    #: 困难档的周日：白天在家，傍晚返校，晚上照常两节晚自习
    PLAN_WEEKEND_RETURN: (
        ("sleep", "00:00", "07:00"),
        ("breakfast", "07:00", "08:00"),
        ("free_am", "08:00", "12:00"),
        ("lunch", "12:00", "13:00"),
        ("nap", "13:00", "14:30"),
        ("free_pm", "14:30", "16:00"),
        ("return", "16:00", "17:30"),
        ("dinner", "17:30", "18:50"),
        ("evening_free", "18:50", "20:10"),
        ("study_1", "20:10", "20:50"),
        ("break_evening", "20:50", "21:00"),
        ("study_2", "21:00", "21:40"),
        ("cleaning_daily", "21:40", "21:55"),
        ("wash", "21:55", "22:30"),
        ("dorm", "22:30", "23:00"),
        ("before_sleep", "23:00", "23:30"),
        ("sleep_late", "23:30", "24:00"),
    ),
}

def is_boarding(difficulty: str) -> bool:
    """是否住宿。只有困难档住宿；简单与普通都是走读。

    这个判定必须集中一处：地点、NPC 名单、夜间时段都靠它，
    各处自己写 `== EASY` 就会分叉（我们踩过：走读生被排进宿舍）。
    """
    return normalize_difficulty(difficulty) == DIFFICULTY_HARD


def is_home_plan(plan: str) -> bool:
    """这一天是不是「离家的一天」（周末/假期）。

    注意它和 is_boarding 不是一回事：困难档周六仍然上课，周日白天在家、晚上返校。
    真正判断「此刻在不在学校」要用 plan + 时段 id，见 world.on_slot。
    """
    return str(plan) == PLAN_WEEKEND


def home_place(difficulty: str) -> str:
    """晚上回哪儿：走读回家，住宿回宿舍。"""
    return "宿舍" if is_boarding(difficulty) else "家"


#: 三档难度的裁剪规则：(计划种类, 难度) -> ((起, 止, 换成哪个 key), ...)
#: 简单档＝走读五天、无早晚自习、07:50 到校；困难档＝住宿六天、两节晚自习。
_EDITS: Dict[Tuple[str, str], Tuple[Tuple[str, str, str], ...]] = {
    #: 简单档：走读五天、没有早读（7:40 到校，课前自由活动）、只有一节晚自习，21:00 之后回家
    (PLAN_TEACHING, DIFFICULTY_EASY): (
        ("07:40", "08:00", "free_am"),
        ("21:00", "21:55", "commute_home"),
        ("21:55", "22:30", "home_evening"),
        ("22:30", "23:30", "home_evening"),
    ),
    #: 普通档也是**走读**：21:55 值日结束就回家，没有宿舍这一站。
    #: 之前这里缺规则，于是走读生被排进了「洗漱·回宿舍 → 宿舍卧谈」，
    #: 等于把人送进她根本没住的宿舍。
    (PLAN_TEACHING, DIFFICULTY_NORMAL): (
        ("21:55", "22:30", "commute_home"),
        ("22:30", "23:30", "home_evening"),
    ),
    #: 困难档：住宿六天；教学日早晨同样按 06:50±5 分钟起床，晚自习两节照旧。
    (PLAN_WEEKEND, DIFFICULTY_EASY): (
        ("00:00", "09:00", "sleep"),
    ),
    (PLAN_WEEKEND, DIFFICULTY_HARD): (
        ("00:00", "08:00", "sleep"),
    ),
}


#: 上学日固定到校边界与可变的起床、洗漱、早饭。07:40 是到校，不是提前二十分钟
#: 到校再交作业或早操；第一节课/早读从 07:40 起，之前不再硬插学校统一活动。
SCHOOL_ARRIVAL_MIN = 7 * 60 + 40
MORNING_WAKE_BASE = 6 * 60 + 50
MORNING_WAKE_JITTER = 5
HOME_BREAKFAST_MINUTES = 15
MORNING_HOME_THRESHOLD_MINUTES = 42


def morning_segments(stage: str, difficulty: str, wake_jitter: Optional[int] = None) -> List["_Seg"]:
    """教学日清晨：06:50±5 分钟起，洗漱 5–9 分钟，再决定在家吃或楼下带着走。

    wake_jitter 由 rhythm 用（seed, day）确定性给出，缺省为 0。走读生 07:40
    到校；时间够就在家坐 15 分钟吃，不够就在楼下早餐店买了，余下路程边走边吃。
    住宿生没有通勤，洗漱后直接去食堂。这里只排时间，菜单、地点和扣款由 meals 决定。
    """
    try:
        j = max(-MORNING_WAKE_JITTER, min(MORNING_WAKE_JITTER, int(round(float(wake_jitter or 0)))))
    except (TypeError, ValueError, OverflowError):
        j = 0
    diff = normalize_difficulty(difficulty)
    st = str(stage or "senior").strip().lower()
    wake = MORNING_WAKE_BASE + j
    wash = 5 + ((j + 5) * 4) // 10  # 5..9 分钟，不把二十当默认
    washed = wake + wash
    segs = [_Seg("sleep", 0, wake), _Seg("wake", wake, washed)]
    if st in ("junior", "senior") and is_boarding(diff):
        ends = min(SCHOOL_ARRIVAL_MIN, washed + HOME_BREAKFAST_MINUTES)
        segs.append(_Seg("breakfast", washed, ends))
        if ends < SCHOOL_ARRIVAL_MIN:
            # 住校生不用赶路；吃完离早读还有一会儿，留白就行，不硬塞早操或交作业。
            segs.append(_Seg("before_class", ends, SCHOOL_ARRIVAL_MIN))
        return segs
    available = SCHOOL_ARRIVAL_MIN - washed
    if available >= MORNING_HOME_THRESHOLD_MINUTES:
        # 够 15 分钟吃完、还留至少 27 分钟出门，才坐下吃。
        ends = washed + HOME_BREAKFAST_MINUTES
        segs.append(_Seg("breakfast", washed, ends))
    else:
        # 起迟了一点：下楼买份能拿走的，早餐 + 步行合在这段通勤里。
        grab = 8 + max(0, min(3, j - 2))
        ends = min(SCHOOL_ARRIVAL_MIN, washed + grab)
        segs.append(_Seg("breakfast", washed, ends))
    if ends < SCHOOL_ARRIVAL_MIN:
        segs.append(_Seg("commute", ends, SCHOOL_ARRIVAL_MIN))
    return segs

# ---------------------------------------------------------------- 在家的那一天

#: 兜底作息（真正的值由 core/rhythm 依据状态与 LLM 的决定给出）
HOME_WAKE: Dict[str, int] = {
    DIFFICULTY_EASY: 8 * 60 + 30,
    DIFFICULTY_NORMAL: 8 * 60 + 30,
    DIFFICULTY_HARD: 8 * 60,
}
HOME_BEDTIME: Dict[str, int] = {
    DIFFICULTY_EASY: 23 * 60 + 30,
    DIFFICULTY_NORMAL: 23 * 60 + 30,
    DIFFICULTY_HARD: 23 * 60,
}

#: 允许的作息区间：睡懒觉也不该睡到下午，熬夜也不该通宵
HOME_WAKE_FLOOR = 6 * 60 + 30        # 06:30
HOME_WAKE_CEIL = 11 * 60 + 30        # 11:30
BEDTIME_FLOOR = 20 * 60 + 30         # 20:30
BEDTIME_CEIL = 26 * 60               # 次日 02:00（写在当天分钟轴上）

#: 放学以后那半晚怎么过（只对**走读**的教学日有效；住宿生有熄灯与晚自习）
EVENING_SCHOOL = "school"            # 照制度：晚自习 + 值日，然后回家
EVENING_LOOSE = "loose"              # 放学就回家：只有吃饭睡觉是锚，其余是她的自由时间
EVENING_MODES = (EVENING_SCHOOL, EVENING_LOOSE)
#: 松动从这一刻开始：第七节下课。之前的课表一个字都不动（制度只管在校这一段）。
LOOSE_CUT_MIN = 17 * 60 + 5

#: 自由时间切块的粒度：每块 60~100 分钟。切块只为让引擎「一小时左右结算一次」，
#: 名字一律叫「自由」——它不代表任何制度安排。
_FREE_CHUNK_MIN = 60
_FREE_CHUNK_MAX = 100


def _split_free(start: int, end: int, keys: Sequence[str]) -> List["_Seg"]:
    """把一段自由时间切成 n 块，用 keys 里前 n 个语义键（每块 id 唯一）。"""
    if end <= start or not keys:
        return []
    span = end - start
    n = int(span / ((_FREE_CHUNK_MIN + _FREE_CHUNK_MAX) / 2.0) + 0.5)
    n = max(1, min(len(keys), n or 1))
    out: List["_Seg"] = []
    for i in range(n):
        a = start + int(round(span * i / float(n)))
        b = start + int(round(span * (i + 1) / float(n)))
        if b > a:
            out.append(_Seg(keys[i], a, b))
    return out


def _home_segs(wake: Optional[int] = None, bedtime: Optional[int] = None,
               difficulty: str = DIFFICULTY_NORMAL) -> List["_Seg"]:
    """在家的完整一天：睡眠 → 洗漱 → 早饭 → 自由 → 午饭 → 自由 → 晚饭 → 自由 → 洗漱 → 自由 → 睡。

    这张表**没有课、没有自习、没有午休制度**：只有吃饭睡觉这几个生理锚点，
    其余时间都是「自由」，具体做什么交给 sim/home_life 与叙事层。
    """
    diff = normalize_difficulty(difficulty)
    wake = HOME_WAKE.get(diff, 8 * 60 + 30) if wake is None else int(wake)
    bedtime = HOME_BEDTIME.get(diff, 23 * 60 + 30) if bedtime is None else int(bedtime)
    wake = max(HOME_WAKE_FLOOR, min(HOME_WAKE_CEIL, wake))
    bedtime = max(BEDTIME_FLOOR, min(BEDTIME_CEIL, bedtime))
    if bedtime <= wake + 8 * 60:        # 时间报反了/睡了一整天：拉回一个合理的夜
        bedtime = min(BEDTIME_CEIL, wake + 14 * 60)

    segs: List[_Seg] = [_Seg("sleep", 0, wake)]
    cur = wake
    segs.append(_Seg("wake", cur, cur + 20))
    cur += 20
    segs.append(_Seg("breakfast", cur, cur + 50))
    cur += 50

    lunch = max(cur + 60, 11 * 60 + 50)
    lunch = min(lunch, 13 * 60 + 40, bedtime - 8 * 60)
    lunch = max(lunch, cur + 40)
    segs.extend(_split_free(cur, lunch, ("free_morning", "free_forenoon")))
    segs.append(_Seg("lunch", lunch, lunch + 50))
    cur = lunch + 50

    dinner = max(cur + 100, 18 * 60 + 10)
    dinner = min(dinner, 19 * 60 + 40, bedtime - 3 * 60)
    dinner = max(dinner, cur + 60)
    segs.extend(_split_free(cur, dinner, ("free_noon", "free_afternoon", "free_dusk")))
    segs.append(_Seg("dinner", dinner, dinner + 50))
    cur = dinner + 50

    wash = max(cur + 30, 21 * 60 + 20)
    wash = min(wash, bedtime - 60)
    wash = max(wash, cur + 20)
    segs.extend(_split_free(cur, wash, ("free_evening", "free_evening2")))
    segs.append(_Seg("wash", wash, wash + 25))
    cur = wash + 25

    if bedtime <= MINUTES_PER_DAY - 10:
        segs.extend(_split_free(cur, bedtime - 20, ("free_late",)))
        segs.append(_Seg("before_sleep", max(cur, bedtime - 20), bedtime))
        segs.append(_Seg("sleep_late", bedtime, MINUTES_PER_DAY))
    else:
        # 熬到零点（或以后）：当天剩下的都算自由，第二天早上那段用 awake_until 补
        segs.extend(_split_free(cur, MINUTES_PER_DAY, ("free_late", "free_night")))
    return segs


def _loose_evening_segs(start: int, bedtime: Optional[int]) -> List["_Seg"]:
    """走读生「放学就回家」的半晚：通勤 → 晚饭 → 自由 → 洗漱 → 自由 → 睡。

    和 _home_segs 是同一套逻辑，只是接在第七节下课之后：学校那一段一个字不动，
    之后的锚只剩吃饭、睡觉、洗漱，其余全是自由时间——做什么由 core/intent 决定。
    """
    bed = 23 * 60 + 30 if bedtime is None else int(bedtime)
    bed = max(BEDTIME_FLOOR, min(BEDTIME_CEIL, bed))
    segs: List[_Seg] = []
    cur = start
    segs.append(_Seg("commute_home", cur, cur + 40))
    cur += 40

    dinner = max(cur + 20, 18 * 60 + 40)
    dinner = min(dinner, 19 * 60 + 40, bed - 3 * 60)
    dinner = max(dinner, cur + 10)
    segs.extend(_split_free(cur, dinner, ("free_dusk",)))
    segs.append(_Seg("dinner", dinner, dinner + 50))
    cur = dinner + 50

    wash = max(cur + 30, 21 * 60 + 20)
    wash = min(wash, bed - 60)
    wash = max(wash, cur + 20)
    segs.extend(_split_free(cur, wash, ("free_evening", "free_evening2")))
    segs.append(_Seg("wash", wash, wash + 25))
    cur = wash + 25

    if bed <= MINUTES_PER_DAY - 10:
        segs.extend(_split_free(cur, bed - 20, ("free_late",)))
        segs.append(_Seg("before_sleep", max(cur, bed - 20), bed))
        segs.append(_Seg("sleep_late", bed, MINUTES_PER_DAY))
    else:
        # 熬到零点以后：今天剩下的都算自由，第二天 00:00 起那截由 awake_until 补
        segs.extend(_split_free(cur, MINUTES_PER_DAY, ("free_late", "free_night")))
    return segs


# ---------------------------------------------------------------- Slot

@dataclass(frozen=True)
class Slot:
    """一天里的一个时段。frozen：时段表是常量，谁都不许改。"""

    id: str
    name: str
    start: str
    end: str
    kind: str
    index: int

    @property
    def start_min(self) -> int:
        return _parse_hm(self.start)

    @property
    def end_min(self) -> int:
        return _parse_hm(self.end)

    @property
    def minutes(self) -> int:
        return self.end_min - self.start_min

    @property
    def period(self) -> Optional[int]:
        """第几节课（仅 class 时段有值，1..7）。课表对齐就靠它。"""
        if self.kind != KIND_CLASS or not self.id.startswith("period_"):
            return None
        try:
            return int(self.id[len("period_"):])
        except ValueError:
            return None

    def contains_min(self, minute_of_day: int) -> bool:
        return self.start_min <= minute_of_day < self.end_min

    def contains(self, hhmm: time) -> bool:
        return self.contains_min(hhmm.hour * 60 + hhmm.minute)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "start": self.start,
            "end": self.end,
            "kind": self.kind,
            "index": self.index,
        }


# ---------------------------------------------------------------- 内部工具

def _parse_hm(text: str) -> int:
    """把 HH:MM 换成当天分钟数；允许 24:00。"""
    hh, _, mm = str(text).partition(":")
    h, m = int(hh), int(mm or 0)
    if h == 24 and m == 0:
        return MINUTES_PER_DAY
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError("非法时刻：%r" % (text,))
    return h * 60 + m


def _fmt_hm(minutes: int) -> str:
    if minutes >= MINUTES_PER_DAY:
        return "24:00"
    return "%02d:%02d" % (minutes // 60, minutes % 60)


@dataclass(frozen=True)
class _Seg:
    """裁剪期的中间结构：只有 key 与分钟区间，便于整段切窗替换。"""

    key: str
    start_min: int
    end_min: int


def normalize_difficulty(difficulty: object) -> str:
    """难度档兜底：认不出来的一律当普通档，不让引擎因为配置脏值崩掉。"""
    text = str(difficulty or "").strip().lower()
    if text in DIFFICULTIES:
        return text
    alias = {
        "简单": DIFFICULTY_EASY,
        "普通": DIFFICULTY_NORMAL,
        "困难": DIFFICULTY_HARD,
        "easy": DIFFICULTY_EASY,
        "normal": DIFFICULTY_NORMAL,
        "hard": DIFFICULTY_HARD,
    }
    return alias.get(text, DIFFICULTY_NORMAL)


def day_kind(difficulty: str, weekday: int) -> str:
    """星期几 + 难度档 -> 计划种类。

    这里只管「星期几」；节假日由 calendar 判断后直接把计划种类交进来，
    两边不互相猜——时钟不该知道校历，校历负责挑表。
    """
    diff = normalize_difficulty(difficulty)
    wd = int(weekday) % 7
    if wd <= 4:
        return PLAN_TEACHING
    if wd == 5:
        # 困难档周六正课；其余档周六不上课
        return PLAN_TEACHING if diff == DIFFICULTY_HARD else PLAN_WEEKEND
    return PLAN_WEEKEND_RETURN if diff == DIFFICULTY_HARD else PLAN_WEEKEND


def _apply_edit(segs: List[_Seg], start: int, end: int, key: str) -> List[_Seg]:
    """把 [start, end) 整体换成 key 所代表的时段，与它相交的段按需切断。"""
    out: List[_Seg] = []
    for seg in segs:
        if seg.end_min <= start or seg.start_min >= end:
            out.append(seg)
            continue
        if seg.start_min < start:
            out.append(_Seg(seg.key, seg.start_min, start))
        if seg.end_min > end:
            out.append(_Seg(seg.key, end, seg.end_min))
    out.append(_Seg(key, start, end))
    return out


def _merge(segs: Sequence[_Seg]) -> List[_Seg]:
    """排序 + 合并 key 相同且首尾相接的段（简单档的「通勤」会由三段并成一段）。"""
    ordered = sorted(segs, key=lambda s: s.start_min)
    out: List[_Seg] = []
    for seg in ordered:
        if out and out[-1].key == seg.key and out[-1].end_min == seg.start_min:
            out[-1] = _Seg(seg.key, out[-1].start_min, seg.end_min)
        else:
            out.append(seg)
    return out


def _to_slots(segs: Sequence[_Seg]) -> Tuple[Slot, ...]:
    """中间结构 -> Slot 元组；同一 key 多次出现时按次序加后缀，保证 id 唯一。"""
    seen: Dict[str, int] = {}
    slots: List[Slot] = []
    for index, seg in enumerate(segs):
        n = seen.get(seg.key, 0) + 1
        seen[seg.key] = n
        sid = seg.key if n == 1 else "%s_%d" % (seg.key, n)
        slots.append(
            Slot(
                id=sid,
                name=_NAMES.get(seg.key, seg.key),
                start=_fmt_hm(seg.start_min),
                end=_fmt_hm(seg.end_min),
                kind=_KINDS.get(seg.key, KIND_FREE),
                index=index,
            )
        )
    return tuple(slots)


# ---------------------------------------------------------------- 对外接口

def _set_sleep_onset(segs: List["_Seg"], bedtime: int) -> List["_Seg"]:
    """把「今晚几点睡」落到表上。

    基准表里上床时间是个常数（23:30）。如果她决定晚一点睡，
    不能只把 [bedtime, 24:00) 改成睡眠——基准表里那段本来就是 sleep_late，
    改完会跟它合并、起点还是 23:30。所以要先把基准的「准备睡/睡下」
    整段改成自由（她还醒着），再切出新的一刀。
    """
    onset: Optional[int] = None
    for seg in segs:
        if seg.key in ("before_sleep", "sleep_late"):
            onset = seg.start_min if onset is None else min(onset, seg.start_min)
    if onset is not None and onset < bedtime:
        segs = _apply_edit(segs, onset, MINUTES_PER_DAY, "free_night")
    if bedtime < MINUTES_PER_DAY:
        segs = _apply_edit(segs, bedtime, MINUTES_PER_DAY, "sleep_late")
    return segs


def slots_for_kind(
    plan: str,
    difficulty: str,
    *,
    bedtime: Optional[int] = None,
    wake: Optional[int] = None,
    awake_until: Optional[int] = None,
    evening: Optional[str] = None,
    wake_jitter: Optional[int] = None,
) -> List[Slot]:
    """按「计划种类 + 难度档」生成当天完整时段表（已裁剪、已合并、已编号）。

    四个可调参数（都由 core/rhythm 给，给 None 就退回静态基准表）：
    - wake        今天几点起（只对在家的一天有效；上学日的起床时间是学校定的）
    - bedtime     今晚几点睡（写在当天分钟轴上，可以超过 1440 表示过了零点）
    - awake_until 昨天熬到几点才睡：今天 00:00 到这一刻之间她其实还醒着
    - evening     走读的教学日放学后怎么过：school＝照制度上晚自习，loose＝回家自由安排
    - wake_jitter 上学日 06:50 起床的浮动分钟数（-5..+5），只影响清晨；不改周末懒觉
    """
    diff = normalize_difficulty(difficulty)
    kind = plan if plan in _PLANS or plan == PLAN_WEEKEND else PLAN_WEEKEND
    if kind == PLAN_WEEKEND:
        segs = _home_segs(wake, bedtime, diff)
    else:
        segs = [_Seg(key, _parse_hm(a), _parse_hm(b)) for key, a, b in _PLANS[kind]]
        if kind == PLAN_TEACHING:
            segs = morning_segments("senior", diff, wake_jitter)
            # 07:40 到校后直接接学校原有早读/正课；旧的 arrive/早操不再追加。
            segs.extend(s for s in [_Seg(k, _parse_hm(a), _parse_hm(b)) for k, a, b in _PLANS[kind]] if s.start_min >= SCHOOL_ARRIVAL_MIN)
        for start, end, key in _EDITS.get((kind, diff), ()):  # 裁剪规则是数据，不是 if 堆
            segs = _apply_edit(segs, _parse_hm(start), _parse_hm(end), key)
        if (kind == PLAN_TEACHING and str(evening or "") == EVENING_LOOSE
                and not is_boarding(diff)):
            # 放学就回家：第七节下课之前的表一个字不动，之后换成「通勤→晚饭→自由→洗漱→睡」
            head = [seg for seg in segs if seg.end_min <= LOOSE_CUT_MIN]
            segs = head + _loose_evening_segs(LOOSE_CUT_MIN, bedtime)
        elif bedtime is not None:
            bed = max(BEDTIME_FLOOR, min(BEDTIME_CEIL, int(bedtime)))
            segs = _set_sleep_onset(segs, bed)
            # 超过 24:00 时当天尾巴本来就是自由时段，不用改；第二天用 awake_until 补
    if awake_until:
        cut = max(0, min(MINUTES_PER_DAY, int(awake_until)))
        if cut > 0:
            segs = _apply_edit(segs, 0, cut, "free_night")
    return list(_to_slots(_merge(segs)))


def slots_for(difficulty: str, weekday: int) -> List[Slot]:
    """当天全部时段（已按难度档裁剪）。weekday: 0=周一 … 6=周日。"""
    return slots_for_kind(day_kind(difficulty, weekday), difficulty)


def slot_at(difficulty: str, weekday: int, hhmm: time) -> Slot:
    """某一时刻落在哪个时段。表是平铺的，所以一定能命中。"""
    return slot_at_kind(day_kind(difficulty, weekday), difficulty, hhmm)


def slot_at_kind(
    plan: str,
    difficulty: str,
    hhmm: time,
    *,
    bedtime: Optional[int] = None,
    wake: Optional[int] = None,
    awake_until: Optional[int] = None,
    evening: Optional[str] = None,
    wake_jitter: Optional[int] = None,
) -> Slot:
    slots = slots_for_kind(plan, difficulty, bedtime=bedtime, wake=wake,
                           awake_until=awake_until, evening=evening, wake_jitter=wake_jitter)
    minute = hhmm.hour * 60 + hhmm.minute
    for slot in slots:
        if slot.contains_min(minute):
            return slot
    return slots[-1]  # 24:00 整这一瞬间归最后一段


def slot_start(d: date, slot: Slot) -> datetime:
    return datetime(d.year, d.month, d.day) + timedelta(minutes=slot.start_min)


def slot_end(d: date, slot: Slot) -> datetime:
    return datetime(d.year, d.month, d.day) + timedelta(minutes=slot.end_min)


def current_slot(
    difficulty: str,
    now: datetime,
    kind_of_day: Optional[Callable[[date], str]] = None,
    bounds_of_day: Optional[Callable[[date], Optional[Dict[str, int]]]] = None,
) -> Slot:
    """当前时刻所在时段。kind_of_day 由 calendar 提供（节假日走周末表），
    bounds_of_day 由 core/rhythm 提供（今天几点起、昨晚几点睡）。"""
    plan = kind_of_day(now.date()) if kind_of_day else day_kind(difficulty, now.weekday())
    bounds = bounds_of_day(now.date()) if bounds_of_day else None
    return slot_at_kind(plan, difficulty, now.time(), **(bounds or {}))


def elapsed_slots(
    difficulty: str,
    last: datetime,
    now: datetime,
    max_hours: float = 12.0,
) -> List[Tuple[date, Slot]]:
    """(last, now] 区间内已经结束的时段，按时间先后排列。

    合同签名。规则：
    - 只看「结束时刻落在 (last, now]」的时段——结算发生的时点就是时段结束时点；
    - max_hours > 0 时把窗口起点抬到 now - max_hours（离线追平阈值，
      超出的历史交给引擎按「夜间休眠」分支处理）；
    - 跨午夜、跨周末、跨周都由逐日平铺表天然覆盖，同一时段不会出现两次。
    """
    return elapsed_slots_between(difficulty, last, now, max_hours, None)


def elapsed_slots_between(
    difficulty: str,
    last: datetime,
    now: datetime,
    max_hours: float = 12.0,
    kind_of_day: Optional[Callable[[date], str]] = None,
    bounds_of_day: Optional[Callable[[date], Optional[Dict[str, int]]]] = None,
    slots_of_day: Optional[Callable[[date, str, Optional[Dict[str, int]]], Sequence[Slot]]] = None,
) -> List[Tuple[date, Slot]]:
    """elapsed_slots 的可注入版：由调用方给出每天用哪张表（校历说了算），
    以及那天几点起、几点睡（core/rhythm 说了算）。"""
    if not isinstance(last, datetime) or not isinstance(now, datetime):
        raise TypeError("elapsed_slots 需要 datetime")
    if now <= last:
        return []
    if max_hours and max_hours > 0:
        floor = now - timedelta(hours=float(max_hours))
        if last < floor:
            last = floor
    out: List[Tuple[date, Slot]] = []
    day = last.date()
    guard = 0
    while day <= now.date() and guard < 800:
        plan = kind_of_day(day) if kind_of_day else day_kind(difficulty, day.weekday())
        bounds = bounds_of_day(day) if bounds_of_day else None
        table = slots_of_day(day, plan, bounds or {}) if slots_of_day else slots_for_kind(plan, difficulty, **(bounds or {}))
        for slot in table:
            ended = slot_end(day, slot)
            if last < ended <= now:
                out.append((day, slot))
        day += timedelta(days=1)
        guard += 1
    return out


def validate_kind(plan: str, difficulty: str) -> List[str]:
    """自检：平铺是否无空隙、无重叠、无重复段。返回问题列表（空＝合格）。"""
    problems: List[str] = []
    slots = slots_for_kind(plan, difficulty)
    if not slots:
        return ["%s/%s 没有生成任何时段" % (plan, difficulty)]
    if slots[0].start_min != 0:
        problems.append("起点不是 00:00：%s" % slots[0].start)
    if slots[-1].end_min != MINUTES_PER_DAY:
        problems.append("终点不是 24:00：%s" % slots[-1].end)
    for prev, cur in zip(slots, slots[1:]):
        if prev.end_min != cur.start_min:
            problems.append("空隙或重叠：%s 结束 %s，下一个开始 %s" % (prev.id, prev.end, cur.start))
    ids = [s.id for s in slots]
    if len(ids) != len(set(ids)):
        problems.append("时段 id 重复：%s" % ids)
    for slot in slots:
        if slot.minutes <= 0:
            problems.append("时段长度非正：%s" % slot.id)
    return problems


def day_summary(difficulty: str, weekday: int) -> Dict[str, object]:
    """一天的骨架统计，给测试与排障用（课程数/休息总长/时段数）。"""
    slots = slots_for(difficulty, weekday)
    by_kind: Dict[str, int] = {}
    total: Dict[str, int] = {}
    for slot in slots:
        by_kind[slot.kind] = by_kind.get(slot.kind, 0) + 1
        total[slot.kind] = total.get(slot.kind, 0) + slot.minutes
    return {
        "difficulty": normalize_difficulty(difficulty),
        "weekday": int(weekday),
        "plan": day_kind(difficulty, weekday),
        "slot_count": len(slots),
        "class_count": by_kind.get(KIND_CLASS, 0),
        "counts": by_kind,
        "minutes": total,
    }


__all__ = [
    "KIND_CLASS", "KIND_BREAK", "KIND_MEAL", "KIND_REST", "KIND_STUDY",
    "KIND_SLEEP", "KIND_FREE", "PLAN_TEACHING", "PLAN_WEEKEND",
    "PLAN_WEEKEND_RETURN", "PLAN_KINDS", "MINUTES_PER_DAY",
    "HOME_WAKE", "HOME_BEDTIME", "HOME_WAKE_FLOOR", "HOME_WAKE_CEIL",
    "BEDTIME_FLOOR", "BEDTIME_CEIL", "is_home_plan",
    "EVENING_SCHOOL", "EVENING_LOOSE", "EVENING_MODES", "LOOSE_CUT_MIN",
    "Slot", "normalize_difficulty", "day_kind", "slots_for", "slots_for_kind",
    "slot_at", "slot_at_kind", "slot_start", "slot_end", "current_slot",
    "elapsed_slots", "elapsed_slots_between", "validate_kind", "day_summary",
]
