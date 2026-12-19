# -*- coding: utf-8 -*-
"""身体快照的阶段化契约：初/大与主循环同时段、同课程、同餐食，旧高中口径保持。"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pytest

from core import clock
from core.models import WorldState
from interfaces import life_state as ls
from sim import campus_runtime as cr
from sim import meals as meals_mod

MONDAY = date(2026, 12, 7)
SUNDAY = date(2026, 12, 13)
CAMPUS = ("junior", "college")
DIFFS = ("easy", "normal", "hard")


def make_state(stage="college", diff="normal", seed=7):
    s = WorldState()
    s.meta.stage = stage
    s.career.stage = stage
    s.meta.difficulty = diff
    s.meta.seed = seed
    s.career.grade = 2
    s.career.major = "计算机科学与技术"
    s.meta.last_tick = MONDAY.isoformat() + "T08:00:00"
    s.evolution["rhythm"] = {}
    return s


def when(day, hhmm):
    hh, mm = map(int, hhmm.split(":"))
    return datetime.combine(day, time(hh, mm))


def snap(state, hhmm, day=MONDAY):
    return ls.build_life_state(state, when(day, hhmm))


def pin_midnight(state, bedtime=23 * 60 + 30):
    """带前晚/次日作息记录的既有存档；大学边界现由默认规则直接保证，此助手用于兼容性回归。"""
    for offset in range(-7, 5):
        day = MONDAY + timedelta(days=offset)
        state.evolution["rhythm"][day.isoformat()] = {"bedtime": bedtime, "source": "manual"}
    return state


def expected_meal(state, day, slot):
    stage = cr.stage_of_state(state)
    view = ls._meal_view(state, stage, day)
    bounds = ls._bounds_of(state, day)
    at_home = cr.meal_at_home(view, slot, stage=stage, difficulty=state.meta.difficulty, bounds=bounds)
    return meals_mod.plan_meal(view, slot, ls._rng_of(state, day, slot), at_home=at_home)


@pytest.mark.parametrize("stage", CAMPUS)
@pytest.mark.parametrize("diff", DIFFS)
def test_campus_uses_the_same_day_slots_plan_and_bounds_as_runtime(stage, diff):
    s = make_state(stage, diff)
    plan, slots = ls._slots_of(s, MONDAY)
    assert plan == cr.plan_kind_for(s, MONDAY)
    assert slots == list(cr.slots_for_day(s, MONDAY))
    assert [x.start for x in slots][0] == "00:00" and slots[-1].end == "24:00"
    for a, b in zip(slots, slots[1:]):
        assert a.end == b.start


@pytest.mark.parametrize("stage", CAMPUS)
@pytest.mark.parametrize("diff", DIFFS)
def test_every_campus_slot_produces_a_coherent_snapshot(stage, diff):
    s = make_state(stage, diff)
    _, slots = ls._slots_of(s, MONDAY)
    kinds = set()
    for slot in slots:
        got = snap(s, slot.start)
        assert got["ready"] is True, (slot.id, slot.start)
        cur = got["current"]
        assert cur["kind"] in ls.KINDS
        assert cur["summary"] and cur["location"]
        assert cur["start"] == slot.start and cur["end"] == slot.end
        assert cur["indoor"] is (cur["location"] not in ls._OUTDOOR)
        kinds.add(cur["kind"])
    assert {"sleep", "class", "meal", "free"} <= kinds


@pytest.mark.parametrize("stage", CAMPUS)
@pytest.mark.parametrize("diff", DIFFS)
def test_campus_classes_report_stage_subjects_places_and_never_college_night_study(stage, diff):
    s = make_state(stage, diff)
    _, slots = ls._slots_of(s, MONDAY)
    classes = [x for x in slots if x.kind == clock.KIND_CLASS]
    assert len(classes) >= (4 if stage == "college" else 6)
    for slot in classes:
        cur = snap(s, slot.start)["current"]
        subject = cr.course_for(s, slot, stage=stage, day=MONDAY)
        assert cur["kind"] == "class"
        if subject == "体育" or (stage == "college" and subject == "大学体育"):
            assert cur["summary"].startswith("体育课：") and cur["location"] == "操场" and not cur["indoor"]
        else:
            assert cur["summary"] == subject + "课", (subject, cur["summary"])
            assert cur["location"] == "教室" and cur["indoor"]
    if stage == "college":
        assert not any(x.kind == clock.KIND_STUDY for x in slots)
        assert not any("晚自习" in snap(s, x.start)["current"]["summary"] for x in slots)
        # 大学晚间的图书馆可以是自由活动，不偷换回旧高中的晚自习 kind。
        lib = next(x for x in slots if x.id == "library_evening")
        cur = snap(s, lib.start)["current"]
        assert cur["kind"] == "free" and cur["location"] == "图书馆" and cur["summary"]
        if diff == "easy":
            assert not any(w in cur["summary"] for w in ("考试", "背书", "作业", "压力", "复习"))


@pytest.mark.parametrize("stage", CAMPUS)
@pytest.mark.parametrize("diff", DIFFS)
def test_campus_meal_summary_and_location_come_from_same_meal_planner(stage, diff):
    for money in (800.0, 8.0):
        s = make_state(stage, diff)
        s.needs.money = money
        _, slots = ls._slots_of(s, MONDAY)
        meals = [x for x in slots if x.kind == clock.KIND_MEAL]
        assert len(meals) >= (3 if stage == "college" else 2)
        for slot in meals:
            cur = snap(s, slot.start)["current"]
            plan = expected_meal(s, MONDAY, slot)
            where = {"家": "在家", "食堂": "在食堂", "校外小店": "在校外小店"}[plan["venue"]]
            assert cur["summary"] == "%s吃%s：%s" % (where, plan["label"], plan["name"]), slot.id
            assert cur["location"] == plan["venue"] and cur["kind"] == "meal"
            assert plan["price"] <= money
        # 快照只读：一次展示规划不等于替世界扣掉了一顿饭钱。
        assert s.needs.money == money


def test_college_evening_is_dorm_free_or_blackout_never_senior_study():
    for diff in DIFFS:
        s = make_state("college", diff)
        # 默认就寝时间会随疲劳/夜猫波动；取实际断电前一分钟，明确区分睡前自由与断电后。
        cur = snap(s, "23:50")["current"]
        assert cur["kind"] == "sleep" and "熄灯断电" in cur["summary"]
        hh, mm = map(int, cur["start"].split(":"))
        before = "%02d:%02d" % divmod(hh * 60 + mm - 1, 60)
        late = snap(s, before)["current"]
        assert late["kind"] == "free" and late["location"] == "宿舍" and late["end"] == cur["start"]
        # 默认（不是手动钉住）的大学存档也必须真实进入熄灯睡眠，而非只改展示文案。
        cur = snap(s, "23:50")["current"]
        assert cur["kind"] == "sleep" and cur["location"] == "宿舍"
        assert "熄灯断电" in cur["summary"]
        cur = snap(s, "12:55")["current"]
        assert cur["kind"] == "rest" and cur["location"] == "宿舍"
        cur = snap(s, "19:45")["current"]
        assert cur["location"] == "图书馆" and cur["kind"] == "free"


@pytest.mark.parametrize("diff", DIFFS)
def test_college_pinned_bedtime_has_real_blackout_sleep_boundary_and_morning_wake(diff):
    s = pin_midnight(make_state("college", diff))
    _, slots = ls._slots_of(s, MONDAY)
    tuesday = MONDAY + timedelta(days=1)
    _, next_slots = ls._slots_of(s, tuesday)
    expected_end = next(x for x in next_slots if x.id == "wake").start
    late = next(x for x in slots if x.id == "sleep_late")
    assert (late.name, late.start, late.end, late.kind) == ("熄灯断电", "23:30", "24:00", clock.KIND_SLEEP)
    before = snap(s, "23:20")["current"]
    assert before["kind"] == "free" and before["location"] == "宿舍"
    asleep = snap(s, "23:40")
    assert asleep["ready"] is True
    assert asleep["current"]["kind"] == "sleep" and asleep["current"]["location"] == "宿舍"
    assert "熄灯断电" in asleep["current"]["summary"]
    assert asleep["sleep_until"].startswith("2026-12-08T%s:00" % expected_end)
    assert "+08:00" in asleep["sleep_until"]
    # 次日早八/上午课继续和同一份校历、难度对齐，而不是把续睡报成 24:00。
    morning = snap(s, expected_end, tuesday)["current"]
    assert morning["kind"] != "sleep"
    assert morning["location"] == "宿舍"


@pytest.mark.parametrize("diff", DIFFS)
def test_junior_life_matches_day_student_or_boarding_reality(diff):
    s = make_state("junior", diff)
    _, slots = ls._slots_of(s, MONDAY)
    by_id = {x.id: x for x in slots}
    # 真实初中：低档不排早读，正常档保早读；住校档改在 06:50±5 起床、吃完早饭直接等节课。
    if diff == "normal":
        assert by_id["morning_study"].kind == clock.KIND_STUDY
        assert snap(s, by_id["morning_study"].start)["current"]["summary"].startswith("早读：")
    if diff == "hard":
        assert "morning_study" not in by_id and "before_class" in by_id
        assert "morning_exercise" not in by_id and "arrive" not in by_id
    assert len([x for x in slots if x.kind == clock.KIND_CLASS]) == (6 if diff == "easy" else 7)
    if diff == "easy":
        assert not any(x.kind == clock.KIND_STUDY for x in slots)
        assert "free_evening" in by_id and "free_evening2" in by_id and "study_1" not in by_id
        early = snap(s, by_id["breakfast"].start)["current"]
        assert early["location"] == "家" and early["summary"].startswith("在家吃早饭：")
        home = snap(s, "20:30")["current"]
        assert home["kind"] == "free" and home["location"] == "家" and home["indoor"] is True
        assert "作业" not in home["summary"] and "考试" not in home["summary"]
    elif diff == "normal":
        assert by_id["study_1"].kind == clock.KIND_STUDY and "study_2" not in by_id
        back = snap(s, by_id["commute_home"].start)["current"]
        assert back["kind"] == "free" and back["location"] == "回家路上" and back["indoor"] is False
        assert snap(s, "20:30")["current"]["location"] == "家"
        evening = snap(s, by_id["study_1"].start)["current"]
        assert evening["kind"] == "study" and evening["location"] == "教室"
    else:
        assert by_id["study_1"].kind == clock.KIND_STUDY and by_id["study_2"].kind == clock.KIND_STUDY
        assert by_id["dorm"].kind == clock.KIND_FREE
        dorm = snap(s, by_id["dorm"].start)["current"]
        assert dorm["kind"] == "free" and dorm["location"] == "宿舍"
        late = snap(s, "23:50")["current"]
        assert late["location"] == "宿舍" and late["kind"] in ("free", "sleep")
    # 体育一定在操场，其它课在教室；走动和回家路由的地点不再默认是家。
    for slot in slots:
        if slot.kind != clock.KIND_CLASS:
            continue
        cur = snap(s, slot.start)["current"]
        subject = cr.course_for(s, slot, stage="junior", day=MONDAY)
        if subject == "体育":
            assert cur["location"] == "操场" and cur["indoor"] is False and cur["summary"].startswith("体育课：")
        else:
            assert cur["location"] == "教室" and cur["summary"] == subject + "课"


@pytest.mark.parametrize("stage", CAMPUS)
def test_weekend_snapshot_uses_weekend_plan_for_current_and_next(stage):
    s = make_state(stage, "easy")
    plan, slots = ls._slots_of(s, SUNDAY)
    assert plan == clock.PLAN_WEEKEND and all(x.kind not in (clock.KIND_CLASS, clock.KIND_STUDY) for x in slots)
    seen = 0
    for slot in slots:
        got = snap(s, slot.start, SUNDAY)
        assert got["ready"] is True and got["current"]["kind"] not in ("class", "study")
        if slot.kind == clock.KIND_MEAL:
            cur = got["current"]
            expected = expected_meal(s, SUNDAY, slot)
            assert cur["location"] == expected["venue"] and expected["name"] in cur["summary"]
            seen += 1
    assert seen == 3
    first = snap(s, "23:50", SUNDAY)
    assert first["current"]["kind"] in ("free", "sleep", "rest")
    if stage == "college":
        # 周末也不套高中晚自习。次日的 next_plan 真实来自下一张表。
        assert first["next_plan"]["kind"] != "study"


def test_junior_hard_sunday_return_meals_follow_the_return_plan_and_study_stays_at_school():
    s = make_state("junior", "hard", seed=7)
    plan, slots = ls._slots_of(s, SUNDAY)
    assert plan == clock.PLAN_WEEKEND_RETURN
    by_id = {slot.id: slot for slot in slots}
    breakfast = snap(s, by_id["breakfast"].start, SUNDAY)["current"]
    assert breakfast["location"] == "家" and breakfast["summary"].startswith("在家吃早饭：")
    lunch_plan = expected_meal(s, SUNDAY, by_id["lunch"])
    lunch = snap(s, by_id["lunch"].start, SUNDAY)["current"]
    assert lunch["location"] == lunch_plan["venue"] and lunch_plan["name"] in lunch["summary"]
    dinner_plan = expected_meal(s, SUNDAY, by_id["dinner"])
    dinner = snap(s, by_id["dinner"].start, SUNDAY)["current"]
    assert dinner_plan["venue"] == "食堂" and dinner["kind"] == "meal"
    assert dinner["location"] == "食堂" and dinner["summary"] == "在食堂吃晚餐：" + dinner_plan["name"]
    evening = snap(s, by_id["evening_free"].start, SUNDAY)["current"]
    assert evening["kind"] == "free" and evening["location"] == "校园"
    assert "晚自习前" in evening["summary"] and "在教室" not in evening["summary"]
    for sid in ("study_1", "study_2"):
        cur = snap(s, by_id[sid].start, SUNDAY)["current"]
        assert cur["kind"] == "study" and cur["location"] == "教室" and "晚自习" in cur["summary"]


def test_college_woken_window_keeps_phrase_but_uses_dorm_context():
    s = make_state("college", "easy")
    wake = {"active": True, "phrase": "被消息提醒去拿快递", "woke_at": "2026-12-07T00:52:00", "until": "2026-12-07T01:07:00"}
    got = ls.build_life_state(s, when(MONDAY, "00:55"), wake=wake)
    assert got["ready"] is True and got["sleep_phase"] == "woken" and got["sleep_until"] == ""
    assert got["current"]["kind"] == "rest" and got["current"]["location"] == "宿舍"
    assert got["current"]["summary"] == "被消息提醒去拿快递"
    assert got["current"]["start"] == "00:52:00" and got["current"]["end"] == "01:07:00"


def test_senior_contract_still_uses_original_tables_and_summaries():
    s = make_state("senior", "normal", seed=0)
    plan, slots = ls._slots_of(s, MONDAY)
    expected = clock.slots_for_kind(plan, "normal", **ls._bounds_of(s, MONDAY))
    assert plan == clock.PLAN_TEACHING and slots == list(expected)
    cur = snap(s, "08:50")["current"]
    assert cur["kind"] == "break" and cur["summary"] == "大课间跑步：绕操场两圈" and cur["location"] == "操场"
    meal = snap(s, "12:10")["current"]
    assert meal["kind"] == "meal" and meal["location"] == "食堂" and meal["summary"].startswith("食堂吃午饭：")
    assert "在家吃" not in meal["summary"]


def test_missing_or_broken_world_stays_not_ready():
    assert ls.build_life_state(None, when(MONDAY, "12:00"))["ready"] is False
    s = make_state("college")
    s.evolution["rhythm"] = "broken"  # rhythm 层失败走静态，不影响展示
    assert snap(s, "08:10")["ready"] is True
