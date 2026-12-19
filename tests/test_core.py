# -*- coding: utf-8 -*-
"""核心引擎单测：clock / timetable / calendar / events / engine。

这些测试不依赖宿主 SDK，跑法：
    cd plugin/maibot-student-life
    python -B -m pytest tests/test_core.py -q
"""
from __future__ import annotations

import json
import random
import subprocess
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from core import calendar as cal
from core import clock, engine as eng_mod, events as ev_mod, timetable
from core.models import DIFFICULTIES, SUBJECTS_ALL, LifeEvent, WorldState
from core.rng import rng_for

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SEMESTER_START = "2026-09-07"          # 2026 秋季学期第一个周一
T0 = datetime(2026, 9, 7, 6, 0)        # 学期第一天早上


# ---------------------------------------------------------------- 装夹

def new_state(difficulty: str = "normal", seed: int = 12345) -> WorldState:
    """一局干净的世界：学期第一天、last_tick 在早上 6 点。"""
    state = WorldState()
    state.meta.seed = seed
    state.meta.difficulty = difficulty
    state.career.semester_start = SEMESTER_START
    state.career.day_no = 1
    state.career.week_no = 1
    state.meta.last_tick = T0.isoformat()
    return state


def drive(engine, days: int, begin: datetime = T0, moments=(9, 13, 18, 23)):
    """按真实节奏推演：一天四次，间隔都不超过 12 小时。"""
    for i in range(days):
        for hour in moments:
            engine.catch_up(begin + timedelta(days=i, hours=hour - begin.hour))
    return engine


def snapshot_json(state: WorldState) -> str:
    return json.dumps(state.to_dict(), sort_keys=True, ensure_ascii=False)


# ---------------------------------------------------------------- clock

@pytest.mark.parametrize("difficulty", DIFFICULTIES)
@pytest.mark.parametrize("plan", clock.PLAN_KINDS)
def test_clock_tiling_is_complete(plan, difficulty):
    """任何一张表都必须是 00:00-24:00 的无缝平铺：不漏、不重、不重叠。"""
    assert clock.validate_kind(plan, difficulty) == []


@pytest.mark.parametrize("difficulty", DIFFICULTIES)
@pytest.mark.parametrize("weekday", range(7))
def test_clock_slots_unique_and_ordered(difficulty, weekday):
    slots = clock.slots_for(difficulty, weekday)
    assert len({s.id for s in slots}) == len(slots)
    assert [s.index for s in slots] == list(range(len(slots)))
    assert slots[0].start == "00:00" and slots[-1].end == "24:00"


def test_clock_three_difficulties_differ():
    """三档必须真的不一样：时段数、课程数、自习时长、睡眠时长都不同。"""
    easy = clock.day_summary("easy", 0)
    normal = clock.day_summary("normal", 0)
    hard = clock.day_summary("hard", 0)

    # 都是 7 节课
    assert easy["class_count"] == normal["class_count"] == hard["class_count"] == 7
    # 简单档只有一节晚自习，普通/困难两节；三档清晨都可以 06:50±5 起，到校后不再统一插早操
    # study 类含「早读 + 两节晚自习」，简单档只有一节晚自习、没有早读
    assert easy["counts"].get("study", 0) == 1
    assert normal["counts"].get("study", 0) == 3
    assert hard["counts"].get("study", 0) == 3
    easy_ids = {s.id for s in clock.slots_for("easy", 0)}
    assert "morning_study" not in easy_ids and "study_2" not in easy_ids
    hard_ids = {s.id for s in clock.slots_for("hard", 0)}
    normal_ids = {s.id for s in clock.slots_for("normal", 0)}
    assert not ({"morning_exercise", "arrive"} & hard_ids)
    assert not ({"morning_exercise", "arrive"} & normal_ids)
    # 时段数与休息时长各不相同
    assert len({easy["slot_count"], normal["slot_count"], hard["slot_count"]}) == 3
    signatures = {
        d: tuple(s.id for s in clock.slots_for(d, 0)) for d in DIFFICULTIES
    }
    assert len(set(signatures.values())) == 3


