# -*- coding: utf-8 -*-
"""AI 周边小垃圾（12 模型娘 + 橘子萨卡班甲鱼 × 手办/吧唧/亚克力挂件）与文字描述随拍生图。"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TESTS = ROOT / "tests"
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from core.models import WorldState  # noqa: E402
from sim import stuff  # noqa: E402
from interfaces import drawing_bridge, trend  # noqa: E402
from voice import share as share_mod  # noqa: E402
import test_activity_rhythm as ta  # noqa: E402

NOW = datetime(2026, 12, 26, 15, 30)


def _merch_items():
    return [t for t in stuff.TRINKETS if t.form]


def test_pool_keeps_original_26_and_appends_13x3_merch():
    assert stuff.TRINKETS[0].key == "capybara_mokugyo"
    assert len(stuff.TRINKETS[:26]) == 26 and all(not t.form for t in stuff.TRINKETS[:26])

    merch = _merch_items()
    assert len(merch) == 39
    assert len(stuff.TRINKETS) == 65
    assert len({t.key for t in stuff.TRINKETS}) == 65
    assert len({t.short for t in merch}) == 39
    assert len(merch) == len({t.key for t in merch})
    assert len(stuff.TRINKET_BY_KEY) == 65

    assert len(stuff.MERCH_ROLES) == 13
    forms = {t.form for t in merch}
    assert forms == {"手办", "吧唧", "亚克力挂件"}
    for form in forms:
        assert sum(1 for t in merch if t.form == form) == 13

    for t in merch:
        assert t.appearance and len(t.appearance) >= 20
        assert t.price > 0
        assert t.blind is False
        # 不放裸「豆包」二字，防止买吃的豆包误绑周边玩偶
        if "豆包" in t.name:
            assert "豆包" not in t.keywords


def test_trinket_photo_prompt_embeds_appearance_and_material():
    badge = stuff.TRINKET_BY_KEY["merch_deepseek_badge"]
    acrylic = stuff.TRINKET_BY_KEY["merch_qwen_acrylic"]
    figurine = stuff.TRINKET_BY_KEY["merch_orange_fish_figurine"]

    p_badge = stuff.trinket_photo_prompt(badge)
    assert badge.appearance in p_badge and "马口铁" in p_badge and "吧唧" in p_badge
    p_acr = stuff.trinket_photo_prompt("merch_qwen_acrylic")
    assert acrylic.appearance in p_acr and "亚克力" in p_acr and "珠链" in p_acr
    p_fig = stuff.trinket_photo_prompt(figurine)
    assert figurine.appearance in p_fig and "PVC" in p_fig and "绿柄" in p_fig

    assert stuff.trinket_photo_prompt("not_a_key") == ""
    # 普通无 form 的老摆件也能退回名字生成描述
    assert "卡皮巴拉" in stuff.trinket_photo_prompt(stuff.TRINKETS[0])


def test_gift_promise_matches_exact_form_and_respects_pitfalls():
    st = WorldState()
    cases = [
        ("送你一个千问的吧唧", "merch_qwen_badge"),
        ("我给你买个千问大小姐手办吧", "merch_qwen_figurine"),
        ("给你买个 DeepSeek 亚克力挂件", "merch_deepseek_acrylic"),
        ("给你买个deepseek的吧唧", "merch_deepseek_badge"),
        ("送你一个gpt手办", "merch_gpt_figurine"),
        ("给你买个gpt的吧唧", "merch_gpt_badge"),
        ("送你一个豆包娘的挂件", "merch_doubao_acrylic"),
        ("给你买个橘子萨卡班甲鱼吧唧", "merch_orange_fish_badge"),
        ("送你一枚萨卡班甲鱼的钥匙扣", "merch_orange_fish_acrylic"),
    ]
    for text, expected_key in cases:
        hit = stuff.match_gift_promise(text, st)
        assert hit is not None and hit["kind"] == "trinket", text
        assert hit["key"] == expected_key, (text, hit["key"])

    # 买吃的豆包不误绑周边玩偶；否定句不绑；模糊指代仍走心愿单
    assert stuff.match_gift_promise("给你买个豆包吃", st) is None
    assert stuff.match_gift_promise("不给你买千问的吧唧", st) is None


def test_commit_trinket_and_promise_tag_photo_trinket_only_when_placed():
    st = WorldState()
    st.needs.money = 800.0
    stuff.maintenance(st, NOW, ratio=0.25)
    item = stuff.TRINKET_BY_KEY["merch_deepseek_figurine"]
    quote = stuff.quote_purchase(st, item.price)
    stuff.pay_for(st, quote)
    res = stuff.commit_trinket(st, item, NOW, __import__("random").Random(1),
                               quote=quote, place_label="宿舍")
    assert res["placed"] is True
    ev = st.recent[-1]
    assert ev["meta"]["photo_trinket"] == item.key
    assert ev["meta"]["stuff_talk_id"] == res["talk_id"]

    found = stuff.recent_photo_trinkets(st, NOW + timedelta(minutes=10))
    assert len(found) == 1 and found[0]["key"] == item.key
    assert found[0]["talk_id"] == res["talk_id"]
    # 超过 60 分钟时效后不硬翻旧周边随拍
    assert stuff.recent_photo_trinkets(st, NOW + timedelta(minutes=61)) == []

    # 普通通用小垃圾不打 photo_trinket 标记
    st2 = WorldState()
    st2.needs.money = 800.0
    stuff.maintenance(st2, NOW, ratio=0.25)
    g = stuff.TRINKETS[0]
    q2 = stuff.quote_purchase(st2, g.price)
    stuff.pay_for(st2, q2)
    stuff.commit_trinket(st2, g, NOW, __import__("random").Random(1), quote=q2, place_label="宿舍")
    assert "photo_trinket" not in st2.recent[-1]["meta"]


def test_pick_photo_event_and_build_prompt_trinket_branch():
    key = "merch_glm_badge"
    ev = SimpleNamespace(text="在宿舍把新买的GLM狐耳娘吧唧摆上书桌角落了",
                         at=NOW.isoformat(), meta={"photo_trinket": key, "stuff": True})
    picked = drawing_bridge.pick_photo_event([ev])
    assert picked == ("trinket:" + key, ev.text)

    desc, is_selfie = drawing_bridge.build_prompt(picked[0], picked[1], roll=0.0, selfie_chance=1.0)
    assert is_selfie is False
    assert stuff.TRINKET_BY_KEY[key].appearance in desc


def _make_photo_ready_plugin(monkeypatch):
    now = NOW
    p, _ = ta.make_plugin(monkeypatch, adaptive=False, now=now)
    p.config.photo = SimpleNamespace(
        enabled=True, daily_limit=2, min_gap_minutes=90,
        use_self_reference=True, selfie_chance=100,  # 拉满自拍概率验证周边特写绝不画她自己
    )
    p.config.proactive_enabled = True
    p.config.share_threshold = 0.55
    p._photo_probe_done = True
    p._photo_probe_ok = True
    p._photo_last_at = 0.0
    return p


def test_photo_impulse_uses_exact_merch_text_and_never_selfie(monkeypatch):
    p = _make_photo_ready_plugin(monkeypatch)
    st = p.world.state
    st.needs.money = 800.0
    stuff.maintenance(st, NOW, ratio=0.25)
    item = stuff.TRINKET_BY_KEY["merch_qwen_acrylic"]
    q = stuff.quote_purchase(st, item.price)
    stuff.pay_for(st, q)
    res = stuff.commit_trinket(st, item, NOW - timedelta(minutes=2), __import__("random").Random(2),
                               quote=q, place_label="宿舍")

    imp = asyncio.run(p._photo_impulse(NOW, []))
    assert imp is not None and imp.kind == "photo"
    assert imp.ref_id == res["talk_id"]
    # 完整外观文字描述原样进入递 planner 的 reason（含 hint 中 draw 调用指示）
    reason = trend.trigger_reason(imp.why, imp.fact) + imp.hint
    assert item.appearance in reason
    assert "亚克力平面挂件" in reason and "珠链" in reason
    assert "draw" in imp.hint and "不画她自己" in imp.hint
    assert "直接以本段「画面特写描述」里的文字为准" in imp.hint
    assert "自拍" not in imp.fact


def test_maybe_speak_merges_merch_talk_and_marks_spoken(monkeypatch):
    p = _make_photo_ready_plugin(monkeypatch)
    st = p.world.state
    st.needs.money = 800.0
    stuff.maintenance(st, NOW, ratio=0.25)
    item = stuff.TRINKET_BY_KEY["merch_minimax_badge"]
    q = stuff.quote_purchase(st, item.price)
    stuff.pay_for(st, q)
    res = stuff.commit_trinket(st, item, NOW - timedelta(minutes=1), __import__("random").Random(3),
                               quote=q, place_label="宿舍")

    monkeypatch.setattr(share_mod, "gate", lambda *a, **k: None)
    monkeypatch.setattr(p, "_attempt_ready", lambda *a, **k: True)
    asyncio.run(p._maybe_speak(NOW, []))

    assert len(p.triggers) == 1
    trig = p.triggers[0]
    assert trig["intent"] == "share"
    assert item.appearance in trig["reason"] and "draw" in trig["reason"]
    assert "马口铁吧唧" in trig["reason"]
    # 只递一条合并后的随拍趋势，不另发文字；对应 stuff 说话队列已销账，照片账本记一次
    assert p.sent == []
    assert p._photo_ledger()["count"] == 1
    # mark_talked 会把已处理的条目从待说队列里移除（不是留着标 spoken）
    remaining_ids = {r["id"] for r in stuff.ledger(st, create=False)["talk"]}
    assert res["talk_id"] not in remaining_ids
