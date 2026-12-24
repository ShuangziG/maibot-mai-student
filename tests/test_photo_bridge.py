# -*- coding: utf-8 -*-
"""生活随拍与绘图桥：holiday 画面池、原键 recover（绝不重提）、恢复账本与跨天保留。"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import sys
import time
import types
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from interfaces import drawing_bridge  # noqa: E402


def _install_sdk_stubs() -> None:
    """补齐式打桩：别的测试已建过不含 API/Field 的桩时也能安全 import plugin。"""
    sdk = sys.modules.get("maibot_sdk")
    if sdk is None:
        sdk = types.ModuleType("maibot_sdk")
        sys.modules["maibot_sdk"] = sdk

    class PluginConfigBase:
        pass

    class MaiBotPlugin:
        def __init__(self) -> None:
            self.config = None
            self.ctx = None

    if not hasattr(sdk, "PluginConfigBase"):
        sdk.PluginConfigBase = PluginConfigBase
    if not hasattr(sdk, "MaiBotPlugin"):
        sdk.MaiBotPlugin = MaiBotPlugin
    if not hasattr(sdk, "Field"):
        sdk.Field = lambda *a, **kw: kw.get("default")
    if not hasattr(sdk, "HookHandler"):
        sdk.HookHandler = lambda *a, **kw: (lambda fn: fn)
    if not hasattr(sdk, "API"):
        sdk.API = lambda *a, **kw: (lambda fn: fn)

    sdk_types = sys.modules.get("maibot_sdk.types")
    if sdk_types is None:
        sdk_types = types.ModuleType("maibot_sdk.types")
        sdk.types = sdk_types
        sys.modules["maibot_sdk.types"] = sdk_types
    if not hasattr(sdk_types, "ErrorPolicy"):
        sdk_types.ErrorPolicy = type("ErrorPolicy", (), {"SKIP": "skip"})
    if not hasattr(sdk_types, "HookMode"):
        sdk_types.HookMode = type("HookMode", (), {"BLOCKING": "blocking", "OBSERVE": "observe"})
    if not hasattr(sdk_types, "HookOrder"):
        sdk_types.HookOrder = type("HookOrder", (), {"LATE": "late"})


def _load_plugin_module():
    _install_sdk_stubs()
    package_name = "maibot_student_life_photo_test_pkg"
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


# ---------------------------------------------------------------- 画面与挑事件

def test_pick_photo_event_explicit_holiday_scene_and_feast():
    ev = SimpleNamespace(
        text="年夜饭摆满了一桌，热汤冒着白气",
        at="2027-02-05T19:00:00",
        meta={"cny_feast": True, "photo_scene": "holiday"},  # 注意：吃饭事件没有 free_time
    )
    picked = drawing_bridge.pick_photo_event([ev])
    assert picked is not None
    assert picked[0] == "holiday"

    # holiday 画面池确实含年夜饭、春联、雪景等具体物
    pool_text = "".join(drawing_bridge._SCENES["holiday"])
    for word in ("年夜饭", "春联", "雪"):
        assert word in pool_text

    prompt, is_selfie = drawing_bridge.build_prompt("holiday", picked[1], 0.99, 0.3)
    assert is_selfie is False
    assert "年夜饭" in prompt or "春联" in prompt or "雪" in prompt or "年货" in prompt or "春晚" in prompt or "红包" in prompt


# ---------------------------------------------------------------- recover_photo 原键语义

class _FakeDrawingClient:
    next_result = None
    last_recover = None
    submit_called = False

    def __init__(self, api, rpc_timeout=8.0):
        self.api = api

    async def recover(self, request_id, *, wait_seconds=120.0, read_images=True):
        type(self).last_recover = (request_id, wait_seconds, read_images)
        return type(self).next_result

    async def submit(self, *args, **kwargs):
        type(self).submit_called = True
        raise AssertionError("recover 绝不许重新提交 prompt")


def test_recover_photo_never_resubmits_and_classifies(monkeypatch):
    monkeypatch.setattr(drawing_bridge, "DrawingClient", _FakeDrawingClient)
    ctx = SimpleNamespace(api=object())
    _FakeDrawingClient.submit_called = False

    # 1) 已完成：找到任务、到终态
    _FakeDrawingClient.next_result = SimpleNamespace(task_id="t-1", status="completed", error=None)
    out = asyncio.run(drawing_bridge.recover_photo(ctx, request_id="req-abc", wait_seconds=10.0))
    assert out["found"] and out["done"] and not out["retryable"]
    assert out["task_id"] == "t-1" and out["request_id"] == "req-abc"
    assert _FakeDrawingClient.last_recover[0] == "req-abc"

    # 2) 仍在生成（查询超时但任务还在跑）：可稍后继续按原键查
    _FakeDrawingClient.next_result = SimpleNamespace(task_id="t-2", status="running", error=None)
    out2 = asyncio.run(drawing_bridge.recover_photo(ctx, request_id="req-abc", wait_seconds=5.0))
    assert out2["found"] and not out2["done"] and out2["retryable"]

    # 3) 服务端查不到（REQUEST_NOT_FOUND）：done=False，允许有限次再查，但不重画
    err = drawing_bridge.DrawingError({"code": "REQUEST_NOT_FOUND", "message": "no such request"})
    _FakeDrawingClient.next_result = SimpleNamespace(task_id=None, status="submission_unknown", error=err)
    out3 = asyncio.run(drawing_bridge.recover_photo(ctx, request_id="req-abc"))
    assert not out3["found"] and not out3["done"] and out3["retryable"]
    assert out3["error_code"] == "REQUEST_NOT_FOUND"
    assert _FakeDrawingClient.submit_called is False


# ---------------------------------------------------------------- 插件账本与恢复任务

def _bare_photo_plugin(monkeypatch):
    mod = _load_plugin_module()
    p = object.__new__(mod.MaiStudentPlugin)
    st = SimpleNamespace(evolution={}, needs=SimpleNamespace(money=100.0))
    p.world = SimpleNamespace(state=st)
    p.ctx = SimpleNamespace(api=object())
    p._photo_recovering = set()
    p._tasks = []
    p._photo_last_at = 0.0
    p._photo_probe_done = True
    p._photo_probe_ok = True
    p.config = SimpleNamespace(photo=SimpleNamespace(
        enabled=True, daily_limit=2, min_gap_minutes=90,
        use_self_reference=True, selfie_chance=30,
    ))
    monkeypatch.setattr(p, "_save", lambda: None)
    return mod, p


def test_photo_submit_unknown_then_recover_counts_once(monkeypatch):
    mod, p = _bare_photo_plugin(monkeypatch)
    now = datetime(2027, 2, 6, 10, 0, 0)

    async def fake_submit(ctx, **kw):
        return {"ok": False, "status": "submission_unknown", "task_id": "",
                "request_id": kw["request_id"], "error": "rpc timeout"}

    async def fake_recover(ctx, *, request_id, wait_seconds=30.0):
        assert request_id == "rid-1"
        return {"found": True, "done": True, "retryable": False, "status": "completed",
                "task_id": "task-99", "request_id": request_id, "error_code": "", "error": ""}

    monkeypatch.setattr(mod.drawing_bridge, "submit_photo", fake_submit)
    monkeypatch.setattr(mod.drawing_bridge, "recover_photo", fake_recover)

    ledger = p._photo_ledger()
    ledger["date"] = now.date().isoformat()
    ledger["count"] = 0
    row = {"request_id": "rid-1", "at": now.isoformat(), "kind": "holiday",
           "selfie": False, "status": "submitting", "counted": False}
    ledger["recent"] = [row]

    asyncio.run(p._photo_submit(prompt="年夜饭", stream_id="s1", request_id="rid-1",
                                selfie=False, row=row))
    assert row["status"] == "submission_unknown"
    assert row["recover_attempts"] == 0
    assert ledger["count"] == 0

    # 到点后调度恢复：再起新任务不影响；任务跑完后原键找回并只记一次数
    async def run_scheduled():
        row["next_recover_at"] = time.time() - 1
        spawned = p._schedule_photo_recovers()
        assert spawned == 1
        assert p._schedule_photo_recovers() == 0  # 同一 rid 正在恢复中，不重复并发
        assert row["recover_attempts"] == 1
        tasks = list(p._tasks)
        p._tasks.clear()
        await asyncio.gather(*tasks)

    asyncio.run(run_scheduled())
    assert row["status"] == "completed"
    assert row["task_id"] == "task-99"
    assert row.get("counted") is True
    assert ledger["count"] == 1

    # 幂等：再跑一遍 recover task 不会重复扣每日名额
    asyncio.run(p._photo_recover_task(row=row, request_id="rid-1"))
    assert ledger["count"] == 1


def test_photo_ledger_recent_survives_day_rollover(monkeypatch):
    mod, p = _bare_photo_plugin(monkeypatch)
    ledger = p._photo_ledger()
    ledger["date"] = "2027-02-05"
    ledger["count"] = 2
    old_row = {"request_id": "rid-old", "at": "2027-02-05T20:00:00",
               "status": "submission_unknown", "next_recover_at": time.time() + 9999}
    ledger["recent"] = [old_row]

    # 新一天：挑不到新事件直接 return，但跨天清账不能把旧 recent 一起抹掉
    monkeypatch.setattr(mod.drawing_bridge, "pick_photo_event", lambda evs: None)
    asyncio.run(p._maybe_send_photo(datetime(2027, 2, 6, 9, 0, 0), []))
    assert ledger["date"] == "2027-02-06"
    assert ledger["count"] == 0
    assert ledger["recent"] == [old_row]


def test_photo_recover_gives_up_after_bounded_attempts(monkeypatch):
    mod, p = _bare_photo_plugin(monkeypatch)
    async def never_found(ctx, *, request_id, wait_seconds=30.0):
        return {"found": False, "done": False, "retryable": True, "status": "submission_unknown",
                "task_id": "", "request_id": request_id, "error_code": "REQUEST_NOT_FOUND", "error": ""}
    monkeypatch.setattr(mod.drawing_bridge, "recover_photo", never_found)

    row = {"request_id": "rid-x", "at": "2027-02-06T10:00:00", "status": "submission_unknown",
           "recover_attempts": 5, "recover_until": time.time() + 1000}
    p._photo_ledger()["recent"] = [row]
    assert p._schedule_photo_recovers(max_attempts=5) == 0
    assert row["recover_exhausted"] is True
