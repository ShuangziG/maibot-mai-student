# -*- coding: utf-8 -*-
"""sim 层单测：影子生理 / 校规硬约束 / 关系网 / 回忆库

跑法（工作目录 = plugin/maibot-student-life）：

    python -B -m pytest tests/test_sim.py -q

约定：
- 不 import core.clock（由别人实现、尚未定稿）；Slot 一律用本文件里的 FakeSlot，
  它只有 `.id / .name / .kind / .index` 四个属性 —— 顺便证明鸭子类型够用。
- 不依赖 MaiBot 宿主，纯 Python 3.12+ 可跑。
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.models import LifeEvent, MemoryEntry, WorldState  # noqa: E402
from core.rng import rng_for  # noqa: E402
from sim import memory, physiology, relations, rules  # noqa: E402


# ---------------------------------------------------------------- 夹具

@dataclass(frozen=True)
class FakeSlot:
    """clock.Slot 的替身：刻意只有合同允许的四个属性。"""

    id: str
    name: str
    kind: str
    index: int


#: 一天的时段骨架（名字取自架构文档「时段骨架」一节）
DAY_SLOTS = (
    FakeSlot("wake", "起床", "free", 0),
    FakeSlot("morning_study", "早自习", "study", 1),
    FakeSlot("big_break_0", "大课间·出操", "break", 2),
    FakeSlot("p1", "第一节", "class", 3),
    FakeSlot("br1", "课间", "break", 4),
    FakeSlot("p2", "第二节", "class", 5),
    FakeSlot("big_break_1", "大课间", "break", 6),
    FakeSlot("p3", "第三节", "class", 7),
    FakeSlot("br2", "课间", "break", 8),
    FakeSlot("p4", "第四节", "class", 9),
    FakeSlot("lunch", "午餐", "meal", 10),
    FakeSlot("nap", "午休", "rest", 11),
    FakeSlot("p5", "第五节", "class", 12),
    FakeSlot("br3", "课间", "break", 13),
    FakeSlot("p6", "第六节", "class", 14),
    FakeSlot("big_break_2", "大课间·活动课", "break", 15),
    FakeSlot("after", "课后自习", "study", 16),
    FakeSlot("dinner", "晚餐", "meal", 17),
    FakeSlot("evening_study", "晚自习一", "study", 18),
    FakeSlot("dorm", "宿舍时间", "free", 19),
    FakeSlot("sleep", "睡眠", "sleep", 20),
)

FIELDS = physiology.FIELDS
T0 = datetime(2026, 3, 2, 6, 20)


def _new_state(seed: int = 42, difficulty: str = "normal") -> WorldState:
    st = WorldState()
    st.meta.seed = seed
    st.meta.difficulty = difficulty
    st.meta.last_tick = T0.isoformat()
    st.vitae.ensure_all()
    return st


def _assert_needs_sane(st: WorldState) -> None:
    n = st.needs
    for f in FIELDS:
        v = getattr(n, f)
        assert 0.0 <= v <= 1.0, "%s 越界: %r" % (f, v)
        assert v == v, "%s 变成 NaN" % f
    assert n.money >= 0.0, "余额不能为负: %r" % n.money


def _run_days(state: WorldState, days: int = 30) -> list:
    """跑满若干天，每天逐格结算 + 关系抽样 + 记忆沉淀，返回逐日快照。"""
    daily = []
    for offset in range(days):
        day = offset + 1
        state.career.day_no = day
        state.meta.last_tick = (T0 + timedelta(days=offset)).isoformat()
        events = []
        for slot in DAY_SLOTS:
            r = rng_for(state.meta.seed, day, slot.id)
            events.extend(physiology.settle(state, slot, r))
            _assert_needs_sane(state)
            events.extend(relations.maybe_event(state, slot, None,
                                                rng_for(state.meta.seed, day, slot.id, "rel")))
            _assert_needs_sane(state)
        events.extend(rules.check_slot(state, DAY_SLOTS[3],
                                       rng_for(state.meta.seed, day, "rule")))
        events.extend(rules.daily_roll(state, (T0 + timedelta(days=offset)).date(),
                                       rng_for(state.meta.seed, day, "day")))
        memory.record(state, events)
        _assert_needs_sane(state)
        daily.append({
            "mood": round(state.needs.mood, 4),
            "fatigue": round(state.needs.fatigue, 4),
            "sleep_debt": round(state.needs.sleep_debt, 4),
            "focus": round(state.needs.focus, 4),
            "stress": round(state.needs.stress, 4),
            "health": round(state.needs.health, 4),
            "hunger": round(state.needs.hunger, 4),
            "money": round(state.needs.money, 2),
            "memories": len(state.memory),
        })
    return daily


# ---------------------------------------------------------------- 1. needs 永不越界

def test_needs_stay_in_range_over_30_days():
    st = _new_state()
    daily = _run_days(st, 30)
    assert len(daily) == 30
    _assert_needs_sane(st)


def test_settle_clamps_extreme_states():
    """从全 0 / 全 1 的极端状态出发，一个整天也不能把任何量推出 [0,1]。"""
    for label, value in (("low", 0.0), ("high", 1.0)):
        st = _new_state(seed=8)
        for f in FIELDS:
            setattr(st.needs, f, value)
        st.needs.money = 0.0 if label == "low" else 20000.0
        for slot in DAY_SLOTS:
            for ev in physiology.settle(st, slot, rng_for(4, label, slot.id)):
                assert -1.0 <= ev.valence <= 1.0
                assert isinstance(ev.text, str) and ev.text
            _assert_needs_sane(st)


# ---------------------------------------------------------------- 2. 影子模型 30 天不发散

def test_shadow_model_does_not_diverge_in_30_days():
    st = _new_state()
    daily = _run_days(st, 30)

    moods = [d["mood"] for d in daily]
    fatigues = [d["fatigue"] for d in daily]
    debts = [d["sleep_debt"] for d in daily]
    healths = [d["health"] for d in daily]

    # 不粘在边界上：任何一天都不该出现"整月 0 或 1"
    for name, series in (("mood", moods), ("fatigue", fatigues), ("focus", [d["focus"] for d in daily])):
        stuck = sum(1 for v in series if v <= 0.02 or v >= 0.98)
        assert stuck <= 3, "%s 长期贴边（%d/30 天）" % (name, stuck)
        assert len({round(v, 3) for v in series}) > 10, "%s 变成一条平线" % name

    # 均值落在人样的区间里
    assert 0.20 <= sum(moods) / 30 <= 0.92
    assert 0.12 <= sum(fatigues) / 30 <= 0.90
    assert 0.02 <= sum(debts) / 30 <= 0.90
    assert 0.35 <= sum(healths) / 30 <= 1.0
    # 最后一天和第一天不会差出一个量级（有回归，没有单方向狂奔）
    assert abs(moods[-1] - moods[0]) < 0.60
    assert abs(fatigues[-1] - fatigues[0]) < 0.70
    # 三顿饭吃得起的钱还在，但确实在花
    assert daily[-1]["money"] < daily[0]["money"]


def test_shadow_model_is_deterministic():
    a = _run_days(_new_state(seed=1234), 12)
    b = _run_days(_new_state(seed=1234), 12)
    assert json.dumps(a, ensure_ascii=False) == json.dumps(b, ensure_ascii=False)


def test_meal_quality_is_independent_with_meta():
    """食物质量是独立随机量，并且一定写进事件 meta。"""
    st = _new_state()
    qualities = []
    tastes = set()
    for i in range(40):
        st.career.day_no = i + 1
        evs = physiology.settle(st, FakeSlot("lunch", "午餐", "meal", 10), rng_for(2, "meal", i))
        assert len(evs) == 1
        ev = evs[0]
        assert ev.kind == "身体"
        assert "food_quality" in ev.meta and "taste" in ev.meta and "menu" in ev.meta
        assert 0.0 <= ev.meta["food_quality"] <= 1.0
        qualities.append(ev.meta["food_quality"])
        tastes.add(ev.meta["taste"])
    assert len(set(qualities)) > 20, "质量必须是随机量，不能是常数"
    assert {"好吃", "还行", "难吃"} & tastes


def test_night_sleep_reduces_sleep_debt():
    st = _new_state()
    st.needs.sleep_debt = 0.85
    st.needs.fatigue = 0.90
    st.meta.last_tick = "2026-03-02T23:00:00"
    physiology.settle(st, DAY_SLOTS[-1], rng_for(6, "night"))
    assert st.needs.sleep_debt < 0.85
    assert st.needs.fatigue < 0.90


# ---------------------------------------------------------------- 3. 月考排名

def _set_ability(st: WorldState, value: float) -> None:
    for subj in rules.EXAM_SUBJECTS:
        st.vitae.ability[subj] = value


def test_exam_rank_is_really_computed():
    st = _new_state()
    _set_ability(st, 0.40)
    d1 = rules.exam_date_of(2026, 3)
    assert rules.exam_due(st, d1) is True

    r1 = rules.settle_exam(st, d1, rng_for(st.meta.seed, "exam", 1))
    assert 1 <= r1.rank <= rules.COHORT_SIZE
    assert 1 <= r1.class_rank <= rules.CLASS_SIZE
    assert len(r1.scores) == len(rules.EXAM_SUBJECTS)
    assert all(0 <= v <= 100 for v in r1.scores.values())
    assert 0 < r1.total <= 100
    assert r1.rank_delta == 0          # 第一次没有对比
    assert st.exams == [r1]
    assert st.rules.last_rank == r1.rank

    # 幂等：同一天再结算不会考两遍
    assert rules.exam_due(st, d1) is False
    again = rules.settle_exam(st, d1, rng_for(st.meta.seed, "exam", 1))
    assert again is r1
    assert len(st.exams) == 1

    # 能力大涨 → 总分更高、名次前进、rank_delta 为正
    _set_ability(st, 0.88)
    d2 = rules.exam_date_of(2026, 4)
    r2 = rules.settle_exam(st, d2, rng_for(st.meta.seed, "exam", 2))
    assert r2.total > r1.total
    assert r2.rank < r1.rank
    assert r2.rank_delta > 0


def test_same_ability_but_tired_ranks_worse():
    """同一能力下，疲劳/睡债高的那个人每次名次都更差。"""
    fresh = _new_state(seed=77)
    tired = _new_state(seed=77)
    _set_ability(fresh, 0.58)
    _set_ability(tired, 0.58)

    compared = 0
    for idx, month in enumerate((3, 4, 5, 9, 10)):
        d = rules.exam_date_of(2026, month)
        # 每场考试前把除身体状态以外的输入对齐（情绪/压力/声誉）
        for st in (fresh, tired):
            st.needs.mood = 0.50
            st.needs.stress = 0.30
            st.self_state.reputation["老师"] = 0.0
        fresh.needs.fatigue = 0.05
        fresh.needs.sleep_debt = 0.05
        tired.needs.fatigue = 0.95
        tired.needs.sleep_debt = 0.85

        a = rules.settle_exam(fresh, d, rng_for(77, "exam", idx))
        b = rules.settle_exam(tired, d, rng_for(77, "exam", idx))
        assert b.total < a.total
        assert b.rank >= a.rank
        compared += 1
    assert compared == 5


def test_exam_date_skips_weekend():
    for month in (3, 4, 5, 9, 10, 11, 12):
        d = rules.exam_date_of(2026, month)
        assert d.weekday() < 5
        assert d.day >= rules.EXAM_DAY_OF_MONTH
        assert d.month == month


# ---------------------------------------------------------------- 4. 校规

def test_late_phone_and_violation_happen():
    st = _new_state(seed=21)
    st.needs.sleep_debt = 0.95
    st.needs.fatigue = 0.92
    st.needs.focus = 0.10
    arrival = FakeSlot("morning_study", "早自习", "study", 1)
    klass = FakeSlot("p1", "第一节", "class", 2)

    seen = {}
    for i in range(60):
        st.meta.last_tick = (T0 + timedelta(days=i)).isoformat()
        for ev in rules.check_slot(st, arrival, rng_for(1, "arr", i)):
            seen[ev.meta.get("rule")] = seen.get(ev.meta.get("rule"), 0) + 1
        for ev in rules.check_slot(st, klass, rng_for(1, "cls", i)):
            seen[ev.meta.get("rule")] = seen.get(ev.meta.get("rule"), 0) + 1

    assert seen.get("late", 0) > 0, "睡债/疲劳拉满时应该会迟到"
    assert st.rules.late_count == seen.get("late", 0)
    assert seen.get("phone", 0) > 0, "专注掉到 0.1 时应该会摸手机被抓"
    assert st.rules.phone_caught == seen.get("phone", 0)
    assert st.rules.violation_count >= st.rules.phone_caught
    _assert_needs_sane(st)


def test_absent_check_can_fire_when_sick():
    st = _new_state(seed=22)
    st.needs.health = 0.12
    arrival = FakeSlot("morning_study", "早自习", "study", 1)
    hits = 0
    for i in range(60):
        st.meta.last_tick = (T0 + timedelta(days=i)).isoformat()
        for ev in rules.check_slot(st, arrival, rng_for(2, "abs", i)):
            if ev.meta.get("rule") == "absent":
                hits += 1
    assert hits > 0
    assert st.rules.absent_count == hits


def test_teacher_talk_triggers_then_threshold_rises():
    st = _new_state(seed=23)
    relations.ensure_roster(st, st.meta.seed)
    day = date(2026, 3, 10)
    st.meta.last_tick = "%sT09:00:00" % day.isoformat()

    first = rules.daily_roll(st, day, rng_for(1, "d0"))
    talks = [e for e in first if e.meta.get("rule") == "talk"]
    assert len(talks) == 0        # 迟到次数还不够（late_count 默认 0）

    # 同一天：迟到攒够也不会谈两次（冷却）
    st.rules.late_count = 5
    rules.daily_roll(st, day, rng_for(1, "d1"))
    n_after_first = st.rules.teacher_talks
    assert n_after_first == 1
    st.meta.last_tick = "%sT10:00:00" % day.isoformat()
    rules.daily_roll(st, day, rng_for(1, "d2"))
    assert st.rules.teacher_talks == n_after_first

    # 隔几天再来，阈值是 3+2*talks，会一路抬高
    for k in range(4):
        st.rules.late_count = 5      # 迟到次数不涨，只考阈值
        d = day + timedelta(days=4 * (k + 1))
        st.meta.last_tick = "%sT09:00:00" % d.isoformat()
        rules.daily_roll(st, d, rng_for(1, "talk", k))
    assert st.rules.teacher_talks == 2, "阈值抬到 7 之后不该再谈"


def test_monthly_allowance_is_idempotent():
    """月初把余额托到下限，但重复日结不会凭空造钱。"""
    st = _new_state(seed=25)
    st.needs.money = 30.0
    d = date(2026, 3, 1)
    st.meta.last_tick = "%sT09:00:00" % d.isoformat()

    first = rules.daily_roll(st, d, rng_for(1, "money0"))
    asserts = [e for e in first if e.meta.get("rule") == "allowance"]
    assert len(asserts) == 1
    assert st.needs.money == pytest.approx(rules.ALLOWANCE_FLOOR)

    second = rules.daily_roll(st, d, rng_for(1, "money1"))
    assert not [e for e in second if e.meta.get("rule") == "allowance"]
    assert st.needs.money == pytest.approx(rules.ALLOWANCE_FLOOR)

    # 月中不补
    st.needs.money = 10.0
    mid = date(2026, 3, 15)
    st.meta.last_tick = "%sT09:00:00" % mid.isoformat()
    rules.daily_roll(st, mid, rng_for(1, "money2"))
    assert st.needs.money == pytest.approx(10.0)


def test_exam_announcement_is_idempotent():
    st = _new_state(seed=24)
    d = rules.exam_date_of(2026, 3)
    st.meta.last_tick = "%sT15:30:00" % d.isoformat()
    rules.settle_exam(st, d, rng_for(1, "exam"))
    first = rules.daily_roll(st, d, rng_for(1, "ann"))
    assert [e for e in first if e.meta.get("rule") == "exam"]
    memory.record(st, first)
    second = rules.daily_roll(st, d, rng_for(1, "ann2"))
    assert not [e for e in second if e.meta.get("rule") == "exam"], "重复日结不该刷屏"


# ---------------------------------------------------------------- 5. 关系网

def test_roster_is_six_to_eight_and_deterministic():
    a = _new_state(seed=7)
    b = _new_state(seed=7)
    relations.ensure_roster(a, 7)
    relations.ensure_roster(b, 7)

    # 名单是「用户」+ 6~8 个 NPC：用户不是抽出来的，每份存档都必须有
    assert 7 <= len(a.npcs) <= 9
    assert a.npcs[0].id == "user" and a.npcs[0].role == "用户"
    assert [(n.id, n.name) for n in a.npcs] == [(n.id, n.name) for n in b.npcs]
    roles = {n.role for n in a.npcs}
    for must in ("同桌", "死党", "班长", "班主任", "妈妈"):
        assert must in roles
    for npc in a.npcs:
        assert 0.0 <= npc.closeness <= 1.0
        assert 0.0 <= npc.debt <= 1.0 and 0.0 <= npc.grudge <= 1.0

    before = [(n.id, n.name) for n in a.npcs]
    relations.ensure_roster(a, 7)          # 幂等
    assert [(n.id, n.name) for n in a.npcs] == before


def test_conflict_escalates_to_max_with_cooldown():
    st = _new_state(seed=3)
    relations.ensure_roster(st, 3)
    npc = next(n for n in st.npcs if n.role == "同桌")
    base = datetime(2026, 3, 2, 8, 0)

    st.meta.last_tick = base.isoformat()
    ev1 = relations.escalate(st, npc.id)
    assert npc.conflict_level == 1
    assert ev1.meta["conflict_level"] == 1

    # 冷却：同一时刻再升 → 挡住，等级不变
    ev2 = relations.escalate(st, npc.id)
    assert npc.conflict_level == 1
    assert ev2.meta.get("blocked") == "cooldown"

    for i in (1, 2):
        st.meta.last_tick = (base + timedelta(hours=7 * i)).isoformat()
        relations.escalate(st, npc.id)
    assert npc.conflict_level == 3

    ev5 = relations.escalate(st, npc.id)
    assert npc.conflict_level == 3
    assert ev5.meta.get("blocked") == "max_level"


def test_conflict_can_reconcile():
    st = _new_state(seed=4)
    relations.ensure_roster(st, 4)
    npc = next(n for n in st.npcs if n.role == "班长")
    t = datetime(2026, 3, 2, 8, 0)
    st.meta.last_tick = t.isoformat()
    relations.escalate(st, npc.id)
    st.meta.last_tick = (t + timedelta(hours=8)).isoformat()
    relations.escalate(st, npc.id)
    start_level = npc.conflict_level
    assert start_level == 2

    # 和解：给了足够多的日子和台阶，等级一定降下来
    dropped = False
    for i in range(12):
        t = t + timedelta(days=1)
        st.meta.last_tick = t.isoformat()
        before = npc.conflict_level
        relations.reconcile(st, npc.id)
        if npc.conflict_level < before:
            dropped = True
            break
    assert dropped, "冷战应该有和解的出口"
    assert npc.conflict_level < start_level

    # 降到 0 之后不再"和解"
    while npc.conflict_level > 0:
        t = t + timedelta(days=1)
        st.meta.last_tick = t.isoformat()
        npc.grudge = 0.0
        relations.reconcile(st, npc.id)
    st.meta.last_tick = (t + timedelta(days=1)).isoformat()
    noop = relations.reconcile(st, npc.id)
    assert noop.meta.get("blocked") == "no_conflict"

    # 未知 id 也不能炸
    ghost = relations.escalate(st, "not-exist")
    assert ghost.meta.get("blocked") == "unknown_npc"


def test_daily_drift_decays_debt_and_ferments_grudge():
    st = _new_state(seed=5)
    relations.ensure_roster(st, 5)
    buddy = next(n for n in st.npcs if n.role == "死党")
    calm = next(n for n in st.npcs if n.role == "妈妈")

    buddy.debt = 0.60
    buddy.conflict_level = 2
    buddy.grudge = 0.50          # 高于 0.30 → 不会触发「自然降温」
    calm.grudge = 0.30
    calm.conflict_level = 0

    t = datetime(2026, 3, 2, 23, 0)
    for i in range(5):
        st.meta.last_tick = (t + timedelta(days=i)).isoformat()
        relations.daily_drift(st, rng_for(9, "drift", i))

    assert buddy.debt < 0.60, "人情债该随时间淡化"
    assert buddy.grudge > 0.55, "冷战里的记恨该发酵上升"
    assert calm.grudge < 0.30, "没有冲突时记恨该消退"


def test_maybe_event_is_safe_across_all_slot_kinds():
    st = _new_state(seed=6)
    for round_ in range(200):
        slot = DAY_SLOTS[round_ % len(DAY_SLOTS)]
        evs = relations.maybe_event(st, slot, "数学", rng_for(6, "rel", round_))
        for ev in evs:
            assert ev.kind == "人际"
            assert ev.actors and isinstance(ev.actors[0], str)
            assert "npc" in ev.meta
            assert -1.0 <= ev.valence <= 1.0
        for npc in st.npcs:
            assert 0 <= npc.conflict_level <= 3
            assert 0.0 <= npc.closeness <= 1.0
            assert len(npc.memory) <= 8


# ---------------------------------------------------------------- 6. 回忆库

def test_memory_filters_low_importance_and_dedups():
    st = _new_state()
    st.meta.last_tick = "2026-03-05T12:00:00"
    trivial = LifeEvent(at="2026-03-05T12:00:00", slot="br1", kind="生活",
                        valence=0.0, text="桌角有点脏", tags=[], actors=[], weight=0.5)
    big = LifeEvent(at="2026-03-05T12:30:00", slot="talk", kind="制度",
                    valence=-0.55, text="班主任把我叫去谈了话",
                    tags=["制度", "约谈"], actors=["王建国"], weight=1.6)

    got = memory.record(st, [trivial, big])
    assert [m.kind for m in got] == ["制度"]
    assert got[0].pinned is True
    assert got[0].body.get("mood") is not None
    assert got[0].recall_count == 0

    assert memory.record(st, [big]) == []      # 重复事件不重复入库
    assert len(st.memory) == 1


def test_memory_does_not_grow_without_bound():
    st = _new_state()
    for i in range(memory.MEMORY_CAP + 150):
        ev = LifeEvent(at="2026-01-01T00:%02d:00" % (i % 60), slot="s%d" % i,
                       kind="制度", valence=-0.6, text="事件%d" % i,
                       tags=["制度"], actors=["班主任"], weight=1.5)
        memory.record(st, [ev])
    assert len(st.memory) <= memory.MEMORY_CAP


def test_memory_bounded_in_30_day_run():
    st = _new_state()
    daily = _run_days(st, 30)
    assert daily[-1]["memories"] <= memory.MEMORY_CAP
    assert st.memory, "30 天里总该记住点什么"


def _seed_memories(st: WorldState, n_pos: int, n_neg: int, at: str) -> None:
    for i in range(n_pos):
        memory.record(st, [LifeEvent(at=at, slot="pos%d" % i, kind="人际", valence=0.6,
                                     text="好事%d" % i, tags=["人际"], actors=["阿哲"])])
    for i in range(n_neg):
        memory.record(st, [LifeEvent(at=at, slot="neg%d" % i, kind="人际", valence=-0.6,
                                     text="坏事%d" % i, tags=["人际"], actors=["阿哲"])])


def test_recall_does_not_pick_the_same_entry_repeatedly():
    st = _new_state()
    st.meta.last_tick = "2026-03-20T20:00:00"
    for i in range(12):
        memory.record(st, [LifeEvent(at="2026-03-%02dT12:00:00" % (i + 1), slot="s%d" % i,
                                     kind="人际", valence=0.1 if i % 2 else -0.1,
                                     text="第%d件小事" % i, tags=["人际"], actors=["阿哲"])])
    assert len(st.memory) == 12

    picked = []
    for k in range(6):
        entry = memory.pick_recall(st, rng_for(11, "recall", k), 0.7)
        assert entry is not None
        picked.append(entry.id)
        assert entry.recall_count >= 1
    assert len(set(picked)) == 6, "回引过的事件不该被反复挑中"


def test_recall_prefers_mood_matching_tone():
    good = _new_state()
    good.meta.last_tick = "2026-03-20T20:00:00"
    _seed_memories(good, 10, 10, "2026-03-15T12:00:00")
    for k in range(8):
        entry = memory.pick_recall(good, rng_for(13, "happy", k), 0.95)
        assert entry is not None and entry.valence > 0, "心情好时不该挑糟心事"

    bad = _new_state()
    bad.meta.last_tick = "2026-03-20T20:00:00"
    _seed_memories(bad, 10, 10, "2026-03-15T12:00:00")
    for k in range(8):
        entry = memory.pick_recall(bad, rng_for(13, "sad", k), 0.05)
        assert entry is not None and entry.valence < 0, "心情差时不该挑开心事"


def test_recall_line_is_a_skeleton():
    entry = MemoryEntry(id="m1", at="2026-03-05T12:00:00", kind="制度",
                        valence=-0.5, text="在门口被记了名字，迟到了")
    line = memory.recall_line(entry)
    assert isinstance(line, str)
    assert "3月5日" in line
    assert "在门口被记了名字" in line
    assert "吗" in line

    empty = MemoryEntry(id="m2", at="", kind="生活", valence=0.0, text="")
    assert isinstance(memory.recall_line(empty), str)

    broken = MemoryEntry(id="m3", at="不是时间", kind="生活", valence=0.0, text="")
    assert isinstance(memory.recall_line(broken), str)


# ---------------------------------------------------------------- 7. 身体桥降级

class _NoBridge:
    available = False

    def read(self):        # pragma: no cover - 不该被调用
        raise AssertionError("available=False 时不该读身体")


class _RaisingBridge:
    available = True

    def read(self):
        raise RuntimeError("身体插件超时")


class _GarbageBridge:
    available = True

    def read(self):
        return "not a dict"


class _OkFalseBridge:
    available = True

    def read(self):
        return {"ok": False, "error": "身体尚未就绪"}


class _BodyBridge:
    available = True

    def __init__(self, payload):
        self.payload = payload
        self.written = []

    def read(self):
        return self.payload

    def write(self, ops):
        self.written.extend(ops)
        return {"ok": True}


def test_body_bridge_degrades_safely():
    st = _new_state()
    before = st.needs.to_dict()
    bridges = [None, _NoBridge(), _RaisingBridge(), _GarbageBridge(),
               _OkFalseBridge(), object(), {}]
    for bridge in bridges:
        readings = physiology.read_body(bridge)
        assert readings is None, "该降级的桥返回了读数: %r" % (bridge,)
        physiology.apply_body(st, readings)
        assert st.needs.to_dict() == before
        assert physiology.plan_writeback(st, []) == []
        assert isinstance(physiology.plan_writeback(st, None), list)


def test_body_readings_normalized_and_blended():
    st = _new_state()
    payload = {"ok": True, "hunger": 62.46, "energy": 80.0, "health": 100.0,
               "stress": 20.0, "sleep_debt": 3.2, "mood_tone": 3.2, "glucose": 5.3}
    readings = physiology.read_body(_BodyBridge(payload))
    assert readings is not None
    assert readings["hunger"] == pytest.approx(0.6246, abs=1e-3)
    assert readings["fatigue"] == pytest.approx(0.20, abs=1e-3)
    assert readings["health"] == pytest.approx(1.0, abs=1e-6)
    assert readings["stress"] == pytest.approx(0.20, abs=1e-3)
    assert readings["sleep_debt"] == pytest.approx(3.2 / 12.0, abs=1e-3)
    assert readings["mood"] == pytest.approx(0.632, abs=1e-3)
    assert readings["glucose"] == pytest.approx(5.3, abs=1e-3)

    # 覆盖时保留 20% 本地惯性（不瞬间跳变）
    st.needs.hunger = 0.40
    physiology.apply_body(st, {"hunger": 0.90})
    assert st.needs.hunger == pytest.approx(0.40 * 0.20 + 0.90 * 0.80, abs=1e-9)

    # 非数值 / 越界读数一律忽略而不是写坏存档
    st.needs.hunger = 0.40
    physiology.apply_body(st, {"hunger": "abc", "mood": None, "focus": float("nan")})
    assert st.needs.hunger == pytest.approx(0.40)


def test_plan_writeback_builds_ops_from_events():
    st = _new_state()
    st.meta.last_tick = "2026-03-05T12:20:00"
    meal = LifeEvent(at="2026-03-05T12:20:00", slot="lunch", kind="身体", valence=0.3,
                     text="午餐是番茄炒蛋盖饭，好吃",
                     tags=["身体", "吃饭"],
                     meta={"menu": "番茄炒蛋盖饭", "food_quality": 0.8, "writeback": True})
    echo = LifeEvent(at="2026-03-05T12:20:00", slot="lunch", kind="身体", valence=0.3,
                     text="身体自己报的", meta={"from_body": True})

    social = LifeEvent(at="2026-03-05T12:25:00", slot="lunch", kind="人际", valence=-0.5,
                       text="吃饭时跟同学闹了别扭", tags=["人际"])
    ops = physiology.plan_writeback(st, [meal, social, echo, "garbage", None])
    kinds = [o["op"] for o in ops]
    assert "log_meal" in kinds
    assert "adjust_mood" in kinds
    # 纯生理吃饭事件不再重复写情绪；社会事件才写
    assert all(o["kind"] != "mood" or "盖饭" not in str(o.get("note", "")) for o in ops)
    assert any(o["kind"] == "mood" and o.get("tone_delta", 0) < 0 for o in ops)
    # 真实 interfaces/body_bridge.write() 按 kind 分派（meal / mood），必须对上
    assert {o["kind"] for o in ops} == {"meal", "mood"}
    assert all(o.get("reason") for o in ops if o["kind"] == "mood")
    assert not any("身体自己报的" in str(o.get("note", "")) for o in ops), "身体来的读数不回写"
    assert all(isinstance(o["request_id"], str) and o["request_id"] for o in ops)
    json.dumps(ops)          # 必须是可直接写给身体的 JSON 原生结构

    again = physiology.plan_writeback(st, [meal])
    first = [o for o in ops if o["kind"] == "meal"]
    assert [o["request_id"] for o in again] == [o["request_id"] for o in first[:len(again)]]

    bridge = _BodyBridge({"ok": True})
    bridge.write(ops)
    assert len(bridge.written) == len(ops)


# ---------------------------------------------------------------- 8. 异步 bridge

class _AsyncBridge:
    """仿 interfaces/body_bridge.BodyBridge：read/write 都是协程。"""

    available = True

    def __init__(self, payload):
        self.payload = payload
        self.written = []

    async def read(self):
        return self.payload

    async def write(self, ops):
        self.written.extend(ops)
        return [{"ok": True} for _ in ops]


def test_async_bridge_is_supported_without_warnings():
    import asyncio
    import warnings

    st = _new_state()
    bridge = _AsyncBridge({"ok": True, "hunger": 30.0, "energy": 40.0, "health": 70.0})

    # 同步入口必须安全降级，而且不能留下 "coroutine was never awaited"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert physiology.read_body(bridge) is None
    assert not [w for w in caught if "never awaited" in str(w.message)]

    readings = asyncio.run(physiology.aread_body(bridge))
    assert readings is not None
    assert readings["fatigue"] == pytest.approx(0.60, abs=1e-6)
    assert readings["hunger"] == pytest.approx(0.30, abs=1e-6)
    physiology.apply_body(st, readings)

    ev = LifeEvent(at="2026-03-05T12:20:00", slot="lunch", kind="身体", valence=-0.5,
                   text="午餐是馒头咸菜，难吃",
                   meta={"menu": "馒头咸菜", "food_quality": 0.2, "writeback": True})
    ops = physiology.plan_writeback(st, [ev])
    assert asyncio.run(physiology.awrite_back(bridge, ops))
    assert bridge.written == ops
    assert asyncio.run(physiology.awrite_back(None, ops)) == []


# ---------------------------------------------------------------- 9. 与真实 clock 接线

try:                                    # clock 由 E1 实现，未就绪时整组跳过
    from core import clock as real_clock
except Exception:                       # pragma: no cover
    real_clock = None

_real_clock_reason = "core.clock 还没就绪"


@pytest.mark.skipif(real_clock is None, reason=_real_clock_reason)
@pytest.mark.parametrize("difficulty", ["easy", "normal", "hard"])
def test_with_real_clock_slots_14_days(difficulty):
    """拿真实时段表（含周末）跑两周：不崩、不越界、能产出事件。"""
    st = _new_state(seed=99, difficulty=difficulty)
    produced = 0
    for offset in range(14):
        weekday = offset % 7
        day = offset + 1
        st.career.day_no = day
        st.meta.last_tick = (T0 + timedelta(days=offset)).isoformat()
        slots = real_clock.slots_for(difficulty, weekday)
        assert slots, "当天时段表不能为空"
        events = []
        for slot in slots:
            events.extend(physiology.settle(st, slot, rng_for(st.meta.seed, day, slot.id)))
            events.extend(relations.maybe_event(st, slot, None,
                                               rng_for(st.meta.seed, day, slot.id, "rel")))
            events.extend(rules.check_slot(st, slot, rng_for(st.meta.seed, day, slot.id, "rule")))
            _assert_needs_sane(st)
        events.extend(rules.daily_roll(st, (T0 + timedelta(days=offset)).date(),
                                       rng_for(st.meta.seed, day, "day")))
        relations.daily_drift(st, rng_for(st.meta.seed, day, "drift"))
        memory.record(st, events)
        produced += len(events)
    assert produced > 0
    assert st.memory
    _assert_needs_sane(st)


@pytest.mark.skipif(real_clock is None, reason=_real_clock_reason)
def test_weekday_weekend_rhythm_is_realistic():
    """真实时段表下要有「周内累、周末缓」的节律，且四个量都不贴边界。"""
    st = _new_state(seed=101, difficulty="normal")
    weekday_f, weekend_f, moods, focuses = [], [], [], []
    for offset in range(28):
        day = offset + 1
        d = (T0 + timedelta(days=offset)).date()
        st.career.day_no = day
        st.meta.last_tick = (T0 + timedelta(days=offset)).isoformat()
        for slot in real_clock.slots_for("normal", d.weekday()):
            physiology.settle(st, slot, rng_for(st.meta.seed, day, slot.id))
        (weekend_f if d.weekday() >= 5 else weekday_f).append(st.needs.fatigue)
        moods.append(st.needs.mood)
        focuses.append(st.needs.focus)

    assert weekday_f and weekend_f
    assert sum(weekday_f) / len(weekday_f) > sum(weekend_f) / len(weekend_f) + 0.02, \
        "工作日应该比周末更累"
    assert min(weekday_f) >= 0.0 and max(moods) < 0.94 and max(focuses) < 0.86
    assert min(weekend_f) > 0.0, "休息再多也不该把疲劳抹成 0"
    _assert_needs_sane(st)


@pytest.mark.skipif(real_clock is None, reason=_real_clock_reason)
def test_one_night_is_not_settled_twice():
    """clock 把一夜切成 sleep + sleep_late 两段，只有长的那段能做整夜结算。"""
    slots = [s for s in real_clock.slots_for("normal", 0) if s.kind == "sleep"]
    assert len(slots) == 2, "前提：一夜被切成两段"
    long_slot = max(slots, key=lambda s: s.minutes)
    tail = min(slots, key=lambda s: s.minutes)
    assert tail.minutes < long_slot.minutes

    st = _new_state(seed=5)
    st.needs.sleep_debt = 0.80
    st.needs.fatigue = 0.90
    st.meta.last_tick = "2026-03-02T23:00:00"
    physiology.settle(st, long_slot, rng_for(1, "long"))
    after_night = st.needs.sleep_debt
    assert after_night < 0.80, "长的睡眠段要真的还睡债"

    physiology.settle(st, tail, rng_for(1, "tail"))
    assert st.needs.sleep_debt >= after_night - 0.02, "短段不能再整夜重置一次"


@pytest.mark.skipif(real_clock is None, reason=_real_clock_reason)
def test_real_clock_slot_names_map_to_sane_profiles():
    """真实时段的 name/kind 都要落到合理的画像上（不被兜底成 free）。"""
    allowed = set(physiology._PROFILES) - {"sleep"}
    for difficulty in ("easy", "normal", "hard"):
        for weekday in (0, 5, 6):
            for slot in real_clock.slots_for(difficulty, weekday):
                prof = physiology._profile_of(slot)
                if slot.kind == "sleep":
                    assert prof.key == "sleep", slot
                    continue
                assert prof.key in allowed, (slot.id, slot.name, prof.key)
                if slot.kind == "class":
                    assert prof.key == "class", (slot.id, slot.name, prof.key)
                if slot.kind == "meal":
                    assert prof.key == "meal", (slot.id, slot.name, prof.key)


def test_unknown_slot_shape_does_not_break_settle():
    st = _new_state()

    @dataclass(frozen=True)
    class WeirdSlot:
        id: str
        name: str
        kind: str
        index: int

    for slot in (WeirdSlot("x", "", "", 0), WeirdSlot("y", "神秘时段", "mystery", 5),
                 WeirdSlot("z", "睡眠", "sleep", 99)):
        evs = physiology.settle(st, slot, rng_for(1, slot.id))
        assert isinstance(evs, list)
        _assert_needs_sane(st)