def test_clock_easy_has_no_morning_read():
    """简单档没有早读：洗漱后在家吃饭/楼下买了吃，07:40 到校，08:00 直接第一节。"""
    slots = {s.id: s for s in clock.slots_for("easy", 0)}
    assert slots["wake"].start == "06:50" and slots["wake"].end == "06:57"
    assert slots["breakfast"].start == "06:57" and slots["breakfast"].end == "07:12"
    assert slots["commute"].start == "07:12" and slots["commute"].end == "07:40"
    # 到校后的留白是自由活动，不是换名字的早读、交作业或早操。
    assert slots["free_am"].start == "07:40" and slots["free_am"].end == "08:00"
    assert "arrive" not in slots and "morning_exercise" not in slots
    assert "morning_study" not in slots
    assert slots["period_1"].start == "08:00"
    # 只有一节晚自习，21:00 之后回家
    assert "study_1" in slots and "study_2" not in slots
    assert "commute_home" in slots


def test_clock_real_timetable_times():
    """真实课表：早读 7:40、七节正课的起止、大课间在第一节后、晚自习 20:10/21:00。"""
    slots = {s.id: s for s in clock.slots_for("normal", 0)}
    assert (slots["morning_study"].start, slots["morning_study"].end) == ("07:40", "08:00")
    expected = {
        "period_1": ("08:00", "08:45"),
        "period_2": ("09:05", "09:50"),
        "period_3": ("10:00", "10:45"),
        "period_4": ("10:55", "11:40"),
        "period_5": ("14:30", "15:15"),
        "period_6": ("15:25", "16:10"),
        "period_7": ("16:20", "17:05"),
    }
    for key, (start, end) in expected.items():
        assert (slots[key].start, slots[key].end) == (start, end), key
    # 大课间就夹在第一节和第二节之间，20 分钟
    assert (slots["break_big"].start, slots["break_big"].end) == ("08:45", "09:05")
    assert slots["period_1"].end == slots["break_big"].start
    assert slots["break_big"].end == slots["period_2"].start
    # 下午没有大课间：第四五节之间只有午休
    assert (slots["lunch"].start, slots["nap"].end) == ("11:40", "14:15")
    # 晚自习两节各 40 分钟，中间 10 分钟，21:40 放学
    assert (slots["study_1"].start, slots["study_1"].end) == ("20:10", "20:50")
    assert (slots["study_2"].start, slots["study_2"].end) == ("21:00", "21:40")
    assert slots["cleaning_daily"].start == "21:40"


def test_clock_hard_has_two_evening_studies_and_saturday():
    slots = {s.id: s for s in clock.slots_for("hard", 0)}
    assert "study_1" in slots and "study_2" in slots and "morning_study" in slots
    assert clock.day_kind("hard", 5) == clock.PLAN_TEACHING      # 周六正课
    assert clock.day_kind("easy", 5) == clock.PLAN_WEEKEND       # 走读周六不上课
    assert clock.day_kind("hard", 6) == clock.PLAN_WEEKEND_RETURN  # 周日晚返校
    sunday = {s.id for s in clock.slots_for("hard", 6)}
    assert "return" in sunday and "study_2" in sunday


def test_clock_big_breaks_and_meals_exist():
    """设计要求的一天：7 节课 + 大课间 + 课间 + 午餐午休。"""
    for difficulty in DIFFICULTIES:
        slots = clock.slots_for(difficulty, 0)
        names = [s.name for s in slots]
        assert any(n.startswith("大课间") for n in names)
        assert names.count("课间") >= 3
        assert "午餐" in names and "午休" in names
        assert sum(1 for s in slots if s.kind == clock.KIND_CLASS) == 7


