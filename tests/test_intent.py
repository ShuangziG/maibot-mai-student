# -*- coding: utf-8 -*-
"""启发式自由时间（core/intent）、放学后松动（clock/rhythm）、意图驱动的主动开口（voice/share）。

这一组锁的是这一版真正变的三件事：
1. 自由时间不再是一句随机文案：有硬闸门、有接续、有偏好、有平衡；
2. 走读生放学后不必然上晚自习——制度只管在校那一段；
3. 她想说话的时候会说话，而且受一串门槛约束，说不出口就沉默。
"""
from __future__ import annotations

import asyncio
import random
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import calendar as calendar_mod  # noqa: E402
from core import clock, intent, rhythm  # noqa: E402
from core.models import WorldState  # noqa: E402
from core.world import SimWorld  # noqa: E402
from sim import home_life  # noqa: E402
from voice import share  # noqa: E402

SEMESTER_START = "2026-09-07"


def new_state(difficulty: str = "normal", seed: int = 20261212) -> WorldState:
    st = WorldState()
    st.meta.seed = seed
    st.meta.difficulty = difficulty
    st.career.semester_start = SEMESTER_START
    st.career.day_no = 1
    st.career.week_no = 1
    st.meta.last_tick = "2026-12-11T23:00:00"
    return st


def ctx(**over) -> intent.Ctx:
    base = dict(slot_id="free_afternoon", minutes=90, period=intent.PERIOD_AFTERNOON,
                place="家", home=True, day="2026-12-12", now_iso="2026-12-12T15:30:00")
    base.update(over)
    return intent.Ctx(**base)


# ---------------------------------------------------------------- 硬闸门

def test_hungry_enough_forces_food():
    st = new_state()
    st.needs.hunger = 0.9
    tag, why = intent.hard_gate(st, ctx())
    assert tag == "snack" and "饿" in why


def test_exhausted_forces_rest():
    st = new_state()
    st.needs.fatigue = 0.9
    tag, why = intent.hard_gate(st, ctx())
    assert tag == "rest" and "累" in why


def test_stress_blocks_study_but_not_rest():
    st = new_state()
    st.needs.stress = 0.9
    tag, _ = intent.hard_gate(st, ctx())
    assert tag == "rest"
    assert "study" not in {a.tag for a, *_ in intent.candidates(st, ctx(minutes=120))}


def test_too_short_slot_only_allows_short_activities():
    st = new_state()
    ranked = intent.candidates(st, ctx(minutes=20))
    assert ranked, "再短也该有事可做"
    assert all(a.min_minutes <= 20 for a, *_ in ranked)


# ---------------------------------------------------------------- 接续

def _find_seed_for(state: WorldState, want: str, tries: int = 60) -> int:
    for seed in range(tries):
        if intent.decide(state, ctx(), random.Random(seed)).tag == want:
            return seed
    return -1


def test_unfinished_thread_is_picked_up_again():
    """昨天没弄完的事，今天会接着弄——这就是「为什么是它」。"""
    st = new_state()
    st.self_state.interests["拼模型"] = 0.9
    first_seed = _find_seed_for(st, "hobby")
    assert first_seed >= 0, "兴趣这么强，没有一次抽到 hobby 就说明打分坏了"
    decision = intent.decide(st, ctx(), random.Random(first_seed))
    assert decision.thread_id and decision.title == "那个没拼完的模型"
    intent.settle(st, decision, ctx(), random.Random(first_seed))

    resumed = 0
    for seed in range(30):
        again = intent.decide(st, ctx(day="2026-12-13"), random.Random(seed))
        if again.thread_id == decision.thread_id:
            resumed += 1
    assert resumed >= 10, "已有进度过半的念头，却很少接着做：%d/30" % resumed
    rows = [r for r in intent.threads(st) if r["id"] == decision.thread_id]
    assert rows and rows[0]["segments"] == 1 and rows[0]["progress"] > 0


