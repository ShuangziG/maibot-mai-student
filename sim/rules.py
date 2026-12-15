# -*- coding: utf-8 -*-
"""sim/rules.py —— 校规硬约束：考勤 / 违纪 / 月考排名 / 班主任约谈

职责（架构文档五点五节 sim/rules.py 的签名合同）：

- `check_slot()`：时段级判定——迟到、缺勤、上课玩手机被抓、上课睡觉被抓。
- `daily_roll()`：日结——名次追踪、班主任约谈触发、月考成绩公布。
- `exam_due()` / `settle_exam()`：月考。排名是**真算**的：
  能力 × 疲劳 × 运气 → 各科分数 → 总分 → 全校名次 + 班级名次 → rank_delta。

设计取舍：
1. 只读写 `RuleState` / `ExamResult` / `Needs`，**不新增存档字段**（models.py 是合同）。
2. 约谈阈值随 `teacher_talks` 抬高，另有冷却天数，避免「天天被约谈」。
3. `exam_due()` 自带幂等：同一天已经结算过就返回 False，
   所以离线追平重复调用不会考两遍；成绩公布事件也靠记忆里的「月考」标签去重。
4. 制度事件一律 `kind="制度"`+`tags=["制度", ...]`，方便 memory 提高权重、voice 选语气。
"""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 包内加载优先；单测/冒烟把插件目录放进 sys.path 时退回绝对导入
try:
    from ..core.models import (
        DIFFICULTY_HARD, ExamResult, LifeEvent, RuleState, WorldState,
    )
except ImportError:  # pragma: no cover - 单测/冒烟以插件目录为根
    from core.models import (
        DIFFICULTY_HARD, ExamResult, LifeEvent, RuleState, WorldState,
    )

try:
    from ..core.rng import chance, gauss, rng_for
except ImportError:  # pragma: no cover - 单测/冒烟以插件目录为根
    from core.rng import chance, gauss, rng_for


# ---------------------------------------------------------------- 常量

#: 月考日期：每月 25 日，遇周末顺延到下一个工作日
EXAM_DAY_OF_MONTH = 25
#: 全校人数（名次分母）与班级人数
COHORT_SIZE = 600
CLASS_SIZE = 50
#: 参考科目
EXAM_SUBJECTS: Tuple[str, ...] = (
    "语文", "数学", "英语", "物理", "化学", "生物", "政治", "历史", "地理",
)
#: 班主任约谈冷却（天）
TALK_COOLDOWN_DAYS = 3
#: 月初生活费下限（元）。设计文档只给了 needs.money 却没给收入侧，
#: 这里用**幂等的下限**而不是累加：重复日结不会凭空造钱（累加式会被 catch_up 重试刷爆）。
#: 一天三顿约 34 元，800 元大约能撑 23 天 —— 月末自然滑到「凑合吃」。
ALLOWANCE_FLOOR = 800.0

#: 生活费到账日
ALLOWANCE_DAY = 1

#: 「典型体征」基线：身体压制按相对它的偏差计算，见 settle_exam 里的说明。
PHYS_TYPICAL = 0.18

#: 月考名称（按月，没列的月份一律「月考」）
_EXAM_NAMES = {
    1: "期末考试", 2: "开学考", 3: "月考", 4: "期中考试", 5: "月考",
    6: "期末考试", 9: "开学考", 10: "月考", 11: "期中考试", 12: "月考",
}

#: 约谈话术（trigger -> (文本, valence)）
_TALK_TEXT: Dict[str, Tuple[str, float]] = {
    "late": ("班主任把我叫到办公室，说这周迟到次数太多", -0.50),
    "rank": ("班主任拿着成绩单找我谈，说名次一直往下掉", -0.55),
    "violation": ("班主任说我违纪记了一堆，让我写检查", -0.60),
    "phone": ("班主任又提手机的事，说再抓一次就叫家长", -0.55),
}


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
    """当前仿真时刻：优先 `meta.last_tick`（回放一致），否则系统时间。"""
    stamp = str(getattr(getattr(state, "meta", None), "last_tick", "") or "")
    if stamp:
        try:
            return datetime.fromisoformat(stamp)
        except ValueError:
            pass
    return datetime.now().replace(microsecond=0)


def _ref_date(state: WorldState) -> date:
    return _ref_dt(state).date()


def _slot_id(slot: Any) -> str:
    return str(getattr(slot, "id", "") or getattr(slot, "name", "") or "")


