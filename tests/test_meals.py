# -*- coding: utf-8 -*-
"""独立餐食规划：预算只决定吃什么，缺陷才让一顿难吃。"""
from __future__ import annotations

import copy
from types import SimpleNamespace as NS

import pytest

from core.rng import rng_for
from sim import meals

KEYS = {"name", "venue", "price", "quality", "taste", "defect", "reason", "poor", "meal", "label", "text"}


def _state(stage="senior", money=800.0, where="career"):
    """不依赖 WorldState 新字段的鸭子测试替身；stage=None 模拟旧存档。"""
    career, meta = NS(day_no=3, week_no=2), NS(seed=7, difficulty="normal")
    evolution = {}
    state = NS(career=career, meta=meta, needs=NS(money=float(money)), evolution=evolution)
    if stage is not None:
        if where == "career":
            career.stage = stage
        elif where == "state":
            state.stage = stage
        elif where == "evolution":
            evolution["student_stage"] = {"stage": stage, "major": "汉语言文学"}
        else:
            meta.stage = stage
    return state


def _slot(name="午餐"):
    return NS(id="lunch", name=name, kind="meal")


def _plan(state=None, *, rng=None, meal="午餐", at_home=False, rng_seed=1):
    r = rng if rng is not None else rng_for(19, "meals-test", rng_seed)
    return meals.plan_meal(state if state is not None else _state(), _slot(meal), r, at_home=at_home)


def _assert_contract(plan, money=None):
    assert set(plan) == KEYS
    assert isinstance(plan["poor"], bool)
    assert isinstance(plan["quality"], float) and 0.0 <= plan["quality"] <= 1.0
    expected = "好吃" if plan["quality"] >= 0.66 else ("还行" if plan["quality"] >= 0.38 else "难吃")
    assert plan["taste"] == expected
    assert isinstance(plan["price"], (int, float)) and 0.0 <= plan["price"] <= 1e6
    if money is not None:
        assert 0.0 <= plan["price"] <= max(0.0, money)
    assert plan["venue"] in {"食堂", "家", "校外小店"}
    assert plan["name"] and plan["reason"] and plan["text"]
    assert plan["name"] in plan["text"] and plan["venue"] in plan["text"]
    if plan["taste"] == "难吃":
        assert isinstance(plan["defect"], str) and len(plan["defect"]) >= 8
        assert plan["defect"] in plan["text"]
    else:
        assert plan["defect"] is None
    assert plan["meal"] in {"其他", "午餐", "晚餐"}


# ---------------------------------------------------------------- 学段与旧存档

@pytest.mark.parametrize("stage, expected", [
    (None, "senior"), ("junior", "junior"), ("senior", "senior"),
    ("college", "college"), ("university", "college"),
    ("初中", "junior"), ("高中", "senior"), ("大学", "college"),
    ("College", "college"), ("unknown-stage", "senior"),
])
def test_stage_defaults_and_aliases(stage, expected):
    assert meals._stage_of(_state(stage)) == expected


def test_stage_sources_and_precedence():
    # 推荐 career.stage，其次 state.stage，再读演化层记录；meta 是最后的旧口径兜底。
    assert meals._stage_of(_state("junior", where="state")) == "junior"
    assert meals._stage_of(_state("college", where="evolution")) == "college"
    assert meals._stage_of(_state("大学", where="meta")) == "college"
    assert meals._stage_of(_state(None)) == "senior"
    s = _state("junior", where="state")
    s.career.stage = "college"
    assert meals._stage_of(s) == "college"
    s = _state(None)
    s.evolution["student_stage"] = {"stage": "college", "major": "计算机"}
    s.meta.stage = "junior"
    assert meals._stage_of(s) == "college"  # 演化层记录优先于旧 meta 兜底
    s.stage = "junior"
    assert meals._stage_of(s) == "junior"
    s.career.stage = "college"
    assert meals._stage_of(s) == "college"


def test_old_saved_state_still_uses_senior_rules():
    old = _state(None, money=800)
    plan = _plan(old, at_home=False, meal="午餐", rng_seed=3)
    assert meals._stage_of(old) == "senior"
    assert plan["venue"] in {"食堂", "校外小店"} and plan["poor"] is False
    if plan["venue"] == "食堂":
        assert plan["name"] in {d.name for d in meals._CAMPUS_LUNCH}
    else:
        assert plan["name"] in {d.name for d in meals._OUTSIDE_FOR_SCHOOL}


