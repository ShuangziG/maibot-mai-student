# -*- coding: utf-8 -*-
"""v1.3.0：要钱/收钱入账、LLM 催问、推荐菜词表外审核与身体 life_state 真菜同步。"""
from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace as NS

import pytest

import test_activity_rhythm as ar
from interfaces import life_state as ls
from core.models import WorldState
from core.rng import rng_for
from core.world import SimWorld
from sim import meal_dialogue as md
from sim import meals, money_flow as mf, physiology


# ---------------------------------------------------------------- 1. 催问走 LLM

def test_nudge_uses_llm_sentence_when_available(monkeypatch):
    plugin, box, row = _asked(monkeypatch)
    plugin.config.llm.enabled = True
    task_calls = []

    async def fake_llm(prompt, task_name=""):
        task_calls.append((prompt, task_name))
        return '{"send": true, "text": "怎么还不回我呀，我都要饿扁了"}'

    plugin._llm_generate = fake_llm
    box["now"] = ar.EVENING + __import__("datetime").timedelta(seconds=row["nudge_delay"])
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is True
    assert plugin.sent == [("怎么还不回我呀，我都要饿扁了", "stream-1")]
    assert plugin.sent[0][0] not in md.NUDGE_LINES
    assert task_calls, "催问确实调用了 LLM"
    assert row["nudged"] is True


def test_nudge_falls_back_when_llm_fails(monkeypatch):
    plugin, box, row = _asked(monkeypatch)
    plugin.config.llm.enabled = True

    async def bad_llm(prompt, task_name=""):
        raise RuntimeError("额度用完")

    plugin._llm_generate = bad_llm
    box["now"] = ar.EVENING + __import__("datetime").timedelta(seconds=row["nudge_delay"])
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is True
    assert len(plugin.sent) == 1 and plugin.sent[0][0] in md.NUDGE_LINES


def _asked(monkeypatch):
    import test_meal_dialogue as tmd
    return tmd._asked(monkeypatch)


# ---------------------------------------------------------------- 2. 要钱与收钱入账

def test_gift_amount_parser_only_accepts_clear_giving():
    assert mf.parse_gift_amount("给你转50") == 50.0
    assert mf.parse_gift_amount("给你转了100块") == 100.0
    assert mf.parse_gift_amount("转你88.5") == 88.5
    assert mf.parse_gift_amount("发个红包66") == 66.0
    assert mf.parse_gift_amount("给你转一百") == 100.0
    # 疑问、反向借钱/要钱、日常提到钱、超大额都不能入账
    assert mf.parse_gift_amount("我转你50够吗") is None
    assert mf.parse_gift_amount("你借我50") is None
    assert mf.parse_gift_amount("给我转50") is None
    assert mf.parse_gift_amount("今天花了50块") is None
    assert mf.parse_gift_amount("转你99999") is None
    # 纯数字只有刚要过钱时才算
    assert mf.parse_gift_amount("50") is None
    assert mf.parse_gift_amount("50", after_ask=True) == 50.0
    assert mf.parse_gift_amount("一百", after_ask=True) == 100.0


def _money_plugin(monkeypatch, money=50.0, planner_trigger=True, llm_on=False):
    plugin, box = ar.make_plugin(monkeypatch, planner_trigger=planner_trigger)
    plugin.world.state.needs.money = money
    plugin.config.voice.proactive_enabled = True
    plugin.config.voice.start_hour = 0
    plugin.config.voice.end_hour = 23
    plugin.config.voice.money_ask_enabled = True
    plugin.config.voice.money_ask_threshold = 120.0
    plugin.config.voice.money_ask_cooldown_hours = 20.0
    plugin.config.voice.money_gift_enabled = True
    plugin.config.llm.enabled = llm_on
    return plugin, box


