# -*- coding: utf-8 -*-
"""voice 层自测：模板渲染的健壮性 / 确定性 / 分维度对齐，以及 LLM 润色的回退。

跑法（工作目录 = 插件目录）：
    python -B -m pytest tests/test_voice.py -q
"""
from __future__ import annotations

import asyncio
import pathlib
import random
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.models import LifeEvent, NPCState, WorldState  # noqa: E402
from voice import narration as N  # noqa: E402
from voice import templates as T  # noqa: E402


# ---------------------------------------------------------------- 夹具
def make_state(**overrides) -> WorldState:
    st = WorldState()
    st.meta.seed = 20261212
    st.npcs = [
        NPCState(id="t1", name="王老师", role="班主任"),
        NPCState(id="c1", name="阿哲", role="同学"),
        NPCState(id="c2", name="小雨", role="同桌"),
    ]
    for key, value in overrides.items():
        setattr(st, key, value)
    return st


def make_ev(**kw) -> LifeEvent:
    base = dict(at="2026-12-12T08:10:00", slot="第一节", kind="课堂", text="")
    base.update(kw)
    return LifeEvent(**base)


def fresh() -> T.History:
    return T.History()


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- 模板：结构
def test_validate_templates_is_clean():
    """模板与细节池必须分维度对齐，且每个槽都抽得出东西。"""
    assert T.validate_templates() == []


def test_every_scene_has_templates():
    covered = {t.scene for t in T.TEMPLATES}
    assert set(T.SCENES) == covered


def test_all_pools_non_empty_for_every_scene():
    for scene, pools in T.SCENE_POOLS.items():
        for pool in pools:
            fn = T.POOLS[pool]
            ctx = T._Ctx(scene=scene, subject="数学", actor="同桌", teacher="老师")
            assert [x for x in fn(ctx) if x], f"{scene}/{pool} 是空池"


# ---------------------------------------------------------------- 模板：健壮
def test_render_never_raises_on_garbage_events():
    """畸形的 LifeEvent 一律不许抛异常，返回值必须是字符串。"""
    garbage = [
        LifeEvent(at=None, slot=None, kind=None, subject=None, text=None,
                  actors=None, valence=float("nan"), tags=None, meta=None, weight=None),
        LifeEvent(at="", slot="", kind="", subject="", text="", actors=[], tags=[]),
        LifeEvent(at=123, slot=[], kind=object(), subject=456, text=789,
                  actors="阿哲", valence="很糟", tags="夜猫子", meta="不是字典"),
        LifeEvent(at="??", slot={"id": "pe", "name": "体育课"}, subject=(), text=""),
        LifeEvent(at="2026-12-12T08:00", slot="第一节", subject="不存在的科目"),
    ]
    states = [None, {}, "state 是字符串", make_state(), {"meta": {"seed": "不是数字"}}]
    for ev in garbage:
        for st in states:
            out = T.render(ev, st)
            assert isinstance(out, str) and out.strip()


def test_render_never_raises_on_non_events():
    for weird in (None, 0, 42, "字符串", [], {}, object()):
        out = T.render(weird, make_state())
        assert isinstance(out, str) and out.strip()


def test_render_falls_back_when_template_tokens_missing(monkeypatch):
    """模板里出现没声明的槽时，宁可不渲染也不交出半成品。"""
    bad = T.Template(id="bad.1", scene="break", text="课间{unknown}。",
                     slots=(("brk", "brk"),))
    monkeypatch.setattr(T, "TEMPLATES", (bad,))
    out = T.render(make_ev(slot="课间", kind="生活"), make_state())
    assert out in T._FALLBACK_LINES


# ---------------------------------------------------------------- 模板：确定性
def test_render_deterministic_with_same_rng():
    st = make_state()
    for slot, subject in (("第一节", "数学"), ("大课间", None), ("宿舍时间", None)):
        ev = make_ev(slot=slot, subject=subject)
        a = T.render(ev, st, rng=random.Random(1234), history=fresh())
        b = T.render(ev, st, rng=random.Random(1234), history=fresh())
        assert a == b, (slot, a, b)