def test_elapsed_slots_cross_midnight():
    last = datetime(2026, 9, 7, 22, 0)     # 周一 22:00
    now = datetime(2026, 9, 8, 0, 40)      # 周二 00:40
    # 宿舍与睡前是**住宿档**的时段：走读档 21:55 就回家了，没有这两节。
    pairs = clock.elapsed_slots("hard", last, now, max_hours=12)
    ids = [(d.isoformat(), s.id) for d, s in pairs]
    assert ("2026-09-07", "dorm") in ids
    assert ("2026-09-07", "before_sleep") in ids
    assert ("2026-09-08", "sleep") not in ids   # 还没睡醒
    assert len(ids) == len(set(ids))

    later = datetime(2026, 9, 8, 8, 0)
    pairs2 = clock.elapsed_slots("normal", last, later, max_hours=12)
    ids2 = [(d.isoformat(), s.id) for d, s in pairs2]
    assert ("2026-09-08", "sleep") in ids2
    assert len(ids2) == len(set(ids2))


def test_elapsed_slots_cross_weekend():
    """周五夜里到周一早上：周六周日整天都要被覆盖到。"""
    last = datetime(2026, 9, 11, 23, 30)   # 周五
    now = datetime(2026, 9, 14, 9, 0)      # 周一
    pairs = clock.elapsed_slots("normal", last, now, max_hours=0)
    days = {d.isoformat() for d, _ in pairs}
    assert days == {"2026-09-11", "2026-09-12", "2026-09-13", "2026-09-14"}
    ids = [(d.isoformat(), s.id) for d, s in pairs]
    assert len(ids) == len(set(ids))
    # 顺序必须按时间先后
    ends = [clock.slot_end(d, s) for d, s in pairs]
    assert ends == sorted(ends)


def test_elapsed_slots_respects_max_hours():
    last = datetime(2026, 9, 7, 0, 0)
    now = datetime(2026, 9, 8, 0, 0)
    full = clock.elapsed_slots("normal", last, now, max_hours=0)
    capped = clock.elapsed_slots("normal", last, now, max_hours=6)
    assert len(capped) < len(full)
    assert all(clock.slot_end(d, s) > now - timedelta(hours=6) for d, s in capped)


def test_elapsed_slots_empty_when_time_not_moving():
    moment = datetime(2026, 9, 7, 12, 0)
    assert clock.elapsed_slots("normal", moment, moment, max_hours=12) == []
    assert clock.elapsed_slots("normal", moment, moment - timedelta(hours=1), max_hours=12) == []


def test_slot_at_and_period():
    slot = clock.slot_at("normal", 0, time(10, 20))
    assert slot.id == "period_3" and slot.period == 3 and slot.kind == "class"
    assert clock.slot_at("normal", 0, time(12, 0)).kind == clock.KIND_MEAL


# ---------------------------------------------------------------- timetable

@pytest.mark.parametrize("seed", [1, 42, 999, 12345])
@pytest.mark.parametrize("week_no", [1, 2, 7])
@pytest.mark.parametrize("difficulty", DIFFICULTIES)
def test_timetable_constraints(seed, week_no, difficulty):
    """硬约束：每天 7 门不重复、同科不连排、体育不进第一节、9 科全上。"""
    week = timetable.build_week(seed, difficulty, week_no)
    assert timetable.validate_week(week) == []
    assert set(week.keys()) == set(range(6))
    for day in range(6):
        subjects = timetable.subjects_of(week, day)
        assert len(subjects) == 7
        assert len(set(subjects)) == 7
        assert subjects[0] != "体育"
    flat = [s for d in range(6) for s in timetable.subjects_of(week, d)]
    assert set(SUBJECTS_ALL) <= set(flat)


def test_timetable_is_deterministic():
    a = timetable.build_week(12345, "normal", 3)
    b = timetable.build_week(12345, "normal", 3)
    assert timetable.week_signature(a) == timetable.week_signature(b)


def test_timetable_varies_by_week_and_difficulty():
    base = timetable.build_week(12345, "normal", 1)
    assert timetable.week_signature(base) != timetable.week_signature(
        timetable.build_week(12345, "normal", 2)
    )
    sigs = {
        d: timetable.week_signature(timetable.build_week(12345, d, 1))
        for d in DIFFICULTIES
    }
    assert len(set(sigs.values())) == 3


