# -*- coding: utf-8 -*-
"""全天日程的学段回归、模拟生活证据，以及 overview.html 的实际渲染。

不启动 MaiBot、浏览器或外部服务。后端用固定种子的真实 SimWorld 逐时推进；
前端用 Node.js 的 vm 直接执行交付页面里的渲染函数，不另抄一份展示逻辑。
"""
from __future__ import annotations

import asyncio
import copy
import html as html_mod
import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.models import WorldState
from core.world import SimWorld
from interfaces import webui as webui_mod

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
requires_node = pytest.mark.skipif(NODE is None, reason="界面脚本回归需要 Node.js")

DAY = datetime(2026, 9, 7, 23, 45)
MORNING = datetime(2026, 9, 7, 10, 0)

# 固定夹具参数与断言值。term 是累计学期（1 上、2 下、3 大二上…），不是年级。
CASES = {
    "junior": {"grade": 1, "term": 1, "major": "", "stage_label": "初中", "grade_label": "初一", "semester": "初一上"},
    "senior": {"grade": 1, "term": 1, "major": "", "stage_label": "高中", "grade_label": "高一", "semester": "高一上"},
    "college": {"grade": 2, "term": 3, "major": "计算机科学与技术", "stage_label": "大学", "grade_label": "大二", "semester": "大二上"},
}


def build_world(stage: str) -> SimWorld:
    spec = CASES[stage]
    state = WorldState()
    state.meta.seed = 12345
    state.meta.difficulty = "normal"
    state.meta.stage = stage
    state.meta.major = spec["major"]
    state.career.semester_start = "2026-09-07"
    state.career.day_no = 1
    state.career.week_no = 1
    state.career.stage = stage
    state.career.grade = spec["grade"]
    state.career.term = spec["term"]
    state.career.major = spec["major"]
    start = datetime(2026, 9, 6, 23, 30)
    state.meta.last_tick = start.isoformat()
    world = SimWorld(state)
    # 从周日深夜一路推进到周一 23:45，让引擎自己生成早餐、午晚餐、放学和晚间生活。
    for i in range(25):
        world.tick(start + timedelta(minutes=15 + i * 60), origin="test")
    return world


@pytest.fixture(scope="module")
def worlds():
    return {stage: build_world(stage) for stage in CASES}


def view(world: SimWorld, when: datetime = DAY):
    snap = world.engine.snapshot(when)
    ui = webui_mod._ui_extra(world, snap)
    return snap, ui


def row_by_id(rows, rid):
    return next(row for row in rows if row["id"] == rid)


_FALLBACK_WORDS = ("暂无具体", "暂无生活记录", "自由安排", "待定", "未记录")


def shown(rendered, value):
    """页面展示是否含这条真实文本（兼容内联 esc 的数字字符实体）。"""
    raw = str(value)
    candidates = {raw, html_mod.escape(raw, quote=True), html_mod.escape(raw, quote=False),
                  html_mod.escape(raw, quote=True).replace("&#x27;", "&#39;")}
    return any(token in rendered for token in candidates)


def assert_real_record(world, row, at=DAY, source=None):
    """已入账的行必须能追溯到当天同一行内、同一时刻的模拟器原始事件。"""
    snap = world.engine.snapshot(at)
    now_at = str(snap["now"]["at"])
    assert row["is_recorded"] and row["certainty"] == "recorded" and row["recorded"]
    assert row["record_at"].startswith("2026-09-07T") and row["record_at"] <= now_at
    # 时间到分钟；24:00 是行尾，事件时间不会写成 24:xx。
    assert row["start"] <= row["record_at"][11:16] <= row["end"], row["id"]
    assert len(row["activity"]) >= 6 and row["activity"] == row["evidence"]
    assert not any(word in row["activity"] for word in _FALLBACK_WORDS), "真实记录不能是通用占位"
    matches = [event for event in world.state.recent if isinstance(event, dict)
               and event.get("at") == row["record_at"] and event.get("text") == row["activity"]]
    assert len(matches) == 1, (row["id"], "必须精确对应模拟器留下的一条主事件")
    event = matches[0]
    meta = event.get("meta") or {}
    if source is not None:
        assert row["source"] == source
    if source == "canteen":
        assert row["meal"] == meta["canteen"], "餐食明细必须是原始事件里的 canteen 元数据"
        assert row["location"] == meta["canteen"]["venue"]
    elif source == "campus":
        campus = meta["campus"]
        assert row["location"] == campus["place"] and row["category"] == campus["category"]
        assert row["evidence_label"] == "生活记录"
        if campus["category"] == "free":
            assert (meta.get("action") or meta.get("free_time")) and "intent" in meta, "自由活动要有意图/行动来源"
            assert meta.get("narrative", {}).get("cue") == event["text"] or meta.get("narrative", {}).get("place")
    elif source == "free_record":
        assert meta.get("home") is True and not meta.get("campus") and row["location"] == "家"
        assert meta.get("action") and "intent" in meta, "居家自由活动来自当天的行动/意图"
    return event


def assert_no_future_text(rendered, world, ui, now_at):
    """此刻之后才发生的原始生活文本不能混进当前渲染结果。"""
    actual = {r["activity"] for r in ui["schedule"] if r["is_recorded"]}
    future = [str(e.get("text") or "") for e in world.state.recent
              if isinstance(e, dict) and str(e.get("at") or "") > now_at
              and str(e.get("at") or "").startswith("2026-09-07T") and len(str(e.get("text") or "")) >= 8]
    assert future, "夹具应已生成此刻之后的生活事件，才能检验未来不泄漏"
    leaked = [text for text in future if text not in actual and shown(rendered, text)]
    assert not leaked, "未来才发生的活动被当作已发生展示"


# ================================================================ 后端：真实模拟三学段

@pytest.mark.parametrize("stage", list(CASES))
def test_real_world_profile_uses_stage_grade_major_and_calendar(worlds, stage):
    spec = CASES[stage]
    snap, ui = view(worlds[stage])
    assert ui["errors"] == []
    assert ui["stage"] == stage
    assert ui["stage_label"] == spec["stage_label"]
    assert ui["grade_label"] == spec["grade_label"]
    assert ui["semester_label"] == spec["semester"]
    assert ui["major"] == spec["major"]
    assert ui["major_label"] == spec["major"]
    if stage == "college":
        assert spec["major"] in ui["profile_label"]
        assert "大二" in ui["profile_label"]
    else:
        assert spec["major"] == ""
        assert spec["grade_label"] in ui["profile_label"]


