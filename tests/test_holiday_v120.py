# -*- coding: utf-8 -*-
"""v1.2.0 假期与春节：holiday_phase、春节事件链、年夜饭口径、收心作息、假期社交与句池。"""
from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from core import calendar as cal
from core import clock, intent, rhythm
from core.models import WorldState
from core.world import SimWorld
from interfaces import life_state
from sim import home_life, meals, relations


def _run_window(stage: str = "senior", seed: int = 42, start_day: date = date(2027, 1, 23),
                days: int = 38):
    st = WorldState()
    st.meta.seed = seed
    st.meta.difficulty = "normal"
    st.meta.last_tick = datetime(start_day.year, start_day.month, start_day.day, 23, 0).isoformat()
    st.career.stage = stage
    w = SimWorld(st, seed=seed)
    evs = []
    t0 = datetime(start_day.year, start_day.month, start_day.day, 23, 0)
    for i in range(days):
        for hour in (9, 13, 18, 23):
            res = w.tick(t0 + timedelta(days=i, hours=hour - 23))
            evs.extend(res.events)
    return st, w, evs


# ---------------------------------------------------------------- 1. 校历三阶段

def test_holiday_phase_and_cny_dates():
    assert cal.lunar_new_year(2027) == date(2027, 2, 6)
    assert cal.lunar_new_year(2026) == date(2026, 2, 17)
    assert cal.lunar_new_year(2050) is None  # 表外不硬猜

    assert cal.cny_offset(date(2027, 2, 5)) == -1   # 除夕
    assert cal.cny_offset(date(2027, 2, 6)) == 0    # 初一
    assert cal.cny_offset(date(2027, 2, 10)) == 4   # 初五
    assert cal.cny_offset(date(2027, 2, 11)) == 5   # 初六

    assert cal.holiday_phase(date(2027, 1, 25)) == cal.HOLIDAY_REST
    assert cal.holiday_phase(date(2027, 2, 4)) == cal.HOLIDAY_REST
    assert cal.holiday_phase(date(2027, 2, 5)) == cal.HOLIDAY_CNY
    assert cal.holiday_phase(date(2027, 2, 10)) == cal.HOLIDAY_CNY
    assert cal.holiday_phase(date(2027, 2, 11)) == cal.HOLIDAY_WINDDOWN
    assert cal.holiday_phase(date(2027, 2, 28)) == cal.HOLIDAY_WINDDOWN
    # 普通周末、小长假不是长假三阶段
    assert cal.holiday_phase(date(2027, 5, 2)) is None
    assert cal.holiday_phase(date(2027, 12, 5)) is None
    # 暑假最后十天收心、无 cny 阶段
    assert cal.holiday_phase(date(2027, 7, 15)) == cal.HOLIDAY_REST
    assert cal.holiday_phase(date(2027, 8, 22)) == cal.HOLIDAY_WINDDOWN


# ---------------------------------------------------------------- 2. 春节链与大学降级

def test_cny_chain_senior_full_timed_and_once():
    st, w, evs = _run_window("senior")
    assert w.hooks.errors == []
    chain = [e for e in evs if (e.meta or {}).get("holiday_cny")]
    keys = [e.meta["holiday_cny"] for e in chain]
    assert keys == [
        "sweep", "shopping", "couplets", "shou_sui", "bai_nian",
        "day2", "relatives", "shouxin",
    ]
    assert len(keys) == len(set(keys))  # 每天每节点只发一次
    for e in chain:
        h = int(e.at[11:13])
        assert 8 <= h <= 21, (e.meta["holiday_cny"], e.at)
        assert e.meta["home"] is True
        assert e.meta["narrate"] is False
        # 压岁钱不放进会被 0.4 缩放的 meta["money"]，而是记 hongbao 并直接入钱包
        assert "money" not in e.meta

    hb = [e for e in chain if e.meta["holiday_cny"] == "bai_nian"]
    assert len(hb) == 1
    amount = hb[0].meta["hongbao"]
    assert 200 <= amount <= 600 and amount % 50 == 0
    assert str(amount) in hb[0].text


def test_cny_chain_college_downgraded():
    st, w, evs = _run_window("college")
    assert w.hooks.errors == []
    chain = [e for e in evs if (e.meta or {}).get("holiday_cny")]
    keys = [e.meta["holiday_cny"] for e in chain]
    assert "sweep" in keys and "bai_nian" in keys and "shouxin" in keys
    assert "relatives" not in keys  # 大学不排初三亲戚盘问
    day2 = [e for e in chain if e.meta["holiday_cny"] == "day2"][0]
    assert "走亲戚" not in day2.tags
    assert not any("期末考了多少" in e.text for e in chain)


def test_cny_full_window_determinism_and_replay_json():
    st1, w1, evs1 = _run_window("senior", seed=77)
    st2, w2, evs2 = _run_window("senior", seed=77)
    assert w1.hooks.errors == [] and w2.hooks.errors == []
    j1 = json.dumps(st1.to_dict(), sort_keys=True, ensure_ascii=False)
    j2 = json.dumps(st2.to_dict(), sort_keys=True, ensure_ascii=False)
    assert j1 == j2
    assert [(e.at, e.text, e.kind) for e in evs1] == [(e.at, e.text, e.kind) for e in evs2]


# ---------------------------------------------------------------- 3. 年夜饭三处一致