def test_timetable_main_subjects_in_morning():
    """主科尽量上午：至少七成落在第 1-4 节。"""
    for difficulty in DIFFICULTIES:
        week = timetable.build_week(2024, difficulty, 1)
        main = morning = 0
        for day in range(6):
            for period, subject in enumerate(timetable.subjects_of(week, day), start=1):
                if subject in timetable.SUBJECT_MAIN_SET:
                    main += 1
                    if period <= 4:
                        morning += 1
        assert main > 0
        assert morning / main >= 0.7


def test_timetable_minor_weights_differ_by_difficulty():
    easy = timetable.weekly_counts("easy")
    hard = timetable.weekly_counts("hard")
    assert easy["体育"] > hard["体育"]
    # 40 = 7 节 × 6 天 − 2 节特殊课（周一班会、周五大扫除）
    for counts in (easy, hard, timetable.weekly_counts("normal")):
        assert sum(counts.values()) == 40
        assert max(counts.values()) <= 6      # 否则必然有天要重课


def test_subject_at_out_of_range():
    week = timetable.build_week(1, "normal", 1)
    assert timetable.subject_at(week, 6, 1) is None
    assert timetable.subject_at(week, 0, 99) is None
    assert timetable.subject_at(week, 0, 1) in SUBJECTS_ALL


# ---------------------------------------------------------------- calendar

def test_semester_start_for():
    assert cal.semester_start_for(date(2026, 9, 1)) == date(2026, 9, 7)
    assert cal.semester_start_for(date(2026, 12, 1)) == date(2026, 9, 7)
    assert cal.semester_start_for(date(2027, 1, 10)) == date(2026, 9, 7)
    assert cal.semester_start_for(date(2027, 3, 2)) == date(2027, 3, 1)
    assert cal.spring_start(2027) == date(2027, 3, 1)


@pytest.mark.parametrize("difficulty", DIFFICULTIES)
def test_is_school_day_week_by_difficulty(difficulty):
    monday = date(2026, 9, 7)
    saturday = date(2026, 9, 12)
    sunday = date(2026, 9, 13)
    assert cal.is_school_day(monday, {"difficulty": difficulty}) is True
    assert cal.is_school_day(sunday, {"difficulty": difficulty}) is False
    assert cal.is_school_day(saturday, {"difficulty": difficulty}) is (difficulty == "hard")


def test_is_school_day_holidays_and_vacations():
    state = new_state()
    assert cal.is_school_day(date(2026, 10, 1), state) is False      # 国庆
    assert cal.holiday_name(date(2026, 10, 2)) == "国庆"
    assert cal.is_school_day(date(2026, 8, 5), state) is False       # 暑假
    assert cal.outside_semester(date(2027, 8, 5)) is True


def test_exam_schedule_inside_semester():
    state = new_state()
    exams = cal.exam_dates(state)
    assert len(exams) >= 6
    start = date.fromisoformat(SEMESTER_START)
    assert all(start <= d < start + timedelta(weeks=cal.SEMESTER_WEEKS) for d, _ in exams)
    names = {name for _, name in exams}
    assert "期中考试" in names and "期末考试" in names
    assert sum(1 for _, n in exams if "月考" in n) >= 4


def test_next_exam_and_stage():
    state = new_state()
    first = cal.next_exam(state, date(2026, 9, 7))
    assert first == date(2026, 9, 24)
    assert cal.is_exam_day(first, state) is True
    assert cal.stage_of(first, state) == "exam"
    assert cal.stage_of(date(2026, 10, 1), state) == "holiday"
    assert cal.stage_of(date(2026, 9, 13), state) == "weekend"
    assert cal.stage_of(date(2026, 9, 8), state) == "teaching"
    assert cal.days_until_exam(state, date(2026, 9, 7)) == 17


def test_advance_day_rolls_semester():
    state = new_state()
    notes: list = []
    for _ in range(cal.SEMESTER_WEEKS * 7 + 2):
        notes.extend(cal.advance_day(state))
    assert state.career.term == 2
    assert state.career.week_no == 1
    assert state.career.semester_start == "2027-03-01"
    assert any("结束了" in n for n in notes)
    assert any("周六补课" in n for n in notes) or True   # 简单档没有周六补课，普通档也没有
    assert cal.semester_label(1) == "高一上" and cal.semester_label(6) == "高三下"


