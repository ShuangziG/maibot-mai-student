# -*- coding: utf-8 -*-
"""主动发言分时调度：先验、学习、额度、节拍、真实消息过滤及确认记账。"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import random
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import intent  # noqa: E402
from core.models import WorldState  # noqa: E402
from voice import activity  # noqa: E402
from voice import share as share_mod  # noqa: E402

MON = datetime(2026, 12, 14, 9, 30)       # 普通档Monday上午，有课
EVENING = MON.replace(hour=19, minute=30)
SAT = datetime(2026, 12, 12, 9, 30)


def state():
    st = WorldState()
    st.meta.difficulty = "normal"
    return st


def cfg(**over):
    base = dict(daily_limit=6, start_hour=7, end_hour=22, min_gap_minutes=45,
                quiet_in_class=True, proactive_enabled=True, adaptive_rhythm=True,
                planner_trigger=True, share_threshold=0.55, auto_stream=True,
                target_qq="")
    base.update(over)
    return SimpleNamespace(**base)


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
    package_name = "maibot_student_life_activity_test"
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


def _fix_clock(monkeypatch):
    box = {"now": EVENING}

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return box["now"]

    monkeypatch.setattr(plugin_mod, "datetime", FixedDateTime)
    return box


# ---------------------------------------------------------------- 纯调度


def test_cold_start_prior_prefers_release_time_over_class_time():
    st = state()
    morning = activity.probability(st, cfg(), MON)
    evening = activity.probability(st, cfg(), EVENING)
    assert morning > 0.0, "课间/课堂低优先不等于永久关闭"
    assert evening > morning * 5
    assert abs(sum(activity.hourly_weights(st, MON)) - 1.0) < 1e-12
    # 周末上午没有课，先验应比同小时的教学日更活跃。
    assert activity.probability(st, cfg(), SAT) > morning


def test_short_window_is_smoothed_and_real_evening_activity_moves_probability():
    cold_st = state()
    evening_st = state()
    for weekday_offset in range(7):
        for _ in range(3):
            activity.record_user_message(evening_st, datetime(2026, 12, 5, 21, 10) + timedelta(days=weekday_offset))
    cold_morning = activity.probability(cold_st, cfg(), MON)
    learned_morning = activity.probability(evening_st, cfg(), MON)
    at_night = EVENING.replace(hour=21, minute=30)
    cold_evening = activity.probability(cold_st, cfg(), at_night)
    learned_evening = activity.probability(evening_st, cfg(), at_night)
    assert 0.0 < learned_morning < cold_morning
    assert learned_evening > cold_evening
    counts = activity.observed_counts(evening_st, MON)
    assert sum(counts) == 15 and counts[21] == 15
    # 有观测不等于把上课硬门槛改了。
    assert activity.hourly_weights(evening_st, MON)[10] > 0.0


def test_morning_active_user_can_raise_morning_probability():
    cold_st = state()
    morning_st = state()
    for _ in range(30):
        activity.record_user_message(morning_st, datetime(2026, 12, 11, 9, 10))
    assert activity.probability(morning_st, cfg(), MON) > activity.probability(cold_st, cfg(), MON)


def test_weekend_and_weekday_samples_do_not_mix():
    st = state()
    activity.record_user_message(st, datetime(2026, 12, 13, 20, 0))  # Sunday
    mon_counts = activity.observed_counts(st, MON.replace(hour=20))
    sat_counts = activity.observed_counts(st, datetime(2026, 12, 19, 20, 0))
    assert sum(mon_counts) == 0
    assert sum(sat_counts) == 1 and sat_counts[20] == 1


def test_samples_pruned_to_28_days_and_store_has_only_time_buckets():
    st = state()
    start = datetime(2026, 11, 1, 21, 0)
    activity.record_user_message(st, start)
    for offset in range(1, 30):
        activity.record_user_message(st, start + timedelta(days=offset))
    rows = st.evolution[activity.STORE_KEY]["days"]
    assert len(rows) == 28
    assert start.date().isoformat() not in rows
    assert set(next(iter(rows.values()))) == {"hours", "count"}
    all_counts = [int(value) for row in rows.values() for value in row["hours"]]
    assert sum(all_counts) == 28


def test_remaining_quota_scales_chance_to_zero_and_never_exceeds_limit():
    st = state()
    base = activity.plan(st, cfg(), EVENING)
    for i in range(5):
        intent.record_said(st, "真的说了", "想分享", EVENING.isoformat(), EVENING.date())
    remaining = activity.plan(st, cfg(), EVENING)
    assert base.remaining == 6 and remaining.remaining == 1
    # 每小时目标速率与剩余额度成正比；分钟概率走指数换算，不要求恰好一比六。
    assert remaining.hour_rate == pytest.approx(base.hour_rate / 6, rel=1e-9)
    assert 0.0 < remaining.per_minute < base.per_minute
    intent.record_said(st, "最后一条", "想分享", EVENING.isoformat(), EVENING.date())
    full = activity.plan(st, cfg(), EVENING)
    assert full.remaining == 0 and full.per_minute == 0.0
    assert activity.should_attempt(st, cfg(), EVENING, lambda: 0.0) is False


def test_quota_and_activity_roll_over_to_new_day():
    st = state()
    for _ in range(6):
        intent.record_said(st, "今天真的说了", "想分享", EVENING.isoformat(), EVENING.date())
    assert activity.probability(st, cfg(), EVENING) == 0.0
    next_day = EVENING + timedelta(days=1)
    assert activity.plan(st, cfg(), next_day).remaining == 6
    assert activity.probability(st, cfg(), next_day) > 0.0
    activity.record_user_message(st, EVENING)
    activity.record_user_message(st, next_day)
    rows = st.evolution[activity.STORE_KEY]["days"]
    assert rows["2026-12-14"]["hours"][19] == 1
    assert rows["2026-12-15"]["hours"][19] == 1


def test_hourly_rate_uses_remaining_day_mass_and_tick_interval():
    st = state()
    late = EVENING.replace(hour=22, minute=10)   # 放学回到家后的自由时间
    p19 = activity.plan(st, cfg(), EVENING)
    p22 = activity.plan(st, cfg(), late)
    assert p22.tail_mass < p19.tail_mass
    assert p22.hour_rate > p19.hour_rate
    assert p22.per_minute > p19.per_minute, "越晚、越接近可用的活跃时段，尝试概率随剩余尾部收敛而上升"
    minute = activity.probability(st, cfg(), EVENING)
    assert activity.probability_for_interval(st, cfg(), EVENING, 15.0) < minute
    assert activity.probability_for_interval(st, cfg(), EVENING, 300.0) > minute
    assert 0.0 <= minute < 1.0


# ---------------------------------------------------------------- 插件装配


class FakeEngine:
    def __init__(self, kind="free"):
        self.kind = kind

    def snapshot(self, now):
        return {"now": {"kind": self.kind}}


class FakeWorld:
    def __init__(self, st, kind="free"):
        self.state = st
        self.engine = FakeEngine(kind)


def _event(text="刚解出一道很难的数学题，心里一下子松快了"):
    return SimpleNamespace(text=text, weight=1.0, meta={"intent": True, "why": "想分享"},
                           valence=0.5)


def make_plugin(monkeypatch, *, kind="free", now=EVENING, adaptive=True, planner_trigger=True,
                target_qq="2710555725", daily_limit=6, tick_seconds=60):
    box = _fix_clock(monkeypatch)
    box["now"] = now
    st = state()
    plugin = plugin_mod.MaiStudentPlugin()
    plugin.world = FakeWorld(st, kind)
    plugin._data_dir = None
    plugin.config = SimpleNamespace(
        voice=cfg(adaptive_rhythm=adaptive, planner_trigger=planner_trigger,
                  target_qq=target_qq, daily_limit=daily_limit),
        engine=SimpleNamespace(tick_seconds=tick_seconds),
        llm=SimpleNamespace(enabled=False, task_for=lambda _: "polish"),
    )
    plugin.triggers = []
    plugin.sent = []

    async def trigger(**kwargs):
        plugin.triggers.append(kwargs)
        return {"success": True, "queued": True,
                "stream_id": kwargs.get("stream_id") or "stream-1",
                "task_id": "proactive:maibot-student-life:task-%d" % len(plugin.triggers)}

    async def send_text(text, stream_id):
        plugin.sent.append((text, stream_id))

    plugin.ctx = SimpleNamespace(
        maisaka=SimpleNamespace(proactive=SimpleNamespace(trigger=trigger)),
        send=SimpleNamespace(text=send_text),
    )

    async def targets():
        return ["stream-1"]

    plugin._speech_targets = targets
    plugin._private_speech_targets = targets
    monkeypatch.setattr(plugin_mod.random, "random", lambda: 0.0)
    return plugin, box


def run_attempt(plugin, now, text="刚解出一道很难的数学题，心里一下子松快了"):
    asyncio.run(plugin._maybe_speak(now, [_event(text)]))
    return now


# ---------------------------------------------------------------- 门槛、尝试冷却与确认


def test_default_probability_can_suppress_try_but_switch_off_restores_always_try(monkeypatch):
    plugin, _ = make_plugin(monkeypatch)
    monkeypatch.setattr(plugin_mod.random, "random", lambda: 0.999999999)
    run_attempt(plugin, EVENING)
    assert plugin.triggers == []

    plugin.config.voice.adaptive_rhythm = False
    run_attempt(plugin, EVENING)
    assert len(plugin.triggers) == 1


def test_hard_gates_still_win_over_sampling(monkeypatch):
    for kind in ("class", "study", "sleep"):
        plugin, _ = make_plugin(monkeypatch, kind=kind, now=MON)
        run_attempt(plugin, MON)
        assert plugin.triggers == [], "上课、自习、睡觉即使被抽中也不能绕过硬门槛"

    plugin, _ = make_plugin(monkeypatch, daily_limit=1)
    intent.record_said(plugin.world.state, "已经说过了", "想分享", EVENING.isoformat(), EVENING.date())
    run_attempt(plugin, EVENING)
    assert plugin.triggers == []

    plugin, _ = make_plugin(monkeypatch)
    intent.record_said(plugin.world.state, "刚说过", "想分享", EVENING.isoformat(), EVENING.date())
    run_attempt(plugin, EVENING + timedelta(minutes=5))
    assert plugin.triggers == []


def test_trigger_does_not_spend_quota_and_waiting_blocks_duplicate_triggers(monkeypatch):
    plugin, _ = make_plugin(monkeypatch)
    run_attempt(plugin, EVENING)
    assert len(plugin.triggers) == 1
    assert isinstance(plugin._pending_trend, dict)
    assert intent.said_today(plugin.world.state, EVENING.date()) == 0
    assert plugin._said_today == 0

    run_attempt(plugin, EVENING + timedelta(minutes=11))
    assert len(plugin.triggers) == 1
    assert plugin._pending_trend is None, "超过十分钟未确认的 pending 应释放"
    for minutes in (12, 44):
        run_attempt(plugin, EVENING + timedelta(minutes=minutes))
    assert len(plugin.triggers) == 1, "未确认超时后仍须等满尝试间隔"

    run_attempt(plugin, EVENING + timedelta(minutes=46))
    assert len(plugin.triggers) == 2
    run_attempt(plugin, EVENING + timedelta(minutes=47))
    assert len(plugin.triggers) == 2, "新的待确认趋势不能追加触发"


def test_host_roundtrip_counts_rewritten_reply_once(monkeypatch):
    plugin, _ = make_plugin(monkeypatch)
    fact = "刚解出一道很难的数学题，心里一下子松快了"
    run_attempt(plugin, EVENING, fact)
    pending = plugin._pending_trend
    assert pending["stream"] == "stream-1"
    task_id = pending["task_id"]
    assert task_id == "proactive:maibot-student-life:task-1"
    assert intent.said_today(plugin.world.state, EVENING.date()) == 0

    raw_args = {"target_stream_id": "stream-1", "keep": "yes"}
    result = asyncio.run(plugin.inject_replyer_trend(
        session_id="stream-1", reply_message_id="", reply_tool_args=raw_args,
        extra_prompt="旧的"))
    assert result is not None and result["action"] == "continue"
    args = result["modified_kwargs"]["reply_tool_args"]
    assert args["keep"] == "yes"
    assert args[plugin_mod._PROACTIVE_REPLY_FLAG] == task_id
    assert raw_args == {"target_stream_id": "stream-1", "keep": "yes"}, "不能改写宿主原始字典"

    # 宿主 planner/replyer 会重写口吻，不会复述事实原文；记账只认同轮任务标记。
    reply = "今晚总算把那道题磨出来了，脑子终于能歇一会儿。"
    assert "刚解出" not in reply
    asyncio.run(plugin.record_after_reply(
        session_id="stream-1", reply_message_id="", response=reply, reply_tool_args=args))
    assert pending.get("ready_at")
    assert pending.get("reply_text") == reply
    assert intent.said_today(plugin.world.state, EVENING.date()) == 0, "仅生成回复还不能扣额度"
    assert plugin._pending_trend is pending

    asyncio.run(plugin.record_confirmed_proactive_reply(
        session_id="stream-1", reply_message_id="", response=reply))
    assert intent.said_today(plugin.world.state, EVENING.date()) == 1
    assert plugin._said_today == 1 and plugin._pending_trend is None

    asyncio.run(plugin.record_after_reply(
        session_id="stream-1", reply_message_id="", response=reply, reply_tool_args=args))
    asyncio.run(plugin.record_confirmed_proactive_reply(
        session_id="stream-1", reply_message_id="", response=reply))
    assert intent.said_today(plugin.world.state, EVENING.date()) == 1, "重复回调不能重复扣额度"


def test_proactive_marker_survives_disabled_hints_or_missing_world(monkeypatch):
    plugin, _ = make_plugin(monkeypatch)
    run_attempt(plugin, EVENING)
    task_id = plugin._pending_trend["task_id"]
    plugin.config.voice.inject_hints = False
    result = asyncio.run(plugin.inject_replyer_trend(
        session_id="stream-1", reply_message_id="", reply_tool_args={"keep": 1}))
    assert result["modified_kwargs"]["reply_tool_args"] == {
        "keep": 1, plugin_mod._PROACTIVE_REPLY_FLAG: task_id}

    plugin.world = None
    result = asyncio.run(plugin.inject_replyer_trend(
        session_id="stream-1", reply_message_id="", reply_tool_args={"keep": 2}))
    assert result["modified_kwargs"]["reply_tool_args"] == {
        "keep": 2, plugin_mod._PROACTIVE_REPLY_FLAG: task_id}


def test_confirmed_proactive_social_reply_counts_and_closes_its_wish_once(monkeypatch):
    plugin, _ = make_plugin(monkeypatch)
    st = plugin.world.state
    st.needs.mood = 0.3
    rows = intent.ensure_wishes(st, EVENING.date(), random.Random(1))
    assert len(rows) == 1 and rows[0]["tag"] == "social" and rows[0]["status"] == "todo"

    asyncio.run(plugin._maybe_speak(EVENING, []))
    assert len(plugin.triggers) == 1 and plugin.triggers[0]["intent"] == "wish"
    pending = plugin._pending_trend
    assert pending["kind"] == "wish" and intent.said_today(st, EVENING.date()) == 0
    assert intent.wishes(st)[0]["status"] == "todo"

    args = {"target_stream_id": "stream-1"}
    result = asyncio.run(plugin.inject_replyer_trend(
        session_id="stream-1", reply_message_id="", reply_tool_args=args))
    reply = "刚才一个人待了一会儿，突然有点想跟你说说话。"
    asyncio.run(plugin.record_after_reply(
        session_id="stream-1", reply_message_id="", response=reply,
        reply_tool_args=result["modified_kwargs"]["reply_tool_args"]))
    assert intent.said_today(st, EVENING.date()) == 0
    assert intent.wishes(st)[0]["status"] == "todo", "只生成回复还不算说过"

    asyncio.run(plugin.record_confirmed_proactive_reply(
        session_id="stream-1", reply_message_id="", response=reply))
    done = intent.wishes(st)
    assert len(done) == 1 and done[0]["status"] == "done" and done[0]["note"] == "说过了"
    assert intent.said_today(st, EVENING.date()) == 1 and plugin._said_today == 1
    assert not [imp for imp in share_mod.candidates(st, [], threshold=0.5)
                if imp.kind == "wish"]

    asyncio.run(plugin.record_confirmed_proactive_reply(
        session_id="stream-1", reply_message_id="", response=reply))
    assert intent.said_today(st, EVENING.date()) == 1
    assert len(intent.wishes(st)) == 1 and intent.wishes(st)[0]["status"] == "done"


def test_direct_fallback_social_send_closes_wish_only_after_send(monkeypatch):
    plugin, _ = make_plugin(monkeypatch)
    st = plugin.world.state
    st.needs.mood = 0.3
    assert intent.ensure_wishes(st, EVENING.date(), random.Random(1))[0]["status"] == "todo"

    async def down(**kwargs):
        raise RuntimeError("proactive channel down")

    plugin.ctx.maisaka.proactive.trigger = down
    asyncio.run(plugin._maybe_speak(EVENING, []))
    assert len(plugin.sent) == 1 and intent.said_today(st, EVENING.date()) == 1
    done = intent.wishes(st)
    assert done[0]["status"] == "done" and done[0]["note"] == "说过了"


def test_ordinary_user_reply_and_other_stream_never_count_or_clear_pending(monkeypatch):
    plugin, _ = make_plugin(monkeypatch)
    fact = "刚解出一道很难的数学题，心里一下子松快了"
    run_attempt(plugin, EVENING, fact)
    pending = plugin._pending_trend
    task_id = pending["task_id"]

    user_result = asyncio.run(plugin.inject_replyer_trend(
        session_id="stream-1", reply_message_id="user-msg-1", reply_tool_args={"keep": 3}))
    if user_result is not None:
        assert plugin_mod._PROACTIVE_REPLY_FLAG not in user_result["modified_kwargs"]["reply_tool_args"]
    other_result = asyncio.run(plugin.inject_replyer_trend(
        session_id="stream-2", reply_message_id="", reply_tool_args={"keep": 4}))
    if other_result is not None:
        assert plugin_mod._PROACTIVE_REPLY_FLAG not in other_result["modified_kwargs"]["reply_tool_args"]

    # 即使普通回复带了同名参数，或者主动任务标记串到了别的流，也不能记账。
    asyncio.run(plugin.record_after_reply(
        session_id="stream-1", reply_message_id="user-msg-1", response=fact,
        reply_tool_args={plugin_mod._PROACTIVE_REPLY_FLAG: task_id}))
    asyncio.run(plugin.record_after_reply(
        session_id="stream-2", reply_message_id="", response=fact,
        reply_tool_args={plugin_mod._PROACTIVE_REPLY_FLAG: task_id}))
    asyncio.run(plugin.record_confirmed_proactive_reply(
        session_id="stream-1", reply_message_id="user-msg-1", response=fact))
    asyncio.run(plugin.record_confirmed_proactive_reply(
        session_id="stream-2", reply_message_id="", response=fact))
    assert plugin._pending_trend is pending and "ready_at" not in pending
    assert plugin._said_today == 0
    assert intent.said_today(plugin.world.state, EVENING.date()) == 0


def test_empty_mismatched_or_expired_confirmation_never_counts(monkeypatch):
    plugin, box = make_plugin(monkeypatch)
    run_attempt(plugin, EVENING)
    pending = plugin._pending_trend
    task_id = pending["task_id"]

    asyncio.run(plugin.record_after_reply(
        session_id="stream-1", reply_message_id="", response="x",
        reply_tool_args={plugin_mod._PROACTIVE_REPLY_FLAG: "proactive:other:1"}))
    assert plugin._pending_trend is pending and "ready_at" not in pending

    asyncio.run(plugin.record_after_reply(
        session_id="stream-1", reply_message_id="", response="   ",
        reply_tool_args={plugin_mod._PROACTIVE_REPLY_FLAG: task_id}))
    assert "ready_at" not in pending, "空回复不能进入待确认状态"
    asyncio.run(plugin.record_confirmed_proactive_reply(
        session_id="stream-1", reply_message_id="", response="没有经过回复生成确认"))
    assert plugin._pending_trend is pending and plugin._said_today == 0

    box["now"] = EVENING + timedelta(minutes=5)
    asyncio.run(plugin.record_after_reply(
        session_id="stream-1", reply_message_id="", response="好，我去把题收个尾。",
        reply_tool_args={plugin_mod._PROACTIVE_REPLY_FLAG: task_id}))
    assert pending.get("ready_at") and plugin._said_today == 0
    asyncio.run(plugin.record_confirmed_proactive_reply(
        session_id="stream-2", reply_message_id="", response="好，我去把题收个尾。"))
    assert plugin._pending_trend is pending and plugin._said_today == 0

    box["now"] = EVENING + timedelta(minutes=11)
    asyncio.run(plugin.record_confirmed_proactive_reply(
        session_id="stream-1", reply_message_id="", response="好，我去把题收个尾。"))
    assert plugin._pending_trend is None and plugin._said_today == 0

    plugin2, box2 = make_plugin(monkeypatch)
    run_attempt(plugin2, EVENING)
    old = plugin2._pending_trend
    box2["now"] = EVENING + timedelta(minutes=11)
    asyncio.run(plugin2.record_after_reply(
        session_id="stream-1", reply_message_id="", response="超时的回复",
        reply_tool_args={plugin_mod._PROACTIVE_REPLY_FLAG: old["task_id"]}))
    assert plugin2._pending_trend is None and plugin2._said_today == 0


def test_trigger_response_route_metadata_and_rejected_fallback(monkeypatch):
    plugin, _ = make_plugin(monkeypatch)

    async def queued_elsewhere(**kwargs):
        plugin.triggers.append(kwargs)
        return {"success": True, "queued": True, "stream_id": "session-custom",
                "task_id": "proactive:maibot-student-life:42"}

    plugin.ctx.maisaka.proactive.trigger = queued_elsewhere
    run_attempt(plugin, EVENING)
    assert plugin.sent == [] and plugin._said_today == 0
    assert plugin._pending_trend["stream"] == "session-custom"
    assert plugin._pending_trend["task_id"] == "proactive:maibot-student-life:42"
    original = asyncio.run(plugin.inject_replyer_trend(
        session_id="stream-1", reply_message_id="", reply_tool_args={"keep": 1}))
    if original is not None:
        assert plugin_mod._PROACTIVE_REPLY_FLAG not in original["modified_kwargs"]["reply_tool_args"]
    routed = asyncio.run(plugin.inject_replyer_trend(
        session_id="session-custom", reply_message_id="", reply_tool_args={"keep": 1}))
    assert routed["modified_kwargs"]["reply_tool_args"][plugin_mod._PROACTIVE_REPLY_FLAG] == "proactive:maibot-student-life:42"

    plugin2, _ = make_plugin(monkeypatch)

    async def not_queued(**kwargs):
        plugin2.triggers.append(kwargs)
        return {"success": True, "queued": False}

    plugin2.ctx.maisaka.proactive.trigger = not_queued
    fact = "刚解出一道很难的数学题，心里一下子松快了"
    run_attempt(plugin2, EVENING, fact)
    assert plugin2.sent == [(fact, "stream-1")]
    assert intent.said_today(plugin2.world.state, EVENING.date()) == 1
    assert plugin2._pending_trend is None

    plugin3, _ = make_plugin(monkeypatch)

    async def failed(**kwargs):
        plugin3.triggers.append(kwargs)
        return {"success": False, "error": "not allowed"}

    plugin3.ctx.maisaka.proactive.trigger = failed
    run_attempt(plugin3, EVENING, fact)
    assert plugin3.sent == [(fact, "stream-1")]
    assert intent.said_today(plugin3.world.state, EVENING.date()) == 1
    assert plugin3._pending_trend is None

    plugin4, _ = make_plugin(monkeypatch)

    async def legacy_none(**kwargs):
        plugin4.triggers.append(kwargs)
        return None

    plugin4.ctx.maisaka.proactive.trigger = legacy_none
    run_attempt(plugin4, EVENING, fact)
    assert plugin4._pending_trend["stream"] == "stream-1"
    assert plugin4._pending_trend["task_id"] == ""
    result = asyncio.run(plugin4.inject_replyer_trend(
        session_id="stream-1", reply_message_id="", reply_tool_args={"keep": 5}))
    assert result["modified_kwargs"]["reply_tool_args"][plugin_mod._PROACTIVE_REPLY_FLAG] == "stream-1"


def test_failed_trigger_falls_back_to_real_send_and_counts_once(monkeypatch):
    plugin, _ = make_plugin(monkeypatch)

    async def down(**kwargs):
        raise RuntimeError("proactive channel down")

    plugin.ctx.maisaka.proactive.trigger = down
    fact = "刚解出一道很难的数学题，心里一下子松快了"
    run_attempt(plugin, EVENING, fact)
    assert plugin.sent == [(fact, "stream-1")]
    assert intent.said_today(plugin.world.state, EVENING.date()) == 1
    assert plugin._pending_trend is None
    run_attempt(plugin, EVENING + timedelta(minutes=1), fact)
    assert len(plugin.sent) == 1


def test_declined_polish_does_not_count_or_retry_within_gap(monkeypatch):
    plugin, _ = make_plugin(monkeypatch, planner_trigger=False)
    plugin.config.llm = SimpleNamespace(enabled=True, task_for=lambda _: "polish")
    calls = []

    async def decline(prompt, task_name="polish"):
        calls.append(task_name)
        return '{"send": false, "text": ""}'

    plugin._llm_generate = decline
    run_attempt(plugin, EVENING)
    run_attempt(plugin, EVENING + timedelta(minutes=1))
    assert len(calls) == 1 and plugin.sent == []
    assert intent.said_today(plugin.world.state, EVENING.date()) == 0
    assert plugin._pending_trend is None


def test_actual_sends_never_exceed_daily_limit_even_with_always_pass_random(monkeypatch):
    plugin, _ = make_plugin(monkeypatch, planner_trigger=False)
    for index in range(8):
        run_attempt(plugin, EVENING + timedelta(minutes=46 * index))
    assert len(plugin.sent) == 6
    assert intent.said_today(plugin.world.state, EVENING.date()) == 6


# ---------------------------------------------------------------- 真实入站观察


def _message(*, sender="2710555725", stream="stream-1", text="今晚的秘密原话"):
    return {"session_id": stream, "chat_type": "private",
            "message_info": {"group_info": None, "user_info": {"user_id": sender}},
            "raw_message": text, "text": text}


def test_observer_only_learns_target_private_user_messages(monkeypatch):
    plugin, box = make_plugin(monkeypatch, now=datetime(2026, 12, 14, 21, 10))
    box["now"] = datetime(2026, 12, 14, 21, 10)
    asyncio.run(plugin.record_user_activity(message=_message()))
    activity_state = plugin.world.state.evolution[activity.STORE_KEY]
    assert activity_state["days"]["2026-12-14"]["hours"][21] == 1
    assert "今晚的秘密原话" not in json.dumps(activity_state, ensure_ascii=False)

    invalid = [
        _message(sender="999999"),
        {**_message(), "chat_type": "group"},
        {**_message(), "message_info": {"group_info": {"group_id": "g-1"}, "user_info": {"user_id": "2710555725"}}},
        {**_message(), "is_notify": True},
        _message(sender=""),
        _message(stream="other-private"),
    ]
    for msg in invalid:
        asyncio.run(plugin.record_user_activity(message=msg))
    assert sum(row["count"] for row in activity_state["days"].values()) == 1

    plugin.config.voice.adaptive_rhythm = False
    asyncio.run(plugin.record_user_activity(message=_message()))
    assert sum(row["count"] for row in activity_state["days"].values()) == 1


def test_observer_auto_mode_uses_only_resolved_private_stream(monkeypatch):
    plugin, _ = make_plugin(monkeypatch, target_qq="", now=datetime(2026, 12, 14, 20, 0))

    async def allowed():
        return ["stream-1"]

    plugin._hint_streams = allowed
    asyncio.run(plugin.record_user_activity(message=_message()))
    asyncio.run(plugin.record_user_activity(message=_message(stream="other-stream")))
    rows = plugin.world.state.evolution[activity.STORE_KEY]["days"]
    assert sum(row["count"] for row in rows.values()) == 1


def test_observer_persists_immediately_then_throttles_saves(monkeypatch, tmp_path):
    plugin, box = make_plugin(monkeypatch, now=datetime(2026, 12, 14, 21, 0))
    plugin.world.state.meta.created_at = box["now"].isoformat()
    plugin.world.state.meta.last_tick = box["now"].isoformat()
    plugin._data_dir = tmp_path
    asyncio.run(plugin.record_user_activity(message=_message()))
    saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert saved["evolution"][activity.STORE_KEY]["days"]["2026-12-14"]["count"] == 1

    plugin._save = lambda: (_ for _ in ()).throw(AssertionError("五分钟内不应重复整档写入"))
    box["now"] = box["now"] + timedelta(minutes=1)
    asyncio.run(plugin.record_user_activity(message=_message()))
    counts = activity.observed_counts(plugin.world.state, box["now"])
    assert sum(counts) == 2


def test_config_exposes_enabled_switch_with_bounded_limit():
    from config import (CONFIG_VERSION, WorldSection, VoiceSection, LLMSection,
                        difficulty_token, term_token)
    assert CONFIG_VERSION == "1.7.1"
    # 选择字段值即下拉框显示文字：默认值必须是中文，旧英文值不能回来
    assert WorldSection.difficulty == "普通"
    assert WorldSection.stage == "自动"
    assert WorldSection.term == "上学期"
    assert LLMSection.narrative_task == "规划器（planner）"
    assert LLMSection.polish_task == "工具（utils）"
    assert difficulty_token("困难") == "hard" and difficulty_token("easy") == "easy"
    assert term_token("下学期") == 2
    assert getattr(VoiceSection, "adaptive_rhythm") is True
    assert getattr(VoiceSection, "daily_limit") == 6