@pytest.mark.parametrize("stage", list(CASES))
def test_real_world_schedule_covers_full_day_not_only_school_window(worlds, stage):
    snap, ui = view(worlds[stage])
    rows = ui["schedule"]
    # 整夜睡眠不占列表；日程从真正醒来的第一格开始，直到当天最后一格（含大学断电）。
    first_timeline = next(r for r in snap["today"]["timeline"] if r.get("kind") != "sleep")
    assert ui["schedule_span"]["start"] == first_timeline["start"]
    assert rows[0]["start"] == first_timeline["start"]
    assert rows[-1]["end"] in ("23:58", "24:00")
    assert ui["schedule_span"]["count"] == len(rows)
    assert [r["status"] for r in rows].count("now") == 1
    assert [r for r in rows if r["status"] == "now"][0]["id"] == ui["schedule_span"]["current"]
    minutes = [webui_mod._minutes_of(r["start"]) for r in rows]
    assert minutes == sorted(minutes)
    # 深夜回家后的睡眠行可省略，但保留下来的行不能重叠，白天到晚间也不能跳段。
    for before, after in zip(rows, rows[1:]):
        assert before["end"] <= after["start"], (before["id"], after["id"])
        if before["end"] >= "06:40":
            assert before["end"] == after["start"], "醒来后的校内、课后、晚间时段应连续"
    if rows[0]["start"] == "00:00":
        assert any(r["end"] < r2["start"] for r, r2 in zip(rows, rows[1:])), "从零点开始时，中间的空档只能是已省略的睡眠"
    else:
        assert all(r["end"] == r2["start"] for r, r2 in zip(rows, rows[1:])), "从起床开始展示时，醒着的时间应连续"
    assert any(r["start"] >= "18:00" for r in rows), "晚间不能丢"
    assert all(int(r["start"][:2]) < 24 for r in rows)
    assert ui["schedule_span"]["done"] == sum(r["status"] == "done" for r in rows)
    assert sum(g["recorded_count"] for g in ui["day_stages"]) == sum(r["is_recorded"] for r in rows)


def test_junior_real_after_school_dinner_and_current_free_are_distinct(worlds):
    snap, ui = view(worlds["junior"])
    world = worlds["junior"]
    rows = ui["schedule"]
    ids = [g["id"] for g in ui["day_stages"]]
    assert ids == ["early", "morning", "inschool", "afterschool", "evening"]
    assert [g["title"] for g in ui["day_stages"]] == ["凌晨", "早晨", "在校", "放学后", "晚间"]
    flattened = [r["id"] for g in ui["day_stages"] for r in g["rows"]]
    assert flattened == [r["id"] for r in rows]
    for group in ui["day_stages"]:
        for key in ("location", "activity", "what", "status", "evidence", "summary", "recorded_count"):
            assert key in group
    afterschool = webui_mod._schedule_day_stages(rows, "junior")[3]
    assert afterschool["start"] == "16:50" and afterschool["recorded_count"] >= 1

    after = row_by_id(rows, "after_school")
    assert_real_record(world, after, source="campus")
    # 在校社团/课后活动保留校园层的真实地点；到家的晚间才走居家意图层。
    assert after["location"] in ("校园", "校园及周边") and after["category"] == "free"

    dinner = row_by_id(rows, "dinner")
    assert_real_record(world, dinner, source="canteen")
    assert dinner["evidence_label"] == "食堂记录"
    assert "食堂" in dinner["meal"]["venue"] and len(str(dinner["meal"]["dish"]).strip()) >= 2
    assert dinner["meal"]["dish"] in dinner["activity"]

    evening_study = row_by_id(rows, "study_1")
    assert_real_record(world, evening_study, source="campus")
    assert evening_study["is_recorded"] and "教室" in evening_study["location"]
    assert evening_study["evidence_label"] == "生活记录"
    assert after["activity"] != evening_study["activity"], "不同时段应是各自的实际生活，不是同一句模具文案"

    current = row_by_id(rows, "free_night_2")
    assert current["status"] == "now" and current["left_min"] > 0
    assert not current["is_recorded"] and current["planned"]
    assert current["location"] == "待定" and current["activity"] == "自由安排"
    assert current["certainty"] == "tentative" and current["source"] == "tentative"
    assert current["record_at"] == "" and current["evidence_label"] == "自由安排 · 暂无具体记录"
    assert current["activity"] not in (after["activity"], evening_study["activity"])
    assert ui["day_stages"][-1]["status"] == "now" and ui["day_stages"][-1]["id"] == "evening"


def test_senior_real_zero_hour_record_does_not_leak_into_current_late_free(worlds):
    snap, ui = view(worlds["senior"])
    world = worlds["senior"]
    rows = ui["schedule"]
    assert [g["id"] for g in ui["day_stages"]] == ["early", "morning", "inschool", "afterschool", "evening"]
    # 周一零点入账的是昨晚的深夜自由；它的 slot id 与今晚相同，时间却不在这行里。
    commute = row_by_id(rows, "commute_home")
    assert commute["name"] == "回家路上" and commute["status"] == "done"
    assert not commute["is_recorded"] and commute["certainty"] == "unrecorded"
    assert commute["location"] == "路上" and commute["activity"] == "回家路上"
    assert commute["evidence_label"] == "已过去 · 暂无生活记录"

    previous = row_by_id(rows, "free_late")
    assert_real_record(world, previous, source="free_record")
    assert previous["record_at"] == "2026-09-07T22:53:00" and previous["location"] == "家"
    midnight = [e for e in world.state.recent if e.get("at") == "2026-09-07T00:00:00"
                and e.get("slot") == "free_night_2" and e.get("text")]
    assert midnight, "夹具要包含昨晚零点入账、复用今天晚间 slot id 的旧记录"

    current = row_by_id(rows, "free_night_2")
    assert current["status"] == "now" and not current["is_recorded"]
    assert current["activity"] == "自由安排" and current["location"] == "待定"
    assert current["record_at"] == "" and midnight[0]["text"] not in current["activity"]
    assert previous["activity"] != midnight[0]["text"], "昨晚旧事与今晚已发生的生活不是同一条记录"
    assert current["evidence_label"] == "自由安排 · 暂无具体记录"

    lunch = row_by_id(rows, "lunch")
    assert_real_record(world, lunch, source="canteen")
    # 走读生手头宽裕可以出校门换口味，也可能在食堂；地点必须按实际入账，不能画死。
    lunch_venue = str(lunch["meal"]["venue"])
    assert lunch_venue in {"食堂", "校外小店"}
    assert lunch["evidence_label"] == ("食堂记录" if lunch_venue == "食堂" else "校外用餐记录")
    dinner = row_by_id(rows, "dinner")
    assert_real_record(world, dinner, source="canteen")
    assert len(str(dinner["meal"]["dish"]).strip()) >= 2 and dinner["meal"]["dish"] in dinner["activity"]
    dinner_venue = str(dinner["meal"]["venue"])
    assert dinner_venue in {"家", "食堂", "校外小店"}
    assert dinner["evidence_label"] == ("家里用餐记录" if "家" in dinner_venue else ("食堂记录" if dinner_venue == "食堂" else "校外用餐记录"))
    assert dinner["activity"] != previous["activity"]
    past_without_record = [r for r in rows if r["status"] == "done" and not r["is_recorded"]]
    assert past_without_record and all(r["certainty"] == "unrecorded" for r in past_without_record)
    assert all("暂无生活记录" in r["evidence_label"] for r in past_without_record)


