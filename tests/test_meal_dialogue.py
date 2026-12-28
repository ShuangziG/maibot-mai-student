# -*- coding: utf-8 -*-
"""外食商量：触发而已，不强制；推荐真的落到下一餐；没回复或委托就自己定。"""
from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace as NS

import pytest

import test_activity_rhythm as ar
from core.rng import rng_for
from sim import meal_dialogue as md
from sim import meals, physiology


def _fresh_state():
    st = NS(career=NS(day_no=3, week_no=2, stage="senior"),
            meta=NS(seed=7, difficulty="normal", last_tick="2026-12-14T18:30:00"),
            needs=NS(money=800.0, hunger=.7, mood=.5, health=.7, stress=.2),
            evolution={})
    return st


def test_discrete_recommendation_negation_and_delegation():
    assert md.parse_recommendation("晚饭就吃酸菜鱼吧") == ("dish", "酸菜鱼配米饭")
    assert md.parse_recommendation("牛肉面，多加香菜") == ("dish", "兰州牛肉面")
    assert md.parse_recommendation("别给我酸菜鱼了") is None
    assert md.parse_recommendation("你看着办，随便买一份") == ("delegate", None)
    assert md.parse_recommendation("不用你管") is None
    assert md.parse_recommendation("今天这节有意思") is None


def test_only_spoken_questions_are_answerable_and_preference_does_not_spill():
    st = _fresh_state()
    row = md.create_pending(st, day="2026-12-14", slot_id="dinner", meal="晚餐",
                            dish="酸菜鱼配米饭", label="晚饭", price=26, now_ts=100,
                            stream="s1", nudge_delay=150)
    assert md.record_answer(st, "随便", 101) == "none"
    assert md.mark_asked(st, row["id"], 110)["deadline_at"] == 410
    assert md.record_answer(st, "别给我酸菜鱼", 120) == "none"
    assert md.preferred_for(st, NS(id="dinner")) == ""
    assert md.due_nudge(row, 259) is False and md.due_nudge(row, 260) is True
    assert md.record_answer(st, "那就水煮肉片", 150) == "dish"
    assert md.preferred_for(st, NS(id="dinner"), day="2026-12-14") == "川味水煮肉片配米饭"
    assert md.preferred_for(st, NS(id="lunch"), day="2026-12-14") == ""
    assert md.preferred_for(st, NS(id="dinner"), day="2026-12-15") == ""
    assert md.due_nudge(row, 260) is False, "已经拿到推荐就静静记下，不催"
    md.consume_preference(st, NS(id="dinner"), day="2026-12-14")
    assert md.preferred_for(st, NS(id="dinner"), day="2026-12-14") == ""
    assert md.record_answer(st, "奶茶也行", 151) == "none"


@pytest.mark.parametrize("stage, at_home", [("senior", True), ("college", True), ("college", False)])
def test_explicit_user_recommendation_wins_over_random_venue_choice(stage, at_home):
    st = _fresh_state()
    st.career.stage = stage
    md.create_pending(st, day="2026-12-14", slot_id="dinner", meal="晚餐", dish="随便",
                      label="晚餐", price=18, now_ts=100, status="asked")
    assert md.record_answer(st, "我想吃水煮肉片！", 110) == "dish"
    before = st.needs.money
    events = physiology._meal(st, NS(id="dinner", name="晚餐", kind="meal"),
                              rng_for(1, "meal-user-choice"), at_home=at_home)
    meta = events[0].meta
    assert meta["venue"] == "校外小店"
    assert meta["menu"] == "川味水煮肉片配米饭"
    assert meta["followed_recommendation"] is True
    assert meta["canteen"]["recommendation"] == "川味水煮肉片配米饭"
    assert meta["cost"] == 24 and st.needs.money == pytest.approx(before - 24)
    assert md.preferred_for(st, NS(id="dinner"), day="2026-12-14") == ""
    again = physiology._meal(st, NS(id="dinner", name="晚餐", kind="meal"),
                             rng_for(2, "meal-next"), at_home=at_home)[0].meta
    assert again["recommendation"] is None and again["followed_recommendation"] is False


def test_breakfast_and_too_little_money_do_not_pretend_to_follow():
    st = _fresh_state()
    plan = meals.plan_meal(st, NS(id="breakfast", name="早餐", kind="meal"),
                            rng_for(1, "x"), at_home=True, preferred="牛肉面")
    assert plan["venue"] != "校外小店"
    st.needs.money = 12.0
    plan = meals.plan_meal(st, NS(id="dinner", name="晚餐", kind="meal"),
                            rng_for(1, "x"), at_home=True, preferred="酸菜鱼配米饭")
    assert plan["venue"] != "校外小店" and plan["price"] <= 12.0
    assert "吃不起" in plan["reason"]


