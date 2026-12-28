# -*- coding: utf-8 -*-
"""小衣柜：夏冬三类别、场景换装、换季过渡、零花钱预算闸、送衣承诺与趋势注入。"""
from __future__ import annotations

import asyncio
import random
from datetime import date, datetime, timedelta
from types import SimpleNamespace as NS

import pytest

import test_stuff as ts_mod
from core.models import WorldState
from interfaces import trend
from sim import stuff, wardrobe
from voice import share as share_mod

plugin_mod = ts_mod.plugin_mod

DEC = datetime(2026, 12, 14, 10, 0)      # 周一上午，冬季
MAY = datetime(2027, 5, 10, 10, 0)       # 周一上午，夏季


def _st(stage="senior", money=800.0):
    st = WorldState()
    st.career.stage = stage
    st.meta.stage = stage
    st.meta.difficulty = "normal"
    st.needs.money = money
    stuff.maintenance(st, DEC, 0.25, 400.0)   # 拆出 600 饭钱 + 200 零花钱
    return st


class _SeqRng:
    def __init__(self, values):
        self.values = list(values)
        self.calls = 0

    def random(self):
        v = self.values[min(self.calls, len(self.values) - 1)]
        self.calls += 1
        return v

    def choice(self, seq):
        return seq[0]


# ---------------------------------------------------------------- 池子与季节

def test_pool_and_starter_cover_both_seasons_and_three_categories():
    for cat in ("uniform", "casual", "sleepwear"):
        for season in ("summer", "winter"):
            assert any(c.category == cat and c.season == season for c in wardrobe.CLOTHES)
    st = _st()
    box = wardrobe.wardrobe(st, create=True, now=DEC)
    assert len(box["items"]) == 6
    for cat in ("uniform", "casual", "sleepwear"):
        for season in ("summer", "winter"):
            assert sum(1 for r in box["items"] if r["category"] == cat and r["season"] == season) == 1
    # 幂等：再调 create=True 不重复塞初始衣物
    wardrobe.wardrobe(st, create=True, now=DEC)
    assert len(box["items"]) == 6


def test_season_and_transition_rules():
    assert wardrobe.season_for_date(date(2026, 5, 1)) == "summer"
    assert wardrobe.season_for_date(date(2026, 9, 30)) == "summer"
    assert wardrobe.season_for_date(date(2026, 11, 1)) == "winter"
    assert wardrobe.season_for_date(date(2026, 2, 1)) == "winter"
    # 4 月延续冬装但备夏装，10 月延续夏装但备冬装
    assert wardrobe.is_transition_month(date(2026, 4, 10)) is True
    assert wardrobe.is_transition_month(date(2026, 10, 10)) is True
    assert wardrobe.is_transition_month(date(2026, 5, 1)) is False
    assert wardrobe.season_for_date(date(2026, 4, 10)) == "winter"
    assert wardrobe.target_season_for_date(date(2026, 4, 10)) == "summer"
    assert wardrobe.season_for_date(date(2026, 10, 10)) == "summer"
    assert wardrobe.target_season_for_date(date(2026, 10, 10)) == "winter"


# ---------------------------------------------------------------- 场景换装

def test_expected_category_by_stage_scene_and_hour():
    st_s = _st("senior")
    st_c = _st("college")
    # 上课：初高中校服，大学常服
    assert wardrobe.expected_category(st_s, DEC.replace(hour=9), slot_kind="class", at_spot=False) == "uniform"
    assert wardrobe.expected_category(st_c, DEC.replace(hour=9), slot_kind="class", at_spot=False) == "casual"
    # 初高中工作日白天不在收纳地：校服；早晨在宿舍：校服；16 点后放学回到收纳地：常服
    assert wardrobe.expected_category(st_s, DEC, slot_kind="free", at_spot=False) == "uniform"
    assert wardrobe.expected_category(st_s, DEC, slot_kind="free", at_spot=True) == "uniform"
    assert wardrobe.expected_category(st_s, DEC.replace(hour=17, minute=30), slot_kind="free", at_spot=True) == "casual"
    # 周末在家白天：常服
    sat = DEC + timedelta(days=5)
    assert wardrobe.expected_category(st_s, sat.replace(hour=11), slot_kind="free", at_spot=True) == "casual"
    # 21 点后回收纳地换睡衣；睡着期望睡衣
    assert wardrobe.expected_category(st_s, DEC.replace(hour=21, minute=30), slot_kind="rest", at_spot=True) == "sleepwear"
    assert wardrobe.expected_category(st_s, DEC.replace(hour=23), slot_kind="sleep", at_spot=False) == "sleepwear"


