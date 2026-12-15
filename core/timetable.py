# -*- coding: utf-8 -*-
"""课表：种子确定性排课。

排课分两步，两步都只依赖 (seed, 难度档, 周次)，所以同 seed 同周永远同一张表：

1. **分袋**：先决定「每天上哪 7 门」，保证单日内不重复、全周课时数达标、
   副科被摊到不同天（不会一周的体育全堆在周六）；
2. **排序**：再决定「这 7 门按什么顺序上」，把主科往上午挪、体育挪出第一节。

约束（硬）：
- 每天 7 节，7 门不重复；
- 同科不连排（同一段内相邻两节不同科，跨天接缝也不同科）；
- 体育不排第一节；
- 9 门主科每周都上，另有体育/音乐/美术/信息当副科调剂。

约束（软）：主科尽量在上午四节。
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

from .clock import normalize_difficulty
from .models import SUBJECT_HUM, SUBJECT_MAIN, SUBJECT_OTHER, SUBJECT_SCI, SUBJECTS_ALL
from .rng import rng_for, weighted

#: 每天节数、每周天数
PERIODS_PER_DAY = 7
DAYS_PER_WEEK = 6  # 0=周一 … 5=周六（周六只有困难档真正上课）

WEEKDAY_LABEL = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

SUBJECT_MAIN_SET = frozenset(SUBJECT_MAIN)
SUBJECT_MINOR_SET = frozenset(SUBJECT_OTHER)

#: 两个「不是学科但占一节」的内容：周一下午班会、周五下午大扫除。
SPECIAL_NAME_MEETING = "班会"
SPECIAL_NAME_CLEANING = "大扫除"
SUBJECT_SCI_SET = frozenset(SUBJECT_SCI)
SUBJECT_HUM_SET = frozenset(SUBJECT_HUM)

#: 每周课时数（三档各一张）。合计必须是 40 = 7 节 × 6 天 − 2 节特殊课
#: （周一第七节班会、周五第七节大扫除）。单科不超过 6，否则一周里必然有一天
#: 要同一门上两次，违反「每天 7 门不重复」。
_WEEKLY_COUNT: Dict[str, Dict[str, int]] = {
    "easy": {
        "语文": 6, "数学": 6, "英语": 6,
        "物理": 3, "化学": 3, "生物": 3,
        "政治": 2, "历史": 2, "地理": 2,
        "体育": 3, "音乐": 2, "美术": 1, "信息": 1,
    },
    "normal": {
        "语文": 6, "数学": 6, "英语": 6,
        "物理": 4, "化学": 3, "生物": 3,
        "政治": 3, "历史": 2, "地理": 2,
        "体育": 2, "音乐": 1, "美术": 1, "信息": 1,
    },
    "hard": {
        "语文": 6, "数学": 6, "英语": 6,
        "物理": 4, "化学": 4, "生物": 3,
        "政治": 3, "历史": 2, "地理": 2,
        "体育": 1, "音乐": 1, "美术": 1, "信息": 1,
    },
}

#: 上午是第 1..4 节
MORNING_PERIODS = (1, 2, 3, 4)


def weekly_counts(difficulty: str) -> Dict[str, int]:
    """某一档的每周课时表（只读副本，调用方改了不影响排课）。"""
    return dict(_WEEKLY_COUNT[normalize_difficulty(difficulty)])


def _day_capacity(day: int) -> int:
    """某天能排几门学科课：周一/周五的第七节被班会/大扫除占了，只排 6 门。"""
    return PERIODS_PER_DAY - (1 if day in SPECIALS else 0)


def _bag_days(r, counts: Dict[str, int]) -> Dict[int, List[str]]:
    """第一步：把课时分到各天，保证每天互不相同、且不超过当天容量。"""
    bags: Dict[int, List[str]] = {d: [] for d in range(DAYS_PER_WEEK)}
    capacity: Dict[int, int] = {d: _day_capacity(d) for d in range(DAYS_PER_WEEK)}

    # 课时多的科目先排（约束最强），同课时用随机数打破平局，保证跨周有变化
    order = sorted(counts.items(), key=lambda kv: (-kv[1], r.random()))
    for subject, count in order:
        for _ in range(count):
            # 当天已经排过这门课的格子不能再用（每天 7 门不重复）
            cands = [
                (d, 1.0 + 0.65 * capacity[d])
                for d in range(DAYS_PER_WEEK)
                if capacity[d] > 0 and subject not in bags[d]
            ]
            if not cands:
                # 单科课时 > 天数时才可能走到这里；退化成「有空位就放」
                cands = [
                    (d, 1.0 + 0.65 * capacity[d])
                    for d in range(DAYS_PER_WEEK)
                    if capacity[d] > 0
                ]
            if not cands:
                break
            day = weighted(r, cands)
            bags[day].append(subject)
            capacity[day] -= 1

    # 兜底配平：多退少补，被搬走的科目不能是目标日已有的
    for _ in range(64):
        over = [d for d in bags if len(bags[d]) > _day_capacity(d)]
        under = [d for d in bags if len(bags[d]) < _day_capacity(d)]
        if not over or not under:
            break
        src = max(over, key=lambda d: len(bags[d]))
        dst = min(under, key=lambda d: len(bags[d]))
        moved: Optional[str] = None
        for subject in bags[src]:
            if subject not in bags[dst]:
                moved = subject
                break
        if moved is None:
            break
        bags[src].remove(moved)
        bags[dst].append(moved)
    return bags


def _order_day(r, subjects: Sequence[str]) -> List[str]:
    """第二步：把这天的 7 门排出顺序（主科上午、体育不进第一节）。"""
    order = list(subjects)
    r.shuffle(order)

    # 体育不排第一节
    if order[0] in SUBJECT_MINOR_SET:
        for i in range(1, len(order)):
            if order[i] not in SUBJECT_MINOR_SET:
                order[0], order[i] = order[i], order[0]
                break

    # 主科尽量上午：上午的非主科和下午的主科对调
    afternoon = list(range(4, len(order)))
    for p in range(min(4, len(order))):
        if order[p] in SUBJECT_MAIN_SET:
            continue
        for q in afternoon:
            if order[q] in SUBJECT_MAIN_SET:
                order[p], order[q] = order[q], order[p]
                break
    return order


def _fix_seams(prev: Sequence[str], cur: Sequence[str]) -> List[str]:
    """跨天接缝：昨天最后一节与今天第一节不同科（否则算连排）。"""
    order = list(cur)
    if not prev or not order or prev[-1] != order[0]:
        return order
    for i in range(1, len(order)):
        candidate = order[i]
        # 副科提到第一节不合适（体育最忌讳），所以只跟非副科换
        if candidate == prev[-1] or candidate in SUBJECT_MINOR_SET:
            continue
        order[0], order[i] = order[i], order[0]
        return order
    return order


#: 第七节的特殊课：周一班会、周五大扫除。它们是「这一节的内容」，不是额外的一节。
SPECIAL_PERIOD = 7
SPECIALS: Dict[int, str] = {0: SPECIAL_NAME_MEETING, 4: SPECIAL_NAME_CLEANING}


def _apply_specials(week: Dict[int, List[str]]) -> None:
    """周一 / 周五的第七节直接补成班会 / 大扫除（这两天只排了 6 门学科）。"""
    for day, name in SPECIALS.items():
        row = week.setdefault(day, [])
        # 学科只排了 6 门，第七位空着，补上特殊课
        while len(row) < SPECIAL_PERIOD - 1:
            row.append("")
        row.insert(SPECIAL_PERIOD - 1, name) if len(row) < SPECIAL_PERIOD else row.__setitem__(SPECIAL_PERIOD - 1, name)


def build_week(seed: int, difficulty: str, week_no: int) -> Dict[int, list]:
    """生成一周课表：{0..5: [7 个科目]}。同 seed + 同难度档 + 同周次结果一致。"""
    diff = normalize_difficulty(difficulty)
    r = rng_for(int(seed), "timetable", diff, int(week_no))
    bags = _bag_days(r, weekly_counts(diff))

    week: Dict[int, List[str]] = {}
    prev: List[str] = []
    for day in range(DAYS_PER_WEEK):
        ordered = _order_day(r, bags[day])
        ordered = _fix_seams(prev, ordered)
        week[day] = ordered
        prev = ordered
    _apply_specials(week)
    return week


def is_special(subject: Optional[str]) -> bool:
    return str(subject or "") in (SPECIAL_NAME_MEETING, SPECIAL_NAME_CLEANING)


def subjects_of(week: Dict[int, List[str]], weekday: int) -> List[str]:
    """取某一天的 7 门课；越界返回空列表（周日没有正课）。"""
    try:
        return list(week.get(int(weekday), []))
    except (TypeError, ValueError):
        return []


def subject_at(week: Dict[int, List[str]], weekday: int, period: int) -> Optional[str]:
    """第几节课是什么科目；越界返回 None（引擎拿它去取事件上下文）。"""
    subjects = subjects_of(week, weekday)
    try:
        index = int(period) - 1
    except (TypeError, ValueError):
        return None
    if 0 <= index < len(subjects):
        return subjects[index]
    return None


def validate_week(week: Dict[int, List[str]]) -> List[str]:
    """硬约束自检，返回问题列表（空＝合格）。"""
    problems: List[str] = []
    for day in range(DAYS_PER_WEEK):
        subjects = subjects_of(week, day)
        if len(subjects) != PERIODS_PER_DAY:
            problems.append("第 %d 天有 %d 节课" % (day, len(subjects)))
        if len(set(subjects)) != len(subjects):
            problems.append("第 %d 天有重复科目：%s" % (day, subjects))
        # 特殊课的落位必须对：周一第七节班会、周五第七节大扫除，别的天不许有
        if subjects:
            tail = subjects[SPECIAL_PERIOD - 1] if len(subjects) >= SPECIAL_PERIOD else ""
            want = SPECIALS.get(day)
            if want and tail != want:
                problems.append("第 %d 天第七节应为%s，实际是%s" % (day, want, tail))
            if not want and is_special(tail):
                problems.append("第 %d 天不该有%s" % (day, tail))
        if subjects and subjects[0] in SUBJECT_MINOR_SET:
            problems.append("第 %d 天第一节是副科：%s" % (day, subjects[0]))
        for a, b in zip(subjects, subjects[1:]):
            if a == b:
                problems.append("第 %d 天同科连排：%s" % (day, a))
        if subjects and subjects[0] == "体育":
            problems.append("第 %d 天第一节是体育" % day)
    for day in range(DAYS_PER_WEEK - 1):
        cur, nxt = subjects_of(week, day), subjects_of(week, day + 1)
        if cur and nxt and cur[-1] == nxt[0]:
            problems.append("第 %d/%d 天接缝同科：%s" % (day, day + 1, cur[-1]))
    flat = [s for day in range(DAYS_PER_WEEK) for s in subjects_of(week, day)]
    missing = [s for s in SUBJECTS_ALL if s not in flat]
    if missing:
        problems.append("整周缺课：%s" % missing)
    return problems


def week_signature(week: Dict[int, List[str]]) -> Tuple[Tuple[str, ...], ...]:
    """课表的可比较指纹（测试用来判「三档不同」「同 seed 一致」）。"""
    return tuple(tuple(subjects_of(week, day)) for day in range(DAYS_PER_WEEK))


__all__ = [
    "PERIODS_PER_DAY", "DAYS_PER_WEEK", "WEEKDAY_LABEL", "MORNING_PERIODS",
    "weekly_counts", "build_week", "subjects_of", "subject_at",
    "validate_week", "week_signature",
]