# ---------------------------------------------------------------- 契约、纯净与品质

def test_plan_is_pure_and_deterministic():
    state = _state("senior", 37.5)
    before = copy.deepcopy(state)
    a = _plan(state, meal="晚餐", at_home=True, rng_seed=123)
    b = _plan(state, meal="晚餐", at_home=True, rng_seed=123)
    assert a == b
    assert state == before  # 不扣钱、不写演化、不改 career
    _assert_contract(a, 37.5)


def test_required_keys_and_quality_thresholds_across_many_meals():
    tastes, names, qualities = set(), set(), set()
    for seed in range(180):
        for stage in ("junior", "college"):
            for meal in ("早餐", "午餐", "晚餐"):
                plan = _plan(_state(stage, 800), meal=meal, at_home=(seed % 2 == 0), rng_seed=seed)
                _assert_contract(plan, 800)
                tastes.add(plan["taste"]); names.add(plan["name"]); qualities.add(plan["quality"])
    assert tastes == {"好吃", "还行", "难吃"}
    assert len(names) > 35 and len(qualities) > 100


def test_every_menu_item_has_a_concrete_food_defect_not_a_preference():
    assert len(meals._ALL_DISHES) >= 45
    for dish in meals._ALL_DISHES:
        assert dish.name and dish.flaw and dish.price > 0
        # 缺陷必须是制作/储存问题，不是“我不爱吃辣/不爱香菜”。
        assert not any(word in dish.flaw for word in ("不爱吃", "不喜欢", "不合口味", "吃不惯"))
    assert len({dish.flaw for dish in meals._ALL_DISHES}) >= 40


def test_unpleasant_quality_always_has_defect_and_good_quality_never_does():
    for seed in range(120):
        plan = _plan(_state("junior", 500), at_home=False, meal="午餐", rng_seed=seed)
        if plan["taste"] == "难吃":
            assert plan["quality"] < 0.38 and plan["defect"]
            assert plan["text"].endswith("。") and plan["reason"]
        else:
            assert plan["defect"] is None
            assert "焦苦" not in plan["text"]


def test_money_does_not_change_this_meal_quality():
    # 相同随机流下，穷与富的学段/场所/档口可以不同，但这一顿本身的质量相同。
    poor = _plan(_state("college", 8), meal="午餐", at_home=False, rng_seed=99)
    rich = _plan(_state("college", 800), meal="午餐", at_home=False, rng_seed=99)
    assert poor["name"] != rich["name"]
    assert poor["quality"] == rich["quality"] and poor["taste"] == rich["taste"]
    assert poor["defect"] == rich["defect"]


# ---------------------------------------------------------------- 初高中：校内固定食堂

@pytest.mark.parametrize("stage", ["junior", "senior", None])
@pytest.mark.parametrize("meal", ["早餐", "午餐", "晚餐", "夜宵"])
def test_secondary_boarding_only_has_campus_canteen(stage, meal):
    for money in (0, 3, 10, 18, 800):
        state = _state(stage, money)
        state.meta.difficulty = "hard"  # 困难档在高中口径是住校，出不了校门
        plan = _plan(state, meal=meal, at_home=False, rng_seed=money + 1)
        _assert_contract(plan, money)
        assert plan["venue"] == "食堂"
    state = _state(stage, 800)
    state.meta.difficulty = "hard"
    rich = _plan(state, meal=meal, at_home=False, rng_seed=5)
    assert rich["poor"] is False and len(rich["reason"]) > 0
    assert "住校" in rich["reason"] or "不能出校门" in rich["reason"]


