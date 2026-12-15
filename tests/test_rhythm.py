# -*- coding: utf-8 -*-
"""作息与「在家的那一天」：周末不是学校作息、睡觉时间由她定、自由时间有事发生。

这一组测试锁的是**上一轮被抱怨的三件事**：
1. 周末按上学节奏走 —— 现在周末是「在家的一天」，没有课、没有午休制度；
2. 晚上睡太早、改不了 —— 现在每晚由模型决定入睡时间，配置里有基线；
3. 空闲时间只会空闲 —— 自由时间会产出具体的小事，并且交给叙事层展开。
"""
from __future__ import annotations

import asyncio
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import clock, rhythm  # noqa: E402
from core.engine import Engine  # noqa: E402
from core.models import WorldState  # noqa: E402
from core.world import SimWorld  # noqa: E402
from sim import home_life  # noqa: E402

SEMESTER_START = "2026-09-07"       # 周一


def new_state(difficulty: str = "normal", seed: int = 20261212) -> WorldState:
    st = WorldState()
    st.meta.seed = seed
    st.meta.difficulty = difficulty
    st.career.semester_start = SEMESTER_START
    st.career.day_no = 1
    st.career.week_no = 1
    st.meta.last_tick = "2026-12-11T23:00:00"      # 周五晚
    return st


# ---------------------------------------------------------------- 在家的那一天

@pytest.mark.parametrize("difficulty", ["easy", "normal", "hard"])
def test_home_day_has_no_school_slots(difficulty):
    """周末表里没有正课、没有自习、没有「午休制度」，但吃饭睡觉都在。"""
    slots = clock.slots_for_kind(clock.PLAN_WEEKEND, difficulty)
    assert clock.validate_kind(clock.PLAN_WEEKEND, difficulty) == []
    kinds = {s.kind for s in slots}
    assert clock.KIND_CLASS not in kinds and clock.KIND_STUDY not in kinds
    ids = {s.id for s in slots}
    assert {"sleep", "breakfast", "lunch", "dinner", "wash"} <= ids
    assert len([s for s in slots if s.kind == clock.KIND_FREE]) >= 6
    assert all(s.minutes > 0 for s in slots)


def test_home_day_follows_bedtime_and_wake():
    """几点起、几点睡是可调的：改 bedtime，尾巴就跟着动。"""
    slots = {s.id: s for s in clock.slots_for_kind(
        clock.PLAN_WEEKEND, "normal", wake=9 * 60, bedtime=24 * 60 + 40)}
    assert slots["sleep"].end == "09:00"
    assert slots["wake"].start == "09:00"
    # 熬夜到 00:40：当天深夜是自由，第二天 00:00-00:40 也还醒着
    assert "sleep_late" not in slots
    late = clock.slots_for_kind(clock.PLAN_WEEKEND, "normal", wake=9 * 60,
                                bedtime=24 * 60 + 40, awake_until=40)
    assert late[0].id == "free_night" and late[0].end == "00:40"
    assert late[1].id == "sleep" and late[1].start == "00:40"


def test_school_night_bedtime_moves_sleep_onset():
    """上学日也能改：bedtime 提前/推后，睡眠段的起点跟着变。"""
    early = {s.id: s for s in clock.slots_for_kind(
        clock.PLAN_TEACHING, "normal", bedtime=22 * 60 + 45)}
    assert early["sleep_late"].start == "22:45"
    later = {s.id: s for s in clock.slots_for_kind(
        clock.PLAN_TEACHING, "normal", bedtime=23 * 60 + 50)}
    assert later["sleep_late"].start == "23:50"


# ---------------------------------------------------------------- 几点睡由谁定

