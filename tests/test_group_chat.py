# -*- coding: utf-8 -*-
"""群聊功能开关与黑白名单（v1.7.0 最终口径）：单向提供日程现状、群永不吵醒不改睡眠/身体、
睡觉不回复子开关、权限人(target_qq∪admin_qq)与 4 个独立权限开关、主动投递范围与私聊额度隔离。"""
from __future__ import annotations

import asyncio
import importlib
from datetime import datetime
from types import SimpleNamespace

import test_activity_rhythm as ar
import test_wake as tw

plugin_mod = ar.plugin_mod
cfg_mod = importlib.import_module(plugin_mod.__package__ + ".config")
intent_mod = importlib.import_module(plugin_mod.__package__ + ".core.intent")
targets_mod = importlib.import_module(plugin_mod.__package__ + ".voice.targets")

QQ = "2710555725"
ADMIN_QQ = "1008611"
ADMIN_QQ2 = "1008612"
GID = "888001"
GID2 = "888002"
GID3 = "888003"
GSTREAM = "group-stream-1"
GSTREAM2 = "group-stream-2"
GSTREAM3 = "group-stream-3"
PSTREAM = "priv-stream"


class FakeChat:
    def __init__(self, rows):
        self.rows = list(rows)
        self.all_calls = 0

    async def get_stream_by_user_id(self, *, user_id):
        return {"stream": {"stream_id": PSTREAM if str(user_id) == QQ else "s-" + str(user_id),
                           "user_id": str(user_id)}}

    async def get_private_streams(self):
        return {"streams": [{"stream_id": PSTREAM, "user_id": QQ, "chat_type": "private"}]}

    async def get_all_streams(self, platform="all_platforms"):
        self.all_calls += 1
        return {"streams": list(self.rows)}


def _group_rows():
    return [
        {"stream_id": PSTREAM, "chat_type": "private", "user_id": QQ},
        {"stream_id": GSTREAM, "chat_type": "group", "group_id": GID},
        {"stream_id": GSTREAM2, "chat_type": "group",
         "group_info": {"group_id": GID2}},
        {"stream_id": GSTREAM3, "chat_type": "group"},   # 缺 group_id：宁可不用也不猜
    ]


def _gmsg(text="给你转50", *, gid=GID, stream=GSTREAM, sender=QQ, msg_id="gm-1"):
    # 对齐宿主 1.4.10 _session_message_to_dict 真实形态：顶层没有 chat_type，
    # 群聊只靠 message_info.group_info 非空识别，session_id 在钩子前已赋好。
    return {
        "session_id": stream,
        "message_id": msg_id,
        "message_info": {
            "group_info": {"group_id": gid, "group_name": "测试群"},
            "user_info": {"user_id": sender},
        },
        "processed_plain_text": text,
        "raw_message": text,
        "text": text,
    }


def _pmsg(text="给你转50", *, stream=PSTREAM, sender=QQ, msg_id="pm-1"):
    return {
        "session_id": stream,
        "message_id": msg_id,
        "chat_type": "private",
        "message_info": {"group_info": None, "user_info": {"user_id": sender}},
        "processed_plain_text": text,
        "raw_message": text,
        "text": text,
    }


def _set_group_cfg(plugin, *, enabled=True, mode="白名单", ids=GID, targets="",
                   sleep_mute=False, admin_qq="", proactive=False):
    voice = plugin.config.voice
    voice.group_enabled = enabled
    voice.group_mode = mode
    voice.group_ids = ids
    voice.group_proactive_enabled = proactive
    voice.group_target_ids = targets
    voice.group_sleep_mute = sleep_mute
    voice.admin_qq = admin_qq
    # 4 个权限子开关显式默认 True（旧 SimpleNamespace 缺字段时代码亦走 getattr 默认 True）
    for name in ("group_money_gift_enabled", "group_stuff_gift_enabled",
                 "group_activity_enabled", "group_meal_reply_enabled"):
        setattr(voice, name, True)
    return voice


def _bind_chat(plugin, rows=None):
    chat = FakeChat(_group_rows() if rows is None else rows)
    plugin.ctx = SimpleNamespace(chat=chat)
    plugin._hint_streams_cache = None
    plugin._hint_streams_cache_at = 0.0
    plugin._group_rows_cache = None
    plugin._group_rows_cache_at = 0.0
    return chat


def _restore_real_targets(plugin):
    for name in ("_speech_targets", "_private_speech_targets"):
        if name in plugin.__dict__:
            delattr(plugin, name)


# ---------------------------------------------------------------- 纯逻辑与解析


def test_group_ids_parse_and_black_white_matrix():
    assert targets_mod.parse_group_ids("888001， 888002,888001 888003\nabc") == [GID, GID2, GID3]
    assert targets_mod.group_mode_token("blacklist") == "blacklist"
    assert targets_mod.group_mode_token("黑名单") == "blacklist"
    assert targets_mod.group_mode_token("白名单") == "whitelist"
    assert targets_mod.group_mode_token("乱填") == "whitelist"

    # 开关关闭：黑白名单一律 False
    assert not targets_mod.group_allowed(GID, False, "白名单", GID)
    assert not targets_mod.group_allowed(GID, False, "黑名单", "")
    # 白名单：只放行名单内，留空=全不放行；缺 group_id 一律 False
    assert targets_mod.group_allowed(GID, True, "白名单", GID)
    assert not targets_mod.group_allowed(GID2, True, "白名单", GID)
    assert not targets_mod.group_allowed(GID, True, "白名单", "")
    assert not targets_mod.group_allowed("", True, "白名单", GID)
    # 黑名单：放行名单外，留空=全放行
    assert not targets_mod.group_allowed(GID, True, "黑名单", GID)
    assert targets_mod.group_allowed(GID2, True, "黑名单", GID)
    assert targets_mod.group_allowed(GID2, True, "黑名单", "")

    assert cfg_mod.group_mode_normalize("blacklist") == "黑名单"
    assert cfg_mod.group_mode_normalize("blacklist") in ("白名单", "黑名单")
    assert cfg_mod.group_mode_normalize("其他") == "白名单"


