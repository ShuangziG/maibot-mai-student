# -*- coding: utf-8 -*-
"""桌面小角落与家里零食抽屉：零花钱拆分、危险消费硬闸、在家边界、送礼来源与身体投喂。"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import os
import random
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.models import WorldState  # noqa: E402
from sim import stuff  # noqa: E402
from interfaces import trend  # noqa: E402
from voice import share as share_mod  # noqa: E402


def _install_sdk_stubs():
    if "maibot_sdk" in sys.modules:
        return
    sdk = types.ModuleType("maibot_sdk")

    class PluginConfigBase:
        pass

    class MaiBotPlugin:
        def __init__(self):
            self.config = None
            self.ctx = None

    sdk.Field = lambda *a, **k: k.get("default")
    sdk.PluginConfigBase = PluginConfigBase
    sdk.MaiBotPlugin = MaiBotPlugin
    sdk.HookHandler = lambda *a, **k: (lambda fn: fn)
    sdk.API = lambda *a, **k: (lambda fn: fn)
    sdk_types = types.ModuleType("maibot_sdk.types")
    sdk_types.ErrorPolicy = SimpleNamespace(SKIP="skip")
    sdk_types.HookMode = SimpleNamespace(BLOCKING="blocking", OBSERVE="observe")
    sdk_types.HookOrder = SimpleNamespace(LATE="late")
    sdk.types = sdk_types
    sys.modules["maibot_sdk"] = sdk
    sys.modules["maibot_sdk.types"] = sdk_types


def _load_plugin_module():
    _install_sdk_stubs()
    package_name = "maibot_student_life_stuff_test"
    if package_name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            package_name, ROOT / "__init__.py",
            submodule_search_locations=[str(ROOT)],
        )
        assert spec and spec.loader
        package = importlib.util.module_from_spec(spec)
        sys.modules[package_name] = package
        spec.loader.exec_module(package)
    return importlib.import_module(package_name + ".plugin")


plugin_mod = _load_plugin_module()

NOW = datetime(2026, 12, 26, 15, 30)  # 周六下午在家空闲时段


def _stuff_cfg(**over):
    base = dict(enabled=True, pocket_ratio=0.25, pocket_cap=400.0,
                daily_snack_limit=2, gift_bind_enabled=True)
    base.update(over)
    return SimpleNamespace(**base)


class _FakeBridge:
    def __init__(self, online=True, ok=True, accepted=True):
        self.online = online
        self.ok = ok
        self.accepted = accepted
        self.calls = []

    def available(self):
        return self.online

    async def write(self, actions):
        self.calls.append(list(actions))
        if not self.ok:
            return [{"op": "log_meal", "ok": False, "accepted": False,
                     "error": "身体拒收测试", "refused": ["模拟拒收"]}]
        return [{"op": "log_meal", "ok": True, "accepted": self.accepted,
                 "refused": None, "request_id": actions[0].get("request_id")}]


def _make_plugin(monkeypatch, *, at_home=True, loc=None, slot_kind="free", bridge=None):
    plugin = plugin_mod.MaiStudentPlugin()
    st = WorldState()
    st.needs.money = 800.0
    loc_name = loc if loc is not None else ("家" if at_home else "教室")
    plugin.world = SimpleNamespace(
        state=st,
        engine=SimpleNamespace(snapshot=lambda _now: {"now": {"kind": slot_kind, "slot_name": "测试"}}),
    )
    plugin._data_dir = None
    plugin.config = SimpleNamespace(
        world=SimpleNamespace(enabled=True),
        engine=SimpleNamespace(tick_seconds=60),
        stuff=_stuff_cfg(),
        voice=SimpleNamespace(target_qq="", proactive_enabled=True, adaptive_rhythm=False,
                              quiet_in_class=True, planner_trigger=True, share_threshold=0.55),
        llm=SimpleNamespace(enabled=False, task_for=lambda _: "utils"),
    )
    if bridge is not None:
        plugin.bridge = bridge
    monkeypatch.setattr(plugin, "_save", lambda *a, **k: None)
    monkeypatch.setattr(plugin, "_home_status", lambda _now: (at_home, loc_name, slot_kind))
    async def _targets():
        return ["stream-1"]
    monkeypatch.setattr(plugin, "_speech_targets", _targets)
    plugin.triggers = []

    async def _trigger(targets, impulse, now=None):
        plugin.triggers.append((list(targets), impulse))
        return True

    monkeypatch.setattr(plugin, "_trigger_planner_speech", _trigger)
    monkeypatch.setattr(plugin_mod.random, "random", lambda: 0.5)
    return plugin


# ---------------------------------------------------------------- 池子与零花钱

def test_snack_pool_food_keys_and_portions_are_safe():
    assert len(stuff.SNACKS) >= 18
    for s in stuff.SNACKS:
        assert isinstance(s.food_key, str) and s.food_key.isascii()
        assert s.kind in ("snack", "drink")
        assert 0.05 <= s.portion <= 3.0
        assert 1.0 <= s.price <= 8.0
        assert s.shelf_days >= 10


def test_snack_food_keys_match_body_foods_when_source_available():
    body_dir = os.environ.get("MAI_BODY_DIR") or (
        r"C:\Users\Shuangzi_Guang\AppData\Roaming\MaiBotOneKeyDesktop\dfc50fde2ba0"
        r"\modules\MaiBot\bots\56a06fa04b0b4e36910e9bdd3845d970\plugins\maibot-body-emulator"
    )
    if not os.path.isdir(os.path.join(body_dir, "body")):
        return  # 没有本机身体仓库的环境跳过这一项
    sys.path.insert(0, body_dir)
    try:
        import importlib as il
        food_mod = il.import_module("body.food")
        if hasattr(food_mod, "_load_food_extra"):
            food_mod._load_food_extra()
        for s in stuff.SNACKS:
            f = food_mod.FOODS.get(s.food_key)
            assert f is not None, f"食物 key 不在身体 FOODS：{s.food_key}"
            assert bool(f.selectable), f"食物 key 不可选：{s.food_key}"
    finally:
        if body_dir in sys.path:
            sys.path.remove(body_dir)


def test_initial_split_is_600_200_and_idempotent():
    st = WorldState()
    st.needs.money = 800.0
    assert stuff.maintenance(st, NOW, 0.25, 400.0) is True
    assert st.needs.money == 600.0
    assert stuff.pocket_of(st) == 200.0
    # 再跑一遍不再重复划拨
    assert stuff.maintenance(st, NOW + timedelta(hours=1), 0.25, 400.0) is False
    assert st.needs.money == 600.0 and stuff.pocket_of(st) == 200.0


def test_30_day_allowance_topup_moves_from_granted_money_and_respects_cap():
    st = WorldState()
    st.needs.money = 800.0
    stuff.maintenance(st, NOW, 0.25, 400.0)  # split → 600 meal + 200 pocket
    # 发钱前夜 day_no 刚跳到 30、allowance_grants=0：绝不能提前从旧饭钱里搬
    st.career.day_no = 30
    stuff.maintenance(st, NOW, 0.25, 400.0, allowance_grants=0)
    assert stuff.pocket_of(st) == 200.0 and st.needs.money == 600.0
    # 模拟引擎日结发了 1800 生活费到 needs.money（同一拍末尾 day_no 已跳到 31）
    st.career.day_no = 31
    st.needs.money += stuff.ALLOWANCE_GRANT
    total_before = st.needs.money + stuff.pocket_of(st)
    stuff.maintenance(st, NOW, 0.25, 400.0, allowance_grants=1)
    # 比例 450，但 pocket_cap 只剩 200 空间 → 只搬 200，零花钱攒满 400，总额守恒
    assert stuff.pocket_of(st) == 400.0
    assert st.needs.money + stuff.pocket_of(st) == total_before
    pocket_after = stuff.pocket_of(st)
    meal_after = st.needs.money
    # 同一笔发钱下一轮不再重复划（引擎下一轮 notes 里没有新的到账 note，grants=0）
    stuff.maintenance(st, NOW + timedelta(hours=2), 0.25, 400.0, allowance_grants=0)
    assert stuff.pocket_of(st) == pocket_after and st.needs.money == meal_after


# ---------------------------------------------------------------- 危险消费闸

def test_quote_levels_safe_tight_danger_and_pay_for():
    st = WorldState()
    st.career.day_no = 5
    st.needs.money = 800.0
    stuff.maintenance(st, NOW, 0.25, 400.0)  # pocket 200

    q_safe = stuff.quote_purchase(st, 15.0)
    assert q_safe["level"] == "safe" and q_safe["use_meal"] == 0.0
    stuff.pay_for(st, q_safe)
    assert stuff.pocket_of(st) == 185.0 and st.needs.money == 600.0

    # 把零花钱花到只剩 10 块：45 元的摆件需要动饭钱 35 元，饭钱 600-35=565 高于底线
    st.evolution[stuff.LEDGER_KEY]["pocket"] = 10.0
    q_tight = stuff.quote_purchase(st, 45.0)
    assert q_tight["level"] == "tight" and q_tight["use_meal"] == 35.0
    stuff.pay_for(st, q_tight)
    assert stuff.pocket_of(st) == 0.0 and st.needs.money == 565.0

    # 零花钱 5 块、饭钱只剩 100：买个 40 元的，买完饭钱 65 撑不到发薪日（底线 >=45 且剩 25 天每天 15）
    st.evolution[stuff.LEDGER_KEY]["pocket"] = 5.0
    st.needs.money = 100.0
    q_danger = stuff.quote_purchase(st, 40.0)
    assert q_danger["level"] == "danger"
    assert "危险" in q_danger["reason"]


def test_commit_caution_never_deducts_money_or_adds_items():
    st = WorldState()
    st.needs.money = 100.0
    box = stuff.ledger(st, create=True)
    box["split_done"] = True
    box["pocket"] = 5.0
    q = stuff.quote_purchase(st, 40.0)
    assert q["level"] == "danger"
    talked = stuff.commit_caution(st, "卡皮巴拉小木鱼摆件", "capybara_mokugyo", "trinket", 9.9, q, NOW)
    assert talked is True
    assert st.needs.money == 100.0 and stuff.pocket_of(st) == 5.0
    assert box["desk"] == [] and box["pantry"] == []
    assert box["wants"][0]["key"] == "capybara_mokugyo"
    # 同一天同一类纠结最多生成一条说话趋势
    assert stuff.commit_caution(st, "多肉小盆栽", "succulent_pot", "trinket", 12.0, q, NOW) is False
    facts = [t["fact"] for t in box["talk"]]
    assert any("根本没下单" in f for f in facts)


# ---------------------------------------------------------------- 在家专用边界

def test_home_predicate_is_strict_location_house():
    assert stuff.is_home_location("家") is True
    for loc in ("学校", "教室", "宿舍", "教学楼", "食堂", "路上", "回家路上", "校外", "校园", ""):
        assert stuff.is_home_location(loc) is False


def test_summary_text_never_mentions_desk_or_snacks_outside_home():
    st = WorldState()
    box = stuff.ledger(st, create=True)
    box["desk"].append({"key": "capybara_mokugyo", "name": "卡皮巴拉小木鱼摆件", "short": "小木鱼",
                        "source": "user_gift"})
    box["pantry"].append({"skey": "steam_cake", "name": "港式蒸蛋糕", "short": "蒸蛋糕",
                          "food_key": "ChiffonCake", "kind": "snack", "count": 2, "unit": "包",
                          "portion": 0.4, "expires_day": "2027-01-10"})
    assert stuff.summary_text(st, NOW, at_home=True, slot_kind="free")
    assert stuff.summary_text(st, NOW, at_home=False, slot_kind="free") == ""
    for bad_kind in ("sleep", "class", "study", "exam"):
        assert stuff.summary_text(st, NOW, at_home=True, slot_kind=bad_kind) == ""


def test_desk_place_kind_college_and_boarding_vs_day_student():
    for diff in ("easy", "normal", "hard"):
        st = WorldState()
        st.career.stage = "college"
        st.meta.stage = "college"
        st.meta.difficulty = diff
        assert stuff.desk_place_kind(st) == "dorm"
    # 中学住宿（困难档）放宿舍，走读（普通/简单）放家里
    st_b = WorldState()
    st_b.career.stage = "senior"
    st_b.meta.difficulty = "hard"
    assert stuff.desk_place_kind(st_b) == "dorm"
    st_b.meta.difficulty = "normal"
    assert stuff.desk_place_kind(st_b) == "home"
    cfg_cn = SimpleNamespace(world=SimpleNamespace(difficulty="困难"))
    st_b.meta.difficulty = ""
    assert stuff.desk_place_kind(st_b, cfg_cn) == "dorm"


def test_real_home_status_college_only_dorm_and_awake(monkeypatch):
    plugin = _make_plugin(monkeypatch, loc="宿舍", slot_kind="free")
    st = plugin.world.state
    st.career.stage = "college"
    st.evolution["student_stage"] = "college"
    plugin.config.world.difficulty = "普通"
    # 换成未打桩的真实 _home_status
    monkeypatch.setattr(plugin, "_home_status",
                       plugin_mod.MaiStudentPlugin._home_status.__get__(plugin))
    ls_mod = importlib.import_module(plugin_mod.__package__ + ".interfaces.life_state")
    state_box = {"location": "宿舍", "kind": "free"}
    monkeypatch.setattr(ls_mod, "build_life_state",
                        lambda *a, **k: {"current": dict(state_box)})

    base_ts = datetime(2026, 12, 26, 10, 0)
    for i, (loc, kind, expected) in enumerate([
        ("宿舍", "free", True), ("宿舍", "rest", True), ("宿舍", "sleep", False),
        ("家", "free", False), ("教室", "free", False), ("教室", "class", False),
        ("食堂", "meal", False), ("图书馆", "free", False), ("校外", "free", False),
    ]):
        state_box.update(location=loc, kind=kind)
        at_spot, got_loc, _ = plugin._home_status(base_ts + timedelta(minutes=i))
        assert at_spot is expected, (loc, kind, got_loc)
        assert got_loc == loc
        assert got_loc == loc

    # 同一大学生切到中学走读身份后，收纳地立刻变回家，宿舍反而不算
    st.career.stage = "senior"
    st.evolution["student_stage"] = "senior"
    st.meta.stage = "senior"
    st.meta.difficulty = "normal"
    plugin.config.world.difficulty = "普通"
    state_box.update(location="家", kind="free")
    assert plugin._home_status(base_ts + timedelta(minutes=30))[0] is True
    state_box.update(location="宿舍", kind="free")
    assert plugin._home_status(base_ts + timedelta(minutes=31))[0] is False


def test_dorm_labels_in_text_summary_and_promise():
    st = WorldState()
    box = stuff.ledger(st, create=True)
    box["desk"].append({"key": "capybara_mokugyo", "name": "卡皮巴拉小木鱼摆件", "short": "小木鱼",
                        "source": "user_gift"})
    box["pantry"].append({"skey": "steam_cake", "name": "港式蒸蛋糕", "short": "蒸蛋糕",
                          "food_key": "ChiffonCake", "kind": "snack", "count": 2, "unit": "包",
                          "portion": 0.4, "expires_day": "2027-01-10"})
    note = stuff.summary_text(st, NOW, at_home=True, slot_kind="free", place_label="宿舍")
    assert "宿舍床位书桌角" in note and "宿舍桌下零食柜" in note and "家里" not in note

    plan = stuff.plan_eat(st, NOW, random.Random(3), daily_limit=2)
    stuff.commit_eat(st, plan, NOW, place_label="宿舍")
    assert any("在宿舍" in t["fact"] and "在家" not in t["fact"] for t in box["talk"])
    assert any("在宿舍" in str(e.get("text") or "") for e in st.recent)

    chip_snack = next(s for s in stuff.SNACKS if "薯片" in s.name)
    assert stuff.commit_promise(st, {"kind": "snack", "key": chip_snack.key, "name": chip_snack.name,
                                     "short": chip_snack.short, "price": chip_snack.price}, NOW, random.Random(1),
                                place_label="宿舍") is True
    assert any("宿舍桌下零食柜" in t["fact"] and "家里" not in t["fact"] for t in box["talk"])


def test_plugin_tick_in_dorm_unwraps_user_gift_with_dorm_label(monkeypatch):
    bridge = _FakeBridge(online=True)
    plugin = _make_plugin(monkeypatch, at_home=True, loc="宿舍", slot_kind="free", bridge=bridge)
    st = plugin.world.state
    st.career.stage = "college"
    box = stuff.ledger(st, create=True)
    box["split_done"] = True
    box["pocket"] = 200.0
    stuff.add_promise(st, {"kind": "trinket", "key": "plaster_cat", "name": "歪头小石膏猫摆件",
                           "short": "歪头小猫", "price": 9.9}, "给你买歪头小猫", NOW - timedelta(hours=10))
    money0 = st.needs.money
    monkeypatch.setattr(stuff, "plan_eat", lambda *a, **k: None)
    monkeypatch.setattr(stuff, "plan_restock", lambda *a, **k: None)
    monkeypatch.setattr(stuff, "plan_trinket", lambda *a, **k: None)
    asyncio.run(plugin._maybe_stuff(NOW))
    assert [d["key"] for d in box["desk"]] == ["plaster_cat"]
    assert box["desk"][0]["source"] == "user_gift"
    assert any("在宿舍" in str(e.get("text") or "") for e in st.recent)
    assert st.needs.money == money0 and stuff.pocket_of(st) == 200.0


def test_plugin_tick_at_school_never_eats_delivers_or_mentions_desk(monkeypatch):
    bridge = _FakeBridge(online=True)
    plugin = _make_plugin(monkeypatch, at_home=False, loc="学校", slot_kind="free", bridge=bridge)
    st = plugin.world.state
    box = stuff.ledger(st, create=True)
    box["split_done"] = True
    box["pocket"] = 200.0
    box["pantry"] = [{"skey": "steam_cake", "name": "港式蒸蛋糕", "short": "蒸蛋糕",
                      "food_key": "ChiffonCake", "kind": "snack", "count": 4, "unit": "包",
                      "portion": 0.4, "expires_day": "2027-02-01"}]
    box["desk"] = [{"key": "capybara_mokugyo", "name": "卡皮巴拉小木鱼摆件", "short": "小木鱼", "source": "self"}]
    # 塞一条早就该到的礼物，人在学校也绝不能拆进家里桌面
    stuff.add_promise(st, {"kind": "trinket", "key": "plaster_cat", "name": "歪头小石膏猫摆件",
                           "short": "歪头小猫", "price": 9.9}, "给你买歪头小猫", NOW - timedelta(hours=10))
    for r in box["talk"]:
        r["spoken"] = True
    box["talk"] = []

    for loc in ("学校", "宿舍", "教室", "食堂", "路上", "回家路上"):
        monkeypatch.setattr(plugin, "_home_status", lambda _now, l=loc: (False, l, "free"))
        monkeypatch.setattr(plugin_mod.random, "random", lambda: 0.0)  # 把概率全推满也不许动作
        for hour in range(0, 23, 3):
            now = datetime(2026, 12, 26, 7, 0) + timedelta(hours=hour)
            asyncio.run(plugin._maybe_stuff(now))

    assert len(box["pantry"]) == 1 and box["pantry"][0]["count"] == 4
    assert [d["key"] for d in box["desk"]] == ["capybara_mokugyo"]
    assert bridge.calls == []
    assert st.needs.money == 800.0 and stuff.pocket_of(st) == 200.0
    assert box["talk"] == []
    assert len(box["promises"]) == 1  # 礼物还在路上，等回家才拆
    view = {"kind": "free", "timeline": [{"name": "自习", "start": "08:00", "end": "10:00", "kind": "study"}]}
    planner, replyer = trend.trend_texts(view, {"hunger": 0.5}, [])
    assert "小木鱼" not in planner and "蒸蛋糕" not in planner
    assert "小木鱼" not in replyer and "蒸蛋糕" not in replyer


def test_maybe_speak_filters_stuff_when_not_at_home(monkeypatch):
    plugin = _make_plugin(monkeypatch, at_home=False, loc="教学楼")
    st = plugin.world.state

    async def _streams():
        return ["stream-1"]

    monkeypatch.setattr(plugin, "_speech_targets", _streams)
    monkeypatch.setattr(plugin, "_attempt_ready", lambda *a, **k: True)
    monkeypatch.setattr(share_mod, "gate", lambda *a, **k: (True, ""))
    monkeypatch.setattr(plugin, "_photo_impulse", lambda *a, **k: _async_val(None))

    # 不在 home（如教学楼）时，即使有待分享的小物趋势也滤掉、不递 planner、不销账
    talk_box = stuff.ledger(st, create=True)
    talk_box["talk"] = [{"id": "real_t1", "why": "想吃零食", "fact": "在家拆了一包薯片吃，解馋了",
                         "weight": 0.9, "at": NOW.isoformat()}]
    asyncio.run(plugin._maybe_speak(NOW, []))
    assert plugin.triggers == []
    assert len(talk_box["talk"]) == 1

    # 在家时才递给 planner，并标为已递出，下一拍不再重复递
    monkeypatch.setattr(plugin, "_home_status", lambda _now: (True, "家", "free"))

    async def _run():
        await plugin._maybe_speak(NOW, [])
        assert len(plugin.triggers) == 1
        assert plugin.triggers[0][1].kind == "stuff"
        assert talk_box["talk"] == []
        monkeypatch.setattr(plugin, "_attempt_ready", lambda *a, **k: False)
        await plugin._maybe_speak(NOW + timedelta(hours=1), [])
        assert len(plugin.triggers) == 1

    asyncio.run(_run())


async def _async_val(v):
    return v


# ---------------------------------------------------------------- 吃零食与身体投喂

def test_eat_commits_only_after_bridge_ok_and_uses_exact_english_key(monkeypatch):
    bridge = _FakeBridge(online=True, ok=True, accepted=True)
    plugin = _make_plugin(monkeypatch, at_home=True, bridge=bridge)
    st = plugin.world.state
    box = stuff.ledger(st, create=True)
    box["split_done"] = True
    box["pantry"] = [{"skey": "cucumber_chips", "name": "黄瓜味薯片", "short": "薯片",
                      "food_key": "PotatoChips", "kind": "snack", "count": 2, "unit": "包",
                      "portion": 0.5, "smelly": True, "expires_day": "2027-01-10"}]
    plan = stuff.plan_eat(st, NOW, random.Random(1), daily_limit=2)
    assert plan is not None and plan["food_key"] == "PotatoChips"
    ok = asyncio.run(plugin._stuff_eat(plan, NOW))
    assert ok is True
    assert box["pantry"][0]["count"] == 1
    assert box["stats"]["snack_count"] == 1
    action = bridge.calls[0][0]
    assert action["items"] == ["PotatoChips"]
    assert action["meal_kind"] == "snack"
    assert isinstance(action["portion"], float)
    assert action["request_id"]
    # 事实里明确「在家」，且模型没编别的食物
    assert "在家" in box["talk"][-1]["fact"] and "薯片" in box["talk"][-1]["fact"]


def test_eat_bridge_rejected_keeps_inventory_and_money_and_cools_down(monkeypatch):
    bridge = _FakeBridge(online=True, ok=False)
    plugin = _make_plugin(monkeypatch, at_home=True, bridge=bridge)
    st = plugin.world.state
    box = stuff.ledger(st, create=True)
    box["split_done"] = True
    box["pocket"] = 200.0
    box["pantry"] = [{"skey": "latiao_small", "name": "小包辣条", "short": "辣条",
                      "food_key": "Latiao", "kind": "snack", "count": 1, "unit": "包",
                      "portion": 0.6, "smelly": True, "expires_day": "2027-01-10"}]
    plan = stuff.plan_eat(st, NOW, random.Random(1), daily_limit=2)
    ok = asyncio.run(plugin._stuff_eat(plan, NOW))
    assert ok is False
    assert box["pantry"][0]["count"] == 1
    assert st.needs.money == 800.0 and stuff.pocket_of(st) == 200.0
    assert box["talk"] == []
    # 拒收后 2 小时内不再反复尝试投喂身体
    assert stuff.plan_eat(st, NOW + timedelta(minutes=30), random.Random(2), daily_limit=2) is None


def test_eat_offline_bridge_falls_back_to_local_without_crashing(monkeypatch):
    bridge = _FakeBridge(online=False)
    plugin = _make_plugin(monkeypatch, at_home=True, bridge=bridge)
    st = plugin.world.state
    box = stuff.ledger(st, create=True)
    box["pantry"] = [{"skey": "milk_bread", "name": "奶香手撕小面包", "short": "小面包",
                      "food_key": "Bread", "kind": "snack", "count": 1, "unit": "包",
                      "portion": 0.6, "expires_day": "2027-01-10"}]
    plan = stuff.plan_eat(st, NOW, random.Random(3), daily_limit=2)
    ok = asyncio.run(plugin._stuff_eat(plan, NOW))
    assert ok is True and bridge.calls == []
    assert box["pantry"] == []


def test_daily_snack_limit_and_two_hour_gap_enforced():
    st = WorldState()
    box = stuff.ledger(st, create=True)
    for i in range(6):
        s = stuff.SNACKS[i]
        box["pantry"].append({"skey": s.key, "name": s.name, "short": s.short,
                              "food_key": s.food_key, "kind": s.kind, "count": 3, "unit": s.unit,
                              "portion": s.portion, "expires_day": "2027-01-10"})
    # 每 130 分钟吃一次，吃到第 3 次计划返回 None（限额 2）
    t = NOW
    for _ in range(2):
        plan = stuff.plan_eat(st, t, random.Random(1), daily_limit=2)
        assert plan is not None
        stuff.commit_eat(st, plan, t)
        t += timedelta(minutes=130)
    assert stuff.plan_eat(st, t, random.Random(1), daily_limit=2) is None


# ---------------------------------------------------------------- 礼物承诺绑定

def test_match_gift_promise_positive_wants_and_negatives():
    st = WorldState()
    hit = stuff.match_gift_promise("行吧，我给你买个卡皮巴拉小木鱼", st)
    assert hit and hit["key"] == "capybara_mokugyo" and hit["kind"] == "trinket"

    hit2 = stuff.match_gift_promise("送你两包辣条当宵夜", st)
    assert hit2 and hit2["key"] == "latiao_small" and hit2["kind"] == "snack"

    # 优先命中她想要清单 + 指代「那个」
    box = stuff.ledger(st, create=True)
    box["wants"] = [{"key": "toast_squishy", "name": "慢回弹小吐司捏捏", "price": 12.0,
                     "kind": "trinket", "day": NOW.date().isoformat()}]
    hit3 = stuff.match_gift_promise("那就给你买那个吧", st)
    assert hit3 and hit3["key"] == "toast_squishy"

    negatives = [
        "不给你买木鱼", "别买捏捏了", "没钱买，以后再说吧", "凭什么给你买那个",
        "我给你买木鱼吗？", "我自己买木鱼", "不是给你买，是我自己要", "今天天气不错",
        # review 回归：过去式已买、已收到追问、商量试探语气都不是新承诺
        "昨天给你买的那个亚克力立牌收到了吧", "上次给你买的巧克力还喜欢吧",
        "给你买个木鱼好不好", "先给你买包薯片怎么样", "我考虑给你买个小夜灯",
        "刚给你买的辣条收到了吗",
    ]
    for text in negatives:
        assert stuff.match_gift_promise(text, st) is None, text
    # 正常口语承诺（句尾带「吧」不带疑问试探词）仍正常认
    ok_hit = stuff.match_gift_promise("好，送你两包辣条吧", st)
    assert ok_hit and ok_hit["kind"] == "snack"


def test_promise_delivery_marks_user_gift_and_never_costs_her_money(monkeypatch):
    bridge = _FakeBridge(online=True, ok=True)
    plugin = _make_plugin(monkeypatch, at_home=True, bridge=bridge)
    st = plugin.world.state
    box = stuff.ledger(st, create=True)
    box["split_done"] = True
    box["pocket"] = 200.0
    money0 = st.needs.money

    assert stuff.add_promise(st, {"kind": "trinket", "key": "capybara_mokugyo",
                                  "name": "卡皮巴拉小木鱼摆件", "short": "小木鱼", "price": 9.9},
                             "给你买个小木鱼", NOW - timedelta(hours=7), msg_id="m1") is True
    # 同一条消息重复进来不重复挂
    assert stuff.add_promise(st, {"kind": "trinket", "key": "capybara_mokugyo",
                                  "name": "卡皮巴拉小木鱼摆件", "short": "小木鱼", "price": 9.9},
                             "给你买个小木鱼", NOW - timedelta(hours=7), msg_id="m1") is False
    # 已收到的承诺不再重复挂
    assert stuff.add_promise(st, {"kind": "trinket", "key": "capybara_mokugyo",
                                  "name": "卡皮巴拉小木鱼摆件", "short": "小木鱼", "price": 9.9},
                             "再给你买个小木鱼", NOW, msg_id="m2") is False

    # 在家闲下来时 _maybe_stuff 拆包入账（把概率全关到不买东西，只走礼物拆包）
    monkeypatch.setattr(stuff, "plan_eat", lambda *a, **k: None)
    monkeypatch.setattr(stuff, "plan_restock", lambda *a, **k: None)
    monkeypatch.setattr(stuff, "plan_trinket", lambda *a, **k: None)
    asyncio.run(plugin._maybe_stuff(NOW))

    desk = box["desk"]
    assert len(desk) == 1 and desk[0]["key"] == "capybara_mokugyo"
    assert desk[0]["source"] == "user_gift"
    assert desk[0]["source_label"] == "你答应给我买的"
    assert st.needs.money == money0 and stuff.pocket_of(st) == 200.0
    assert any("你答应给我买的" in t["fact"] for t in box["talk"])
    # 在家时手边摘要里也会写成「你送的」
    note = stuff.summary_text(st, NOW, at_home=True, slot_kind="free")
    assert "你送的小木鱼" in note
    # 在学校时手边摘要为空，绝不会带出来
    assert stuff.summary_text(st, NOW, at_home=False, slot_kind="free") == ""


def test_desk_cap_prefers_evicting_self_bought_over_user_gift():
    st = WorldState()
    for i in range(4):
        item = stuff.TRINKETS[i]
        stuff._place_on_desk(st, item, NOW + timedelta(days=i), source="self")
    # 第 5 个位置给你送的
    gift = stuff.TRINKETS[10]
    stuff._place_on_desk(st, gift, NOW + timedelta(days=5), source="user_gift")
    # 第 6 个新摆件进来：应换掉最旧的自己买的那件，保留你送的
    sixth = stuff.TRINKETS[20]
    stuff._place_on_desk(st, sixth, NOW + timedelta(days=6), source="self")
    box = stuff.ledger(st, create=False)
    keys = [d["key"] for d in box["desk"]]
    assert len(keys) == 5
    assert gift.key in keys
    assert stuff.TRINKETS[0].key not in keys
    assert len(box["stash"]) == 1


def test_food_gift_eaten_mentions_it_was_yours_and_honors_share_accept():
    st = WorldState()
    box = stuff.ledger(st, create=True)
    s = stuff.SNACK_BY_KEY["steam_cake"]
    stuff._add_to_pantry(box, s, 2, NOW - timedelta(days=1), from_user=True)
    plan = stuff.plan_eat(st, NOW, random.Random(5), daily_limit=2)
    assert plan and plan["from_user"] is True
    stuff.commit_eat(st, plan, NOW)
    fact = box["talk"][-1]["fact"]
    assert "你买的" in fact
    imp = share_mod.Impulse("stuff", "她刚吃了你买的蒸蛋糕", fact, 0.6, ref_id="x1")
    # 常见自然成话能通过 accept，且不会允许编数字
    assert share_mod.accept("刚拆了你给我买的蒸蛋糕，还挺好吃的", imp) is True
    assert share_mod.accept("刚拆了12个你给我买的蒸蛋糕", imp) is False


def test_share_candidates_and_fallback_and_prompt_guard():
    st = WorldState()
    box = stuff.ledger(st, create=True)
    stuff._queue_talk(st, NOW, "caution_1", "看中了小木鱼但根本没下单，零花钱不够买它太冒险了",
                      "有点想要但没买", 0.62)
    imps = [i for i in share_mod.candidates(st, [], threshold=0.55, now=NOW) if i.kind == "stuff"]
    assert len(imps) == 1
    assert imps[0].ref_id == "caution_1"
    prompt = share_mod.build_prompt(imps[0], st)
    assert "绝不能写成已经买了" in prompt
    assert share_mod.fallback(imps[0]) == imps[0].fact

    # mark_talked 后不再出现在候选
    stuff.mark_talked(st, "caution_1")
    assert [i for i in share_mod.candidates(st, [], threshold=0.55, now=NOW) if i.kind == "stuff"] == []


def test_trend_texts_stuff_note_optional_and_compat():
    view = {"kind": "free", "timeline": [{"name": "休息", "start": "14:00", "end": "16:00", "kind": "rest"}]}
    base_p, base_r = trend.trend_texts(view, {"hunger": 0.5}, [])
    assert "手边" not in base_p and "手边" not in base_r

    view2 = dict(view)
    view2["stuff_note"] = "书桌角摆着你送的小木鱼；家里零食柜里有蒸蛋糕"
    p, r = trend.trend_texts(view2, {"hunger": 0.5}, [])
    assert "手边：" in p and "你送的小木鱼" in p
    assert "书桌角摆着你送的小木鱼" in r


def test_expired_snacks_cleaned_and_mentioned_only_after_home():
    st = WorldState()
    box = stuff.ledger(st, create=True)
    box["pantry"] = [{"skey": "cake_roll", "name": "奶油蛋糕卷", "short": "蛋糕卷",
                      "food_key": "CakeRoll", "kind": "snack", "count": 1, "unit": "盒",
                      "portion": 0.5, "expires_day": (NOW.date() - timedelta(days=1)).isoformat()}]
    expired = stuff.drop_expired(st, NOW)
    assert expired == ["蛋糕卷"] and box["pantry"] == []
    assert stuff.expired_pending(st) == ["蛋糕卷"]
    # 当天不重复报过期
    assert stuff.drop_expired(st, NOW) == []
    assert stuff.flush_expired_pending(st, NOW + timedelta(hours=3)) is True
    assert stuff.expired_pending(st) == []
    assert "过期" in box["talk"][-1]["fact"]


def test_gift_promise_hook_end_to_end_filters_group_and_saves(monkeypatch):
    plugin = _make_plugin(monkeypatch, at_home=True)
    saved = []
    monkeypatch.setattr(plugin, "_save", lambda *a, **k: saved.append(1))

    async def _streams():
        return ["stream-1"]

    monkeypatch.setattr(plugin, "_hint_streams", _streams)
    # 关掉正常分享以免干扰，纯测 OBSERVE 钩子
    text_msg = {
        "session_id": "stream-1",
        "chat_type": "private",
        "message_id": "msg-100",
        "message_info": {"user_info": {"user_id": "12345"}},
        "message_segment": [{"type": "text", "data": "好，答应给你买那个歪头小石膏猫"}],
    }
    # 确认 message_text 能从我们构造的消息里取出文本；取不到则直接看它支持的标准字段
    txt = plugin_mod.meal_dialogue_mod.message_text(text_msg)
    if "石膏猫" not in txt:
        text_msg["text"] = "好，答应给你买那个歪头小石膏猫"
        text_msg["plain_text"] = text_msg["text"]
        text_msg["content"] = text_msg["text"]
    assert "石膏猫" in plugin_mod.meal_dialogue_mod.message_text(text_msg)

    asyncio.run(plugin.record_stuff_gift_promise(message=text_msg))
    box = stuff.ledger(plugin.world.state, create=False)
    assert box is not None and len(box["promises"]) == 1
    assert box["promises"][0]["key"] == "plaster_cat"

    # 群聊消息不绑
    grp = dict(text_msg)
    grp["chat_type"] = "group"
    grp["message_id"] = "msg-101"
    grp["message_info"] = {"group_info": {"group_id": "999"}, "user_info": {"user_id": "12345"}}
    grp["plain_text"] = "好，答应给你买卡皮巴拉木鱼"
    grp["text"] = grp["plain_text"]
    asyncio.run(plugin.record_stuff_gift_promise(message=grp))
    assert len(box["promises"]) == 1


# ---------------------------------------------------------------- v1.5.0 review 修复回归

def test_old_save_at_day30_does_not_double_split_on_first_run():
    st = WorldState()
    st.career.day_no = 30
    st.needs.money = 600.0
    # 老存档首拍：只做初始 25% 拆分；即使这一轮刚追平发了 1800（allowance_grants=1），
    # 初始拆分已经按总余额算过比例，不再叠一轮周期划拨。
    stuff.maintenance(st, NOW, 0.25, 400.0, allowance_grants=0)
    assert stuff.pocket_of(st) == 150.0 and st.needs.money == 450.0

    st2 = WorldState()
    st2.career.day_no = 30
    st2.needs.money = 800.0 + stuff.ALLOWANCE_GRANT
    stuff.maintenance(st2, NOW, 0.25, 1000.0, allowance_grants=1)
    assert stuff.pocket_of(st2) == round(2600.0 * 0.25, 2)
    assert st2.needs.money + stuff.pocket_of(st2) == 2600.0


def test_real_sim_pocket_topup_lands_on_exact_tick_of_1800_credit():
    from types import SimpleNamespace as _NS
    import pytest
    from core.world import SimWorld

    st = WorldState()
    st.meta.seed = 11
    st.meta.difficulty = "normal"
    st.career.stage = "college"
    st.meta.last_tick = datetime(2026, 12, 27, 23, 50).isoformat()
    st.needs.money = 1200.0  # 保证发钱前饭钱也有充足余量，排除「没钱可搬」干扰
    w = SimWorld(st, seed=11, cfg=_NS(stage="college", difficulty="normal", enabled=True))
    saw_grant_tick = False
    for i in range(32 * 72):  # 20 分钟一拍，跑 32 天跨过一次 30 天发钱
        t = datetime(2026, 12, 28, 0, 0) + timedelta(minutes=20 * i)
        pocket_before = stuff.pocket_of(st)
        split_already = bool((st.evolution.get(stuff.LEDGER_KEY) or {}).get("split_done"))
        res = w.tick(t)
        grants = sum(1 for n in (res.notes or []) if "生活费到账" in str(n))
        if not split_already:
            stuff.maintenance(st, t, 0.25, 400.0, allowance_grants=grants)
        elif grants == 0:
            # 未发钱的 tick：maintenance 绝不动零花钱
            stuff.maintenance(st, t, 0.25, 400.0, allowance_grants=grants)
            assert stuff.pocket_of(st) == pocket_before
        else:
            saw_grant_tick = True
            money_before_m = float(st.needs.money)
            stuff.maintenance(st, t, 0.25, 400.0, allowance_grants=grants)
            pocket_now = stuff.pocket_of(st)
            expected = min(1800.0 * 0.25, 400.0 - pocket_before)
            assert pocket_now - pocket_before == pytest.approx(min(expected, money_before_m), abs=0.01)
            assert st.needs.money + pocket_now == pytest.approx(money_before_m + pocket_before, abs=0.01)
    assert saw_grant_tick is True
    assert stuff.pocket_of(st) == pytest.approx(400.0, abs=0.01)


def test_pending_talks_expires_stale_snack_facts_but_keeps_caution_longer():
    st = WorldState()
    box = stuff.ledger(st, create=True)
    box["talk"] = []
    t0 = NOW.replace(hour=21, minute=30)
    stuff._queue_talk(st, t0, "eat1", "在宿舍拆了一包小面包吃，解馋了", "刚在宿舍吃了点零食", 0.57)
    stuff._queue_talk(st, t0, "cau1", "看中了小夜灯但根本没下单", "只是想买还没买", 0.60, ttl_sec=21600.0)
    # 30 分钟后还在；2 小时整边界内还在
    assert {r[0] for r in stuff.pending_talks(st, t0 + timedelta(minutes=30))} == {"eat1", "cau1"}
    assert {r[0] for r in stuff.pending_talks(st, t0 + timedelta(hours=2))} == {"eat1", "cau1"}
    # 2 小时后「刚吃了一包」翻篇，「只是想买没买」心愿纠结保留到 6 小时
    assert {r[0] for r in stuff.pending_talks(st, t0 + timedelta(hours=2, minutes=5))} == {"cau1"}
    # 次日早上绝不再冒出「刚吃了一包」
    assert stuff.pending_talks(st, t0 + timedelta(hours=11)) == []
    # 模型标过 spoken 的立刻消失
    stuff.mark_talked(st, "cau1")
    assert "cau1" not in {r[0] for r in stuff.pending_talks(st, t0 + timedelta(minutes=40))}


def test_maybe_speak_marks_stuff_talk_handled_when_llm_says_no(monkeypatch):
    plugin = _make_plugin(monkeypatch, at_home=True, loc="宿舍")
    plugin.config.voice.planner_trigger = False
    plugin.config.voice.start_hour = 7
    plugin.config.voice.end_hour = 22
    plugin.config.voice.min_gap_minutes = 45
    plugin.config.voice.daily_limit = 6
    plugin.config.llm.enabled = True
    st = plugin.world.state
    box = stuff.ledger(st, create=True)
    box["talk"] = []
    now = NOW.replace(hour=16, minute=0)
    stuff._queue_talk(st, now, "talk_e", "在宿舍拆了一包薯片吃，解馋了", "刚在宿舍吃了点零食", 0.95)
    # 手边还有别的更高权重冲动也不影响：直接把 candidates 收窄成这股 stuff 冲动做单元测试
    share_mod = importlib.import_module(plugin_mod.__package__ + ".voice.share")

    class _Imp:
        kind = "stuff"
        ref_id = "talk_e"
        weight = 0.95
        fact = "在宿舍拆了一包薯片吃，解馋了"
        why = "刚在宿舍吃了点零食"
        hint = ""

    monkeypatch.setattr(share_mod, "gate", lambda *a, **k: None)
    monkeypatch.setattr(share_mod, "candidates", lambda *a, **k: [_Imp()])
    monkeypatch.setattr(plugin, "_photo_impulse", lambda *a, **k: _async_none())
    monkeypatch.setattr(plugin, "_attempt_ready", lambda *a, **k: True)
    monkeypatch.setattr(share_mod, "decide", lambda *a, **k: _async_none())
    sent = []

    class _Send:
        async def text(self, text, stream_id):
            sent.append(text)

    plugin.ctx = SimpleNamespace(send=_Send())
    asyncio.run(plugin._maybe_speak(now, []))
    assert sent == []  # 模型判 send=false 没发话
    assert stuff.pending_talks(st, now + timedelta(minutes=1)) == []  # 但已标处理，不再重试


async def _async_none():
    return None


def test_gift_promise_hook_strict_sender_qq_and_chat_type(monkeypatch):
    plugin = _make_plugin(monkeypatch, at_home=True)
    plugin.config.voice.target_qq = "12345"
    saved = []
    monkeypatch.setattr(plugin, "_save", lambda *a, **k: saved.append(1))

    async def _streams():
        return ["stream-1"]

    monkeypatch.setattr(plugin, "_hint_streams", _streams)

    def _msg(msg_id, text, *, sender="12345", chat_type="private"):
        m = {
            "session_id": "stream-1",
            "chat_type": chat_type,
            "message_id": msg_id,
            "message_info": {},
            "plain_text": text,
            "text": text,
            "content": text,
        }
        if sender is not None:
            m["message_info"]["user_info"] = {"user_id": sender}
        return m

    # sender_id 缺失：配了 target_qq 时必须拒绝
    asyncio.run(plugin.record_stuff_gift_promise(message=_msg("s1", "好，给你买歪头小石膏猫", sender=None)))
    # sender 非指定 QQ 也拒绝
    asyncio.run(plugin.record_stuff_gift_promise(message=_msg("s2", "好，给你买歪头小石膏猫", sender="99999")))
    # 非 private 的 chat_type（即使没带 group_info）拒绝
    asyncio.run(plugin.record_stuff_gift_promise(message=_msg("s3", "好，给你买歪头小石膏猫", chat_type="group")))
    asyncio.run(plugin.record_stuff_gift_promise(message=_msg("s4", "好，给你买歪头小石膏猫", chat_type="guild")))
    # 过去式已买文案拒绝
    asyncio.run(plugin.record_stuff_gift_promise(message=_msg("s5", "昨天给你买的那个亚克力立牌收到了吧")))
    box = stuff.ledger(plugin.world.state, create=False)
    assert box is None or box["promises"] == []
    # 指定 QQ 的明确新承诺正常记下（ledger 内部新建字典，需重新取引用）
    asyncio.run(plugin.record_stuff_gift_promise(message=_msg("s6", "好，给你买那个歪头小石膏猫", sender="12345")))
    box = stuff.ledger(plugin.world.state, create=False)
    assert box is not None and len(box["promises"]) == 1