def _defer(plugin):
    plugin.world.engine._deferred_meal = {
        "day": "2026-12-14", "slot_id": "dinner",
        "info": {"day": "2026-12-14", "slot_id": "dinner", "meal": "晚餐",
                 "dish": "酸菜鱼配米饭", "label": "晚餐", "price": 26.0, "at_home": True},
    }


def _asked(monkeypatch):
    plugin, box = ar.make_plugin(monkeypatch)
    _defer(plugin)
    assert asyncio.run(plugin._offer_meal_choice(box["now"])) is True
    assert md.pending(plugin.world.state)["status"] == "queued"
    args = {"target_stream_id": "stream-1"}
    routed = asyncio.run(plugin.inject_replyer_trend(
        session_id="stream-1", reply_message_id="", reply_tool_args=args))
    reply = "晚上想尝尝酸菜鱼，你帮我看看呗。"
    asyncio.run(plugin.record_after_reply(session_id="stream-1", reply_message_id="",
        response=reply, reply_tool_args=routed["modified_kwargs"]["reply_tool_args"]))
    asyncio.run(plugin.record_confirmed_proactive_reply(session_id="stream-1", reply_message_id="", response=reply))
    row = md.pending(plugin.world.state)
    assert row["status"] == "asked" and row["asked_at"] == box["now"].timestamp()
    return plugin, box, row


def test_confirmation_starts_clock_only_after_question_really_sent(monkeypatch):
    plugin, box, row = _asked(monkeypatch)
    assert plugin.sent == [] and plugin.triggers and plugin._said_today == 1
    assert row["deadline_at"] - row["asked_at"] == 300.0
    assert 120 <= row["nudge_at"] - row["asked_at"] <= 180
    box["now"] = ar.EVENING + timedelta(minutes=1)
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is True
    assert plugin.sent == []


def test_waiting_queue_timeout_releases_world_without_claiming_it_spoke(monkeypatch):
    plugin, box = ar.make_plugin(monkeypatch)
    _defer(plugin)
    assert asyncio.run(plugin._offer_meal_choice(box["now"])) is True
    assert plugin._said_today == 0 and plugin.sent == []
    box["now"] = ar.EVENING + timedelta(seconds=119)
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is True
    box["now"] = ar.EVENING + timedelta(seconds=120)
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is False
    assert md.pending(plugin.world.state) is None
    box_state = plugin.world.state.evolution[md.KEY]
    assert box_state["last"]["outcome"] == "offer_not_confirmed"
    assert plugin._pending_trend is None and plugin._said_today == 0


def test_one_gentle_nudge_then_self_choice_at_five_minutes(monkeypatch):
    plugin, box, row = _asked(monkeypatch)
    st = plugin.world.state
    box["now"] = ar.EVENING + timedelta(seconds=row["nudge_delay"] - 1)
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is True
    assert plugin.sent == []
    box["now"] = ar.EVENING + timedelta(seconds=row["nudge_delay"])
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is True
    assert len(plugin.sent) == 1 and row["nudged"] is True
    assert plugin.sent[0][0] in md.NUDGE_LINES and plugin.sent[0][1] == "stream-1"
    box["now"] = ar.EVENING + timedelta(seconds=row["nudge_delay"] + 1)
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is True
    assert len(plugin.sent) == 1, "只催一次"
    box["now"] = ar.EVENING + timedelta(seconds=300)
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is False
    assert md.pending(st) is None
    assert st.evolution[md.KEY]["last"]["outcome"] == "waited_five_minutes_self_choice"
    # 超时自选绑定日程自动生成的菜（来源 self_timeout，不是用户推荐），结算即消费
    assert md.preferred_for(st, NS(id="dinner"), day="2026-12-14") == row["dish"]
    assert md.preferred_source_for(st, NS(id="dinner"), day="2026-12-14") == "self_timeout"


def test_actual_private_reply_becomes_next_meal_not_just_chat(monkeypatch):
    plugin, box, row = _asked(monkeypatch)
    st = plugin.world.state
    msg = {"session_id": "stream-1", "chat_type": "private",
           "message_info": {"group_info": None, "user_info": {"user_id": "2710555725"}},
           "raw_message": "就吃酸菜鱼", "text": "就吃酸菜鱼"}
    asyncio.run(plugin.record_meal_recommendation(message=msg))
    assert row["decision"] == "酸菜鱼配米饭"
    assert md.pending(st)["status"] == "asked"
    box["now"] = ar.EVENING + timedelta(seconds=20)
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is False
    assert md.pending(st) is None and plugin.sent == []
    assert st.evolution[md.KEY]["last"]["outcome"] == "user_recommendation"
    assert md.preferred_for(st, NS(id="dinner"), day="2026-12-14") == "酸菜鱼配米饭"
    assert plugin._pending_trend is None