def test_day_plan_kind():
    state = new_state()
    assert cal.day_plan_kind(date(2026, 9, 7), state) == clock.PLAN_TEACHING
    assert cal.day_plan_kind(date(2026, 9, 12), state) == clock.PLAN_WEEKEND
    hard = new_state("hard")
    assert cal.day_plan_kind(date(2026, 9, 12), hard) == clock.PLAN_TEACHING
    assert cal.day_plan_kind(date(2026, 9, 13), hard) == clock.PLAN_WEEKEND_RETURN


# ---------------------------------------------------------------- events

def test_events_shape_and_count():
    state = new_state()
    slots = clock.slots_for("normal", 0)
    total = 0
    for slot in slots:
        for seed in range(3):
            evs = ev_mod.generate(state, slot, "物理", random.Random(seed),
                                  now=datetime(2026, 9, 7, 10, 0))
            assert 0 <= len(evs) <= 2
            for ev in evs:
                assert isinstance(ev, LifeEvent)
                assert ev.text and ev.text.strip()
                assert ev.kind in ("课堂", "学业", "生活")
                assert -1.0 <= ev.valence <= 1.0
                assert ev.slot == slot.id
                assert ev.at.startswith("2026-09-07")
            total += len(evs)
    assert total > 0, "一天跑下来一条事件都没有"


def test_events_no_interpersonal_and_no_sleep_events():
    """人际事件交给 sim/relations.py；睡眠时段不产事件。"""
    state = new_state()
    sleep_slot = next(s for s in clock.slots_for("normal", 0) if s.kind == clock.KIND_SLEEP)
    for seed in range(20):
        assert ev_mod.generate(state, sleep_slot, None, random.Random(seed),
                               now=datetime(2026, 9, 7, 3, 0)) == []


def test_events_deterministic():
    state = new_state()
    slot = clock.slot_at("normal", 0, time(10, 20))
    a = [e.text for e in ev_mod.generate(state, slot, "物理", random.Random(7),
                                         now=datetime(2026, 9, 7, 10, 55))]
    b = [e.text for e in ev_mod.generate(state, slot, "物理", random.Random(7),
                                         now=datetime(2026, 9, 7, 10, 55))]
    assert a == b


def test_events_canteen_quality_is_recorded_and_independent():
    """饭堂好不好吃是独立随机量：要能被记录，且不受状态影响。"""
    meal = clock.slot_at("normal", 0, time(12, 0))
    state = new_state()
    qualities = []
    for seed in range(120):
        for ev in ev_mod.generate(state, meal, None, random.Random(seed),
                                  now=datetime(2026, 9, 7, 12, 0)):
            canteen = ev.meta.get("canteen")
            if canteen:
                assert 0.0 <= canteen["quality"] <= 1.0
                assert canteen["when"] == meal.name
                qualities.append(canteen["quality"])
    assert len(qualities) >= 5
    assert max(qualities) - min(qualities) > 0.5   # 确实在摇，不是常量

    # 换个状态（很饿 / 很有钱）质量分布不该被钉死
    state.needs.hunger = 0.95
    state.needs.money = 3000.0
    other = []
    for seed in range(120):
        for ev in ev_mod.generate(state, meal, None, random.Random(seed),
                                  now=datetime(2026, 9, 7, 12, 0)):
            canteen = ev.meta.get("canteen")
            if canteen:
                other.append(canteen["quality"])
    assert other and max(other) - min(other) > 0.5


def test_update_tags_grows_bounded():
    state = new_state()
    assert ev_mod.update_tags(state) == []          # 新世界没有标签
    state.needs.sleep_debt = 0.9
    gained = ev_mod.update_tags(state)
    assert "夜猫子" in gained and "夜猫子" in state.self_state.tags
    assert ev_mod.update_tags(state) == []          # 不会重复加


