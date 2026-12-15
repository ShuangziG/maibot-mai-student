# -*- coding: utf-8 -*-
"""重开一局：旧档进 archive/、新种子生效、名单按当前难度重摇。"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import clock, store  # noqa: E402
from core.models import WorldState  # noqa: E402
from core.world import SimWorld  # noqa: E402


def _seed_state(tmp_path, difficulty="normal"):
    st = WorldState()
    st.meta.seed = 123456
    st.meta.difficulty = difficulty
    now = datetime(2026, 12, 7, 7, 0)
    st.meta.created_at = now.isoformat()
    st.meta.last_tick = now.isoformat()
    st.career.semester_start = now.date().isoformat()
    st.vitae.ensure_all()
    store.save_state(st, tmp_path, backup=False)
    return st


def test_clear_state_archives_instead_of_deleting(tmp_path):
    """重开一局不能丢数据：旧 state.json 必须出现在 archive/ 里。"""
    _seed_state(tmp_path)
    assert (tmp_path / store.STATE_FILE).exists()

    store.clear_state(tmp_path)

    assert not (tmp_path / store.STATE_FILE).exists(), "旧档应该被挪走"
    archived = list((tmp_path / "archive").glob("state-*.json"))
    assert len(archived) == 1, "旧档必须留在 archive/，不能删"
    raw = json.loads(archived[0].read_text(encoding="utf-8"))
    assert raw["meta"]["seed"] == 123456, "归档内容应是重开之前那一局"


def test_rebuilt_world_rerolls_roster_by_difficulty(tmp_path):
    """重建后名单按当前难度重摇：走读没有宿管，住宿才有。"""
    for difficulty, expect_warden in (("normal", False), ("hard", True)):
        d = tmp_path / difficulty
        d.mkdir()
        _seed_state(d, difficulty)
        store.clear_state(d)

        st = WorldState()
        st.meta.seed = 777
        st.meta.difficulty = difficulty
        now = datetime(2026, 12, 7, 7, 0)
        st.meta.created_at = now.isoformat()
        st.meta.last_tick = now.isoformat()
        st.career.semester_start = now.date().isoformat()
        st.vitae.ensure_all()
        world = SimWorld(st, seed=777)
        world.ensure_roster()

        roles = [n.role for n in st.npcs]
        assert ("宿管" in roles) is expect_warden, (difficulty, roles)
        assert clock.is_boarding(difficulty) is expect_warden


def test_home_place_follows_boarding():
    assert clock.home_place("easy") == "家"
    assert clock.home_place("normal") == "家"
    assert clock.home_place("hard") == "宿舍"