def test_college_real_campus_meals_and_free_time_use_their_own_day_shape(worlds):
    snap, ui = view(worlds["college"])
    world = worlds["college"]
    rows = ui["schedule"]
    # 起床后的作息从上午开始；断电所在的深夜必须独立成组，不硬塞进高中式早读。
    assert [g["id"] for g in ui["day_stages"]] == ["morning", "forenoon", "noon", "afternoon", "evening", "night"]
    assert all("在校" != g["title"] and "放学后" != g["title"] for g in ui["day_stages"])
    flattened = [r["id"] for g in ui["day_stages"] for r in g["rows"]]
    assert flattened == [r["id"] for r in rows]
    assert ui["day_stages"][-1]["status"] == "now" and ui["day_stages"][-1]["id"] == "night"

    meals = [r for r in rows if r.get("meal")]
    assert {r["id"] for r in meals} >= {"breakfast", "lunch", "dinner"}
    for meal in meals:
        canteen = meal["meal"]
        assert meal["is_recorded"]
        if canteen.get("to_go"):
            assert meal["evidence_label"] == "楼下早餐带走记录" and "楼下早餐店" in meal["location"]
        elif "食堂" in canteen["venue"]:
            assert meal["evidence_label"] == "食堂记录" and meal["location"] == canteen["venue"]
        elif canteen["venue"] == "家":
            assert meal["evidence_label"] == "家里用餐记录" and meal["location"] == "家"
        else:
            assert meal["evidence_label"] == "校外用餐记录" and meal["location"] == canteen["venue"]
        for key in ("venue", "dish", "price", "quality", "taste"):
            assert canteen.get(key) not in (None, ""), (meal["id"], key)
        assert float(canteen["price"]) >= 0
        assert canteen["dish"] in meal["activity"]
        assert_real_record(world, meal, source="canteen")
    assert all(row["meal"]["dish"] in row["activity"] for row in meals), "各餐活动与当天餐食记录一致"


    afternoon = row_by_id(rows, "campus_free_pm")
    assert_real_record(world, afternoon, source="campus")
    assert afternoon["is_recorded"] and afternoon["location"] == "校园及周边"
    assert afternoon["category"] == "free" and afternoon["source"] == "campus"
    assert afternoon["record_at"] == "2026-09-07T17:40:00" and afternoon["evidence_label"] == "生活记录"
    library = row_by_id(rows, "library_evening")
    assert_real_record(world, library, source="campus")
    assert library["is_recorded"] and library["location"] == "图书馆"
    assert library["category"] == "library"
    night = row_by_id(rows, "free_night_2")
    assert_real_record(world, night, source="campus")
    assert night["is_recorded"] and night["location"] == "宿舍"
    assert night["category"] == "free"
    assert len({afternoon["activity"], library["activity"], night["activity"]}) == 3, "自由/图书馆/回宿舍各是各自记录"
    current = row_by_id(rows, "sleep_late")
    assert current["status"] == "now" and not current["is_recorded"]
    assert current["kind"] == "sleep" and current["location"] == "宿舍"
    assert current["certainty"] == "planned" and "熄灯断电" in current["activity"]


@pytest.mark.parametrize("stage", list(CASES))
def test_week_payload_follows_stage_and_keeps_course_grid(worlds, stage):
    spec = CASES[stage]
    world = worlds[stage]
    week = webui_mod._week_payload(world, 1)
    assert week["stage"] == stage and week["stage_label"] == spec["stage_label"]
    assert week["grade_label"] == spec["grade_label"] and week["major"] == spec["major"]
    assert week["semester_label"] == spec["semester"] and week["week_no"] == 1
    assert week["days_count"] == 7 and len(week["days"]) == 7
    assert [d["weekday"] for d in week["days"]] == list(range(7))
    assert [d["date"] for d in week["days"]] == ["2026-09-%02d" % day for day in range(7, 14)]
    assert all(d["home"] for d in week["days"][5:]), "周末没有被排成上课日"
    assert all(not any(s["kind"] in ("class", "study") for s in d["slots"]) for d in week["days"][5:])  # 在家日没有正课或晚自习
    weekdays = week["days"][:5]
    assert all(d["slots"] for d in weekdays)
    assert all(not d["home"] and d["subjects"] for d in weekdays)
    if stage != "senior":
        assert all(d["subjects"] == [] for d in week["days"][5:])  # 新学段周末无课不列待学学科
    for day in weekdays:
        for slot in day["slots"]:
            if slot["kind"] == "class" or slot["name"].startswith("第"):
                assert slot["subject"], (stage, day["label"], slot)
            assert slot["start"] and slot["end"]
    all_subjects = {s for d in weekdays for s in d["subjects"]}
    if stage == "college":
        # 课程名由大学专业与当天校历/排课生成，测试只验证有真实课程且没有退回高中模板。
        assert len([s for s in all_subjects if str(s).strip()]) >= 2
        assert all("高中" not in s and "语文" != s and "数学" != s for s in all_subjects)
    else:
        assert all_subjects


# ================================================================ 后端：合成边界与归一化后的证据来源

def tl(rid, name, start, end, kind, **extra):
    base = {"id": rid, "name": name, "start": start, "end": end, "kind": kind,
            "done": False, "current": False, "subject": None}
    base.update(extra)
    return base


