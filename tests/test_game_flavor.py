# -*- coding: utf-8 -*-
"""定向导入的《中国式家长》语料：数据完整性、确定性与消费层行为。"""
from __future__ import annotations

import random
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.models import WorldState  # noqa: E402
from sim import game_flavor as gf  # noqa: E402
from sim import game_flavor_data as D  # noqa: E402


def _state(seed: int = 20261212) -> WorldState:
    st = WorldState()
    st.meta.seed = seed
    return st


def _npc(npc_id: str = "mom", name: str = "妈妈", role: str = "妈妈") -> SimpleNamespace:
    return SimpleNamespace(id=npc_id, name=name, role=role, gender="f",
                           closeness=0.6, conflict_level=0, debt=0.0, last_interact="")


def test_data_counts_and_shape():
    assert len(D.DIARIES) == 40
    assert len(D.QUOTES) == 25
    assert len(D.TRAITS) == 18
    assert len(D.PARENT_STYLES) == 5
    assert len(D.HOME_SPORTS) == 6
    for row in D.DIARIES:
        assert row["title"] and row["text"] and int(row["id"]) > 0
    for row in D.TRAITS:
        assert row["name"] and row["desc"]
    for row in D.PARENT_STYLES:
        assert row["name"] and row["desc"]
        assert row["facereward"] and row["work"] and row["task"]


def test_parent_style_is_stable_and_remembered():
    st = _state()
    first = gf.parent_style(st)
    assert st.evolution[gf.FAMILY_KEY]["style_id"] == first["id"]
    for other_seed in range(10):
        again = gf.parent_style(_state(other_seed), remember=False)
        assert again["id"] == gf.parent_style(_state(other_seed))["id"]
    assert gf.family_view(st)["name"] == first["name"]
    assert gf.parent_style(st)["id"] == first["id"]


def test_parent_line_uses_style_slot():
    st = _state(7)
    style = gf.parent_style(st)
    r = random.Random(0)
    seen = set()
    for _ in range(80):
        seen.add(gf.parent_line(st, "asked_score", r))
    assert style["task"] in seen
    assert "" in seen, "有空手而归的情况，应退回原句"
    assert gf.parent_line(st, "unknown_key", r) == ""
    r2 = random.Random(1)
    assert gf.parent_line(st, "chat", r2) in ("", style["work"])


def test_trait_of_npc_is_fixed_and_user_is_empty():
    st = _state(3)
    npc = _npc()
    trait = gf.trait_of(st, npc)
    assert trait["name"] in gf.TRAIT_BIAS
    assert gf.trait_of(st, npc) == trait
    user = gf.trait_of(st, SimpleNamespace(id="user"))
    assert user == {"name": "", "desc": ""}
    assert gf.trait_weight(st, SimpleNamespace(id="user"), True) == 1.0
    neg = gf.trait_weight(st, npc, True)
    pos = gf.trait_weight(st, npc, False)
    assert (neg > 1.0 and pos < 1.0) or (neg < 1.0 and pos > 1.0)


def test_quote_is_deterministic_per_day():
    st = _state()
    q1 = gf.quote_for(st, "2026-12-15")
    q2 = gf.quote_for(st, "2026-12-15")
    assert q1 == q2 and q1["text"]
    texts = {gf.quote_for(st, "2026-12-%02d" % d)["text"] for d in range(1, 31)}
    assert len(texts) > 1


def test_observe_unlocks_once_per_day_and_cycles():
    st = _state()
    r = random.Random(42)
    first = gf.observe(st, "study", r, day="2026-12-15")
    assert first and first["title"] and first["text"]
    again = gf.observe(st, "study", r, day="2026-12-15")
    assert again["id"] == first["id"]
    assert len(st.evolution[gf.STORE_KEY]["diary_seen"]) == 1
    ids = {first["id"]}
    for i in range(2, 41):
        item = gf.observe(st, "study", r, day="2026-12-%02d" % (10 + i))
        ids.add(item["id"])
    assert len(ids) == 40, "连解锁 40 天应把全部日记看一遍"
    item = gf.observe(st, "study", r, day="2027-01-31")
    assert item["id"] in ids
    assert len(st.evolution[gf.STORE_KEY]["diary_seen"]) == 1


def test_view_is_read_only_and_safe_on_empty_state():
    st = _state()
    view = gf.view(st, "2026-12-15")
    assert view["diary"] is None and view["seen"] == 0 and view["total"] == 40
    assert view["quote"]["text"] and view["family"]["name"]
    assert gf.STORE_KEY not in st.evolution, "view 不应写状态"


def test_sports_pool_rows_fit_home_life():
    rows = gf.sports_pool()
    assert len(rows) == 6
    for tag, text, who, periods in rows:
        assert tag and text and who == ("any",)
        assert periods and all(p in ("afternoon", "evening") for p in periods)


def test_same_seed_same_flavor():
    a, b = _state(99), _state(99)
    assert gf.parent_style(a)["id"] == gf.parent_style(b)["id"]
    npc_a, npc_b = _npc(), _npc()
    assert gf.trait_of(a, npc_a) == gf.trait_of(b, npc_b)


def test_overview_exposes_game_flavor_ui():
    html = (ROOT / "webui" / "overview.html").read_text(encoding="utf-8")
    for needle in ("function notebookCard", "校园手记", "家里的画风", "p.trait"):
        assert needle in html
    win = (ROOT / "interfaces" / "webui.py").read_text(encoding="utf-8")
    assert '"notebook": notebook' in win
    assert '"family": family' in win