def test_secondary_school_poor_transitions_but_still_eats_in_canteen():
    for stage in ("junior", "senior"):
        for meal, line in (("早餐", 12), ("午餐", 19), ("晚餐", 18)):
            low_state, ok_state = _state(stage, line - 0.1), _state(stage, line)
            low_state.meta.difficulty = ok_state.meta.difficulty = "hard"  # 住校生固定在食堂比较预算档
            below = _plan(low_state, meal=meal, at_home=False, rng_seed=12)
            at = _plan(ok_state, meal=meal, at_home=False, rng_seed=12)
            assert below["poor"] is True and below["venue"] == "食堂"
            assert at["poor"] is False and at["venue"] == "食堂"
            assert below["name"] in {d.name for d in meals._CAMPUS_BUDGET[below["meal"]]}
            regular = meals._CAMPUS_BREAKFAST if below["meal"] == "其他" else (meals._CAMPUS_DINNER if below["meal"] == "晚餐" else meals._CAMPUS_LUNCH)
            assert at["name"] in {d.name for d in regular}
            assert below["defect"] is None or below["defect"]
        zero_state = _state(stage, 0)
        zero_state.meta.difficulty = "hard"
        zero = _plan(zero_state, meal="午餐", at_home=False, rng_seed=4)
        assert zero["price"] == 0.0 and zero["poor"] is True and zero["venue"] == "食堂"


def test_secondary_home_meal_quality_ignores_wallet_and_outing():
    # 相同随机流下，穷在家、宽裕在家做饭、宽裕出去吃，抽到的仍是同一份品质。
    for seed in range(36):
        plans = [
            _plan(_state("senior", 5), meal="午餐", at_home=True, rng_seed=seed),
            _plan(_state("senior", 800), meal="午餐", at_home=True, rng_seed=seed),
        ]
        assert plans[0]["quality"] == plans[1]["quality"]
        assert plans[0]["taste"] == plans[1]["taste"]
        # 品质相同则是否翻车相同；具体缺陷跟着各自点的菜走，不要求两份菜是一模一样的毛病。
        assert (plans[0]["defect"] is None) == (plans[1]["defect"] is None)
        if plans[0]["taste"] == "难吃":
            assert plans[0]["venue"] == "家" and plans[1]["venue"] in {"家", "校外小店"}
            assert plans[0]["defect"] in plans[0]["text"] and plans[1]["defect"] in plans[1]["text"]


def test_each_venue_has_its_own_grounded_note_pools():
    outside_names = {d.name for d in meals._OUTSIDE}
    # 每道校外菜都有独立的好吃反应，不把同一句万能夸词套到所有馆子头上。
    assert set(meals._OUTSIDE_GOOD_NOTES) == outside_names
    good = [note for dish in meals._OUTSIDE for note in meals._OUTSIDE_GOOD_NOTES[dish.name]]
    assert len(good) >= len(outside_names) * 2
    assert len(set(good)) == len(good)
    outside_pools = (
        meals._OUTSIDE_GOOD_GENERAL, meals._OUTSIDE_OK_NOTES, meals._OUTSIDE_BAD_ENDINGS, tuple(good),
    )
    for pool in outside_pools:
        assert len(pool) >= 3  # 同一类感受也有不同说法，不是一句话反复播
        for note in pool:
            assert not any(word in note for word in ("食堂", "学校", "宿舍", "大锅", "打饭窗口"))
    home_pools = (meals._GOOD_HOME_NOTES, meals._OK_HOME_NOTES)
    for pool in home_pools:
        assert len(pool) >= 4
        for note in pool:
            assert not any(word in note for word in ("食堂", "学校", "宿舍", "校外", "小店"))
    canteen_pools = (meals._GOOD_CANTEEN_NOTES, meals._OK_CANTEEN_NOTES)
    for pool in canteen_pools:
        assert len(pool) >= 6
        for note in pool:
            assert not any(word in note for word in ("宿舍", "校外", "小店", "下馆子"))
            assert not any(word in note for word in ("不爱吃", "不喜欢", "挑食", "吃不惯"))


