# -*- coding: utf-8 -*-
"""WebUI 日程列表（ui.schedule）单测：窗口、状态、空态、坏数据都不许炸。

跑法：
    cd plugin/maibot-student-life
    python -B -m pytest tests/test_webui_schedule.py -q
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from core import clock, engine as eng_mod
from core import rhythm as rhythm_mod
from core.models import WorldState
from interfaces import webui as webui_mod

T0 = datetime(2026, 9, 7, 6, 0)          # 学期第一个周一 06:00
SEMESTER_START = "2026-09-07"


# ---------------------------------------------------------------- 装夹

def new_state(difficulty: str = "normal", seed: int = 12345,
              evening: str = clock.EVENING_SCHOOL) -> WorldState:
    state = WorldState()
    state.meta.seed = seed
    state.meta.difficulty = difficulty
    state.career.semester_start = SEMESTER_START
    state.career.day_no = 1
    state.career.week_no = 1
    state.meta.last_tick = T0.isoformat()
    # 这一组测的是「在校那段」的日程表，所以把放学后的安排钉成照制度上晚自习；
    # 放学就回家的那一版见 test_loose_evening_*.py。
    rhythm_mod.record(state, T0.date(), evening=evening)
    return state


def snap_at(**kwargs) -> dict:
    """真引擎快照：kwargs 是相对 T0 的时间偏移。"""
    return eng_mod.Engine(new_state()).snapshot(T0 + timedelta(**kwargs))


class _World:
    """_ui_extra 只用到 state / hooks / seed 这几个属性。"""

    def __init__(self, state: WorldState) -> None:
        self.state = state
        self.seed = state.meta.seed
        self.hooks = None


def row(**over) -> dict:
    base = {"id": "x", "name": "节", "start": "08:00", "end": "08:45",
            "kind": "class", "done": False, "current": False, "subject": None}
    base.update(over)
    return base


# ---------------------------------------------------------------- _minutes_of

def test_minutes_of_accepts_common_forms():
    assert webui_mod._minutes_of("07:40") == 7 * 60 + 40
    assert webui_mod._minutes_of("7:40") == 7 * 60 + 40
    assert webui_mod._minutes_of("24:00") == 24 * 60
    assert webui_mod._minutes_of("08:00:00") == 8 * 60


@pytest.mark.parametrize("bad", ["", None, "abc", ":", "x:y", "08"])
def test_minutes_of_never_raises(bad):
    assert webui_mod._minutes_of(bad) in (None, 8 * 60)


# ---------------------------------------------------------------- 窗口

def test_full_day_starts_at_midnight_and_keeps_duty_and_evening_slots():
    """教学日：完整保留 00:00 起的全天时段，值日之后还有回家、在家和睡前自由。"""
    rows = webui_mod._schedule_rows(snap_at(hours=9))
    assert rows, "教学日必须有日程行"
    assert rows[0]["start"] == "00:00" and rows[-1]["end"] == "23:58"
    duty = next(r for r in rows if r["name"] == "值日扫除")
    assert duty["start"] == "21:40" and duty["end"] == "21:55"
    assert any(r["start"] >= "22:00" for r in rows), "放学后的晚间不能截掉"
    assert all(r["kind"] != "sleep" for r in rows), "只省略整夜睡眠，不省略晚间生活"


def test_window_falls_back_to_whole_day_without_class_or_study():
    """周末没有正课/自习：退回整段非睡眠时段，不能给出空列表。"""
    snap = {
        "now": {"at": "2026-09-12T10:00:00", "left_minutes": 30},
        "today": {"timeline": [
            row(id="sleep", name="睡眠", start="00:00", end="08:30", kind="sleep", done=True),
            row(id="breakfast", name="早饭", start="08:30", end="09:30", kind="meal"),
            row(id="free_am", name="自由", start="09:30", end="11:30", kind="free", current=True),
            row(id="lunch", name="午餐", start="11:30", end="12:30", kind="meal"),
            row(id="sleep_late", name="睡眠", start="23:00", end="24:00", kind="sleep"),
        ]},
    }
    rows = webui_mod._schedule_rows(snap)
    assert [r["name"] for r in rows] == ["早饭", "自由", "午餐"]
    assert rows[1]["status"] == "now" and rows[1]["left_min"] == 30
    assert rows[0]["status"] == "todo"


# ---------------------------------------------------------------- 状态

def test_status_and_left_minutes_come_from_timeline():
    snap = snap_at(hours=9)                     # 09:00 = 大课间·大课间·跑操（08:45-09:05）进行中
    rows = webui_mod._schedule_rows(snap)
    st = [r["status"] for r in rows]
    assert st.count("now") == 1
    assert st[0] == "done" and st[-1] == "todo"
    now_row = next(r for r in rows if r["status"] == "now")
    assert now_row["left_min"] == snap["now"]["left_minutes"]
    assert all(r["left_min"] == 0 for r in rows if r["status"] != "now")


def test_what_is_subject_for_class_and_activity_otherwise():
    rows = webui_mod._schedule_rows(snap_at(hours=9))
    by_name = {r["name"]: r for r in rows}
    first = by_name["第一节"]
    assert first["what"] == first["subject"] and first["subject"]
    assert by_name["午餐"]["what"] == "吃饭"
    assert by_name["午休"]["what"] == "休息"
    # 时段名里带具体活儿时用具体活儿，不用 kind 的泛称
    assert by_name["大课间·跑操"]["what"] == "跑操"
    assert by_name["值日扫除"]["what"] == "扫除"
    assert by_name["课间"]["what"] == "课间休息"


def test_compact_flags_only_short_breaks():
    rows = webui_mod._schedule_rows(snap_at(hours=9))
    compact = [r for r in rows if r["compact"]]
    assert compact and all(r["minutes"] <= 10 for r in compact)
    assert all(r["minutes"] > 10 for r in rows if not r["compact"])


# ---------------------------------------------------------------- 空态 / 坏数据

def test_empty_timeline_gives_empty_rows_and_span():
    assert webui_mod._schedule_rows({}) == []
    assert webui_mod._schedule_rows({"today": {"timeline": []}}) == []
    assert webui_mod._schedule_span([]) == {}


def test_garbage_rows_do_not_raise_and_have_no_nan():
    snap = {"now": {"left_minutes": None}, "today": {"timeline": [
        {"kind": "class"},                                  # 什么都没给
        {"kind": "study", "start": "oops", "end": "08:00"},  # 时间非法
        {"kind": "break", "start": "08:00", "end": "08:10", "current": True},
        "not-a-dict",
    ]}}
    rows = webui_mod._schedule_rows(snap)
    assert len(rows) == 3
    assert all(r["minutes"] == 0 or r["minutes"] > 0 for r in rows)
    assert rows[0]["what"] == "上课" and rows[1]["what"] == "自习"
    assert json.dumps(rows, ensure_ascii=False) and "NaN" not in json.dumps(rows)


# ---------------------------------------------------------------- 端到端：_ui_extra

def test_ui_extra_ships_schedule_with_span():
    state = new_state()
    snap = eng_mod.Engine(state).snapshot(T0 + timedelta(hours=9))
    extra = webui_mod._ui_extra(_World(state), snap)
    assert isinstance(extra["schedule"], list) and extra["schedule"]
    span = extra["schedule_span"]
    assert span["start"] == "00:00" and span["end"] == "23:58"
    assert span["count"] == len(extra["schedule"])
    assert span["done"] >= 1 and span["current"]
    # 数据契约没被改：today 仍然是那三个键
    assert set(snap["today"]) <= {"events", "timeline", "meals"}
    json.dumps(extra, ensure_ascii=False)


def test_ui_extra_schedule_is_json_safe_for_every_difficulty():
    for difficulty in ("easy", "normal", "hard"):
        state = new_state(difficulty)
        snap = eng_mod.Engine(state).snapshot(T0 + timedelta(hours=8, minutes=20))
        extra = webui_mod._ui_extra(_World(state), snap)
        text = json.dumps(extra, ensure_ascii=False)
        assert "NaN" not in text and "Infinity" not in text
        assert extra["schedule"], "%s 档不该给空日程" % difficulty
        subj = [r["subject"] for r in extra["schedule"] if r["kind"] == "class"]
        assert any(subj), "%s 档正课必须有科目名" % difficulty
