# -*- coding: utf-8 -*-
"""校园三学段与 campus_runtime 的回归契约。

测试只生成事件，不依赖真实日期/墙钟；需要跨时段去重时像 engine 一样把
已生成事件的 text 放进 state.recent。工程接线与记账由集成测试覆盖。
"""
from __future__ import annotations

import copy
import random
import re
from datetime import date

import pytest

from core import clock
from core.models import LifeEvent, WorldState
from core import stages
from sim import campus_runtime as cr


MONDAY = "2026-12-07"
FRIDAY = "2026-12-11"
SATURDAY = "2026-12-12"
SUNDAY = "2026-12-13"
STAGE_NAMES = ("junior", "senior", "college")
CAMPUS_STAGES = ("junior", "college")
DIFFICULTIES = ("easy", "normal", "hard")
CJK = re.compile(r"[\u4e00-\u9fff]")
EVENING_PRESSURE = re.compile(r"作业|考试|复习|小测|测验|预习|绩点|挂科|论文|背书|错题|压力|焦虑|紧张|赶due|deadline|DDL")


def make_state(stage="college", difficulty="easy", day=MONDAY, *, money=800, seed=7):
    s = WorldState()
    s.career.stage = stage
    s.career.grade = 1
    s.meta.stage = stage
    s.meta.difficulty = difficulty
    s.meta.last_tick = day + "T07:00:00"
    s.meta.seed = seed
    s.needs.money = money
    return s


def day_events(state, stage, difficulty, plan=clock.PLAN_TEACHING):
    """沿静态计划依次生成，最近文本回写 recent 模拟真实结算序列。"""
    out = []
    for slot in cr.slots_for(stage, difficulty, plan):
        events = cr.generate(state, slot)
        for event in events:
            out.append((slot, event))
            state.recent.append({"text": event.text})
    return out


# ------------------------------------------------------------------ stages

@pytest.mark.parametrize("raw, expected", [
    (None, "senior"), ("", "senior"), ("nonsense", "senior"),
    ("junior", "junior"), ("senior", "senior"), ("college", "college"),
    ("初中", "junior"), ("高中", "senior"), ("大学", "college"),
])
def test_normalize_stage_aliases_and_old_values(raw, expected):
    assert stages.normalize_stage(raw) == expected
    assert stages.STAGES == ("junior", "senior", "college")


def test_stage_and_grade_labels_are_chinese_and_clamped():
    assert [stages.stage_label(x) for x in STAGE_NAMES] == ["初中", "高中", "大学"]
    assert [stages.grade_label("junior", g) for g in (1, 2, 3)] == ["初一", "初二", "初三"]
    assert [stages.grade_label("senior", g) for g in (1, 2, 3)] == ["高一", "高二", "高三"]
    assert [stages.grade_label("college", g) for g in (1, 2, 3, 4)] == ["大一", "大二", "大三", "大四"]
    assert stages.grade_label("junior", 0) == "初一"
    assert stages.grade_label("junior", 99) == "初三"
    assert stages.grade_label("college", 99) == "大四"
    assert stages.grade_label("college", None) == "大一"
    assert stages.max_grade("junior") == 3 and stages.max_grade("senior") == 3 and stages.max_grade("college") == 4


def test_major_catalogue_is_rich_and_covers_requested_directions():
    assert len(stages.MAJORS) >= 19
    joined = "|".join(stages.MAJORS)
    for word in ("计算机", "临床医学", "法学", "汉语言文学", "机械工程", "会计学", "新闻学", "化学", "视觉传达", "护理学"):
        assert word in joined, word
    assert stages.major_for(1, "junior", 2) == ""
    assert stages.major_for(1, "senior", 2) == ""