def test_parse_hhmm_accepts_evening_and_after_midnight():
    assert rhythm.parse_hhmm("23:40") == 23 * 60 + 40
    assert rhythm.parse_hhmm("23点30") == 23 * 60 + 30
    assert rhythm.parse_hhmm("00:35") == 24 * 60 + 35
    assert rhythm.parse_hhmm("凌晨1点") == 25 * 60
    assert rhythm.parse_hhmm("今晚十一点半") is None      # 认不出就不改
    assert rhythm.parse_hhmm("06:00") is None            # 早上不是睡觉时间


def test_default_bedtime_is_not_school_early_on_weekend():
    st = new_state()
    school_night = rhythm.default_bedtime(st, date(2026, 12, 10))
    home_night = rhythm.default_bedtime(st, date(2026, 12, 12))
    assert school_night >= 22 * 60 + 30
    assert home_night > school_night          # 周末本来就该更晚
    assert home_night <= clock.BEDTIME_CEIL


def test_bedtime_decision_uses_model_answer():
    """每晚问一次模型：它说 01:20 就按 01:20 来，并记成 llm 决定。"""
    st = new_state()
    world = SimWorld(st)
    day = date(2026, 12, 12)

    async def gen(prompt, task_name=""):
        assert "几点" in prompt
        return "01:20"

    out = asyncio.run(world.ensure_bedtime(datetime(2026, 12, 12, 20, 30), gen))
    assert out["ok"] and out["bedtime"] == "01:20"
    bounds = rhythm.bounds(st, day)
    assert bounds["bedtime"] == 25 * 60 + 20          # 01:20，写在当天轴上
    assert rhythm.describe(st, day)["source"] == "llm"
    # 定过一次就不再问，避免每轮都花 token
    assert rhythm.needs_decision(st, day, datetime(2026, 12, 12, 21, 0)) is False


def test_bad_model_answer_falls_back_without_retry():
    st = new_state()
    world = SimWorld(st)
    day = date(2026, 12, 12)

    async def gen(prompt, task_name=""):
        return "睡不着，陪我说说话吧"

    out = asyncio.run(world.ensure_bedtime(datetime(2026, 12, 12, 20, 30), gen))
    assert out["ok"] is False
    assert rhythm.describe(st, day)["source"] == "auto"
    assert rhythm.needs_decision(st, day, datetime(2026, 12, 12, 22, 0)) is False


# ---------------------------------------------------------------- 自由时间

def test_home_life_generates_something_on_long_free_slot():
    st = new_state()
    slot = clock.slot_at_kind(clock.PLAN_WEEKEND, "normal", datetime(2026, 12, 12, 15, 0).time())
    assert slot.kind == clock.KIND_FREE
    hits = 0
    for i in range(20):
        r = __import__("random").Random(i)
        events = home_life.generate(st, slot, r, now_iso="2026-12-12T15:30:00",
                                    minutes=slot.minutes)
        hits += len(events)
        for ev in events:
            assert ev.meta.get("narrate") is True
            assert ev.weight > 0
    assert hits >= 20          # 20 个种子至少各出一条，不能「只会空闲」


def test_weekend_events_do_not_use_school_words():
    """周末整天跑一遍：不该出现食堂/宿舍/晚自习/教室这类在校说法。"""
    st = new_state()
    world = SimWorld(st)
    result = world.tick(datetime(2026, 12, 13, 12, 0))     # 周五夜 -> 周日中午
    assert result.events
    ban = ("食堂", "宿舍", "晚自习", "教室", "班主任", "值日")
    bad = [(e.slot, e.text) for e in result.events if any(w in e.text for w in ban)]
    assert not bad, bad


def test_weekend_meal_slot_has_no_canteen_event():
    """正课/自习以外，非教学日不再产出「食堂」模板事件。"""
    from core import events as events_mod

    st = new_state()
    slot = clock.slot_at_kind(clock.PLAN_WEEKEND, "normal", datetime(2026, 12, 12, 9, 0).time())
    assert slot.kind == clock.KIND_MEAL
    out = events_mod.generate(st, slot, None, __import__("random").Random(1),
                              now=datetime(2026, 12, 12, 9, 40))
    assert out == []