def test_cny_feast_plan_event_and_summary_match():
    d = date(2027, 2, 5)  # 除夕
    slot = SimpleNamespace(id="dinner", name="晚饭", kind=clock.KIND_MEAL,
                           start_min=18 * 60 + 30, end_min=19 * 60 + 20, minutes=50)
    st = WorldState()
    st.meta.seed = 42
    st.meta.difficulty = "normal"
    st.career.stage = "senior"
    st.meta.last_tick = d.isoformat() + "T18:30:00"

    plan_a = meals.plan_meal(st, slot, random.Random(1), at_home=True)
    plan_b = meals.plan_meal(st, slot, random.Random(999), at_home=True)
    assert plan_a["cny_feast"] is True
    assert plan_a["price"] == 0.0  # 家里年夜饭不收零花钱
    assert plan_a["name"] == plan_b["name"]  # 同种子同菜，不受外部随机流影响

    st.needs.money = 500.0
    desc = life_state._describe(st, d, slot, "weekend", "normal")
    assert "吃晚餐" in desc["summary"]  # 身体按「晚餐」关键词认餐段
    assert plan_a["name"] in desc["summary"]  # 同一桌具体菜名
    assert desc["location"] == "家" and desc["indoor"] is True

    # 非除夕晚餐保持平常餐
    other_day = date(2027, 2, 4)
    st.meta.last_tick = other_day.isoformat() + "T18:30:00"
    normal_plan = meals.plan_meal(st, slot, random.Random(1), at_home=True)
    assert not normal_plan.get("cny_feast")


# ---------------------------------------------------------------- 4. 假期作息与收心

def test_rhythm_rest_sleep_debt_repayment():
    def make(debt: float):
        st = WorldState()
        st.meta.seed = 5
        st.career.stage = "senior"
        st.needs.sleep_debt = debt
        st.evolution["rhythm"] = {date(2027, 1, 26).isoformat(): {"bedtime": 24 * 60 + 40}}
        return st
    d = date(2027, 1, 27)
    low = rhythm.default_wake(make(0.0), d)
    high = rhythm.default_wake(make(0.9), d)
    assert high > low + 30  # 欠睡债明显睡更久（睡到自然醒）


def test_rhythm_winddown_pulls_toward_school_curve():
    st = WorldState()
    st.meta.seed = 11
    st.career.stage = "senior"
    st.needs.sleep_debt = 0.3
    # 从假期中段开始连续推演入睡/起床账
    start = date(2027, 2, 10)
    wakes = []
    bedtimes = []
    for offset in range(19):  # 2/10 ~ 2/28
        d = start + timedelta(days=offset)
        b = rhythm.default_bedtime(st, d)
        prev = (d - timedelta(days=1)).isoformat()
        st.evolution.setdefault("rhythm", {})[prev] = {"bedtime": b}
        w = rhythm.default_wake(st, d)
        wakes.append((d, w))
        bedtimes.append((d, b))

    last_d, last_w = wakes[-1]
    assert last_d == date(2027, 2, 28)  # 开学前最后一晚
    assert abs(last_w - clock.MORNING_WAKE_BASE) <= 20  # 对齐上学 06:50 口径
    assert bedtimes[-1][1] <= 23 * 60 + 40               # 入睡也压回 23:30 附近
    assert wakes[0][1] > last_w + 60                      # 收心前能睡懒觉，开学前已拉回


def test_rhythm_college_holiday_keeps_curfew():
    st = WorldState()
    st.meta.seed = 9
    st.career.stage = "college"
    st.needs.fatigue = 0.4
    st.needs.sleep_debt = 0.5
    d = date(2027, 1, 25)
    for i in range(35):
        cur = d + timedelta(days=i)
        b = rhythm.default_bedtime(st, cur)
        assert b <= 23 * 60 + 30  # 大学假期 23:30 断电/基线边界不破


# ---------------------------------------------------------------- 5. 假期社交与句池

def test_holiday_social_mom_present_and_peers_home_texts():
    # 大学在家朋辈 chat 用 home_texts，不串食堂/宿舍
    inter = next(i for i in relations._ALL_INTERACTIONS if i["key"] == "chat")
    npc = SimpleNamespace(role="同桌", name="小林", gender="女")
    lines = relations._dialogue_for(npc, inter, at_home=True, stage="college")
    assert tuple(inter["home_texts"]) == lines

    # 假期在家妈妈权重高于普通周末在家
    st = WorldState()
    st.meta.seed = 3
    relations.ensure_roster(st, 3)
    r = random.Random(123)
    slot = SimpleNamespace(id="free_afternoon", kind="free", start_min=14 * 60)
    mom_holiday = 0
    mom_plain = 0
    for _ in range(600):
        if relations._pick_npc(st, "free", r, at_home=True, stage="senior", holiday=True).role == "妈妈":
            mom_holiday += 1
        if relations._pick_npc(st, "free", r, at_home=True, stage="senior", holiday=False).role == "妈妈":
            mom_plain += 1
    assert mom_holiday > mom_plain


def test_holiday_sentences_pass_validate_activity():
    ctx = intent.Ctx(
        slot_id="free_afternoon", minutes=60, period="afternoon", place="家",
        home=True, day="2027-02-03", now_iso="2027-02-03T15:00:00",
        stage="senior", difficulty="normal", environment="home",
    )
    for tags, _periods, text in home_life._HOLIDAY_LINES:
        assert intent.validate_activity("rest", text, ctx) is None
        assert not any(w in text for w in intent.SCHOOL_WORDS)

    expected_new = {
        "约同学去步行街逛了一下午，试了三四件外套，最后只买了杯奶茶和一对发夹。",
        "跟闺蜜去商场晃了大半天，从一楼饰品店逛到四楼电玩城，回来腿都走酸了。",
        "喊了同学一起出去逛街，本来只打算买本笔记本，结果顺便吃了顿炸鸡才回家。",
    }
    outdoors_pool = {item.text for item in home_life.student_flavor._POOLS["senior"]["outdoors"]}
    assert expected_new.issubset(outdoors_pool)
    for t in expected_new:
        assert intent.validate_activity("outdoors", t, ctx) is None