def test_sync_outfit_only_changes_at_spot_awake_and_switches_season():
    st = _st("senior")
    # 刚建账身上穿着为空：即使人在教室也先补一套「当前本来穿着的衣服」，但不能人在外换装
    r0 = wardrobe.sync_outfit(st, DEC.replace(hour=9), slot_kind="class", at_spot=False, place_label="宿舍")
    assert r0["changed"] is True and r0["wearing"]["category"] == "uniform"
    key_after_init = st.evolution["wardrobe"]["wearing"]["key"]
    r0b = wardrobe.sync_outfit(st, DEC.replace(hour=18), slot_kind="free", at_spot=False, place_label="宿舍")
    assert r0b["changed"] is False and st.evolution["wardrobe"]["wearing"]["key"] == key_after_init
    # 睡前仍无穿着（如睡着首次建账）：保持 None 不换装
    st_sleep = _st("senior")
    wardrobe.wardrobe(st_sleep, create=True, now=DEC)
    assert wardrobe.sync_outfit(st_sleep, DEC.replace(hour=23), slot_kind="sleep", at_spot=True)["changed"] is False
    # 回到宿舍（早上 7 点）换校服（身上已是校服同季则不强切，只验证不报错且在穿校服）
    mon7 = DEC.replace(hour=7, minute=0)
    r1 = wardrobe.sync_outfit(st, mon7, slot_kind="free", at_spot=True, place_label="宿舍")
    assert st.evolution["wardrobe"]["wearing"]["category"] == "uniform"
    assert st.evolution["wardrobe"]["wearing"]["season"] == "winter"
    # 晚上 21:30 回宿舍换冬睡衣
    r2 = wardrobe.sync_outfit(st, DEC.replace(hour=21, minute=30), slot_kind="rest", at_spot=True, place_label="宿舍")
    assert r2["changed"] is True and r2["wearing"]["category"] == "sleepwear" and r2["wearing"]["season"] == "winter"
    # 睡着（kind=sleep）不再换装
    r3 = wardrobe.sync_outfit(st, DEC.replace(hour=22, minute=30), slot_kind="sleep", at_spot=True, place_label="宿舍")
    assert r3["changed"] is False and st.evolution["wardrobe"]["wearing"]["category"] == "sleepwear"
    # 换季到 5 月：起床换夏季校服
    r4 = wardrobe.sync_outfit(st, MAY.replace(hour=7, minute=30), slot_kind="free", at_spot=True, place_label="宿舍")
    assert r4["changed"] is True and r4["wearing"]["season"] == "summer"
    # 4 月过渡：身上是冬装且当前已是目标类别时，不强切夏装
    apr = datetime(2027, 4, 12, 7, 30)
    r5 = wardrobe.sync_outfit(st, apr, slot_kind="free", at_spot=True, place_label="宿舍")
    assert r5["wearing"]["season"] == "winter"


