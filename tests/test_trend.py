# -*- coding: utf-8 -*-
"""trend 模块的单测：流识别、注入工具、趋势文案。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from interfaces import trend  # noqa: E402


# ---------------------------------------------------------------- 流识别

def test_describe_stream_prefers_session_id():
    assert trend.describe_stream(session_id="s1", stream_id="s2") == "s1"
    assert trend.describe_stream(stream_id="s2") == "s2"
    assert trend.describe_stream(user_id="u1") == "private:u1"
    assert trend.describe_stream(group_id="g1") == "group:g1"
    assert trend.describe_stream() == ""


# ---------------------------------------------------------------- 注入工具

def test_append_to_system_merges_into_last_system_item():
    items = [
        {"item_type": "UserMessageItem", "meta": {}, "parts": [{"type": "text", "text": "hi"}]},
        {"item_type": "SystemMessageItem", "meta": {}, "parts": [{"type": "text", "text": "sys"}]},
    ]
    new, ok = trend.append_to_system(items, "趋势")
    assert ok
    assert new[1]["parts"][0]["text"] == "sys\n\n趋势"


def test_append_to_system_creates_system_when_missing():
    items = [{"item_type": "UserMessageItem", "meta": {"x": 1},
              "parts": [{"type": "text", "text": "hi"}]}]
    new, ok = trend.append_to_system(items, "趋势")
    assert ok
    assert len(new) == 2
    added = new[-1]
    assert added["item_type"] == "SystemMessageItem"
    assert added["parts"][0]["text"] == "趋势"
    assert added["meta"]["x"] == 1
    assert added["meta"]["item_id"] != ""


def test_append_extra_prompt_appends_and_keeps_existing():
    payload = {"extra_prompt": "旧的"}
    assert trend.append_extra_prompt(payload, "新的") is True
    assert payload["extra_prompt"] == "旧的\n\n新的"
    payload2 = {}
    assert trend.append_extra_prompt(payload2, "新的") is True
    assert payload2["extra_prompt"] == "新的"
    assert trend.append_extra_prompt({}, "") is False


# ---------------------------------------------------------------- 趋势文案

NEEDS_CALM = {"mood": 0.7, "fatigue": 0.2, "stress": 0.3,
              "sleep_debt": 0.1, "hunger": 0.3, "health": 0.9}
NEEDS_TIRED = {"mood": 0.4, "fatigue": 0.8, "stress": 0.7,
               "sleep_debt": 0.8, "hunger": 0.7, "health": 0.4}


def test_trend_texts_class_slot():
    view = {"slot_name": "数学课", "kind": "class", "subject": "数学"}
    planner_text, replyer_text = trend.trend_texts(view, NEEDS_CALM, [])
    assert "在上数学课" in planner_text
    assert "心情不错" in planner_text
    # 平平的状态不硬凑词：累/饿/不舒服都不该出现
    assert "累" not in planner_text and "饿" not in planner_text
    assert "别硬转话题" in replyer_text


def test_trend_texts_with_latest_event():
    view = {"slot_name": "午休", "kind": "free"}
    events = [{"text": "跑完操，有点渴", "at": "12:30"}]
    planner_text, _ = trend.trend_texts(view, NEEDS_TIRED, events)
    assert "在午休" in planner_text
    assert "刚才：跑完操，有点渴" in planner_text
    assert "挺累的" in planner_text and "压力不小" in planner_text
    assert "缺觉" in planner_text and "有点饿" in planner_text
    assert "身体不太舒服" in planner_text


def test_trend_texts_empty_when_nothing_known():
    planner_text, replyer_text = trend.trend_texts({}, {}, [])
    assert planner_text == "" and replyer_text == ""


def test_trigger_reason_is_trend_not_order():
    reason = trend.trigger_reason("刚发生了一件事", "跑完操，有点渴")
    assert "跑完操" in reason and "刚发生了一件事" in reason
    assert "由你判断" in reason
    # 不是指令式：不该出现"请""必须""去聊"
    assert "请" not in reason and "必须" not in reason and "去聊" not in reason
