# -*- coding: utf-8 -*-
"""活人文风回归：学段只换眼前生活，不把每句话写成总结、口号或游戏移植文案。"""
from __future__ import annotations

import random
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.models import LifeEvent, WorldState  # noqa: E402
from sim import game_flavor as gf  # noqa: E402
from voice import life_narrative as L  # noqa: E402
from voice import narration as N  # noqa: E402
from voice import templates as T  # noqa: E402

STAGES = ("junior", "senior", "college")
NEW_STAGES = ("junior", "college")


def state_for(stage: str) -> WorldState:
    st = WorldState()
    st.meta.seed = 20261218
    st.evolution["student_stage"] = {"stage": stage}
    return st


def event() -> LifeEvent:
    return LifeEvent(at="2026-12-18T12:10", slot="午休", kind="生活",
                     subject="数学", text="", meta={})


def test_stage_precedence_and_aliases():
    st = state_for("junior")
    assert T.resolve_stage(st, event()) == "junior"
    st = WorldState()
    st.career.stage = "college"
    st.meta.stage = "senior"
    assert T.resolve_stage(st) == "college"
    st = WorldState()
    st.meta.stage = "高中"
    assert T.resolve_stage(st) == "senior"
    st = WorldState()
    assert T.resolve_stage(st) == "senior"
    ev = event()
    ev.meta = {"stage": "大学生"}
    assert T.resolve_stage(st, ev) == "college"
    assert T.resolve_stage(None, ev) == "college"
    st = WorldState()
    st.meta.stage = "高中"
    assert T.resolve_stage(st, ev) == "senior"
    assert T.resolve_stage({"meta": {"stage": "高中"}}, ev) == "senior"
    ev.meta = {"stage": "坏值"}
    assert T.resolve_stage(st, ev) == "senior"
    ev.meta = {"stage": "college"}
    assert T.resolve_stage({"career": {"stage": "junior"}}, ev) == "junior"


@pytest.mark.parametrize("stage", NEW_STAGES)
def test_each_stage_uses_its_own_pools_for_every_scene(stage):
    st = state_for(stage)
    pools = T._STAGE_POOLS[stage]
    assert set(pools) == {slot for tpl in T._STAGE_TEMPLATES[stage] for _tok, slot in tpl.slots if slot in pools}
    assert all(len(v) >= 5 for v in pools.values())
    seen = set()
    for scene in T.SCENES:
        scene_pools = {slot for tpl in T._STAGE_TEMPLATES[stage] if tpl.scene == scene for _tok, slot in tpl.slots if slot in pools}
        assert len(scene_pools) == 1, (stage, scene, scene_pools)
        scene_pool = next(iter(scene_pools))
        for seed in range(14):
            out = T.render(event(), st, rng=random.Random(seed),
                           history=T.History(), scene=scene)
            assert out and "\n" not in out
            assert not re.search(r"[!！—]|……", out), out
            assert out.endswith(("。", "？")), out
            assert any(part in out for part in pools[scene_pool]), (stage, scene, out)
            seen.update((scene, part) for part in pools[scene_pool] if part in out)


@pytest.mark.parametrize("stage", STAGES)
def test_bad_lunch_names_real_food_problems(stage):
    items = T.LUNCH_BAD if stage == "senior" else T._STAGE_POOLS[stage]["lunch_bad"]
    quality = re.compile(r"油|咸|夹生|硬|凉|不脆|柴|苦|腻|糊|涩|黄|生得")
    assert items
    for line in items:
        assert quality.search(line), line
        assert len(line) >= 12, line
    st = state_for(stage)
    for seed in range(10):
        out = T.render(event(), st, rng=random.Random(seed),
                       history=T.History(), scene="lunch_bad")
        assert quality.search(out), out


def test_college_life_is_specific_not_just_high_school_clone():
    text = "".join(line for lines in T._STAGE_POOLS["college"].values() for line in lines)
    for token in ("早八", "食堂", "宿舍", "快递", "图书馆", "辅导员"):
        assert token in text, token
    for bad in ("马甲线", "小蛮腰", "腹肌撕裂者", "yyds", "绝绝子"):
        assert bad not in text


@pytest.mark.parametrize("stage,label", [("junior", "初中生"), ("senior", "高中生"), ("college", "大学生")])
def test_prompts_carry_stage_voice_and_anticlichés(stage, label):
    st = state_for(stage)
    polished = N.build_prompt(event(), "在食堂打了份包菜，油太多没吃几口。", st)
    assert "中国" + label in polished
    assert "不排比" in polished and "不连续用破折号" in polished
    assert "# 禁止" in polished and "# 输出" in polished
    home = LifeEvent(at="2026-12-18T19:30", slot="晚上", kind="生活", text="",
                     meta={"action": "在阳台收衣服", "period": "evening", "place": "阳台"})
    daily = L.build_prompt(home, st)
    assert "中国" + label in daily and "在家里" in daily
    assert "不升华" in daily and "不排比" in daily
    assert "不用感叹号" in daily
    for other in set(STAGES) - {stage}:
        other_label = {"junior": "初中生", "senior": "高中生", "college": "大学生"}[other]
        assert "中国" + other_label not in polished
        assert "中国" + other_label not in daily


def test_sport_flavour_has_actions_not_game_slogans():
    rows = gf.sports_pool()
    assert len(rows) == 6
    for tag, text, who, periods in rows:
        assert tag and text and who == ("any",)
        assert set(periods) == {"afternoon", "evening"}
        assert len(text) >= 20
        assert not re.search(r"[!！—]|……", text), text
        for slogan in ("腹肌撕裂者", "马甲线", "小蛮腰", "有氧无氧", "每天做三遍"):
            assert slogan not in text


def test_voice_stage_change_actually_changes_the_same_scene():
    ev = LifeEvent(at="2026-12-18T07:30", slot="早自习", kind="生活", text="", meta={})
    outs = {s: T.render(ev, state_for(s), rng=random.Random(3),
                        history=T.History(), scene="morning_read") for s in STAGES}
    assert len(set(outs.values())) == 3, outs
    assert outs["senior"] not in (outs["junior"], outs["college"])
    assert outs["junior"] != outs["college"]


def test_same_stage_and_seed_stays_deterministic():
    st = state_for("college")
    a = T.render(event(), st, rng=random.Random(11), history=T.History(), scene="lunch_bad")
    b = T.render(event(), st, rng=random.Random(11), history=T.History(), scene="lunch_bad")
    assert a == b
    assert T.validate_templates() == []