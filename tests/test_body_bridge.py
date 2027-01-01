# -*- coding: utf-8 -*-
"""interfaces/body_bridge.py + interfaces/life_state.py 单测。

跑法（工作目录 = plugin/maibot-student-life）：

    python -B -m pytest tests/test_body_bridge.py -q

约定：
- 不装 pytest-asyncio（本机没有），异步用例一律用 asyncio.run 包一层，
  这样这条测试在裸 pytest 上也能跑。
- 全部用假 ctx.api：真身体不在跑，也不该在单测里跑。
- 断言写的是**口径**（为什么是这个数），不是实现细节。
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.models import WorldState  # noqa: E402
from core import clock, rhythm  # noqa: E402
from interfaces import body_bridge as bb  # noqa: E402
from interfaces import life_state as ls  # noqa: E402


# ---------------------------------------------------------------- 夹具

def run(coro):
    """跑一个协程。单测里不引 pytest-asyncio，一条路径跑到底。"""
    return asyncio.run(coro)


def sensation(**over):
    """一份完整的 body_sensation 回执（字段照 麦麦身体-对外API.md 第一节）。"""
    payload = {
        "ok": True, "version": 1, "sim_day": 3, "clock": "10:30", "sleeping": False,
        "energy": 62.0, "satiety": 78.0, "hydration": 64.0, "stress": 41.0,
        "pain": 6.0, "mood": -8.0, "euphoria": 12.0, "dysphoria": 9.0,
        "words": {"energy": "有点乏", "mood": "情绪平稳"},
        "raw": {"hunger": 22.0, "thirst": 36.0, "mood_tone": -8.0,
                "mood_valence": 15.0, "depression": 6.0, "health": 96.0},
        "ill": {"sick": False, "sickness": 0.0, "hospital": False, "critical": False},
        "period": {"on_period": False, "menarche_done": True, "phase": "luteal"},
        "text": "现在是上午。有点乏。", "brief": "乏 · 胃里还有东西",
    }
    payload.update(over)
    return payload


def state_receipt(**over):
    """老版本身体的 get_state 回执（没有 body_sensation 时走这条路）。"""
    payload = {
        "ok": True, "version": 1, "energy": 55.0, "hunger": 30.0, "thirst": 40.0,
        "stress": 30.0, "health": 80.0, "sleeping": False, "mood_valence": 20.0,
    }
    payload.update(over)
    return payload


class FakeApi:
    """假的 ctx.api：记录每一次调用，按接口名给回执。"""

    def __init__(self, *, apis=("body_sensation", "log_meal"), receipts=None,
                 list_error=None, call_error=None, strict=False) -> None:
        self.apis = tuple(apis)
        #: strict=True 时，只应答 apis 里声明过的接口，其余回空壳
        #: {ok:true}——这才是真实宿主的行为（不存在的 API 不会返回数据）
        self.strict = bool(strict)
        self.receipts = dict(receipts or {})
        self.list_error = list_error
        self.call_error = call_error
        self.list_calls = []
        self.calls = []

    async def list(self, plugin_id=None):
        self.list_calls.append(plugin_id)
        if self.list_error is not None:
            raise self.list_error
        return [{"name": name} for name in self.apis]

    async def call(self, name, **kwargs):
        short = name.split(".", 1)[1]
        self.calls.append((short, dict(kwargs)))
        if self.call_error is not None:
            raise self.call_error
        if self.strict and short not in self.apis and short not in self.receipts:
            return {"ok": True, "version": 1}
        if short in self.receipts:
            value = self.receipts[short]
            # 不复制：sensation() 的「原样返回」要靠对象同一性来证明
            return value(kwargs) if callable(value) else value
        if short == "body_sensation":
            return sensation()
        if short == "get_state":
            return state_receipt()
        if short == "apply_emotion":
            return {"ok": True, "version": 1, "applied": {"valence": 30.0},
                    "ignored": [], "request_id": kwargs.get("request_id", "")}
        if short == "log_exercise":
            return {"ok": True, "version": 1, "accepted": True, "refused": "",
                    "style": "cardio", "minutes": kwargs.get("minutes", 30.0),
                    "request_id": kwargs.get("request_id", "")}
        if short == "log_meal":
            return {"ok": True, "version": 1, "accepted": [{"label": "米饭"}],
                    "rejected": [], "totals": {}, "delta": {},
                    "request_id": kwargs.get("request_id", "")}
        if short == "log_drink":
            return {"ok": True, "version": 1, "accepted": ["水"], "unknown": [],
                    "volume_ml": 250.0, "request_id": kwargs.get("request_id", "")}
        return {"ok": True, "version": 1}

    def names(self):
        return [name for name, _ in self.calls]


class FakeCtx:
    def __init__(self, api) -> None:
        self.api = api


def make_bridge(*, apis=("body_sensation", "log_meal"), receipts=None,
                list_error=None, call_error=None, timeout=0.5):
    api = FakeApi(apis=apis, receipts=receipts, list_error=list_error,
                  call_error=call_error)
    return bb.BodyBridge(FakeCtx(api), timeout=timeout), api


# ---------------------------------------------------------------- 探测

def test_probe_failure_degrades_to_null_bridge():
    """api.list 抛异常 -> NullBridge，且三个成员都安全。"""
    api = FakeApi(list_error=RuntimeError("插件系统没起来"))
    bridge = run(bb.open_bridge(FakeCtx(api)))
    assert isinstance(bridge, bb.NullBridge)
    assert bridge.available is False
    assert run(bridge.read()) is None
    assert run(bridge.sensation()) is None
    assert run(bridge.write([{"op": "log_meal", "items": ["米饭"]}])) == []
    assert "RuntimeError" in bridge.last_error


def test_probe_without_context_degrades():
    bridge = run(bb.open_bridge(None))
    assert isinstance(bridge, bb.NullBridge)
    assert bridge.available is False


def test_probe_empty_api_list_degrades():
    """插件在，但一个我们能用的接口都没有：同样按不在线处理。"""
    api = FakeApi(apis=("webui_now",), strict=True)
    bridge = run(bb.open_bridge(FakeCtx(api)))
    assert isinstance(bridge, bb.NullBridge)
    assert bridge.last_error


def test_probe_success_marks_available_and_picks_read_api():
    api = FakeApi(apis=("body_sensation", "log_meal", "apply_emotion"))
    bridge = bb.BodyBridge(FakeCtx(api))
    assert run(bridge.probe()) is True
    assert bridge.available is True
    assert bridge._read_api == "body_sensation"
    assert api.list_calls == ["maibot-body-emulator"]


def test_probe_old_body_without_sensation_still_online():
    """老版本身体只有 get_state：算在线，但读接口要退回 get_state。"""
    api = FakeApi(apis=("get_state", "log_meal"))
    bridge = bb.BodyBridge(FakeCtx(api))
    assert run(bridge.probe()) is True
    assert bridge._read_api == "get_state"


def test_probe_caches_result_until_forced():
    """插件可能比我们晚加载：缓存 TTL 内不重复探测，force 时才重探。"""
    api = FakeApi(apis=("body_sensation",))
    clock = {"t": 1000.0}
    bridge = bb.BodyBridge(FakeCtx(api), probe_ttl=60.0, clock=lambda: clock["t"])
    run(bridge.probe())
    run(bridge.probe())
    assert len(api.list_calls) == 1
    clock["t"] += 61.0
    run(bridge.probe())
    assert len(api.list_calls) == 2
    run(bridge.probe(force=True))
    assert len(api.list_calls) == 3


# ---------------------------------------------------------------- 读：原样

def test_sensation_returns_payload_verbatim():
    """sensation() 不做改写：words / raw / ill / period 全在，且是同一份。"""
    payload = sensation(ill={"sick": True}, period={"on_period": True})
    bridge, api = make_bridge(receipts={"body_sensation": payload})
    got = run(bridge.sensation())
    assert got is payload
    for key in ("words", "raw", "ill", "period", "text", "brief"):
        assert key in got
    assert api.names() == ["body_sensation"]


def test_sensation_none_when_body_refuses():
    bridge, _ = make_bridge(receipts={"body_sensation": {"ok": False, "error": "身体尚未就绪"}})
    assert run(bridge.sensation()) is None


# ---------------------------------------------------------------- 读：归一化

def test_read_normalizes_every_metric():
    """fatigue=1-energy/100；hunger=100-satiety；mood=(tone+60)/100；health=raw.health/100。"""
    bridge, _ = make_bridge()
    got = run(bridge.read())
    assert got["fatigue"] == pytest.approx(0.38)     # 1 - 62/100
    assert got["hunger"] == pytest.approx(0.22)      # (100 - 78)/100
    assert got["stress"] == pytest.approx(0.41)
    assert got["mood"] == pytest.approx(0.52)        # (-8 + 60)/100
    assert got["health"] == pytest.approx(0.96)      # raw.health 96
    assert got["sick"] == 0.0
    assert got["on_period"] == 0.0
    assert got["sleeping"] == 0.0


def test_read_mood_takes_tone_not_valence():
    """valence=100（爽到顶）但 tone=-8 时，心境仍必须是 0.52 —— 心境是底色。"""
    payload = sensation(raw={"hunger": 22.0, "mood_tone": -8.0,
                             "mood_valence": 100.0, "health": 96.0})
    bridge, _ = make_bridge(receipts={"body_sensation": payload})
    got = run(bridge.read())
    assert got["mood"] == pytest.approx(0.52)


def test_read_mood_bounds():
    """mood 的下界 -60 与上界 +40 分别落到 0 与 1。"""
    low = sensation(mood=-60.0, raw={"mood_tone": -60.0, "health": 96.0})
    high = sensation(mood=40.0, raw={"mood_tone": 40.0, "health": 96.0})
    assert run(make_bridge(receipts={"body_sensation": low})[0].read())["mood"] == pytest.approx(0.0)
    assert run(make_bridge(receipts={"body_sensation": high})[0].read())["mood"] == pytest.approx(1.0)


def test_read_sickness_ignores_health():
    """生病只看 ill.sick：health=100 也要认病，health=20 也不能替她宣布生病。"""
    sick_but_healthy = sensation(ill={"sick": True},
                                 raw={"mood_tone": 0.0, "health": 100.0})
    healthy_but_weak = sensation(ill={"sick": False},
                                 raw={"mood_tone": 0.0, "health": 20.0})
    assert run(make_bridge(receipts={"body_sensation": sick_but_healthy})[0].read())["sick"] == 1.0
    weak = run(make_bridge(receipts={"body_sensation": healthy_but_weak})[0].read())
    assert weak["sick"] == 0.0
    assert weak["health"] == pytest.approx(0.20)


def test_read_period_flag():
    payload = sensation(period={"on_period": True, "menarche_done": True, "phase": "menses"})
    assert run(make_bridge(receipts={"body_sensation": payload})[0].read())["on_period"] == 1.0


def test_read_omits_what_body_did_not_give():
    """身体没给某个量就不放进返回值：缺项不等于 0，本地影子模型继续管它。"""
    payload = {"ok": True, "version": 1, "energy": 70.0,
               "raw": {"health": 90.0}, "ill": {}, "period": {}}
    got = run(make_bridge(receipts={"body_sensation": payload})[0].read())
    assert "fatigue" in got
    assert "hunger" not in got
    assert "stress" not in got
    assert "mood" not in got
    assert "sick" not in got
    assert "on_period" not in got


def test_read_falls_back_to_get_state_on_old_body():
    """老版本身体没有 body_sensation：退回 get_state，但 sick/on_period 不许瞎猜。"""
    receipts = {"body_sensation": {"ok": False, "error": "没有这个接口"},
                "get_state": state_receipt(energy=55.0, hunger=30.0, stress=30.0, health=80.0)}
    got = run(make_bridge(receipts=receipts)[0].read())
    assert got["fatigue"] == pytest.approx(0.45)
    assert got["hunger"] == pytest.approx(0.30)
    assert got["health"] == pytest.approx(0.80)
    assert "sick" not in got
    assert "on_period" not in got


def test_read_returns_none_when_everything_fails():
    receipts = {"body_sensation": {"ok": False, "error": "未就绪"},
                "get_state": {"ok": False, "error": "未就绪"}}
    assert run(make_bridge(receipts=receipts)[0].read()) is None


def test_read_survives_host_success_false():
    """宿主层 success=false（能力没声明）也只降级，不抛。"""
    receipts = {"body_sensation": {"success": False, "error": "[E_CAPABILITY_DENIED]"},
                "get_state": {"success": False, "error": "[E_CAPABILITY_DENIED]"}}
    bridge, api = make_bridge(receipts=receipts)
    assert run(bridge.read()) is None
    assert bridge.last_error


def test_read_survives_timeout_exception():
    bridge, _ = make_bridge(call_error=asyncio.TimeoutError())
    assert run(bridge.read()) is None
    assert "超时" in bridge.last_error or "TimeoutError" in bridge.last_error


# ---------------------------------------------------------------- 写：分派

def test_write_dispatches_four_kinds():
    """四种动作各落到自己的身体接口，参数名与身体形参一致。"""
    bridge, api = make_bridge()
    results = run(bridge.write([
        {"op": "apply_emotion", "valence": 30, "stress_delta": 5,
         "label": "月考排名下滑", "request_id": "evt-1"},
        {"op": "log_exercise", "exercise": "去操场跑步", "minutes": 30,
         "request_id": "ex-1"},
        {"op": "log_meal", "items": [{"label": "番茄炒蛋", "amount_g": 180}],
         "note": "食堂", "meal_kind": "meal", "request_id": "meal-1"},
        {"op": "log_drink", "items": "水", "portion": 1.0, "request_id": "drink-1"},
    ]))
    assert [r["op"] for r in results] == ["apply_emotion", "log_exercise", "log_meal", "log_drink"]
    assert all(r["ok"] for r in results)
    assert api.names() == ["apply_emotion", "log_exercise", "log_meal", "log_drink"]

    emotion = api.calls[0][1]
    assert emotion["valence"] == 30.0
    assert emotion["stress_delta"] == 5.0
    assert emotion["request_id"] == "evt-1"
    assert emotion["source"] == bb.SOURCE

    exercise = api.calls[1][1]
    assert exercise["kind"] == "去操场跑步"
    assert exercise["minutes"] == 30.0

    meal = api.calls[2][1]
    assert meal["items"] == [{"label": "番茄炒蛋", "amount_g": 180.0}]
    assert meal["note"] == "食堂"
    assert meal["kind"] == "meal"

    drink = api.calls[3][1]
    assert drink["items"] == "水"
    assert drink["portion"] == 1.0


def test_write_replay_same_request_id_hits_body_once():
    """同一 request_id 重放：只发一次 RPC，第二次拿本地回执并标 cached。"""
    bridge, api = make_bridge()
    action = {"op": "apply_emotion", "valence": 20, "request_id": "evt-dup"}
    first = run(bridge.write([action]))[0]
    second = run(bridge.write([action]))[0]
    assert api.names() == ["apply_emotion"]
    assert first.get("cached") is None
    assert second["cached"] is True
    assert second["ok"] is True


def test_write_derives_stable_request_id_from_content():
    """没给 request_id 时按内容派生：同内容重放一次到身体，改内容就另算一条。"""
    bridge, api = make_bridge()
    action = {"op": "log_drink", "items": "水"}
    run(bridge.write([action]))
    run(bridge.write([action]))
    assert api.names() == ["log_drink"]
    run(bridge.write([{"op": "log_drink", "items": "牛奶"}]))
    assert api.names() == ["log_drink", "log_drink"]
    assert api.calls[0][1]["request_id"] == api.calls[0][1]["request_id"]
    assert api.calls[0][1]["request_id"] != api.calls[1][1]["request_id"]


def test_write_veto_is_not_a_failure_and_not_retried():
    """accepted=false 是身体投票：ok 仍为真、原因留在 refused、不再重试。"""
    receipts = {"log_exercise": {"ok": True, "version": 1, "accepted": False,
                                 "refused": "她正在睡觉"}}
    bridge, api = make_bridge(receipts=receipts)
    action = {"op": "log_exercise", "exercise": "去操场跑步", "minutes": 30,
              "request_id": "ex-veto"}
    first = run(bridge.write([action]))[0]
    assert first["ok"] is True
    assert first["accepted"] is False
    assert first["refused"] == "她正在睡觉"
    second = run(bridge.write([action]))[0]
    assert api.names() == ["log_exercise"]      # 否决过的不再重试
    assert second["cached"] is True
    assert second["refused"] == "她正在睡觉"


def test_write_meal_accepted_list_is_not_a_veto():
    """log_meal 的 accepted 是被受理的条目列表，不能被读成「身体否决了这一顿」。"""
    receipts = {"log_meal": {"ok": True, "version": 1,
                             "accepted": [{"label": "米饭"}, {"label": "青菜"}],
                             "rejected": [{"label": "不明物体"}], "totals": {"kcal": 320}}}
    bridge, _ = make_bridge(receipts=receipts)
    got = run(bridge.write([{"op": "log_meal", "items": ["米饭", "青菜"],
                             "request_id": "meal-ok"}]))[0]
    assert got["ok"] is True
    assert got["accepted"] is True
    assert got["refused"] == ""
    assert got["data"]["rejected"] == [{"label": "不明物体"}]


def test_write_legacy_mood_alias_goes_to_apply_emotion():
    """physiology.plan_writeback 发的 kind=mood/adjust_mood 走新接口，语义不变。"""
    bridge, api = make_bridge()
    got = run(bridge.write([{"kind": "mood", "valence": -48, "stress_delta": 7,
                             "reason": "课堂", "request_id": "w1:mood"}]))[0]
    assert api.names() == ["apply_emotion"]
    assert got["op"] == "apply_emotion"
    assert api.calls[0][1]["reason"] == "课堂"
    assert api.calls[0][1]["tone_delta"] == 0.0


def test_write_emotion_passes_tone_delta():
    """tone_delta 透传给身体 apply_emotion，并纳入幂等键区分。"""
    bridge, api = make_bridge()
    run(bridge.write([{"kind": "mood", "valence": -9.0, "tone_delta": -7.5,
                       "request_id": "w2:mood"}]))
    assert api.names() == ["apply_emotion"]
    assert api.calls[0][1]["tone_delta"] == -7.5
    # 不同 tone_delta 的自动幂等键不同
    b2, api2 = make_bridge()
    run(b2.write([
        {"kind": "mood", "at": "2026-01-01T10:00", "valence": -9.0, "tone_delta": -5.0},
        {"kind": "mood", "at": "2026-01-01T10:00", "valence": -9.0, "tone_delta": -9.0},
    ]))
    rids = [call[1]["request_id"] for call in api2.calls]
    assert len(rids) == 2 and rids[0] != rids[1]


def test_write_timeout_returns_structure_and_allows_retry():
    """传输失败（超时）要返回结构、不抛，也**不能**记进幂等表 —— 否则一次超时
    就把这条动作永久封死。"""
    counter = {"n": 0}

    def flaky(kwargs):
        counter["n"] += 1
        if counter["n"] == 1:
            raise asyncio.TimeoutError()
        return {"ok": True, "version": 1, "accepted": [{"label": "米饭"}]}

    bridge, api = make_bridge(receipts={"log_meal": flaky})
    action = {"op": "log_meal", "items": ["米饭"], "request_id": "meal-retry"}
    first = run(bridge.write([action]))[0]
    assert first["ok"] is False
    assert first["error"]
    second = run(bridge.write([action]))[0]
    assert second["ok"] is True
    assert len(api.calls) == 2


def test_write_real_wait_for_timeout():
    """真超时：宿主 500ms 不回，桥按自己的 timeout 先断。"""
    class SlowApi:
        async def list(self, plugin_id=None):
            return [{"name": "body_sensation"}]

        async def call(self, name, **kwargs):
            await asyncio.sleep(0.5)
            return {"ok": True}

    bridge = bb.BodyBridge(FakeCtx(SlowApi()), timeout=0.02)
    got = run(bridge.write([{"op": "log_drink", "items": "水", "request_id": "t-1"}]))[0]
    assert got["ok"] is False
    assert "超时" in bridge.last_error


def test_write_host_success_false_is_failure():
    receipts = {"log_meal": {"success": False, "error": "[E_CAPABILITY_DENIED]"}}
    bridge, _ = make_bridge(receipts=receipts)
    got = run(bridge.write([{"op": "log_meal", "items": ["米饭"],
                             "request_id": "meal-denied"}]))[0]
    assert got["ok"] is False
    assert "E_CAPABILITY_DENIED" in got["error"]


def test_write_unknown_kind_is_rejected_without_rpc():
    bridge, api = make_bridge()
    got = run(bridge.write([{"op": "teleport", "to": "家"}]))[0]
    assert got["ok"] is False
    assert "未知写入类型" in got["error"]
    assert api.names() == []


def test_write_tolerates_garbage_actions():
    """actions 里混进非字典/None 也不能抛：每条都得到一份回执。"""
    bridge, api = make_bridge()
    results = run(bridge.write([None, "log_meal", 42]))
    assert len(results) == 3
    assert all(r["ok"] is False for r in results)
    assert api.names() == []


def test_null_bridge_write_is_empty():
    assert run(bb.NullBridge().write([{"op": "log_meal", "items": ["米饭"]}])) == []


# ---------------------------------------------------------------- life_state

MONDAY = datetime(2026, 12, 14, 0, 0)   # 周一，普通档教学日


def make_state(seed=42, difficulty="normal", week_no=10, enabled=True):
    st = WorldState()
    st.meta.seed = seed
    st.meta.difficulty = difficulty
    st.meta.enabled = enabled
    st.meta.created_at = MONDAY.isoformat()
    st.meta.last_tick = MONDAY.isoformat()
    st.career.week_no = week_no
    st.career.grade = 2
    st.vitae.ensure_all()
    return st


def at(hour, minute=0, day=MONDAY):
    return day.replace(hour=hour, minute=minute)


def test_snapshot_body_online_follows_bridge():
    """WebUI 的「身体桥接」读的是 meta.body_online：它必须跟着桥的真实状态走。

    曾经的 bug：Hooks.body_online 只声明、从不赋值，于是面板永远显示
    「本地影子模型」，把已经连上的身体藏了起来。
    """
    from core.world import SimWorld

    state = make_state()
    world = SimWorld(state, bridge=None)
    assert world.snapshot(at(8, 10))["meta"]["body_online"] is False

    class _Up:
        available = True

    world.bridge = _Up()
    world.tick(at(8, 20))
    assert world.snapshot(at(8, 20))["meta"]["body_online"] is True

    class _Down:
        available = False

    world.bridge = _Down()
    world.tick(at(8, 40))
    assert world.snapshot(at(8, 40))["meta"]["body_online"] is False


def test_life_state_fields_complete():
    snap = ls.build_life_state(make_state(), at(8, 10))
    assert set(snap) == {"ready", "enabled", "date", "queried_at", "sleep_phase",
                         "current", "next_plan", "sleep_until"}
    assert snap["ready"] is True
    assert snap["enabled"] is True
    assert snap["date"] == "2026-12-14"
    assert datetime.fromisoformat(snap["queried_at"]).tzinfo is not None
    # indoor 是本轮给身体加的：它只认 current.indoor 这个布尔位，
    # 字符串「室内」会被拒（回 ok:false），所以必须是我方算好的 bool。
    assert set(snap["current"]) == {"kind", "summary", "location", "indoor", "start", "end"}
    assert isinstance(snap["current"]["indoor"], bool)
    assert snap["current"]["kind"] == "class"
    assert snap["current"]["start"] == "08:00"
    assert snap["current"]["end"] == "08:45"
    assert snap["next_plan"]["kind"] in ls.KINDS
    assert "start" in snap["next_plan"]


def test_life_state_kind_legal_across_whole_day():
    """一天 96 个采样点 × 三档难度：kind 必须始终在七个里，且从不自己宣布 awake。"""
    for difficulty in ("easy", "normal", "hard"):
        st = make_state(difficulty=difficulty)
        for hour in range(24):
            for minute in (0, 30):
                snap = ls.build_life_state(st, at(hour, minute))
                assert snap["current"]["kind"] in ls.KINDS, (difficulty, hour, minute, snap)
                assert snap["sleep_phase"] == ""
                assert isinstance(snap["sleep_until"], str)


def test_life_state_seven_periods_all_class_with_subject():
    """七节正课都必须是 class，并且带得出科目名。"""
    st = make_state()
    seen = []
    for hour, minute in ((8, 10), (9, 20), (10, 20), (11, 10), (14, 40), (15, 40), (16, 40)):
        cur = ls.build_life_state(st, at(hour, minute))["current"]
        assert cur["kind"] == "class", (hour, minute, cur)
        assert cur["summary"].endswith("课") or cur["summary"] in ("班会", "大扫除"), cur
        seen.append(cur["summary"])
    assert len(set(seen)) >= 5      # 一天七门不重复，允许两节撞到同一门课名之外的巧合


def test_life_state_big_break_is_exercise_parseable():
    """大课间 08:45-09:05 必须出现「跑步」这种身体词表认得出的词。"""
    cur = ls.build_life_state(make_state(), at(8, 50))["current"]
    assert cur["kind"] == "break"
    assert cur["start"] == "08:45" and cur["end"] == "09:05"
    assert "跑步" in cur["summary"]
    assert cur["location"] == "操场"


def test_life_state_meal_summary_names_concrete_food():
    """午饭必须带具体菜名：只写「吃饭」身体就只能按餐段随机配一份。"""
    cur = ls.build_life_state(make_state(), at(12, 10))["current"]
    assert cur["kind"] == "meal"
    assert "午饭" in cur["summary"]
    assert any(dish in cur["summary"] for dish in ls._MEAL_DISH["lunch"])
    assert cur["location"] == "食堂"


def test_life_state_sleep_phase_blank_and_wake_time_crosses_midnight():
    """睡着时：sleep_phase 空串（不是 awake），sleep_until 是醒来那一刻。

    入睡时间由作息层决定，所以这里不写死 23:40，而是问「今晚几点睡」之后再取
    睡下去半小时的时刻——否则她一旦把睡觉时间推到 00:20，这条测试就会误报。
    """
    st = make_state()
    bedtime = rhythm.bounds(st, MONDAY)["bedtime"] % 1440
    moment = MONDAY.replace(hour=0, minute=0) + timedelta(minutes=bedtime + 30)
    snap = ls.build_life_state(st, moment)
    assert snap["current"]["kind"] == "sleep"
    assert snap["sleep_phase"] == ""
    wake = datetime.fromisoformat(snap["sleep_until"])
    # 起床围绕 06:50 按存档和日期浮动，直接从当天真实作息的 wake 槽取答案。
    # 入睡可能已跨过零点，按快照实际所属日期取当天的 wake 槽。
    subject_day = datetime.fromisoformat(snap['queried_at']).date()
    _, day_slots = ls._slots_of(st, subject_day)
    wake_slot = next(x for x in day_slots if x.id == "wake")
    assert wake.strftime("%H:%M") == wake_slot.start
    assert wake.date().isoformat() == "2026-12-15"
    assert wake.tzinfo is not None


def test_life_state_sleep_until_empty_when_awake():
    snap = ls.build_life_state(make_state(), at(8, 10))
    assert snap["sleep_until"] == ""


def test_life_state_next_plan_follows_current():
    for hour in (8, 12, 17, 20, 22):
        snap = ls.build_life_state(make_state(), at(hour, 30))
        assert snap["next_plan"] is not None
        if snap["current"]["end"] != "24:00":
            assert snap["next_plan"]["start"] == snap["current"]["end"]


def test_life_state_enabled_flag_passthrough():
    snap = ls.build_life_state(make_state(enabled=False), at(8, 10))
    assert snap["enabled"] is False
    assert snap["ready"] is True     # 关闭也要给信息：身体据此「保持上次的值」


def test_life_state_none_state_is_blank():
    snap = ls.build_life_state(None, at(8, 10))
    assert snap["ready"] is False
    assert snap["current"] is None
    assert snap["sleep_phase"] == ""


def test_life_state_broken_state_never_raises():
    snap = ls.build_life_state(object(), at(8, 10))
    assert snap["ready"] is False


def test_life_state_holiday_uses_weekend_plan():
    """国庆（10-01）不是教学日：在家、不上课；早饭在这天的表里（几点起由作息决定）。

    周末/假期**不再**套学校作息：09:00 她可能还在睡（前一晚熬得晚），
    但绝不能是「在上课」，而且这一天的表里要有早饭、没有正课。
    """
    st = make_state()
    snap = ls.build_life_state(st, datetime(2026, 10, 1, 9, 0))
    assert snap["current"]["kind"] not in ("class", "study")
    assert snap["current"]["location"] == "家"

    plan, slots = ls._slots_of(st, datetime(2026, 10, 1).date())
    ids = {s.id for s in slots}
    assert plan == clock.PLAN_WEEKEND
    assert "breakfast" in ids and "lunch" in ids and "dinner" in ids
    assert not any(s.kind in ("class", "study") for s in slots)


def test_life_state_location_follows_difficulty():
    """简单档走读（晚上在家）vs 困难档住宿（晚上在宿舍洗漱）。"""
    easy = ls.build_life_state(make_state(difficulty="easy"), at(22, 0))["current"]
    hard = ls.build_life_state(make_state(difficulty="hard"), at(22, 0))["current"]
    assert easy["location"] == "家"
    assert hard["location"] == "宿舍"


def test_life_state_is_deterministic():
    """同 seed 同状态两次调用必须逐字节一致（身体每 5 分钟问，菜名不能跳）。"""
    st = make_state()
    first = ls.build_life_state(st, at(12, 10))
    second = ls.build_life_state(st, at(12, 10))
    assert first == second