def test_engine_snapshot_exposes_rhythm():
    st = new_state()
    snap = Engine(st).snapshot(datetime(2026, 12, 12, 10, 0))
    assert snap["now"]["plan"] == clock.PLAN_WEEKEND
    assert snap["now"]["home"] is True
    info = snap["now"]["rhythm"]
    assert info["home"] is True and info["bedtime"]
    assert set(snap["today"]) == {"events", "timeline", "meals"}   # 数据契约不变


def test_after_school_at_home_is_not_institutional():
    """上学日的晚上，走读生已经到家：这段自由时间不该再冒出班级/课堂那一套。"""
    from random import Random

    st = new_state()
    world = SimWorld(st)
    slot = clock.slot_at_kind(clock.PLAN_TEACHING, "normal",
                              datetime(2026, 12, 10, 22, 40).time())
    assert slot.kind == clock.KIND_FREE
    for seed in range(30):
        events = world.hooks.on_slot(st, slot, [], Random(seed), day=date(2026, 12, 10))
        # 家里的自由时间：可以有同学聊天（人际），但不能有「课堂」和在校场景的词
        assert all(getattr(e, "kind", "") != "课堂" for e in events)
        assert all(not any(w in e.text for w in ("教室", "值日", "班主任", "课间", "晚自习"))
                   for e in events)


def test_free_time_gets_written_by_the_model():
    """自由时间不只是「有事发生」，还要写成她自己的话（主动生成）。"""
    from types import SimpleNamespace

    st = new_state()
    cfg = SimpleNamespace(llm=SimpleNamespace(enabled=True, rich_mode=True), rhythm=None)
    world = SimWorld(st, cfg=cfg)
    world.tick(datetime(2026, 12, 12, 17, 0))      # 周六白天，必有自由时段

    prompts = []

    async def gen(prompt, task_name=""):
        prompts.append(prompt)
        return "坐在窗台上啃了半个苹果，窗帘被风鼓起来。"

    out = asyncio.run(world.flush(generate=gen))
    assert prompts, "自由时间没有交给模型"
    assert out["life_narrated"] >= 1
    texts = [getattr(e, "text", "") for e in (world.last_tick_result.events or [])]
    assert any("苹果" in t for t in texts)
    # 其中必须有一条是「在家里」的自由时间 prompt，并且禁掉学校场景
    life_prompts = [p for p in prompts if "她在家里" in p]
    assert life_prompts and "晚自习" in life_prompts[0]


def test_life_narrative_rejects_school_words():
    from voice import life_narrative

    st = new_state()
    ev = home_life.generate(st, clock.slot_at_kind(
        clock.PLAN_WEEKEND, "normal", datetime(2026, 12, 12, 15, 0).time()),
        __import__("random").Random(3), now_iso="2026-12-12T15:30:00", minutes=90)[0]

    async def gen(prompt, task_name=""):
        return "在晚自习的教室里翻了两页书。"

    texts = asyncio.run(life_narrative.narrate([ev], st, gen, limit=1))
    assert texts == [""]                     # 编出学校剧情 → 丢弃，保留模板句


# ---------------------------------------------------------------- 追平与时段池

def test_late_night_tail_is_not_morning():
    """拖过零点的自由尾巴算「还没睡」，不能挑到「一睁眼」那种早上文案。"""
    # 熬到 00:40 才睡：00:10 落在跨过零点的那截自由尾巴里
    tail = clock.slot_at_kind(clock.PLAN_WEEKEND, "normal",
                              datetime(2026, 12, 13, 0, 10).time(),
                              wake=9 * 60, bedtime=24 * 60 + 40, awake_until=40)
    assert tail.kind == clock.KIND_FREE
    assert home_life._period_of(tail) == "late"