def test_interrupted_thread_says_so():
    """时间不够的时候，那件事会被记成「被打断」，下次就有个理由接着做。"""
    st = new_state()
    st.self_state.interests["拼模型"] = 0.9
    short = ctx(minutes=45)
    picked = None
    for seed in range(80):
        decision = intent.decide(st, short, random.Random(seed))
        if decision.tag == "hobby":
            picked = decision
            break
    assert picked is not None, "45 分钟的时段里一次都没抽到 hobby"
    assert picked.interrupted is True and picked.completed is False
    intent.settle(st, picked, short, random.Random(1))
    row = intent.threads(st)[0]
    assert row["interrupted"] is True
    assert "被打断" in intent.view(st, "2026-12-12")["thread"]["why"]


def test_thread_completes_and_leaves_the_ledger():
    st = new_state()
    decision = intent.Decision(tag="hobby", label="弄自己的爱好", title="那个没拼完的模型",
                               thread_id="hobby-x", progress=1.0, completed=True)
    intent.settle(st, decision, ctx(), random.Random(1))
    assert all(r["status"] != "done" for r in intent.threads(st))
    assert intent.threads(st) == []


# ---------------------------------------------------------------- 偏好与平衡

def test_disliked_activity_drops_out_of_candidates():
    st = new_state()
    intent._save_pref(st, "scroll", 0.1)
    tags = {a.tag for a, *_ in intent.candidates(st, ctx())}
    assert "scroll" not in tags


def test_preference_is_a_sliding_average():
    st = new_state()
    before = intent.pref(st, "hobby")
    decision = intent.Decision(tag="hobby", label="弄自己的爱好", valence=0.36,
                               title="那个没拼完的模型", thread_id="hobby-x", progress=0.4)
    intent.settle(st, decision, ctx(), random.Random(1))
    after = intent.pref(st, "hobby")
    assert after != before
    assert 0.0 <= after <= 1.0


def test_balance_penalises_repeating_the_same_thing():
    st = new_state()
    fresh = {a.tag: score for a, score, _why, _t in intent.candidates(st, ctx())}
    for _ in range(3):
        intent.settle(st, intent.Decision(tag="scroll", label="刷手机"),
                      ctx(minutes=90), random.Random(1))
    tired = {a.tag: score for a, score, _why, _t in intent.candidates(st, ctx())}
    assert tired["scroll"] < fresh["scroll"] - 0.3
    assert intent.balance(st, "2026-12-12")["minutes"]["scroll"] == 270


# ---------------------------------------------------------------- 硬校验

def test_validate_rejects_school_scene_at_home():
    assert intent.validate_activity("rest", "在教室里发了会儿呆", ctx()) is not None
    assert intent.validate_activity("rest", "在沙发上歪着", ctx()) is None


def test_validate_rejects_wrong_period_and_short_slot():
    assert intent.validate_activity("outdoors", "下楼走了两圈", ctx(period=intent.PERIOD_LATE))
    assert intent.validate_activity("hobby", "接着拼模型", ctx(minutes=10)) is not None
    assert intent.validate_activity("hobby", "", ctx()) is not None


# ---------------------------------------------------------------- 自由时间永远有事做

def test_every_free_slot_produces_something():
    st = new_state()
    slot = clock.slot_at_kind(clock.PLAN_WEEKEND, "normal", datetime(2026, 12, 12, 15, 0).time())
    for seed in range(25):
        events = home_life.generate(st, slot, random.Random(seed),
                                    now_iso="2026-12-12T15:30:00", minutes=slot.minutes)
        assert events, "种子 %d 一个自由时段什么都没发生" % seed
        ev = events[0]
        assert ev.meta["narrate"] is True and ev.weight > 0
        assert ev.meta["intent"] is True and ev.meta["intent_tag"]


def test_generated_text_never_uses_school_words_at_home():
    st = new_state()
    slot = clock.slot_at_kind(clock.PLAN_WEEKEND, "normal", datetime(2026, 12, 12, 15, 0).time())
    for seed in range(40):
        for ev in home_life.generate(st, slot, random.Random(seed),
                                     now_iso="2026-12-12T15:30:00", minutes=slot.minutes):
            assert not any(word in ev.text for word in intent.SCHOOL_WORDS), ev.text


def test_wishes_are_made_once_per_day():
    st = new_state()
    st.needs.mood = 0.3
    rows = intent.ensure_wishes(st, "2026-12-12", random.Random(1))
    assert len(rows) == 1
    assert rows[0]["tag"] == "social" and rows[0]["origin"] == "needs"
    assert rows[0]["status"] == "todo"
    again = intent.ensure_wishes(st, "2026-12-12", random.Random(9))
    assert again == rows


