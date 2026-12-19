# -*- coding: utf-8 -*-
"""v1.1.0 晨间与自身用量口径：06:50±5、07:40 到校、短早饭带走、充足在家吃。"""
from __future__ import annotations
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
import sys
import pytest
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from core import clock, rhythm
from core.models import WorldState
from core.rng import rng_for
from sim import campus_runtime as cr, meal_dialogue as md, meals, physiology
STAGES = ('junior', 'senior', 'college')
DIFFS = ('easy', 'normal', 'hard')
DAY = date(2026, 12, 7)  # 学期内周一

def _state(stage, diff, seed=0, money=100.0):
    st = WorldState()
    st.meta.stage = stage; st.meta.seed = seed; st.meta.difficulty = diff
    st.career.stage = stage; st.career.grade = 1; st.career.term = 1
    st.meta.last_tick = DAY.isoformat() + 'T00:00:00'
    st.needs.money = money
    return st

def _expected_wash(j):
    return 5 + ((j + 5) * 4) // 10

def _boarding(stage, diff):
    return stage in ('junior', 'senior') and diff == 'hard'

@pytest.mark.parametrize('stage', STAGES)
@pytest.mark.parametrize('diff', DIFFS)
def test_morning_prefix_exact_five_minute_offsets(stage, diff):
    for j in range(-5, 6):
        segs = clock.morning_segments(stage, diff, j)
        wake = 410 + j; wash = _expected_wash(j); washed = wake + wash
        assert segs[0].key == 'sleep' and segs[0].start_min == 0 and segs[0].end_min == wake
        assert segs[1].key == 'wake' and segs[1].start_min == wake and segs[1].end_min == washed
        assert 5 <= wash <= 9 and wake == 410 + j
        keys = [s.key for s in segs]
        assert 'arrive' not in keys and 'morning_exercise' not in keys
        assert segs[-1].end_min == clock.SCHOOL_ARRIVAL_MIN == 460
        by = {s.key: s for s in segs}
        assert by['breakfast'].start_min == washed
        if _boarding(stage, diff):
            assert keys == ['sleep', 'wake', 'breakfast', 'before_class']
            assert by['breakfast'].end_min == washed + 15
            assert by['before_class'].start_min == by['breakfast'].end_min
        elif j <= 1:
            assert keys == ['sleep', 'wake', 'breakfast', 'commute']
            assert by['breakfast'].end_min == washed + 15
            assert by['commute'].start_min == by['breakfast'].end_min
        else:
            assert keys == ['sleep', 'wake', 'breakfast', 'commute']
            assert by['breakfast'].end_min - by['breakfast'].start_min == 8 + max(0, min(3, j - 2))
            assert by['commute'].start_min == by['breakfast'].end_min
        assert [s.start_min for s in segs[1:]] == [s.end_min for s in segs[:-1]]

@pytest.mark.parametrize('stage', STAGES)
def test_wake_jitter_is_deterministic_bounded_and_read_only(stage):
    seen = set()
    for seed in range(128):
        st = _state(stage, 'normal', seed)
        rhythm.bounds(st, DAY)  # 既有的空分桶初始化
        before = deepcopy(st.to_dict())
        one = rhythm.bounds(st, DAY)
        two = rhythm.bounds(st, DAY)
        assert one == two and one['wake_jitter'] == two['wake_jitter']
        assert -5 <= one['wake_jitter'] <= 5
        assert st.to_dict() == before, '晨间摇摆只是稳定派生，不写回存档或改其他天，也不改需求'
        assert st.evolution['rhythm'] == {}
        seen.add(one['wake_jitter'])
    assert seen == set(range(-5, 6))