def test_actual_outside_meals_use_only_outside_reactions_at_every_taste():
    # 从完整 planner 取样，而不是只检查常量：走读宽裕时会真正走到校外小店。
    plans = [_plan(_state("senior", 800), meal="午餐", at_home=True, rng_seed=s) for s in range(720)]
    outside = [p for p in plans if p["venue"] == "校外小店"]
    assert {p["taste"] for p in outside} == {"好吃", "还行", "难吃"}
    for plan in outside:
        _assert_contract(plan, 800)
        prefix = "去校外小店吃了%s，" % plan["name"]
        assert plan["text"].startswith(prefix)
        body = plan["text"][len(prefix):]
        assert not any(word in plan["text"] for word in ("食堂", "学校", "宿舍", "大锅", "打饭", "下馆子"))
        if plan["taste"] == "好吃":
            assert body in meals._OUTSIDE_GOOD_NOTES[plan["name"]]
            assert body not in meals._OUTSIDE_OK_NOTES and body not in meals._OK_CANTEEN_NOTES
        elif plan["taste"] == "还行":
            assert body in meals._OUTSIDE_OK_NOTES
            assert body not in meals._OUTSIDE_GOOD_NOTES[plan["name"]] and body not in meals._OK_CANTEEN_NOTES
        else:
            defect = plan["defect"]
            assert defect and defect in body
            ending = body[len(defect) + 1:]
            assert ending in meals._OUTSIDE_BAD_ENDINGS and ending not in meals._BAD_ENDINGS

    # 食堂普通餐有专门的呈现，不再与校外共用一句话；非难吃也没有被写成个人挑食。
    canteen = [_plan(_state("senior", 800), meal="午餐", at_home=False, rng_seed=s) for s in range(240)]
    canteen = [p for p in canteen if p["venue"] == "食堂"]
    ordinary = [p for p in canteen if p["taste"] == "还行"]
    assert ordinary
    for plan in ordinary:
        assert plan["defect"] is None and plan["text"].endswith("。")
        body = plan["text"][len("在学校食堂要了一份%s，" % plan["name"]):]
        assert body in meals._OK_CANTEEN_NOTES
        assert not any(word in plan["text"] for word in ("不爱吃", "不喜欢", "挑食", "吃不惯"))


# ---------------------------------------------------------------- 初高中：家中、走读与周末

@pytest.mark.parametrize("stage", ["junior", "senior"])
@pytest.mark.parametrize("meal", ["早餐", "早饭"])
def test_secondary_breakfast_at_home_even_with_money(stage, meal):
    for money, poor in ((0, True), (8, True), (11.9, True), (12, False), (800, False)):
        plan = _plan(_state(stage, money), meal=meal, at_home=True, rng_seed=21)
        _assert_contract(plan, money)
        assert plan["venue"] == "家" and plan["poor"] is poor
        pool = meals._HOME_BUDGET_BREAKFAST if poor else meals._HOME_BREAKFAST
        assert plan["name"] in {d.name for d in pool}
        assert plan["meal"] == "其他" and plan["label"] == "早饭"


@pytest.mark.parametrize("stage", ["junior", "senior"])
@pytest.mark.parametrize("meal", ["午餐", "晚餐"])
def test_secondary_away_from_school_prefers_outings_with_money_but_can_eat_home(stage, meal):
    # 走读生不在学校的午晚：有钱就常去校外换口味，不想出门时也可以在家吃。
    # 不锁死某粒种子或精确概率，只确认两种生活都存在且宽裕时外出是常态。
    plans = [_plan(_state(stage, 800), meal=meal, at_home=True, rng_seed=s) for s in range(480)]
    outside = [p for p in plans if p["venue"] == "校外小店"]
    home = [p for p in plans if p["venue"] == "家"]
    assert len(outside) + len(home) == len(plans)
    assert len(plans) * 0.68 <= len(outside) <= len(plans) * 0.90
    assert len(home) >= len(plans) * 0.08
    assert len(outside) > len(home)
    assert len({p["name"] for p in outside}) >= 8
    assert len({p["name"] for p in home}) >= 8
    for plan in plans:
        _assert_contract(plan, 800)
        assert plan["poor"] is False
    for plan in outside:
        assert plan["name"] in {d.name for d in meals._OUTSIDE_FOR_SCHOOL}
        assert plan["text"].startswith("去校外小店吃了%s，" % plan["name"])
        assert plan["price"] + meals.RESERVE <= 800.0
        assert "窗" not in plan["reason"]  # 外出选择不拿只供住校生的固定窗口当借口
    for plan in home:
        assert plan["name"] in {d.name for d in meals._HOME_REGULAR}
        assert plan["text"].startswith("在家里吃了%s，" % plan["name"])
        assert "今天在家吃" in plan["reason"]

    # 真想出门也得付得起。最便宜的校门口早饭/小吃 10 元，加 5 元应急预留，
    # 14.9 元还能吃家里做的，不够跟风买一份 10 元的小吃再留底。
    for money in (14.9, 14.99):
        tight = [_plan(_state(stage, money), meal=meal, at_home=True, rng_seed=s) for s in range(80)]
        assert {p["venue"] for p in tight} == {"家"}