def test_neutral_mood_creates_no_default_wishes_or_wish_impulses():
    st = new_state()
    assert not intent.social_wanted(st)
    assert intent.ensure_wishes(st, "2026-12-12", random.Random(1)) == []
    assert st.evolution["intent"]["wishes"] == []
    impulses = share.candidates(st, [], threshold=0.5)
    assert not any(imp.kind == "wish" for imp in impulses)
    assert not any("找人说说话" in imp.fact for imp in impulses)


def test_legacy_seeded_wishes_are_filtered_out_and_cleaned_on_refresh():
    st = new_state()
    st.evolution["intent"] = {"wishes": [
        {"id": "wish-2026-12-12-social", "day": "2026-12-12", "tag": "social",
         "text": "找人说说话", "status": "todo", "note": "想到了"},
        {"id": "wish-2026-12-12-chores", "day": "2026-12-12", "tag": "chores",
         "text": "顺手把屋里收拾一下", "status": "dragging", "note": "昨天就说了，今天还是没动"},
    ]}
    assert intent.wishes(st) == []
    assert not [imp for imp in share.candidates(st, [], threshold=0.5) if imp.kind == "wish"]
    assert intent.complete_social_wish(st, date(2026, 12, 12)) is None
    assert intent.ensure_wishes(st, date(2026, 12, 12), random.Random(1)) == []
    assert st.evolution["intent"]["wishes"] == []


def test_low_mood_wish_is_real_and_disappears_when_mood_recovers():
    st = new_state()
    st.needs.mood = 0.3
    rows = intent.ensure_wishes(st, "2026-12-12", random.Random(1))
    assert len(rows) == 1 and rows[0]["tag"] == "social"
    assert rows[0]["text"] == "找人说说话" and rows[0]["origin"] == "needs"
    assert not any(row["tag"] == "chores" for row in rows)
    wish = [imp for imp in share.candidates(st, [], threshold=0.5) if imp.kind == "wish"]
    assert len(wish) == 1 and wish[0].fact == "今天想：找人说说话"

    st.needs.mood = 0.8
    assert intent.ensure_wishes(st, "2026-12-12", random.Random(9)) == []
    assert st.evolution["intent"]["wishes"] == []
    assert not [imp for imp in share.candidates(st, [], threshold=0.5) if imp.kind == "wish"]


def test_doing_social_activity_or_confirming_it_closes_a_dragging_wish():
    st = new_state()
    st.needs.mood = 0.3
    assert intent.ensure_wishes(st, "2026-12-12", random.Random(1))[0]["status"] == "todo"
    # 社交念头按当天心情重生成（不再把昨晚的「正在做/拖着」机械拖过来），心情仍低则今天仍是 todo
    dragged = intent.ensure_wishes(st, "2026-12-13", random.Random(1))
    assert len(dragged) == 1 and dragged[0]["status"] == "todo" and dragged[0]["origin"] == "needs"
    ctx_day = ctx(day="2026-12-13", now_iso="2026-12-13T15:30:00")
    intent.settle(st, intent.Decision(tag="social", label="找人说话", action="聊了一会儿"),
                  ctx_day, random.Random(1))
    done = intent.wishes(st)
    assert len(done) == 1 and done[0]["status"] == "done" and done[0]["note"] == "做完了"
    assert not [imp for imp in share.candidates(st, [], threshold=0.5) if imp.kind == "wish"]

    st2 = new_state()
    st2.needs.mood = 0.3
    assert intent.ensure_wishes(st2, "2026-12-12", random.Random(1))[0]["status"] == "todo"
    st2.needs.mood = 0.8  # 即使心情已经恢复，确认主动聊过也应把已有念头勾掉
    closed = intent.complete_social_wish(st2, date(2026, 12, 12))
    assert closed is not None and closed["status"] == "done" and closed["note"] == "说过了"
    assert intent.wishes(st2)[0]["status"] == "done"
    assert intent.complete_social_wish(st2, date(2026, 12, 12)) is None
    assert len(intent.wishes(st2)) == 1


# ---------------------------------------------------------------- 放学后松动