def synthetic_college():
    run_text = "和室友在操场慢跑，晚风里把今天的课顺了一遍。"
    meal_meta = {"venue": "校外小吃街·阿婆烤冷面", "dish": "烤冷面", "price": 12, "quality": 0.58,
                 "taste": "微辣", "defect": "边角有点凉", "reason": "今天想吃点重口的", "poor": False}
    stripped = [
        {"at": "2026-09-07T18:40:00", "slot": "free_run", "text": run_text},
        {"at": "2026-09-07T19:30:00", "slot": "dinner", "text": "在校外小吃街买了一份烤冷面。"},
    ]
    state = SimpleNamespace(recent=[
        {**stripped[0], "meta": {"campus": {"category": "exercise", "place": "操场", "slot_id": "free_run"},
                                  "narrative": {"scene": "night_run", "place": "操场", "cue": run_text, "tone": "warm"}}},
        {**stripped[1], "meta": {"canteen": meal_meta, "narrative": {"place": "校外小吃街", "cue": "买了一份烤冷面"}}},
    ])
    timeline = [
        tl("sleep", "睡眠", "00:00", "06:30", "sleep", done=True),
        tl("wake", "起床洗漱", "06:30", "07:00", "rest", done=True),
        tl("breakfast", "早餐", "07:00", "07:30", "meal", done=True),
        tl("period_1", "第一节", "08:00", "08:45", "class", done=True, subject="高等数学"),
        tl("free_run", "自由活动", "18:00", "18:40", "free", done=True),
        tl("dinner", "晚餐", "19:00", "19:30", "meal", done=True),
        tl("free_evening", "晚间自由", "20:00", "21:00", "free", current=True),
        tl("blackout", "宿舍熄灯断电", "23:30", "24:00", "sleep"),
    ]
    snap = {"now": {"at": "2026-09-07T20:10:00", "left_minutes": 50}, "today": {"events": stripped, "timeline": timeline}}
    return snap, state


def test_stripped_normalized_events_recover_meta_and_preserve_outside_meal_and_blackout():
    snap, state = synthetic_college()
    bare = webui_mod._schedule_rows(snap, state=SimpleNamespace(recent=[]), stage="college")
    assert not any(r["is_recorded"] for r in bare), "normalize 剥掉 meta 后不应把寒暄当生活记录"
    rows = webui_mod._schedule_rows(snap, state=state, stage="college")
    assert all(not r["is_recorded"] for r in rows if r["id"] in ("sleep", "wake", "breakfast", "period_1", "free_evening", "blackout"))
    assert len(rows) == 7 and all(r["id"] != "sleep" for r in rows)

    run = row_by_id(rows, "free_run")
    assert run["is_recorded"] and run["location"] == "操场" and run["activity"] == "和室友在操场慢跑，晚风里把今天的课顺了一遍。"
    assert run["category"] == "exercise" and run["source"] == "campus" and run["record_at"] == "2026-09-07T18:40:00"

    dinner = row_by_id(rows, "dinner")
    assert dinner["is_recorded"] and dinner["source"] == "canteen"
    assert dinner["location"] == "校外小吃街·阿婆烤冷面" and dinner["evidence_label"] == "校外用餐记录"
    assert dinner["meal"] == state.recent[1]["meta"]["canteen"]
    assert "烤冷面" in dinner["activity"]
    assert dinner["meal"]["price"] == 12 and dinner["meal"]["defect"] == "边角有点凉"

    past = row_by_id(rows, "period_1")
    assert past["status"] == "done" and not past["is_recorded"]
    assert past["location"] == "教室" and past["activity"] == "高等数学" and past["certainty"] == "unrecorded"
    planned_breakfast = row_by_id(rows, "breakfast")
    assert not planned_breakfast["is_recorded"] and planned_breakfast["location"] == "食堂"

    noon_test = row_by_id(rows, "free_evening")
    assert noon_test["status"] == "now" and not noon_test["is_recorded"]
    assert noon_test["location"] == "待定" and noon_test["activity"] == "自由安排"
    assert noon_test["certainty"] == "tentative" and noon_test["evidence_label"] == "自由安排 · 暂无具体记录"

    blackout = row_by_id(rows, "blackout")
    assert blackout["kind"] == "sleep" and blackout["status"] == "todo" and not blackout["is_recorded"]
    assert blackout["location"] == "宿舍" and blackout["activity"] == "熄灯断电后休息"
    assert blackout["certainty"] == "planned" and blackout["evidence_label"] == "计划 · 尚未发生"
    assert "还没到" in blackout["evidence"]

    stages = webui_mod._schedule_day_stages(rows, "college")
    assert [g["id"] for g in stages] == ["morning", "evening", "night"]
    assert [r["id"] for g in stages for r in g["rows"]] == [r["id"] for r in rows]
    assert stages[1]["status"] == "now" and stages[1]["recorded_count"] == 2
    assert stages[2]["status"] == "todo" and not stages[2]["is_recorded"]


def test_legacy_today_meals_without_event_meta_still_display_actual_meal():
    snap = {"now": {"at": "2026-09-07T12:05:00", "left_minutes": 25}, "today": {
        "timeline": [tl("lunch", "午餐", "11:40", "12:30", "meal", current=True)],
        "meals": [{"when": "午餐", "venue": "校外面馆", "dish": "番茄鸡蛋面", "price": 15,
                   "quality": 0.7, "taste": "清淡", "reason": "想喝热汤", "defect": "", "poor": False}],
    }}
    rows = webui_mod._schedule_rows(snap, stage="college")
    lunch = rows[0]
    assert lunch["is_recorded"] and lunch["source"] == "canteen"
    assert lunch["location"] == "校外面馆" and lunch["evidence_label"] == "校外用餐记录"
    assert "番茄鸡蛋面" in lunch["activity"] and "校外面馆" in lunch["activity"]
    assert lunch["meal"]["price"] == 15 and lunch["meal"]["taste"] == "清淡"


# ================================================================ 前端：直接执行 overview.html 的渲染函数

_SCHEDULE_RUNNER = r'''
const fs = require('fs');
const vm = require('vm');
const html = fs.readFileSync('webui/overview.html', 'utf8');
const scripts = html.split('<script>').slice(1).map(chunk => chunk.split('</script>')[0]);
if(scripts.length !== 1) throw new Error('预期恰好一个内联脚本');
const script = scripts[0];
const helperEnd = script.indexOf('/* ============================================================ 宿主桥 */');
const dayStart = script.indexOf('/* ============================================================ 今日日程 */');
const dayEnd = script.indexOf('/* ============================================================ 她的想法 */', dayStart);
if(helperEnd < 0 || dayStart < 0 || dayEnd < 0) throw new Error('找不到日程脚本边界');
const source = script.slice(0, helperEnd) + String.fromCharCode(10) + script.slice(dayStart, dayEnd);
const snapshots = JSON.parse(fs.readFileSync(0, 'utf8'));
const rendered = snapshots.map(snapshot => {
  const context = vm.createContext({snapshot});
  return vm.runInContext(source + String.fromCharCode(10) + 'scheduleCard(snapshot);', context);
});
process.stdout.write(JSON.stringify(rendered));
'''

