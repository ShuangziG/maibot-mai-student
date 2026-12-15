# -*- coding: utf-8 -*-
"""Hook 返回值契约：宿主只读取 action 与 modified_kwargs。"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _install_sdk_stubs() -> None:
    """本机没有宿主 SDK 时，只装导入插件所需的最小桩。"""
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

    def HookHandler(*args, **kwargs):
        return lambda fn: fn

    def API(*args, **kwargs):
        return lambda fn: fn

    sdk.Field = Field
    sdk.PluginConfigBase = PluginConfigBase
    sdk.MaiBotPlugin = MaiBotPlugin
    sdk.HookHandler = HookHandler
    sdk.API = API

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
    package_name = "maibot_student_life_contract_test"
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


def _make_plugin():
    plugin = object.__new__(plugin_mod.MaiStudentPlugin)
    plugin.config = SimpleNamespace(
        voice=SimpleNamespace(inject_hints=True, hint_interval_minutes=1),
    )
    plugin.world = object()

    async def _hint_streams():
        return ["s-1"]

    plugin._hint_streams = _hint_streams
    plugin._hint_throttled = lambda stream_id: False
    plugin._trend_snapshot = lambda: (
        {"slot_name": "数学课", "kind": "class", "subject": "数学"},
        {},
        [],
    )
    return plugin


def test_planner_hook_returns_modified_kwargs_envelope():
    plugin = _make_plugin()
    items = [{"item_type": "SystemMessageItem", "meta": {},
              "parts": [{"type": "text", "text": "系统"}]}]
    result = asyncio.run(plugin.inject_planner_trend(session_id="s-1", items=items))

    assert result is not None
    assert set(result) == {"action", "modified_kwargs"}
    assert result["action"] == "continue"
    payload = result["modified_kwargs"]
    assert payload["items"][-1]["parts"][-1]["text"].find("她此刻") >= 0


def test_replyer_hook_returns_modified_kwargs_envelope():
    plugin = _make_plugin()
    result = asyncio.run(plugin.inject_replyer_trend(
        session_id="s-1", extra_prompt="旧的",
    ))

    assert result is not None
    assert set(result) == {"action", "modified_kwargs"}
    assert result["action"] == "continue"
    payload = result["modified_kwargs"]
    assert "旧的" in payload["extra_prompt"]
    assert "她此刻" in payload["extra_prompt"]


def test_planner_and_replyer_throttle_are_independent():
    plugin = _make_plugin()
    plugin._hint_last = {}
    plugin._hint_throttled = plugin_mod.MaiStudentPlugin._hint_throttled.__get__(plugin)

    items = [{"item_type": "SystemMessageItem", "meta": {},
              "parts": [{"type": "text", "text": "系统"}]}]
    planner = asyncio.run(plugin.inject_planner_trend(session_id="s-1", items=items))
    replyer = asyncio.run(plugin.inject_replyer_trend(session_id="s-1", extra_prompt="旧的"))

    assert planner is not None and "modified_kwargs" in planner
    assert replyer is not None and "modified_kwargs" in replyer
    assert "planner:s-1" in plugin._hint_last
    assert "replyer:s-1" in plugin._hint_last


def test_real_instance_hint_streams_is_not_shadowed_by_cache():
    """回归：__init__ 的缓存属性不能与 _hint_streams() 方法同名。"""
    plugin = plugin_mod.MaiStudentPlugin()
    assert callable(plugin._hint_streams)
    assert "_hint_streams" not in plugin.__dict__
    plugin.config = SimpleNamespace(
        voice=SimpleNamespace(inject_hints=True, hint_interval_minutes=1),
    )
    plugin.world = object()

    async def _speech_targets():
        return ["s-1"]

    plugin._speech_targets = _speech_targets
    plugin._trend_snapshot = lambda: (
        {"slot_name": "数学课", "kind": "class", "subject": "数学"},
        {},
        [],
    )
    items = [{"item_type": "SystemMessageItem", "meta": {},
              "parts": [{"type": "text", "text": "系统"}]}]
    result = asyncio.run(plugin.inject_planner_trend(session_id="s-1", items=items))

    assert result is not None
    assert result["action"] == "continue"
    assert result["modified_kwargs"]["items"][-1]["parts"][-1]["text"].find("她此刻") >= 0
    assert plugin._hint_streams_cache == ["s-1"]