def test_major_for_keywords_and_determinism_without_gender_stereotypes():
    assert stages.major_for(11, "college", 1, "喜欢写代码，想做人工智能") == "计算机科学与技术"
    assert stages.major_for(11, "college", 1, "从小想当护士，喜欢照顾人") == "护理学"
    assert stages.major_for(11, "college", 1, "因为爱画画所以选了视觉传达") == "视觉传达设计"
    assert stages.major_for(11, "college", 1, "大学生，平时喜欢音乐和散步。") == "音乐学"
    assert stages.major_for(11, "college", 1, "最近迷上了天文和观星") == "天文学"
    for seed in (0, 3, 99, "同学甲"):
        assert stages.major_for(seed, "college", 2) == stages.major_for(seed, "college", 2)
        assert stages.major_for(seed, "college", 2) in stages.MAJORS
    # 不读取性别或姓名：同一 seed 换任何无关键词人设文本，专业保持同一结果。
    base = stages.major_for("steady-seed", "college", 3)
    assert stages.major_for("steady-seed", "college", 3, "短头发、体育很好、喜欢穿蓝色外套") == base
    assert stages.major_for("steady-seed", "college", 3, "扎马尾、爱穿裙子、喜欢做饭") == base
    picked = {stages.major_for(seed, "college", 1) for seed in range(240)}
    assert len(picked) >= 15
    # 护理和机械都对任何性别开放，随机池并非按性别分工。
    assert {"护理学", "机械工程", "视觉传达设计", "计算机科学与技术"} <= picked


# ----------------------------------------------------------- plan & slots

@pytest.mark.parametrize("stage", STAGE_NAMES)
@pytest.mark.parametrize("diff", DIFFICULTIES)
def test_plan_kind_uses_clock_constants_and_weekend_policy(stage, diff):
    s = make_state(stage, diff)
    assert cr.plan_kind(stage, s, date(2026, 12, 7)) == clock.PLAN_TEACHING
    if stage == "college":
        # 大学周五仍是可选课的开放校园，周末整天自由；困难档也不补课。
        assert cr.plan_kind(stage, s, date(2026, 12, 11)) == clock.PLAN_TEACHING
        assert cr.plan_kind(stage, s, date(2026, 12, 12)) == clock.PLAN_WEEKEND
        assert cr.plan_kind(stage, s, date(2026, 12, 13)) == clock.PLAN_WEEKEND
        assert cr.plan_kind(stage, make_state(stage, "hard"), date(2026, 12, 13)) == clock.PLAN_WEEKEND
    elif diff == "hard":
        # 初高中困难档沿用既有校历：周六有课，周日下午返校。
        assert cr.plan_kind(stage, s, date(2026, 12, 12)) == clock.PLAN_TEACHING
        assert cr.plan_kind(stage, s, date(2026, 12, 13)) == clock.PLAN_WEEKEND_RETURN
    else:
        assert cr.plan_kind(stage, s, date(2026, 12, 12)) == clock.PLAN_WEEKEND
        assert cr.plan_kind(stage, s, date(2026, 12, 13)) == clock.PLAN_WEEKEND
    expected_sunday = clock.PLAN_WEEKEND_RETURN if stage != "college" and diff == "hard" else clock.PLAN_WEEKEND
    assert cr.plan_kind_for(s, date(2026, 12, 20)) == expected_sunday
    assert cr.plan_kind(stage, s, date(2026, 12, 6)) in clock.PLAN_KINDS


@pytest.mark.parametrize("stage", STAGE_NAMES)
@pytest.mark.parametrize("diff", DIFFICULTIES)
@pytest.mark.parametrize("plan", (clock.PLAN_TEACHING, clock.PLAN_WEEKEND, clock.PLAN_WEEKEND_RETURN))
def test_slots_are_tuple_of_contiguous_24h_slots_with_unique_ids(stage, diff, plan):
    slots = cr.slots_for(stage, diff, plan)
    assert isinstance(slots, tuple) and len(slots) >= 8
    assert all(isinstance(s, clock.Slot) for s in slots)
    assert len({s.id for s in slots}) == len(slots)
    assert slots[0].start == "00:00" and slots[0].start_min == 0
    assert slots[-1].end == "24:00" and slots[-1].end_min == 1440
    for a, b in zip(slots, slots[1:]):
        assert a.end == b.start and a.end_min == b.start_min, (stage, diff, plan, a, b)
    assert all(s.minutes > 0 and s.name.strip() for s in slots)
    assert sum(s.minutes for s in slots) == 1440