_WEEK_RUNNER = r'''
const fs = require('fs');
const vm = require('vm');
const html = fs.readFileSync('webui/overview.html', 'utf8');
const script = html.split('<script>')[1].split('</script>')[0];
const helperEnd = script.indexOf('/* ============================================================ 宿主桥 */');
const dayStart = script.indexOf('/* ============================================================ 今日日程 */');
const dayEnd = script.indexOf('/* ============================================================ 她的想法 */', dayStart);
const weekStart = script.indexOf('/* ============================================================ 课表 */');
const weekEnd = script.indexOf('/* ============================================================ 名次页 */', weekStart);
if([helperEnd, dayStart, dayEnd, weekStart, weekEnd].some(x => x < 0)) throw new Error('找不到周表脚本边界');
const source = script.slice(0, helperEnd) + String.fromCharCode(10) + script.slice(dayStart, dayEnd) + String.fromCharCode(10) + script.slice(weekStart, weekEnd);
const snapshots = JSON.parse(fs.readFileSync(0, 'utf8'));
const rendered = snapshots.map(snapshot => {
  const context = vm.createContext({snapshot, VIEW: {week: snapshot.week || {}}});
  vm.runInContext(source, context);
  return {mini: vm.runInContext('miniWeekCard(snapshot);', context), week: vm.runInContext('panelWeek(snapshot);', context)};
});
process.stdout.write(JSON.stringify(rendered));
'''


def _node(script, payloads):
    assert NODE is not None
    done = subprocess.run([NODE, "-e", script], input=json.dumps(payloads, ensure_ascii=False), capture_output=True,
                          text=True, encoding="utf-8", cwd=str(ROOT), timeout=25)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def render_schedules(payloads):
    return _node(_SCHEDULE_RUNNER, payloads)


def ui_payload(world, when=DAY):
    snap, ui = view(world, when)
    return {"ui": ui, "now": snap["now"], "today": snap["today"]}


def hero_of(rendered):
    return rendered.split('<div class="day-now ', 1)[1].split('<div class="day-next', 1)[0]


def current_slot_of(rendered):
    return rendered.split('<li class="day-slot is-now', 1)[1].split("</li>", 1)[0]


@pytest.mark.parametrize("stage", list(CASES))
def test_rendered_schedule_has_profile_stage_groups_and_honest_progress(worlds, stage):
    payload = ui_payload(worlds[stage])
    ui = payload["ui"]
    rendered = render_schedules([payload])[0]
    hero = hero_of(rendered)
    spec = CASES[stage]
    assert rendered.startswith('<section class="card day-card" id="todaySchedule"')
    assert 'class="day-chip">' + spec["stage_label"] + "</span>" in rendered
    assert 'class="day-chip">' + spec["grade_label"] + "</span>" in rendered
    assert "校历 · " + spec["semester"] in rendered
    assert rendered.count('<article class="day-group ') == len(ui["day_stages"])
    assert rendered.count('<a class="day-stop ') == len(ui["day_stages"])
    assert rendered.count('aria-current="time"') == 1
    assert rendered.count('<li class="day-slot ') == len(ui["schedule"])
    for group in ui["day_stages"]:
        assert 'id="day-' + group["id"] + '"' in rendered
        assert 'href="#day-' + group["id"] + '"' in rendered
    for row in ui["schedule"]:
        assert row["location"] in rendered
    # 当前/下一项/进度全部由同一份真实后端数据算出。
    assert "<span>此刻" in hero
    assert ui["schedule_span"]["current"] == [r for r in ui["schedule"] if r["status"] == "now"][0]["id"]
    assert re.search(r'class="day-tally-n">' + str(sum(r["is_recorded"] for r in ui["schedule"])) + r" <span", rendered)
    assert "今天已走过 <b>%d / %d</b> 个时段" % (ui["schedule_span"]["done"], len(ui["schedule"])) in rendered
    assert "未定义" not in rendered and "undefined" not in rendered and "NaN" not in rendered
    if stage == "college":
        assert 'class="day-chip major">计算机科学与技术</span>' in rendered
        assert 'id="day-inschool"' not in rendered and 'id="day-afterschool"' not in rendered
        assert "放学后" not in rendered
    else:
        assert 'class="day-chip major"' not in rendered
        assert 'id="day-afterschool"' in rendered and "放学后" in rendered
        assert "初中" + "·" not in rendered.replace(" ", "")


def test_rendered_junior_shows_after_school_dinner_study_and_no_future_leak(worlds):
    payload = ui_payload(worlds["junior"])
    ui = payload["ui"]
    rendered = render_schedules([payload])[0]
    hero = hero_of(rendered)
    slot = current_slot_of(rendered)
    assert '<div class="day-now is-planned">' in rendered
    assert "此刻 · 21:50–23:58" in hero and "还剩 13 分钟" in hero
    assert '<div class="day-now-title">晚间自由</div>' in hero
    assert '<div class="day-now-where"><span>在哪</span>待定</div>' in hero
    assert "这段留给自己，具体做什么、去哪里还没有定。" in hero
    assert "● 自由安排 · 暂无具体记录" in hero
    assert "还没有定" in slot and "待定" in slot
    assert "没有下一项安排了" in rendered
    # 当晚真正已入账的活动都能从分组行读到；只是自由时段本身还没发生。
    for rid in ("after_school", "dinner", "period_7", "study_1"):
        row = row_by_id(ui["schedule"], rid)
        assert_real_record(worlds["junior"], row)
        assert shown(rendered, row["activity"]), (rid, "真实生活文本要出现在今日日程里")
    assert "已入账的<b>生活记录</b>" in rendered
    dinner = row_by_id(ui["schedule"], "dinner")
    meal = dinner["meal"]
    assert '<div class="meal-note">' in rendered and shown(rendered, '<b class="dish">' + html_mod.escape(meal["dish"]) + "</b>")
    assert shown(rendered, '<span class="venue">' + html_mod.escape(meal["venue"]) + "</span>")
    assert "这顿" in rendered and "品质 " in rendered and "口味 · " in rendered
    assert rendered.count('<article class="day-group ') == 5