def test_money_ask_planner_and_cooldown(monkeypatch):
    plugin, box = _money_plugin(monkeypatch, money=45.0, planner_trigger=True, llm_on=True)
    now = datetime(2026, 12, 14, 20, 0)
    asyncio.run(plugin._maybe_ask_money(now))
    assert len(plugin.triggers) == 1
    assert "零花钱" in str(plugin.triggers[0].get("trend_hint") or plugin.triggers[0])
    assert mf.in_reply_window(plugin.world.state, now.timestamp())
    # 冷却内不重复开口
    asyncio.run(plugin._maybe_ask_money(datetime(2026, 12, 14, 20, 30)))
    assert len(plugin.triggers) == 1


def test_money_ask_respects_threshold_switch_and_direct_llm(monkeypatch):
    # 余额充足不要钱
    plugin, _ = _money_plugin(monkeypatch, money=500.0)
    asyncio.run(plugin._maybe_ask_money(datetime(2026, 12, 14, 20, 0)))
    assert plugin.triggers == [] and plugin.sent == []

    # 开关关掉不要钱
    plugin2, _ = _money_plugin(monkeypatch, money=20.0)
    plugin2.config.voice.money_ask_enabled = False
    asyncio.run(plugin2._maybe_ask_money(datetime(2026, 12, 14, 20, 0)))
    assert plugin2.triggers == []

    # planner 关闭时走 LLM 直发
    plugin3, _ = _money_plugin(monkeypatch, money=20.0, planner_trigger=False, llm_on=True)

    async def fake_llm(prompt, task_name=""):
        return "兜里只剩二十块了，给我转点饭钱救救急呗"

    plugin3._llm_generate = fake_llm
    asyncio.run(plugin3._maybe_ask_money(datetime(2026, 12, 14, 20, 0)))
    assert len(plugin3.sent) == 1 and "饭钱" in plugin3.sent[0][0]
    assert mf.in_reply_window(plugin3.world.state, datetime(2026, 12, 14, 20, 0).timestamp())


def test_money_gift_hook_credits_balance_and_dedupes(monkeypatch):
    plugin, _ = _money_plugin(monkeypatch, money=40.0, llm_on=False)
    msg = {"message_id": "m-1", "session_id": "stream-1", "chat_type": "private",
           "message_info": {"group_info": None, "user_info": {"user_id": "2710555725"}},
           "text": "给你转50", "raw_message": "给你转50"}
    asyncio.run(plugin.record_money_gift(message=msg))
    assert plugin.world.state.needs.money == pytest.approx(90.0)
    # 同 message_id 重放不再加钱
    asyncio.run(plugin.record_money_gift(message=msg))
    assert plugin.world.state.needs.money == pytest.approx(90.0)
    # 群消息不入账
    group_msg = dict(msg, message_id="m-2", chat_type="group",
                     message_info={"group_info": {"group_id": "g1"},
                                   "user_info": {"user_id": "2710555725"}})
    asyncio.run(plugin.record_money_gift(message=group_msg))
    assert plugin.world.state.needs.money == pytest.approx(90.0)
    # recent 里留的是钱的生活记录，不是吃饭记录
    gift_rows = [r for r in plugin.world.state.recent if (r.get("meta") or {}).get("money_gift")]
    assert len(gift_rows) == 1 and "canteen" not in gift_rows[0]["meta"]


def test_money_gift_never_sends_direct_llm_reply(monkeypatch):
    plugin, _ = _money_plugin(monkeypatch, money=40.0, llm_on=True)

    async def forbidden_llm(*a, **k):
        raise AssertionError("收钱入账不应再单独调 LLM 写收钱回复")

    plugin._llm_generate = forbidden_llm
    msg = {"message_id": "mg-1", "session_id": "stream-1", "chat_type": "private",
           "message_info": {"group_info": None, "user_info": {"user_id": "2710555725"}},
           "processed_plain_text": "给你30块钱", "raw_message": [{"type": "text", "data": "给你30块钱"}]}
    asyncio.run(plugin.record_money_gift(message=msg))
    assert plugin.world.state.needs.money == pytest.approx(70.0)
    assert plugin.sent == [] and plugin.triggers == []

    rows = plugin.world.state.evolution["money_flow"]["gift_notices"]
    text = mf.gift_notice_text(plugin.world.state, rows[0]["ts"] + 1, stream_id="stream-1")
    assert text == "（已到账：支付宝收款 30 元，现有余额为 70 元）"