def _mk(state: WorldState, slot_id: str, kind: str, text: str,
        valence: float, tags: Sequence[str], meta: Dict[str, Any],
        weight: float = 1.0, actors: Optional[Sequence[str]] = None,
        at: Optional[str] = None) -> LifeEvent:
    return LifeEvent(
        at=at or _ref_dt(state).replace(microsecond=0).isoformat(),
        slot=slot_id, kind=kind, subject=None,
        actors=list(actors or []),
        valence=_clamp(valence, -1.0, 1.0),
        text=text, tags=list(tags), meta=dict(meta), weight=float(weight),
    )


def _difficulty(state: WorldState) -> str:
    return str(getattr(getattr(state, "meta", None), "difficulty", "normal") or "normal")


def _is_boarding(state: WorldState) -> bool:
    """困难档住校，其余走读（走读才有通勤带来的迟到风险）。"""
    return _difficulty(state) == DIFFICULTY_HARD


def _teacher(state: WorldState):
    for npc in getattr(state, "npcs", []) or []:
        if npc.role == "班主任" or npc.id in ("teacher", "head_teacher"):
            return npc
    return None


def _touch_npc(state: WorldState, npc: Any, note: str, limit: int = 8) -> None:
    """写关系流水，时间基准用仿真时刻。

    不用 `NPCState.touch()`：它写的是墙钟时间（models.now_iso），会让
    「同 seed 两次推演状态 JSON 逐字节一致」失效。
    """
    if note:
        npc.memory.append(note)
        if len(npc.memory) > limit:
            del npc.memory[: len(npc.memory) - limit]
    npc.last_interact = _ref_dt(state).replace(microsecond=0).isoformat()


def _touch_teacher(state: WorldState, note: str, grudge: float = 0.0) -> None:
    npc = _teacher(state)
    if npc is None:
        return
    if grudge:
        npc.grudge = _clamp(npc.grudge + grudge)
    if note:
        _touch_npc(state, npc, note)


# ---------------------------------------------------------------- 时段级判定

def check_slot(state: WorldState, slot: Any, r: random.Random) -> List[LifeEvent]:
    """一个时段的制度判定。迟到/缺勤只会在「到校」时段发生。"""
    events: List[LifeEvent] = []
    rules = state.rules
    name = str(getattr(slot, "name", "") or "")
    kind = str(getattr(slot, "kind", "") or "")
    sid = _slot_id(slot)

    if _is_arrival(slot):
        if chance(r, _absent_probability(state)):
            rules.absent_count += 1
            rules.violation_count += 1
            _touch_teacher(state, "缺勤@%s" % _ref_dt(state).isoformat(), 0.06)
            events.append(_mk(
                state, sid, "制度",
                "没去学校，托同学带了张假条",
                -0.70, ["制度", "缺勤"],
                {"rule": "absent", "absent_count": rules.absent_count}, 1.5,
                actors=[_teacher_name(state)],
            ))
        elif chance(r, _late_probability(state)):
            rules.late_count += 1
            events.append(_mk(
                state, sid, "制度",
                "在门口被记了名字，迟到了",
                -0.45, ["制度", "迟到"],
                {"rule": "late", "late_count": rules.late_count}, 1.2,
                actors=[_teacher_name(state)],
            ))

    if kind == "class":
        events.extend(_phone(state, slot, r))
        events.extend(_sleep_in_class(state, slot, r))
    return events


def _teacher_name(state: WorldState) -> str:
    npc = _teacher(state)
    return npc.name if npc is not None else "班主任"


def _is_arrival(slot: Any) -> bool:
    """到校时段：早自习/早读，或当天第一节正课。"""
    name = str(getattr(slot, "name", "") or "")
    kind = str(getattr(slot, "kind", "") or "")
    try:
        idx = int(getattr(slot, "index", 0) or 0)
    except (TypeError, ValueError):
        idx = 0
    # 到校的几种叫法。简单档没有早自习（7:50 到校），所以还要靠「当天第一节」兜底。
    for word in ("早自习", "早读", "到校", "晨检"):
        if word in name:
            return True
    return kind == "class" and idx <= 1