def test_rendered_senior_current_free_never_reuses_midnight_short_video(worlds):
    payload = ui_payload(worlds["senior"])
    ui = payload["ui"]
    world = worlds["senior"]
    rendered = render_schedules([payload])[0]
    hero = hero_of(rendered)
    slot = current_slot_of(rendered)
    assert '<div class="day-now is-planned">' in rendered
    assert "此刻 · 22:53–24:00" in hero and '<div class="day-now-title">自由</div>' in hero
    midnight = next(e for e in world.state.recent if e.get("at") == "2026-09-07T00:00:00"
                      and e.get("slot") == "free_night_2")["text"]
    previous = row_by_id(ui["schedule"], "free_late")
    assert not shown(hero, midnight) and not shown(slot, midnight), "昨晚零点记录不能穿进今晚此刻"
    assert not shown(hero, previous["activity"]), "已入账的晚间活动不是此刻还待定的内容"
    assert "这段留给自己，具体做什么、去哪里还没有定。" in hero
    assert '<span class="day-badge now">● 自由安排 · 暂无具体记录</span>' in hero
    assert "归还" not in hero and "归位" not in hero
    assert shown(rendered, previous["activity"]), "真正发生在 22:53 的那条记录仍要留在晚间列表"
    dinner = row_by_id(ui["schedule"], "dinner")
    assert shown(rendered, dinner["activity"]) and shown(rendered, dinner["meal"]["dish"])
    assert "回家路上" in rendered
    assert "已过去 · 暂无生活记录" in rendered


def test_rendered_college_has_no_highschool_window_language_and_shows_real_meals(worlds):
    payload = ui_payload(worlds["college"])
    ui = payload["ui"]
    world = worlds["college"]
    rendered = render_schedules([payload])[0]
    hero = hero_of(rendered)
    slot = current_slot_of(rendered)
    # 23:45 已过这间宿舍的真实断电点（由当日作息动态决定），此刻应显示熄灯。
    cutoff = next(r for r in ui["schedule"] if r["id"] == "sleep_late")
    assert cutoff["kind"] == "sleep" and cutoff["status"] == "now"
    assert "此刻 · " + cutoff["start"] + "–24:00" in hero and '<div class="day-now-title">熄灯断电</div>' in hero
    assert "熄灭" not in hero and "熄灯断电后休息" in hero and "宿舍" in hero
    assert "在校" not in hero and "放学后" not in hero and "高一" not in hero
    assert 'class="day-chip">大一</span>' not in rendered
    for rid in ("campus_free_pm", "library_evening", "free_night_2"):
        row = row_by_id(ui["schedule"], rid)
        assert_real_record(world, row, source="campus")
        assert shown(rendered, row["activity"]), (rid, "下午自由、图书馆和宿舍夜间应各自显示真实生活")
    assert "宿舍" in rendered
    meals = [r for r in ui["schedule"] if r.get("meal")]
    assert len(meals) >= 3 and rendered.count('<div class="meal-note">') == len(meals)
    for row in meals:
        meal = row["meal"]
        assert shown(rendered, '<b class="dish">' + html_mod.escape(str(meal["dish"])) + "</b>")
        shown_venue = "楼下早餐店 · 买了路上吃" if meal.get("to_go") else str(meal["venue"])
        assert shown(rendered, '<span class="venue">' + html_mod.escape(shown_venue) + "</span>")
        assert '<span class="price">¥%d</span>' % int(float(meal["price"]) + 0.5) in rendered
        q = max(0.0, min(1.0, float(meal["quality"])))
        assert "品质 %d / 100" % int(q * 100 + 0.5) in rendered
        assert "口味 · " + html_mod.escape(str(meal["taste"])) in rendered
    assert rendered.count('<article class="day-group ') == len(ui["day_stages"])
    assert 'data-stage="night"' in rendered and 'data-stage="afterschool"' not in rendered


@pytest.mark.parametrize("stage", list(CASES))
@requires_node
def test_rendered_midmorning_hero_shows_current_and_next_as_unfulfilled_plan(worlds, stage):
    payload = ui_payload(worlds[stage], MORNING)
    ui = payload["ui"]
    current = [r for r in ui["schedule"] if r["status"] == "now"][0]
    later = [r for r in ui["schedule"] if r["status"] == "todo"]
    assert later and later[0]["planned"] and not later[0]["is_recorded"]
    nxt = later[0]
    rendered = render_schedules([payload])[0]
    hero = hero_of(rendered)
    next_html = rendered.split('<div class="day-next', 1)[1].split('<div class="day-tally', 1)[0]
    assert '<span>此刻 · ' + current["start"] + "–" + current["end"] + "</span>" in hero
    assert '<span>还剩 ' + str(current["left_min"]) + " 分钟</span>" in hero
    assert '<div class="day-now-title">' + html_mod.escape(current.get("subject") or current["name"]) + "</div>" in hero
    assert '<span>在哪</span>' + html_mod.escape(current["location"]) in hero
    assert current["evidence_label"] in hero and current["planned"] and not current["is_recorded"]
    if current["certainty"] == "tentative":
        assert "这段留给自己，具体做什么、去哪里还没有定。" in hero
        assert "● 自由安排 · 暂无具体记录" in hero
    else:
        assert "正按今天的日程过这一段，目前还没有具体的生活记录。" in hero
        assert "● 进行中 · 暂无具体记录" in hero
    assert '<div class="day-next-label"><span>接下来</span><span>' + nxt["start"] + "–" + nxt["end"] + "</span>" in next_html
    assert '<div class="day-next-title">' + html_mod.escape(nxt.get("subject") or nxt["name"]) + "</div>" in next_html
    assert "<b>在哪</b>　" + html_mod.escape(nxt["location"]) in next_html
    assert "<b>计划</b>　" + html_mod.escape(nxt["activity"]) in next_html
    assert "○ 计划 · 尚未发生" in next_html and nxt["evidence_label"] == "计划 · 尚未发生"
    # 上午十点只展示已发生/此刻；下午才入账的生活记录绝不能提前出现在任何卡片里。
    assert_no_future_text(rendered, worlds[stage], ui, payload["now"]["at"])


@requires_node
def test_rendered_schedule_escapes_event_and_meal_text_and_handles_empty(worlds):
    bad = '<img src=x onerror=alert(1)>'
    quoted = '校外面馆" onmouseover="alert(2)'
    rid = 'dinner"><script>alert(3)</script>'
    meal = {"venue": quoted, "dish": bad, "price": 12, "quality": 0.5, "taste": bad,
            "defect": bad, "reason": bad, "poor": True}
    row = {"id": rid, "name": bad, "start": "12:00", "end": "12:30", "kind": "meal", "subject": None,
           "what": bad, "status": "now", "left_min": 10, "minutes": 30, "compact": False,
           "location": quoted, "activity": bad, "evidence": bad, "evidence_label": bad,
           "source": "canteen", "category": "canteen", "recorded": True, "is_recorded": True,
           "planned": False, "certainty": "recorded", "record_at": "2026-09-07T12:10:00", "meal": meal}
    group = {"id": rid, "title": bad, "start": "12:00", "end": "12:30", "time": "12:00–12:30", "rows": [row],
             "location": quoted, "activity": bad, "what": bad, "summary": bad, "status": "now",
             "status_label": bad, "evidence": bad, "recorded_count": 1, "is_recorded": True, "planned": False, "current": True}
    payload = {"ui": {"stage_label": bad, "grade_label": quoted, "major_label": bad, "semester_label": quoted, "schedule": [row], "day_stages": [group]}}
    empty_payload = {"ui": {"schedule": [], "day_stages": []}}
    rendered, empty = render_schedules([payload, empty_payload])
    for dangerous in ("<img", "<script", "<svg"):
        assert dangerous not in rendered
    assert 'onmouseover="alert(2)"' not in rendered
    assert "&lt;img src=x onerror=alert(1)&gt;" in rendered
    assert "&quot; onmouseover=&quot;alert(2)" in rendered
    assert "这顿不太满意" in rendered and "小插曲 ·" in rendered and "为什么吃这个" in rendered
    assert "今天的日程还没排出来。" in empty and 'id="todaySchedule"' in empty