def test_secondary_home_budget_bands_and_poor_keeps_defect_chance():
    # 晚餐常规线=13+5=18；最便宜校外小店14+5=19。18元刚好在家正常吃，17.9则收紧。
    regular = _plan(_state("senior", 18), meal="晚餐", at_home=True, rng_seed=3)
    tight = _plan(_state("senior", 17.9), meal="晚餐", at_home=True, rng_seed=3)
    assert regular["venue"] == "家" and regular["poor"] is False
    assert regular["name"] in {d.name for d in meals._HOME_REGULAR}
    assert tight["venue"] == "家" and tight["poor"] is True
    assert tight["name"] in {d.name for d in meals._HOME_BUDGET}
    rich_bad = [_plan(_state("senior", 800), meal="午餐", at_home=True, rng_seed=s) for s in range(160)]
    poor_bad = [_plan(_state("junior", 5), meal="午餐", at_home=True, rng_seed=s) for s in range(160)]
    assert any(p["taste"] == "难吃" and p["defect"] for p in rich_bad)
    assert any(p["taste"] == "难吃" and p["defect"] for p in poor_bad)
    # 手头紧仍可有好吃的一顿；不是穷就一律难吃。
    assert any(p["taste"] != "难吃" for p in poor_bad)
    assert any(p["taste"] == "好吃" for p in poor_bad)
    for plan in poor_bad:
        _assert_contract(plan, 5)


def test_secondary_partial_payment_never_overdraws():
    for money in (0.0, 0.3, 2.0, 4.9, 6.0, 13.0):
        plan = _plan(_state("junior", money), meal="午餐", at_home=True, rng_seed=8)
        _assert_contract(plan, money)
        assert plan["price"] <= money and plan["price"] >= 0.0
    assert _plan(_state("junior", 0), meal="午餐", at_home=True, rng_seed=8)["price"] == 0.0


# ---------------------------------------------------------------- 大学：丰富、阶梯预算、自由

def test_college_at_home_is_not_confined_to_home_or_canteen():
    plans = [_plan(_state("college", 800), meal="午餐", at_home=True, rng_seed=s) for s in range(240)]
    venues = {p["venue"] for p in plans}
    assert venues == {"食堂", "家", "校外小店"}
    caf = [p for p in plans if p["venue"] == "食堂"]
    assert len(caf) >= 100  # 在家也可以专门去食堂吃；不是被强制在家
    assert len({p["name"] for p in plans if p["venue"] == "家"}) >= 6
    for plan in plans:
        _assert_contract(plan, 800)


def test_college_at_school_is_also_free_to_go_off_campus_when_flush():
    plans = [_plan(_state("college", 800), meal="晚餐", at_home=False, rng_seed=s) for s in range(180)]
    venues = {p["venue"] for p in plans}
    assert venues == {"食堂", "校外小店"}
    assert all(p["venue"] != "家" for p in plans)
    assert sum(p["venue"] == "校外小店" for p in plans) >= 8


@pytest.mark.parametrize("meal", ["早餐", "午餐", "晚餐"])
def test_college_campus_has_multiple_price_tiers_and_rich_dishes(meal):
    plans = [_plan(_state("college", 800), meal=meal, at_home=False, rng_seed=s) for s in range(500)]
    caf = [p for p in plans if p["venue"] == "食堂"]
    assert len(caf) > 350
    prices = [p["price"] for p in caf]
    assert min(prices) <= 8.0  # 有基础保障窗口
    if meal != "早餐":
        assert max(prices) >= 22.0  # 也有特色现做/小炒
        names = {p["name"] for p in caf}
        assert {"水煮肉片", "酸菜鱼", "麻辣烫", "砂锅米线", "小炒黄牛肉", "兰州牛肉面", "陕西油泼面"} <= names
        assert len(names) == len({d.name for d in meals._UNI_MAIN})
        categories = {d.category for d in meals._UNI_MAIN}
        assert {"基础保障窗口", "自选窗口", "特色现做窗口", "小炒窗口", "地方风味窗口"} <= categories
    else:
        assert max(prices) >= 11.0
        assert {"豆浆油条", "杂粮煎饼", "武汉热干面", "鲜虾肠粉"} <= {p["name"] for p in caf}