def test_night_backfill_skips_settled_slots_and_keeps_slot_times():
    """离线 35 小时：只补没结过账的格子，且每件事落在自己那一格，不挤成一坨。"""
    st = new_state()
    world = SimWorld(st)
    res = world.tick(datetime(2026, 12, 13, 10, 0))
    stamps = [e.at for e in res.events]
    assert stamps, "离线一整天什么都没发生"
    # last 之前的时段早结过账，不能倒回去重放（否则同一天的课会出现两遍）
    assert all(s >= "2026-12-11T23:00:00" for s in stamps)
    # 补算时 meta.last_tick 还停在上一次打断的时刻，事件的 at 必须拨到本格结束
    assert len({s[:16] for s in stamps}) >= 3
    assert not any(any(w in e.text for w in ("教室", "晚自习", "值日", "班主任"))
                   for e in res.events)


# ---------------------------------------------------------------- 在家不许说学校的话

SCHOOL_WORDS = ("课间", "教室", "讲台", "晚自习", "上课铃", "办公室", "小卖部",
                "传达室", "值日", "早读", "下课")


def _home_relation_event(st, seed: int):
    """造一条「放学后在家」的人际事件：同一个 slot，只是人不在学校。"""
    import random

    from sim import relations

    slot = clock.slot_at_kind(clock.PLAN_WEEKEND, "normal",
                              datetime(2026, 12, 12, 21, 40).time())
    for s in range(seed, seed + 40):
        evs = relations.maybe_event(st, slot, None, random.Random(s), at_home=True)
        if evs:
            return evs[0]
    return None


def test_home_relations_use_home_wording():
    """周末在家：人际事件的句子不能带「推过来」「替我值日」「下课去小卖部」。"""
    st = new_state()
    seen = 0
    for seed in range(60):
        ev = _home_relation_event(st, seed)
        if ev is None:
            continue
        seen += 1
        assert ev.meta.get("home") is True
        assert not any(w in ev.text for w in SCHOOL_WORDS), ev.text
        # slot 要落在家里那一格，别再写死成 "relation"
        assert str(ev.slot).startswith(("free_", "lunch", "dinner", "breakfast", "wash"))
    assert seen >= 3, "抽样太少，这条测试没测到东西"


def test_home_social_renders_without_school_fillers():
    """渲染层：在家的人际事件走 mate_home 池，不串学校细节。"""
    from voice import templates

    st = new_state()
    ev = None
    for seed in range(80):
        ev = _home_relation_event(st, seed)
        if ev is not None:
            break
    assert ev is not None
    assert templates.detect_scene(ev, st) == "social_classmate_home"
    for _ in range(12):
        text = templates.render(ev, st)
        assert text, "在家的人际事件渲染成了空"
        assert not any(w in text for w in SCHOOL_WORDS), text


def test_home_polish_prompt_forbids_school_scene():
    """润色 prompt 里必须写清「她在家里」，并且拦住学校场景的词。"""
    from voice import narration

    st = new_state()
    ev = _home_relation_event(st, 3)
    assert ev is not None
    prompt = narration.build_prompt(ev, ev.text, st)
    assert "发生地点：家里" in prompt
    assert "不许写课间" in prompt
    # 模型硬要写课间 → 这句不收，退回模板
    assert narration._accept("课间跟同学聊了两句，她还欠我一支笔。", ev, ev.text,
                             set(), 0.3, 3.0) is False


def test_week_table_includes_weekend():
    """课表要写出周六周日，即使那两天一条事都没有。"""
    st = new_state()
    snap = Engine(st).snapshot(datetime(2026, 12, 12, 10, 0))
    days = snap["week"]["days"]
    assert [d["label"] for d in days] == list(
        ("周一", "周二", "周三", "周四", "周五", "周六", "周日"))
    weekend = [d for d in days if d["home"]]
    assert len(weekend) == 2
    # 周末不是空白：有自己的时段（早饭/自由/晚饭…），只是没有「第几节课」
    assert all(d["slots"] for d in weekend)
    assert all(not any(s["subject"] for s in d["slots"]) for d in weekend)