# ================================================================ 上线前：旧高中压力面板的学段闸门

def api_payload(world, when=DAY):
    """走真实 WebUI._payload；只把 snapshot 的默认时钟固定在夹具的 DAY。"""
    original = world.snapshot
    previous = world.__dict__.get("snapshot")
    world.snapshot = lambda now=None: original(now or when)
    try:
        api = webui_mod.WebUI()
        api.world = world
        return api._payload()
    finally:
        if previous is None:
            world.__dict__.pop("snapshot", None)
        else:
            world.snapshot = previous


@pytest.fixture(scope="module")
def full_payloads(worlds):
    return {stage: api_payload(world) for stage, world in worlds.items()}


def state_fingerprint(world):
    state = world.state
    return (copy.deepcopy(vars(state.needs)), copy.deepcopy(vars(state.rules)), copy.deepcopy(state.memory))


@pytest.mark.parametrize("stage", list(CASES))
def test_payload_sends_highschool_interventions_only_to_senior(worlds, full_payloads, stage):
    world = worlds[stage]
    raw = world.engine.snapshot(DAY)
    raw_ids = [a["id"] for a in raw["actions"]]
    assert len(raw_ids) == 4, "模拟器原始快照仍带全部旧高中行动，闸门必须真的生效"
    payload = full_payloads[stage]
    assert payload["ui"]["stage"] == stage and payload["ui"]["errors"] == []
    if stage == "senior":
        assert [a["id"] for a in payload["actions"]] == raw_ids
    else:
        assert payload["actions"] == []
    # 关的是高中行动按钮，不是今日日程或生活数据。
    assert payload["ui"]["schedule"] and payload["ui"]["schedule"][0]["start"] == payload["ui"]["schedule_span"]["start"]
    row = payload["ui"]["schedule"][-1]
    assert payload["now"]["at"].startswith("2026-09-07T")
    assert payload["today"]["timeline"] and payload["today"]["events"]
    assert row["end"] in ("23:58", "24:00")


@pytest.mark.parametrize("stage", ["junior", "college"])
def test_non_senior_intervention_endpoint_refuses_without_touching_state(worlds, stage):
    world = worlds[stage]
    before = state_fingerprint(world)
    api = webui_mod.WebUI()
    api.world = world
    for kind in list(webui_mod._INTERVENTIONS):
        out = asyncio.run(api.ui_intervene(kind=kind))
        assert out == {"ok": False, "error": "当前学段未启用高中干预动作", "allowed": []}
    assert state_fingerprint(world) == before, "被挡下的干预不能改数值、规则或写记忆"


def test_unknown_backend_stage_normalizes_to_senior():
    state = WorldState()
    state.meta.stage = "mystery-academy"
    state.career.stage = "mystery-academy"
    assert webui_mod._stage_of(state) == "senior"


_STAGE_RUNNER = r'''
const fs = require('fs');
const vm = require('vm');
const html = fs.readFileSync('webui/overview.html', 'utf8');
const scripts = html.split('<script>').slice(1).map(chunk => chunk.split('</script>')[0]);
if(scripts.length !== 1) throw new Error('预期恰好一个内联脚本');
const script = scripts[0];
const inputs = JSON.parse(fs.readFileSync(0, 'utf8'));
const rendered = inputs.map(function(input){
  const elements = {};
  const listeners = {};
  function element(id){
    if(!elements[id]) elements[id] = {id: id, innerHTML: '', textContent: '', className: '', disabled: false};
    return elements[id];
  }
  const document = {
    getElementById: element,
    addEventListener: function(type, fn){ listeners[type] = fn; }
  };
  const windowObject = {addEventListener: function(){}};
  function quietTimer(){ return 1; }
  const context = vm.createContext({
    document: document, window: windowObject, setInterval: quietTimer, clearInterval: quietTimer,
    setTimeout: quietTimer, clearTimeout: quietTimer, console: console
  });
  vm.runInContext(script, context);
  const calls = [];
  windowObject.maibot = {
    query: function(){ return Promise.resolve(null); },
    action: function(name, args){ calls.push([name, args]); return Promise.resolve({ok: true, text: 'stub'}); }
  };
  windowObject.__testTab = input.tab || 'today';
  context.snapshot = input.snapshot;
  vm.runInContext('VIEW.snap = snapshot; VIEW.tab = window.__testTab; VIEW.week = null; VIEW.weekNo = 0; VIEW.weekTotal = 20; VIEW.busy = false; VIEW.resetArmed = false; render();', context);
  if(input.dispatch){
    const button = {getAttribute: function(key){
      if(key === 'data-act') return 'intervene';
      if(key === 'data-kind') return input.kind || 'grind_night';
      return null;
    }};
    listeners.click({target: {closest: function(selector){ return selector === '[data-act]' ? button : null; }}});
  }
  return {
    ui_stage: vm.runInContext('uiStage(snapshot)', context),
    tab: vm.runInContext('VIEW.tab', context),
    tabs: element('tabs').innerHTML, view: element('view').innerHTML,
    tools: vm.runInContext('toolsCard(snapshot)', context),
    rank: vm.runInContext('panelRank(snapshot)', context),
    calls: calls
  };
});
process.stdout.write(JSON.stringify(rendered));
'''