def _late_probability(state: WorldState) -> float:
    """起床晚（睡债） + 疲劳 + 走读通勤 → 迟到概率。"""
    n = state.needs
    debt = _clamp(n.sleep_debt)
    fatigue = _clamp(n.fatigue)
    p = 0.05 + 0.55 * max(0.0, debt - 0.22) + 0.30 * max(0.0, fatigue - 0.45)
    if not _is_boarding(state):
        p += 0.08        # 走读：公交/电动车/路上堵
    else:
        p -= 0.04        # 住校：起床铃就在楼道口
    return _clamp(p, 0.0, 0.85)


def _absent_probability(state: WorldState) -> float:
    n = state.needs
    p = 0.008 + 0.90 * max(0.0, 0.35 - _clamp(n.health)) \
        + 0.15 * max(0.0, _clamp(n.sleep_debt) - 0.80)
    return _clamp(p, 0.0, 0.60)


def _phone(state: WorldState, slot: Any, r: random.Random) -> List[LifeEvent]:
    """上课玩手机被抓：专注越低越容易摸手机。"""
    n = state.needs
    rules = state.rules
    p = 0.012 + 0.25 * max(0.0, 0.42 - _clamp(n.focus)) \
        + 0.05 * max(0.0, _clamp(n.mood) - 0.62)
    if not chance(r, _clamp(p, 0.0, 0.35)):
        return []
    rules.phone_caught += 1
    rules.violation_count += 1
    n.mood = _clamp(n.mood - 0.10)
    n.stress = _clamp(n.stress + 0.10)
    n.focus = _clamp(n.focus - 0.05)
    _touch_teacher(state, "手机被抓@%s" % _ref_dt(state).isoformat(), 0.05)
    return [_mk(
        state, _slot_id(slot), "制度",
        "上课看手机被收走了，下课去办公室拿",
        -0.55, ["制度", "违纪", "手机"],
        {"rule": "phone", "phone_caught": rules.phone_caught}, 1.3,
        actors=[_teacher_name(state)],
    )]


def _sleep_in_class(state: WorldState, slot: Any, r: random.Random) -> List[LifeEvent]:
    """上课趴桌子睡着——疲劳与睡债共同决定概率。"""
    n = state.needs
    rules = state.rules
    p = 0.0
    fatigue = _clamp(n.fatigue)
    if fatigue > 0.70:
        p += 0.35 * (fatigue - 0.70) / 0.30
    p += 0.20 * max(0.0, _clamp(n.sleep_debt) - 0.60)
    if not chance(r, _clamp(p, 0.0, 0.45)):
        return []
    rules.violation_count += 1
    n.mood = _clamp(n.mood - 0.06)
    n.stress = _clamp(n.stress + 0.06)
    return [_mk(
        state, _slot_id(slot), "制度",
        "趴桌上睡着了，被老师点起来站着听课",
        -0.40, ["制度", "违纪", "犯困"],
        {"rule": "sleeping", "violation_count": rules.violation_count}, 1.0,
        actors=[_teacher_name(state)],
    )]


# ---------------------------------------------------------------- 日结

def daily_roll(state: WorldState, d: date, r: random.Random) -> List[LifeEvent]:
    """日结：考试结算 → 名次追踪 → 约谈判定 → 成绩公布。"""
    events: List[LifeEvent] = []

    # 考试结算必须在最前面：约谈与名次追踪都要读这一场的结果。
    if exam_due(state, d):
        result = settle_exam(state, d, r)
        delta = int(result.rank_delta or 0)
        if delta > 0:
            move = "，比上次进了 %d 名" % delta
            valence = 0.45
        elif delta < 0:
            move = "，比上次退了 %d 名" % abs(delta)
            valence = -0.55
        else:
            move = ""
            valence = -0.05
        events.append(_mk(
            state, "exam", "制度",
            "%s成绩出来了：平均分 %.1f，年级第 %d 名%s" % (result.name, result.total, result.rank, move),
            valence, ["制度", "考试", "排名"],
            {"exam": result.name, "total": result.total, "rank": result.rank,
             "rank_delta": delta, "class_rank": result.class_rank},
            1.6, actors=[_teacher_name(state)],
        ))

    _track_rank(state)
    # 考完会跟用户说一句（考砸了尤其会说）。放在成绩落库之后：
    # 这条事件读的是刚出来的名次，不是上一场。
    for ev in _exam_talk_to_user(state, d):
        events.append(ev)
    allowance = _allowance(state, d)
    if allowance is not None:
        events.append(allowance)
    talk = _maybe_teacher_talk(state, d, r)
    if talk is not None:
        events.append(talk)
    announcement = _exam_announcement(state, d, r)
    if announcement is not None:
        events.append(announcement)
    return events