def test_render_uses_injected_rng_not_global_random():
    """同事件同历史，注入同种子必须一样；不用全局 random。"""
    st = make_state()
    ev = make_ev(slot="课间", kind="生活")
    first = T.render(ev, st, rng=random.Random(7), history=fresh())
    random.seed(999)          # 扰动全局随机源，不该影响结果
    second = T.render(ev, st, rng=random.Random(7), history=fresh())
    assert first == second


def test_near_use_avoidance_cycles_templates():
    """同一场景连续渲染，短期内不该反复撞同一句。"""
    st = make_state()
    hist = fresh()
    outs = [T.render(make_ev(at=f"2026-12-12T09:{10 + i}:00", slot="大课间",
                             kind="生活"), st, history=hist) for i in range(6)]
    assert len(set(outs)) >= 4, outs


def test_history_window_is_enforced():
    hist = T.History(window=2)
    pool = ["a", "b", "c"]
    picked = []
    for _ in range(3):
        got = hist.fresh("k", pool)[0]
        hist.mark("k", got)
        picked.append(got)
    assert len(hist.snapshot()["k"]) <= 2
    assert picked[:3] == ["a", "b", "c"]   # 窗口内的不会再被抽到


# ---------------------------------------------------------------- 模板：场景
@pytest.mark.parametrize("slot,expected", [
    ("早自习", "morning_read"),
    ("大课间", "big_break"),
    ("课间", "break"),
    ("午餐", "lunch_ok"),
    ("午餐", "lunch_ok"),
    ("午休", "noon_rest"),
    ("晚自习一", "evening_study"),
    ("宿舍时间", "dorm_talk"),
    ("睡前", "late_night"),
    ("weekend", "weekend"),
    ("办公室", "talked"),
])
def test_scene_routing(slot, expected):
    st = make_state()
    st.needs.money = 420.0
    got = T.detect_scene(make_ev(slot=slot, kind="生活", subject=None), st,
                         random.Random(1))
    if expected.startswith("lunch_"):
        assert got.startswith("lunch_")
    else:
        assert got == expected


def test_scene_routing_class_tiers_by_emotion():
    st = make_state()
    st.vitae.emotion.update({"数学": -0.8, "英语": 0.8, "物理": 0.0})
    assert T.detect_scene(make_ev(subject="数学"), st) == "class_weak"
    assert T.detect_scene(make_ev(subject="英语"), st) == "class_strong"
    assert T.detect_scene(make_ev(subject="物理"), st) == "class_flat"


def test_scene_routing_pe_and_meta_overrides():
    st = make_state()
    assert T.detect_scene(make_ev(slot="第七节", subject="体育", kind="课堂"), st) == "pe"
    assert T.detect_scene(make_ev(slot="课后自习", kind="学业",
                                  meta={"exam_phase": "after"}), st) == "exam_after"
    assert T.detect_scene(make_ev(slot="午餐", kind="生活",
                                  meta={"quality": "难吃"}), st) == "lunch_bad"


def test_social_beats_ambient_slot():
    """人际事件发生在课间，场景还是人际——人不能被场合吃掉。"""
    st = make_state()
    got = T.detect_scene(make_ev(slot="课间", kind="人际", actors=["阿哲"]), st)
    assert got == "social_classmate"


# ---------------------------------------------------------------- 模板：分维度
def test_teacher_habits_stay_within_subject():
    """串味的核心回归：数学课不能出现英语老师的习惯。"""
    st = make_state()
    for subject in ("数学", "英语", "物理"):
        allowed = set(T.HABITS.get(subject, ())) | set(T.GENERIC_HABITS)
        forbidden = {h for s, hs in T.HABITS.items() if s != subject for h in hs} - allowed
        for i in range(12):
            out = T.render(make_ev(at=f"2026-12-12T08:{10 + i}:00", subject=subject),
                           st, history=fresh())
            assert not any(h in out for h in forbidden), (subject, out)


def test_lunch_tiers_use_their_own_pool():
    st = make_state()
    for quality, pool in (("好", T.LUNCH_GOOD), ("一般", T.LUNCH_OK), ("难吃", T.LUNCH_BAD)):
        for i in range(8):
            out = T.render(make_ev(at=f"2026-12-12T12:{i:02d}:00", slot="午餐",
                                   kind="生活", meta={"quality": quality}), st)
            assert any(item in out for item in pool), (quality, out)


