# -*- coding: utf-8 -*-
"""生活随拍桥（方案 B）：只探测可用性、挑事件、写贴合事件的画面描述，不再后台直发裸图。"""
from __future__ import annotations

import asyncio
import random
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from interfaces import drawing_bridge  # noqa: E402


def test_pick_photo_event_explicit_holiday_scene_and_feast():
    ev = SimpleNamespace(
        text="年夜饭摆满了一桌，热汤冒着白气",
        at="2027-02-05T19:00:00",
        meta={"cny_feast": True, "photo_scene": "holiday"},
    )
    picked = drawing_bridge.pick_photo_event([ev])
    assert picked is not None and picked[0] == "holiday"

    pool_text = "".join(drawing_bridge._SCENES["holiday"])
    for word in ("年夜饭", "春联", "雪"):
        assert word in pool_text

    desc, is_selfie = drawing_bridge.build_prompt("holiday", picked[1], 0.99, 0.3)
    assert is_selfie is False
    assert "年夜饭" in desc or "饺子" in desc or "清蒸鱼" in desc


def test_pick_photo_event_study_and_non_free_rules():
    study_ev = SimpleNamespace(text="终于把那套数学卷子翻出来补", at="2026-12-12T16:00:00",
                               meta={"free_time": True, "intent_tag": "study"})
    assert drawing_bridge.pick_photo_event([study_ev])[0] == "study"

    class_ev = SimpleNamespace(text="课上讲到导数", at="2026-12-12T10:00:00",
                               meta={"intent_tag": "study"})
    assert drawing_bridge.pick_photo_event([class_ev]) is None


def test_hobby_prompt_matches_real_event_and_pool_has_no_homework():
    assert all("写作业" not in s and "游戏打到一半" not in s
               for s in drawing_bridge._SCENES["hobby"])

    text = "刷完标题又点进去看了几篇新闻，顺手和同学在群里争论起来"
    desc, is_selfie = drawing_bridge.build_prompt("hobby", text, 0.99, 0.3)
    assert is_selfie is False
    assert "新闻" in desc and "手机" in desc
    assert "游戏打到一半" not in desc and "写作业" not in desc
    assert "争论起有关的一角" not in desc, "不许再把原文切 24 字硬塞进「和她刚…有关的一角」"
    assert len(text) <= 40 or text[:40][:12] in desc


def test_build_prompt_deterministic_and_does_not_consume_global_random():
    state = random.getstate()
    desc1, _ = drawing_bridge.build_prompt("outdoors", "傍晚下楼投了一会儿篮", 0.99, 0.3)
    desc2, _ = drawing_bridge.build_prompt("outdoors", "傍晚下楼投了一会儿篮", 0.99, 0.3)
    assert desc1 == desc2
    assert random.getstate() == state


def test_selfie_prompt_describes_her_on_camera():
    desc, is_selfie = drawing_bridge.build_prompt("meal", "刚吃到一碗热腾腾的番茄鸡蛋面", 0.05, 0.3)
    assert is_selfie is True
    assert "她自己出镜" in desc and "番茄鸡蛋面" in desc


def test_available_probe_and_no_direct_delivery_api(monkeypatch):
    class OkApi:
        async def call(self, method, **kw):
            assert method == drawing_bridge.DRAWING_PLUGIN_ID + ".drawpic_models"
            return {"models": [{"name": "p/m"}]}

    class FailApi:
        async def call(self, method, **kw):
            raise RuntimeError("offline")

    assert asyncio.run(drawing_bridge.available(SimpleNamespace(api=OkApi()))) is True
    assert asyncio.run(drawing_bridge.available(SimpleNamespace(api=FailApi()))) is False

    # 方案 B：学生侧不再提供后台直发/恢复 RPC 封装，避免误调把裸图丢进私聊
    assert not hasattr(drawing_bridge, "submit_photo")
    assert not hasattr(drawing_bridge, "recover_photo")