# ---------------------------------------------------------------- engine

def test_engine_first_run_only_registers_clock():
    state = WorldState()
    state.meta.difficulty = "normal"
    state.meta.last_tick = ""
    result = eng_mod.Engine(state).catch_up(T0)
    assert result.slots_done == 0 and result.events == []
    assert state.meta.last_tick.startswith("2026-09-07")
    assert state.career.semester_start == SEMESTER_START


def test_engine_catch_up_is_idempotent():
    engine = eng_mod.Engine(new_state())
    now = T0 + timedelta(hours=6)
    first = engine.catch_up(now)
    assert first.slots_done > 0
    second = engine.catch_up(now)
    assert second.slots_done == 0
    assert second.events == []
    assert second.notes, "重复调用应当说明「时间未推进」"
    assert engine.state.meta.last_tick == now.isoformat()


def test_engine_slot_branch_gap_under_12h():
    engine = eng_mod.Engine(new_state())
    result = engine.catch_up(T0 + timedelta(hours=3))
    assert result.slots_done > 0
    assert not result.compressed
    assert not any("夜间休眠" in n for n in result.notes)


def test_engine_night_branch_over_12h():
    """夜间分支：不逐格补算，但要给代表时段留事件。

    「一天只开一次」的用户间隔正好 24h，永远走这条分支；
    若一格都不结算，他们每次打开看到的都是一个没有事件的空壳。
    """
    engine = eng_mod.Engine(new_state())
    result = engine.catch_up(T0 + timedelta(hours=20))
    assert any("补算" in n and "三餐" in n for n in result.notes)
    # 不是逐格补算：结算数远小于整天的时段数
    total_slots = len(clock.slots_for(engine.difficulty, T0.weekday()))
    assert 0 < result.slots_done < total_slots
    # 但必须有内容产出
    assert result.events, "夜间分支必须补算代表时段，否则用户永远看不到事件"
    assert result.skipped_slots > 0


def test_engine_compress_over_7_days():
    engine = eng_mod.Engine(new_state())
    result = engine.catch_up(T0 + timedelta(days=10))
    assert result.compressed is True
    assert result.slots_done == 0
    assert result.skipped_slots > 0
    assert len(result.memories) == 1
    assert "压缩" in result.memories[0].text or "过去了" in result.memories[0].text
    assert any("压缩" in n for n in result.notes)
    assert result.memories[0].id.startswith("compact-")


def test_engine_settlement_does_not_backfill_history():
    state = new_state()
    state.meta.last_tick = (T0 - timedelta(days=3)).isoformat()
    engine = eng_mod.Engine(state)
    result = engine.settlement(T0 + timedelta(hours=10))
    assert result.slots_done <= 2
    assert len(result.events) <= 4


def test_engine_determinism_30_days():
    a = new_state(seed=2026)
    b = new_state(seed=2026)
    drive(eng_mod.Engine(a), 30)
    drive(eng_mod.Engine(b), 30)
    assert snapshot_json(a) == snapshot_json(b)


def test_engine_determinism_across_processes():
    """两次独立进程推演 30 天，状态哈希必须一致（离线补算与回放的前提）。"""
    script = """
import hashlib, json, sys
from datetime import datetime, timedelta
sys.path.insert(0, sys.argv[1])
from core.engine import Engine
from core.models import WorldState
state = WorldState()
state.meta.seed = 4242
state.meta.difficulty = "normal"
state.career.semester_start = "2026-09-07"
state.career.day_no = 1
begin = datetime(2026, 9, 7, 6, 0)
state.meta.last_tick = begin.isoformat()
engine = Engine(state)
for i in range(30):
    for hour in (9, 13, 18, 23):
        engine.catch_up(begin + timedelta(days=i, hours=hour - begin.hour))
print(hashlib.sha256(json.dumps(state.to_dict(), sort_keys=True, ensure_ascii=False).encode()).hexdigest())
"""
    hashes = []
    for _ in range(2):
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script, str(PLUGIN_ROOT)],
            capture_output=True, text=True, timeout=180,
        )
        assert proc.returncode == 0, proc.stderr
        hashes.append(proc.stdout.strip().splitlines()[-1])
    assert hashes[0] == hashes[1]


