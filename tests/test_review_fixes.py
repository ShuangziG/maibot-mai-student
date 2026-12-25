# -*- coding: utf-8 -*-
"""v1.3.0 复核修复回归测试：线程 ID 撞号、WebUI 跨天愿望、study 总段数、_chosen 残留、线程分享文案与去重、随拍方案 B。"""
from __future__ import annotations

import asyncio
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS = ROOT / "tests"
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from core import intent  # noqa: E402
from voice import share  # noqa: E402
import test_activity_rhythm as ta  # noqa: E402
import test_intent as ti  # noqa: E402


# ---------------------------------------------------------------- #1 线程 ID 撞号

def test_thread_id_never_collides_after_completed_threads_removed():
    st = ti.new_state()
    ctx = ti.ctx()
    a = intent._new_thread_id(st, ctx, "hobby")
    b = intent._new_thread_id(st, ctx, "hobby")
    assert a != b
    intent._save_threads(st, [
        {"id": b, "tag": "hobby", "title": "画画", "status": "active", "progress": 0.2},
    ])
    # A 完成被删后，新建 C 不能再拿到 B 的 ID
    c = intent._new_thread_id(st, ctx, "hobby")
    assert c not in (a, b)

    # 长跑压力：反复建线程 → 完成删行 → 再建，ID 永不重复，settle 不误并不同标题旧线程
    st2 = ti.new_state()
    seen = set()
    r = random.Random(7)
    for i in range(160):
        day = "2026-12-%02d" % (12 + (i // 8) % 12)
        c_i = ti.ctx(day=day, minutes=60, period=intent.PERIOD_AFTERNOON)
        d = intent.Decision(
            tag="hobby", label="爱好", thread_id=intent._new_thread_id(st2, c_i, "hobby"),
            title="第%d号手工" % i, progress=0.5, target_minutes=120)
        assert d.thread_id not in seen, "生成了重复的 thread_id：%s" % d.thread_id
        seen.add(d.thread_id)
        intent.settle(st2, d, c_i, r)
        if i % 3 == 0:
            # 人为删掉一半已完成/旧线程，模拟 settle 完成淡出
            intent._save_threads(st2, intent.threads(st2)[-2:])
        active_ids = [row["id"] for row in intent.threads(st2)]
        assert len(active_ids) == len(set(active_ids))


# ---------------------------------------------------------------- #2 WebUI 跨天愿望刷新

def test_view_refreshes_wishes_across_days_without_home_tick():
    st = ti.new_state()
    day1 = "2026-12-11"
    st.needs.mood = 0.3
    first = intent.ensure_wishes(st, day1)
    assert any(r.get("tag") == "social" and r.get("origin") == "needs" for r in first)
    # 昨晚留下的「正在做」旧愿望
    for r in st.evolution[intent.STORE_KEY]["wishes"]:
        if r.get("tag") == "social":
            r["status"] = "now"
            r["note"] = "正在做"

    # 次日早晨心情已恢复，还没进任何 home_life 自由时段，WebUI 直接读 view
    st.needs.mood = 0.8
    day2 = "2026-12-12"
    assert intent.social_wanted(st) is False
    v = intent.view(st, day2)
    assert v["day"] == day2
    assert all(r.get("tag") != "social" or r.get("note") != "正在做" for r in v["wishes"])
    assert all(r.get("day") == day2 for r in intent.wishes(st))
    assert not any("找人说说话" in r.get("text", "") for r in v["wishes"])


def test_webui_extra_refreshes_stale_wishes_direct():
    from interfaces import webui as webui_mod

    st = ti.new_state()
    st.needs.mood = 0.3
    intent.ensure_wishes(st, "2026-12-11")
    for r in st.evolution[intent.STORE_KEY]["wishes"]:
        if r.get("tag") == "social":
            r["status"] = "now"
            r["note"] = "正在做"
    st.needs.mood = 0.8
    snap = {
        "now": {"at": "2026-12-12T08:00:00"},
        "meta": {"week_no": 12, "term": 1},
        "memories": [], "week": {}, "today": {"events": []},
    }
    extra = webui_mod._ui_extra(SimpleNamespace(state=st), snap)
    wishes = extra["intent"]["wishes"]
    assert all("找人说说话" not in row.get("text", "") for row in wishes)
    assert all(row.get("note") != "正在做" for row in wishes)


# ---------------------------------------------------------------- #3 study target_minutes / 总段数

def test_study_threads_record_target_and_view_estimates_segments():
    st = ti.new_state()
    st.vitae.ability = {"数学": 0.2}
    r = random.Random(11)
    c = ti.ctx(slot_id="free_afternoon", minutes=60, period=intent.PERIOD_AFTERNOON)
    # 直接造 study Decision 走真实 settle/decide 接续链路
    d = intent.Decision(tag="study", label="学习", thread_id=intent._new_thread_id(st, c, "study"),
                        title="数学那套没做完的题", progress=0.2, target_minutes=180)
    intent.settle(st, d, c, r)
    stored = intent.threads(st)[0]
    assert stored["target_minutes"] > 0

    # 用真实 decide 找 study 线程推进（study 在自由时段候选里存在即可接续到该线程）
    found_study_decide = False
    for seed in range(300):
        dc = intent.decide(st, c, random.Random(seed))
        if dc.thread_id == d.thread_id:
            assert dc.target_minutes == 180
            found_study_decide = True
            break
    # 旧存档 study 行 target_minutes=0 时，view 也能立刻给出估算
    st.evolution[intent.STORE_KEY]["threads"][0]["target_minutes"] = 0
    st.evolution[intent.STORE_KEY]["threads"][0]["minutes"] = 50
    st.evolution[intent.STORE_KEY]["threads"][0]["segments"] = 2
    st.evolution[intent.STORE_KEY]["threads"][0]["progress"] = 0.25
    v = intent.view(st, "2026-12-12")
    assert v["thread"]["tag"] == "study"
    assert v["thread"]["target_minutes"] >= 180
    assert v["thread"]["est_segments"] > 2


# ---------------------------------------------------------------- #4 全局 _chosen 污染

def test_candidates_does_not_mutate_global_activity_or_leak_previous_choice():
    st = ti.new_state()
    st.self_state.interests = {"画画": 0.2, "看新闻": 0.9}
    st.self_state.top_interests = lambda n: [("画画", 0.2), ("看新闻", 0.9)]
    c1 = ti.ctx(minutes=90)
    c1._hobby_interest = ("看新闻", 0.9)
    ranked1 = intent.candidates(st, c1)
    s1 = next(score for a, score, *_ in ranked1 if a.tag == "hobby")

    hobby_act = intent.activity_of("hobby")
    assert not hasattr(hobby_act, "_chosen"), "candidates 不许往全局 Activity 写 _chosen"

    c2 = ti.ctx(minutes=90)
    c2._hobby_interest = None
    ranked2 = intent.candidates(st, c2)
    s2 = next(score for a, score, *_ in ranked2 if a.tag == "hobby")
    # 第二轮 chosen=None 应按 top[0]「画画」0.2 给分，而不是吃上一轮残留的 0.9
    assert s1 - s2 == pytest.approx(0.40 * (0.9 - 0.2), abs=1e-6)
    assert intent._thread_title_for(st, hobby_act, random.Random(1), interest="看新闻") != "手头那件自己的事"


# ---------------------------------------------------------------- #5 线程分享阈值与去重

def test_share_thread_near_done_only_above_85pct_and_once_per_day():
    st = ti.new_state()
    now = datetime(2026, 12, 12, 15, 0, 0)
    intent._save_threads(st, [{
        "id": "t-m", "tag": "hobby", "title": "那个没拼完的模型", "status": "active",
        "progress": 0.61, "segments": 3, "target_minutes": 900, "minutes": 540,
    }])
    got = [i for i in share.candidates(st, [], now=now) if i.kind == "thread"]
    assert got == [], "61% 进度不许再说「快要弄完了」"

    st.evolution[intent.STORE_KEY]["threads"][0]["progress"] = 0.3
    st.evolution[intent.STORE_KEY]["threads"][0]["interrupted"] = True
    interrupted = [i for i in share.candidates(st, [], now=now) if i.kind == "thread"]
    assert len(interrupted) == 1
    assert "还差一点" not in interrupted[0].fact

    st.evolution[intent.STORE_KEY]["threads"][0]["progress"] = 0.88
    st.evolution[intent.STORE_KEY]["threads"][0]["interrupted"] = False
    near = [i for i in share.candidates(st, [], now=now) if i.kind == "thread"]
    assert len(near) == 1 and "快要弄完了" in near[0].fact
    intent.mark_thread_shared(st, "t-m", "near_done", now.date())
    assert [i for i in share.candidates(st, [], now=now) if i.kind == "thread"] == []
    # 跨天后恢复可再提
    tomorrow = now + timedelta(days=1)
    assert len([i for i in share.candidates(st, [], now=tomorrow) if i.kind == "thread"]) == 1


def test_maybe_speak_never_repeats_same_thread_fallback_or_spams_planner(monkeypatch):
    # 1) planner 通道开：88% 模型线程递过 1 次趋势后，当天不再重复递同一线程
    now = datetime(2026, 12, 12, 10, 0, 0)
    p1, _ = ta.make_plugin(monkeypatch, now=now, adaptive=False, planner_trigger=True)
    intent._save_threads(p1.world.state, [{
        "id": "t-model", "tag": "hobby", "title": "那个没拼完的模型", "status": "active",
        "progress": 0.88, "segments": 4, "target_minutes": 900, "minutes": 780,
    }])
    for minute in range(0, 600, 1):
        p1._last_attempt_at = 0.0
        p1._pending_trend = None
        cur = now + timedelta(minutes=minute)
        asyncio.run(p1._maybe_speak(cur, []))
    assert len(p1.triggers) == 1, "同一进度线程一天只递一次趋势，实际递了 %d 次" % len(p1.triggers)
    assert p1.sent == []

    # 2) planner 不开 + LLM 关：走 fallback 也只发 1 条，不会一天 5 条一字不差
    p2, _ = ta.make_plugin(monkeypatch, now=now, adaptive=False, planner_trigger=False)
    intent._save_threads(p2.world.state, [{
        "id": "t-model", "tag": "hobby", "title": "那个没拼完的模型", "status": "active",
        "progress": 0.88, "segments": 4, "target_minutes": 900, "minutes": 780,
    }])
    for minute in range(0, 600, 30):
        cur = now + timedelta(minutes=minute)
        asyncio.run(p2._maybe_speak(cur, []))
    assert len(p2.sent) == 1 and len({t for t, _ in p2.sent}) == 1


# ---------------------------------------------------------------- 随拍方案 B 集成

def _photo_plugin(monkeypatch, **kw):
    kw.setdefault("planner_trigger", True)
    p, box = ta.make_plugin(monkeypatch, adaptive=False, **kw)
    p.config.photo = SimpleNamespace(
        enabled=True, daily_limit=2, min_gap_minutes=90,
        use_self_reference=True, selfie_chance=0,
    )
    p._photo_probe_done = True
    p._photo_probe_ok = True
    p._photo_last_at = 0.0
    return p


def _free_ev(text, tag="scroll", at="2026-12-12T15:20:00"):
    return SimpleNamespace(text=text, weight=1.0, valence=0.3, at=at,
                           meta={"free_time": True, "intent_tag": tag})


def test_photo_plan_b_goes_to_planner_with_draw_hint_and_sends_no_bare_image_or_text(monkeypatch):
    now = datetime(2026, 12, 12, 15, 30, 0)
    p = _photo_plugin(monkeypatch, now=now)
    ev = _free_ev("刷完标题又点进去看了几篇新闻，看得眼睛有点酸")

    api_calls = []
    async def api_call(method, **kwargs):
        api_calls.append((method, kwargs))
        raise AssertionError("方案 B 下学生侧不应直接调用绘图插件 RPC 出图")
    p.ctx.api = SimpleNamespace(call=api_call)
    p.ctx.send.image = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("学生侧不应直发图片"))

    asyncio.run(p._maybe_speak(now, [ev]))
    assert len(p.triggers) == 1
    trig = p.triggers[0]
    assert trig["intent"] == "share"
    assert "draw" in trig["reason"]
    assert "绝不要声称" in trig["reason"]
    assert "新闻" in trig["reason"]
    assert p.sent == [], "planner 通道递出去后学生侧不要再补一条硬编码文字"
    assert p._photo_ledger()["count"] == 1
    assert api_calls == []

    # 紧接着再 tick 一次：同日同一事件不重复递随拍，普通趋势也不再冒充随拍
    p._pending_trend = None
    p._last_attempt_at = 0.0
    asyncio.run(p._maybe_speak(now + timedelta(minutes=1), [ev]))
    for t in p.triggers[1:]:
        assert "随拍分享趋势" not in t["reason"]


def test_photo_plan_b_no_fake_fallback_when_planner_unavailable_or_declines(monkeypatch):
    now = datetime(2026, 12, 12, 15, 30, 0)
    ev = _free_ev("傍晚在楼下看到特别好看的晚霞")

    # planner 触发返回失败 + LLM 关闭 → 宁可一句话不说，也不发「给你拍了张照」的假文字
    p = _photo_plugin(monkeypatch, now=now)
    async def reject(**kwargs):
        return {"success": False, "queued": False}
    p.ctx.maisaka.proactive.trigger = reject
    asyncio.run(p._maybe_speak(now, [ev]))
    assert p.sent == []
    assert p._photo_ledger()["count"] == 0

    # planner_trigger=False：不产生随拍冲动，只退回普通事件文本
    p2 = _photo_plugin(monkeypatch, now=now, planner_trigger=False)
    asyncio.run(p2._maybe_speak(now, [ev]))
    assert p2._photo_ledger()["count"] == 0
    for text, _ in p2.sent:
        assert "拍了" not in text and "照片" not in text and "draw" not in text


def test_photo_plan_b_respects_voice_gate_quiet_and_photo_limits(monkeypatch):
    ev = _free_ev("刚做完手工，桌上摆着一地零件")

    # 主动发言总开关关掉：不递随拍
    now1 = datetime(2026, 12, 12, 15, 30, 0)
    p1 = _photo_plugin(monkeypatch, now=now1)
    p1.config.voice.proactive_enabled = False
    asyncio.run(p1._maybe_speak(now1, [ev]))
    assert p1.triggers == [] and p1.sent == []

    # 睡觉时段：不递随拍
    night = datetime(2026, 12, 12, 23, 30, 0)
    p2 = _photo_plugin(monkeypatch, kind="sleep", now=night)
    asyncio.run(p2._maybe_speak(night, [ev]))
    assert p2.triggers == [] and p2.sent == []

    # 每日随拍上限 1：第一次递出后，间隔到了也不再递第二次随拍趋势
    p3 = _photo_plugin(monkeypatch, now=now1)
    p3.config.photo.daily_limit = 1
    asyncio.run(p3._maybe_speak(now1, [_free_ev("第一件事")]))
    assert p3._photo_ledger()["count"] == 1
    later = now1 + timedelta(minutes=120)
    p3._pending_trend = None
    p3._last_attempt_at = 0.0
    p3.world.state.needs.mood = 0.5  # 避免 state 冲动干扰
    intent.record_said(p3.world.state, "前一句话", "测试", later.isoformat(), later.date())
    p3.world.state.evolution["intent"]["said"]["count"] = 0  # 只测 photo 配额，不卡 voice 日上限
    p3.world.state.evolution["intent"]["said"]["last_at"] = ""
    p3.config.voice.min_gap_minutes = 0
    asyncio.run(p3._maybe_speak(later, [_free_ev("第二件事", at=later.isoformat())]))
    assert p3._photo_ledger()["count"] == 1
    assert all("随拍分享趋势" not in t["reason"] for t in p3.triggers[1:])

    # 最小间隔 90 分钟：30 分钟后的第二件事不递随拍趋势
    p4 = _photo_plugin(monkeypatch, now=now1)
    asyncio.run(p4._maybe_speak(now1, [_free_ev("第一件事")]))
    later30 = now1 + timedelta(minutes=30)
    imp = asyncio.run(p4._photo_impulse(later30, [_free_ev("第二件事", at=later30.isoformat())]))
    assert imp is None


def test_photo_probe_negative_result_not_cached_forever(monkeypatch):
    now = datetime(2026, 12, 12, 15, 30, 0)
    p = _photo_plugin(monkeypatch, now=now)
    # make_plugin 以独立包名加载 plugin.py，需补到该模块实际引用的 drawing_bridge 上
    drawing_bridge = sys.modules[type(p).__module__].drawing_bridge
    ev = _free_ev("刚看到窗外云特别好看")
    results = [False, True]
    calls = []

    async def fake_available(ctx):
        calls.append(1)
        return results.pop(0)

    monkeypatch.setattr(drawing_bridge, "available", fake_available)
    p._photo_probe_done = False
    p._photo_probe_ok = False
    p._photo_probe_at = 0.0

    first = asyncio.run(p._photo_impulse(now, [ev]))
    assert first is None and len(calls) == 1
    # 120 秒内复用负缓存，不每个 tick 都打 RPC
    second = asyncio.run(p._photo_impulse(now + timedelta(seconds=30), [ev]))
    assert second is None and len(calls) == 1
    # 超过 120 秒 TTL 后重新探测：用户后来配好了模型/开关也能自动接上，无需重启或改配置
    p._photo_probe_at -= 200
    third = asyncio.run(p._photo_impulse(now + timedelta(seconds=200), [ev]))
    assert third is not None and len(calls) == 2


def test_photo_selfie_hint_uses_reference_options_not_top_level(monkeypatch):
    now = datetime(2026, 12, 12, 15, 30, 0)
    p = _photo_plugin(monkeypatch, now=now)
    p.config.photo.selfie_chance = 100
    ev = _free_ev("刚出门看到晚霞太好看了")
    imp = asyncio.run(p._photo_impulse(now, [ev]))
    assert imp is not None
    assert 'reference_options' in imp.hint
    assert '"self_reference": "required"' in imp.hint