def test_fetch_group_streams_skips_private_and_unknown_gid():
    async def run(rows):
        return await targets_mod.fetch_group_streams(SimpleNamespace(chat=FakeChat(rows)))

    rows = [
        {"stream_id": PSTREAM, "chat_type": "private"},
        {"stream_id": GSTREAM, "chat_type": "group", "group_id": GID},
        {"stream_id": GSTREAM2, "chat_type": "group", "group_info": {"group_id": GID2}},
        {"stream_id": GSTREAM3, "chat_type": "group"},   # 无 group_id 跳过
        {"stream_id": GSTREAM, "chat_type": "group", "group_id": GID},   # 重复去重
    ]
    assert asyncio.run(run(rows)) == [
        {"stream_id": GSTREAM, "group_id": GID},
        {"stream_id": GSTREAM2, "group_id": GID2},
    ]
    assert asyncio.run(targets_mod.fetch_group_streams(SimpleNamespace(chat=None))) == []


# ---------------------------------------------------------------- 主动投递目标与私聊额度隔离


def test_speech_targets_vs_private_targets_and_hint_streams(monkeypatch):
    plugin, _ = ar.make_plugin(monkeypatch)
    _restore_real_targets(plugin)
    _bind_chat(plugin)
    _set_group_cfg(plugin, enabled=False, ids=GID, targets=GID2)
    assert asyncio.run(plugin._speech_targets()) == [PSTREAM]
    assert asyncio.run(plugin._private_speech_targets()) == [PSTREAM]
    assert asyncio.run(plugin._hint_streams()) == [PSTREAM]
    assert asyncio.run(plugin._group_delivery_targets()) == []

    # 开启白名单：私聊目标恒为纯私聊；_hint_streams 含所有过白名单的群流；主动投递另看 group_proactive_enabled
    _set_group_cfg(plugin, enabled=True, mode="白名单", ids=f"{GID},{GID2}", targets=f"{GID},{GID2}")
    plugin._hint_streams_cache = None
    assert asyncio.run(plugin._speech_targets()) == [PSTREAM]
    assert asyncio.run(plugin._private_speech_targets()) == [PSTREAM]
    assert asyncio.run(plugin._hint_streams()) == [PSTREAM, GSTREAM, GSTREAM2]
    # group_proactive_enabled 默认 False：只给现状注入，不主动往群里说话
    assert asyncio.run(plugin._group_delivery_targets()) == []

    # 打开群主动开关：投递目标只取过黑白名单且在 group_target_ids 里的群
    _set_group_cfg(plugin, enabled=True, mode="白名单", ids=GID2, targets=f"{GID},{GID2}", proactive=True)
    plugin._hint_streams_cache = None
    assert asyncio.run(plugin._speech_targets()) == [PSTREAM]
    assert asyncio.run(plugin._group_delivery_targets()) == [GSTREAM2]
    # 投递框留空：即便开关打开也不主动往任何群发
    _set_group_cfg(plugin, enabled=True, mode="白名单", ids=GID, targets="", proactive=True)
    assert asyncio.run(plugin._group_delivery_targets()) == []


def _bind_full_group_ctx(plugin):
    chat = _bind_chat(plugin)
    plugin.triggers = []
    plugin.sent = []

    async def trigger(**kwargs):
        plugin.triggers.append(kwargs)
        return {"success": True, "queued": True, "stream_id": kwargs.get("stream_id"),
                "task_id": "task-%d" % len(plugin.triggers)}

    async def send_text(text, stream_id):
        plugin.sent.append((text, stream_id))

    plugin.ctx.maisaka = SimpleNamespace(proactive=SimpleNamespace(trigger=trigger))
    plugin.ctx.send = SimpleNamespace(text=send_text)
    return chat


def test_meal_ask_and_money_ask_never_target_groups(monkeypatch):
    """运行时实测：私聊已开群主动与投递群的前提下，问吃什么与要钱仍只往私聊流发起。"""
    plugin, _ = ar.make_plugin(monkeypatch, planner_trigger=True)
    _bind_full_group_ctx(plugin)
    _set_group_cfg(plugin, enabled=True, ids=f"{GID},{GID2}", targets=f"{GID},{GID2}", proactive=True)
    _restore_real_targets(plugin)
    plugin._private_speech_targets = lambda: asyncio.sleep(0, result=[PSTREAM])
    now = datetime(2026, 12, 30, 12, 0)
    plugin.config.voice.meal_ask_chance = 1.0
    plugin.config.voice.meal_ask_enabled = True
    plugin.world.engine._deferred_meal = {
        "day": "2026-12-30", "slot_id": "lunch",
        "info": {"meal": "lunch", "dish": "番茄鸡蛋面", "label": "午饭", "price": 12.0},
    }
    meal_mod = importlib.import_module(plugin_mod.__package__ + ".sim.meal_dialogue")
    monkeypatch.setattr(meal_mod, "create_pending",
                        lambda *a, **k: {"id": "meal-t1", "stream": k.get("stream")})
    monkeypatch.setattr(meal_mod, "build_invitation", lambda *a, **k: ("想问问吃什么", "商量外食"))
    monkeypatch.setattr(meal_mod, "mark_queued", lambda *a, **k: None)
    monkeypatch.setattr(meal_mod, "mark_asked", lambda *a, **k: None)
    monkeypatch.setattr(plugin, "_save", lambda: None)

    assert asyncio.run(plugin._offer_meal_choice(now)) is True
    assert [t["stream_id"] for t in plugin.triggers] == [PSTREAM]
    assert all(s not in (GSTREAM, GSTREAM2) for _, s in plugin.sent)

    # 要钱
    plugin._pending_trend = None
    plugin._last_attempt_at = 0.0
    plugin.triggers.clear()
    mf_mod = importlib.import_module(plugin_mod.__package__ + ".sim.money_flow")
    monkeypatch.setattr(meal_mod, "pending", lambda *a, **k: None)
    monkeypatch.setattr(mf_mod, "should_ask", lambda *a, **k: True)
    monkeypatch.setattr(mf_mod, "mark_asked", lambda *a, **k: None)
    asyncio.run(plugin._maybe_ask_money(now))
    assert [t["stream_id"] for t in plugin.triggers] == [PSTREAM]
    assert all(s not in (GSTREAM, GSTREAM2) for _, s in plugin.sent)