@requires_node
@pytest.mark.parametrize("stage", ["junior", "college"])
def test_rendered_non_senior_hides_pressure_panel_and_cannot_dispatch_legacy_actions(worlds, full_payloads, stage):
    payload = copy.deepcopy(full_payloads[stage])
    # 即使拿到了原始/过时的旧高中行动清单，前端也必须按 ui.stage 拒绝展示和调用。
    legacy_actions = copy.deepcopy(worlds[stage].engine.snapshot(DAY)["actions"])
    assert len(legacy_actions) == 4
    payload["actions"] = legacy_actions
    today, forced_rank = _node(_STAGE_RUNNER, [
        {"snapshot": payload, "tab": "today", "dispatch": True, "kind": "grind_night"},
        {"snapshot": payload, "tab": "rank", "dispatch": True, "kind": "skip_study"},
    ])
    for result in (today, forced_rank):
        assert result["ui_stage"] == stage
        assert 'data-tab="rank"' not in result["tabs"]
        assert 'data-act="intervene"' not in result["view"] + result["tools"]
        assert result["rank"] == ""
        assert result["calls"] == [], "非高中即使收到手工点击也不能调用高中干预"
        assert "NaN" not in result["view"] + result["tools"] + result["tabs"]
        assert "undefined" not in result["view"] + result["tools"] + result["tabs"]
        for action in legacy_actions:
            assert action["label"] not in result["tools"]
            assert ('data-kind="' + action["id"] + '"') not in result["view"] + result["tools"]
    assert today["tab"] == "today"
    assert "手动推进和干预" not in today["tools"] and "手动推进此刻" in today["tools"]
    # 强制切到已下线的名次页签会回到今天，日常内容完整保留。
    assert forced_rank["tab"] == "today"
    for result in (today, forced_rank):
        assert 'id="todaySchedule"' in result["view"]
        assert "这周课表" in result["view"] and "今天发生的事" in result["view"]
        assert "被约谈" not in result["view"] and "违纪" not in result["view"]
        assert "每次考试" not in result["view"]
        ui = payload["ui"]
        rid = "after_school" if stage == "junior" else "campus_free_pm"
        row = next(r for r in ui["schedule"] if r["id"] == rid)
        assert row["is_recorded"] and shown(result["view"], row["activity"]), "真实放学/自由生活不能因隐藏压力面板而消失"
        assert shown(result["view"], row["location"])
    # 初中保留晚间自由；大学到断电点后真实进入宿舍熄灯，不再显示还醒着自由安排。
    if stage == "college":
        assert "熄灯断电" in today["view"] and "宿舍" in today["view"]
        cutoff = next(r for r in ui["schedule"] if r["id"] == "sleep_late")
        assert cutoff["status"] == "now" and cutoff["kind"] == "sleep"
    else:
        assert "晚间自由" in today["view"] and "自由安排" in today["view"]
    assert "学生处" not in today["view"] and "约谈" not in today["view"]


@requires_node
def test_rendered_senior_keeps_pressure_panel_buttons_and_dispatch(full_payloads):
    payload = copy.deepcopy(full_payloads["senior"])
    assert len(payload["actions"]) == 4
    today, rank = _node(_STAGE_RUNNER, [
        {"snapshot": payload, "tab": "today", "dispatch": True, "kind": "grind_night"},
        {"snapshot": payload, "tab": "rank"},
    ])
    assert today["ui_stage"] == "senior" and today["tab"] == "today"
    assert 'data-tab="rank"' in today["tabs"]
    assert "手动推进和干预" in today["tools"] and 'data-act="intervene"' in today["view"] + today["tools"]
    for action in payload["actions"]:
        assert shown(today["tools"], action["label"])
        assert 'data-kind="' + action["id"] + '"' in today["view"]
    assert today["calls"] == [["intervene", {"kind": "grind_night"}]]
    assert payload["actions"][1]["id"] == "grind_night"
    assert 'id="todaySchedule"' in today["view"] and "这周课表" in today["view"]
    assert rank["tab"] == "rank" and 'id="todaySchedule"' not in rank["view"]
    for legacy in ("名次", "纪律", "迟到", "缺勤", "违纪", "被约谈"):
        assert legacy in rank["rank"] and legacy in rank["view"]
    assert rank["calls"] == []


@requires_node
@pytest.mark.parametrize("variant", ["unknown", "missing"])
def test_rendered_unknown_stage_falls_back_to_senior_without_error(full_payloads, variant):
    payload = copy.deepcopy(full_payloads["senior"])
    if variant == "unknown":
        payload["ui"]["stage"] = "mystery-academy"
    else:
        payload["ui"].pop("stage", None)
    today, rank = _node(_STAGE_RUNNER, [
        {"snapshot": payload, "tab": "today", "dispatch": True, "kind": "grind_night"},
        {"snapshot": payload, "tab": "rank"},
    ])
    assert today["ui_stage"] == "senior" and rank["ui_stage"] == "senior"
    assert rank["tab"] == "rank" and "纪律" in rank["view"] and "名次" in rank["view"]
    assert "手动推进和干预" in today["tools"] and 'data-act="intervene"' in today["view"]
    assert today["calls"] == [["intervene", {"kind": "grind_night"}]]
    assert "undefined" not in today["view"] + rank["view"] and "NaN" not in today["view"] + rank["view"]

@requires_node
@pytest.mark.parametrize("stage", list(CASES))
def test_rendered_week_cards_speak_the_right_stage_and_calendar(worlds, stage):
    world = worlds[stage]
    snap, _ = view(world)
    week = webui_mod._week_payload(world, 1)
    rendered = _node(_WEEK_RUNNER, [{"week": week, "now": snap["now"]}])[0]
    mini, full = rendered["mini"], rendered["week"]
    spec = CASES[stage]
    assert "未定义" not in mini + full and "undefined" not in mini + full and "NaN" not in mini + full
    if stage == "college":
        assert "大学 · 计算机科学与技术 · 第 1 周" in mini
        assert 'class="day-chip">大学</span>' in full and 'class="day-chip">大二</span>' in full
        assert 'class="day-chip major">计算机科学与技术</span>' in full and "校历 · 大二上" in full
        assert "周六 · 周日 无课，自由安排" in mini
        assert "没排课的时间，由她自己安排" in full and "无课，自由安排" in full
        assert '<div class="cell home">在家</div>' not in mini + full
        assert ">在家<" not in mini and ">在家<" not in full
        assert "周末没有课，时间都归她自己" not in full
        subjects = [s for d in week["days"][:5] for s in d["subjects"] if s]
        assert subjects and any(shown(mini + full, s) for s in subjects)
    else:
        assert spec["stage_label"] + " · 第 1 周" in mini
        assert 'class="day-chip">' + spec["stage_label"] + "</span>" in full
        assert 'class="day-chip">' + spec["grade_label"] + "</span>" in full and "校历 · " + spec["semester"] in full
        assert "周六 · 周日 在家" in mini and "无课，自由安排" not in mini and "无课，自由安排" not in full
        assert "周末没有课，时间都归她自己" in full and "在家的一天" in full
        assert "没排课的时间，由她自己安排" not in full
        subjects = [s for d in week["days"][:5] for s in d["subjects"] if s]
        assert subjects and any(shown(mini + full, s) for s in subjects)