def test_gift_notice_injected_even_when_throttled_or_hints_off(monkeypatch):
    import time as _time
    plugin, _ = _money_plugin(monkeypatch, money=100.0, llm_on=True)
    msg = {"message_id": "mg-2", "session_id": "stream-1", "chat_type": "private",
           "message_info": {"group_info": None, "user_info": {"user_id": "2710555725"}},
           "text": "发个红包50", "raw_message": "发个红包50"}
    asyncio.run(plugin.record_money_gift(message=msg))
    assert plugin.world.state.needs.money == pytest.approx(150.0)

    # 1) 刚在 10 分钟节流窗内：普通趋势被节流跳过，但「已到账」仍进 extra_prompt
    plugin._hint_last["replyer:stream-1"] = _time.time()
    res = asyncio.run(plugin.inject_replyer_trend(session_id="stream-1", extra_prompt="原有要求"))
    ep = res["modified_kwargs"]["extra_prompt"]
    assert "原有要求" in ep and "已到账" in ep and "50" in ep and "150" in ep

    # 2) 已用于当轮回复，紧接着下一拍不再重复塞这笔到账
    res2 = asyncio.run(plugin.inject_replyer_trend(session_id="stream-1", extra_prompt="原有要求"))
    ep2 = (res2 or {}).get("modified_kwargs", {}).get("extra_prompt", "原有要求")
    assert "已到账" not in ep2

    # 3) 用户关了普通 inject_hints 时，收到新转账仍然能看到已到账提示
    plugin.config.voice.inject_hints = False
    msg2 = dict(msg, message_id="mg-3", text="再转你20", raw_message="再转你20")
    asyncio.run(plugin.record_money_gift(message=msg2))
    res3 = asyncio.run(plugin.inject_replyer_trend(session_id="stream-1", extra_prompt="要求X"))
    ep3 = res3["modified_kwargs"]["extra_prompt"]
    assert "已到账" in ep3 and "20" in ep3 and "170" in ep3


def test_gift_notice_multi_merge_expiry_and_stream_isolation():
    import time as _time
    st = WorldState()
    st.needs.money = 100.0
    now_dt = datetime.now()
    ts = now_dt.timestamp()
    mf.apply_gift(st, 30.0, now_dt, "给你转30", "a1", stream_id="s-A")
    mf.apply_gift(st, 50.0, now_dt, "给你转50", "a2", stream_id="s-A")
    assert st.needs.money == pytest.approx(180.0)

    # 另一个会话看不到这笔到账
    assert mf.gift_notice_text(st, ts + 10, stream_id="s-B") == ""
    merged = mf.gift_notice_text(st, ts + 10, stream_id="s-A")
    assert merged == "（已到账：支付宝收款共 80 元（2 笔），现有余额为 180 元）"

    # 标记用后清空；超 3 分钟窗口未消费也不反复提
    assert mf.mark_gift_notices_used(st, ts + 20, stream_id="s-A") is True
    assert mf.gift_notice_text(st, ts + 30, stream_id="s-A") == ""
    mf.apply_gift(st, 15.0, now_dt, "给你转15", "a3", stream_id="s-A")
    assert mf.gift_notice_text(st, ts + mf.GIFT_NOTICE_WINDOW_SEC + 5, stream_id="s-A") == ""


# ---------------------------------------------------------------- 3. 词表外菜名审核

def test_smart_dish_review_blocks_nonfood_and_accepts_real_dish():
    called = []

    async def fake_llm(prompt, task_name=""):
        called.append(prompt)
        if "螺蛳粉" in prompt:
            return '{"ok": true, "dish": "螺蛳粉"}'
        return '{"ok": false}'

    # 黑名单直接拦，不浪费 LLM 调用
    assert asyncio.run(md.parse_recommendation_smart("吃水泥吧", generate=fake_llm, enabled=True)) is None
    assert called == []
    # 忌口句直接拒
    assert asyncio.run(md.parse_recommendation_smart("我不吃香菜", generate=fake_llm, enabled=True)) is None
    assert called == []
    # 词表外正常菜 LLM 放行
    got = asyncio.run(md.parse_recommendation_smart("那就吃螺蛳粉吧", generate=fake_llm, enabled=True))
    assert got == ("dish", "螺蛳粉")
    assert len(called) == 1
    # LLM 明确说不是食物时，不走规则兜底
    assert asyncio.run(md.parse_recommendation_smart("今天饭真难吃", generate=fake_llm, enabled=True)) is None