def test_group_proactive_independent_switch_rotation_and_no_private_state_touch(monkeypatch):
    share_mod = importlib.import_module(plugin_mod.__package__ + ".voice.share")
    now = datetime(2026, 12, 30, 19, 30)
    plugin, _ = ar.make_plugin(monkeypatch, planner_trigger=True, now=now)
    _bind_full_group_ctx(plugin)
    _restore_real_targets(plugin)
    monkeypatch.setattr(plugin, "_save", lambda: None)
    monkeypatch.setattr(plugin, "_home_status", lambda t: (True, "家", "free"))
    imp = SimpleNamespace(kind="event", fact="下午去看了猫", why="想分享", weight=0.9, ref_id="", hint="")
    monkeypatch.setattr(share_mod, "candidates", lambda *a, **k: [imp])

    # 1) 群总开关开但群主动开关默认 False：群不主动说话，私聊照常发
    _set_group_cfg(plugin, enabled=True, ids=f"{GID},{GID2}", targets=f"{GID},{GID2}", proactive=False)
    asyncio.run(plugin._maybe_group_speak(now, []))
    assert plugin.triggers == [] and plugin.sent == []
    asyncio.run(plugin._maybe_speak(now, [ar._event("私聊日常")]))
    assert len(plugin.triggers) == 1 and plugin.triggers[0]["stream_id"] == PSTREAM

    # 2) 打开群主动开关：每次只往一个投递群发起，按轮转依次覆盖两个群，不广播
    plugin.triggers.clear()
    plugin.config.voice.group_proactive_enabled = True
    plugin._group_proactive_last_at = 0.0
    asyncio.run(plugin._maybe_group_speak(now, []))
    asyncio.run(plugin._maybe_group_speak(now, []))  # 间隔内应被群自身间隔拦住
    assert [t["stream_id"] for t in plugin.triggers] == [GSTREAM]
    plugin._group_proactive_last_at = 0.0
    asyncio.run(plugin._maybe_group_speak(now, []))
    assert [t["stream_id"] for t in plugin.triggers] == [GSTREAM, GSTREAM2]
    assert plugin.sent == []

    # 3) 群主动不写私聊 _pending_trend / _last_attempt_at / _said_today / said.count
    plugin._pending_trend = {"stream": PSTREAM, "at": 12345.0, "ready_at": 12346.0}
    plugin._last_attempt_at = 98765.0
    plugin._said_today = 4
    said_before = intent_mod.said(plugin.world.state).get("count", 0)
    plugin._group_proactive_last_at = 0.0
    asyncio.run(plugin._maybe_group_speak(now, []))
    assert plugin._pending_trend == {"stream": PSTREAM, "at": 12345.0, "ready_at": 12346.0}
    assert plugin._last_attempt_at == 98765.0
    assert plugin._said_today == 4
    assert intent_mod.said(plugin.world.state).get("count", 0) == said_before


def test_group_proactive_direct_send_single_group_and_sleep_gate(monkeypatch):
    share_mod = importlib.import_module(plugin_mod.__package__ + ".voice.share")
    now = datetime(2026, 12, 30, 19, 30)
    plugin, _ = ar.make_plugin(monkeypatch, planner_trigger=False, now=now)
    _bind_full_group_ctx(plugin)
    plugin.config.llm.enabled = True
    _set_group_cfg(plugin, enabled=True, ids=f"{GID},{GID2}", targets=f"{GID},{GID2}", proactive=True)
    monkeypatch.setattr(plugin, "_save", lambda: None)
    monkeypatch.setattr(plugin, "_home_status", lambda t: (True, "家", "free"))
    monkeypatch.setattr(plugin, "_llm_generate", lambda *a, **k: asyncio.sleep(0, result="今天在图书馆泡了一天"))
    imp = SimpleNamespace(kind="event", fact="在图书馆泡了一天", why="分享", weight=0.9, ref_id="", hint="")
    monkeypatch.setattr(share_mod, "candidates", lambda *a, **k: [imp])
    monkeypatch.setattr(share_mod, "decide", lambda *a, **k: asyncio.sleep(0, result="今天在图书馆泡了一天"))
    said_count_before = intent_mod.said(plugin.world.state).get("count", 0)
    last_at_before = intent_mod.said(plugin.world.state).get("last_at")

    asyncio.run(plugin._maybe_group_speak(now, []))
    # 直发兜底也只发一个目标群（GSTREAM），绝不同时发私聊或其他群；且不占私聊 said 账本
    assert plugin.sent == [("今天在图书馆泡了一天", GSTREAM)]
    assert intent_mod.said(plugin.world.state).get("count", 0) == said_count_before
    assert intent_mod.said(plugin.world.state).get("last_at") == last_at_before

    # 她日程在睡觉时群主动不发
    plugin.sent.clear()
    plugin._group_proactive_last_at = 0.0
    plugin.world.snapshot = lambda t: {"now": {"kind": "sleep"}}
    asyncio.run(plugin._maybe_group_speak(now, []))
    assert plugin.sent == []