def test_college_is_free_from_uniform_and_evening_self_study_but_keeps_classes():
    for diff, wanted_classes in (("easy", 4), ("normal", 5), ("hard", 6)):
        slots = cr.slots_for("college", diff, clock.PLAN_TEACHING)
        ids = [s.id for s in slots]
        names = " ".join(s.name for s in slots)
        assert sum(s.kind == clock.KIND_CLASS for s in slots) == wanted_classes
        assert not any(x in ids for x in ("morning_study", "study_1", "study_2"))
        assert "晚自习" not in names and "校服" not in names
        assert any(s.id.startswith("free_night") for s in slots)
        blackout = next(s for s in slots if s.id == "sleep_late")
        assert blackout.name == "熄灯断电" and blackout.start_min == 23 * 60 + 30
        assert blackout.kind == clock.KIND_SLEEP
        assert any(s.start_min >= 17 * 60 and s.kind == clock.KIND_FREE for s in slots if s.id != "sleep_late")
    first_class = lambda diff: next(s for s in cr.slots_for("college", diff, clock.PLAN_TEACHING) if s.id == "period_1")
    assert first_class("hard").start_min == 8 * 60  # 早八真实存在
    assert first_class("normal").start_min == 8 * 60
    assert first_class("easy").start_min == 9 * 60


def test_college_weekends_have_no_classes_and_bounds_can_make_the_night_later():
    for diff in DIFFICULTIES:
        slots = cr.slots_for("college", diff, clock.PLAN_WEEKEND)
        assert not any(s.kind == clock.KIND_CLASS for s in slots)
        assert any(s.id == "lunch" for s in slots) and any(s.id == "free_night" for s in slots)
    late = cr.slots_for("college", "easy", clock.PLAN_TEACHING, bounds={"bedtime": 23 * 60 + 50})
    cut = 23 * 60 + 30
    late_cut = next(s for s in late if s.id == "sleep_late")
    assert late_cut.start_min == cut and late_cut.name == "熄灯断电"
    # 个人想熬到零点后也必须断电：边界截回 23:30，昨夜的凌晨自由段不能盖掉它。
    owl = cr.slots_for("college", "easy", clock.PLAN_TEACHING, bounds={"bedtime": 24 * 60 + 20, "awake_until": 50})
    assert len({s.id for s in owl}) == len(owl) and sum(s.minutes for s in owl) == 1440
    assert owl[0].kind == clock.KIND_SLEEP and owl[0].end_min == clock.MORNING_WAKE_BASE
    blackout = next(s for s in owl if s.id == "sleep_late")
    assert blackout.kind == clock.KIND_SLEEP and blackout.start_min == cut
    assert any(s.kind == clock.KIND_FREE and s.start_min >= 21 * 60 for s in owl if s.id.startswith("free_night"))


def test_junior_has_real_breakfast_and_earlier_evening_than_seniorish_pressure():
    easy = cr.slots_for("junior", "easy", clock.PLAN_TEACHING)
    normal = cr.slots_for("junior", "normal", clock.PLAN_TEACHING)
    hard = cr.slots_for("junior", "hard", clock.PLAN_TEACHING)
    for slots in (easy, normal, hard):
        ids = [s.id for s in slots]
        assert "breakfast" in ids and ("commute_home" in ids or "dorm" in ids)
        assert sum(s.kind == clock.KIND_CLASS for s in slots) == (6 if slots is easy else 7)
    assert "activity" in [s.id for s in easy] and not any(s.id.startswith("study_") for s in easy)
    assert "study_1" in [s.id for s in normal] and "study_2" not in [s.id for s in normal]
    assert "study_1" in [s.id for s in hard] and "study_2" in [s.id for s in hard]
    end_of_classes = lambda slots: max(s.end_min for s in slots if s.kind == clock.KIND_CLASS)
    assert end_of_classes(easy) < end_of_classes(normal)
    assert end_of_classes(easy) < end_of_classes(hard)
    # 低年级低压档走读：放学后有真实的家庭晚间，而不是住校到深夜。
    assert easy[-1].name == "睡眠" and easy[-1].start_min >= 22 * 60
    assert any(s.id == "free_evening" for s in easy) and any(s.id == "free_evening2" for s in easy)