def test_holiday_weekday_does_not_wear_uniform_and_buy_fact_is_grammatical():
    st = _st("senior")
    # 2026-10-05 是周一但属国庆假期：上午在家空闲穿常服，而不是工作日 16 点前校服
    nat_day = datetime(2026, 10, 5, 10, 0)
    assert nat_day.weekday() < 5 and wardrobe._is_teaching_day(st, nat_day.date()) is False
    assert wardrobe.expected_category(st, nat_day, slot_kind="free", at_spot=True) == "casual"
    assert wardrobe.expected_category(st, nat_day, slot_kind="free", at_spot=False) == "casual"
    # 教学日对照：12 月周一上午在校外穿校服
    assert wardrobe._is_teaching_day(st, DEC.date()) is True
    assert wardrobe.expected_category(st, DEC, slot_kind="free", at_spot=True) == "uniform"
    # 寒暑假找一个学期外的工作日验证（1–2 月内第一个非教学日）
    vac_day = next(
        (datetime(2027, 1, 1) + timedelta(days=i)
         for i in range(60)
         if (datetime(2027, 1, 1) + timedelta(days=i)).weekday() < 5
         and not wardrobe._is_teaching_day(st, (datetime(2027, 1, 1) + timedelta(days=i)).date())),
        None)
    assert vac_day is not None
    assert wardrobe.expected_category(st, vac_day.replace(hour=10), slot_kind="free", at_spot=True) == "casual"

    # 自购分享事实句无「刚在宿舍的快递拆开」语病
    wardrobe.wardrobe(st, create=True, now=DEC)
    item = next(c for c in wardrobe.CLOTHES if c.key == "cas_w_puffer" and c.key not in
                {r["key"] for r in st.evolution["wardrobe"]["items"]})
    quote = stuff.quote_purchase(st, item.price)
    stuff.pay_for(st, quote)
    assert wardrobe.commit_buy(st, item, DEC, quote=quote, place_label="宿舍")
    talks = stuff.ledger(st)["talk"]
    assert any("刚在宿舍拆了快递" in t["fact"] and "的快递拆开" not in t["fact"] for t in talks[-2:])


# ---------------------------------------------------------------- 买衣与预算闸

def test_plan_buy_uniform_spare_and_cooldown_and_college_skips_uniform_urgency():
    st = _st("senior")
    wardrobe.wardrobe(st, create=True, now=DEC)
    # 初高中冬季校服只有 1 套：rng 前几个 random 给 0.1 命中「校服换洗备用」分支（0.45）
    item = wardrobe.plan_buy(st, DEC, _SeqRng([0.1]))
    assert item is not None and item.category == "uniform" and item.season == "winter"

    # 买完记冷却与周上限后再 plan_buy 直接 None
    box = wardrobe.wardrobe(st, create=False)
    box["last_buy_day"] = DEC.date().isoformat()
    box["buy_week"] = (DEC.date() - timedelta(days=DEC.date().weekday())).isoformat()
    box["buy_week_count"] = 1
    assert wardrobe.plan_buy(st, DEC + timedelta(days=1), _SeqRng([0.01])) is None

    # 大学：冬季校服清空也不把校服当刚需；pocket 极低时返回 None 而不是硬买校服
    st_c = _st("college")
    cbox = wardrobe.wardrobe(st_c, create=True, now=DEC)
    cbox["items"] = [r for r in cbox["items"] if r["category"] != "uniform"]
    stuff.ledger(st_c)["pocket"] = 5.0
    chosen = wardrobe.plan_buy(st_c, DEC, _SeqRng([0.99]))
    assert chosen is None or chosen.category != "uniform"


def test_buy_purchase_uses_pocket_and_danger_never_charges():
    st = _st("senior", money=800.0)
    wardrobe.wardrobe(st, create=True, now=DEC)
    item = next(c for c in wardrobe.CLOTHES if c.key == "cas_w_puffer")   # 139 元
    quote = stuff.quote_purchase(st, item.price)
    assert quote["level"] in ("safe", "tight")
    pocket_before = stuff.pocket_of(st)
    money_before = st.needs.money
    stuff.pay_for(st, quote)
    assert wardrobe.commit_buy(st, item, DEC, quote=quote, used_meal_note=quote["use_meal"] > 0, place_label="宿舍")
    assert stuff.pocket_of(st) == pytest.approx(pocket_before - quote["use_pocket"])
    assert st.needs.money == pytest.approx(money_before - quote["use_meal"])
    assert any(r["key"] == item.key for r in st.evolution["wardrobe"]["items"])

    # 扣到饭钱危险线：danger 只进心愿、不扣钱、不进衣柜
    st.needs.money = 60.0
    stuff.ledger(st)["pocket"] = 0.0
    expensive = next(c for c in wardrobe.CLOTHES if c.price >= 120)
    q2 = stuff.quote_purchase(st, expensive.price)
    assert q2["level"] == "danger"
    count_before = len(st.evolution["wardrobe"]["items"])
    stuff.commit_caution(st, expensive.name, expensive.key, "clothes", expensive.price, q2, DEC)
    assert st.needs.money == 60.0
    assert len(st.evolution["wardrobe"]["items"]) == count_before
    assert any(w.get("kind") == "clothes" and w.get("key") == expensive.key
               for w in stuff.ledger(st)["wants"])