def test_group_proactive_greeting_independent_ledger(monkeypatch):
    now = datetime(2026, 12, 30, 7, 0)
    plugin, _ = ar.make_plugin(monkeypatch, planner_trigger=True, now=now)
    _bind_full_group_ctx(plugin)
    greeting_mod = importlib.import_module(plugin_mod.__package__ + ".voice.greeting")
    monkeypatch.setattr(greeting_mod, "night_bounds", lambda *a, **k: {})
    monkeypatch.setattr(greeting_mod, "pick_kind", lambda *a, **k: "morning")
    monkeypatch.setattr(greeting_mod, "build_impulse", lambda *a, **k: SimpleNamespace(kind="greeting", fact="早安", why="早安", hint=""))
    monkeypatch.setattr(greeting_mod, "ledger_key", lambda *a, **k: "2026-12-30")
    monkeypatch.setattr(plugin, "_save", lambda: None)
    plugin.world.snapshot = lambda t: {"now": {"kind": "free"}}
    plugin.world.engine._bounds = lambda d: {}

    # 开关关：不主动发群早安
    _set_group_cfg(plugin, enabled=True, ids=GID, targets=GID, proactive=False)
    assert asyncio.run(plugin._maybe_group_greet(now)) is False
    assert plugin.triggers == []

    # 开关开：发群早安且不触碰私聊早晚安账本 done_for
    plugin.config.voice.group_proactive_enabled = True
    assert asyncio.run(plugin._maybe_group_greet(now)) is True
    assert [t["stream_id"] for t in plugin.triggers] == [GSTREAM]
    assert greeting_mod.done_for(plugin.world.state, "morning", "2026-12-30") is False
    # 同窗口再次触发不重复发群
    assert asyncio.run(plugin._maybe_group_greet(now)) is False


def test_planner_speech_rotation_reaches_group_when_private_also_set(monkeypatch):
    plugin, _ = ar.make_plugin(monkeypatch)
    rotated1, cur = plugin._rotate_targets([PSTREAM, GSTREAM], 0)
    rotated2, _ = plugin._rotate_targets([PSTREAM, GSTREAM], cur)
    assert rotated1 == [PSTREAM, GSTREAM] and rotated2 == [GSTREAM, PSTREAM]
    assert plugin._rotate_targets([PSTREAM], 5) == ([PSTREAM], 5)

    imp = SimpleNamespace(why="想分享", fact="今天小测得了满分", kind="event", hint="")
    assert asyncio.run(plugin._trigger_planner_speech([GSTREAM, PSTREAM], imp)) is True
    assert plugin.triggers[-1]["stream_id"] == GSTREAM
    assert plugin._pending_trend["stream"] == GSTREAM


def test_private_note_said_unchanged_and_group_never_calls_it(monkeypatch):
    """私聊 _note_said 维持原版记账；群主动（planner 与直发）绝不调 _note_said、不建私聊 pending。"""
    plugin, _ = ar.make_plugin(monkeypatch, planner_trigger=False, now=datetime(2026, 12, 30, 19, 30))
    _bind_full_group_ctx(plugin)
    plugin.config.llm.enabled = True
    _set_group_cfg(plugin, enabled=True, ids=f"{GID},{GID2}", targets=f"{GID},{GID2}", proactive=True)
    monkeypatch.setattr(plugin, "_save", lambda *a, **k: None)
    monkeypatch.setattr(plugin, "_home_status", lambda t: (True, "家", "free"))
    share_mod = importlib.import_module(plugin_mod.__package__ + ".voice.share")
    imp = SimpleNamespace(kind="event", fact="去看了猫", why="分享", weight=0.9, ref_id="", hint="")
    monkeypatch.setattr(share_mod, "candidates", lambda *a, **k: [imp])
    monkeypatch.setattr(share_mod, "decide", lambda *a, **k: asyncio.sleep(0, result="去看了猫"))
    plugin._llm_generate = lambda *a, **k: asyncio.sleep(0, result="去看了猫")

    # 先跑群直发：断言一次 _note_said 都没被调、_pending_trend 没建、said.last_at 没动
    calls = []
    orig_note = plugin._note_said
    monkeypatch.setattr(plugin, "_note_said", lambda *a, **k: calls.append(a) or orig_note(*a, **k))
    last_at_before = intent_mod.said(plugin.world.state).get("last_at")
    asyncio.run(plugin._maybe_group_speak(datetime(2026, 12, 30, 19, 30), []))
    assert plugin.sent and plugin.sent[0][1] == GSTREAM
    assert calls == []
    assert plugin._pending_trend is None
    assert intent_mod.said(plugin.world.state).get("last_at") == last_at_before

    # 私聊正常走 _note_said 时照旧记次数与最近发言时间（原版签名无 count_quota）
    import inspect
    assert "count_quota" not in inspect.signature(plugin._note_said).parameters
    plugin._note_said("私聊开口", imp, datetime(2026, 12, 30, 19, 40))
    assert intent_mod.said(plugin.world.state)["count"] >= 1
    assert intent_mod.said(plugin.world.state)["last_text"] == "私聊开口"


# ---------------------------------------------------------------- planner / replyer 现状注入


def _prep_hint_plugin(monkeypatch, **group):
    plugin, _ = ar.make_plugin(monkeypatch)
    _bind_chat(plugin)
    _set_group_cfg(plugin, **group)
    plugin.config.voice.inject_hints = True
    plugin._hint_last = {}
    plugin._hint_throttled = lambda key: False
    plugin._trend_snapshot = lambda: ({"slot_name": "晚自习", "kind": "study"}, {"mood": 0.8}, [])
    items = [{"item_type": "SystemMessageItem", "meta": {}, "parts": [{"type": "text", "text": "系统"}]}]
    return plugin, items


def _planner_extra(res):
    """planner 注入挂在 modified_kwargs["items"] 的 SystemMessageItem parts 里（非 extra_prompt）。"""
    if not res:
        return ""
    out = []
    for item in (res.get("modified_kwargs", {}).get("items") or []):
        if isinstance(item, dict):
            for part in (item.get("parts") or []):
                if isinstance(part, dict) and part.get("text"):
                    out.append(str(part["text"]))
            if item.get("text"):
                out.append(str(item["text"]))
    return "\n".join(out)