# -------------------------------------------------------------- generate

@pytest.mark.parametrize("stage", CAMPUS_STAGES)
@pytest.mark.parametrize("diff", DIFFICULTIES)
def test_full_weekday_is_varied_chinese_life_events_without_pressure_spike(stage, diff):
    s = make_state(stage, diff)
    pairs = day_events(s, stage, diff)
    texts = [ev.text for _, ev in pairs]
    assert len(texts) >= 18 and len(set(texts)) == len(texts)
    for slot, ev in pairs:
        assert isinstance(ev, LifeEvent)
        assert ev.slot == slot.id and len(ev.at) >= 19 and ev.at.startswith(MONDAY)
        assert ev.kind in {"生活", "人际", "身体", "课堂", "学业"}
        assert isinstance(ev.text, str) and len(ev.text) >= 12 and CJK.search(ev.text)
        assert "{" not in ev.text and "}" not in ev.text
        assert ev.meta["campus"]["slot_id"] == slot.id
        assert ev.meta["campus"]["stage"] == stage
        assert ev.meta["campus"]["category"] and ev.meta["campus"]["place"]
        assert ev.meta["narrative"]["cue"] == ev.text
        assert ev.meta["narrative"]["scene"] == ev.meta["campus"]["category"]
        assert "校园" in ev.tags and any(t in ev.tags for t in ("初中", "大学"))
        assert -1.0 <= ev.valence <= 1.0 and 0 < ev.weight <= 1.0
    # 每个不是整夜睡眠的时段都有具体生活，不是空白占位。
    assert {slot.id for slot, _ in pairs} == {slot.id for slot in cr.slots_for(stage, diff, clock.PLAN_TEACHING) if slot.kind != clock.KIND_SLEEP or (stage == "college" and slot.id == "sleep_late")}
    # 课堂为正，其余休息/吃饭/兴趣都为负；压力从 easy 到 hard 单调增加。
    class_stress = sum(ev.meta.get("stress", 0) for _, ev in pairs if ev.meta["campus"]["category"] == "class")
    assert (class_stress < 0) if diff == "easy" else (class_stress > 0)
    total = sum(ev.meta.get("stress", 0) for _, ev in pairs)
    if diff == "easy":
        assert all(ev.meta.get("stress", 0) <= 0 for _, ev in pairs)
    else:
        assert total > -0.30


def test_low_pressure_is_clearly_gentler_than_normal_and_hard_for_all_campus_stages():
    for stage in CAMPUS_STAGES:
        totals = {}
        academic = {}
        class_count = {}
        for diff in DIFFICULTIES:
            pairs = day_events(make_state(stage, diff), stage, diff)
            totals[diff] = sum(ev.meta.get("stress", 0) for _, ev in pairs)
            academic[diff] = sum(ev.meta.get("stress", 0) for _, ev in pairs if ev.meta["campus"]["category"] in ("class", "study"))
            class_count[diff] = sum(ev.meta["campus"]["category"] == "class" for _, ev in pairs)
        assert totals["easy"] < -0.2
        assert totals["easy"] < totals["normal"] < totals["hard"]
        assert academic["easy"] < 0 < academic["normal"] < academic["hard"]
        assert class_count["easy"] < class_count["normal"] <= class_count["hard"]