def _exam_talk_to_user(state: WorldState, d: date) -> List[LifeEvent]:
    """把「今天结算的那场月考」汇报给用户。关系层没装好也不能让日结挂掉。"""
    exams = getattr(state, "exams", None) or []
    if not exams:
        return []
    last = exams[-1]
    if not str(getattr(last, "at", "") or "").startswith(d.isoformat()):
        return []
    try:
        from ..sim import relations as relations_mod
    except ImportError:  # pragma: no cover - 单测以插件目录为根
        try:
            from sim import relations as relations_mod
        except ImportError:
            return []
    try:
        return list(relations_mod.exam_talk(state, last))
    except Exception:  # pragma: no cover - 关系层异常不许影响制度结算
        return []


def _allowance(state: WorldState, d: date) -> Optional[LifeEvent]:
    """每月 1 号把余额托到下限。条件成立才动作 → 天然幂等。"""
    if d.day != ALLOWANCE_DAY:
        return None
    n = state.needs
    if float(n.money) >= ALLOWANCE_FLOOR:
        return None
    before = round(float(n.money), 2)
    n.money = round(ALLOWANCE_FLOOR, 2)
    return _mk(state, "life", "生活", "月初生活费到了，这个月先松一口气", 0.30,
               ["生活", "钱", "生活费"],
               {"rule": "allowance", "before": before, "money": n.money}, 1.0)


def _track_rank(state: WorldState) -> None:
    """把历次考试的 rank 汇总进 RuleState（最好/最差/最近）。"""
    rules = state.rules
    ranks = [int(e.rank) for e in (getattr(state, "exams", []) or []) if int(e.rank or 0) > 0]
    if not ranks:
        return
    rules.last_rank = ranks[-1]
    best, worst = min(ranks), max(ranks)
    rules.best_rank = best if rules.best_rank <= 0 else min(rules.best_rank, best)
    rules.worst_rank = max(rules.worst_rank, worst)


def _talk_trigger(state: WorldState) -> str:
    """约谈触发条件。阈值随已谈次数抬高（谈过的话他会再盯一阵）。"""
    rules = state.rules
    base = max(0, int(rules.teacher_talks))
    if rules.late_count >= 3 + 2 * base:
        return "late"
    if rules.violation_count >= 4 + 3 * base:
        return "violation"
    if rules.phone_caught >= 2 + base:
        return "phone"
    if _rank_dropping(state):
        return "rank"
    return ""


def _rank_dropping(state: WorldState) -> bool:
    """连续两次月考名次后退（rank_delta < 0）。"""
    exams = [e for e in (getattr(state, "exams", []) or []) if int(e.rank or 0) > 0]
    if len(exams) < 2:
        return False
    return int(exams[-1].rank_delta) < 0 and int(exams[-2].rank_delta) < 0


def _talk_cooldown_ok(rules: RuleState, d: date) -> bool:
    stamp = str(getattr(rules, "last_talk_at", "") or "")
    if not stamp:
        return True
    last: Optional[date] = None
    try:
        last = datetime.fromisoformat(stamp).date()
    except ValueError:
        try:
            last = date.fromisoformat(stamp[:10])
        except ValueError:
            last = None
    if last is None:
        return True
    return (d - last).days >= TALK_COOLDOWN_DAYS


def _maybe_teacher_talk(state: WorldState, d: date, r: random.Random) -> Optional[LifeEvent]:
    rules = state.rules
    trigger = _talk_trigger(state)
    if not trigger:
        return None
    if not _talk_cooldown_ok(rules, d):
        return None

    rules.teacher_talks += 1
    rules.last_talk_at = "%sT12:30:00" % d.isoformat()
    state.needs.mood = _clamp(state.needs.mood - 0.07)
    state.needs.stress = _clamp(state.needs.stress + 0.12)
    # 被反复叫去谈，怨气是会长起来的（这就是后面关系网冲突的火种）
    _touch_teacher(state, "约谈(%s)@%s" % (trigger, d.isoformat()), 0.10)

    text, valence = _TALK_TEXT.get(trigger, ("班主任找我谈了话", -0.45))
    return _mk(state, "talk", "制度", text, valence,
               ["制度", "约谈", trigger],
               {"rule": "talk", "trigger": trigger, "talks": rules.teacher_talks,
                "late": rules.late_count, "violation": rules.violation_count},
               1.6, actors=[_teacher_name(state)],
               at="%sT12:30:00" % d.isoformat())


