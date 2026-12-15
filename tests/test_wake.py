# -*- coding: utf-8 -*-
"""私聊唤醒、睡眠分期情绪同步、身体桥降级的回归测试。"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import sys
import time
import types
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.models import WorldState  # noqa: E402
from core.world import SimWorld  # noqa: E402
from interfaces import life_state as ls  # noqa: E402
from interfaces import trend  # noqa: E402
from interfaces.body_bridge import BodyBridge  # noqa: E402


NIGHT = datetime(2026, 12, 15, 0, 30)   # 周一深夜，普通档作息处于睡眠中
TARGET_QQ = "0000000000"  # 脱敏后的测试夹具，不是真实 QQ 号
TARGET_STREAM = "stream-1"


def _install_sdk_stubs() -> None:
    if "maibot_sdk" in sys.modules:
        return
    sdk = types.ModuleType("maibot_sdk")

    class PluginConfigBase:
        pass

    class MaiBotPlugin:
        def __init__(self) -> None:
            self.config = None
            self.ctx = None

    def Field(*args, **kwargs):
        return kwargs.get("default")

    def decorator_factory(*args, **kwargs):
        return lambda fn: fn

    sdk.Field = Field
    sdk.PluginConfigBase = PluginConfigBase
    sdk.MaiBotPlugin = MaiBotPlugin
    sdk.HookHandler = decorator_factory
    sdk.API = decorator_factory
    sdk_types = types.ModuleType("maibot_sdk.types")

    class ErrorPolicy:
        SKIP = "skip"

    class HookMode:
        BLOCKING = "blocking"
        OBSERVE = "observe"

    class HookOrder:
        LATE = "late"

    sdk_types.ErrorPolicy = ErrorPolicy
    sdk_types.HookMode = HookMode
    sdk_types.HookOrder = HookOrder
    sdk.types = sdk_types
    sys.modules["maibot_sdk"] = sdk
    sys.modules["maibot_sdk.types"] = sdk_types


def _load_plugin_module():
    _install_sdk_stubs()
    package_name = "maibot_student_life_wake_test"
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


def make_state(seed=42, difficulty="normal", week_no=10):
    st = WorldState()
    st.meta.seed = seed
    st.meta.difficulty = difficulty
    st.meta.enabled = True
    st.meta.created_at = "2026-12-14T00:00:00"
    st.meta.last_tick = "2026-12-14T00:00:00"
    st.career.week_no = week_no
    st.career.grade = 2
    st.vitae.ensure_all()
    return st


class FakeBridge:
    def __init__(self, *, stage="deep", available=True, sensation_error=None):
        self.stage = stage
        self.available = available
        self.sensation_error = sensation_error
        self.wakes = []
        self.writes = []
        self.sensation_calls = 0

    async def sensation(self):
        self.sensation_calls += 1
        if self.sensation_error is not None:
            raise self.sensation_error
        return {"sleeping": True, "sleep_stage": self.stage}

    async def wake_by_message(self, *, hold_minutes=None):
        self.wakes.append(hold_minutes)
        return {"ok": True, "changed": True}

    async def write(self, actions):
        self.writes.append(list(actions))
        return [{"ok": True}]


def fix_now(monkeypatch):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NIGHT

    monkeypatch.setattr(plugin_mod, "datetime", FixedDateTime)


def make_plugin(monkeypatch, *, stage="deep", available=True, target_qq=TARGET_QQ,
                enabled=True, hold_minutes=10, sensation_error=None):
    fix_now(monkeypatch)
    world = SimWorld(make_state())
    plugin = plugin_mod.MaiStudentPlugin()
    plugin.world = world
    plugin.bridge = FakeBridge(stage=stage, available=available,
                               sensation_error=sensation_error)
    plugin.config = SimpleNamespace(
        voice=SimpleNamespace(target_qq=target_qq, inject_hints=True,
                              hint_interval_minutes=1),
        wake=SimpleNamespace(enabled=enabled, hold_minutes=hold_minutes),
    )
    plugin._hint_streams_cache = [TARGET_STREAM]
    plugin._hint_streams_cache_at = NIGHT.timestamp()
    plugin._hint_last = {}
    return plugin, world


def _message(*, session_id=TARGET_STREAM, group_info=None, **extra):
    msg = {"session_id": session_id, "chat_type": "private",
           "message_info": {"group_info": group_info}}
    msg.update(extra)
    return msg


def test_night_sleep_is_a_real_precondition():
    world = SimWorld(make_state())
    assert world.is_sleeping(NIGHT) is True
    view = world.snapshot(NIGHT)["now"]
    planner, replyer = trend.trend_texts(view, world.state.needs.to_dict(), [])
    assert "在睡觉" in planner and "在睡觉" in replyer


def test_target_private_message_wakes_and_planner_replyer_show_awake(monkeypatch):
    plugin, world = make_plugin(monkeypatch, stage="deep")
    asyncio.run(plugin.on_private_wake(message=_message()))

    assert world.wake_active(NIGHT) is True
    snap = world.snapshot(NIGHT)
    assert snap["now"]["kind"] == "rest"
    assert "吵醒" in snap["now"]["slot_name"]
    planner_text, replyer_text = trend.trend_texts(snap["now"], snap["needs"], [])
    assert "刚被私聊消息吵醒" in planner_text and "在睡觉" not in planner_text
    assert "刚被私聊消息吵醒" in replyer_text and "在睡觉" not in replyer_text
    assert plugin.bridge.wakes == [10.0]
    assert len(plugin.bridge.writes) == 1
    action = plugin.bridge.writes[0][0]
    assert action["op"] == "apply_emotion" and action["valence"] == -28.0

    items = [{"item_type": "SystemMessageItem", "meta": {},
              "parts": [{"type": "text", "text": "系统"}]}]
    planner_result = asyncio.run(plugin.inject_planner_trend(session_id=TARGET_STREAM, items=items))
    replyer_result = asyncio.run(plugin.inject_replyer_trend(
        session_id=TARGET_STREAM, extra_prompt="旧的"))
    assert planner_result is not None and replyer_result is not None
    assert "刚被私聊消息吵醒" in planner_result["modified_kwargs"]["items"][-1]["parts"][-1]["text"]
    assert "在睡觉" not in planner_result["modified_kwargs"]["items"][-1]["parts"][-1]["text"]
    assert "刚被私聊消息吵醒" in replyer_result["modified_kwargs"]["extra_prompt"]
    assert "在睡觉" not in replyer_result["modified_kwargs"]["extra_prompt"]


def test_light_deep_rem_produce_different_mood_stress_and_emotion(monkeypatch):
    results = {}
    for stage in ("light", "deep", "rem"):
        plugin, world = make_plugin(monkeypatch, stage=stage)
        before = world.state.needs.to_dict()
        asyncio.run(plugin.on_private_wake(message=_message()))
        after = world.state.needs.to_dict()
        action = plugin.bridge.writes[0][0]
        results[stage] = {
            "mood": after["mood"] - before["mood"],
            "stress": after["stress"] - before["stress"],
            "fatigue": after["fatigue"] - before["fatigue"],
            "focus": after["focus"] - before["focus"],
            "valence": action["valence"],
            "stress_delta": action["stress_delta"],
        }
    assert results["deep"]["mood"] < results["rem"]["mood"] < results["light"]["mood"]
    assert results["deep"]["stress"] > results["rem"]["stress"] > results["light"]["stress"]
    assert results["deep"]["valence"] < results["rem"]["valence"] < results["light"]["valence"]
    assert results["deep"]["stress_delta"] > results["rem"]["stress_delta"] > results["light"]["stress_delta"]
    assert results["rem"]["focus"] < results["light"]["focus"]


def test_group_other_private_empty_target_and_disabled_do_not_wake(monkeypatch):
    plugin, world = make_plugin(monkeypatch)
    asyncio.run(plugin.on_private_wake(message=_message(group_info={"group_id": "g-1"})))
    asyncio.run(plugin.on_private_wake(message=_message(session_id="stream-2")))
    asyncio.run(plugin.on_private_wake(message=_message(is_notify=True)))
    assert world.wake_active(NIGHT) is False and not plugin.bridge.wakes

    plugin.config.voice.target_qq = ""
    asyncio.run(plugin.on_private_wake(message=_message()))
    assert world.wake_active(NIGHT) is False and not plugin.bridge.wakes

    plugin.config.voice.target_qq = TARGET_QQ
    plugin.config.wake.enabled = False
    asyncio.run(plugin.on_private_wake(message=_message()))
    assert world.wake_active(NIGHT) is False and not plugin.bridge.wakes

    plugin.config.wake.enabled = True
    asyncio.run(plugin.on_private_wake(message=_message()))
    assert world.wake_active(NIGHT) is True


def test_wake_window_extends_and_expires_back_to_sleep():
    world = SimWorld(make_state())
    first = world.wake_for_message(NIGHT, stream_id=TARGET_STREAM, stage="deep", hold_minutes=10)
    assert first["status"] == "woke"
    again = world.wake_for_message(NIGHT + timedelta(minutes=5), stream_id=TARGET_STREAM,
                                   stage="deep", hold_minutes=10)
    assert again["status"] == "extended"
    assert world.wake_active(NIGHT + timedelta(minutes=11)) is True
    assert world.snapshot(NIGHT + timedelta(minutes=11))["now"]["kind"] == "rest"
    later = NIGHT + timedelta(minutes=16)
    assert world.wake_active(later) is False
    snap = world.snapshot(later)
    assert snap["now"]["kind"] == "sleep"
    assert "在睡觉" in trend.trend_texts(snap["now"], snap["needs"], [])[0]
    wake = world.wake_snapshot(later)
    ls_sleep = ls.build_life_state(world.state, later, None, wake=wake)
    assert ls_sleep["sleep_phase"] == "" and ls_sleep["current"]["kind"] == "sleep"


def test_life_state_reports_woken_during_window():
    world = SimWorld(make_state())
    world.wake_for_message(NIGHT, stream_id=TARGET_STREAM, stage="deep", hold_minutes=10)
    snap = ls.build_life_state(world.state, NIGHT, None, wake=world.wake_snapshot(NIGHT))
    assert snap["sleep_phase"] == "woken"
    assert snap["current"]["kind"] == "rest"
    assert "吵醒" in snap["current"]["summary"]
    assert snap["sleep_until"] == ""


def test_body_unavailable_still_wakes_and_injects_with_unknown_stage(monkeypatch):
    plugin, world = make_plugin(monkeypatch, available=False)
    before = world.state.needs.to_dict()
    asyncio.run(plugin.on_private_wake(message=_message()))
    after = world.state.needs.to_dict()
    assert world.wake_active(NIGHT) is True
    assert plugin.bridge.sensation_calls == 0 and plugin.bridge.wakes == []
    assert after["stress"] > before["stress"] and after["mood"] < before["mood"]
    snap = world.snapshot(NIGHT)
    planner_text, _ = trend.trend_texts(snap["now"], snap["needs"], [])
    assert "刚被私聊消息吵醒" in planner_text and "在睡觉" not in planner_text


def test_body_sensation_error_degrades_to_unknown_stage(monkeypatch):
    plugin, world = make_plugin(monkeypatch, sensation_error=RuntimeError("rpc down"))
    asyncio.run(plugin.on_private_wake(message=_message()))
    assert world.wake_active(NIGHT) is True
    assert plugin.bridge.wakes == [10.0]
    action = plugin.bridge.writes[0][0]
    assert action["valence"] == -5.0 and action["stress_delta"] == 1.0


def test_body_bridge_wake_by_message_calls_body_api():
    calls = []

    class Api:
        async def call(self, name, **kwargs):
            calls.append((name, kwargs))
            return {"ok": True, "changed": True}

    bridge = BodyBridge(SimpleNamespace(api=Api()))
    result = asyncio.run(bridge.wake_by_message(hold_minutes=10))
    assert result["ok"] is True
    assert calls == [("maibot-body-emulator.wake_by_message",
                      {"version": "1", "hold_minutes": 10.0})]


def test_normalize_stage_rejects_awake_and_accepts_sleep_payloads():
    from core import wake
    assert wake.normalize_stage({"sleeping": True, "sleep_stage": "deep"}) == "deep"
    assert wake.normalize_stage({"sleep": {"stage": "rem"}}) == "rem"
    assert wake.normalize_stage({"sleeping": False, "sleep_stage": "deep"}) == "unknown"
    assert wake.normalize_stage(None) == "unknown"
