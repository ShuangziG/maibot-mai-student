# -*- coding: utf-8 -*-
"""外食等待状态：对方回复直接结束并结算；5 分钟没回自动结算，10 分钟定时器注入「已经点了xxx」。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import test_activity_rhythm as ar
import test_meal_dialogue as tmd
from core.rng import rng_for
from sim import meal_dialogue as md
from sim import physiology

EXPECTED_TMPL = "（你刚询问了推荐吃什么，对方没有回应你，已经点了%s，就按这个吃了。）"


def test_unanswered_note_pure_states_and_windows():
    assert md.UNANSWERED_NOTE_SECONDS == 600.0
    st = tmd._fresh_state()
    row = md.create_pending(st, day="2026-12-14", slot_id="dinner", meal="晚餐",
                            dish="酸菜鱼配米饭", label="晚饭", price=26, now_ts=100,
                            stream="s1", status="queued")
    # 排队/发送中不算进入等待；进入 asked 等待状态期间也绝不注入这句
    assert md.unanswered_note(st, 120, stream_id="s1") == ""
    md.mark_asked(st, row["id"], 110)
    assert md.unanswered_note(st, 200, stream_id="s1") == ""
    assert md.unanswered_note(st, 400, stream_id="s1") == ""

    # 对方给了推荐 → 结束状态，不是「没有回应」
    assert md.record_answer(st, "就吃酸菜鱼", 210) == "dish"
    assert md.unanswered_note(st, 220, stream_id="s1") == ""

    # 5 分钟超时未回自动结算：xxx 用日程结算实际吃下的菜（兜底 row["dish"]），持续 10 分钟
    st2 = tmd._fresh_state()
    r2 = md.create_pending(st2, day="2026-12-14", slot_id="dinner", meal="晚餐",
                           dish="酸菜鱼配米饭", label="晚饭", price=26, now_ts=100,
                           stream="s1", status="asked")
    md.mark_asked(st2, r2["id"], 110)
    chosen = md.set_self_choice_preference(st2, r2, 410.0)
    assert chosen == "酸菜鱼配米饭" and md.preferred_source_for(st2, NS(id="dinner"), day="2026-12-14") == "self_timeout"
    md.finish(st2, r2["id"], "waited_five_minutes_self_choice", now_ts=410.0)
    expected = EXPECTED_TMPL % "酸菜鱼配米饭"
    assert md.unanswered_note(st2, 410 + 1, stream_id="s1") == expected
    assert md.unanswered_note(st2, 410 + 600, stream_id="s1") == expected
    assert md.unanswered_note(st2, 410 + 600, stream_id="other") == ""
    assert md.unanswered_note(st2, 410 + 601, stream_id="s1") == ""
    assert md.unanswered_note(st2, 410 + 1200, stream_id="s1") == ""

    # note_settled_meal 回写真实结算菜后优先用真实菜名
    st2.meta.last_tick = "2026-12-14T18:45:00"
    md.note_settled_meal(st2, NS(id="dinner"), "酸菜鱼配米饭")
    assert md.unanswered_note(st2, 420, stream_id="s1") == expected

    # 没问出口、对方委托、对方推荐、普通自吃等 outcome 都不注入
    for outcome in ("offer_not_confirmed", "send_failed", "delegated", "user_recommendation", "nudge"):
        st3 = tmd._fresh_state()
        r3 = md.create_pending(st3, day="2026-12-14", slot_id="dinner", meal="晚餐",
                               dish="d", label="晚饭", price=20, now_ts=100,
                               stream="s1", status="asked")
        md.finish(st3, r3["id"], outcome, now_ts=500.0)
        assert md.unanswered_note(st3, 510.0, stream_id="s1") == ""


def test_waiting_reply_ends_state_without_unanswered_note(monkeypatch):
    # 回复具体菜：结束状态、按推荐吃、绝不注入未回应句
    plugin, box, row = tmd._asked(monkeypatch)
    dish0 = row["dish"]
    msg = {"session_id": "stream-1", "chat_type": "private",
           "message_info": {"group_info": None, "user_info": {"user_id": "2710555725"}},
           "raw_message": "吃水煮肉片吧", "text": "吃水煮肉片吧"}
    asyncio.run(plugin.record_meal_recommendation(message=msg))
    box["now"] = ar.EVENING + timedelta(seconds=30)
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is False
    assert md.pending(plugin.world.state) is None
    assert plugin.world.state.evolution[md.KEY]["last"]["outcome"] == "user_recommendation"
    assert md.unanswered_note(plugin.world.state, box["now"].timestamp(), stream_id="stream-1") == ""
    assert md.unanswered_note(plugin.world.state, box["now"].timestamp(), stream_id=row.get("stream")) == ""
    assert dish0  # 原日程菜未被超时自选覆盖

    # 回复委托「随便你定」：直接结束状态、不注入未回应句
    plugin2, box2, _ = tmd._asked(monkeypatch)
    msg2 = dict(msg, raw_message="随便你定", text="随便你定")
    asyncio.run(plugin2.record_meal_recommendation(message=msg2))
    assert asyncio.run(plugin2._service_meal_wait(box2["now"] + timedelta(seconds=10))) is False
    assert plugin2.world.state.evolution[md.KEY]["last"]["outcome"] == "delegated"
    assert md.unanswered_note(plugin2.world.state, box2["now"].timestamp(), stream_id="stream-1") == ""


def test_timeout_self_choice_settles_schedule_dish_and_injects_exact_note(monkeypatch):
    plugin, box, row = tmd._asked(monkeypatch)
    st = plugin.world.state
    plan_dish = row["dish"]

    # 还在等待状态时：planner 和 replyer 都不注入超时句
    box["now"] = ar.EVENING + timedelta(seconds=60)
    r_wait = asyncio.run(plugin.inject_replyer_trend(session_id="stream-1", extra_prompt="原话"))
    ep_wait = (r_wait or {}).get("modified_kwargs", {}).get("extra_prompt", "原话") if r_wait else "原话"
    assert "你刚询问了推荐吃什么" not in ep_wait

    # 满 5 分钟没回：自动结算，设置日程计划菜偏好
    box["now"] = ar.EVENING + timedelta(seconds=301)
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is False
    last = st.evolution[md.KEY]["last"]
    assert last["outcome"] == "waited_five_minutes_self_choice"
    assert md.pending(st) is None
    assert md.preferred_for(st, NS(id="dinner"), day="2026-12-14") == plan_dish

    # 真实结算这一顿：preferred 优先兑现（本例为原日程菜），提示取实际结算菜 actual_dish，且不冒充用户推荐
    st.meta.last_tick = "2026-12-14T18:45:00"
    events = physiology._meal(st, NS(id="dinner", name="晚餐", kind="meal"),
                              rng_for(1, "meal-timeout-self"), at_home=False)
    meta = events[0].meta
    assert meta["menu"] == plan_dish
    assert meta["recommendation"] is None and meta["followed_recommendation"] is False
    assert md.preferred_for(st, NS(id="dinner"), day="2026-12-14") == ""
    expected = EXPECTED_TMPL % meta["menu"]
    assert md.unanswered_note(st, box["now"].timestamp() + 5, stream_id="stream-1") == expected

    # 关掉普通趋势开关 + 强制节流也照样注入 replyer 和 planner，文案一字不差
    plugin.config.voice.inject_hints = False
    plugin._hint_last["replyer:stream-1"] = ar.EVENING.timestamp() + 999
    res = asyncio.run(plugin.inject_replyer_trend(session_id="stream-1", extra_prompt="原话"))
    ep = res["modified_kwargs"]["extra_prompt"]
    assert expected in ep and "原话" in ep

    items = [{"item_type": "SystemMessageItem", "meta": {}, "parts": [{"type": "text", "text": "SYS"}]}]
    pres = asyncio.run(plugin.inject_planner_trend(session_id="stream-1", items=items))
    parts_text = pres["modified_kwargs"]["items"][0]["parts"][0]["text"]
    assert expected in parts_text and "SYS" in parts_text

    # 10 分钟定时器窗口之外不再注入
    plugin.config.voice.inject_hints = True
    box["now"] = box["now"] + timedelta(seconds=int(md.UNANSWERED_NOTE_SECONDS) + 10)
    plugin._hint_last.clear()
    res_late = asyncio.run(plugin.inject_replyer_trend(session_id="stream-1", extra_prompt="原话"))
    ep_late = (res_late or {}).get("modified_kwargs", {}).get("extra_prompt", "原话") if res_late else "原话"
    assert "你刚询问了推荐吃什么" not in ep_late


def test_late_reply_after_timeout_keeps_10min_timer_note(monkeypatch):
    """超时后她已经自己点了：对方晚回菜名也不改这顿、不撤提示，10 分钟内继续压住改口。"""
    plugin, box, row = tmd._asked(monkeypatch)
    st = plugin.world.state
    box["now"] = ar.EVENING + timedelta(seconds=301)
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is False

    # 模拟引擎真实结算这一顿，记下她实际吃到的菜
    st.meta.last_tick = "2026-12-14T18:45:00"
    events = physiology._meal(st, NS(id="dinner", name="晚餐", kind="meal"),
                              rng_for(1, "meal-timeout-self"), at_home=False)
    eaten = events[0].meta["menu"]
    expected = EXPECTED_TMPL % eaten

    # 超时后对方晚回「吃水煮肉片吧」：没有 pending，不会改 preference 或账本
    late_msg = {"session_id": "stream-1", "chat_type": "private",
                "message_info": {"group_info": None, "user_info": {"user_id": "2710555725"}},
                "raw_message": "吃水煮肉片吧", "text": "吃水煮肉片吧"}
    asyncio.run(plugin.record_meal_recommendation(message=late_msg))
    assert md.pending(st) is None
    assert md.preferred_for(st, NS(id="dinner"), day="2026-12-14") == ""
    assert st.evolution[md.KEY]["last"]["actual_dish"] == eaten

    # 晚回复后 5 分钟、9 分钟时提示仍在（防止 LLM 顺着晚到建议改口）；满 10 分钟后消失
    fin_ts = float(st.evolution[md.KEY]["last"]["finished_at"])
    assert md.unanswered_note(st, fin_ts + 300, stream_id="stream-1") == expected
    plugin._hint_last.clear()
    box["now"] = datetime.fromtimestamp(fin_ts + 540)
    res = asyncio.run(plugin.inject_replyer_trend(session_id="stream-1", extra_prompt="原话"))
    ep = (res or {}).get("modified_kwargs", {}).get("extra_prompt", "原话") if res else "原话"
    assert expected in ep
    assert md.unanswered_note(st, fin_ts + 600.5, stream_id="stream-1") == ""


def test_waiting_unanswered_note_not_in_other_stream(monkeypatch):
    plugin, box, row = tmd._asked(monkeypatch)
    box["now"] = ar.EVENING + timedelta(seconds=301)
    assert asyncio.run(plugin._service_meal_wait(box["now"])) is False
    async def _targets():
        return ["stream-1", "stream-2"]
    monkeypatch.setattr(plugin, "_speech_targets", _targets)
    plugin._hint_streams_cache = None
    plugin._hint_last.clear()
    res = asyncio.run(plugin.inject_replyer_trend(session_id="stream-2", extra_prompt="原话"))
    ep = (res or {}).get("modified_kwargs", {}).get("extra_prompt", "原话") if res else "原话"
    assert "你刚询问了推荐吃什么" not in ep