def test_college_budget_controls_affordable_tier_not_quality():
    for money in (0.0, 4.6, 9.9, 15.0, 18.9, 22.0, 39.9, 800.0):
        for at_home in (False, True):
            for seed in range(12):
                plan = _plan(_state("college", money), meal="午餐", at_home=at_home, rng_seed=seed)
                _assert_contract(plan, money)
                if money == 0:
                    assert plan["price"] == 0.0
    poor_school = [_plan(_state("college", 9.9), meal="午餐", at_home=False, rng_seed=s) for s in range(120)]
    assert all(p["poor"] and p["venue"] == "食堂" for p in poor_school)
    basic = {d.name for d in meals._UNI_MAIN if d.category == "基础保障窗口"}
    assert all(p["name"] in basic for p in poor_school)
    poor_home = [_plan(_state("college", 9.9), meal="晚餐", at_home=True, rng_seed=s) for s in range(100)]
    assert {p["venue"] for p in poor_home} == {"食堂", "家"}
    assert all(p["poor"] for p in poor_home)
    for p in poor_home:
        if p["venue"] == "家":
            assert p["name"] in {d.name for d in meals._HOME_BUDGET}
        else:
            assert p["name"] in basic
    # 22 元只能点到 22 元以下（含）的菜，24 元小炒不会被选到。
    restricted = [_plan(_state("college", 22.0), meal="午餐", at_home=False, rng_seed=s) for s in range(200)]
    assert all(p["price"] <= 22.0 for p in restricted)
    assert "小炒黄牛肉" not in {p["name"] for p in restricted}
    # 39.9 是非贫困但只够普通档，几百次里也能见到高档品类；不要求每一档恰好命中。
    assert any(p["price"] >= 18 for p in [_plan(_state("college", 39.9), meal="午餐", at_home=False, rng_seed=s) for s in range(100)])
    # 相同随机流，10 元和 800 元品质一致，但菜品档位不同。
    poor = _plan(_state("college", 9.9), meal="午餐", at_home=False, rng_seed=321)
    rich = _plan(_state("college", 800), meal="午餐", at_home=False, rng_seed=321)
    assert poor["quality"] == rich["quality"] and poor["taste"] == rich["taste"]
    assert poor["defect"] == rich["defect"]
    # 富时也可能刚好挑到同一份便宜菜，不能用单个随机流断言价格必然更高。
    assert max(p["price"] for p in [_plan(_state("college", 800), meal="午餐", at_home=False, rng_seed=s) for s in range(100)]) > max(p["price"] for p in poor_school)


def test_college_budget_changes_tier_choice_distribution():
    # 同样是“不贫困但钱不算特别多”与“宽裕”，小炒/特色档位出现的比例应随余额上升；
    # 穷时只剩基础保障，富时也不是顿顿最贵，仍会吃普通窗口。
    def sample(money, seeds=320):
        return [_plan(_state("college", money), meal="午餐", at_home=False, rng_seed=s) for s in range(seeds)]

    tight, ample = sample(22.0), sample(800.0)
    tight_campus = [p for p in tight if p["venue"] == "食堂"]
    ample_campus = [p for p in ample if p["venue"] == "食堂"]
    assert all(p["price"] <= 22.0 for p in tight)
    assert any(p["price"] >= 22.0 for p in ample_campus)
    assert any(p["price"] <= 8.0 for p in ample_campus)  # 有钱也可能随便吃一顿基础保障
    assert sum(p["price"] >= 20.0 for p in ample_campus) > sum(p["price"] >= 20.0 for p in tight_campus)
    affordable_names = {d.name for d in meals._UNI_MAIN if d.price <= 22.0}
    assert len({p["name"] for p in tight_campus}) >= 8
    assert len({p["name"] for p in ample_campus}) >= 18
    assert {p["name"] for p in tight_campus} <= affordable_names


def test_college_unknown_legacy_stage_cannot_leak_underage_rules_into_college():
    for where in ("career", "state", "evolution", "meta"):
        state = _state("college" if where != "meta" else "大学", where=where)
        plan = _plan(state, meal="午餐", at_home=True, rng_seed=2)
        _assert_contract(plan, 800)
    # 学段别名 university 也可用；默认 senior 的校内只吃中学食堂，不会出现大学特色菜。
    old_alias = _state("university", where="career")
    assert meals._stage_of(old_alias) == "college"
    assert meals._stage_of(NS()) == "senior"  # 连 career/meta 都没有的空旧对象也不炸