def test_tags_change_wording():
    st_tag = make_state()
    st_tag.self_state.tags = ["夜猫子"]
    st_plain = make_state()
    markers = set(T.CLOSERS["夜猫子"])
    with_tag = [T.render(make_ev(at=f"2026-12-12T23:{10 + i}:00", slot="睡前",
                                 kind="生活"), st_tag, history=fresh()) for i in range(40)]
    without = [T.render(make_ev(at=f"2026-12-12T23:{10 + i}:00", slot="睡前",
                                kind="生活"), st_plain, history=fresh()) for i in range(40)]
    assert any(any(m in line for m in markers) for line in with_tag)
    assert not any(any(m in line for m in markers) for line in without)


def test_tag_closer_respects_scene():
    """「夜里脑子转得比白天快」不该出现在早上八点。"""
    st = make_state()
    st.self_state.tags = ["夜猫子"]
    for i in range(40):
        out = T.render(make_ev(at=f"2026-12-12T08:{10 + i % 50}:00", slot="课间",
                               kind="生活"), st, history=fresh())
        assert not any(m in out for m in T.CLOSERS["夜猫子"]), out


def test_exam_and_gap_narration():
    assert "记不清" in N.describe_gap(9)
    assert N.describe_gap(0) == "过了会儿。"


# ---------------------------------------------------------------- 润色：回退
TPL = "在数学课上，课本立在前面挡着，人往下缩。"


def polish_one(generate, **kw):
    st = make_state()
    ev = LifeEvent(at="2026-12-12T08:10", slot="第一节", subject="数学",
                   kind="课堂", text=TPL)
    budget = kw.pop("budget", N.CallBudget(limit=5))
    out = run(N.polish([ev], st, generate, budget=budget, **kw))
    return out[0].text


def test_polish_accepts_faithful_rewrite():
    async def gen(prompt):
        return "数学课上我把课本立在前面挡着，人往下缩，怕被叫到。"

    assert polish_one(gen) == "数学课上我把课本立在前面挡着，人往下缩，怕被叫到。"


def test_polish_falls_back_on_exception():
    async def gen(prompt):
        raise RuntimeError("model 502")

    assert polish_one(gen) == TPL


def test_polish_falls_back_on_timeout():
    async def gen(prompt):
        await asyncio.sleep(1.0)
        return "这句不该被等到"

    assert polish_one(gen, timeout=0.05) == TPL


def test_polish_falls_back_on_garbage():
    async def empty(prompt):
        return ""

    async def not_str(prompt):
        return None

    async def chatty(prompt):
        return "抱歉，作为 AI 我无法改写这句话。"

    async def multiline(prompt):
        return "数学课很难。\n我一直在走神。"

    async def too_short(prompt):
        return "烦。"

    async def too_long(prompt):
        return "数学课上我把课本立在前面挡着，人往下缩，" * 6

    for gen in (empty, not_str, chatty, multiline, too_short, too_long):
        assert polish_one(gen) == TPL


def test_polish_rejects_new_facts():
    """加科目、加数字、加人名 —— 都算改事实，必须丢弃。"""
    async def add_number(prompt):
        return "数学课上我把课本立起来挡着，上次考了 98 分。"

    async def add_subject(prompt):
        return "数学课上英语老师从后门进来问了一句。"

    async def add_name(prompt):
        return "阿哲在数学课上传纸条，我把课本立起来挡着。"

    for gen in (add_number, add_subject, add_name):
        assert polish_one(gen) == TPL


def test_polish_rejects_dropping_template_number():
    template = "数学课上老师说第 3 题必考，我把课本立起来挡着。"
    st = make_state()
    ev = LifeEvent(at="2026-12-12T08:10", slot="第一节", subject="数学",
                   kind="课堂", text=template)

    async def gen(prompt):
        return "数学课上老师说那道题必考，我把课本立起来挡着。"

    out = run(N.polish([ev], st, gen, budget=N.CallBudget(limit=5)))
    assert out[0].text == template


def test_polish_disabled_switch_never_calls():
    calls = {"n": 0}

    async def gen(prompt):
        calls["n"] += 1
        return "数学课上我把课本立起来挡着，人缩下去。"

    st = make_state()
    ev = LifeEvent(at="2026-12-12T08:10", slot="第一节", subject="数学",
                   kind="课堂", text=TPL)
    run(N.polish([ev], st, gen, enabled=False))
    assert calls["n"] == 0

    st_off = make_state()
    st_off.meta.enabled = False
    run(N.polish([ev], st_off, gen))
    assert calls["n"] == 0