@pytest.mark.parametrize("diff", DIFFICULTIES)
def test_college_easy_evening_dorm_and_blackout_have_zero_study_pressure(diff):
    s = make_state("college", diff)
    pairs = day_events(s, "college", diff)
    checked = 0
    for slot, ev in pairs:
        is_night = slot.start_min >= 18 * 60 + 30 or slot.id.startswith("free_night") or slot.id in ("dorm", "wash", "before_sleep", "sleep_late")
        if not is_night:
            continue
        if diff == "easy" or (diff == "normal" and date(2026, 12, 7).weekday() >= 5):
            assert ev.meta.get("stress", 0) <= 0, slot.id
        if diff == "easy" and ev.meta["campus"]["category"] in ("free", "library", "blackout", "night", "dorm"):
            assert not EVENING_PRESSURE.search(ev.text), (slot.id, ev.text)
            checked += 1
        if diff == "easy" and slot.id in ("free_night", "free_night_2", "free_night_3", "dorm", "wash", "sleep_late", "library_evening"):
            cat = ev.meta["campus"]["category"]
            assert ev.meta.get("stress", 0) <= 0 and cat not in ("class", "study")
    if diff == "easy":
        assert checked >= 5


def test_college_friday_evening_and_weekends_use_relaxed_life_pools():
    friday = make_state("college", "normal", FRIDAY)
    fri_pairs = day_events(friday, "college", "normal")
    evening_ids = ("free_evening", "free_night", "free_night_2", "dorm", "wash", "sleep_late")
    found = 0
    for slot, ev in fri_pairs:
        if slot.id in evening_ids and ev.meta["campus"]["category"] in ("free", "blackout", "night") and slot.id != "library_evening":
            assert ev.meta.get("stress", 0) <= 0
            assert not EVENING_PRESSURE.search(ev.text), (slot.id, ev.text)
            found += 1
    assert found >= 4
    weekend_texts = []
    for diff in DIFFICULTIES:
        s = make_state("college", diff, SATURDAY)
        pairs = day_events(s, "college", diff, clock.PLAN_WEEKEND)
        assert pairs and all(ev.meta["campus"]["category"] not in ("class", "study") for _, ev in pairs)
        assert all(ev.meta["campus"]["place"] != "教室/实验室/球场" for _, ev in pairs)
        assert all(ev.slot == slot.id and ev.text for slot, ev in pairs)
        weekend_texts.extend(ev.text for _, ev in pairs)
        if diff == "easy":
            assert all(ev.meta.get("stress", 0) <= 0 for _, ev in pairs)
            assert all(not EVENING_PRESSURE.search(ev.text) for slot, ev in pairs if ev.meta["campus"]["category"] in ("free", "blackout", "library", "night"))
    assert any("周末" in t or "自然醒" in t or "睡到" in t or "没课" in t or "不用早起" in t for t in weekend_texts)


@pytest.mark.parametrize("diff", DIFFICULTIES)
def test_junior_life_covers_canteen_walk_home_friends_interests_and_moderate_class(diff):
    s = make_state("junior", diff)
    pairs = day_events(s, "junior", diff)
    by_id = {slot.id: ev for slot, ev in pairs}
    # 走读生有钱时午饭/晚饭可以去校门口小店；住校生才三餐都在食堂。
    meal_venues = {(((ev.meta or {}).get("canteen") or {}).get("venue") or ev.meta.get("venue")) for slot, ev in pairs if slot.kind == "meal"}
    if diff == "hard":
        assert "食堂" in meal_venues and "校外小店" not in meal_venues
    else:
        assert meal_venues & {"食堂", "校外小店"}, meal_venues
        assert any("校外" in ev.text or "食堂" in ev.text for slot, ev in pairs if slot.kind == "meal")
    assert "commute_home" in by_id or "dorm" in by_id
    if diff == "easy":
        assert by_id["commute_home"].meta["campus"]["place"] == "回家路上"
        assert by_id["activity"].meta["campus"]["category"] == "interest"
        assert by_id["activity"].meta["stress"] < 0 and ({"社团", "兴趣小组"} & set(by_id["activity"].tags))
        assert any(h in by_id["activity"].text for h in ("画画", "吉他", "篮球", "机器人", "手工", "跑步", "唱歌", "羽毛球", "兴趣", "练"))
        assert by_id["free_evening"].meta["campus"]["place"] == "家里"
        assert by_id["dinner"].meta.get("at_home") is True
        # 走读晚饭在家/校外，但餐食的真实场馆由统一 meal planner 给，不伪装成校食堂。
        assert by_id["dinner"].meta.get("home") is True
    # 校园生活和损友/同学日常，不是全天高压应试独白。
    assert any(ev.kind == "人际" for _, ev in pairs)
    assert sum("青春日常" == ev.meta["campus"]["tone"] for _, ev in pairs) >= len(pairs) // 2
    joined = "\n".join(ev.text for _, ev in pairs)
    assert any(word in joined for word in ("同桌", "朋友", "同学", "室友", "搭子", "轮流", "互相"))