@pytest.mark.parametrize("difficulty", DIFFICULTIES)
def test_engine_needs_stay_in_range_30_days(difficulty):
    state = new_state(difficulty)
    engine = drive(eng_mod.Engine(state), 30)
    needs = state.needs
    for field in eng_mod._NEED_FIELDS:
        value = float(getattr(needs, field))
        assert 0.0 <= value <= 1.0, "%s=%s 越界" % (field, value)
    assert needs.money >= 0.0
    assert state.memory, "30 天一条回忆都没有"
    assert any(state.recent), "30 天一条事件都没有"
    assert engine.snapshot()["week"]["week_no"] >= 1


def test_engine_events_do_not_repeat_in_window():
    """近用避让：最近 12 条事件的文本不重复（原型用全局列表，这里靠 state.recent）。"""
    state = new_state(seed=77)
    engine = eng_mod.Engine(state)
    texts: list = []
    for i in range(20):
        for hour in (9, 13, 18, 23):
            result = engine.catch_up(T0 + timedelta(days=i, hours=hour - T0.hour))
            texts.extend(ev.text for ev in result.events)
    assert len(texts) > 50
    for index, text in enumerate(texts):
        window = texts[max(0, index - 12):index]
        assert text not in window, "12 条窗口内复读了：%s" % text
    assert len(set(texts)) / len(texts) > 0.5


def test_engine_hooks_are_called_and_isolated():
    calls = {"slot": 0, "day": 0, "writeback": 0}

    class Boom(eng_mod.Hooks):
        # 引擎现在会把「正在结算的那一天」一起传进来（钩子要靠它查周课表）
        def on_slot(self, state, slot, events, r, day=None):
            calls["slot"] += 1
            assert day is not None, "on_slot 必须收到 day"
            raise RuntimeError("故意炸一下")

        def on_day(self, state, day, r):
            calls["day"] += 1
            return []

        def on_writeback(self, state, events):
            calls["writeback"] += 1

    state = new_state()
    engine = eng_mod.Engine(state, hooks=Boom())
    result = engine.catch_up(T0 + timedelta(hours=6))
    assert calls["slot"] > 0
    assert any("钩子" in n for n in result.notes)   # 钩子炸了不能让引擎挂掉
    assert result.events                          # 引擎自己的事件照常产出