# ---------------------------------------------------------------- 送礼承诺与趋势

def test_clothes_gift_promise_match_and_commit_and_mixed_batch():
    st = _st("senior")
    m = stuff.match_gift_promise("我给你买件羽绒服吧", st)
    assert m is not None and m["kind"] == "clothes" and m["key"] == "cas_w_puffer"
    assert stuff.match_gift_promise("不给你买羽绒服", st) is None
    assert stuff.match_gift_promise("给你买羽绒服好不好", st) is None
    # 心愿单里的衣服优先（「那个」指代也能命中衣服心愿）
    stuff.ledger(st)["wants"] = [{"key": "sl_w_flannel", "name": "法兰绒长袖厚睡衣",
                                  "price": 58.0, "kind": "clothes", "day": DEC.date().isoformat()}]
    m2 = stuff.match_gift_promise("就给你买那个吧", st)
    assert m2 is not None and m2["kind"] == "clothes" and m2["key"] == "sl_w_flannel"

    # 混合到期礼物：衣服进衣柜、摆件上桌，同一批处理互不吞掉
    assert stuff.add_promise(st, m, "我给你买件羽绒服吧", DEC - timedelta(hours=8), "m1")
    assert stuff.add_promise(st, {"kind": "trinket", "key": "plaster_cat", "name": "歪头小石膏猫摆件",
                                  "short": "歪头小猫", "price": 9.9}, "送你个小石膏猫", DEC - timedelta(hours=8), "m2")
    money_before = st.needs.money
    pocket_before = stuff.pocket_of(st)
    due = stuff.due_promises(st, DEC)
    assert len(due) == 2
    for pr in due:
        assert stuff.commit_promise(st, pr, DEC, random.Random(1), place_label="宿舍")
    kinds = {r["key"]: r["source"] for r in st.evolution["wardrobe"]["items"]}
    assert kinds.get("cas_w_puffer") == "user_gift"
    assert any(r.get("key") == "plaster_cat" for r in stuff.ledger(st)["desk"])
    assert st.needs.money == money_before and stuff.pocket_of(st) == pocket_before


def test_summary_and_trend_wearing_line_and_share_accept():
    st = _st("senior")
    wardrobe.sync_outfit(st, DEC.replace(hour=7), slot_kind="free", at_spot=True, place_label="宿舍")
    s = wardrobe.summary_text(st, DEC, slot_kind="free")
    assert s and "冬季校服" in s
    view = {"kind": "free", "slot_name": "自由活动", "wardrobe_note": s}
    p, r = trend.trend_texts(view, {"hunger": 0.4}, [])
    assert "穿着：" in p and s in p and s in r
    # 不带 wardrobe_note 时与原版一致
    p0, r0 = trend.trend_texts({"kind": "free", "slot_name": "自由活动"}, {"hunger": 0.4}, [])
    assert "穿着：" not in p0 and "穿着：" not in r0

    # 新衣服分享冲动走 stuff 队列，文案硬校验不误杀，且「只是想买」不会被 accept 拦
    box = stuff.ledger(st, create=True)
    wardrobe.commit_buy(st, next(c for c in wardrobe.CLOTHES if c.key == "cas_w_cardigan"), DEC,
                        quote={"use_meal": 0}, used_meal_note=False, place_label="宿舍")
    talks = [i for i in share_mod.candidates(st, [], threshold=0.1, now=DEC) if i.kind == "stuff"]
    assert talks
    assert share_mod.accept("刚买的针织开衫挂衣柜里了，好看吧", talks[0])


# ---------------------------------------------------------------- 插件推进集成