def test_loose_evening_is_flat_and_has_no_evening_study():
    slots = clock.slots_for_kind(clock.PLAN_TEACHING, "normal",
                                 evening=clock.EVENING_LOOSE)
    assert slots[0].start_min == 0 and slots[-1].end_min == clock.MINUTES_PER_DAY
    for prev, cur in zip(slots, slots[1:]):
        assert prev.end_min == cur.start_min
    ids = [s.id for s in slots]
    assert len(ids) == len(set(ids))
    after = [s for s in slots if s.start_min >= clock.LOOSE_CUT_MIN]
    assert all(s.kind != clock.KIND_CLASS and s.kind != clock.KIND_STUDY for s in after)
    assert {"commute_home", "dinner", "wash"} <= set(ids)
    assert any(s.kind == clock.KIND_FREE for s in after)


def test_school_evening_is_still_the_default():
    slots = clock.slots_for_kind(clock.PLAN_TEACHING, "normal")
    ids = {s.id for s in slots}
    assert {"study_1", "study_2", "cleaning_daily"} <= ids


def test_boarding_student_is_never_loosened():
    slots = clock.slots_for_kind(clock.PLAN_TEACHING, "hard",
                                 evening=clock.EVENING_LOOSE)
    assert {"study_1", "study_2"} <= {s.id for s in slots}


def test_evening_decision_follows_her_state():
    day = date(2026, 12, 10)
    tired = new_state()
    tired.needs.fatigue = 0.9
    tired.needs.stress = 0.8
    tired.needs.focus = 0.2
    tired.needs.mood = 0.3
    assert rhythm.default_evening(tired, day) == clock.EVENING_LOOSE

    fresh = new_state()
    fresh.needs.fatigue = 0.1
    fresh.needs.stress = 0.1
    fresh.needs.focus = 0.8
    fresh.needs.mood = 0.8
    assert rhythm.default_evening(fresh, day) == clock.EVENING_SCHOOL


def test_exam_tomorrow_keeps_her_at_school(monkeypatch):
    st = new_state()
    st.needs.fatigue = 0.75
    st.needs.stress = 0.7
    st.needs.focus = 0.3
    st.needs.mood = 0.4
    day = date(2026, 12, 10)
    monkeypatch.setattr(calendar_mod, "is_exam_day", lambda d, state: True)
    assert rhythm.default_evening(st, day) == clock.EVENING_SCHOOL


def test_evening_mode_can_be_pinned_by_config():
    st = new_state()
    cfg = SimpleNamespace(rhythm=SimpleNamespace(evening_mode="loose"))
    assert rhythm.default_evening(st, date(2026, 12, 10), cfg) == clock.EVENING_LOOSE
    cfg2 = SimpleNamespace(rhythm=SimpleNamespace(evening_mode="school"))
    assert rhythm.default_evening(st, date(2026, 12, 10), cfg2) == clock.EVENING_SCHOOL


def test_evening_is_frozen_into_the_day_record():
    st = new_state()
    day = date(2026, 12, 10)
    rhythm.set_evening(st, day, clock.EVENING_LOOSE)
    st.needs.fatigue = 0.0
    assert rhythm.bounds(st, day)["evening"] == clock.EVENING_LOOSE
    assert rhythm.describe(st, day)["evening"] == clock.EVENING_LOOSE


def test_loose_evening_events_are_home_events():
    """放学回家那天，晚上那几个时段不能再冒出课堂/班级那套。"""
    st = new_state()
    rhythm.set_evening(st, date(2026, 12, 10), clock.EVENING_LOOSE)
    world = SimWorld(st)
    slots = clock.slots_for_kind(clock.PLAN_TEACHING, "normal",
                                 evening=clock.EVENING_LOOSE)
    evening = [s for s in slots if s.start_min >= clock.LOOSE_CUT_MIN]
    for seed in range(20):
        for slot in evening:
            if slot.kind in (clock.KIND_SLEEP, clock.KIND_REST):
                continue
            events = world.hooks.on_slot(st, slot, [], random.Random(seed),
                                         day=date(2026, 12, 10))
            for ev in events:
                assert getattr(ev, "kind", "") != "课堂"
                assert not any(word in ev.text for word in intent.SCHOOL_WORDS), ev.text


# ---------------------------------------------------------------- 周末也有人

