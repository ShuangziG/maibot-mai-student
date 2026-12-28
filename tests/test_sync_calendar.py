# -*- coding: utf-8 -*-
"""学期与真实日期同步开关：默认关闭不动旧档；开启后按真实日期对齐学期/周次，寒假跟春节走。"""
from __future__ import annotations

import importlib
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
import test_stuff as ts_mod

plugin_mod = ts_mod.plugin_mod
_pkg = plugin_mod.__package__
cal = importlib.import_module(_pkg + ".core.calendar")
eng_mod = importlib.import_module(_pkg + ".core.engine")
models = importlib.import_module(_pkg + ".core.models")
cfg_mod = importlib.import_module(_pkg + ".config")


@pytest.fixture(autouse=True)
def _reset_flag():
    yield
    cal.set_sync_calendar(False)


def _st(grade=2, term=1, start="2026-12-28", week=1, day_no=1, stage="senior"):
    st = models.WorldState()
    st.meta.seed = 7
    st.career.stage = stage
    st.career.grade = grade
    st.career.term = term
    st.career.semester_start = start
    st.career.week_no = week
    st.career.day_no = day_no
    return st


def test_config_default_is_off_for_safe_upgrade():
    assert cfg_mod.WorldSection().sync_calendar is False


def test_flag_off_keeps_original_calendar_rules():
    cal.set_sync_calendar(False)
    st = _st()
    assert cal.autumn_start(2026) == date(2026, 9, 7)
    assert cal.spring_start(2027) == date(2027, 3, 1)
    assert cal.holiday_name(date(2027, 1, 24)) is None
    assert cal.holiday_name(date(2027, 1, 25)) == "寒假"
    assert cal.winter_vacation_begin(2027) == date(2027, 1, 25)
    assert cal.sync_career_to_date(st, date(2026, 12, 29)) is False
    assert st.career.week_no == 1 and st.career.semester_start == "2026-12-28"


def test_sync_mode_school_starts_and_cny_winter_breaks():
    cal.set_sync_calendar(True)
    # 秋季 9/1 开学，逢周末顺延；2026-09-01 周二不再推到 9/7
    assert cal.autumn_start(2026) == date(2026, 9, 1)
    assert cal.autumn_start(2024) == date(2024, 9, 2)   # 9/1 周日 -> 9/2 周一
    assert cal.autumn_start(2029) == date(2029, 9, 3)   # 9/1 周六 -> 9/3 周一
    assert cal.semester_start_for(date(2026, 12, 29)) == date(2026, 9, 1)

    # 2027 春节 2/6：寒假 1/23～2/21（初一下午前 14 天起，元宵节 2/20 后），2/22 周一开学
    assert cal.lunar_new_year(2027) == date(2027, 2, 6)
    assert cal.holiday_name(date(2027, 1, 22)) is None
    assert cal.holiday_name(date(2027, 1, 23)) == "寒假"
    assert cal.holiday_name(date(2027, 2, 21)) == "寒假"
    assert cal.holiday_name(date(2027, 2, 22)) is None
    assert cal.spring_start(2027) == date(2027, 2, 22)
    assert cal.is_school_day(date(2027, 2, 22)) is True
    assert cal.holiday_phase(date(2027, 2, 21)) == cal.HOLIDAY_WINDDOWN

    # 2026 春节 2/17（晚春节）：寒假 2/3～3/8，3/9 周一开学（不再按 3 月第一个周一 3/1）
    assert cal.lunar_new_year(2026) == date(2026, 2, 17)
    assert cal.holiday_name(date(2026, 2, 2)) is None
    assert cal.holiday_name(date(2026, 2, 3)) == "寒假"
    assert cal.holiday_name(date(2026, 3, 8)) == "寒假"
    assert cal.holiday_name(date(2026, 3, 9)) is None
    assert cal.spring_start(2026) == date(2026, 3, 9)

    # 春节表外年份（2039）优雅回退旧固定规则
    assert cal.lunar_new_year(2039) is None
    assert cal.holiday_name(date(2039, 1, 25)) == "寒假"
    assert cal.holiday_name(date(2039, 1, 24)) is None
    assert cal.spring_start(2039) == date(2039, 3, 7)