def test_plugin_maybe_wardrobe_respects_switch_and_location(monkeypatch):
    plugin = ts_mod._make_plugin(monkeypatch, at_home=True, loc="宿舍", slot_kind="free")
    st = plugin.world.state
    st.career.stage = "senior"
    st.meta.stage = "senior"
    plugin.config.world = NS(enabled=True)
    plugin.config.wardrobe = NS(enabled=False, auto_change=True, buy_enabled=True, gift_bind_enabled=True)
    asyncio.run(plugin._maybe_wardrobe(ts_mod.NOW))
    assert wardrobe.wardrobe(st, create=False) is None

    plugin.config.wardrobe.enabled = True
    # 关掉买衣概率干扰，只看换装
    plugin.config.wardrobe.buy_enabled = False
    # 晚上 21:30 在宿舍 rest：换冬睡衣
    night = datetime(2026, 12, 26, 21, 40)
    plugin.world.engine.snapshot = lambda _now: {"now": {"kind": "rest", "slot_name": "休息"}}
    asyncio.run(plugin._maybe_wardrobe(night))
    w = st.evolution["wardrobe"]["wearing"]
    assert w["category"] == "sleepwear" and w["season"] == "winter"

    # 人在教室（at_spot=False）不改穿在身上的衣服
    monkeypatch.setattr(plugin, "_home_status", lambda _now: (False, "教室", "class"))
    plugin.world.engine.snapshot = lambda _now: {"now": {"kind": "class", "slot_name": "上课"}}
    asyncio.run(plugin._maybe_wardrobe(night.replace(hour=10)))
    assert st.evolution["wardrobe"]["wearing"]["key"] == w["key"]


def test_record_gift_hook_filters_clothes_when_wardrobe_gift_disabled(monkeypatch):
    plugin = ts_mod._make_plugin(monkeypatch, at_home=True, loc="宿舍", slot_kind="free")
    st = plugin.world.state
    plugin.config.world = NS(enabled=True)
    plugin.config.wardrobe = NS(enabled=True, auto_change=True, buy_enabled=True, gift_bind_enabled=False)
    plugin.config.stuff.gift_bind_enabled = True
    monkeypatch.setattr(plugin, "_hint_streams", lambda: _async_list(["stream-1"]))

    async def _msg(text):
        await plugin.record_stuff_gift_promise(message={
            "session_id": "stream-1", "chat_type": "private", "message_id": "c1",
            "message_info": {"user_info": {"user_id": "123"}},
            "processed_plain_text": text,
        })
    asyncio.run(_msg("我给你买件羽绒服吧"))
    assert stuff.ledger(st, create=False) is None or not stuff.ledger(st)["promises"]

    # 打开衣柜礼物开关后同一句话能记下，且类型是 clothes
    plugin.config.wardrobe.gift_bind_enabled = True
    asyncio.run(_msg("我给你买件羽绒服吧"))
    promises = stuff.ledger(st)["promises"]
    assert len(promises) == 1 and promises[0]["kind"] == "clothes"


async def _async_list(v):
    return v


class _ZeroRng:
    """让随机闸必过的假 Random，避免概率干扰断言。"""

    def __init__(self, *_args, **_kwargs):
        pass

    def random(self):
        return 0.0