@pytest.mark.parametrize("stage", CAMPUS_STAGES)
def test_generate_is_deterministic_readonly_and_respects_recent(stage):
    state = make_state(stage, "normal")
    state.evolution["custom_stage_extension"] = {"keep": [1, 2, 3]}
    state.meta.custom_stage_extension = {"keep": {"a": True}}
    state.recent.append({"text": "一条已有回忆", "meta": {"unknown": "保留"}})
    before_evolution = copy.deepcopy(state.evolution)
    before_meta = copy.deepcopy(vars(state.meta))
    before_needs = copy.deepcopy(vars(state.needs))
    before_recent = copy.deepcopy(state.recent)
    slots = cr.slots_for(stage, "normal", clock.PLAN_TEACHING)
    sample = [s for s in slots if s.kind in (clock.KIND_CLASS, clock.KIND_FREE, clock.KIND_MEAL)][:6]
    first = [cr.generate(state, slot) for slot in sample]
    second = [cr.generate(state, slot) for slot in sample]
    assert [[(e.text, e.meta, e.valence) for e in batch] for batch in first] == [[(e.text, e.meta, e.valence) for e in batch] for batch in second]
    assert state.evolution == before_evolution
    assert vars(state.meta) == before_meta
    assert vars(state.needs) == before_needs
    assert state.recent == before_recent
    assert state.needs.money == 800
    # recent 中已出现过的文案不会紧接着复用（引擎会写入最近事件）。
    free_slot = next(s for s in slots if s.kind == clock.KIND_FREE)
    chosen = cr.generate(state, free_slot)[0].text
    state.recent.append({"text": chosen})
    assert cr.generate(state, free_slot)[0].text != chosen


@pytest.mark.parametrize("stage", CAMPUS_STAGES)
def test_date_only_timestamp_still_produces_deterministic_iso_events(stage):
    s = make_state(stage, "easy")
    s.meta.last_tick = MONDAY
    slot = next(x for x in cr.slots_for(stage, "easy", clock.PLAN_TEACHING) if x.id == "lunch")
    a = cr.generate(s, slot)[0]
    b = cr.generate(s, slot)[0]
    assert a.at == b.at == MONDAY + "T00:00:00"
    assert a.meta == b.meta and a.text == b.text
    s.meta.last_tick = MONDAY + "T12:34:56"
    assert cr.generate(s, slot)[0].at == MONDAY + "T12:34:56"


# ----------------------------------------------------------- meals & helper