def _exam_announcement(state: WorldState, d: date, r: random.Random) -> Optional[LifeEvent]:
    """当天结算过月考就播一条成绩。靠记忆里的「月考」标签去重（重复日结不刷屏）。"""
    exams = getattr(state, "exams", []) or []
    if not exams:
        return None
    last = exams[-1]
    if not str(last.at or "").startswith(d.isoformat()):
        return None
    for mem in getattr(state, "memory", []) or []:
        if str(mem.at or "").startswith(d.isoformat()) and "月考" in (mem.tags or []):
            return None

    delta = int(last.rank_delta)
    if delta > 0:
        trend, valence = "比上次进步了 %d 名" % delta, 0.35
    elif delta < 0:
        trend, valence = "比上次退了 %d 名" % abs(delta), -0.45
    else:
        trend, valence = "和上次持平", -0.05
    text = "月考成绩出来了，全校第 %d 名，班上第 %d 名，%s" % (
        last.rank, last.class_rank or last.rank, trend)
    return _mk(state, "exam", "制度", text, valence,
               ["制度", "月考", "排名"],
               {"rule": "exam", "rank": last.rank, "class_rank": last.class_rank,
                "rank_delta": delta, "total": last.total},
               1.8, actors=[_teacher_name(state)],
               at="%sT15:30:00" % d.isoformat())


# ---------------------------------------------------------------- 月考

def exam_date_of(year: int, month: int) -> date:
    """该月月考日：25 日遇周末顺延到下一个工作日。"""
    day = date(year, month, EXAM_DAY_OF_MONTH)
    while day.weekday() >= 5:
        day = day + timedelta(days=1)
    return day


def is_settled(state: WorldState, d: date) -> bool:
    """这一天是否已经结算过考试（幂等闸门）。"""
    if not isinstance(d, date):
        return False
    prefix = d.isoformat()
    return any(str(e.at or "").startswith(prefix) for e in (getattr(state, "exams", []) or []))


def exam_due(state: WorldState, d: date) -> bool:
    """今天是不是月考日（已结算过则为 False）。"""
    if not isinstance(d, date):
        return False
    if is_settled(state, d):
        return False
    return d == exam_date_of(d.year, d.month)


def _phys_factor(state: WorldState) -> float:
    """身体状态对成绩的压制系数：0 = 状态极佳，1 = 状态崩溃。"""
    n = state.needs
    return _clamp(0.60 * _clamp(n.fatigue) + 0.40 * _clamp(n.sleep_debt))


def _teacher_favor(state: WorldState, subject: str) -> float:
    """老师的态度：声誉 + 关系网里的偏爱（-1..1）。"""
    rep = _clamp(float(getattr(state.self_state, "reputation", {}).get("老师", 0.0)), -1.0, 1.0)
    fac = 0.0
    for npc in getattr(state, "npcs", []) or []:
        if "老师" in npc.role or npc.role == "班主任":
            fac = max(fac, _clamp(npc.favor))
    return _clamp(0.5 * rep + 0.5 * fac, -1.0, 1.0)


def _cohort(state: WorldState, exam_index: int) -> List[float]:
    """全校规模的对手分数池。种子固定 → 同一场考试重放结果一致。

    **只看种子，不看我的状态**。这里刻意不引入 `_phys_factor(state)` / mood 项：
    若让对手池随我的疲劳一起下移，我的疲劳惩罚会被对手的"同等疲劳"抵消，
    名次对疲劳完全不敏感——「同一能力下更累的那次排得更差」这条行为就没了。
    身体压制是对我一个人的，不是全校的天气。
    """
    rr = rng_for(getattr(getattr(state, "meta", None), "seed", 0), "cohort", exam_index)
    out: List[float] = []
    for _ in range(COHORT_SIZE):
        # 对手能力以 0.45 为中心（和我方默认值同一量级），所以「中游」是常态
        ability = gauss(rr, 0.45, 0.16, 0.02, 0.98)
        noise = gauss(rr, 0.0, 0.05)
        out.append(round(_clamp(0.50 + 0.55 * ability + noise, 0.02, 0.995) * 100.0, 1))
    return out