def test_rule_fallback_when_llm_unavailable():
    # LLM 失败降级：含明显食物特征的短句可过，闲聊不可过
    async def bad_llm(prompt, task_name=""):
        raise TimeoutError("timeout")

    got = asyncio.run(md.parse_recommendation_smart("宫保鸡丁饭", generate=bad_llm, enabled=True))
    assert got == ("dish", "宫保鸡丁饭")
    assert asyncio.run(md.parse_recommendation_smart("作业好多啊", generate=bad_llm, enabled=True)) is None


def test_custom_dish_reaches_real_meal_event():
    st = NS(career=NS(stage="college"), meta=NS(seed=7, difficulty="normal", last_tick="2026-12-14T12:00:00"),
            needs=NS(money=300.0, hunger=.7, mood=.5, health=.7, stress=.2), evolution={})
    md.create_pending(st, day="2026-12-14", slot_id="lunch", meal="午餐", dish="牛肉面",
                      label="午餐", price=15, now_ts=100, status="asked")
    parsed = ("dish", "螺蛳粉")
    assert md.record_dish_or_delegate(st, parsed, 110) == "dish"
    ev = physiology._meal(st, NS(id="lunch", name="午餐", kind="meal"),
                          rng_for(5, "custom-dish"), at_home=False)[0]
    assert ev.meta["menu"] == "螺蛳粉"
    assert ev.meta["venue"] == "校外小店"
    assert ev.meta["followed_recommendation"] is True


# ---------------------------------------------------------------- 4. 端到端：hold→推荐→立即结算→body 拿到真菜且不重复

def test_deferred_meal_with_custom_recommendation_settles_once_and_feeds_body(monkeypatch):
    plugin, _ = ar.make_plugin(monkeypatch)
    # 用真实 SimWorld 替换夹具里的 FakeWorld
    st = WorldState()
    st.meta.stage = "senior"
    st.career.stage = "senior"
    st.meta.seed = 11
    st.meta.difficulty = "normal"
    st.meta.last_tick = "2026-12-14T11:38:00"
    st.needs.money = 600.0
    plugin.world = SimWorld(st, cfg=None)

    t_hold = datetime(2026, 12, 14, 11, 40)
    # hold 回调：直接要求 hold 住 lunch（模拟外食意愿命中）
    want = {"day": "2026-12-14", "slot_id": "lunch", "meal": "午餐",
            "dish": "黄焖鸡配米饭", "label": "午餐", "price": 19.0, "at_home": False}
    r1 = plugin.world.engine.catch_up(t_hold, hold=lambda d, s: want if s.id == "lunch" else None)
    assert plugin.world.engine._deferred_meal is not None

    # 创建外食 pending 并模拟问出口
    row = md.create_pending(st, day="2026-12-14", slot_id="lunch", meal="午餐",
                            dish="黄焖鸡配米饭", label="午餐", price=19, now_ts=t_hold.timestamp(), status="asked")
    row["asked_at"] = t_hold.timestamp()
    row["nudge_at"] = t_hold.timestamp() + 150
    row["deadline_at"] = t_hold.timestamp() + 300
    row["stream"] = "stream-1"

    # 1) 等回复期间：body 读到的 current.kind 不是 meal，不会提前按假菜吃
    ls_waiting = ls.build_life_state(st, datetime(2026, 12, 14, 11, 42))
    assert ls_waiting["ready"] is True and ls_waiting["current"]["kind"] != "meal"

    # 2) 用户 11:43 直接回了词表外菜名（走审核 + record_dish_or_delegate）
    parsed = asyncio.run(md.parse_recommendation_smart("宫保鸡丁盖饭", enabled=False))
    assert parsed is not None and parsed[0] == "dish"
    assert md.record_dish_or_delegate(st, parsed, t_hold.timestamp() + 180) == "dish"
    box_now = datetime(2026, 12, 14, 11, 43)
    assert asyncio.run(plugin._service_meal_wait(box_now)) is False
    # 模拟 _tick_once 随后的正常推进（hold 已 handled，不会二次 hold）
    plugin.world.tick(box_now, origin="tick", hold=plugin._hold_for_meal)

    # 日程事件里已经有真实吃到的那道菜
    canteen_rows = [r for r in st.recent if (r.get("meta") or {}).get("canteen") and r.get("slot") == "lunch"]
    assert len(canteen_rows) == 1, "这顿 lunch 已经真实结算过一次"
    assert canteen_rows[0]["meta"]["menu"] == parsed[1]
    # 事件时间由引擎结算时刻写入（早于原 lunch 结束 12:30，且属于当天）
    assert canteen_rows[0]["at"].startswith("2026-12-14")

    # 3) body 在 11:45 和 11:55 轮询：都看到 meal + 真实菜名，且摘要恒定（不会重复吃）
    ls_a = ls.build_life_state(st, datetime(2026, 12, 14, 11, 45))
    ls_b = ls.build_life_state(st, datetime(2026, 12, 14, 11, 55))
    assert ls_a["current"]["kind"] == "meal"
    assert parsed[1] in ls_a["current"]["summary"]
    assert ls_a["current"]["summary"] == ls_b["current"]["summary"]

    # 4) 跨过原 lunch slot_end（12:30）后也不再重复结算第二顿
    plugin.world.tick(datetime(2026, 12, 14, 12, 35), origin="tick", hold=plugin._hold_for_meal)
    canteen_rows_after = [r for r in st.recent if (r.get("meta") or {}).get("canteen") and r.get("slot") == "lunch"]
    assert len(canteen_rows_after) == 1, "提前结算过的饭不能在 12:30 再结算一次"
    assert st.needs.money < 600.0