def test_weekend_has_people_now():
    """以前 social_ok = not home_day，周末整天只有她一个人。"""
    # 某个固定种子不一定每次抽样都撞上同学，但周末不能整片没人。多抽几局，
    # 确认有人聊天、约着玩或线上说话，而且不靠在校课程才能触发。
    seen = []
    for seed in range(20261212, 20261232):
        st = new_state(seed=seed)
        world = SimWorld(st)
        result = world.tick(datetime(2026, 12, 13, 12, 0))
        kinds = {str(getattr(e, "kind", "")) for e in result.events}
        assert not world.hooks.errors, world.hooks.errors
        if "人际" in kinds:
            seen.append(seed)
    assert len(seen) >= 12, "二十个周末里只有 %d 个出现关系事件" % len(seen)


# ---------------------------------------------------------------- 主动开口

def voice_cfg(**over) -> SimpleNamespace:
    base = dict(proactive_enabled=True, start_hour=7, end_hour=22, daily_limit=6,
                quiet_in_class=True, min_gap_minutes=45, auto_stream=True,
                target_qq="", share_threshold=0.55)
    base.update(over)
    return SimpleNamespace(**base)


def test_gate_blocks_in_class_and_when_asleep():
    st = new_state()
    now = datetime(2026, 12, 12, 10, 30)
    assert "上课" in str(share.gate(st, voice_cfg(), now, slot_kind="class"))
    assert "睡着" in str(share.gate(st, voice_cfg(), now, slot_kind="sleep"))


def test_gate_respects_daily_quota_and_cooldown():
    st = new_state()
    now = datetime(2026, 12, 12, 19, 0)
    assert share.gate(st, voice_cfg(), now, slot_kind="free") is None
    intent.record_said(st, "今天有点累", "累得想抱怨一句", now.isoformat(), now.date())
    assert "刚说过" in str(share.gate(st, voice_cfg(), now + timedelta(minutes=5), slot_kind="free"))
    for _ in range(5):
        intent.record_said(st, "x", "y", now.isoformat(), now.date())
    assert "够多" in str(share.gate(st, voice_cfg(), now + timedelta(hours=3), slot_kind="free"))


def test_gate_is_open_late_at_night_only_when_awake():
    st = new_state()
    late = datetime(2026, 12, 12, 22, 30)
    assert share.gate(st, voice_cfg(), late, slot_kind="free") is None
    assert share.gate(st, voice_cfg(), late, slot_kind="sleep") is not None


def test_said_counter_resets_next_day():
    st = new_state()
    intent.record_said(st, "a", "b", "2026-12-12T19:00:00", date(2026, 12, 12))
    assert intent.said_today(st, date(2026, 12, 12)) == 1
    assert intent.said_today(st, date(2026, 12, 13)) == 0


def test_impulses_come_from_threads_and_state_not_only_events():
    st = new_state()
    st.needs.fatigue = 0.85
    # 线程「快弄完了」分享线已收紧到 >=0.85，这里用 0.9 验证接近收尾时会冒出冲动
    intent.settle(st, intent.Decision(tag="hobby", label="弄自己的爱好", title="那个没拼完的模型",
                                      thread_id="hobby-x", progress=0.9),
                  ctx(), random.Random(1))
    kinds = {imp.kind for imp in share.candidates(st, [], threshold=0.5)}
    assert {"thread", "state"} <= kinds


def test_decide_falls_back_to_a_plain_line_without_model():
    st = new_state()
    imp = share.Impulse("state", "累得想抱怨一句", "今天特别累，不太想动", 0.6)
    out = asyncio.run(share.decide(imp, st, None))
    assert out and "累" in out


def test_decide_honours_the_model_saying_no():
    st = new_state()
    imp = share.Impulse("state", "累得想抱怨一句", "今天特别累，不太想动", 0.6)

    async def gen(prompt, task_name=""):
        return '{"send": false, "text": ""}'

    assert asyncio.run(share.decide(imp, st, gen)) is None


def test_decide_uses_the_model_line_when_it_is_clean():
    st = new_state()
    imp = share.Impulse("thread", "自己那件事快弄完了", "「那个没拼完的模型」快弄完了", 0.8)

    async def gen(prompt, task_name=""):
        return '{"send": true, "text": "那个模型快拼完了，差最后几块"}'

    out = asyncio.run(share.decide(imp, st, gen))
    assert out == "那个模型快拼完了，差最后几块"