@pytest.mark.parametrize('stage', STAGES)
@pytest.mark.parametrize('diff', DIFFS)
def test_real_day_slots_are_contiguous_and_arrival_is_0740(stage, diff):
    branches = set()
    for seed in range(36):
        st = _state(stage, diff, seed)
        bounds = rhythm.bounds(st, DAY); j = bounds['wake_jitter']
        slots = cr.slots_for_day(st, DAY)
        assert len({s.id for s in slots}) == len(slots)
        edges = [0] + [s.end_min for s in slots]
        assert all(s.start_min == edges[i] for i, s in enumerate(slots))
        assert slots[0].start_min == 0 and slots[-1].end_min == 1440
        assert all(s.minutes > 0 for s in slots)
        by = {s.id: s for s in slots}
        assert 'arrive' not in by and 'morning_exercise' not in by
        wake, breakfast = by['wake'], by['breakfast']
        assert wake.start_min == 410 + j and wake.minutes == _expected_wash(j)
        assert breakfast.start_min == wake.end_min
        assert breakfast.kind == clock.KIND_MEAL and breakfast.end_min <= 460
        assert all(s.start_min >= 460 for s in slots if s.kind in (clock.KIND_CLASS, clock.KIND_STUDY))
        assert any(s.start_min == 460 for s in slots)
        if _boarding(stage, diff):
            assert breakfast.minutes == 15 and 'commute' not in by
            assert by['before_class'].start_min == breakfast.end_min and by['before_class'].end_min == 460
        else:
            assert 'commute' in by and by['commute'].end_min == 460
            assert by['commute'].start_min == breakfast.end_min
            if j <= 1:
                assert breakfast.minutes == 15; branches.add('home')
            else:
                assert breakfast.minutes == 8 + max(0, min(3, j - 2)); branches.add('grab')
    assert branches == (set() if _boarding(stage, diff) else {'home', 'grab'})

@pytest.mark.parametrize('stage', STAGES)
@pytest.mark.parametrize('diff', DIFFS)
def test_breakfast_plan_and_charge_follow_actual_morning_slot(stage, diff):
    branches = set()
    for seed in range(36):
        st = _state(stage, diff, seed)
        bounds = rhythm.bounds(st, DAY); slots = cr.slots_for_day(st, DAY)
        breakfast = {s.id: s for s in slots}['breakfast']
        at_home = cr.meal_at_home(st, breakfast, stage=stage, difficulty=diff, bounds=bounds)
        r = rng_for(seed, DAY.isoformat(), breakfast.id, 'event')
        events = physiology._meal(st, breakfast, r, at_home=at_home)
        assert events and events[0].meta.get('writeback') is True
        meta = events[0].meta; canteen = meta['canteen']; text = events[0].text
        assert canteen['dish'] == meta['menu'] and canteen['venue'] == meta['venue']
        assert canteen['price'] == meta['cost'] and canteen['price'] > 0
        assert st.needs.money == pytest.approx(100.0 - meta['cost'], abs=0.011)
        if _boarding(stage, diff):
            assert meta['venue'] == '食堂' and at_home is False
            assert '一边走一边吃' not in text
        elif breakfast.minutes == 15:
            branches.add('home')
            assert meta['venue'] == '家' and at_home is True
            assert '一边走一边吃' not in text and '楼下早餐店' not in text
            assert meta['meal'] == '其他' and meta.get('taste') in ('好吃', '还行', '难吃')
        else:
            branches.add('grab')
            assert meta['venue'] == '校外小店' and at_home is False
            assert '在楼下早餐店买了' in text and '一边走一边吃' in text
            assert meta['meal'] == '其他' and meta.get('taste') in ('好吃', '还行', '难吃')
            assert meta['cost'] <= 8.5
    assert branches == (set() if _boarding(stage, diff) else {'home', 'grab'})

def test_takeaway_breakfast_never_opens_recommendation_wait(monkeypatch):
    import test_activity_rhythm as ar
    st = None; slot = None
    for seed in range(36):
        candidate = _state('college', 'normal', seed)
        s = cr.slots_for_day(candidate, DAY)
        b = {x.id: x for x in s}['breakfast']
        if meals.is_on_the_way_breakfast(b):
            st, slot = candidate, b; break
    assert st is not None
    plugin, _ = ar.make_plugin(monkeypatch)
    plugin.world = ar.FakeWorld(st)
    plugin.world.engine.difficulty = 'normal'
    plugin.world.engine._bounds = lambda day: rhythm.bounds(st, day)
    before = deepcopy(st.to_dict())
    assert plugin._hold_for_meal(DAY, slot) is None
    assert md.pending(st) is None
    assert st.to_dict() == before
    # 充足早餐在家吃也不因早饭拦路问推荐；到午晚的正餐流程保持原样。
    for seed in range(36):
        candidate = _state('college', 'normal', seed)
        s = cr.slots_for_day(candidate, DAY)
        b = {x.id: x for x in s}['breakfast']
        if not meals.is_on_the_way_breakfast(b):
            plugin.world.state = candidate; plugin.world.engine._bounds = lambda day, c=candidate: rhythm.bounds(c, day)
            assert plugin._hold_for_meal(DAY, b) is None
            break