def _replyer_extra(res):
    return (res or {}).get("modified_kwargs", {}).get("extra_prompt", "") if res else ""


def test_trend_injection_off_blocks_group_even_with_empty_allowed(monkeypatch):
    plugin, items = _prep_hint_plugin(monkeypatch, enabled=False, ids=GID)

    async def no_private():
        return []

    plugin._speech_targets = no_private
    assert asyncio.run(plugin.inject_planner_trend(session_id=GSTREAM, items=items)) is None
    out = asyncio.run(plugin.inject_replyer_trend(session_id=GSTREAM, extra_prompt="旧"))
    assert out is None or out["modified_kwargs"]["extra_prompt"] == "旧"


def test_trend_injection_whitelist_and_blacklist(monkeypatch):
    plugin, items = _prep_hint_plugin(monkeypatch, enabled=True, mode="白名单", ids=GID)
    out = asyncio.run(plugin.inject_planner_trend(session_id=GSTREAM, items=items))
    assert out is not None
    assert asyncio.run(plugin.inject_planner_trend(session_id=GSTREAM2, items=items)) is None
    r = asyncio.run(plugin.inject_replyer_trend(session_id=GSTREAM, extra_prompt=""))
    assert r is not None
    r2 = asyncio.run(plugin.inject_replyer_trend(session_id=GSTREAM2, extra_prompt="旧"))
    assert r2 is None or r2["modified_kwargs"]["extra_prompt"] == "旧"

    # 黑名单：排除 GID，放行 GID2
    _set_group_cfg(plugin, enabled=True, mode="黑名单", ids=GID)
    plugin._hint_streams_cache = None
    assert asyncio.run(plugin.inject_planner_trend(session_id=GSTREAM, items=items)) is None
    assert asyncio.run(plugin.inject_planner_trend(session_id=GSTREAM2, items=items)) is not None


def test_trend_scope_empty_allowed_never_fails_open(monkeypatch):
    plugin, items = _prep_hint_plugin(monkeypatch, enabled=True, mode="白名单", ids="")
    _set_group_cfg(plugin, enabled=True, mode="白名单", ids="")
    plugin.ctx = SimpleNamespace(chat=FakeChat([]))

    async def no_private():
        return []

    plugin._speech_targets = no_private
    plugin._hint_streams_cache = None
    plugin._hint_streams_cache_at = 0.0
    allowed = asyncio.run(plugin._hint_streams())
    assert allowed == []
    assert asyncio.run(plugin._hint_scope_allowed(GSTREAM, allowed, {})) is False
    assert asyncio.run(plugin.inject_planner_trend(session_id=GSTREAM, items=items)) is None
    r = asyncio.run(plugin.inject_replyer_trend(session_id=GSTREAM, extra_prompt="原样"))
    assert r is None or r["modified_kwargs"]["extra_prompt"] == "原样"


# ---------------------------------------------------------------- 睡觉不回复对群聊生效 & 群永不吵醒


def test_group_sleep_mute_injects_wait_note_only_in_allowed_group_planner(monkeypatch):
    import copy
    plugin, raw_items = _prep_hint_plugin(monkeypatch, enabled=True, mode="白名单", ids=GID, sleep_mute=False)
    # append_to_system 会原地修改 items 内的 text part，每次调用都传深拷贝避免串轮污染
    items = lambda: copy.deepcopy(raw_items)  # noqa: E731
    # 睡觉状态固定为 True
    monkeypatch.setattr(plugin.world, "is_sleeping", lambda _now: True, raising=False)

    # 默认关：即使正在睡觉，也不注入群睡觉不回复提示
    res = asyncio.run(plugin.inject_planner_trend(session_id=GSTREAM, items=items()))
    assert "不要调用 reply" not in _planner_extra(res)

    # 开启 group_sleep_mute：放行群 planner 注入含 wait 且不填 seconds；replyer 不注入该段；非白名单群不注入
    plugin.config.voice.group_sleep_mute = True
    monkeypatch.setattr(plugin, "_hint_throttled", lambda key: True)  # 不受节流吞掉
    res = asyncio.run(plugin.inject_planner_trend(session_id=GSTREAM, items=items()))
    ep = _planner_extra(res)
    assert "不要调用 reply" in ep and "wait" in ep and "seconds" in ep
    r_res = asyncio.run(plugin.inject_replyer_trend(session_id=GSTREAM, extra_prompt="原话"))
    assert "不要调用 reply" not in _replyer_extra(r_res)
    assert asyncio.run(plugin.inject_planner_trend(session_id=GSTREAM2, items=items())) is None
    # 私聊流不注入群睡觉不回复提示
    p_res = asyncio.run(plugin.inject_planner_trend(session_id=PSTREAM, items=items()))
    assert "不要调用 reply" not in _planner_extra(p_res)

    # 她没睡觉时不注入
    monkeypatch.setattr(plugin.world, "is_sleeping", lambda _now: False, raising=False)
    plugin._hint_last.clear()
    monkeypatch.setattr(plugin, "_hint_throttled", lambda key: False)
    res2 = asyncio.run(plugin.inject_planner_trend(session_id=GSTREAM, items=items()))
    assert "不要调用 reply" not in _planner_extra(res2)


