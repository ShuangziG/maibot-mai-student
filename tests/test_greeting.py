# -*- coding: utf-8 -*-
"""早晚安问候：时间窗、账本去重、门槛与 planner / LLM / 短句兜底链路。"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import intent  # noqa: E402
from core.models import WorldState  # noqa: E402
from voice import greeting  # noqa: E402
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
    package_name = "maibot_student_life_greeting_test"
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

DAY = datetime(2026, 12, 28, 6, 55)  # 周一 06:55，上学日起床后不久


def _timeline(wake_hm="06:50", kind="rest", slot_name="起床洗漱", slot_id="wake"):
    return [
        {"id": "sleep", "name": "睡眠", "start": "00:00", "end": wake_hm, "kind": "sleep"},
        {"id": slot_id, "name": slot_name, "start": wake_hm, "end": "07:20", "kind": kind},
    ]


def _voice_cfg(**over):
    base = dict(daily_limit=6, start_hour=7, end_hour=22, min_gap_minutes=45,
                quiet_in_class=True, proactive_enabled=True, adaptive_rhythm=True,
                planner_trigger=True, share_threshold=0.55, auto_stream=True,
                target_qq="", greeting_enabled=True, greeting_window_minutes=45)
    base.update(over)
    return SimpleNamespace(**base)


# ---------------------------------------------------------------- 纯窗口与账本


def test_wake_minute_prefers_real_timeline_and_morning_window():
    bounds = {"bedtime": 1410, "wake": 0, "wake_jitter": 3}
    view = {"kind": "rest", "slot_name": "起床洗漱", "timeline": _timeline("06:53")}
    assert greeting.wake_minute(view, bounds) == 6 * 60 + 53
    assert greeting.morning_due(datetime(2026, 12, 28, 6, 53), view, bounds, 45)
    assert not greeting.morning_due(datetime(2026, 12, 28, 6, 52), view, bounds, 45)
    assert greeting.morning_due(datetime(2026, 12, 28, 7, 37), view, bounds, 45)
    assert not greeting.morning_due(datetime(2026, 12, 28, 7, 38), view, bounds, 45)
    asleep = dict(view, kind="sleep")
    assert not greeting.morning_due(datetime(2026, 12, 28, 7, 0), asleep, bounds, 45)


def test_wake_minute_fallback_to_rhythm_and_jitter():
    assert greeting.wake_minute({"rhythm": {"wake": "08:20"}}, {}) == 8 * 60 + 20
    assert greeting.wake_minute({}, {"wake_jitter": 4}) == 6 * 60 + 54


def test_night_window_and_past_midnight_awake_until():
    bounds = {"bedtime": 23 * 60 + 30}
    view = {"kind": "free", "slot_name": "晚间自由"}
    assert greeting.night_due(datetime(2026, 12, 28, 22, 45), view, bounds, 45)
    assert not greeting.night_due(datetime(2026, 12, 28, 22, 44), view, bounds, 45)
    # 入睡时刻前 5 分钟内不再递（都快躺下了）
    assert not greeting.night_due(datetime(2026, 12, 28, 23, 25), view, bounds, 45)
    assert not greeting.night_due(datetime(2026, 12, 28, 23, 0), dict(view, kind="sleep"), bounds, 45)

    # 00:30 睡（1470 分钟）：跨零点的 00:10 只在仍在 awake_until 内时算数，且账本归同一晚
    late_bounds = {"bedtime": 1470, "awake_until": 30}
    t1 = datetime(2026, 12, 28, 23, 55)
    t2 = datetime(2026, 12, 29, 0, 10)
    t3 = datetime(2026, 12, 29, 0, 35)
    assert greeting.night_due(t1, view, late_bounds, 45)
    assert greeting.night_due(t2, view, late_bounds, 45)
    assert not greeting.night_due(t3, view, late_bounds, 45)

    st = WorldState()
    assert greeting.pick_kind(st, t1, view, late_bounds, 45) == greeting.NIGHT
    k1 = greeting.ledger_key(greeting.NIGHT, t1)
    greeting.mark_done(st, greeting.NIGHT, k1)
    assert greeting.ledger_key(greeting.NIGHT, t2) == k1
    assert greeting.pick_kind(st, t2, view, late_bounds, 45) == ""


# ---------------------------------------------------------------- gate 与兜底文案


def test_gate_ignore_hours_only_skips_clock_limits():
    st = WorldState()
    cfg = _voice_cfg(start_hour=7, end_hour=20)
    assert share_mod.gate(st, cfg, DAY, slot_kind="rest") is not None
    assert share_mod.gate(st, cfg, DAY, slot_kind="rest", ignore_hours=True) is None
    assert share_mod.gate(st, cfg, DAY, slot_kind="sleep", ignore_hours=True) is not None
    assert share_mod.gate(st, cfg, DAY, slot_kind="class", ignore_hours=True) is not None

    for i in range(6):
        intent.record_said(st, "说过的话%d" % i, "测试", DAY.isoformat(), DAY.date())
    st.evolution["intent"]["said"]["last_at"] = ""
    assert share_mod.gate(st, cfg, DAY, slot_kind="rest", ignore_hours=True) is not None


def test_share_prompt_fallback_and_short_accept_for_greeting():
    st = WorldState()
    m = share_mod.Impulse(kind="greeting", why="刚起床，想主动跟对方道个早安",
                          fact="早上刚起床，这会儿在起床洗漱", weight=0.9, ref_id="morning")
    n = share_mod.Impulse(kind="greeting", why="临睡前，想主动跟对方道声晚安",
                          fact="这会儿在看书，差不多准备睡了", weight=0.9, ref_id="night")
    assert share_mod.fallback(m) == "早安"
    assert share_mod.fallback(n) == "晚安"
    assert share_mod.accept("早安", m)
    assert share_mod.accept("早" * 45, m)
    assert not share_mod.accept("早" * 46, m)
    assert not share_mod.accept("早安", share_mod.Impulse(kind="event", why="", fact="x", weight=1))
    prompt = share_mod.build_prompt(m, st)
    assert "2 到 40 个字" in prompt

    async def fake_gen(prompt, task_name):
        return '{"send": true, "text": "早安"}'

    out = asyncio.run(share_mod.decide(m, st, fake_gen, enabled=True, task_name="utils"))
    assert out == "早安"


# ---------------------------------------------------------------- 插件集成


class FakeEngine:
    def __init__(self, now, kind="rest", slot_name="起床洗漱", bounds=None):
        self.kind = kind
        self.slot_name = slot_name
        self.bounds = bounds or {"bedtime": 1410, "wake": 0, "wake_jitter": 0, "awake_until": 0}

    def snapshot(self, now):
        return {
            "now": {"kind": self.kind, "slot_name": self.slot_name},
            "today": {"timeline": _timeline(kind=self.kind, slot_name=self.slot_name)},
        }

    def _bounds(self, day):
        return self.bounds


def _make_plugin(monkeypatch, now=DAY, kind="rest", slot_name="起床洗漱",
                 planner_trigger=True, llm_enabled=False, gen_reply='{"send": true, "text": "早安，刚醒"}'):
    plugin = plugin_mod.MaiStudentPlugin()
    st = WorldState()
    bounds = {"bedtime": 1410, "wake": 0, "wake_jitter": 0, "awake_until": 0}
    plugin.world = SimpleNamespace(state=st, engine=FakeEngine(now, kind, slot_name, bounds))
    plugin._data_dir = None
    plugin.config = SimpleNamespace(
        world=SimpleNamespace(enabled=True),
        voice=_voice_cfg(planner_trigger=planner_trigger),
        llm=SimpleNamespace(enabled=llm_enabled, task_for=lambda _: "utils"),
        engine=SimpleNamespace(tick_seconds=60),
    )
    plugin.triggers = []
    plugin.sent = []

    async def trigger(**kwargs):
        plugin.triggers.append(kwargs)
        return {"success": True, "queued": True, "stream_id": "stream-1", "task_id": "task-g1"}

    async def send_text(text, stream_id):
        plugin.sent.append((text, stream_id))

    async def fake_llm(prompt, task_name):
        return gen_reply

    plugin.ctx = SimpleNamespace(
        maisaka=SimpleNamespace(proactive=SimpleNamespace(trigger=trigger)),
        send=SimpleNamespace(text=send_text),
    )
    plugin._llm_generate = fake_llm
    monkeypatch.setattr(plugin, "_speech_targets", lambda: _async_targets())

    # 抽样函数返回极低值：问候不应被 adaptive_rhythm 抽掉
    monkeypatch.setattr(plugin_mod.random, "random", lambda: 0.9999999)
    return plugin


async def _async_targets():
    return ["stream-1"]


def test_morning_greeting_goes_to_planner_once_despite_start_hour_and_sampling(monkeypatch):
    plugin = _make_plugin(monkeypatch)
    assert asyncio.run(plugin._maybe_greet(DAY)) is True
    assert len(plugin.triggers) == 1
    trig = plugin.triggers[0]
    assert trig["intent"] == "greeting"
    assert "刚起床" in trig["reason"] and "早安" in trig["reason"]
    assert plugin.sent == []

    # 同一窗口下一拍不再重复递，普通主动发言本拍也不插进来
    assert asyncio.run(plugin._maybe_greet(DAY + timedelta(minutes=5))) is False
    assert len(plugin.triggers) == 1


def test_night_greeting_ignores_end_hour_but_respects_sleep_and_switch(monkeypatch):
    night = DAY.replace(hour=22, minute=50)  # bedtime 23:30，窗口 22:45..23:25
    plugin = _make_plugin(monkeypatch, now=night, kind="winddown", slot_name="睡前收拾")
    plugin.config.voice.end_hour = 20
    assert share_mod.gate(plugin.world.state, plugin.config.voice, night, slot_kind="winddown") is not None
    assert asyncio.run(plugin._maybe_greet(night)) is True
    assert len(plugin.triggers) == 1
    assert "准备睡" in plugin.triggers[0]["reason"]

    p_sleep = _make_plugin(monkeypatch, now=night, kind="sleep", slot_name="睡眠")
    assert asyncio.run(p_sleep._maybe_greet(night)) is False
    assert p_sleep.triggers == []

    p_off = _make_plugin(monkeypatch, now=night, kind="free")
    p_off.config.voice.greeting_enabled = False
    assert asyncio.run(p_off._maybe_greet(night)) is False
    assert p_off.triggers == []


def test_direct_fallback_uses_llm_then_short_line_and_counts_quota(monkeypatch):
    plugin = _make_plugin(monkeypatch, planner_trigger=False, llm_enabled=True)
    assert asyncio.run(plugin._maybe_greet(DAY)) is True
    assert plugin.sent == [("早安，刚醒", "stream-1")]
    assert intent.said_today(plugin.world.state, DAY.date()) == 1
    assert asyncio.run(plugin._maybe_greet(DAY + timedelta(minutes=3))) is False

    # LLM 关掉时退回极短兜底词「早安」，而不是固定长句
    plugin2 = _make_plugin(monkeypatch, planner_trigger=False, llm_enabled=False)
    assert asyncio.run(plugin2._maybe_greet(DAY)) is True
    assert plugin2.sent == [("早安", "stream-1")]
    assert intent.said_today(plugin2.world.state, DAY.date()) == 1


# ---------------------------------------------------------------- review 回归


def test_cross_midnight_bounds_with_real_engine_full_tail_window():
    """跨零点段必须用昨夜 bedtime 配今天 awake_until（真实 Engine._bounds）。"""
    from core.engine import Engine

    st = WorldState()
    st.career.stage = "senior"
    st.meta.difficulty = "hard"
    eng = Engine(st, seed=42, cfg=None)
    night_day = datetime(2027, 1, 2).date()  # 周六，预计入睡在次日 00:xx
    prev_b = eng._bounds(night_day)
    assert int(prev_b["bedtime"]) > 1440 + 15
    day_b = eng._bounds(night_day + timedelta(days=1))

    view_post = dict(eng.snapshot(datetime.combine(
        night_day + timedelta(days=1), datetime.min.time())).get("now") or {})
    if str(view_post.get("kind")) == "sleep":
        view_post["kind"] = "free"  # 只隔离作息时刻判定，不依赖当日槽位类型

    merged = greeting.night_bounds(day_b, prev_b, datetime(2027, 1, 3, 0, 5))
    bt = int(prev_b["bedtime"])
    end = max((bt - 45) + 1, bt - 5)
    awake_until = int(day_b.get("awake_until") or 0)
    last_min = min(end - 1440, awake_until) - 1
    assert last_min >= 5  # 凌晨段确实有一段可触发窗口，断言非空转
    assert merged["bedtime"] == prev_b["bedtime"]
    assert merged["awake_until"] == day_b["awake_until"]
    for m in range(0, last_min + 1):
        t = datetime(2027, 1, 3, 0, m)
        assert greeting.night_due(t, view_post, merged, 45), m


def test_plugin_night_greeting_past_midnight_uses_prev_day_bedtime(monkeypatch):
    prev_date = DAY.date() - timedelta(days=1)
    night_b = {"bedtime": 1472, "wake": 0, "wake_jitter": 0, "awake_until": 0}
    day_b = {"bedtime": 1432, "wake": 400, "wake_jitter": 0, "awake_until": 30}

    now = datetime.combine(DAY.date(), datetime.min.time()).replace(minute=10)
    plugin = _make_plugin(monkeypatch, now=now, kind="free", slot_name="夜间自由")
    plugin.world.engine._bounds = lambda d: night_b if d == prev_date else day_b
    assert asyncio.run(plugin._maybe_greet(now)) is True
    assert len(plugin.triggers) == 1
    assert plugin.triggers[0]["intent"] == "greeting"
    assert "晚安" in plugin.triggers[0]["reason"]
    assert greeting.done_for(plugin.world.state, greeting.NIGHT, prev_date.isoformat())


def test_direct_send_failure_keeps_ledger_but_model_refusal_marks(monkeypatch):
    plugin = _make_plugin(monkeypatch, planner_trigger=False, llm_enabled=True)

    async def failing_send(text, stream_id):
        raise RuntimeError("send failed")

    plugin.ctx.send.text = failing_send
    assert asyncio.run(plugin._maybe_greet(DAY)) is True
    assert greeting.done_for(plugin.world.state, greeting.MORNING, DAY.date().isoformat()) is False
    assert intent.said_today(plugin.world.state, DAY.date()) == 0
    # 失败后的冷却期内不会每分钟重试
    assert asyncio.run(plugin._maybe_greet(DAY + timedelta(minutes=1))) is False

    # 模型明确判断 send=false：写账本，不在窗口里反复追问模型
    p_refuse = _make_plugin(monkeypatch, planner_trigger=False, llm_enabled=True,
                            gen_reply='{"send": false, "text": ""}')
    assert asyncio.run(p_refuse._maybe_greet(DAY)) is True
    assert p_refuse.sent == []
    assert greeting.done_for(p_refuse.world.state, greeting.MORNING, DAY.date().isoformat()) is True
