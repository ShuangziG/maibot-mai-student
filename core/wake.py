# -*- coding: utf-8 -*-
"""私聊消息把睡着的她短暂吵醒：运行时窗口 + 睡眠分期情绪。"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Optional

STAGES = ("light", "deep", "rem", "unknown")

# 分期不同，被吵醒的体验也不同：深睡最沉、最不情愿；REM 被打断时更懵、更难专注。
EFFECTS: Dict[str, Dict[str, Any]] = {
    "light": {
        "valence": -8.0, "intensity": 0.5, "stress_delta": 2.0, "depression_delta": 0.0,
        "mood_delta": -0.02, "stress": 0.02, "fatigue": 0.01, "focus": -0.01,
        "label": "浅睡时被私聊消息吵醒",
        "summary": "刚被消息吵醒，还有点迷糊",
    },
    "deep": {
        "valence": -28.0, "intensity": 0.9, "stress_delta": 6.0, "depression_delta": 0.5,
        "mood_delta": -0.06, "stress": 0.06, "fatigue": 0.04, "focus": -0.04,
        "label": "深睡时被私聊消息吵醒",
        "summary": "刚从深睡被吵醒，整个人发沉，有点不情愿",
    },
    "rem": {
        "valence": -18.0, "intensity": 0.8, "stress_delta": 4.0, "depression_delta": 0.2,
        "mood_delta": -0.035, "stress": 0.04, "fatigue": 0.02, "focus": -0.07,
        "label": "快速眼动睡眠中被私聊消息吵醒",
        "summary": "刚被吵醒，梦被打断了，脑子有点乱",
    },
    "unknown": {
        "valence": -5.0, "intensity": 0.4, "stress_delta": 1.0, "depression_delta": 0.0,
        "mood_delta": -0.01, "stress": 0.01, "fatigue": 0.005, "focus": -0.01,
        "label": "睡着时被私聊消息吵醒",
        "summary": "刚被消息吵醒，还有点迷糊",
    },
}


def _clamp01(value: Any) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, x))


def normalize_stage(sensation: Any) -> str:
    """从 body_sensation 读睡眠分期；读不到或身体已经醒着就退回 unknown。"""
    if not isinstance(sensation, dict):
        return "unknown"
    stage = sensation.get("sleep_stage")
    sleep = sensation.get("sleep") if isinstance(sensation.get("sleep"), dict) else {}
    if not stage:
        stage = sleep.get("stage")
    stage = str(stage or "").strip().lower()
    sleeping = sensation.get("sleeping")
    if sleeping is False and stage not in STAGES:
        return "unknown"
    if stage in ("light", "deep", "rem"):
        return stage if sleeping is not False else "unknown"
    return "unknown"


def effect_for_stage(stage: str) -> Dict[str, Any]:
    key = stage if stage in EFFECTS else "unknown"
    return dict(EFFECTS[key])


def apply_effect_to_needs(needs: Any, stage: str) -> Dict[str, float]:
    """把被吵醒的增量写进学生 needs（0..1），返回实际落下的增量。"""
    effect = effect_for_stage(stage)
    applied: Dict[str, float] = {}
    for name, delta_key in (("mood", "mood_delta"), ("stress", "stress"),
                            ("fatigue", "fatigue"), ("focus", "focus")):
        delta = float(effect.get(delta_key) or 0.0)
        if not delta:
            continue
        if isinstance(needs, dict):
            before = _clamp01(needs.get(name, 0.0))
            after = _clamp01(before + delta)
            needs[name] = after
        else:
            before = _clamp01(getattr(needs, name, 0.0))
            after = _clamp01(before + delta)
            setattr(needs, name, after)
        applied[name] = round(after - before, 4)
    return applied


def emotion_action(stage: str, *, stream_id: str = "", request_id: str = "") -> Dict[str, Any]:
    """交给 BodyBridge.write 的 apply_emotion 动作。"""
    effect = effect_for_stage(stage)
    return {
        "op": "apply_emotion",
        "valence": effect["valence"],
        "intensity": effect["intensity"],
        "stress_delta": effect["stress_delta"],
        "depression_delta": effect["depression_delta"],
        "label": effect["label"],
        "reason": "睡着时收到 QQ %s 的私聊消息" % (stream_id or "私聊"),
        "request_id": request_id or ("student-wake-%s" % (stream_id or "private")),
    }


class WakeState:
    """只活在内存里的唤醒窗口；到点自动失效，不写档案。"""

    def __init__(self, hold_minutes: float = 10.0) -> None:
        self.hold_minutes = max(0.0, float(hold_minutes or 10.0))
        self.until: Optional[datetime] = None
        self.woke_at: Optional[datetime] = None
        self.stage = "unknown"
        self.stream_id = ""

    def expire(self, now: datetime) -> None:
        if self.until is not None and now >= self.until:
            self.until = None
            self.woke_at = None
            self.stage = "unknown"
            self.stream_id = ""

    def active(self, now: datetime) -> bool:
        self.expire(now)
        return self.until is not None and now < self.until

    def trigger(self, now: datetime, *, stage: str = "unknown", stream_id: str = "",
                hold_minutes: Optional[float] = None) -> str:
        """返回 woke（首次醒来）或 extended（醒来窗口里又来消息，只续期）。"""
        was_active = self.active(now)
        hold = self.hold_minutes if hold_minutes is None else hold_minutes
        self.hold_minutes = max(0.0, float(hold or 0.0))
        self.until = now + timedelta(minutes=self.hold_minutes)
        if was_active:
            return "extended"
        self.woke_at = now
        self.stage = stage if stage in ("light", "deep", "rem") else "unknown"
        self.stream_id = stream_id
        return "woke"

    def as_dict(self, now: datetime) -> Optional[Dict[str, Any]]:
        if not self.active(now):
            return None
        effect = effect_for_stage(self.stage)
        return {
            "active": True,
            "stage": self.stage,
            "phrase": "刚被私聊消息吵醒，暂时醒着",
            "summary": effect["summary"],
            "woke_at": self.woke_at.isoformat() if self.woke_at else "",
            "until": self.until.isoformat() if self.until else "",
            "hold_minutes": self.hold_minutes,
            "stream_id": self.stream_id,
        }


__all__ = [
    "STAGES", "EFFECTS", "WakeState", "normalize_stage",
    "effect_for_stage", "apply_effect_to_needs", "emotion_action",
]