def test_group_never_wakes_even_for_permission_people_and_never_touches_body(monkeypatch):
    """无论群开关、黑白名单、权限人还是睡觉不回复开关怎么配，群消息永不触发 on_private_wake 吵醒与身体写入。"""

    def make(**group):
        plugin, world = tw.make_plugin(monkeypatch, target_qq=group.pop("target_qq", tw.TARGET_QQ))
        _bind_chat(plugin)
        _set_group_cfg(plugin, **group)
        plugin.config.wake.enabled = True
        body_calls = []

        async def fake_wake_by_message(*a, **k):
            body_calls.append(("wake_by_message", a, k))
            return {}

        async def fake_write(*a, **k):
            body_calls.append(("write", a, k))
            return None

        if plugin.bridge is not None:
            monkeypatch.setattr(plugin.bridge, "wake_by_message", fake_wake_by_message, raising=False)
            monkeypatch.setattr(plugin.bridge, "write", fake_write, raising=False)
        return plugin, world, body_calls

    # 1) 白名单放行 + target_qq 本人 + 默认开关全默认：发多条群消息也绝不醒、身体调用为 0
    p, w, calls = make(enabled=True, ids=GID, admin_qq=ADMIN_QQ)
    for i in range(5):
        asyncio.run(p.on_private_wake(message=_gmsg("你睡了吗快起来", gid=GID, stream=GSTREAM, msg_id="w%d" % i)))
    assert not w.wake_active(tw.NIGHT) and calls == []

    # 2) 管理员QQ + 黑名单模式放行其他群：同样绝不醒
    p, w, calls = make(enabled=True, mode="黑名单", ids=GID2, admin_qq=ADMIN_QQ, sleep_mute=True)
    asyncio.run(p.on_private_wake(message=_gmsg("喂喂", gid=GID, stream=GSTREAM, sender=ADMIN_QQ)))
    asyncio.run(p.on_private_wake(message=_gmsg("快醒", gid=GID, stream=GSTREAM, sender=tw.TARGET_QQ)))
    assert not w.wake_active(tw.NIGHT) and calls == []

    # 3) 对照组：同一插件里 target_qq 本人的真实私聊依然能正常吵醒（证明私聊吵醒通道没被改坏）
    p3, w3, calls3 = make(enabled=True, ids=GID)
    asyncio.run(p3.on_private_wake(message=tw._message(session_id=PSTREAM)))
    assert w3.wake_active(tw.NIGHT)

    # 4) 字节级核对：on_private_wake（含装饰器）与 git HEAD 原版完全相等，core/wake.py 与 core/world.py 亦与 HEAD 一致
    import pathlib
    import subprocess
    repo = str(pathlib.Path(plugin_mod.__file__).resolve().parent)
    head_src = subprocess.run(["git", "-C", repo, "show", "HEAD:plugin.py"],
                              capture_output=True, check=True).stdout.decode("utf-8").replace("\r\n", "\n")
    def _extract(src):
        lines = src.splitlines(keepends=True)
        ni = next(i for i, ln in enumerate(lines) if 'name="mai_student_wake_private"' in ln)
        s = ni
        while s > 0 and "@HookHandler(" not in lines[s]:
            s -= 1
        e = next(i for i in range(ni, len(lines)) if lines[i].startswith("    async def "))
        return "".join(lines[s:e])
    cur_src = pathlib.Path(plugin_mod.__file__).read_text(encoding="utf-8").replace("\r\n", "\n")
    assert _extract(cur_src) == _extract(head_src)
    for rel in ("core/wake.py", "core/world.py"):
        head_b = subprocess.run(["git", "-C", repo, "show", "HEAD:" + rel],
                                capture_output=True, check=True).stdout.replace(b"\r\n", b"\n")
        cur_b = pathlib.Path(repo, rel).read_bytes().replace(b"\r\n", b"\n")
        assert cur_b == head_b


# ---------------------------------------------------------------- 群权限人并集与 4 个权限子开关


def _gift_plugin(monkeypatch, **group):
    plugin, _ = ar.make_plugin(monkeypatch, target_qq=QQ)
    _bind_chat(plugin)
    _set_group_cfg(plugin, enabled=True, mode="白名单", ids=GID, **group)
    plugin.config.world = SimpleNamespace(enabled=True)
    plugin.config.voice.money_gift_enabled = True
    plugin.config.voice.inject_hints = False
    plugin.world.state.needs.money = 50.0
    plugin.config.stuff = SimpleNamespace(enabled=True, gift_bind_enabled=True)
    plugin.config.wardrobe = SimpleNamespace(enabled=False, gift_bind_enabled=False)
    monkeypatch.setattr(plugin, "_save", lambda *a, **k: None)
    monkeypatch.setattr(plugin, "_hint_throttled", lambda key: False)
    return plugin


def _promise_count(st):
    box = plugin_mod.stuff_mod.ledger(st, create=False)
    return len(box["promises"]) if box else 0


def test_group_permission_union_admin_and_target_but_other_members_ignored(monkeypatch):
    plugin = _gift_plugin(monkeypatch, admin_qq=f"{ADMIN_QQ}，{ADMIN_QQ2}")
    st = plugin.world.state
    gift_text = "好，答应给你买那个歪头小石膏猫"

    # 普通群友：转账、礼物全不认
    asyncio.run(plugin.record_money_gift(message=_gmsg("给你转50", sender="99999", msg_id="u1")))
    asyncio.run(plugin.record_stuff_gift_promise(message=_gmsg(gift_text, sender="99999", msg_id="u2")))
    assert st.needs.money == 50.0 and _promise_count(st) == 0

    # target_qq 本人（群流）与 admin_qq 两人（并集）都能入账与绑礼物
    for sender, mid, delta in ((QQ, "u3", 50), (ADMIN_QQ, "u4", 50), (ADMIN_QQ2, "u5", 30)):
        asyncio.run(plugin.record_money_gift(message=_gmsg(f"给你转{delta}", sender=sender, msg_id=mid)))
    assert st.needs.money == 180.0
    for sender, text, mid in ((QQ, gift_text, "u6"), (ADMIN_QQ, "给你买卡皮巴拉小木鱼", "u7")):
        asyncio.run(plugin.record_stuff_gift_promise(message=_gmsg(text, sender=sender, msg_id=mid)))
    assert _promise_count(st) == 2

    # 权限人集合为空（target_qq 与 admin_qq 都留空）：群里一律不收
    plugin.config.voice.target_qq = ""
    plugin.config.voice.admin_qq = ""
    plugin._hint_streams_cache = None
    asyncio.run(plugin.record_money_gift(message=_gmsg("给你转50", sender=ADMIN_QQ, msg_id="u8")))
    assert st.needs.money == 180.0

    # admin_qq 只决定群权限，不改私聊规则：admin_qq 在其私聊流发转账，因不是 target_qq 私聊流而不入账
    plugin2 = _gift_plugin(monkeypatch, admin_qq=ADMIN_QQ)
    admin_priv = f"private-of-{ADMIN_QQ}"
    asyncio.run(plugin2.record_money_gift(
        message=_pmsg("给你转50", stream=admin_priv, sender=ADMIN_QQ, msg_id="p-admin")))
    assert plugin2.world.state.needs.money == 50.0