def _exam_on(state: WorldState, d: date) -> Optional[ExamResult]:
    prefix = d.isoformat()
    for e in getattr(state, "exams", []) or []:
        if str(e.at or "").startswith(prefix):
            return e
    return None


def settle_exam(state: WorldState, d: date, r: random.Random) -> ExamResult:
    """结算一次月考并写进 state.exams。

    分数算式：`0.50 + 0.55*能力 - 0.34*身体压制 + 0.05*科目情绪 + 0.05*老师偏爱
    + 0.06*(心情-0.5) + 运气`，夹在 5~99 分。
    名次 = 本校 600 人里分数高于我的人数 + 1；班级名次取同一池子的前 50 人。
    """
    existing = _exam_on(state, d)
    if existing is not None:
        return existing

    n = state.needs
    phys = _phys_factor(state)
    scores: Dict[str, float] = {}
    for subj in EXAM_SUBJECTS:
        ability = _clamp(state.vitae.ability.get(subj, 0.45))
        emotion = _clamp(state.vitae.emotion.get(subj, 0.0), -1.0, 1.0)
        favor = _teacher_favor(state, subj)
        luck = gauss(r, 0.0, 0.05, -0.13, 0.13)
        # 身体压制取「相对典型体征的偏差」，不是绝对值。
        # 原因：人群样本里没有对应的体力项（它只由能力决定），如果直接扣 raw phys，
        # 一个身体正常的普通学生也会被系统性压到最后一名——实测连续拿到 600/600。
        # 取偏差后：睡好吃好略微加分，熬夜缺觉才真的往下掉，名次才反映疲劳。
        # 系数 0.12 而不是 0.34：原来那版等于「今天没睡好就直接掉 9 分」，
        # 一次考试从班级中游砸到全校末位，不符合真实（熬夜是掉几分，不是掉一个层次）。
        # 现在最坏情况约 −7 分，典型疲惫日 −1~2 分。
        phys_dev = _clamp(phys - PHYS_TYPICAL, 0.0, 0.60)
        p = (0.50 + 0.55 * ability - 0.12 * phys_dev + 0.05 * emotion
             + 0.05 * favor + 0.06 * (_clamp(n.mood) - 0.5) + luck)
        scores[subj] = round(_clamp(p, 0.05, 0.99) * 100.0, 1)

    total = round(sum(scores.values()) / len(scores), 1)
    cohort = _cohort(state, len(getattr(state, "exams", []) or []))
    rank = 1 + sum(1 for sc in cohort if sc > total)
    class_rank = 1 + sum(1 for sc in cohort[:CLASS_SIZE] if sc > total)
    prev = int(state.rules.last_rank or 0)
    delta = (prev - rank) if prev > 0 else 0

    result = ExamResult(
        at="%sT15:30:00" % d.isoformat(),
        name=_EXAM_NAMES.get(d.month, "月考"),
        scores=scores, total=total, rank=rank, rank_delta=delta,
        class_rank=class_rank,
    )
    state.exams.append(result)
    _exam_aftermath(state, result)
    _track_rank(state)
    return result


def _exam_aftermath(state: WorldState, result: ExamResult) -> None:
    """成绩下来之后的连锁反应：情绪、老师印象、自我评价。"""
    n = state.needs
    if result.rank_delta <= -20:
        n.stress = _clamp(n.stress + 0.12)
        n.mood = _clamp(n.mood - 0.08)
    elif result.rank_delta >= 20:
        n.mood = _clamp(n.mood + 0.10)
        n.stress = _clamp(n.stress - 0.06)

    npc = _teacher(state)
    if npc is not None:
        if result.rank_delta > 0:
            npc.favor = _clamp(npc.favor + 0.04)
            _touch_npc(state, npc, "月考进步@%s" % result.at)
        elif result.rank_delta < 0:
            npc.favor = _clamp(npc.favor - 0.03)
            _touch_npc(state, npc, "月考退步@%s" % result.at)

    mid = CLASS_SIZE / 2.0
    shift = (mid - float(result.class_rank or int(mid))) / mid * 0.03
    state.self_state.self_image = _clamp(state.self_state.self_image + shift)


__all__ = [
    "EXAM_SUBJECTS", "COHORT_SIZE", "CLASS_SIZE", "EXAM_DAY_OF_MONTH",
    "TALK_COOLDOWN_DAYS", "exam_date_of", "is_settled", "exam_due",
    "settle_exam", "check_slot", "daily_roll",
]