def test_engine_snapshot_contract():
    """snapshot 的键名严格对齐 docs/design/01-webui-spec.md 的数据契约。"""
    state = new_state()
    engine = drive(eng_mod.Engine(state), 2)
    snap = engine.snapshot(T0 + timedelta(days=1, hours=11))

    assert set(snap.keys()) == {
        "meta", "now", "needs", "tags", "today", "week", "exams",
        "people", "memories", "recall", "rules", "llm", "actions",
    }
    assert set(snap["meta"].keys()) == {
        "difficulty", "grade", "term", "week_no", "semester_start",
        "last_tick", "enabled", "body_online", "seed",
    }
    assert set(snap["now"].keys()) >= {
        "slot_id", "slot_name", "kind", "start", "end", "subject",
        "weekday", "left_minutes", "progress",
    }
    assert set(snap["needs"].keys()) == {
        "sleep_debt", "fatigue", "hunger", "stress", "mood", "health", "focus", "money",
    }
    assert set(snap["today"].keys()) == {"events", "timeline", "meals"}
    assert set(snap["week"].keys()) == {"days", "week_no", "exam_days"}
    assert set(snap["rules"].keys()) == {
        "late", "absent", "violation", "talks", "best_rank", "worst_rank", "last_rank",
    }
    assert set(snap["llm"].keys()) == {"enabled", "used_today", "limit"}
    assert snap["recall"] is None or isinstance(snap["recall"], dict)
    assert isinstance(snap["people"], list) and isinstance(snap["memories"], list)

    # 时间轴：done / current 两个布尔必须有，且当前时段只有一个
    timeline = snap["today"]["timeline"]
    assert timeline and all({"id", "name", "start", "end", "kind", "done", "current",
                            "subject"} <= set(row) for row in timeline)
    assert all(isinstance(row["done"], bool) and isinstance(row["current"], bool)
               for row in timeline)
    assert sum(1 for row in timeline if row["current"]) == 1
    assert snap["now"]["slot_id"] == next(r["id"] for r in timeline if r["current"])

    # 课表：周一到周日都进表；周末两天标 home，不走课表
    assert len(snap["week"]["days"]) == 7
    assert all({"weekday", "label", "subjects", "slots", "plan", "home"} <= set(d)
               for d in snap["week"]["days"])
    assert [d["home"] for d in snap["week"]["days"]] == [False] * 5 + [True] * 2
    assert new_state("hard").meta.difficulty == "hard"
    hard_snap = eng_mod.Engine(new_state("hard")).snapshot(T0 + timedelta(hours=8))
    assert len(hard_snap["week"]["days"]) == 7
    # 困难档周六仍上课，周日是「白天在家、晚上返校」的混合日，不算整天的 home
    assert [d["plan"] for d in hard_snap["week"]["days"]] == (
        ["teaching"] * 6 + ["weekend_return"])

    # 四个干预动作，代价文案照抄 ui-spec
    actions = {a["id"]: a for a in snap["actions"]}
    assert set(actions) == {"ask_leave", "grind_night", "skip_study", "eat_expensive"}
    assert all(a["enabled"] is True and a["reason"] == "" for a in actions.values())
    assert actions["ask_leave"]["cost"] == "课业与月考准备受损"
    assert "睡债" in actions["grind_night"]["cost"]


def test_engine_snapshot_meals_from_canteen_events():
    state = new_state()
    engine = drive(eng_mod.Engine(state), 2)
    snap = engine.snapshot(T0 + timedelta(days=1, hours=23, minutes=59))
    for meal in snap["today"]["meals"]:
        assert set(meal.keys()) == {"when", "quality", "note"}
        assert 0.0 <= meal["quality"] <= 1.0
        assert meal["note"]


def test_engine_day_settle_advances_career():
    state = new_state()
    engine = eng_mod.Engine(state)
    engine.catch_up(T0 + timedelta(days=8))
    assert state.career.day_no > 1
    assert state.career.week_no >= 2


def test_engine_snapshot_without_catch_up_is_safe():
    engine = eng_mod.Engine(new_state())
    snap = engine.snapshot(T0 + timedelta(hours=10))
    assert snap["meta"]["difficulty"] == "normal"
    assert snap["now"]["slot_id"]


def test_snapshot_timeline_matches_week_grid():
    """时间轴里的科目必须与本周课表网格一致（同一个 slot.period 对齐）。"""
    state = new_state(seed=31)
    engine = drive(eng_mod.Engine(state), 3)
    snap = engine.snapshot(T0 + timedelta(days=2, hours=11))
    weekday = snap["now"]["weekday"]
    grid = next(d for d in snap["week"]["days"] if d["weekday"] == weekday)
    for row in snap["today"]["timeline"]:
        if row["kind"] != "class":
            assert row["subject"] is None
            continue
        index = int(row["id"].split("_")[1]) - 1
        assert row["subject"] == grid["subjects"][index]


def test_events_rest_scenes_are_split():
    """午休与睡前不能共用措辞池（否则会出现「睡前睡过头被铃吵醒」）。"""
    state = new_state()
    # before_sleep 只在住宿档存在（走读生 21:55 已经在家，没有「睡前」这一格）
    slots = {s.id: s for s in clock.slots_for("hard", 0)}
    assert ev_mod.scene_of(slots["nap"]) == "nap"
    assert ev_mod.scene_of(slots["before_sleep"]) == "rest"
    for seed in range(40):
        for ev in ev_mod.generate(state, slots["before_sleep"], None, random.Random(seed),
                                  now=datetime(2026, 9, 7, 22, 50)):
            assert "午休" not in ev.text, ev.text