def test_group_subswitches_money_and_stuff_and_activity_independent(monkeypatch):
    # A. 关掉转账子开关：群转账不收，但送礼承诺、活跃统计照常
    p = _gift_plugin(monkeypatch)
    p.config.voice.group_money_gift_enabled = False
    st = p.world.state
    asyncio.run(p.record_money_gift(message=_gmsg("给你转50", msg_id="m-off")))
    assert st.needs.money == 50.0
    asyncio.run(p.record_stuff_gift_promise(
        message=_gmsg("好，答应给你买那个歪头小石膏猫", msg_id="g-ok")))
    assert _promise_count(st) == 1

    # B. 关掉送礼子开关：群送礼不绑，但转账与活跃照常
    p = _gift_plugin(monkeypatch)
    p.config.voice.group_stuff_gift_enabled = False
    asyncio.run(p.record_money_gift(message=_gmsg("给你转20", msg_id="m-ok2")))
    assert p.world.state.needs.money == 70.0
    asyncio.run(p.record_stuff_gift_promise(
        message=_gmsg("给你买卡皮巴拉小木鱼", msg_id="g-off")))
    assert _promise_count(p.world.state) == 0

    # C. 关掉活跃子开关：权限人发言不计入活跃；其余群互动仍正常
    p = _gift_plugin(monkeypatch)
    p.config.voice.group_activity_enabled = False
    p.config.voice.adaptive_rhythm = True
    activity = importlib.import_module(plugin_mod.__package__ + ".voice.activity")

    def total():
        return sum(activity.observed_counts(p.world.state, datetime(2026, 12, 14, 19, 30)))

    asyncio.run(p.record_user_activity(message=_gmsg("晚上好", msg_id="act-off-1")))
    assert total() == 0
    asyncio.run(p.record_money_gift(message=_gmsg("给你转10", msg_id="m-ok3")))
    assert p.world.state.needs.money == 60.0
    # 打开活跃子开关后：权限人计入、非权限人不计入、白名单外群不计入
    p.config.voice.group_activity_enabled = True
    asyncio.run(p.record_user_activity(message=_gmsg("晚上好", msg_id="act-on-1")))
    asyncio.run(p.record_user_activity(message=_gmsg("起哄", sender="12345", msg_id="act-on-2")))
    asyncio.run(p.record_user_activity(message=_gmsg("别的群", gid=GID2, stream=GSTREAM2, msg_id="act-on-3")))
    assert total() == 1

    # 4 个权限子开关在 SimpleNamespace 缺字段（旧配置对象）时默认按 True 处理
    p2 = _gift_plugin(monkeypatch)
    for name in ("group_money_gift_enabled", "group_stuff_gift_enabled",
                 "group_activity_enabled", "group_meal_reply_enabled"):
        delattr(p2.config.voice, name)
    asyncio.run(p2.record_money_gift(message=_gmsg("给你转15", msg_id="m-default-true")))
    assert p2.world.state.needs.money == 65.0


def _asked_in_private(monkeypatch, plugin, box):
    st = plugin.world.state
    row = plugin_mod.meal_dialogue_mod.create_pending(
        st, day="2026-12-14", slot_id="dinner", meal="晚餐", dish="酸菜鱼配米饭",
        label="晚餐", price=26.0, now_ts=box["now"].timestamp(), stream=PSTREAM, status="queued")
    plugin_mod.meal_dialogue_mod.mark_asked(st, row["id"], box["now"].timestamp())
    assert row.get("stream") == PSTREAM and row.get("status") == "asked"
    return row


def test_group_meal_reply_permission_can_answer_private_question_and_result_stays_private(monkeypatch):
    plugin, box = ar.make_plugin(monkeypatch)
    _bind_chat(plugin)
    _set_group_cfg(plugin, enabled=True, mode="白名单", ids=GID)
    row = _asked_in_private(monkeypatch, plugin, box)

    # 1) 普通群友报菜名：不收（即便私聊提问流配置和群都开了）
    asyncio.run(plugin.record_meal_recommendation(
        message=_gmsg("就吃酸菜鱼", sender="54321", msg_id="mr-rand")))
    assert row.get("decision") in (None, "")

    # 2) 白名单外另一群（GID2）里的权限人本人报菜名：不收（群必须先过黑白名单）
    asyncio.run(plugin.record_meal_recommendation(
        message=_gmsg("就吃酸菜鱼", gid=GID2, stream=GSTREAM2, sender=QQ, msg_id="mr-wronggroup")))
    assert row.get("decision") in (None, "")

    # 3) group_meal_reply_enabled=False 时，权限人在放行群里报菜名也不收；但原提问私聊里 target_qq 回菜仍收
    plugin.config.voice.group_meal_reply_enabled = False
    asyncio.run(plugin.record_meal_recommendation(
        message=_gmsg("就吃酸菜鱼", sender=QQ, msg_id="mr-sub-off")))
    assert row.get("decision") in (None, "")
    plugin.config.voice.group_meal_reply_enabled = True

    # 4) 子开关开：权限人（此处用 admin_qq）在放行群 GSTREAM 报菜名 → 跨会话采纳私聊的 asked 问菜
    plugin.config.voice.admin_qq = ADMIN_QQ
    plugin._hint_streams_cache = None
    asyncio.run(plugin.record_meal_recommendation(
        message=_gmsg("就吃酸菜鱼", sender=ADMIN_QQ, msg_id="mr-admin-ok")))
    assert row.get("decision") == "酸菜鱼配米饭"
    # row["stream"] 不被改写：后续提示/超时文案仍只绑定私聊提问流 PSTREAM，不会发到群 GSTREAM
    assert row.get("stream") == PSTREAM


