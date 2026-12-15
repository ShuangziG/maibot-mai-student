# -*- coding: utf-8 -*-
"""sim/evolution.py 单测：兴趣漂移 / 萌芽来源与冷却 / 偏科形成与消退

跑法（工作目录 = plugin/maibot-student-life）：

    python -B -m pytest tests/test_evolution.py -q
    python -B -m pytest tests/test_evolution.py -q -s     # 附带 120 天轨迹摘要

约定：
- 不依赖 MaiBot 宿主，纯 Python 3.12+ 可跑。
- 只用 core.models 与 core.rng，不 import clock（时段表与演化无关）。
- 「引擎每天会做的事」在 _live_day 里手工模拟：给某科一次体验 -> on_experience
  -> 能力小幅漂移 -> tick_day。这样测的是演化层本身，而不是别人的事件生成器。
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.models import SUBJECTS_ALL, WorldState  # noqa: E402
from core.rng import rng_for  # noqa: E402
from sim import evolution  # noqa: E402

T0 = datetime(2026, 3, 2, 20, 0)
DAY0 = T0.date()


# ---------------------------------------------------------------- 夹具

def _new_state(seed: int = 42) -> WorldState:
    st = WorldState()
    st.meta.seed = seed
    st.meta.difficulty = "normal"
    st.meta.last_tick = T0.isoformat()
    st.vitae.ensure_all()
    return st


def _set_clock(st: WorldState, offset: int) -> date:
    """把仿真时钟推到第 offset 天；返回那天的日期。"""
    moment = T0 + timedelta(days=offset)
    st.meta.last_tick = moment.isoformat()
    st.career.day_no = offset + 1
    return moment.date()


def _tick(st: WorldState, offset: int) -> list:
    return evolution.tick_day(st, rng_for(st.meta.seed, offset, "evo"))


def _live_day(st: WorldState, offset: int, probs: dict | None = None,
              *, stress: float | None = None, mood: float | None = None,
              pos_gain: float = 0.004, neg_gain: float = 0.002) -> list:
    """模拟引擎的一天：按科目摇一次体验 -> 落账 -> 能力漂移 -> 演化日结。"""
    _set_clock(st, offset)
    if stress is not None:
        st.needs.stress = stress
    if mood is not None:
        st.needs.mood = mood
    table = probs or {}
    r = rng_for(st.meta.seed, offset, "exp")
    for subject in SUBJECTS_ALL:
        p = float(table.get(subject, 0.5))
        if r.random() < p:
            val = 0.30 + 0.40 * r.random()
            evolution.on_experience(st, subject, val, tag="")
            st.vitae.ability[subject] = min(1.0, st.vitae.ability[subject] + pos_gain * val)
        else:
            val = -(0.30 + 0.40 * r.random())
            evolution.on_experience(st, subject, val, tag="")
            st.vitae.ability[subject] = max(0.0, st.vitae.ability[subject] - neg_gain)
    return _tick(st, offset)


def _shifts(st: WorldState, kind: str | None = None) -> list:
    rows = [r for r in st.evolution.get("shifts", []) if isinstance(r, dict)]
    return [r for r in rows if kind is None or r.get("kind") == kind]


def _sane(st: WorldState) -> None:
    """兴趣永远在 [0,1]，账本永远是能 json 的 dict。"""
    for tag, value in st.self_state.interests.items():
        assert isinstance(tag, str) and tag
        assert 0.0 <= float(value) <= 1.0, "%s 越界: %r" % (tag, value)
        assert value == value, "%s 变成 NaN" % tag
    json.dumps(evolution.snapshot(st), ensure_ascii=False)


# ---------------------------------------------------------------- 1. 初始兴趣

def test_ensure_seeds_one_or_two_plausible_interests():
    st = _new_state(seed=7)
    evolution.ensure(st, 7)

    assert 1 <= len(st.self_state.interests) <= 2, "第一次只该给一两个兴趣"
    for tag, value in st.self_state.interests.items():
        assert tag in evolution.INTEREST_POOL, "%s 不在高中生兴趣池里" % tag
        assert evolution.RETIRE_AT < float(value) <= 1.0
        info = st.evolution["interest_meta"][tag]
        assert info["src"] in evolution.SOURCES
        assert isinstance(info["note"], str) and info["note"]
        assert info["born"] and info["last"]

    before = dict(st.self_state.interests)
    evolution.ensure(st, 7)
    assert st.self_state.interests == before, "ensure 必须幂等"


def test_initial_interests_depend_on_seed():
    seen = set()
    for seed in range(12):
        st = _new_state(seed=seed)
        evolution.ensure(st, seed)
        seen.add(tuple(sorted(st.self_state.interests)))
    assert len(seen) > 3, "初始兴趣必须是摇出来的，不能写死"


# ---------------------------------------------------------------- 2. 老存档宽容

def test_old_save_initializes_itself():
    st = _new_state(seed=11)
    st.evolution = {}                       # 老存档：没有任何记账
    st.self_state.interests = {}

    events = evolution.tick_day(st)         # 不传 rng 也要能跑
    assert st.evolution["seeded"] is True
    assert st.self_state.interests, "老存档第一次 tick 就该长出初始兴趣"
    assert isinstance(events, list)
    _sane(st)


def test_garbage_ledger_does_not_break_anything():
    st = _new_state(seed=12)
    st.evolution = {
        "shifts": "坏掉的一串字符",
        "subjects": 5,
        "exp": [1, 2, 3],
        "sprout_cool": "不是数字",
        "week_new": None,
        "interest_meta": 7,
        "last_day": object(),
    }
    st.self_state.interests = {"看小说": 0.5}

    evolution.tick_day(st, rng_for(12, 0, "evo"))
    evolution.tick_day(st, rng_for(12, 1, "evo"))
    assert 0.0 <= st.self_state.interests["看小说"] <= 1.0
    _sane(st)


def test_legacy_interest_without_meta_gets_source():
    st = _new_state(seed=13)
    st.self_state.interests = {"听歌": 0.55}   # 存档里有兴趣、没有 evolution
    evolution.ensure(st, 13)

    info = st.evolution["interest_meta"]["听歌"]
    assert info["src"] in evolution.SOURCES
    assert info["note"]
    assert info["last"] == DAY0.isoformat(), "补记账时 last 必须是今天，否则第一 tick 就被狠衰减"


def test_json_roundtrip_keeps_evolution_state():
    st = _new_state(seed=14)
    for offset in range(6):
        _live_day(st, offset)

    payload = json.loads(json.dumps(st.to_dict(), ensure_ascii=False))
    back = WorldState.from_dict(payload)

    assert back.evolution.get("seeded") is True
    assert back.self_state.interests == st.self_state.interests
    before = dict(back.self_state.interests), list(back.self_state.tags)
    evolution.tick_day(back, rng_for(14, "again", "evo"))    # 同一天：应当 no-op
    assert (dict(back.self_state.interests), list(back.self_state.tags)) == before


# ---------------------------------------------------------------- 3. 确定性

def _run_trace(seed: int = 99, days: int = 40):
    st = _new_state(seed=seed)
    st.vitae.ability["数学"] = 0.62
    st.vitae.ability["物理"] = 0.36
    texts: list = []
    for offset in range(days):
        for ev in _live_day(st, offset, {"数学": 0.85, "物理": 0.30},
                            stress=0.55, mood=0.45):
            texts.append([ev.at, ev.kind, ev.text, sorted(ev.tags)])
        _sane(st)
    return {
        "snapshot": evolution.snapshot(st),
        "interests": {k: round(v, 6) for k, v in st.self_state.interests.items()},
        "tags": list(st.self_state.tags),
        "shifts": _shifts(st),
        "events": texts,
    }


def test_evolution_is_deterministic():
    a = _run_trace(99, 40)
    b = _run_trace(99, 40)
    assert json.dumps(a, ensure_ascii=False, sort_keys=True) == \
        json.dumps(b, ensure_ascii=False, sort_keys=True)


def test_different_seeds_do_diverge():
    a = _run_trace(5, 40)
    b = _run_trace(6, 40)
    assert json.dumps(a["shifts"], ensure_ascii=False) != json.dumps(b["shifts"], ensure_ascii=False), \
        "不同种子应当走出不同的路，否则 rng 形同虚设"


# ---------------------------------------------------------------- 4. 数量上限与冷却

def test_interest_count_is_capped_in_30_days():
    st = _new_state(seed=21)
    for offset in range(30):
        _live_day(st, offset, {s: 0.88 for s in SUBJECTS_ALL}, stress=0.85, mood=0.20)
        assert len(st.self_state.interests) <= evolution.MAX_INTERESTS
        _sane(st)

    sprouts = _shifts(st, "sprout")
    assert len(sprouts) <= 3, "30 天不该冒出四个以上兴趣（含冷却与饱和）"

    days = [r["d"] for r in sprouts]
    gaps = [(date.fromisoformat(b) - date.fromisoformat(a)).days for a, b in zip(days, days[1:])]
    for gap in gaps:
        assert gap >= evolution.SPROUT_COOLDOWN[0], "冷却期被破：%r" % (gaps,)


def test_saturation_never_exceeds_cap():
    """满员时不萌芽；只有某个兴趣退掉了、空出位置，才可能补进来一个。"""
    st = _new_state(seed=22)
    evolution.ensure(st, 22)
    st.self_state.interests = {
        "看小说": 0.6, "听歌": 0.55, "打篮球": 0.5, "画画": 0.45, "写手账": 0.4,
    }
    assert len(st.self_state.interests) == evolution.MAX_INTERESTS

    before_tick: dict = {}
    for offset in range(30):
        before_tick[offset] = len(st.self_state.interests)
        _live_day(st, offset, {s: 0.9 for s in SUBJECTS_ALL}, stress=0.9, mood=0.15)
        assert len(st.self_state.interests) <= evolution.MAX_INTERESTS

    for row in _shifts(st, "sprout"):
        offset = (date.fromisoformat(row["d"]) - DAY0).days
        assert before_tick[offset] < evolution.MAX_INTERESTS,             "第 %d 天已经满员（%d 个）却还冒了新兴趣" % (offset, before_tick[offset])


# ---------------------------------------------------------------- 5. 萌芽必须带来源

def test_every_sprout_has_an_explainable_source():
    st = _new_state(seed=31)
    for offset in range(80):
        for ev in _live_day(st, offset, {s: 0.7 for s in SUBJECTS_ALL}, stress=0.6, mood=0.4):
            if ev.meta.get("evo") == "sprout":
                assert ev.meta["src"] in evolution.SOURCES
                assert ev.meta["src"] != evolution.SRC_LEGACY
                assert ev.meta["note"], "萌芽必须写得出「谁带进来的」"
                assert evolution.SOURCE_TAG[ev.meta["src"]] in ev.tags

    for tag in st.self_state.interests:
        info = st.evolution["interest_meta"][tag]
        assert info["src"] in evolution.SOURCES
        assert isinstance(info["note"], str) and info["note"].strip()
    for row in _shifts(st, "sprout"):
        assert row["src"] in evolution.SOURCES and row["src"] != evolution.SRC_LEGACY
        assert row["tag"] and row["text"]


def test_teacher_source_uses_the_real_teacher_name():
    """老师点燃这条来源要落到真名上，而且必须走延迟导入（不能在模块级 import events）。"""
    from core import events as events_mod

    for subject in ("数学", "物理", "语文"):
        assert evolution._teacher_name(subject) == events_mod.TEACHERS[subject][0]
    assert evolution._teacher_name("") == ""
    assert evolution._teacher_name("火星文").endswith("老师")

    who = evolution._teacher_name("物理")
    note = evolution._sprout_note("teacher", "看科普视频", who, "物理")
    assert who in note and "看科普视频" in note


def test_sprout_sources_vary_with_state():
    """压力大心情差时更容易长出「逃避型」兴趣，成功多时更容易长出该科气质的兴趣。"""
    escaped = 0
    for seed in range(6):
        st = _new_state(seed=seed)
        for offset in range(90):
            _live_day(st, offset, {s: 0.5 for s in SUBJECTS_ALL}, stress=0.95, mood=0.05)
        escaped += len([r for r in _shifts(st, "sprout") if r["src"] == "escape"])
    assert escaped > 0, "高压状态下应当能观察到逃避型萌芽"

    won = 0
    for seed in range(6):
        st = _new_state(seed=seed)
        st.vitae.ability["数学"] = 0.8
        for offset in range(90):
            _live_day(st, offset, {"数学": 0.95}, stress=0.2, mood=0.7)
        won += len([r for r in _shifts(st, "sprout") if r["src"] == "success"])
    assert won > 0, "一直赢的时候应当能观察到成功体验型萌芽"


# ---------------------------------------------------------------- 6. 偏科形成与消退

def test_bias_forms_then_fades():
    st = _new_state(seed=41)
    st.vitae.ability["数学"] = 0.68

    formed_at = None
    for offset in range(25):
        _set_clock(st, offset)
        evolution.on_experience(st, "数学", 0.7, tag="课堂")
        st.vitae.ability["数学"] = 0.68
        _tick(st, offset)
        if formed_at is None and "偏科·数学" in st.self_state.tags:
            formed_at = offset
    assert formed_at is not None, "双高持续十几天就该落偏科标签"
    assert formed_at >= evolution.BIAS_DAYS - 1, "不该一两天就判偏科"
    assert "数学" in evolution.snapshot(st)["biases"]

    # 消退：能力掉下来、情绪转负。先确认不会立刻摘（要连续 RESOLVE_DAYS 天）。
    st.vitae.ability["数学"] = 0.50
    for offset in (25, 26, 27):
        _set_clock(st, offset)
        st.vitae.emotion["数学"] = -0.30
        _tick(st, offset)
    assert "偏科·数学" in st.self_state.tags, "条件刚反转的头几天不该立刻摘标签"

    for offset in range(28, 40):
        _set_clock(st, offset)
        st.vitae.emotion["数学"] = -0.30
        _tick(st, offset)
    assert "偏科·数学" not in st.self_state.tags
    assert _shifts(st, "bias_off"), "消退也要有痕迹"
    assert "数学" not in evolution.snapshot(st)["biases"]


def test_bias_does_not_form_on_ability_alone():
    """能力强但讨厌这科不是偏科（硬撑），情绪不配合就不该落标签。"""
    st = _new_state(seed=42)
    st.vitae.ability["英语"] = 0.85
    for offset in range(30):
        _set_clock(st, offset)
        st.vitae.emotion["英语"] = -0.20
        _tick(st, offset)
    assert "偏科·英语" not in st.self_state.tags
    assert "厌学·英语" not in st.self_state.tags


def test_aversion_forms_then_fades():
    st = _new_state(seed=43)
    st.vitae.ability["物理"] = 0.30

    formed_at = None
    for offset in range(25):
        _set_clock(st, offset)
        evolution.on_experience(st, "物理", -0.8, tag="课堂")
        st.vitae.ability["物理"] = 0.30
        _tick(st, offset)
        if formed_at is None and "厌学·物理" in st.self_state.tags:
            formed_at = offset
    assert formed_at is not None, "又菜又烦持续十几天就该落厌学标签"
    assert "物理" in evolution.snapshot(st)["aversions"]

    # 回温：情绪被正向体验拉回来，能力也爬起来 -> 标签摘掉
    for offset in range(25, 45):
        _set_clock(st, offset)
        evolution.on_experience(st, "物理", 0.6, tag="课堂")
        st.vitae.ability["物理"] = 0.55
        _tick(st, offset)
    assert "厌学·物理" not in st.self_state.tags
    assert _shifts(st, "aversion_off")


def test_bias_and_aversion_are_not_reflagged_immediately():
    """摘标签之后有冷却，不允许「今天摘、明天挂」。"""
    st = _new_state(seed=44)
    st.vitae.ability["化学"] = 0.30
    for offset in range(22):
        _set_clock(st, offset)
        evolution.on_experience(st, "化学", -0.8, tag="课堂")
        st.vitae.ability["化学"] = 0.30
        _tick(st, offset)
    assert "厌学·化学" in st.self_state.tags

    # 摘掉
    for offset in range(22, 32):
        _set_clock(st, offset)
        st.vitae.emotion["化学"] = 0.0
        st.vitae.ability["化学"] = 0.55
        _tick(st, offset)
    assert "厌学·化学" not in st.self_state.tags

    # 立刻回到差状态：冷却期内不能再挂
    for offset in range(32, 38):
        _set_clock(st, offset)
        evolution.on_experience(st, "化学", -0.8, tag="课堂")
        st.vitae.ability["化学"] = 0.30
        _tick(st, offset)
    assert "厌学·化学" not in st.self_state.tags, "冷却期内不该反复挂摘"


# ---------------------------------------------------------------- 7. 衰减

def test_interest_decay_never_goes_negative():
    st = _new_state(seed=51)
    evolution.ensure(st, 51)
    st.self_state.interests = {"看小说": 0.50, "听歌": 0.02}
    stale = (DAY0 - timedelta(days=7)).isoformat()
    st.evolution["interest_meta"] = {
        "看小说": {"born": stale, "src": "serendipity", "note": "很久以前", "last": stale, "peak": 0.5},
        "听歌": {"born": stale, "src": "serendipity", "note": "很久以前", "last": stale, "peak": 0.02},
    }

    series = []
    for offset in range(60):
        _set_clock(st, offset)
        _tick(st, offset)
        _sane(st)
        series.append(st.self_state.interests.get("看小说"))

    assert "听歌" not in st.self_state.interests, "低于退休强度就该被摘掉（而不是留个负数）"
    seen = [v for v in series if v is not None]
    assert seen and seen[0] < 0.50, "不接触就要衰减"
    for prev, cur in zip(seen, seen[1:]):
        assert cur <= prev + 1e-9, "衰减不该反弹"
    assert min(seen) >= 0.0


def test_touching_an_interest_stops_decay():
    st = _new_state(seed=52)
    evolution.ensure(st, 52)
    st.self_state.interests = {"打篮球": 0.50}
    st.evolution["interest_meta"] = {
        "打篮球": {"born": DAY0.isoformat(), "src": "peer", "note": "被同桌带的",
                   "last": DAY0.isoformat(), "peak": 0.5},
    }
    for offset in range(5):
        _set_clock(st, offset)
        evolution.on_experience(st, "体育", 0.8, tag="运动")
        _tick(st, offset)
    assert st.self_state.interests["打篮球"] > 0.50, "被碰到就该涨，而不是按天往下掉"


# ---------------------------------------------------------------- 8. on_experience

def test_on_experience_moves_emotion_and_warmth():
    st = _new_state(seed=61)
    evolution.ensure(st, 61)
    st.self_state.interests["琢磨难题"] = 0.50

    evolution.on_experience(st, "数学", 0.6, tag="")
    assert st.vitae.emotion["数学"] == pytest.approx(0.6 * evolution.EMOTION_GAIN, abs=1e-6)
    assert st.self_state.interests["琢磨难题"] > 0.50
    warm = st.self_state.interests["琢磨难题"]

    evolution.on_experience(st, "数学", -0.5, tag="")
    assert st.vitae.emotion["数学"] < 0.6 * evolution.EMOTION_GAIN
    assert st.self_state.interests["琢磨难题"] < warm

    # tag 直接命中兴趣名时优先加温那个
    st.self_state.interests["看小说"] = 0.40
    evolution.on_experience(st, "", 0.5, tag="看小说")
    assert st.self_state.interests["看小说"] > 0.40


def test_on_experience_is_safe_on_bad_input():
    st = _new_state(seed=62)
    evolution.ensure(st, 62)
    before = dict(st.self_state.interests)

    # 这几种都没有可用落点：未知科目、脏 valence、脏 tag、NaN、零 valence
    evolution.on_experience(st, "火星文", 0.5, tag="")
    evolution.on_experience(st, None, "abc", tag=None)
    evolution.on_experience(st, "数学", float("nan"), tag="")
    evolution.on_experience(st, "数学", 0.0, tag="")
    assert st.self_state.interests == before, "没有可用落点时不该乱动兴趣"

    # 越界 valence 要夹紧到 1.0，而不是把情绪顶穿
    evolution.on_experience(st, "数学", 99.0, tag="")
    evolution.on_experience(st, "数学", -99.0, tag="")
    for value in st.self_state.interests.values():
        assert 0.0 <= value <= 1.0
    assert -1.0 <= st.vitae.emotion["数学"] <= 1.0
    _sane(st)


def test_on_experience_feeds_spout_ledger():
    st = _new_state(seed=63)
    evolution.ensure(st, 63)
    for _ in range(4):
        evolution.on_experience(st, "数学", 0.8, tag="")
    exp = st.evolution["exp"]["数学"]
    assert exp["pos"] > 3.0
    assert st.evolution["exp"]["数学"]["d"] == DAY0.isoformat()


# ---------------------------------------------------------------- 9. 日结幂等与快照

def test_tick_day_is_idempotent_within_a_day():
    st = _new_state(seed=71)
    first = evolution.tick_day(st, rng_for(71, "a"))
    state_after = (dict(st.self_state.interests), list(st.self_state.tags),
                   len(_shifts(st)), st.evolution["tick_count"])
    second = evolution.tick_day(st, rng_for(71, "b"))
    assert second == []
    assert (dict(st.self_state.interests), list(st.self_state.tags),
            len(_shifts(st)), st.evolution["tick_count"]) == state_after
    assert isinstance(first, list)


def test_snapshot_shape_for_webui():
    st = _new_state(seed=72)
    for offset in range(20):
        _live_day(st, offset, {"数学": 0.8}, stress=0.7, mood=0.3)
    snap = evolution.snapshot(st)

    for key in ("interests", "count", "cap", "new_this_week", "week", "shifts",
                "biases", "aversions", "seeded", "tick_count"):
        assert key in snap
    assert snap["count"] == len(snap["interests"])
    assert snap["count"] == len(st.self_state.interests)

    strengths = [item["strength"] for item in snap["interests"]]
    assert strengths == sorted(strengths, reverse=True), "快照按强度倒序"
    for item in snap["interests"]:
        assert set(item) >= {"tag", "kind", "strength", "born", "last",
                             "source", "source_label", "note"}
        assert 0.0 <= item["strength"] <= 1.0
        assert item["source"] in evolution.SOURCES

    assert len(snap["shifts"]) <= evolution.SHIFTS_CAP
    for row in snap["shifts"]:
        assert set(row) >= {"d", "kind", "tag", "subject", "source", "text"}
    json.dumps(snap, ensure_ascii=False)


# ---------------------------------------------------------------- 9b. 跨日结算

def test_stamp_does_not_cross_day_at_midnight():
    """12-13 的日结在 12-14 00:00 执行时，事件仍必须标在 12-13 当天。"""
    st = _new_state(seed=77)
    st.meta.last_tick = "2026-12-14T00:00:00"
    assert evolution._stamp(st, date(2026, 12, 13)) == "2026-12-13T22:00:00"
    # 同一天内保留秒级仿真时刻
    st.meta.last_tick = "2026-12-13T23:59:59"
    assert evolution._stamp(st, date(2026, 12, 13)) == "2026-12-13T23:59:59"


def test_tick_day_with_explicit_day_uses_that_day_for_events():
    """显式传 day 时，时间戳与在家/在校措辞都按 day，而不是 last_tick 的次日。"""
    st = _new_state(seed=78)
    st.career.semester_start = "2026-12-07"
    st.meta.last_tick = "2026-12-14T00:00:00"
    st.needs.stress = 0.6
    orig_chance = evolution.chance
    evolution.chance = lambda r, p: True
    try:
        events = evolution.tick_day(st, rng_for(78, "cross-day"),
                                    day=date(2026, 12, 13))
    finally:
        evolution.chance = orig_chance
    assert events, "强制 chance 后至少该有一次萌芽"
    sprout = [e for e in events if e.meta.get("evo") == "sprout"]
    assert sprout, "应当产生萌芽事件"
    for ev in sprout:
        assert ev.at.startswith("2026-12-13"), ev.at
        assert "走廊" not in ev.text, ev.text   # 12-13 是周日，在家日
    assert st.evolution["interest_meta"][sprout[0].meta["tag"]]["born"] == "2026-12-13"


def test_world_on_day_passes_settled_day_to_evolution(monkeypatch):
    """world.on_day 必须把被结算的 day 传给 tick_day（回归：曾漏传，取 last_tick 的次日）。"""
    from core import world as world_mod

    st = _new_state(seed=79)
    st.meta.last_tick = "2026-12-14T00:00:00"
    seen = {}

    def spy(state, r=None, *, day=None):
        seen["day"] = day
        return []

    monkeypatch.setattr(world_mod.evolution_mod, "tick_day", spy)
    hooks = world_mod.WorldHooks(seed=79)
    hooks.on_day(st, date(2026, 12, 13), rng_for(79, "day"))
    assert seen.get("day") == date(2026, 12, 13)


def test_new_this_week_only_counts_current_week():
    st = _new_state(seed=73)
    evolution.ensure(st, 73)
    # 第 0 天萌芽一个，跳到三周后：它不该还算「本周新出现」
    for offset in range(2):
        _live_day(st, offset, {s: 0.9 for s in SUBJECTS_ALL}, stress=0.9, mood=0.2)
    snap_now = evolution.snapshot(st)
    last_week_tags = list(snap_now["new_this_week"])

    for offset in range(3, 24):
        _live_day(st, offset, {"数学": 0.5}, stress=0.3, mood=0.6)
    snap_later = evolution.snapshot(st)
    stale = [t for t in last_week_tags if t in snap_later["new_this_week"]]
    assert not stale, "跨周之后不该再算本周新出现"


# ---------------------------------------------------------------- 10. 120 天轨迹

def test_120_day_trajectory_is_plausible():
    """跑满一学期：兴趣从 2 个长到不超过 5 个，偏科与厌学各能形成、也能消退。"""
    st = _new_state(seed=2026)
    st.vitae.ability["数学"] = 0.62
    st.vitae.ability["物理"] = 0.36

    log: list = []
    for offset in range(120):
        if offset < 80:
            probs = {"数学": 0.85, "物理": 0.25}   # 前半学期：数学一路顺，物理一直掉
        else:
            probs = {"数学": 0.20, "物理": 0.80}   # 后半学期：数学滑坡，物理被拉起来
        _live_day(st, offset, probs, stress=0.55, mood=0.45)
        _sane(st)
        log.append({
            "day": offset,
            "interests": dict(st.self_state.interests),
            "tags": [t for t in st.self_state.tags if t.startswith(("偏科·", "厌学·"))],
            "math": round(st.vitae.emotion["数学"], 3),
            "phys_emo": round(st.vitae.emotion["物理"], 3),
            "math_ab": round(st.vitae.ability["数学"], 3),
            "phys_ab": round(st.vitae.ability["物理"], 3),
        })

    assert len(st.self_state.interests) <= evolution.MAX_INTERESTS
    kinds = set(r["kind"] for r in _shifts(st))
    assert "bias" in kinds, "数学一直赢，应该长出偏科"
    assert "aversion" in kinds, "物理一直输，应该长出厌学"
    assert "bias_off" in kinds, "数学滑坡后偏科该退下去"
    assert "aversion_off" in kinds, "物理回暖后厌学该退下去"
    assert "偏科·数学" not in st.self_state.tags and "厌学·物理" not in st.self_state.tags
    _sane(st)

    # ---- 轨迹摘要（pytest -s 时才看得见；纯打印，不做断言）
    print("\n===== 120 天演化轨迹 =====")
    spawned = _shifts(st, "sprout")
    for row in spawned:
        print("  萌芽 第%3d天  %s（%s）" % (
            (date.fromisoformat(row["d"]) - DAY0).days, row["tag"],
            evolution.SOURCE_LABEL.get(row["src"], row["src"])))
    for kind, label in (("bias", "偏科形成"), ("bias_off", "偏科消退"),
                        ("aversion", "厌学形成"), ("aversion_off", "厌学消退")):
        for row in _shifts(st, kind):
            print("  %s 第%3d天  %s" % (label,
                                     (date.fromisoformat(row["d"]) - DAY0).days, row["text"]))
    for row in _shifts(st, "fade"):
        print("  兴趣淡化 第%3d天  %s" % ((date.fromisoformat(row["d"]) - DAY0).days, row["text"]))
    for probe in (0, 30, 60, 90, 119):
        item = log[probe]
        print("  第%3d天 兴趣=%s 数学emo=%.2f/abil=%.2f 物理emo=%.2f/abil=%.2f %s"
              % (probe, "、".join("%s(%.2f)" % kv for kv in sorted(item["interests"].items())),
                 item["math"], item["math_ab"], item["phys_emo"], item["phys_ab"],
                 "、".join(item["tags"]) or "-"))
    print("===== 轨迹结束 =====\n")
