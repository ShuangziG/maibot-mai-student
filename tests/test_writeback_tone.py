# -*- coding: utf-8 -*-
"""plan_writeback 情绪底色写回规则测试（对应身体 apply_emotion 的 tone_delta）。"""
import pytest

from core.models import LifeEvent
from sim import physiology

try:
    from tests.test_sim import _new_state
except ImportError:  # pragma: no cover
    from test_sim import _new_state


def _ev(text, kind="课堂", valence=0.0, minute=0, **meta):
    return LifeEvent(at="2026-03-05T10:%02d:00" % minute, slot="p1", kind=kind,
                     valence=valence, text=text, meta=meta)


def _moods(ops):
    return [o for o in ops if o["kind"] == "mood"]


def test_physio_events_and_physio_anomalies_do_not_write_tone():
    st = _new_state()
    events = [
        _ev("熬夜到两点", kind="身体", valence=-0.5, minute=1),
        _ev("感冒难受", kind="身体", valence=-0.6, minute=2),
        _ev("肚子疼", kind="study", valence=-0.6, minute=3, anomaly="period_cramp"),
        _ev("低血糖头晕", kind="class", valence=-0.5, minute=4, anomaly="low_blood_sugar"),
    ]
    assert _moods(physiology.plan_writeback(st, events)) == []


def test_trivial_valence_is_filtered():
    st = _new_state()
    events = [_ev("走神了一下", valence=0.08, minute=1),
              _ev("小插曲", valence=-0.12, minute=2)]
    assert _moods(physiology.plan_writeback(st, events)) == []


def test_social_events_tone_and_valence_scaling_and_caps():
    st = _new_state()
    # 典型被夸/顺利 valence=0.35 -> tone=+9.1，valence 附带给 10.5
    good = physiology.plan_writeback(st, [_ev("被老师夸了", kind="人际", valence=0.35)])
    moods = _moods(good)
    assert len(moods) == 1
    assert moods[0]["tone_delta"] == pytest.approx(9.1)
    assert moods[0]["valence"] == pytest.approx(10.5)
    assert moods[0]["stress_delta"] == -4

    # 极端 valence 受单条上下限约束
    big_pos = _moods(physiology.plan_writeback(st, [_ev("特大喜讯", valence=1.0)]))[0]
    assert big_pos["tone_delta"] == 12.0
    assert big_pos["valence"] == 18.0
    big_neg = _moods(physiology.plan_writeback(st, [_ev("严重违纪", kind="制度", valence=-1.0)]))[0]
    assert big_neg["tone_delta"] == -16.0
    assert big_neg["valence"] == -18.0


def test_round_tone_sum_capped_and_non_mood_priority_kept():
    st = _new_state()
    # 同轮 6 件大破事：负向合计绝不能低于 -26
    evs = [_ev("破事%d" % i, kind="制度", valence=-0.6, minute=i) for i in range(6)]
    moods = _moods(physiology.plan_writeback(st, evs))
    assert sum(m["tone_delta"] for m in moods) == pytest.approx(-26.0)
    assert all(-16.0 <= m["tone_delta"] <= 0.0 for m in moods)

    # 吃饭 + 多事件情绪抢满 12 条名额时，非情绪写回排在最前不被挤掉
    mixed = [_ev("吃饭", kind="身体", valence=0.0, minute=0, menu="番茄炒蛋饭")]
    mixed += [_ev("药%d" % i, kind="生活", valence=0.0, minute=10 + i, medication="感冒药%d" % i)
              for i in range(2)]
    mixed += [_ev("好事%d" % i, kind="人际", valence=0.5, minute=20 + i) for i in range(15)]
    out = physiology.plan_writeback(st, mixed)
    assert len(out) <= physiology.WRITEBACK_CAP
    assert out[0]["kind"] == "meal"
    assert [o["kind"] for o in out].count("medication") == 2