def test_group_meal_reply_switch_off_keeps_private_meal_reply_untouched(monkeypatch):
    plugin, box = ar.make_plugin(monkeypatch)
    _bind_chat(plugin)
    _set_group_cfg(plugin, enabled=False, ids=GID)  # 群开关关时私聊收菜完全照旧
    plugin._speech_targets = lambda: asyncio.sleep(0, result=[PSTREAM])
    plugin._hint_streams_cache = None
    plugin.config.voice.group_meal_reply_enabled = False
    row = _asked_in_private(monkeypatch, plugin, box)
    asyncio.run(plugin.record_meal_recommendation(
        message=_pmsg("就吃酸菜鱼", stream=PSTREAM, sender=QQ, msg_id="pm-meal")))
    assert row.get("decision") == "酸菜鱼配米饭"


# ---------------------------------------------------------------- 配置 Schema 与热重载


def test_schema_group_mode_select_and_cards_in_talk_tab(monkeypatch):
    fields = {
        "target_qq": {"type": "string", "label": "投递给谁"},
        "group_enabled": {"type": "bool", "label": "开启群聊功能", "default": False},
        "group_mode": {"type": "string", "ui_type": "text", "label": "群名单模式", "default": "白名单"},
        "group_ids": {"type": "string", "label": "群号黑白名单", "default": ""},
        "group_proactive_enabled": {"type": "bool", "label": "群聊主动发言", "default": False},
        "group_target_ids": {"type": "string", "label": "主动投递群号", "default": ""},
        "group_sleep_mute": {"type": "bool", "label": "睡觉不回复对群聊生效", "default": False},
        "admin_qq": {"type": "string", "label": "群互动管理员QQ", "default": ""},
        "group_money_gift_enabled": {"type": "bool", "label": "群里收权限人的转账", "default": True},
        "group_stuff_gift_enabled": {"type": "bool", "label": "群里绑权限人的送礼承诺", "default": True},
        "group_activity_enabled": {"type": "bool", "label": "群里计入权限人活跃统计", "default": True},
        "group_meal_reply_enabled": {"type": "bool", "label": "群里权限人可答外食问菜", "default": True},
    }
    fixture = {
        "plugin_info": {"name": "x", "version": "1.7.0"},
        "layout": {"type": "auto", "tabs": []},
        "sections": {"voice": {"name": "voice", "title": "voice", "description": "",
                              "collapsed": False, "fields": fields}},
    }
    monkeypatch.setattr(plugin_mod.MaiBotPlugin, "build_config_schema",
                        classmethod(lambda cls, **kw: fixture), raising=False)
    schema = plugin_mod.MaiStudentPlugin.build_config_schema()
    gm = schema["sections"]["voice_group"]["fields"]["group_mode"]
    assert gm["type"] == "select" and gm["ui_type"] == "select"
    assert gm["choices"] == ["白名单", "黑名单"] and gm["default"] == "白名单"
    card = schema["sections"]["voice_group"]
    assert card["name"] == "voice" and set(card["fields"]) == {
        "group_enabled", "group_mode", "group_ids", "group_proactive_enabled", "group_target_ids", "group_sleep_mute"}
    perms_card = schema["sections"]["voice_group_perms"]
    assert perms_card["name"] == "voice" and set(perms_card["fields"]) == {
        "admin_qq", "group_money_gift_enabled", "group_stuff_gift_enabled",
        "group_activity_enabled", "group_meal_reply_enabled"}
    talk_tabs = [t for t in schema["layout"]["tabs"] if t["id"] == "talk"]
    group_tabs = [t for t in schema["layout"]["tabs"] if t["id"] == "group"]
    assert len(talk_tabs) == 1 and len(group_tabs) == 1
    assert "voice_group" not in talk_tabs[0]["sections"]
    assert "voice_group_perms" not in talk_tabs[0]["sections"]
    assert group_tabs[0]["title"] == "群聊功能"
    assert list(group_tabs[0]["sections"]) == ["voice_group", "voice_group_perms"]
    # 新字段默认开关口径正确（顶层 7 个标签页的完整性由 test_config_tabs.py 的真实全量 schema 测试锁定）
    assert "talk" in [t["id"] for t in schema["layout"]["tabs"]]
    assert fields["group_enabled"]["default"] is False
    assert fields["group_proactive_enabled"]["default"] is False
    assert fields["group_sleep_mute"]["default"] is False
    for k in ("group_money_gift_enabled", "group_stuff_gift_enabled",
              "group_activity_enabled", "group_meal_reply_enabled"):
        assert fields[k]["default"] is True


def test_config_hot_update_invalidates_group_caches(monkeypatch):
    plugin, _ = ar.make_plugin(monkeypatch)
    plugin.config.world = SimpleNamespace(difficulty="normal")
    plugin._hint_streams_cache = [PSTREAM]
    plugin._hint_streams_cache_at = 9999999999.0
    plugin._group_rows_cache = [{"stream_id": GSTREAM, "group_id": GID}]
    plugin._group_rows_cache_at = 9999999999.0

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(plugin, "_close_online", _noop)
    monkeypatch.setattr(plugin, "_reset_online", lambda: None)
    monkeypatch.setattr(plugin, "_reset_usage", lambda: None)
    monkeypatch.setattr(plugin, "_sync_calendar_now", lambda **kw: None)
    asyncio.run(plugin.on_config_update("all", {}, "1.7.0"))
    assert plugin._hint_streams_cache is None
    assert plugin._group_rows_cache is None