def test_host_payload_reaches_recommendation(monkeypatch):
    """宿主 chat.receive.after_process 真实载荷形态（12-26 线上故障回归）。

    宿主 serialize_session_message 传的 raw_message 是段列表，文本在
    processed_plain_text 与 text 段的 data 里；旧版 message_text 四个键全对不上，
    返回空串，钩子在 `if not text` 静默退出——「叉烧饭」从未进账，五分钟超时
    引擎自选。这俩用例锁住真实形态。
    """
    plugin, box, row = _asked(monkeypatch)
    msg = {"session_id": "stream-1", "chat_type": "private",
           "message_info": {"group_info": None, "user_info": {"user_id": "2710555725"}},
           "processed_plain_text": "叉烧饭",
           "raw_message": [{"type": "text", "data": "叉烧饭"}]}
    asyncio.run(plugin.record_meal_recommendation(message=msg))
    assert row["decision"] == "叉烧饭"
    assert md.pending(plugin.world.state)["status"] == "asked"
    box["now"] = ar.EVENING + timedelta(seconds=20)
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is False
    st = plugin.world.state
    assert st.evolution[md.KEY]["last"]["outcome"] == "user_recommendation"
    assert md.preferred_for(st, NS(id="dinner"), day="2026-12-14") == "叉烧饭"


def test_message_text_accepts_host_payload_shapes():
    assert md.message_text({"raw_message": [{"type": "text", "data": "叉烧饭"}]}) == "叉烧饭"
    assert md.message_text({"processed_plain_text": "就吃酸菜鱼",
                            "raw_message": [{"type": "text", "data": "就吃酸菜鱼"}]}) == "就吃酸菜鱼"
    assert md.message_text({"raw_message": [{"type": "image", "data": "xx"},
                                            {"type": "text", "data": "叉烧饭"}]}) == "叉烧饭"
    # 旧形态继续兼容
    assert md.message_text({"raw_message": "就吃酸菜鱼", "text": "就吃酸菜鱼"}) == "就吃酸菜鱼"
    assert md.message_text({"segments": ["旧形态"]}) == "旧形态"
    assert md.message_text({"segments": [{"data": {"text": "嵌套形态"}}]}) == "嵌套形态"
    assert md.message_text(None) == ""
    assert md.message_text({}) == ""


def test_wrong_chat_or_unsolicited_chatter_cannot_change_meal(monkeypatch):
    plugin, _, row = _asked(monkeypatch)
    valid = {"session_id": "stream-1", "chat_type": "private",
             "message_info": {"group_info": None, "user_info": {"user_id": "2710555725"}},
             "raw_message": "吃酸菜鱼", "text": "吃酸菜鱼"}
    for bad in ({**valid, "session_id": "elsewhere"}, {**valid, "chat_type": "group"},
                {**valid, "message_info": {"group_info": {"group_id": "g"}, "user_info": {"user_id": "2710555725"}}},
                {**valid, "message_info": {"group_info": None, "user_info": {"user_id": "999"}}}):
        asyncio.run(plugin.record_meal_recommendation(message=bad))
    assert "decision" not in row and md.preferred_for(plugin.world.state, NS(id="dinner"), day="2026-12-14") == ""


def test_delegate_releases_immediately_and_clears_old_preference(monkeypatch):
    plugin, box, row = _asked(monkeypatch)
    st = plugin.world.state
    asyncio.run(plugin.record_meal_recommendation(message={"session_id": "stream-1", "chat_type": "private",
        "message_info": {"group_info": None, "user_info": {"user_id": "2710555725"}}, "raw_message": "随便你定"}))
    assert row["decision"] == "self"
    assert asyncio.run(plugin._service_meal_wait(box["now"] + timedelta(seconds=1))) is False
    assert st.evolution[md.KEY]["last"]["outcome"] == "delegated"
    assert md.preferred_for(st, NS(id="dinner"), day="2026-12-14") == ""


def test_willingness_switch_chance_and_not_asked_never_stall_leave(monkeypatch):
    plugin, box = ar.make_plugin(monkeypatch)
    _defer(plugin)
    plugin.config.voice.meal_ask_enabled = False
    assert asyncio.run(plugin._offer_meal_choice(box["now"])) is False
    assert plugin.triggers == [] and md.pending(plugin.world.state) is None
    assert md.is_handled(plugin.world.state, "2026-12-14", "dinner")
    plugin2, box2 = ar.make_plugin(monkeypatch)
    _defer(plugin2)
    monkeypatch.setattr(plugin_mod_random(), "random", lambda: 0.71)
    assert asyncio.run(plugin2._offer_meal_choice(box2["now"])) is False
    assert plugin2.triggers == [] and md.pending(plugin2.world.state) is None
    assert plugin2.world.state.evolution[md.KEY]["handled"]["2026-12-14|dinner"]["reason"] == "not_this_time"


def plugin_mod_random():
    return ar.plugin_mod.random