def test_wardrobe_buy_never_swallows_money_and_respects_stuff_switch(monkeypatch):
    plugin = ts_mod._make_plugin(monkeypatch, at_home=True, loc="宿舍", slot_kind="free")
    st = plugin.world.state
    st.career.stage = "senior"
    st.meta.stage = "senior"
    plugin.config.wardrobe = NS(enabled=True, auto_change=False, buy_enabled=True, gift_bind_enabled=True)
    plugin.config.stuff.enabled = True
    plugin.world.engine.snapshot = lambda _now: {"now": {"kind": "free", "slot_name": "休息"}}
    now = datetime(2026, 12, 26, 15, 0)
    monkeypatch.setattr(ts_mod.plugin_mod, "random", NS(Random=_ZeroRng))

    box = stuff.ledger(st, create=True)
    box["pocket"] = 500.0
    wbox = wardrobe.wardrobe(st, create=True, now=now)
    owned_item = wardrobe.CLOTH_BY_KEY[wbox["items"][0]["key"]]
    new_item = next(c for c in wardrobe.CLOTHES if c.key not in {r["key"] for r in wbox["items"]})
    init_count = len(wbox["items"])

    # 1) 关掉小书桌总开关：衣柜换装不受影响（这里关 auto_change 也不买），自购彻底停下不花旧余额
    wmod = ts_mod.plugin_mod.wardrobe_mod
    plugin.config.stuff.enabled = False
    monkeypatch.setattr(wmod, "plan_buy", lambda *_a, **_k: new_item)
    asyncio.run(plugin._maybe_wardrobe(now))
    assert box["pocket"] == 500.0 and len(wbox["items"]) == init_count

    # 2) 扣款前重复兜底：即使 plan_buy 异常给出柜里已有同款，也不扣钱
    plugin.config.stuff.enabled = True
    monkeypatch.setattr(wmod, "plan_buy", lambda *_a, **_k: owned_item)
    asyncio.run(plugin._maybe_wardrobe(now))
    assert box["pocket"] == 500.0 and len(wbox["items"]) == init_count

    # 3) 扣款后入柜失败：刚扣的零花钱和饭钱差额原额退回，不留坏账
    real_commit_buy = wmod.commit_buy
    monkeypatch.setattr(wmod, "plan_buy", lambda *_a, **_k: new_item)
    monkeypatch.setattr(wmod, "commit_buy", lambda *_a, **_k: False)
    meal_before = stuff.quote_purchase(st, new_item.price)["meal_before"]
    asyncio.run(plugin._maybe_wardrobe(now))
    assert box["pocket"] == 500.0 and st.needs.money == meal_before
    assert len(wbox["items"]) == init_count

    # 4) 恢复正常入柜后同一链路确实能买成（证明前三步不是因为概率没走到）
    monkeypatch.setattr(wmod, "commit_buy", real_commit_buy)
    asyncio.run(plugin._maybe_wardrobe(now))
    assert box["pocket"] < 500.0 and len(wbox["items"]) == init_count + 1


def test_match_gift_promise_allow_clothes_false_does_not_swallow_other_hits():
    st = ts_mod.WorldState()
    down = next(c for c in wardrobe.CLOTHES if c.category == "outer" or "羽绒" in c.name or "外套" in c.name)
    trinket = stuff.TRINKETS[0]
    text_both = "我给你买%s和%s吧" % (down.name, trinket.short)
    # 允许衣服时匹配到某个池内物；关掉衣服时绝不能因为句子里有衣服词就整句返回 None 或衣服
    m_off = stuff.match_gift_promise(text_both, st, allow_clothes=False)
    assert m_off is not None and m_off["kind"] == "trinket"
    # 纯衣服句在 allow_clothes=False 时不匹配；心愿单里是衣服、指代「那个」也不应越开关
    assert stuff.match_gift_promise("我给你买%s吧" % down.name, st, allow_clothes=False) is None
    stuff.ledger(st, create=True)["wants"].append({"kind": "clothes", "key": down.key, "name": down.name})
    assert stuff.match_gift_promise("就给你买那个吧", st, allow_clothes=False) is None


def test_commit_gift_overfull_all_gifts_never_loses_gift():
    st = ts_mod.WorldState()
    a = next(c for c in wardrobe.CLOTHES if c.key == "cas_w_cardigan")
    b = next(c for c in wardrobe.CLOTHES if c.key != a.key and c.category == "sleepwear")
    now = datetime(2026, 12, 26, 15, 0)
    # 连收 30 件礼物（多于常规 24 上限，池内循环同款）：全部成功入柜、无丢失、文案正常
    for i in range(30):
        spec = a if i % 2 == 0 else b
        ok, fact, ev_txt = wardrobe.commit_gift(st, spec, now, place_label="宿舍")
        assert ok and fact and ev_txt
    wbox = wardrobe.wardrobe(st, create=False)
    gifts = [r for r in wbox["items"] if r["source"] == "user_gift"]
    assert len(gifts) == len(wbox["items"]) and len(wbox["items"]) >= 24