def test_sync_career_keeps_grade_and_aligns_term_week_and_winter_cap():
    cal.set_sync_calendar(True)
    st = _st(grade=2, term=1, start="2026-12-28", week=1, day_no=1)
    assert cal.sync_career_to_date(st, date(2026, 12, 29)) is True
    # 2026-09-01 -> 2026-12-29 是 119 天后 = 第 18 周第 120 天
    assert st.career.grade == 2 and st.career.term == 3
    assert st.career.label == "高二上" and cal.semester_label(st.career.term, "senior") == "高二上"
    assert st.career.semester_start == "2026-09-01"
    assert st.career.week_no == 18 and st.career.day_no == 120
    assert cal.exam_dates(st)  # 期末考日期跟着新起点重算

    # 寒假里保持「高二上」、周次封顶 20 周，不提前切下学期也不滚成 21+ 周
    assert cal.sync_career_to_date(st, date(2027, 1, 30)) is True
    assert st.career.term == 3 and st.career.grade == 2
    assert st.career.week_no == 20 and st.career.day_no == 140

    # 春季开学日切到高二下第 1 周
    cal.sync_career_to_date(st, date(2027, 2, 22))
    assert st.career.term == 4 and st.career.grade == 2 and st.career.label == "高二下"
    assert st.career.semester_start == "2027-02-22"
    assert st.career.week_no == 1 and st.career.day_no == 1

    # 跨学年也不自动升年级（保留当前年级）；大学大四不被压成大三
    cal.sync_career_to_date(st, date(2028, 9, 1))
    assert st.career.grade == 2 and st.career.term == 3
    col = _st(grade=4, term=2, stage="college")
    cal.sync_career_to_date(col, date(2026, 12, 29))
    assert col.career.grade == 4 and col.career.term == 7 and col.career.label == "大四上"


def test_advance_day_sync_mode_aligns_to_next_date_without_grade_jump():
    cal.set_sync_calendar(True)
    st = _st(grade=3, term=5, start="2027-02-22", week=20, day_no=140)
    notes = cal.advance_day(st, date(2027, 7, 5))  # 暑假前最后一天 -> 次日进夏季区间，不升年级
    assert st.career.grade == 3
    # 2027 春季 2/22 起，秋季 9/1；7/6 仍在春季学期 20 周之后
    assert st.career.semester_start == "2027-02-22"
    st2 = _st(grade=2, term=3, start="2026-09-01", week=20, day_no=136)
    cal.advance_day(st2, date(2027, 2, 21))  # 寒假的最后一天 -> 2/22 春季开学
    assert st2.career.term == 4 and st2.career.grade == 2 and st2.career.week_no == 1


def test_engine_catch_up_off_keeps_career_and_on_aligns_immediately():
    st_off = _st(grade=2, term=3, start="2026-09-07", week=16, day_no=105)
    now = datetime(2026, 12, 29, 12, 0)
    st_off.meta.last_tick = (now - timedelta(hours=1)).isoformat()
    eng_off = eng_mod.Engine(st_off, cfg={"world": {"difficulty": "normal", "sync_calendar": False}})
    eng_off.catch_up(now)
    assert st_off.career.semester_start == "2026-09-07" and st_off.career.term == 3

    st_on = _st(grade=2, term=1, start="2026-12-28", week=1, day_no=1)
    st_on.meta.last_tick = (now - timedelta(hours=1)).isoformat()
    eng_on = eng_mod.Engine(st_on, cfg={"world": {"difficulty": "normal", "sync_calendar": True}})
    eng_on.catch_up(now)
    assert cal.sync_calendar_enabled() is True
    assert st_on.career.semester_start == "2026-09-01"
    assert st_on.career.grade == 2 and st_on.career.term == 3 and st_on.career.week_no == 18


def test_plugin_hot_reload_sync_applies_and_saves_only_when_enabled():
    st = _st(grade=2, term=1, start="2026-12-28", week=1, day_no=1)
    saves = []
    inst = object.__new__(plugin_mod.MaiStudentPlugin)
    world_cfg = cfg_mod.WorldSection()
    world_cfg.sync_calendar = True
    inst.config = SimpleNamespace(world=world_cfg)
    inst.world = SimpleNamespace(state=st, cfg=None, engine=SimpleNamespace(cfg=None, _week_cache={3: ["x"]}))
    inst._save = lambda: saves.append(1)

    assert inst._sync_calendar_now(save=True) is True
    assert cal.sync_calendar_enabled() is True
    assert st.career.semester_start == "2026-09-01" and st.career.term == 3 and st.career.grade == 2
    assert saves == [1] and inst.world.engine.cfg is inst.config
    assert inst.world.engine._week_cache == {}

    # 关闭开关：不再改动 career（保持当前位置按旧规则继续滚），也不触发保存
    st.career.week_no = 18
    inst.config.world.sync_calendar = False
    assert inst._sync_calendar_now(save=True) is False
    assert cal.sync_calendar_enabled() is False
    assert st.career.semester_start == "2026-09-01" and st.career.week_no == 18
    assert saves == [1]