@pytest.mark.parametrize("stage", CAMPUS_STAGES)
def test_meals_come_from_planner_with_single_authoritative_charge_signal(stage):
    s = make_state(stage, "normal", money=800)
    slots = cr.slots_for(stage, "normal", clock.PLAN_TEACHING)
    meals = [sl for sl in slots if sl.kind == clock.KIND_MEAL]
    assert len(meals) >= 2
    before_money = s.needs.money
    for slot in meals:
        ev = cr.generate(s, slot)[0]
        m = ev.meta
        expected_home = cr.meal_at_home(s, slot, stage=stage, difficulty="normal")
        assert m["at_home"] is expected_home
        assert bool(m.get("home")) is expected_home
        assert ev.kind == "身体" and m["writeback"] is True
        assert isinstance(m["menu"], str) and m["menu"] and m["venue"] in ("食堂", "家", "校外小店")
        assert m["taste"] in ("好吃", "还行", "难吃")
        assert 0.0 <= m["quality"] <= 1.0 and 0.0 <= m["food_quality"] <= 1.0
        assert isinstance(m["poor"], bool) and isinstance(m["price"], (int, float))
        assert m["price"] >= 0 and m["price"] == m["cost"] and m["price"] == round(m["price"], 2)
        assert m["money"] == -m["price"] and m["price"] <= before_money
        assert m["canteen"]["dish"] == m["menu"] and m["canteen"]["venue"] == m["venue"]
        assert m["canteen"]["price"] == m["price"] and m["canteen"]["taste"] == m["taste"]
        assert m["campus"]["category"] == "meal" and m["campus"]["place"] == m["venue"]
        assert m["narrative"]["place"] == m["venue"]
        assert m["stress"] < 0 and m["hunger"] < 0 and isinstance(m["mood"], (int, float))
        assert CJK.search(ev.text) and m["menu"] in ev.text
        if m["taste"] == "难吃":
            assert m.get("defect") and m.get("reason")
        assert s.needs.money == before_money  # 只规划，不扣钱包


def test_college_budget_changes_meals_and_rich_menu_has_variety_and_street_dishes():
    rich_seen, poor_seen = set(), set()
    rich_venues, poor_venues = set(), set()
    rich_prices, poor_prices = [], []
    for day in (MONDAY, "2026-12-08", "2026-12-09"):
        for diff in DIFFICULTIES:
            for seed in range(40):
                rich = make_state("college", diff, day, money=2000, seed=seed)
                poor = make_state("college", diff, day, money=8, seed=seed)
                slots = cr.slots_for("college", diff, clock.PLAN_TEACHING)
                for sid in ("lunch", "dinner"):
                    slot = next(x for x in slots if x.id == sid)
                    r = random.Random(seed)
                    rm = cr.generate(rich, slot, random.Random(seed))[0].meta
                    pm = cr.generate(poor, slot, random.Random(seed))[0].meta
                    rich_seen.add(rm["menu"]); poor_seen.add(pm["menu"])
                    rich_venues.add(rm["venue"]); poor_venues.add(pm["venue"])
                    rich_prices.append(rm["price"]); poor_prices.append(pm["price"])
                    assert rm["money"] == -rm["price"] and pm["money"] == -pm["price"]
                    assert pm["price"] <= 8.0 and pm["price"] > 0
                    if pm["price"] <= 8.0:
                        # 手头紧时由 planner 标记 poor；它仍可吃到正常的食堂便宜档。
                        assert pm["venue"] == "食堂"
                        assert pm["poor"] is True
    assert len(rich_seen) >= 12 and len(poor_seen) >= 2
    assert {"水煮肉片", "酸菜鱼"} <= rich_seen
    assert {"食堂", "校外小店"} <= rich_venues
    assert poor_venues == {"食堂"}
    assert sum(rich_prices) / len(rich_prices) > sum(poor_prices) / len(poor_prices) + 5
    assert len(rich_seen) > len(poor_seen)