def test_model_line_with_school_scene_is_rejected():
    imp = share.Impulse("state", "累", "今天特别累，不太想动", 0.6)
    assert share.accept("晚自习的教室里趴着睡了一会儿", imp) is False
    assert share.accept("今天累得只想瘫着", imp) is True
    assert share.accept("今天多写了 3 页作业", imp) is False       # 编数字
    assert share.accept("抱歉我不能说", imp) is False


def test_parse_rejects_garbage():
    assert share.parse("好的") is None
    assert share.parse('{"send": "yes"}') is None
    assert share.parse('```json\n{"send": true, "text": "在吗"}\n```') == {
        "send": True, "text": "在吗"}


# ---------------------------------------------------------------- 新闻时长、进度估算与待办去重

def test_news_target_is_short_and_legacy_target_is_normalized():
    targets = [intent._target_minutes("攒了一周的新闻", random.Random(s), "看新闻") for s in range(100)]
    assert min(targets) >= 30 and max(targets) <= 50

    st = new_state()
    st.self_state.interests = {"看新闻": 0.95}
    st.evolution["intent"] = {"threads": [{
        "id": "t-news", "tag": "hobby", "title": "攒了一周的新闻", "interest": "看新闻",
        "progress": 0.41, "segments": 2, "minutes": 165, "target_minutes": 420,
        "status": "active", "last": "2026-12-12", "interrupted": False,
    }]}
    picked = None
    for seed in range(200):
        d = intent.decide(st, ctx(day="2026-12-13"), random.Random(seed))
        if d.thread_id == "t-news":
            picked, chosen_seed = d, seed
            break
    assert picked is not None, "旧的新闻线程应仍可被接续一次以收尾"
    assert picked.target_minutes == 50 and picked.completed is True
    intent.settle(st, picked, ctx(day="2026-12-13"), random.Random(chosen_seed))
    assert intent.threads(st) == []


def test_thread_wish_is_not_duplicated_by_yesterday_carryover():
    st = new_state()
    st.evolution["intent"] = {
        "threads": [{
            "id": "t-news", "tag": "hobby", "title": "攒了一周的新闻", "interest": "看新闻",
            "progress": 0.41, "segments": 2, "minutes": 165, "target_minutes": 50,
            "status": "active", "last": "2026-12-11", "interrupted": False,
        }],
        "wishes": [
            # 旧存档里没有 thread_id 的同文案愿望也要按文案去重
            {"id": "old-1", "day": "2026-12-11", "tag": "hobby",
             "text": "接着弄「攒了一周的新闻」", "status": "todo",
             "note": "还没做完", "origin": "thread"},
            # 非线程来源的拖着事项仍正常保留
            {"id": "old-2", "day": "2026-12-11", "tag": "chores",
             "text": "把书桌收一下", "status": "todo", "note": "", "origin": "other"},
        ],
    }
    rows = intent.ensure_wishes(st, "2026-12-12", random.Random(1))
    same = [r for r in rows if r["text"] == "接着弄「攒了一周的新闻」"]
    assert len(same) == 1
    assert same[0]["thread_id"] == "t-news" and same[0]["note"] == "昨天就说了，今天还是没动"
    dragged = [r for r in rows if r["status"] == "dragging"]
    assert len(dragged) == 1 and dragged[0]["text"] == "把书桌收一下"


def test_view_reports_target_minutes_and_estimated_total_segments():
    st = new_state()
    st.evolution["intent"] = {"threads": [{
        "id": "m1", "tag": "hobby", "title": "那个没拼完的模型", "interest": "拼模型",
        "progress": 0.41, "segments": 2, "minutes": 165, "target_minutes": 420,
        "status": "active", "last": "2026-12-12",
    }]}
    t = intent.view(st, "2026-12-12")["thread"]
    assert t["target_minutes"] == 420 and t["est_segments"] == 6
    # 尚未攒出段数时给出 0，由前端退回旧文案
    st.evolution["intent"]["threads"][0].update({"segments": 0, "progress": 0.0})
    assert intent.view(st, "2026-12-12")["thread"]["est_segments"] == 0