def test_polish_without_generate_uses_templates():
    st = make_state()
    ev = LifeEvent(at="2026-12-12T08:10", slot="第一节", subject="数学",
                   kind="课堂", text="")
    out = run(N.polish([ev], st, None))
    assert isinstance(out[0].text, str) and out[0].text.strip()


# ---------------------------------------------------------------- 润色：预算
def test_budget_exhausted_stops_calling():
    calls = {"n": 0}

    async def gen(prompt):
        calls["n"] += 1
        return "数学课上我把课本立起来挡着，人缩下去。"

    st = make_state()
    batch = [LifeEvent(at=f"2026-12-12T09:{10 + i}:00", slot="第一节", subject="数学",
                       kind="课堂", text=TPL) for i in range(5)]
    budget = N.CallBudget(limit=2, day=N._today())
    out = run(N.polish(batch, st, gen, budget=budget, max_events=10))
    assert calls["n"] == 2
    assert len(out) == 5
    assert budget.remaining == 0
    assert [e.text for e in out[2:]] == [TPL] * 3


def test_budget_rolls_over_new_day():
    budget = N.CallBudget(limit=1, used=1, day="2000-01-01")
    assert budget.try_spend("2000-01-01") is False
    assert budget.try_spend("2000-01-02") is True
    assert budget.used == 1


def test_max_events_caps_batch():
    calls = {"n": 0}

    async def gen(prompt):
        calls["n"] += 1
        return "数学课上我把课本立起来挡着，人缩下去。"

    st = make_state()
    batch = [LifeEvent(at=f"2026-12-12T09:{10 + i}:00", slot="第一节", subject="数学",
                       kind="课堂", text=TPL) for i in range(8)]
    run(N.polish(batch, st, gen, budget=N.CallBudget(limit=99), max_events=3))
    assert calls["n"] == 3


# ---------------------------------------------------------------- 润色：其余
def test_polish_does_not_mutate_input_events():
    async def gen(prompt):
        return "数学课上我把课本立起来挡着，人缩下去。"

    st = make_state()
    ev = LifeEvent(at="2026-12-12T08:10", slot="第一节", subject="数学",
                   kind="课堂", text="")
    before = ev.text
    out = run(N.polish([ev], st, gen, budget=N.CallBudget(limit=5)))
    assert ev.text == before
    assert out[0] is not ev


def test_polish_keeps_length_and_order():
    async def gen(prompt):
        return "数学课上我把课本立起来挡着，人缩下去。"

    st = make_state()
    batch = [
        LifeEvent(at="2026-12-12T08:10", slot="第一节", subject="数学", kind="课堂", text=TPL),
        LifeEvent(at="2026-12-12T09:45", slot="大课间", kind="生活", text=""),
        LifeEvent(at="2026-12-12T12:00", slot="午餐", kind="生活", text=""),
    ]
    out = run(N.polish(batch, st, gen, budget=N.CallBudget(limit=9)))
    assert len(out) == len(batch)
    assert [e.at for e in out] == [e.at for e in batch]
    assert all(isinstance(e.text, str) and e.text.strip() for e in out)


def test_polish_handles_garbage_events_and_empty_batch():
    async def gen(prompt):
        return "数学课上我把课本立起来挡着，人缩下去。"

    st = make_state()
    assert run(N.polish([], st, gen)) == []
    junk = [LifeEvent(at=None, slot=None, kind=None, text=None, meta=None)]
    out = run(N.polish(junk, st, gen, budget=N.CallBudget(limit=5)))
    assert len(out) == 1 and isinstance(out[0].text, str)


def test_prompt_is_structured_and_forbids_new_facts():
    ev = LifeEvent(at="2026-12-12T08:10", slot="第一节", subject="数学",
                   kind="课堂", actors=["王老师"], valence=-0.6,
                   meta={"rank": 12}, text=TPL)
    prompt = N.build_prompt(ev, TPL, make_state())
    for must in ("# 事实", "# 禁止", "不许新增事实", "数学", "王老师", TPL, "# 输出"):
        assert must in prompt
    assert "不许改数字" in prompt
    assert "第一人称" in prompt