# ---------------------------------------------------------------- 5. 二次 review 回归加固

def test_gift_parser_review_hardening():
    # 中文口语简写尾数与角位
    assert mf.parse_gift_amount("给你转一百二") == 120.0
    assert mf.parse_gift_amount("给你转一千五") == 1500.0
    assert mf.parse_gift_amount("给你转两百五") == 250.0
    assert mf.parse_gift_amount("给你转一百零五") == 105.0
    assert mf.parse_gift_amount("给你转20块5毛") == 20.5
    assert mf.parse_gift_amount("给你转五块五毛") == 5.5
    # 大额/玩笑截断、非给她的钱、改口句一律不认
    for bad in ("给你转一个亿", "给你转100万", "我生活费只有1500了", "这个月零花钱200省着点",
                "抢到红包50", "转账手续费50", "红包200块我发群里了", "给你转50，不，是100"):
        assert mf.parse_gift_amount(bad) is None, bad
    # 正常送钱句式不受影响
    assert mf.parse_gift_amount("发个红包66") == 66.0
    assert mf.parse_gift_amount("转账50给你") == 50.0
    # 回应窗口内随口回「6」「1」不当钱，写明单位或 >=10 才收
    assert mf.parse_gift_amount("6", after_ask=True) is None
    assert mf.parse_gift_amount("1", after_ask=True) is None
    assert mf.parse_gift_amount("5块", after_ask=True) == 5.0
    assert mf.parse_gift_amount("50", after_ask=True) == 50.0


def _meal_msg(text: str) -> dict:
    return {"session_id": "stream-1", "chat_type": "private", "text": text, "raw_message": text,
            "message_info": {"group_info": None, "user_info": {"user_id": "2710555725"}}}


def test_meal_hook_rejects_rejections_for_builtin_dishes(monkeypatch):
    for bad in ("别吃酸菜鱼", "别点酸菜鱼", "酸菜鱼能吃吗", "吃酸菜鱼配电池"):
        plugin, _, row = _asked(monkeypatch)
        asyncio.run(plugin.record_meal_recommendation(message=_meal_msg(bad)))
        assert "decision" not in row, bad
        assert md.preferred_for(plugin.world.state, NS(id="dinner"), day="2026-12-14") == ""