def test_junior_walk_home_and_home_meals_are_explicit_for_low_and_normal_days():
    for diff in ("easy", "normal"):
        s = make_state("junior", diff)
        slots = {x.id: x for x in cr.slots_for("junior", diff, clock.PLAN_TEACHING)}
        assert cr.meal_at_home(s, slots["breakfast"], stage="junior", difficulty=diff) is True
        assert cr.meal_at_home(s, slots["lunch"], stage="junior", difficulty=diff) is False
        expected_dinner = diff == "easy"
        assert cr.meal_at_home(s, slots["dinner"], stage="junior", difficulty=diff) is expected_dinner
        breakfast = cr.generate(s, slots["breakfast"])[0]
        lunch = cr.generate(s, slots["lunch"])[0]
        dinner = cr.generate(s, slots["dinner"])[0]
        assert breakfast.meta["at_home"] is True and breakfast.meta.get("home") is True
        assert lunch.meta["at_home"] is False and not lunch.meta.get("home")
        assert dinner.meta["at_home"] is expected_dinner and bool(dinner.meta.get("home")) is expected_dinner
        if diff == "normal":
            assert "commute_home" in slots and "home_evening" in slots
    # 即使上游 world 对初中餐食传制度性 in_school=True，也不再误把走读早餐/晚饭当作在校。
    s = make_state("junior", "easy")
    slots = {x.id: x for x in cr.slots_for("junior", "easy", clock.PLAN_TEACHING)}
    breakfast = cr.generate(s, slots["breakfast"], in_school=True)[0]
    lunch = cr.generate(s, slots["lunch"], in_school=False)[0]
    assert breakfast.meta["at_home"] is True and breakfast.meta.get("home") is True
    assert lunch.meta["at_home"] is False and lunch.meta.get("home") is None


def test_meal_at_home_handles_junior_hard_return_college_nights_and_bounds():
    hard_mon = make_state("junior", "hard", MONDAY)
    for slot in cr.slots_for_day(hard_mon, MONDAY):
        if slot.kind == clock.KIND_MEAL:
            assert cr.meal_at_home(hard_mon, slot) is False
    hard_sun = make_state("junior", "hard", SUNDAY)
    sun_slots = {x.id: x for x in cr.slots_for_day(hard_sun, SUNDAY)}
    assert cr.meal_at_home(hard_sun, sun_slots["breakfast"]) is True
    assert cr.meal_at_home(hard_sun, sun_slots["lunch"]) is True
    assert cr.meal_at_home(hard_sun, sun_slots["dinner"]) is False  # 周日返校后吃学校晚饭
    c = make_state("college", "easy", MONDAY)
    slots = {x.id: x for x in cr.slots_for("college", "easy", clock.PLAN_TEACHING)}
    assert cr.meal_at_home(c, slots["lunch"], stage="college", difficulty="easy") is False
    assert cr.meal_at_home(c, slots["dinner"], stage="college", difficulty="easy") is False
    assert len([sid for sid in slots if sid.startswith("free_night")]) >= 1
    assert cr.meal_at_home(c, slots["free_evening"], stage="college", difficulty="easy") is False
    assert cr.meal_at_home(c, slots["sleep_late"], stage="college", difficulty="easy") is True
    cw = make_state("college", "hard", SATURDAY)
    for sid in ("breakfast", "lunch", "dinner"):
        slot = next(x for x in cr.slots_for("college", "hard", clock.PLAN_WEEKEND) if x.id == sid)
        assert cr.meal_at_home(cw, slot, stage="college", difficulty="hard") is True
    # 夜宵/后半夜是自由觅食时间；把 bedtime 提前，晚间自由段也归为宿舍夜宵。
    assert cr.meal_at_home(c, slots["free_evening"], stage="college", difficulty="easy", bounds={"bedtime": 22 * 60}) is False
    assert cr.meal_at_home(c, slots["free_night"], stage="college", difficulty="easy", bounds={"bedtime": 21 * 60}) is True
    assert cr.meal_at_home(c, slots["lunch"], stage="college", difficulty="hard", bounds={"bedtime": 21 * 60}) is False
    # 断电后若增设夜宵槽，无论校内/校外口径都按宿舍自由觅食处理；白天同种餐槽仍在校。
    night_snack = clock.Slot("midnight_snack", "断电后夜宵", "23:40", "23:55", clock.KIND_MEAL, 99)
    daytime_snack = clock.Slot("daytime_snack", "课间加餐", "15:40", "15:55", clock.KIND_MEAL, 99)
    assert cr.meal_at_home(c, night_snack, stage="college", difficulty="easy") is True
    assert cr.meal_at_home(c, daytime_snack, stage="college", difficulty="easy") is False
    assert cr.meal_at_home(c, None) is False