def test_meal_hook_accepts_positive_with_allergy_note_or_proposal_tail(monkeypatch):
    plugin, _, row = _asked(monkeypatch)
    asyncio.run(plugin.record_meal_recommendation(message=_meal_msg("我不吃香菜，给我来个冒烤鸭")))
    assert row.get("decision") == "冒烤鸭"
    assert md.preferred_for(plugin.world.state, NS(id="dinner"), day="2026-12-14") == "冒烤鸭"

    plugin2, _, row2 = _asked(monkeypatch)
    asyncio.run(plugin2.record_meal_recommendation(message=_meal_msg("冒烤鸭可以吗")))
    assert row2.get("decision") == "冒烤鸭"


def test_smart_llm_unrelated_hallucination_rejected():
    async def hallucinated(prompt, task_name=""):
        return '{"ok": true, "dish": "兰州牛肉面"}'

    # 原候选「路边看见一只猫」与模型幻觉菜名无共同实字，拒收
    got = asyncio.run(md.parse_recommendation_smart("路边看见一只猫", generate=hallucinated, enabled=True))
    assert got is None


def test_early_meal_near_slot_end_compensates_body_poll_after_slot_end(monkeypatch):
    plugin, _ = ar.make_plugin(monkeypatch)
    st = WorldState()
    st.meta.stage = "senior"
    st.career.stage = "senior"
    st.meta.seed = 11
    st.meta.difficulty = "normal"
    st.meta.last_tick = "2026-12-14T11:38:00"
    st.needs.money = 600.0
    world = SimWorld(st, cfg=None)
    plugin.world = world
    t_hold = datetime(2026, 12, 14, 11, 40)
    want = {"day": "2026-12-14", "slot_id": "lunch", "meal": "午餐",
            "dish": "黄焖鸡配米饭", "label": "午餐", "price": 19.0, "at_home": False}
    world.engine.catch_up(t_hold, hold=lambda d, s: want if s.id == "lunch" else None)

    row = md.create_pending(st, day="2026-12-14", slot_id="lunch", meal="午餐",
                            dish="黄焖鸡配米饭", label="午餐", price=19, now_ts=t_hold.timestamp(), status="asked")
    row["asked_at"] = t_hold.timestamp()
    row["deadline_at"] = t_hold.timestamp() + 300
    md.record_dish_or_delegate(st, ("dish", "螺蛳粉"), t_hold.timestamp() + 180)

    # 走真实 _service_meal_wait：12:26 结算（距原 slot_end 仅 4 分钟）
    assert asyncio.run(plugin._service_meal_wait(datetime(2026, 12, 14, 12, 26))) is False
    assert md.pending(st) is None
    world.tick(datetime(2026, 12, 14, 12, 26), origin="tick", hold=plugin._hold_for_meal)

    real_dish = [r for r in st.recent if (r.get("meta") or {}).get("canteen") and r.get("slot") == "lunch"][0]["meta"]["menu"]
    snapshots = []
    for t in (datetime(2026, 12, 14, 12, 27), datetime(2026, 12, 14, 12, 29),
              datetime(2026, 12, 14, 12, 31), datetime(2026, 12, 14, 12, 35)):
        cur = ls.build_life_state(st, t)["current"]
        assert cur["kind"] == "meal"
        assert real_dish in cur["summary"]
        snapshots.append((cur["summary"], cur["start"], cur["end"]))
    assert len(set(snapshots)) == 1, "跨 slot_end 前后 summary/start/end 必须恒定，身体去重键才不会变"

    # 补偿窗口过后恢复午休 rest，且 lunch 始终只结算一次
    cur_late = ls.build_life_state(st, datetime(2026, 12, 14, 12, 45))["current"]
    assert cur_late["kind"] != "meal"
    assert len([r for r in st.recent if (r.get("meta") or {}).get("canteen") and r.get("slot") == "lunch"]) == 1
